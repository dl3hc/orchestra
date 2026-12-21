"""Tests für `orchestra run` und tools/run_worker.py (Task t6-run).

Prüfen: Worker-Limit maschinenweit (zweiter Worker wartet), Slot-Freigabe nach SIGKILL
der Aufsicht, Komprimierungs-Grenze → BLOCKED, fehlende OpenCode-DB stört nicht, Abnahme
(--check) mit Neustart und Rückmeldung im Auftrag, Warnungen (gelöschte Testdatei/-funktion),
Unberührtheit vorhandener Nutzeränderungen + Git-Index, Berichtslänge ≤ 6000 Zeichen,
Exit-Codes. Getestet wird das echte bin/orchestra per subprocess; `opencode` ist eine
Attrappe in $HOME/.local/bin (Muster: tests/test_orchestra_wait.py). Ohne Netz, ohne Herdr,
ohne echten Server; jeder Test bekommt eigenes ORCHESTRA_STATE_DIR und HOME.
"""
import os
import signal
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

ORCHESTRA = str(Path(__file__).resolve().parents[1] / "bin" / "orchestra")

# Attrappe für opencode: Verhalten per FAKE_MODE, Argumente werden protokolliert.
FAKE_OPENCODE = r"""#!/usr/bin/env bash
echo "$@" >> "$FAKE_ARGS_LOG"
task=""; prev=""
for a in "$@"; do if [ "$prev" = --title ]; then task="$a"; fi; prev="$a"; done
n=$(cat "$FAKE_CALLS" 2>/dev/null || echo 0); n=$((n+1)); echo "$n" > "$FAKE_CALLS"
case "${FAKE_MODE:-done}" in
  done)
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  sleep)
    # für das Limit-Testing: eigene Start-/Ende-Zeitstempel (ms, portabel über python3),
    # dann FAKE_SLEEP Sekunden warten
    echo "S $(python3 -c 'import time; print(int(time.time()*1000))')" >> "$FAKE_TIMINGS"
    sleep "${FAKE_SLEEP:-1}"
    echo "E $(python3 -c 'import time; print(int(time.time()*1000))')" >> "$FAKE_TIMINGS"
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  hang)
    # hängt, bis die Aufsicht es beendet (SIGTERM/SIGKILL-Tests); eigene pid merken.
    # exec sleep: damit kein `sleep` als verwaister Prozess zurückbleibt.
    echo $$ > "$FAKE_PID_FILE"; exec sleep 300 ;;
  wipe-test-file)
    # entfernt eine vorhandene Testdatei (für die Warnung „entfernte Testfunktionen“)
    rm -f "$WIPE_FILE"
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  fdcheck)
    # prüft, ob der Slot-FD der Aufsicht an uns vererbt wurde (darf nicht, CLOEXEC)
    n=0
    for fd in /proc/self/fd/*; do
      tgt=$(readlink "$fd" 2>/dev/null) || continue
      case "$tgt" in "$ORCHESTRA_STATE_DIR"/*) n=$((n+1));; esac
    done
    echo "SLOT_FDS=$n" > "$FAKE_FD_RESULT"
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  checkfail-once)
    # Abnahme schlägt nur beim ersten Worker-Lauf fehl
    if [ "$n" = 1 ]; then touch "$CHECK_FAIL_FILE"; else rm -f "$CHECK_FAIL_FILE"; fi
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  checkfail-always)
    touch "$CHECK_FAIL_FILE"
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  blocked) echo "ORCHESTRA_BLOCKED $task"; exit 0 ;;
  crash)   exit 3 ;;
  crash-once) if [ "$n" = 1 ]; then echo "Error: abgeschnitten"; exit 1; fi; echo "ORCHESTRA_DONE $task"; exit 0 ;;
  done-hang)
    # meldet DONE, beendet sich aber nicht sofort (Komprimierungs-Grenze darf das nicht überschreiben)
    echo "ORCHESTRA_DONE $task"; sleep 3; exit 0 ;;
  edit) bash -c "$FAKE_EDIT"; echo "ORCHESTRA_DONE $task"; exit 0 ;;
  *) echo "unbekanntes FAKE_MODE" >&2; exit 2 ;;
esac
"""


@pytest.fixture
def env(tmp_path):
    """Umgebung wie im Betrieb: HOME zeigt ins Temp, kein Herdr, Attrappe im PATH."""
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    fake = home / ".local" / "bin" / "opencode"
    fake.write_text(FAKE_OPENCODE)
    fake.chmod(0o755)
    e = {k: v for k, v in os.environ.items() if k != "HERDR_ENV"}
    e["HOME"] = str(home)
    e["FAKE_MODE"] = "done"
    e["FAKE_ARGS_LOG"] = str(tmp_path / "args.log")
    e["FAKE_CALLS"] = str(tmp_path / "calls")
    e["FAKE_TIMINGS"] = str(tmp_path / "timings")
    e["FAKE_PID_FILE"] = str(tmp_path / "fake.pid")
    e["CHECK_FAIL_FILE"] = str(tmp_path / "checkfail")
    e["FAKE_FD_RESULT"] = str(tmp_path / "fd_result")
    e["WIPE_FILE"] = str(tmp_path / "project" / "tests" / "test_a.py")
    e["ORCHESTRA_STATE_DIR"] = str(tmp_path / "state")
    e["ORCHESTRA_ENV"] = str(tmp_path / "gibt-es-nicht.env")
    return e


@pytest.fixture
def project(tmp_path):
    """Projektordner mit Git-Repo und einem initialen Commit."""
    p = tmp_path / "project"
    p.mkdir()
    tests = p / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("def test_alpha():\n    assert True\n")
    (p / "readme.md").write_text("initial\n")
    subprocess.run(["git", "init", "-q", "."], cwd=p, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=p, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=p, check=True)
    subprocess.run(["git", "add", "-A"], cwd=p, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=p, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return p


@pytest.fixture
def procs():
    """Alle gestarteten Prozesse am Testende beenden (ganze Prozessgruppe)."""
    started = []
    yield started
    for p in started:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    for p in started:
        try:
            p.wait(timeout=5)
        except Exception:
            pass


def start_run(project, env, procs, task="t1", brief="Ein Auftrag", *args):
    """`orchestra run` starten; gibt den Popen zurück ( reports auf stdout )."""
    e = dict(env)
    p = subprocess.Popen(
        [ORCHESTRA, "run", "coder", task, brief, *args],
        cwd=project, env=e, start_new_session=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    procs.append(p)
    return p


def finish(p, timeout=60):
    """Auf Lauf warten; (stdout, stderr, returncode)."""
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        out, err = p.communicate()
        raise AssertionError(f"`orchestra run` hängt (Timeout {timeout}s): {err}")
    return out, err, p.returncode


def read_timings(env):
    """[(start_ms, ende_ms)] je Worker-Aufruf, in Startreihenfolge.

    Die Attrappe schreibt pro Aufruf „S <ms>“ und „E <ms>“; wir sammeln nur die Zahlen
    (jede ungerade Position ist eine Zeitmarke) und bilden Paare."""
    toks = Path(env["FAKE_TIMINGS"]).read_text().split()
    nums = [int(t) for i, t in enumerate(toks) if i % 2 == 1]
    assert len(nums) % 2 == 0, toks
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums), 2)]


def make_fake_db(db_path, task, directory, n_compactions):
    """Attrappen-Datenbank im OpenCode-Schema (wie tools/bench_suite.py abfragt).

    time_created bewusst in der Zukunft (+5 s): run_worker zählt nur Sitzungen ab seinem
    Startzeitpunkt; die Zeile wird hier VOR dem Lauf eingefügt. directory muss dem
    aufgelösten Pfad von os.getcwd() des Workers entsprechen (Symlinks, z.B. /tmp auf macOS)."""
    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT, "
                "directory TEXT, time_created INTEGER)")
    con.execute("CREATE TABLE session_message (session_id TEXT, type TEXT, data TEXT)")
    con.execute("INSERT INTO session_v2 VALUES ('s1', NULL, ?, ?, ?)",
                (task, str(Path(directory).resolve()), int(time.time() * 1000) + 5000))
    for i in range(n_compactions):
        con.execute("INSERT INTO session_message VALUES ('s1', 'compaction', '{}')")
    con.commit()
    con.close()


# ---------------------------------------------------------------------------
# Worker-Limit maschinenweit
# ---------------------------------------------------------------------------

def test_second_worker_waits_until_first_finished(env, project, procs):
    """ORCHESTRA_MAX_WORKERS=1: der zweite Worker wartet, bis der erste fertig ist —
    die Live-Zeitstempel der beiden opencode-Aufrufe überlappen nicht."""
    env["FAKE_MODE"] = "sleep"
    env["FAKE_SLEEP"] = "1"
    p1 = start_run(project, env, procs, task="eins")
    p2 = start_run(project, env, procs, task="zwei")
    out1, err1, rc1 = finish(p1)
    out2, err2, rc2 = finish(p2)
    assert rc1 == 0 and rc2 == 0, (err1, err2)
    assert "ORCHESTRA_DONE eins" in out1
    assert "ORCHESTRA_DONE zwei" in out2
    spans = read_timings(env)
    assert len(spans) == 2, spans
    spans.sort()
    assert spans[1][0] >= spans[0][1], f"Worker haben überlappt: {spans}"
    # Genau einer der beiden Läufe musste warten und meldet das genau einmal. Im selben Projekt wartet schon
    # `run` (stderr), nicht erst der Worker; welcher das war, ist ein Start-Race.
    meldungen = (err1 + err2).count("wartet auf freien Worker-Platz")
    assert meldungen == 1, meldungen


def test_slot_freed_after_sigkill_of_supervisor(env, project, procs):
    """Wird run_worker (Aufsicht) per SIGKILL beendet, gibt das den Slot frei: der nächste
    Worker läuft sofort durch statt endlos zu warten."""
    env["FAKE_MODE"] = "hang"
    # ohne Neustart: sonst behält der erste Lauf seinen Platz im Projekt, bis auch der Neustart zu Ende ist
    p1 = start_run(project, env, procs, "erstes", "Ein Auftrag", "--retries", "0")
    pidfile = Path(project) / ".orchestra" / "erstes" / "pid"
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not pidfile.exists():
        time.sleep(0.05)
    assert pidfile.exists(), "pid-Datei der Aufsicht ist nicht erschienen"
    supervisor_pid = int(pidfile.read_text().strip())
    os.kill(supervisor_pid, signal.SIGKILL)
    # Zweiter Worker mit normalem Verhalten: ohne Slot-Freigabe würde er nie fertig.
    env2 = dict(env, FAKE_MODE="done")
    p2 = start_run(project, env2, procs, task="zweites")
    out, err, rc = finish(p2, timeout=30)
    assert rc == 0, err
    assert "ORCHESTRA_DONE zweites" in out
    # Der verwaiste Attrappen-Prozess des ersten Laufs (hang, sleep 300) aufäumen.
    try:
        os.kill(int(Path(env["FAKE_PID_FILE"]).read_text().strip()), signal.SIGKILL)
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------------------
# Komprimierungs-Grenze
# ---------------------------------------------------------------------------

def test_too_many_compactions_blocks_and_kills_opencode(env, project, procs):
    """Mehr Komprimierungen als Grenze → opencode beendet, BLOCKED-Meldung, Exit 2."""
    env["FAKE_MODE"] = "hang"          # Attrappe hängt, damit die Aufsicht eingreifen kann
    env["ORCHESTRA_POLL"] = "1"
    env["ORCHESTRA_MAX_COMPACTIONS"] = "2"
    db = Path(project) / "fake-opencode.db"
    make_fake_db(db, "t1", project, 3)
    env["ORCHESTRA_OPENCODE_DB"] = str(db)
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 2                      # BLOCKED → Exit-Code 2
    assert out.splitlines()[0] == "ORCHESTRA_BLOCKED t1"
    assert "Komprimierungen: 3" in out   # aus stats.json im Bericht
    # Die Begrenzungsmeldung der Aufsicht steht im Worker-Log (nicht im Bericht)
    log = Path(project) / ".orchestra" / "t1" / "log.txt"
    assert "Grenze 2" in log.read_text()


def test_missing_db_does_not_disturb(env, project, procs):
    """Fehlende OpenCode-DB stört nicht: Lauf endet normal."""
    env["ORCHESTRA_OPENCODE_DB"] = str(Path(project) / "gibt-es-nicht.db")
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    assert "ORCHESTRA_DONE t1" in out


# ---------------------------------------------------------------------------
# Abnahme (--check)
# ---------------------------------------------------------------------------

def test_run_without_check(env, project, procs):
    env["FAKE_MODE"] = "done"
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    assert out.splitlines()[0] == "ORCHESTRA_DONE t1"
    # Ohne Herdr darf die Live-Ausgabe des Workers nicht auf stdout landen: direkt hinter
    # der Statuszeile folgt der Stats-Block (kein dazwischengeflossener Worker-Output).
    assert out.splitlines()[1].startswith("Läufe:")
    assert "Abnahme: keine" in out
    assert "Läufe: 1" in out


def test_slot_fd_not_inherited_by_opencode(env, project, procs):
    """Der Slot-FD der Aufsicht bekommt Close-on-Exec: opencode (Attrappe) sieht ihn nicht."""
    if not Path("/proc").exists():
        pytest.skip("prüft /proc — nur unter Linux")
    env["FAKE_MODE"] = "fdcheck"
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    result = Path(env["FAKE_FD_RESULT"]).read_text()
    assert "SLOT_FDS=0" in result, result


def test_check_fails_once_then_improved(env, project, procs):
    """Abnahme schlägt beim ersten Lauf fehl → Neustart; der neue Auftrag enthält die
    Rückmeldung genau einmal (sie ersetzt die vorige)."""
    env["FAKE_MODE"] = "checkfail-once"
    p = start_run(project, env, procs, "t1", "Ein Auftrag",
                  "--check", 'test ! -e "$CHECK_FAIL_FILE"')
    out, err, rc = finish(p)
    assert rc == 0, err
    assert out.splitlines()[0] == "ORCHESTRA_DONE t1"
    assert "Abnahme: OK" in out
    assert "Läufe: 2" in out
    task_md = Path(project) / ".orchestra" / "t1" / "task.md"
    content = task_md.read_text()
    assert content.count("## Rückmeldung der Abnahme") == 1
    assert "Versuch 1" in content
    assert "Behebe die Ursache im Code." in content
    assert 'test ! -e "$CHECK_FAIL_FILE"' in content


def test_check_fails_forever_exit_3(env, project, procs):
    """Abnahme scheitert auch nach allen Versuchen → erste Zeile ORCHESTRA_CHECK_FAILED, Exit 3."""
    env["FAKE_MODE"] = "checkfail-always"
    p = start_run(project, env, procs, "t1", "Ein Auftrag",
                  "--check", 'test ! -e "$CHECK_FAIL_FILE"', "--retries", "1")
    out, err, rc = finish(p)
    assert rc == 3
    assert out.splitlines()[0] == "ORCHESTRA_CHECK_FAILED t1"
    assert "Abnahme: FEHLER" in out
    # Rückmeldung steht genau einmal im Auftrag (Versuch 1 = der gescheiterte erste Lauf;
    # danach gibt es keinen weiteren Neustart, also sammelt sich nichts an)
    content = (Path(project) / ".orchestra" / "t1" / "task.md").read_text()
    assert content.count("## Rückmeldung der Abnahme") == 1
    assert "Versuch 1" in content


# ---------------------------------------------------------------------------
# Warnungen, Nutzeränderungen, Git-Index
# ---------------------------------------------------------------------------

def test_deleted_test_function_warns(env, project, procs):
    """Der Worker entfernt eine Testdatei mit Testfunktion → Warnung im Bericht."""
    env["FAKE_MODE"] = "wipe-test-file"
    wipe = Path(project) / "tests" / "test_a.py"
    assert wipe.exists()
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    assert "entfernte Testfunktionen" in out
    assert "test_alpha  (früher: tests/test_a.py)" in out


def test_preexisting_user_changes_stay_out_and_index_untouched(env, project, procs):
    """Vorhandene, nicht committete Nutzeränderungen (modified + untracked) erscheinen
    nicht im Bericht „Geänderte Dateien“, und der echte Git-Index bleibt unverändert."""
    (project / "readme.md").write_text("initial\n+nutzeränderung\n")   # modified
    (project / "neu-unvertrackt.txt").write_text("nutzer\n")           # untracked
    index_before = (project / ".git" / "index").read_bytes()
    env["FAKE_MODE"] = "done"
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    assert "Geänderte Dateien: keine" in out
    assert "neu-unvertrackt.txt" not in out
    assert (project / ".git" / "index").read_bytes() == index_before
    # Die Nutzeränderung ist selbstverständlich noch da (unberührt)
    assert "nutzeränderung" in (project / "readme.md").read_text()


def test_report_within_6000_chars(env, project, procs):
    """Riesiger Handoff wird in der Mitte gekürzt; der Bericht bleibt ≤ 6000 Zeichen."""
    huge = ("Zeile mit etwas Inhalt, damit der Handoff lang ist.\n" * 2000)
    d = Path(project) / ".orchestra" / "t1"
    d.mkdir(parents=True, exist_ok=True)
    (d / "handoff.md").write_text(huge)
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    assert len(out.rstrip("\n")) <= 6000
    assert "mitte gekürzt" in out


def test_no_git_repo_still_reports(env, project, procs):
    """Ohne Git-Repo: Warnungen und Geänderte Dateien sagen „kein Git-Repo“, sonst normal."""
    non_git = Path(env["HOME"]).parent / "nongit"
    non_git.mkdir()
    env["WIPE_FILE"] = str(non_git / "test_a.py")
    p = start_run(non_git, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    assert out.splitlines()[0] == "ORCHESTRA_DONE t1"
    assert "Warnungen:" in out and "kein Git-Repo" in out
    assert "Geänderte Dateien: kein Git-Repo" in out


# ---------------------------------------------------------------------------
# bash-Syntax der Skripte
# ---------------------------------------------------------------------------

def test_abgebrochener_worker_wird_einmal_fortgesetzt(env, project, procs, tmp_path):
    env["FAKE_MODE"] = "crash-once"
    out, _, rc = finish(start_run(project, env, procs))
    assert rc == 0 and "Läufe: 2" in out
    assert "Letzte Ausgabe: Error: abgeschnitten" in (project / ".orchestra/t1/task.md").read_text()
    env["FAKE_MODE"] = "crash"
    out, _, rc = finish(start_run(project, env, procs, "t2", "Auftrag", "--check", "true"))
    assert rc == 1 and out.startswith("ORCHESTRA_FAILED t2") and "Läufe: 2" in out
    assert "Abnahme am abgebrochenen Stand: OK" in out and "Abbruch:" in out


@pytest.mark.parametrize("mode, status, code", [("blocked", "BLOCKED", 2)])
def test_abnahme_wird_nie_behauptet(env, project, procs, mode, status, code):
    """Ohne DONE läuft keine Abnahme, der Bericht darf auch keine melden; alte Messwerte nicht zeigen."""
    d = project / ".orchestra" / "t1"
    d.mkdir(parents=True)
    (d / "stats.json").write_text('{"dauer_s": 987.6}')
    env["FAKE_MODE"] = mode
    out, _, rc = finish(start_run(project, env, procs, "t1", "Auftrag", "--check", "touch abnahme-lief"))
    assert rc == code and out.startswith(f"ORCHESTRA_{status} t1")
    assert "Abnahme: nicht ausgeführt" in out and "987.6" not in out
    assert not (project / "abnahme-lief").exists()


def test_fertiger_worker_wird_nicht_blockiert(env, project, procs, tmp_path):
    db = tmp_path / "oc.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT, directory TEXT, time_created INTEGER)")
    con.execute("CREATE TABLE session_message (session_id TEXT, type TEXT, data TEXT)")
    con.execute("INSERT INTO session_v2 VALUES ('s', NULL, 't1', ?, ?)", (str(project), int(time.time() * 1000) + 60000))
    con.executemany("INSERT INTO session_message VALUES ('s', 'compaction', ?)", [("{}",)] * 9)
    con.commit()
    con.close()
    env.update(FAKE_MODE="done-hang", ORCHESTRA_OPENCODE_DB=str(db), ORCHESTRA_POLL="1")
    out, _, rc = finish(start_run(project, env, procs))
    assert rc == 0 and out.startswith("ORCHESTRA_DONE t1") and "Komprimierungen: 9" in out


def test_warnungen_ohne_fehlalarm(env, project, procs):
    """Verschobene Tests und split( sind keine entfernten Tests; skip und Umlaute werden richtig gezeigt."""
    (project / "tests" / "test_b.py").write_text("x = 'a b'.split(' ')\n\ndef test_beta():\n    pass\n")
    env["FAKE_MODE"] = "edit"
    env["FAKE_EDIT"] = ("mv tests/test_a.py tests/test_neu.py; echo 'def test_beta(a): pass' > tests/test_b.py; "
                        "echo '@pytest.mark.skip' >> tests/test_b.py; echo hallo > größe.txt")
    out, _, rc = finish(start_run(project, env, procs))
    assert rc == 0 and "entfernte Testfunktionen" not in out
    assert "neues skip/xfail: 1" in out and "+1 -0 größe.txt" in out


def test_bash_syntax():
    repo = Path(__file__).resolve().parents[1]
    for script in ("bin/orchestra", "install.sh"):
        r = subprocess.run(["bash", "-n", str(repo / script)],
                           capture_output=True, text=True)
        assert r.returncode == 0, f"bash -n {script}: {r.stderr}"