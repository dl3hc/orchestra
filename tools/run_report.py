#!/usr/bin/env python3
"""`orchestra run` — Worker starten, warten, Abnahme prüfen, genau einen Kurzbericht ausgeben.

Wird von bin/orchestra (case run) aufgerufen:

    run_report.py <rolle> <task> <brief-datei> [--check "<befehl>"] [--retries N]
                  [--timeout S] [--after <task>[,<task>]] --orchestra <pfad-zu-orchestra>

Ablauf:
- Vorher-Stand (nur wenn Git-Repo): Arbeitsbaum + nicht ignorierte unverversionierte Dateien
  als Snapshot über einen TEMPORÄREN Index (GIT_INDEX_FILE) festhalten. echten Index, Stash
  und Branches bleiben unberührt.
- Worker starten: jeweils per `orchestra worker` (gleicher Code wie bei `orchestra worker`,
  auch mit Herdr-Pane). Ohne Herdr läuft der Worker im Hintergrund; seine Live-Ausgabe geht
  nur nach log.txt, nie auf unseren stdout.
- Warten: per `orchestra wait` (DONE/BLOCKED/FAILED/TIMEOUT — identische Semantik).
- --check: nach ORCHESTRA_DONE den Befehl mit bash -c im Projektordner ausführen, Ausgabe nach
  .orchestra/<task>/check.txt. Exit != 0 → Auftrag = ursprünglicher Auftrag + Abschnitt
  „## Rückmeldung der Abnahme (Versuch k)“ und Worker neu starten, höchstens --retries Mal
  (Standard 2). Die Rückmeldung ersetzt die vorige. Bei BLOCKED/TIMEOUT kein Neustart; bei FAILED
  (Absturz, Antwort abgeschnitten) wird einmal am Handoff fortgesetzt, zählt als Versuch.
- --after <task>[,<task>]: wartet auf die Vorgänger-Tasks desselben Projekts (.orchestra/<task>/run.json);
  startet nur, wenn alle DONE sind. Sonst sofort ORCHESTRA_SKIPPED (Exit 6), ohne Worker zu starten.
  Wer auf Vorgänger wartet, belegt keinen Worker-Platz; das Zeitlimit zählt erst ab dem echten Start.
- Kurzbericht (höchstens 6000 Zeichen) auf stdout: Statuszeile, Lauf-Statistiken (stats.json),
  Abnahme, Warnungen (gelöschte Dateien, entfernte Testfunktionen, neue skip/xfail),
  geänderte Dateien (+/-), Handoff (notfalls in der Mitte gekürzt).

Exit-Codes: 0 DONE (Abnahme OK oder keine), 1 FAILED, 2 BLOCKED, 3 Abnahme gescheitert,
4 Timeout, 5 CANCELLED (orchestra cancel), 6 SKIPPED (--after: ein Vorgänger ist nicht DONE → Task nicht gestartet).
Jeder Lauf schreibt .orchestra/<task>/run.json (Status, pid, Zeit, Vorgänger; atomar via
tmp + os.replace). --after wartet auf die Vorgänger-Tasks desselben Projekts und beginnt
erst, wenn alle DONE sind. Nur Python-Standardbibliothek; Linux und macOS.
"""
import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

import orch_config
import run_log

REPORT_LIMIT = 5880          # mit MEMORY_NOTE zusammen höchstens 6000 Zeichen
# Der Master liest den Bericht ohnehin: Erinnerung hier spart die Rückfrage des Stop-Hooks (memory_hook.py).
MEMORY_NOTE = "Vor dem Schlussbericht: MEMORY-CHECK (dauerhaftes, geprüftes Wissen eintragen, sonst nichts)"
CHECK_TAIL_LINES = 30          # Zeilen der Abnahme-Ausgabe im Bericht (ERROR-Fall)
FEEDBACK_TAIL_LINES = 60       # Zeilen der Abnahme-Ausgabe im neuen Auftrag
MAX_CHANGED_ENTRIES = 30
CHECK_TIMEOUT = 1800           # Sekunden; eine hängende Abnahme soll den Lauf nicht ewig blockieren


# ---------------------------------------------------------------------------
# Git: Vorher-/Nachher-Snapshot über einen temporären Index
# ---------------------------------------------------------------------------

class GitState:
    """Snapshot des Arbeitsbaums (inkl. nicht ignorierter, unverversionierter Dateien).

    Der Snapshot nutzt einen temporären Index (GIT_INDEX_FILE): echter Index, Stash und
    Branches bleiben unberührt; auch vorhandene nicht committete Nutzeränderungen werden
    nicht angefasst (nur gelesen)."""

    def __init__(self, project):
        self.project = project
        self.enabled = self._probe()

    def _probe(self):
        r = self._git(["rev-parse", "--git-dir"])
        return r is not None and r.returncode == 0

    def _git(self, args, env=None, check=False):
        try:
            r = subprocess.run(["git", "-C", self.project, "-c", "core.quotepath=off"] + args,
                               env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if check and r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {r.stderr.decode(errors='replace').strip()}")
        return r

    def snapshot(self):
        """Tree-Hash des aktuellen Arbeitsbaums oder None (kein Repo / Fehler)."""
        if not self.enabled:
            return None
        fd, idx = tempfile.mkstemp(prefix="orchestra-run-index-")
        os.close(fd)
        os.unlink(idx)   # git soll den Index neu anlegen
        env = dict(os.environ, GIT_INDEX_FILE=idx)
        try:
            self._git(["add", "-A"], env=env, check=True)
            r = self._git(["write-tree"], env=env, check=True)
            return r.stdout.decode().strip() or None
        except (RuntimeError, OSError):
            self.enabled = False      # Snapshot kaputt: Warnungen/Dateien als „kein Git-Repo“
            return None
        finally:
            try:
                os.unlink(idx)
            except OSError:
                pass

    def files(self, tree):
        """Menge der Pfade in einem Tree-Hash."""
        if not tree:
            return set()
        r = self._git(["ls-tree", "-r", "--name-only", tree])
        if r is None or r.returncode != 0:
            return set()
        out = r.stdout.decode(errors="replace")
        return {l for l in out.splitlines() if l}

    def diff(self, before, after):
        """Diff zweier Trees ohne Kontextzeilen (Text)."""
        r = self._git(["diff", "--no-ext-diff", "--no-color", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/",
                       "-U0", before, after])
        return r.stdout.decode(errors="replace") if r is not None and r.returncode == 0 else ""

    def numstat(self, before, after):
        """[(hinzugefügte, gelöschte Zeilen, Pfad)] zwischen zwei Trees.

        Ohne Umbenennungserkennung: jede Änderung ist Hinzukommen (+N -0), Löschen (+0 -N)
        oder Änderung. Binärdateien melden git als '-' → None."""
        if not before or not after:
            return []
        r = self._git(["diff", "--no-ext-diff", "--no-renames", "--numstat", before, after])
        if r is None or r.returncode != 0:
            return []
        entries = []
        for line in r.stdout.decode(errors="replace").splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            add, delete, path = parts
            entries.append((None if add == "-" else int(add),
                            None if delete == "-" else int(delete), path))
        return entries


# ---------------------------------------------------------------------------
# Warnungen: gelöschte Dateien, entfernte Testfunktionen, neue skip/xfail
# ---------------------------------------------------------------------------

TEST_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)|^\s*(?:it|test)\(\s*(['\"`].+?['\"`])|^func\s+(Test\w+)")
TEST_OFF = re.compile(r"\bskip(?:if|test)?\b|\bxfail\b|\b(?:it|test|describe)\.skip\b|\bx(?:it|describe)\(", re.I)


def _is_test_file(path):
    """Heuristik: Testdatei = Dateiname enthält 'test' (test_x.py, x_test.go, a.test.js, …)."""
    return "test" in os.path.basename(path).lower()


def compute_warnings(git, before_tree, after_tree):
    """Regelbasierte Warnungen aus dem Diff der beiden Stände (leer = keine): gelöschte Dateien, Testfunktionen,
    die in keiner Testdatei mehr stehen (Verschieben zählt nicht), neu hinzugekommenes skip/xfail in Testdateien."""
    if not git.enabled or not before_tree or not after_tree:
        return ["kein Git-Repo"]
    deleted, removed, added, skips = [], {}, set(), []
    old = path = ""
    in_hunk = False
    for line in git.diff(before_tree, after_tree).splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
        elif not in_hunk and line.startswith("--- "):
            old = line[6:].rstrip("\t")
        elif not in_hunk and line.startswith("+++ "):
            path = old if line.startswith("+++ /dev/null") else line[6:].rstrip("\t")
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line[:1] in "+-" and _is_test_file(path):
            m = TEST_DEF.match(line[1:])
            name = next((g for g in m.groups() if g), None) if m else None
            if line[0] == "-" and name:
                removed[name] = path
            elif line[0] == "+":
                if name:
                    added.add(name)
                if TEST_OFF.search(line[1:]):
                    skips.append(f"{line[1:].strip()}  ({path})")
    deleted = sorted(p for p in git.files(before_tree) - git.files(after_tree) if not p.startswith(".orchestra/"))
    gone = [f"{n}  (früher: {f})" for n, f in removed.items() if n not in added]
    return [f"{title}: {len(items)}; " + "; ".join(i[:160] for i in items[:10]) + (" …" if len(items) > 10 else "")
            for title, items in (("gelöschte Dateien", deleted), ("entfernte Testfunktionen", gone),
                                 ("neues skip/xfail", skips)) if items]


# ---------------------------------------------------------------------------
# Worker-Start, Warten, Abnahme
# ---------------------------------------------------------------------------

def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def start_worker(orchestra_bin, role, task, brief_path, project, attempt=1, output=None):
    """`orchestra worker` im Hintergrund starten. Ohne Herdr darf die Live-Ausgabe des Workers
    nicht auf unseren stdout landen → alles nach /dev/null (der Worker schreibt selbst nach
    log.txt). Mit Herdr übernimmt das der Pane-Zweig von `orchestra worker`."""
    return subprocess.Popen(
        [orchestra_bin, "worker", role, task, f"@{brief_path}"],
        cwd=project, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, env=dict(os.environ, ORCHESTRA_ATTEMPT=str(attempt), ORCHESTRA_OUTPUT=output or ""),
    )


def old_pid_of(dir_):
    try:
        with open(os.path.join(dir_, "pid"), encoding="ascii") as fh:
            return fh.read().strip()
    except OSError:
        return None


def wait_for_new_pid(dir_, old_pid, timeout=60):
    """Auf den Start eines neuen Worker-Laufs warten: `orchestra worker` verwirft log.txt und
    pid, run_worker schreibt die neue pid-Datei. Ohne dieses Warten könnte `wait` die alte
    (tote) pid-Datei des Vorläufers sehen und FAILED melden."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pid = old_pid_of(dir_)
        if pid and pid != old_pid:
            return pid
        time.sleep(0.05)
    return None


def wait_for_slot(dir_):
    """Bis der Worker seinen maschinenweiten Platz hat (Datei `started`) oder beendet ist: Das Zeitlimit
    zählt erst ab dann."""
    while not os.path.exists(os.path.join(dir_, "started")):
        pid = old_pid_of(dir_)
        if not pid or not run_log._alive(int(pid)):
            return
        time.sleep(0.2)


def close_pane(dir_):
    """Herdr-Pane schließen (Fehler werden ignoriert)."""
    if os.environ.get("HERDR_ENV") != "1":
        return
    pane_id = read_text(os.path.join(dir_, "pane")).strip()
    if not pane_id:
        return
    try:
        subprocess.run(["herdr", "pane", "close", pane_id],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    except Exception:
        pass


def wait_pid_dead(pid, timeout=30):
    """Warten, bis der Aufsichtsprozess (run_worker) wirklich tot ist.

    Ohne das wäre das Ende ein Wettlauf: `wait` meldet DONE, sobald die Abschlussmeldung
    im Log steht — aber run_worker schreibt stats.json erst in seinem Nachlauf (nach dem
    Ende von opencode). Erst wenn die pid nicht mehr lebt, ist die Nacharbeit abgeschlossen.
    Bei TIMEOUT wird nicht gewartet: dort läuft der Worker absichtlich weiter."""
    if not pid:
        return
    try:
        pid_i = int(pid)
    except ValueError:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid_i, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            return   # lebt (fremder Nutzer) — nicht unser Prozess, nichts zu warten
        time.sleep(0.05)


def wait_for_finish(orchestra_bin, task, timeout):
    """`orchestra wait <task> <timeout>` — Semantik unverändert übernehmen.
    Gibt DONE | BLOCKED | FAILED | TIMEOUT zurück."""
    try:
        r = subprocess.run([orchestra_bin, "wait", task, str(timeout)],
                           capture_output=True, text=True, timeout=None)
    except subprocess.TimeoutExpired:
        return "FAILED"
    out = r.stdout
    for status in ("ORCHESTRA_DONE", "ORCHESTRA_BLOCKED", "ORCHESTRA_FAILED", "TIMEOUT"):
        if status in out:
            return "TIMEOUT" if status == "TIMEOUT" else status.replace("ORCHESTRA_", "")
    return "FAILED"


def log_exists(dir_):
    return os.path.isfile(os.path.join(dir_, "log.txt"))


def last_log_line(dir_):
    """Letzte nichtleere Zeile aus log.txt ohne Farbcodes (meist die Fehlermeldung)."""
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", read_text(os.path.join(dir_, "log.txt")))
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return lines[-1][:300] if lines else "(keine)"


running_acceptance = None     # Popen des gerade laufenden Abnahme-Befehls


def run_check(check_cmd, project, dir_):
    """Abnahme-Befehl mit bash -c im Projektordner; kombinierte Ausgabe nach check.txt."""
    global running_acceptance
    check_path = os.path.join(dir_, "check.txt")
    with open(check_path, "w", encoding="utf-8") as fh:
        try:
            # Eigene Prozessgruppe, damit `orchestra cancel` und das Zeitlimit auch Kindprozesse beenden.
            running_acceptance = subprocess.Popen(["bash", "-c", check_cmd], cwd=project, start_new_session=True,
                                                stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT)
            rc = running_acceptance.wait(timeout=CHECK_TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(running_acceptance.pid, signal.SIGKILL)
            running_acceptance.wait()
            fh.write(f"\nAbnahme-Befehl nach {CHECK_TIMEOUT} s abgebrochen.\n")
            rc = 124
        except OSError as exc:
            fh.write(f"Abnahme-Befehl nicht startbar: {exc}\n")
            rc = 127
        finally:
            running_acceptance = None
    return rc


def feedback_brief(original_brief, check_cmd, rc, check_path, try_no):
    """Ursprünglicher Auftrag + Abschnitt mit der Rückmeldung der Abnahme (Versuch k).
    Die Rückmeldung ersetzt die vorige (wird pro Versuch neu aufgebaut), sammelt sich nicht an."""
    tail = read_text(check_path).splitlines()
    tail_tail = tail[-FEEDBACK_TAIL_LINES:]
    return (original_brief.rstrip("\n")
            + f"\n\n## Rückmeldung der Abnahme (Versuch {try_no})\n\n"
            + f"Befehl: {check_cmd}\nExit-Code: {rc}\n\n"
            + "Letzte Zeilen der Ausgabe:\n\n"
            + "\n".join(tail_tail)
            + "\n\nBehebe die Ursache im Code. Tests nicht löschen, abschwächen oder "
              "überspringen, außer der Auftrag verlangt es.\n")


def load_stats(dir_):
    try:
        with open(os.path.join(dir_, "stats.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------------------
# Kurzbericht
# ---------------------------------------------------------------------------

def _fmt_int(v):
    return "–" if v is None else str(v)


def _fmt_s(v):
    return "–" if v is None else f"{v} s"


def fit_middle(text, limit, note):
    """Text auf höchstens `limit` Zeichen kürzen: Mitte heraus, mit Hinweis auf die Datei."""
    if len(text) <= limit:
        return text
    marker = f"\n…[mitte gekürzt — vollständiger Stand: {note}]…\n"
    keep = max(0, limit - len(marker))
    head = keep // 2
    tail = keep - head
    return text[:head] + marker + text[-tail:]


def build_report(status_line, attempts, stats, check_line, check_tail_lines,
                 warnings, changed, handoff_text, handoff_path, extra_note=None):
    """Den Kurzbericht zusammenbauen und auf REPORT_LIMIT Zeichen bringen."""
    head = [status_line,
            f"Läufe: {attempts} | Dauer letzter Lauf: {_fmt_s(stats.get('duration_s'))} | "
            f"Komprimierungen: {_fmt_int(stats.get('compactions'))} | "
            f"max. Kontext: {_fmt_int(stats.get('max_context'))}",
            check_line]
    if extra_note:
        head.append(extra_note)
    if check_tail_lines:
        head.append("Abnahme-Ausgabe (letzte Zeilen):")
        head.extend("  " + l for l in check_tail_lines)
    if warnings:
        head.append("Warnings:")
        head.extend("  - " + w for w in warnings)
    else:
        head.append("Warnungen: keine")
    if changed is None:
        head.append("Geänderte Dateien: kein Git-Repo")
    elif not changed:
        head.append("Geänderte Dateien: keine")
    else:
        head.append("Geänderte Dateien:")
        head.extend(f"  +{add if add is not None else '?'} -{delete if delete is not None else '?'} {path}"
                    for add, delete, path in changed)
    body = ""
    if handoff_text.strip():
        head.append("Handoff:")
        body = handoff_text.rstrip("\n")
        head.append(body)
    else:
        head.append("Handoff: keine")

    report = "\n".join(head)
    if len(report) > REPORT_LIMIT:
        # Handoff ist die einzige unbounded-Sektion: in der Mitte kürzen, bis es passt.
        overhead = len(report) - len(body)
        budget = max(0, REPORT_LIMIT - overhead - 1)
        body = fit_middle(body, budget, handoff_path)
        report = "\n".join(head[:-1]) + "\n" + body
    if len(report) > REPORT_LIMIT and check_tail_lines:
        # Pathologischer Fall: selbst die Abnahme-Ausgabe ist zu lang → auch sie kürzen.
        report = fit_middle(report, REPORT_LIMIT, "dieser Bericht")
    return report[:REPORT_LIMIT]


STATUS_EXIT = {"DONE": 0, "FAILED": 1, "BLOCKED": 2, "CHECK_FAILED": 3, "TIMEOUT": 4}
STATUS_FIRST_LINE = {
    "DONE": lambda t: f"ORCHESTRA_DONE {t}",
    "BLOCKED": lambda t: f"ORCHESTRA_BLOCKED {t}",
    "FAILED": lambda t: f"ORCHESTRA_FAILED {t}",
    "CHECK_FAILED": lambda t: f"ORCHESTRA_CHECK_FAILED {t}",
    "TIMEOUT": lambda t: f"TIMEOUT {t}",
}


# ---------------------------------------------------------------------------
# Lauf-Zustand: .orchestra/<task>/run.json, --after (Vorgänger), Worker-Limit je Projekt
# ---------------------------------------------------------------------------

NAME_OK = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")   # Task-Namen wie in bin/orchestra
ORCHESTRA_DIR = ".orchestra"


def run_json_path(project, task):
    """.orchestra/<task>/run.json eines Projekts (Projektordner, absolut)."""
    return os.path.join(os.path.abspath(project), ORCHESTRA_DIR, task, "run.json")


def write_run_json(project, task, record):
    """run.json atomisch schreiben (tmp + os.replace). Fehler werden verschluckt: ein Lauf
    scheitert nicht am Zustandsprotokoll."""
    path = run_json_path(project, task)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(record, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except OSError:
        pass


def read_run_json(path):
    """Inhalt von run.json oder None (fehlt, kaputt, kein Objekt)."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def pid_alive(pid):
    """Gibt die PID noch einem run_report-Prozess? Über /proc/<pid>/cmdline — so fällt auch
    PID-Wiederverwendung durch einen anderen Prozess auf. Ohne /proc (macOS) os.kill-Fallback.
    tote PID, Wiederverwendung, fehlende/ungültige PID → False."""
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_i <= 0:
        return False
    try:
        with open(os.path.join("/proc", str(pid_i), "cmdline"), "rb") as fh:
            raw_text = fh.read()
        return b"run_report" in raw_text
    except FileNotFoundError:
        # Prozess weg — oder kein /proc (macOS): dann Signal-0-Fallback.
        try:
            os.kill(pid_i, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True      # lebt (fremder Nutzer), aber nicht als run_report erkennbar
        except OSError:
            return False
        return True
    except PermissionError:
        return False         # existiert, gehört anderem Nutzer → nicht unser run_report
    except OSError:
        return False


def wait_for_predecessor(predecessor, project):
    """Blockiert, bis alle Vorgänger-Tasks (dasselbe Projekt) DONE sind; Poll 1 s.

    Rückgabe: None (alle DONE) oder (name, grund, art) mit art „fehlend" (kein run.json →
    sofortiger Fehler, kein Warten) bzw. „gescheitert" (→ Task wird übersprungen)."""
    open_items = list(predecessor)
    while open_items:
        remaining = []
        for name in open_items:
            record = read_run_json(run_json_path(project, name))
            if record is None:
                return name, f"Vorgänger {name} hat kein lesbares run.json (.orchestra/{name}/run.json fehlt)", "missing"
            status = str(record.get("status") or "")
            if status == "DONE":
                continue
            if status in ("waiting", "running"):
                if pid_alive(record.get("pid")):
                    remaining.append(name)      # lebt noch: weiterschauen
                    continue
                return name, f"Vorgänger {name} ist nicht mehr aktiv (PID tot oder wiederverwendet) — gilt als gescheitert", "failed"
            return name, f"Predecessor {name} ended with {status}", "failed"
        open_items = remaining
        if open_items:
            time.sleep(1)
    return None


def fetch_project_slot(project):
    """Hält einen Platz für einen von höchstens ORCHESTRA_MAX_WORKERS (Standard 1)
    gleichzeitigen Läufen DIESES Projekts: run_worker.acquire_slot mit einem
    projekt-eigenen State-Unterordner (<state>/projekte/<sha256(abspath)[:16]>/slots).
    Der Descriptor bleibt bis zum Prozessende offen (flock fällt mit dem Prozess).
    Rückgabe: fd oder None — ist der State-Ordner nicht anlegbar (z. B. schreibgeschützt),
    gibt es kein Limit, der Lauf läuft trotzdem."""
    try:
        import run_worker   # lazy: run_worker importiert run_report auf Modul-Ebene → kein Zyklus
        max_workers = orch_config.validate(orch_config.load_config(project), "workers.max_parallel")
        state = os.environ.get("ORCHESTRA_STATE_DIR") or os.path.expanduser(run_worker.STATE_DIR_DEFAULT)
        key = hashlib.sha256(os.path.abspath(project).encode("utf-8")).hexdigest()[:16]
        base_dir = os.path.join(state, "projekte", key)
        stop_event = threading.Event()       # Signale töten den Prozess ohnehin (siehe _signale)
        with contextlib.redirect_stdout(sys.stderr):   # „wartet auf Platz“ ist Info, kein Bericht
            fd = run_worker.acquire_slot(max_workers, base_dir, stop_event)
        return fd if fd is not None and fd >= 0 else None
    except Exception:
        return None


def master_line(setting, begin_ms):
    """Betriebsart und was der Master seit Beginn dieses Laufs neu gelesen hat (ohne Cache), sofern messbar."""
    art = orch_config.validate(setting, "master.mode")
    line = f"Betriebsart: {art}"
    log = run_log._find_master_log(os.environ.get("CLAUDE_CODE_SESSION_ID"))
    if not log:
        return line
    try:
        from claude_log import claude_log_stats
        new = claude_log_stats(log, begin_ms, float("inf"))["new"]
    except Exception:
        return line
    line += f" | Master hat währenddessen {new} Token neu gelesen"
    budget = orch_config.validate(setting, "master.budget_tokens")
    if art == "ausgewogen":
        line += f" (Budget {budget})" + (": überschritten, bis zum nächsten Bericht nur noch vergeben und abnehmen" if new > budget else "")
    return line


def _install_signals(feedback):
    """SIGTERM/SIGINT/SIGHUP: run.json mit Endstatus schreiben, dann das Signal mit
    Standard-Verarbeitung erneut senden (Todessemantik wie bisher: Exit 128+Signum)."""
    def handler(signum, _frame):
        feedback(signum)
        try:
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)
        except (OSError, ValueError):
            pass
    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, handler)
        except (OSError, ValueError):
            pass


# ---------------------------------------------------------------------------
# Hauptablauf
# ---------------------------------------------------------------------------

def main(argv):
    if len(argv) < 4:
        print("usage: run_report.py <rolle> <task> <brief-datei> "
              "[--check \"<befehl>\"] [--output <datei>] [--retries N] [--timeout S] "
              "[--after <task>[,<task>]] --orchestra <pfad>",
              file=sys.stderr)
        return 2
    role, task, brief_file = argv[1], argv[2], argv[3]
    check_cmd = None
    retries = 2
    timeout = None      # Sekunden; ohne --timeout aus workers.timeout_minutes
    orchestra_bin = None
    output = None
    predecessor = []
    i = 4
    while i < len(argv):
        arg = argv[i]
        if arg == "--check" and i + 1 < len(argv):
            check_cmd = argv[i + 1]; i += 2
        elif arg == "--retries" and i + 1 < len(argv):
            try:
                retries = max(0, int(argv[i + 1]))
            except ValueError:
                retries = 2
            i += 2
        elif arg == "--timeout" and i + 1 < len(argv):
            try:
                timeout = argv[i + 1]
            except Exception:
                timeout = None
            i += 2
        elif arg == "--output" and i + 1 < len(argv):
            output = argv[i + 1]; i += 2
        elif arg == "--orchestra" and i + 1 < len(argv):
            orchestra_bin = argv[i + 1]; i += 2
        elif arg == "--after":
            if i + 1 >= len(argv):
                print("run: --after braucht einen Wert: <task>[,<task>]", file=sys.stderr)
                return 2
            names = [n.strip() for n in argv[i + 1].split(",") if n.strip()]
            for name in names:
                if not NAME_OK.match(name):
                    print(f"run: ungültiger Vorgänger-Name: {name} "
                          "(nur a-z 0-9 _ -, max 41 Zeichen)", file=sys.stderr)
                    return 2
                if name == task:
                    print("run: --after: Task hängt an sich selbst", file=sys.stderr)
                    return 2
            predecessor = list(dict.fromkeys(names))   # Duplikate raus, Reihenfolge bleibt
            i += 2
        else:
            print(f"run: unbekannte Option: {arg}", file=sys.stderr)
            return 2
    if orchestra_bin is None or not os.path.exists(orchestra_bin):
        # $0 war nur ein Name aus dem PATH (oder fehlt): über PATH suchen.
        orchestra_bin = shutil.which(orchestra_bin or "orchestra") or "orchestra"
    else:
        orchestra_bin = os.path.realpath(orchestra_bin)

    project = os.getcwd()
    setting = orch_config.load_config(project)
    if timeout is None:
        timeout = orch_config.validate(setting, "workers.timeout_minutes") * 60
    dir_ = os.path.join(project, ".orchestra", task)
    os.makedirs(dir_, exist_ok=True)
    brief_path = os.path.join(dir_, "brief.md")
    original_brief = read_text(brief_file) or read_text(os.path.join(dir_, "task.md"))
    if not original_brief:
        print(f"orchestra: Auftrag ist leer: {brief_file}", file=sys.stderr)
        return 2

    so_far = read_run_json(run_json_path(project, task)) or {}
    if so_far.get("status") in ("waiting", "running") and pid_alive(so_far.get("pid")):
        print(f"orchestra: Task {task} is already running (cancel: orchestra cancel {task})", file=sys.stderr)
        return 2

    # run.json: dieser Lauf steht in Wartung (pid = run_report selbst). Ein Signal darf
    # keinen „läuft“-Eintrag mit scheinbar lebender PID hinterlassen.
    def _handle_signal(signum):
        write_run_json(project, task, dict(
            status=f"ABGEBROCHEN (Signal {signum})", pid=os.getpid(), worker_time=time.time(),
            predecessor=predecessor or None))
    _install_signals(_handle_signal)

    def _cancel(_signum, _frame):   # SIGUSR1 von `orchestra cancel`: kein Neustart, keine Abnahme
        write_run_json(project, task, dict(
            status="CANCELLED", pid=os.getpid(), worker_time=time.time(), predecessor=predecessor or None))
        if running_acceptance is not None:
            try:
                os.killpg(running_acceptance.pid, signal.SIGTERM)
            except OSError:
                pass
        print(f"ORCHESTRA_CANCELLED {task}", flush=True)
        os._exit(5)
    signal.signal(signal.SIGUSR1, _cancel)
    write_run_json(project, task, dict(
        status="waiting", pid=os.getpid(), worker_time=time.time(), predecessor=predecessor or None))

    # --after: auf die Vorgänger-Tasks warten; erst starten, wenn alle DONE sind.
    if predecessor:
        result = wait_for_predecessor(predecessor, project)
        if result is not None:
            name, reason, art = result
            if art == "missing":
                print(f"orchestra: {reason}", file=sys.stderr)
                return 2
            print(f"ORCHESTRA_SKIPPED {task}")
            print(f"{task} wurde nicht gestartet: {reason}")
            write_run_json(project, task, dict(
                status="SKIPPED", pid=os.getpid(), worker_time=time.time(),
                predecessor=predecessor, reason=reason))
            return 6

    if output:   # die verlangte Datei gehört zur Abnahme: fehlt sie, bessert der Worker nach
        file = shlex.quote(output)
        is_missing = shlex.quote(f"Result file missing or empty: {os.path.join(project, output)}")
        check_code = f"test -s {file} || {{ echo {is_missing}; exit 1; }}"
        check_cmd = f"{check_code}; {check_cmd}" if check_cmd else check_code

    git = GitState(project)
    # Vorher-Snapshot und Worker-Limit erst, wenn die Aufgabe wirklich beginnt (nach
    # Vorgänger-Warten und Slot-Holung): Ein wartender Lauf soll kein Zeitlimit verbrauchen
    # und den alten Stand nicht vorwegnehmen.
    slot_fd = fetch_project_slot(project)   # bleibt bis Prozessende offen (flock)
    before_tree = git.snapshot()
    begin_ms = int(time.time() * 1000)
    write_run_json(project, task, dict(
        status="running", pid=os.getpid(), worker_time=time.time(), predecessor=predecessor or None))

    max_attempts = 1 + retries
    attempts = 0
    status = None
    check_rc = None
    brief_current = original_brief
    old_pid = None
    crash_restarted = False

    last_id = run_log.run_info(dir_).get("id")

    def log_result(result, acceptance="none"):
        """`result` zum gerade beendeten Versuch; ohne neue Lauf-ID (Worker nie gestartet) nichts."""
        nonlocal last_id
        run_id = run_log.run_info(dir_).get("id")
        if run_id and run_id != last_id:
            last_id = run_id
            run_log.append(None, dict(run_log.event(run_id, "result", task),
                                            status=result, acceptance=acceptance))

    for try_no in range(1, max_attempts + 1):
        # Vor einem automatischen Neustart das alte Pane schließen (Herdr); Fehler ignorieren.
        if attempts:
            close_pane(dir_)
        with open(brief_path, "w", encoding="utf-8") as fh:
            fh.write(brief_current)
        old_pid = old_pid_of(dir_)
        start_worker(orchestra_bin, role, task, brief_path, project, try_no, output)
        attempts += 1
        if wait_for_new_pid(dir_, old_pid) is None:
            status = "FAILED"
            log_result(status)
            break
        wait_for_slot(dir_)
        status = wait_for_finish(orchestra_bin, task, timeout)
        if status == "DONE":
            if check_cmd is None:
                log_result(status)
                break
            wait_pid_dead(old_pid_of(dir_))   # erst prüfen und nachbessern, wenn der Worker ganz beendet ist
            check_rc = run_check(check_cmd, project, dir_)
            if check_rc == 0:
                log_result(status, "ok")
                break
            if try_no < max_attempts:
                log_result(status, "error")
                # Rückmeldung ersetzt die vorige: Auftrag neu aufbauen, Worker neu starten.
                brief_current = feedback_brief(original_brief, check_cmd, check_rc,
                                               os.path.join(dir_, "check.txt"), try_no)
                continue
            status = "CHECK_FAILED"
            log_result(status, "error")
            break
        log_result(status)
        if status == "FAILED" and not crash_restarted and try_no < max_attempts:
            # Abgebrochen (z. B. Antwort am Ausgabelimit abgeschnitten): einmal am Handoff fortsetzen lassen.
            crash_restarted = True
            wait_pid_dead(old_pid_of(dir_))
            brief_current = brief_current.rstrip("\n") + (
                f"\n\n## Hinweis: Der vorige Lauf ist abgebrochen\n\nLetzte Ausgabe: {last_log_line(dir_)}\n\n"
                "Prüfe zuerst mit `git status` und `git diff`, was schon erledigt ist, und setze dort in kleinen Schritten fort.\n")
            continue
        # BLOCKED / TIMEOUT / wiederholt FAILED: kein automatischer Neustart.
        break

    if status == "DONE" and check_cmd is not None and check_rc != 0:
        status = "CHECK_FAILED"

    # Nachabschluss des Aufsichtsprozesses abwarten, damit stats.json vollständig ist.
    if status in ("DONE", "FAILED", "BLOCKED"):
        wait_pid_dead(old_pid_of(dir_))

    # Nachher-Stand erst nach dem letzten Lauf erheben.
    after_tree = git.snapshot()
    warnings = compute_warnings(git, before_tree, after_tree)
    changed = None
    if git.enabled and before_tree and after_tree:
        entries = [(a, d, p) for a, d, p in git.numstat(before_tree, after_tree)
                   if not p.startswith(".orchestra/")]
        entries.sort(key=lambda e: e[2])
        changed = entries[:MAX_CHANGED_ENTRIES]

    check_line = "Abnahme: keine"
    check_tail_lines = []
    if check_cmd is not None:
        if status == "FAILED" and log_exists(dir_):
            # Der Worker brach ab, seine Arbeit kann trotzdem brauchbar sein: Abnahme nur zur Information.
            rc = run_check(check_cmd, project, dir_)
            check_line = f"Abnahme am abgebrochenen Stand: {'OK' if rc == 0 else 'ERROR'} ({check_cmd})"
            if rc:
                check_tail_lines = read_text(os.path.join(dir_, "check.txt")).splitlines()[-CHECK_TAIL_LINES:]
        elif status == "CHECK_FAILED":
            check_line = f"Abnahme: ERROR ({check_cmd})"
            check_tail_lines = read_text(os.path.join(dir_, "check.txt")).splitlines()[-CHECK_TAIL_LINES:]
        elif status == "DONE":
            check_line = f"Abnahme: OK ({check_cmd})"
        else:
            check_line = f"Abnahme: nicht ausgeführt ({check_cmd})"

    extra_note = f"Abbruch: {last_log_line(dir_)}" if status == "FAILED" else None
    if status == "TIMEOUT":
        extra_note = ("Hinweis: Der Worker läuft weiter (orchestra wait ist in das Timeout "
                      f"gelaufen). Mitlesen: orchestra watch {task}")

    if output:
        try:
            file_size = os.path.getsize(os.path.join(project, output))
        except OSError:
            file_size = 0
        if file_size:
            line = f"Ergebnisdatei: {output} ({file_size} Bytes{'' if status == 'DONE' else ', Teilergebnis'})"
        else:
            line = f"Ergebnisdatei: {output} fehlt oder ist leer"
            if status == "DONE":
                warnings = list(warnings or []) + [line]
        extra_note = f"{extra_note}\n{line}" if extra_note else line

    stats = load_stats(dir_)
    report = build_report(STATUS_FIRST_LINE[status](task), attempts, stats,
                          check_line, check_tail_lines, warnings, changed,
                          read_text(os.path.join(dir_, "handoff.md")),
                          os.path.join(dir_, "handoff.md"), extra_note)
    # Erst jetzt gilt der Lauf als beendet: Nachfolger (--after) starten nach Abnahme und Nachher-Stand.
    write_run_json(project, task, dict(
        status=status, pid=os.getpid(), worker_time=time.time(), predecessor=predecessor or None))
    print(report)
    print(master_line(orch_config.load_config(project), begin_ms))   # neu laden: die Betriebsart kann gewechselt haben
    if status != "DONE":
        try:
            from improvement import trigger
            hint = trigger(os.environ.get("CLAUDE_CODE_SESSION_ID"))
        except Exception:
            hint = None   # die Auswertung darf nie einen Lauf scheitern lassen
        if hint:
            print(hint)
    if setting.values["services.memory"] != "none":
        print(MEMORY_NOTE)

    if status == "DONE":
        close_pane(dir_)   # nach DONE das Pane schließen (Fehler ignorieren), sonst stehen lassen
    return STATUS_EXIT[status]


if __name__ == "__main__":
    sys.exit(main(sys.argv))