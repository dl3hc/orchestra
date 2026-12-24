"""Benchmark-Lauf über `orchestra run` (bench_suite.py run, Standardweg).

Jede Wiederholung bekommt einen frischen Worker-Ordner aus `ausgangsstand/`, läuft mit eigenem
ORCHESTRA_STATE_DIR und wird danach von einer Endprüfung außerhalb des Worker-Ordners bewertet.
Aufgabenformat, Lader und Endprüfung: tools/bench_aufgaben.py.

Ablage in DIR/<runde>/: ergebnis.json, state/ (Laufprotokoll), arbeit/<aufgabe>-<nummer>/.

GPU-Schutz: Der eigene state hat eigene Worker-Plätze. Deshalb hält der Benchmark während jeder
Wiederholung alle Plätze des echten state; normale Worker warten so lange und kommen zwischen zwei
Wiederholungen an die Reihe. HERDR_ENV=0 ist Pflicht: Ein Herdr-Pane erbt die Umgebung nicht, der
Worker nähme den echten state und wartete dort auf den vom Benchmark gehaltenen Platz.

Nicht Messbares ist None (JSON: null), nie 0. Nur Python-Standardbibliothek.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import ablauf
import bench_aufgaben
import konfig
import laufprotokoll
import run_report

FORMAT = 1
RUNDE_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,60}$")


class LaufFehler(Exception):
    """Der Benchmark selbst ist gescheitert (nicht die Aufgabe)."""


class Abbruch(BaseException):
    """Signal an den Benchmark; BaseException, damit kein `except Exception` es schluckt."""


# ---------------------------------------------------------------------------
# Umfeld
# ---------------------------------------------------------------------------
def _git(ordner, *args):
    r = subprocess.run(["git", "-C", str(ordner), *args], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def pruefe_zielordner(dir_: Path) -> None:
    """Im Git-Arbeitsbaum sähe der Worker fremde Dateien, im Orchestra-Repo die Lösungen."""
    vorhanden = dir_
    while not vorhanden.exists():
        vorhanden = vorhanden.parent
    if (_git(vorhanden, "rev-parse", "--is-inside-work-tree") == "true"
            or dir_.is_relative_to(Path(__file__).resolve().parents[1])):
        raise LaufFehler(f"{dir_} liegt in einem Git-Arbeitsbaum; Ergebnisordner außerhalb wählen")


def orchestra_stand(orchestra: str) -> str | None:
    """Commit des tatsächlich gemessenen Orchestra, mit Zusatz bei uncommitteten Änderungen."""
    pfad = shutil.which(orchestra)
    if not pfad:
        raise LaufFehler(f"orchestra nicht gefunden: {orchestra}")
    repo = Path(pfad).resolve().parent
    commit = _git(repo, "rev-parse", "HEAD")
    return commit + "-geaendert" if commit and _git(repo, "status", "--porcelain") else commit


def read_opencode_config(path: str | None) -> str | None:
    """Text of an OpenCode config that overrides the installed one for this round only."""
    if path is None:
        return None
    try:
        text = Path(path).read_text(encoding="utf-8")
        if not isinstance(json.loads(text), dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError) as exc:
        raise LaufFehler(f"--opencode-config {path}: {exc}") from exc
    return text


def messumfeld(orchestra: str, rolle: str | None, opencode_config: str | None) -> dict:
    einstellung = konfig.lade(None)
    namen = [n for n in konfig.SCHEMA if n == "workers.model" or re.fullmatch(r"workers\.roles\.\w+\.model", n)]
    return {"orchestra": orchestra_stand(orchestra),
            "modelle": {n: konfig.gueltig(einstellung, n) for n in namen},
            "kontext": konfig.gueltig(einstellung, "workers.context"),
            "max_komprimierungen": konfig.gueltig(einstellung, "workers.max_compactions"),
            "rolle_erzwungen": rolle,
            "opencode_config": json.loads(opencode_config) if opencode_config else None}


def aufgaben_stand(aufgabe: dict) -> str:
    """Prüfsumme des Aufgabenordners: Geänderte Aufgaben sind nicht mehr vergleichbar."""
    h = hashlib.sha256()
    for pfad in sorted(p for p in aufgabe["ordner"].rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        h.update(str(pfad.relative_to(aufgabe["ordner"])).encode() + b"\0" + pfad.read_bytes() + b"\0")
    return h.hexdigest()[:16]


@contextlib.contextmanager
def echte_plaetze(state_dir: str):
    """Alle Worker-Plätze des echten state halten; wartet, solange normale Arbeit läuft."""
    ordner = Path(state_dir) / "slots"
    ordner.mkdir(parents=True, exist_ok=True)
    nummern = [int(p.name[5:]) for p in ordner.glob("slot-*") if p.name[5:].isdigit()]
    anzahl = max([konfig.gueltig(konfig.lade(None), "workers.max_parallel"), *nummern])
    handles, gemeldet = [], False
    try:
        for i in range(1, anzahl + 1):   # feste Reihenfolge: zwei Benchmarks sperren sich nicht gegenseitig
            fd = os.open(ordner / f"slot-{i}", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o666)
            handles.append(fd)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if not gemeldet:
                        print("bench: wartet, bis die laufenden Worker fertig sind", file=sys.stderr, flush=True)
                        gemeldet = True
                    time.sleep(0.5)
        yield
    finally:
        for fd in handles:
            os.close(fd)


# ---------------------------------------------------------------------------
# Eine Wiederholung
# ---------------------------------------------------------------------------
def lege_arbeitsordner_an(aufgabe: dict, ziel: Path, opencode_config: str | None) -> None:
    ziel.mkdir(parents=True)
    quelle = aufgabe["ordner"] / "ausgangsstand"
    if quelle.is_dir():
        shutil.copytree(quelle, ziel, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    for cmd in (["init", "-q"], ["add", "-A"],
                ["-c", "user.name=bench-suite", "-c", "user.email=bench@localhost",
                 "commit", "-q", "--allow-empty", "-m", "Ausgangsstand"]):
        r = subprocess.run(["git", "-C", str(ziel), *cmd], capture_output=True, text=True)
        if r.returncode != 0:
            raise LaufFehler(f"git {cmd[0]} in {ziel}: {r.stderr.strip()}")
    # Nicht in .gitignore: die gehört zum Projekt des Workers.
    with open(ziel / ".git" / "info" / "exclude", "a", encoding="utf-8") as fh:
        fh.write(".orchestra/\n")
        if opencode_config:
            # A project file, not the environment: OpenCode's background service ignores our environment.
            if (ziel / "opencode.jsonc").exists():
                raise LaufFehler(f"{aufgabe['name']} has its own opencode.jsonc, --opencode-config would replace it")
            (ziel / "opencode.jsonc").write_text(opencode_config, encoding="utf-8")
            fh.write("/opencode.jsonc\n")


def worker_lebt(task: str, ordner: Path) -> bool:
    pid = run_report.old_pid_of(str(ordner / ".orchestra" / task))
    return ablauf.gehoert_zu(pid, "run_worker.py", task, str(ordner))


def beende(orchestra: str, task: str, ordner: Path, env: dict) -> None:
    """Aufsicht und Worker beenden. Bleibt einer übrig, darf der Benchmark nicht weitermessen."""
    if not (ordner / ".orchestra" / task).is_dir():
        return
    subprocess.run([orchestra, "cancel", task], cwd=ordner, env=env, capture_output=True, start_new_session=True)
    if worker_lebt(task, ordner):
        raise LaufFehler(f"Worker {task} lässt sich nicht beenden")


def versuche_von(state: Path, task: str, ab_ms: int) -> list[dict]:
    ereignisse, beschaedigt = laufprotokoll.lies(str(state))
    if beschaedigt:
        raise LaufFehler(f"{laufprotokoll.log_path(str(state))}: {beschaedigt} beschädigte Zeile(n), Messwerte unvollständig")
    return [v for v in laufprotokoll.vereinige(ereignisse)
            if v.get("task") == task and (v.get("start_ms") or 0) >= ab_ms]


def summe(werte: list) -> float | int | None:
    """Fehlt ein Wert, ist die Summe nicht messbar; ohne Werte ist sie 0 (nichts angefallen)."""
    return None if any(not isinstance(w, (int, float)) for w in werte) else sum(werte)


def komprimierungen_von(versuch: dict):
    """run_worker meldet 0 auch dann, wenn die OpenCode-Datenbank nicht lesbar war; dann fehlt max_kontext."""
    return versuch.get("komprimierungen") if versuch.get("max_kontext") is not None else None


def bewerte(aufgabe: dict, status: str, versuche: list[dict], stati: dict,
            endpruefung: bool | None, begruendung: str) -> dict:
    """Messwerte einer Wiederholung. stati: Versuchs-Status von vor dem Aufräumen."""
    erwartet = aufgabe["erwarteter_status"]

    def verloren(v):
        s = stati.get(v["id"], v.get("status"))
        rueckfrage = s == "BLOCKED" and erwartet == "BLOCKED" and v.get("grund") != "komprimierungsgrenze"
        return s != "DONE" and not rueckfrage

    if status != erwartet or endpruefung is False:
        am_ende = False
    else:
        am_ende = endpruefung   # None: Prüfung defekt, nicht messbar
    return {"status": status, "endpruefung": endpruefung, "begruendung": begruendung,
            "abgenommen_am_ende": am_ende,
            "abgenommen_erster_versuch": am_ende if len(versuche) == 1 else (None if am_ende is None else False),
            "versuche": len(versuche),
            "worker_zeit_s": summe([v.get("dauer_s") for v in versuche]),
            "verlorene_zeit_s": summe([v.get("dauer_s") for v in versuche if verloren(v)]),
            "komprimierungen": summe([komprimierungen_von(v) for v in versuche])}


def wiederholung(aufgabe: dict, nummer: int, runde: Path, orchestra: str,
                 rolle: str | None, zeitlimit: int | None, opencode_config: str | None) -> dict:
    task = f"{aufgabe['name']}-{nummer}"
    ordner, state = runde / "arbeit" / task, runde / "state"
    env = dict(os.environ, ORCHESTRA_STATE_DIR=str(state), HERDR_ENV="0", PWD=str(ordner))
    env.pop("OLDPWD", None)
    if ordner.exists():   # Rest eines abgebrochenen Benchmarks
        beende(orchestra, task, ordner, env)
        shutil.rmtree(ordner)
    lege_arbeitsordner_an(aufgabe, ordner, opencode_config)
    rolle = rolle or aufgabe["rolle"]
    cmd = [orchestra, "run", rolle, task, f"@{aufgabe['ordner'] / 'auftrag.md'}",
           "--timeout", str(zeitlimit or aufgabe["zeitlimit_s"])]
    if aufgabe["pruefbefehl"]:
        cmd += ["--check", aufgabe["pruefbefehl"]]
    if aufgabe["ausgabe"]:
        cmd += ["--output", aufgabe["ausgabe"]]
    beginn_ms, beginn = int(time.time() * 1000), time.monotonic()
    # Eigene Sitzung: Strg-C trifft nur den Benchmark, der dann geordnet abbricht. Kein subprocess.run: das
    # würde bei einem Signal zuerst die Aufsicht töten und Worker oder Abnahme verwaist zurücklassen.
    proc = subprocess.Popen(cmd, cwd=ordner, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        meldungen = proc.communicate()[1]
        dauer = time.monotonic() - beginn
        stati = {v["id"]: v.get("status") for v in versuche_von(state, task, beginn_ms)}
    finally:
        beende(orchestra, task, ordner, env)   # nach TIMEOUT läuft der Worker sonst weiter
        if proc.poll() is None:                # Signal, bevor der Lauf sich eingetragen hat
            proc.kill()
            proc.wait()
            beende(orchestra, task, ordner, env)
    versuche = versuche_von(state, task, beginn_ms)   # erst jetzt steht auch die Dauer eines TIMEOUT fest
    lauf = run_report.run_json_lesen(run_report.run_json_pfad(str(ordner), task)) or {}
    if not versuche or lauf.get("status") not in run_report.STATUS_EXIT:
        grund = (meldungen.strip().splitlines() or ["keine Meldung"])[-1]
        raise LaufFehler(f"{task}: Worker nicht gestartet oder Lauf unvollständig (Exit {proc.returncode}): {grund}")
    geprueft, begruendung = bench_aufgaben.endpruefung(aufgabe, ordner)
    return {"aufgabe": aufgabe["name"], "aufgabe_stand": aufgaben_stand(aufgabe), "gruppe": aufgabe["gruppe"],
            "rolle": rolle, "nummer": nummer,
            **bewerte(aufgabe, lauf["status"], versuche, stati, geprueft, begruendung),
            "gesamtdauer_s": dauer}


# ---------------------------------------------------------------------------
# Runde
# ---------------------------------------------------------------------------
def speichere(pfad: Path, daten: dict) -> None:
    tmp = pfad.with_suffix(".tmp")
    tmp.write_text(json.dumps(daten, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, pfad)


def lade_ergebnis(pfad: Path) -> dict:
    """ergebnis.json lesen; LaufFehler bei fremdem oder kaputtem Inhalt."""
    try:
        daten = json.loads(pfad.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LaufFehler(f"{pfad} nicht lesbar: {exc}") from exc
    if (not isinstance(daten, dict) or daten.get("format") != FORMAT
            or not isinstance(daten.get("wiederholungen"), list) or not isinstance(daten.get("umfeld"), dict)):
        raise LaufFehler(f"{pfad} ist kein Benchmark-Ergebnis im Format {FORMAT}")
    return daten


def waehle_aufgaben(zusatz: str | None, gruppe: str, only: str | None) -> list[dict]:
    aufgaben = [a for a in bench_aufgaben.lade_aufgaben(zusatz) if gruppe in ("alle", a["gruppe"])]
    if only:
        namen = {n.strip() for n in only.split(",") if n.strip()}
        unbekannt = namen - {a["name"] for a in aufgaben}
        if unbekannt:
            raise LaufFehler(f"unbekannte Aufgabe in dieser Auswahl: {', '.join(sorted(unbekannt))}")
        aufgaben = [a for a in aufgaben if a["name"] in namen]
    if not aufgaben:
        raise LaufFehler("keine Aufgabe ausgewählt")
    return aufgaben


@contextlib.contextmanager
def _signale():
    def melde(signum, _frame):
        for s in vorher:   # ein zweites Signal darf das Aufräumen nicht unterbrechen
            signal.signal(s, signal.SIG_IGN)
        raise Abbruch(signum)
    vorher = {}
    if threading.current_thread() is threading.main_thread():
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            vorher[s] = signal.signal(s, melde)
    try:
        yield
    finally:
        for s, alt in vorher.items():
            signal.signal(s, alt)


def fuehre_runde_aus(args) -> int:
    dir_ = Path(args.dir).resolve()
    if not RUNDE_OK.match(args.round):
        raise LaufFehler(f"ungültige Runde {args.round!r} (Buchstaben, Ziffern, . _ -)")
    aufgaben = waehle_aufgaben(args.aufgaben, args.gruppe, args.only)
    pruefe_zielordner(dir_)
    orchestra = shutil.which(os.environ.get("ORCHESTRA_BIN", "orchestra")) or ""
    opencode_config = read_opencode_config(args.opencode_config)
    umfeld = messumfeld(orchestra, args.role, opencode_config)
    runde, echter_state = dir_ / args.round, laufprotokoll.state_dir()
    (runde / "state").mkdir(parents=True, exist_ok=True)
    pfad = runde / "ergebnis.json"
    with open(runde / "lock", "w") as sperre:
        try:
            fcntl.flock(sperre, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LaufFehler(f"Runde {args.round} läuft schon") from None
        if pfad.exists():
            daten = lade_ergebnis(pfad)
            if daten["umfeld"] != umfeld:
                raise LaufFehler(f"Runde {args.round} wurde mit anderem Orchestra-Stand oder anderen "
                                 "Einstellungen begonnen; neue --round wählen")
        else:
            daten = {"format": FORMAT, "runde": args.round, "beginn": laufprotokoll._iso(int(time.time() * 1000)),
                     "umfeld": umfeld, "wiederholungen": []}
            speichere(pfad, daten)
        fertig = {(w["aufgabe"], w["nummer"]): w["aufgabe_stand"] for w in daten["wiederholungen"]}
        for a in aufgaben:
            if any(name == a["name"] and stand != aufgaben_stand(a) for (name, _), stand in fertig.items()):
                raise LaufFehler(f"Aufgabe {a['name']} wurde seit Beginn der Runde geändert; neue --round wählen")
        fehler = 0
        # Reihum statt aufgabenweise: Schwankungen des Servers treffen so alle Aufgaben.
        for nummer in range(1, args.wiederholungen + 1):
            for a in aufgaben:
                if (a["name"], nummer) in fertig:
                    continue
                try:
                    with echte_plaetze(echter_state):
                        w = wiederholung(a, nummer, runde, orchestra, args.role, args.timeout, opencode_config)
                except LaufFehler as exc:
                    print(f"FEHLER: {exc}", file=sys.stderr, flush=True)
                    fehler += 1
                    if worker_lebt(f"{a['name']}-{nummer}", runde / "arbeit" / f"{a['name']}-{nummer}"):
                        return 1   # sonst rechnen zwei Worker gleichzeitig
                    continue
                daten["wiederholungen"].append(w)
                speichere(pfad, daten)
                if w["endpruefung"] is None:
                    fehler += 1
                wort = {True: "OK", False: "NICHT BESTANDEN", None: "PRÜFUNG DEFEKT"}[w["abgenommen_am_ende"]]
                print(f"{wort} {a['name']}-{nummer}: {w['status']}, {w['versuche']} Versuch(e), {w['begruendung']}",
                      flush=True)
    print(f"Ergebnis: {pfad}")
    return 1 if fehler else 0


def cmd_run(args) -> int:
    try:
        with _signale():
            return fuehre_runde_aus(args)
    except (LaufFehler, bench_aufgaben.AufgabenFehler) as exc:
        print(f"FEHLER: {exc}", file=sys.stderr)
        return 1
    except Abbruch as exc:
        print("bench: abgebrochen; derselbe Aufruf setzt die Runde fort", file=sys.stderr)
        return 128 + exc.args[0]
