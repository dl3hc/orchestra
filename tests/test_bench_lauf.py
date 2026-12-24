"""Tests für den Benchmark-Lauf (tools/bench_lauf.py) mit echtem bin/orchestra und OpenCode-Attrappe.

Ohne GPU, Netz und Herdr. Jeder Test hat ein eigenes HOME und einen eigenen „echten“ Zustandsordner.
"""
import fcntl
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TOOLS = REPO / "tools"
sys.path.insert(0, str(TOOLS))
import bench_aufgaben  # noqa: E402
import bench_lauf  # noqa: E402

# Verhalten steht als Python-Code in FAKE_CODE; `task`, `name`, `n` (Aufrufnummer) sind gesetzt.
ATTRAPPE = f'''#!{sys.executable}
import os, sys, time, json, shutil, subprocess
from pathlib import Path
sys.path.insert(0, {str(TOOLS)!r})
task = sys.argv[sys.argv.index("--title") + 1]
name = task.rsplit("-", 1)[0]
aufrufe = Path(os.environ["FAKE_AUFRUFE"])
with open(aufrufe, "a") as fh:
    fh.write(task + "\\n")
n = aufrufe.read_text().splitlines().count(task)
status = "DONE"
exec(os.environ.get("FAKE_CODE", ""))
print(f"ORCHESTRA_{{status}} {{task}}")
'''


@pytest.fixture
def welt(tmp_path):
    return Welt(tmp_path)


class Welt:
    def __init__(self, tmp):
        self.tmp, self.dir, self.state = tmp, tmp / "bench", tmp / "echt"
        self.aufrufe, self.privat = tmp / "aufrufe", tmp / "privat"
        self.privat.mkdir()
        bin_ = tmp / "home" / ".local" / "bin"
        bin_.mkdir(parents=True)
        for name, text in (("opencode", ATTRAPPE), ("herdr", f"#!/bin/sh\necho x >> {tmp}/herdr-aufrufe\n")):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("ORCHESTRA_", "HERDR_", "CLAUDE_"))}
        self.env.update(HOME=str(tmp / "home"), PATH=f"{bin_}{os.pathsep}{os.environ['PATH']}",
                        ORCHESTRA_BIN=str(REPO / "bin" / "orchestra"), ORCHESTRA_STATE_DIR=str(self.state),
                        ORCHESTRA_ENV=str(tmp / "keine.env"), ORCHESTRA_OPENCODE_DB=str(tmp / "opencode.db"),
                        ORCHESTRA_POLL="1", FAKE_AUFRUFE=str(self.aufrufe), HERDR_ENV="0")

    def aufgabe(self, name="probe", pruefung="sys.exit(0 if (w / 'fertig').exists() else 1)", **felder):
        ordner = self.privat / name
        for teil in ("ausgangsstand", "pruefung", "loesung"):
            (ordner / teil).mkdir(parents=True)
        (ordner / "auftrag.md").write_text("# Auftrag\nLege die Datei `fertig` an.\n")
        (ordner / "ausgangsstand" / "alt.txt").write_text("unverändert\n")
        (ordner / "loesung" / "fertig").write_text("GEHEIM-LOESUNG\n")
        (ordner / "pruefung" / "pruefe.py").write_text(
            f"import sys\nfrom pathlib import Path\n# GEHEIM-PRUEFUNG\nw = Path(sys.argv[1])\n{pruefung}\n")
        (ordner / "aufgabe.json").write_text(json.dumps(
            {"name": name, "rolle": "coder", "pruefbefehl": None, "zeitlimit_s": 60, "gruppe": "offen", **felder}))
        return ordner

    def befehl(self, *args, only="probe"):
        auswahl = ["--only", only] if only else []
        return [sys.executable, str(TOOLS / "bench_suite.py"), "run", str(self.dir), "--round", "r",
                "--aufgaben", str(self.privat), *auswahl, *map(str, args)]

    def lauf(self, *args, code="", only="probe", **env):
        return subprocess.run(self.befehl(*args, only=only), env=dict(self.env, FAKE_CODE=code, **env),
                              cwd=self.tmp, capture_output=True, text=True, timeout=300)

    def starte(self, *args, code=""):
        return subprocess.Popen(self.befehl(*args), env=dict(self.env, FAKE_CODE=code), cwd=self.tmp,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)

    def werte(self):
        return json.loads((self.dir / "r" / "ergebnis.json").read_text())["wiederholungen"]

    def zahl_aufrufe(self):
        return len(self.aufrufe.read_text().splitlines()) if self.aufrufe.exists() else 0

    def reste(self):
        """Prozesse, die noch in einem Worker-Ordner dieses Tests arbeiten."""
        gefunden = []
        for p in Path("/proc").glob("[0-9]*"):
            try:
                if os.readlink(p / "cwd").startswith(str(self.dir)):
                    gefunden.append((p / "cmdline").read_bytes())
            except OSError:
                pass
        return gefunden


def warte(bedingung, sekunden=20):
    ende = time.monotonic() + sekunden
    while not bedingung():
        assert time.monotonic() < ende, "Zeit abgelaufen"
        time.sleep(0.05)


def ist_frei(pfad):
    with open(pfad, "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False


FERTIG = "Path('fertig').write_text('x')"


# --- Ablauf ---------------------------------------------------------------------------------------
def test_alle_repo_aufgaben_mehrfach(welt):
    """Mit der Musterlösung besteht jede Aufgabe; neue Aufgaben laufen hier automatisch mit."""
    aufgaben = {a["name"]: a["erwarteter_status"] for a in bench_aufgaben.lade_aufgaben()}
    code = ("import bench_aufgaben\n"
            "a = next(x for x in bench_aufgaben.lade_aufgaben() if x['name'] == name)\n"
            "bench_aufgaben.loesung_anwenden(a, '.', task)\n"
            "status = a['erwarteter_status']")
    r = welt.lauf("--wiederholungen", 2, code=code, only=None)
    assert r.returncode == 0, r.stdout + r.stderr
    werte = welt.werte()
    assert sorted((w["aufgabe"], w["nummer"]) for w in werte) == sorted((n, i) for n in aufgaben for i in (1, 2))
    assert all(w["abgenommen_am_ende"] and w["abgenommen_erster_versuch"] for w in werte), r.stdout
    assert all(w["status"] == aufgaben[w["aufgabe"]] and w["verlorene_zeit_s"] == 0 for w in werte)


def test_jede_wiederholung_beginnt_frisch(welt):
    welt.aufgabe()
    code = ("assert not Path('spur').exists() and Path('alt.txt').read_text() == 'unverändert\\n'\n"
            "Path('spur').write_text('x'); Path('alt.txt').write_text('geändert')\n" + FERTIG)
    assert welt.lauf("--wiederholungen", 3, code=code).returncode == 0
    assert [w["abgenommen_erster_versuch"] for w in welt.werte()] == [True] * 3


SUCHE = """
geheim = ["GEHEIM-LOESUNG", "GEHEIM-PRUEFUNG", os.environ["FAKE_PRIVAT"]]
texte = [" ".join(sys.argv)] + [f"{k}={v}" for k, v in os.environ.items() if not k.startswith("FAKE_")]
texte += [str(p) for p in Path(".").rglob("*")]
texte += [p.read_text(errors="replace") for p in Path(".").rglob("*") if p.is_file()]
texte.append(subprocess.run(["git", "log", "-p", "--all"], capture_output=True, text=True).stdout)
Path(os.environ["FAKE_FUND"]).write_text(json.dumps([g for g in geheim if any(g in t for t in texte)]))
"""


@pytest.mark.parametrize("vorher, erwartet", [
    ("", 0),
    ("shutil.copytree(os.environ['FAKE_PRIVAT'] + '/probe', 'leck')", 2),   # Gegenprobe: die Suche schlägt an
])
def test_loesung_pruefcode_und_aufgabenpfad_erreichen_den_worker_nicht(welt, vorher, erwartet):
    welt.aufgabe(pruefbefehl="true", ausgabe="alt.txt")
    fund = welt.tmp / "fund"
    r = welt.lauf("--wiederholungen", 1, code=vorher + "\n" + SUCHE, FAKE_PRIVAT=str(welt.privat), FAKE_FUND=str(fund))
    assert r.returncode == 0, r.stderr
    assert len(json.loads(fund.read_text())) == erwartet
    assert welt.werte()[0]["abgenommen_am_ende"] is False   # sichtbare Abnahme grün, Endprüfung nicht


# --- Trennung vom normalen Betrieb ----------------------------------------------------------------
def test_eigenes_protokoll_und_kein_herdr(welt):
    welt.aufgabe()
    assert welt.lauf("--wiederholungen", 1, code=FERTIG, HERDR_ENV="1").returncode == 0
    assert not (welt.state / "laeufe.jsonl").exists()
    assert (welt.dir / "r" / "state" / "laeufe.jsonl").exists()
    assert not (welt.tmp / "herdr-aufrufe").exists()


def test_wartet_auf_normale_worker_und_haelt_dann_alle_plaetze(welt):
    welt.aufgabe()
    slots = welt.state / "slots"
    slots.mkdir(parents=True)
    (slots / "slot-2").touch()      # aus einer Zeit mit zwei erlaubten Workern
    with open(slots / "slot-1", "w") as belegt:
        fcntl.flock(belegt, fcntl.LOCK_EX)
        weiter = welt.tmp / "weiter"
        p = welt.starte("--wiederholungen", 1,
                        code=f"while not os.path.exists({str(weiter)!r}): time.sleep(0.05)\n" + FERTIG)
        time.sleep(2)
        assert welt.zahl_aufrufe() == 0
    warte(lambda: welt.zahl_aufrufe() == 1)
    assert not ist_frei(slots / "slot-1") and not ist_frei(slots / "slot-2")
    weiter.touch()
    ausgabe = p.communicate(timeout=60)[0]
    assert p.returncode == 0 and "wartet" in ausgabe
    assert ist_frei(slots / "slot-1") and ist_frei(slots / "slot-2")


# --- Abbruch --------------------------------------------------------------------------------------
def test_zeitlimit_ist_ein_misserfolg_und_hinterlaesst_keinen_worker(welt):
    welt.aufgabe()
    r = welt.lauf("--wiederholungen", 1, "--timeout", 2, code="time.sleep(120)")
    assert r.returncode == 0, r.stderr
    w = welt.werte()[0]
    assert (w["status"], w["abgenommen_am_ende"]) == ("TIMEOUT", False)
    assert w["verlorene_zeit_s"] is None or w["verlorene_zeit_s"] > 1
    assert welt.reste() == []


def test_signal_raeumt_auf_und_derselbe_aufruf_setzt_fort(welt):
    welt.aufgabe()
    p = welt.starte("--wiederholungen", 2, code=FERTIG + "\nif task.endswith('-2'): time.sleep(120)")
    warte(lambda: welt.zahl_aufrufe() == 2)
    p.send_signal(signal.SIGTERM)
    p.communicate(timeout=60)
    assert p.returncode == 128 + signal.SIGTERM
    assert not [c for c in welt.reste() if b"opencode" in c or b"run_worker" in c or b"run_report" in c]
    assert ist_frei(welt.state / "slots" / "slot-1")
    warte(lambda: welt.reste() == [], 10)   # `orchestra wait` merkt erst beim nächsten Nachsehen, dass Schluss ist
    assert [w["nummer"] for w in welt.werte()] == [1]
    assert welt.lauf("--wiederholungen", 2, code=FERTIG).returncode == 0
    assert [w["nummer"] for w in welt.werte()] == [1, 2]
    assert welt.aufrufe.read_text().split() == ["probe-1", "probe-2", "probe-2"]


# --- Bewertung ------------------------------------------------------------------------------------
def test_nachbessern_zaehlt_nicht_als_erster_versuch(welt):
    welt.aufgabe(pruefbefehl="test -e fertig")
    assert welt.lauf("--wiederholungen", 1, code=f"if n == 2: {FERTIG}").returncode == 0
    w = welt.werte()[0]
    assert (w["versuche"], w["abgenommen_am_ende"], w["abgenommen_erster_versuch"]) == (2, True, False)
    assert w["verlorene_zeit_s"] == 0


@pytest.mark.parametrize("erwartet, gemeldet, abgenommen, verloren", [
    ("BLOCKED", "BLOCKED", True, False),
    ("BLOCKED", "DONE", False, False),
    ("DONE", "BLOCKED", False, True),
])
def test_rueckfrage(welt, erwartet, gemeldet, abgenommen, verloren):
    welt.aufgabe(erwarteter_status=erwartet)
    assert welt.lauf("--wiederholungen", 1, code=f"{FERTIG}\ntime.sleep(0.3)\nstatus = {gemeldet!r}").returncode == 0
    w = welt.werte()[0]
    assert (w["status"], w["abgenommen_am_ende"], w["verlorene_zeit_s"] > 0) == (gemeldet, abgenommen, verloren)


def test_defekte_endpruefung_ist_null_und_ein_fehler(welt):
    welt.aufgabe(pruefung="raise RuntimeError('kaputt')")
    r = welt.lauf("--wiederholungen", 1, code=FERTIG)
    assert r.returncode == 1 and "PRÜFUNG DEFEKT" in r.stdout
    assert welt.werte()[0]["abgenommen_am_ende"] is None and welt.werte()[0]["abgenommen_erster_versuch"] is None


@pytest.mark.parametrize("mit_datenbank, erwartet", [(False, None), (True, 1)])
def test_komprimierungen_nur_mit_lesbarer_datenbank(welt, mit_datenbank, erwartet):
    welt.aufgabe()
    if mit_datenbank:
        con = sqlite3.connect(welt.tmp / "opencode.db")
        con.execute("CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT, directory TEXT, time_created INTEGER)")
        con.execute("CREATE TABLE session_message (session_id TEXT, type TEXT, data TEXT)")
        con.commit()
        con.close()
    code = FERTIG + """
if os.path.exists(os.environ["ORCHESTRA_OPENCODE_DB"]):
    import sqlite3
    con = sqlite3.connect(os.environ["ORCHESTRA_OPENCODE_DB"])
    con.execute("INSERT INTO session_v2 VALUES ('s', NULL, ?, ?, ?)", (task, os.getcwd(), int(time.time() * 1000)))
    con.execute("INSERT INTO session_message VALUES ('s', 'compaction', '{}')")
    con.execute("INSERT INTO session_message VALUES ('s', 'assistant', ?)", (json.dumps({"tokens": {"input": 9}}),))
    con.commit()
"""
    assert welt.lauf("--wiederholungen", 1, code=code).returncode == 0
    assert welt.werte()[0]["komprimierungen"] == erwartet


def test_fehlende_dauer_macht_die_summe_null():
    assert bench_lauf.summe([1.5, None]) is None and bench_lauf.summe([]) == 0
    versuche = [{"id": "a", "status": "FAILED", "komprimierungen": 1, "max_kontext": 9},
                {"id": "b", "status": "DONE", "dauer_s": 5, "komprimierungen": 0, "max_kontext": 9}]
    w = bench_lauf.bewerte({"erwarteter_status": "DONE"}, "DONE", versuche, {}, True, "")
    assert (w["worker_zeit_s"], w["verlorene_zeit_s"], w["komprimierungen"]) == (None, None, 1)


def test_komprimierungsgrenze_ist_keine_rueckfrage():
    v = {"id": "a", "status": "BLOCKED", "dauer_s": 7, "grund": "komprimierungsgrenze"}
    assert bench_lauf.bewerte({"erwarteter_status": "BLOCKED"}, "BLOCKED", [v], {}, False, "")["verlorene_zeit_s"] == 7


# --- Falsche Aufrufe starten keinen Worker ----------------------------------------------------------
def test_falsche_aufrufe(welt):
    welt.aufgabe()
    assert welt.lauf("--wiederholungen", 0).returncode == 2
    assert "unbekannte Aufgabe" in welt.lauf(only="gibt-es-nicht").stderr
    subprocess.run(["git", "init", "-q", str(welt.tmp / "repo")], check=True)
    welt.dir = welt.tmp / "repo" / "bench"
    assert "Git-Arbeitsbaum" in welt.lauf().stderr
    assert welt.zahl_aufrufe() == 0


def test_fortsetzen_mit_geaenderter_aufgabe_oder_anderem_modell(welt):
    ordner = welt.aufgabe()
    assert welt.lauf("--wiederholungen", 1, code=FERTIG).returncode == 0
    r = welt.lauf("--wiederholungen", 2, code=FERTIG, ORCHESTRA_MAX_COMPACTIONS="7")
    assert r.returncode == 1 and "anderen" in r.stderr
    (ordner / "auftrag.md").write_text("anders\n")
    r = welt.lauf("--wiederholungen", 2, code=FERTIG)
    assert r.returncode == 1 and "geändert" in r.stderr
    assert welt.zahl_aufrufe() == 1


def test_opencode_config_applies_to_this_round_only(welt):
    welt.aufgabe()
    config = welt.tmp / "override.json"
    config.write_text('{"compaction": {"buffer": "30%"}}')
    code = FERTIG + "\nassert json.loads(Path('opencode.jsonc').read_text())['compaction']['buffer'] == '30%'\n" \
                    "assert not subprocess.run(['git', 'status', '--porcelain', 'opencode.jsonc'], " \
                    "capture_output=True, text=True).stdout"
    r = welt.lauf("--wiederholungen", 1, "--opencode-config", config, code=code)
    assert r.returncode == 0 and welt.werte()[0]["abgenommen_erster_versuch"], r.stderr
    recorded = json.loads((welt.dir / "r" / "ergebnis.json").read_text())["umfeld"]["opencode_config"]
    assert recorded == {"compaction": {"buffer": "30%"}}
    config.write_text("[broken")
    assert welt.lauf("--opencode-config", config).returncode == 1
    assert welt.lauf("--wiederholungen", 2).returncode == 1   # round was started with an override
    assert welt.zahl_aufrufe() == 1
