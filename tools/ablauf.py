#!/usr/bin/env python3
"""`orchestra status` und `orchestra cancel <task>`, aufgerufen im Projektordner.

Grundlage: .orchestra/<task>/run.json (von tools/run_report.py), pid (von tools/run_worker.py) und handoff.md.
Nur Python-Standardbibliothek."""
import os
import re
import signal
import sys
import time

import laufprotokoll
from run_report import NAME_OK, old_pid_of, pid_lebt, read_text, run_json_lesen, run_json_pfad


def gehoert_zu(pid, skript, task, projekt):
    """Ist pid wirklich `skript` für diesen Task in diesem Projekt? PIDs werden wiederverwendet, deshalb
    vor jedem Signal prüfen. Ohne /proc lässt es sich nicht feststellen → False."""
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as fh:
            args = fh.read().decode(errors="replace").split("\0")
        return (any(os.path.basename(a) == skript for a in args[:3]) and task in args
                and os.path.realpath(f"/proc/{int(pid)}/cwd") == os.path.realpath(projekt))
    except (OSError, TypeError, ValueError):
        return False


def _warte_ende(pid, sekunden):
    ende = time.monotonic() + sekunden
    while time.monotonic() < ende:
        if not laufprotokoll._lebt(pid):
            return True
        time.sleep(0.1)
    return False


def cancel(task, projekt):
    dir_ = os.path.join(projekt, ".orchestra", task)
    if not NAME_OK.match(task) or not os.path.isdir(dir_):
        print(f"orchestra: unbekannter Task: {task}", file=sys.stderr)
        return 1
    lauf = run_json_lesen(run_json_pfad(projekt, task)) or {}
    beendet = False
    # Erst die Aufsicht `run`, sonst startet sie den Worker neu.
    pid = lauf.get("pid")
    if lauf.get("status") in ("wartet", "läuft") and gehoert_zu(pid, "run_report.py", task, projekt):
        os.kill(pid, signal.SIGUSR1)
        if not _warte_ende(pid, 10):
            print(f"orchestra: Aufsicht (pid {pid}) reagiert nicht, nichts weiter beendet", file=sys.stderr)
            return 1
        beendet = True
    # Dann der Worker. War `run` gerade beim Start, erscheint seine pid-Datei erst gleich.
    ende = time.monotonic() + (3 if beendet and lauf["status"] == "läuft" else 0)
    while True:
        pid = old_pid_of(dir_)
        if gehoert_zu(pid, "run_worker.py", task, projekt):
            pid = int(pid)
            os.kill(pid, signal.SIGTERM)
            if not _warte_ende(pid, 20):
                print(f"orchestra: Worker (pid {pid}) reagiert nicht", file=sys.stderr)
                return 1
            lauf_id = laufprotokoll.lauf_info(dir_).get("id")
            if lauf_id:
                laufprotokoll.append(None, dict(laufprotokoll.ereignis(lauf_id, "result", task),
                                                status="CANCELLED", abnahme="keine"))
            beendet = True
            break
        if time.monotonic() >= ende:
            break
        time.sleep(0.1)
    if not beendet:
        print(f"orchestra: Task {task} läuft nicht, nichts zu beenden", file=sys.stderr)
        return 1
    print(f"Task {task} abgebrochen. Der bisherige Stand bleibt liegen.")
    return 0


def _seit(zeit):
    minuten = int(max(0, time.time() - (zeit or time.time())) // 60)
    return "seit weniger als einer Minute" if minuten < 1 else f"seit {minuten} min"


def satz(task, projekt):
    dir_ = os.path.join(projekt, ".orchestra", task)
    lauf = run_json_lesen(run_json_pfad(projekt, task)) or {}
    status, zeit = lauf.get("status"), lauf.get("zeit")
    worker_da = gehoert_zu(old_pid_of(dir_), "run_worker.py", task, projekt)
    gestartet = os.path.exists(os.path.join(dir_, "gestartet"))
    if status in ("wartet", "läuft") and pid_lebt(lauf.get("pid")):
        if status == "wartet":
            offen = [v for v in lauf.get("vorgaenger") or []
                     if (run_json_lesen(run_json_pfad(projekt, v)) or {}).get("status") != "DONE"]
            return f"wartet {_seit(zeit)} auf " + (", ".join(offen) if offen else "einen freien Platz im Projekt")
        if worker_da:
            return f"läuft {_seit(zeit)}" if gestartet else f"wartet {_seit(zeit)} auf einen freien Worker-Platz"
        return f"läuft {_seit(zeit)}, Abnahme oder Neustart"
    if worker_da:
        return "läuft" if gestartet else "wartet auf einen freien Worker-Platz"
    if status in ("wartet", "läuft"):
        return "unerwartet beendet"
    if status:
        return f"{status}" + (f": {lauf['grund']}" if lauf.get("grund") else "")
    # Ohne run.json (direkt mit `orchestra worker` gestartet oder älterer Lauf) zählen Log und Prozess. Der
    # Handoff bleibt bei Abbruch oder Komprimierungsgrenze auf „in Arbeit" stehen.
    pid = old_pid_of(dir_)
    if pid and (os.path.isdir("/proc/self") or not laufprotokoll._lebt(int(pid) if pid.isdigit() else 0)):
        meldungen = re.findall(rf"ORCHESTRA_(DONE|BLOCKED) {re.escape(task)}", read_text(os.path.join(dir_, "log.txt")))
        return meldungen[-1] if meldungen else "beendet ohne Abschlussmeldung"
    kopf = (read_text(os.path.join(dir_, "handoff.md")).splitlines() or [""])[0]
    return kopf.partition("— ")[2] or "nicht gestartet"


def status(projekt):
    basis = os.path.join(projekt, ".orchestra")
    tasks = sorted(t for t in os.listdir(basis) if os.path.isdir(os.path.join(basis, t))) if os.path.isdir(basis) else []
    if not tasks:
        print(f"(keine Tasks in {basis})")
    for t in tasks:
        print(f"{t:<28} {satz(t, projekt)}")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["status"]:
        sys.exit(status(os.getcwd()))
    if sys.argv[1:2] == ["cancel"] and len(sys.argv) == 3:
        sys.exit(cancel(sys.argv[2], os.getcwd()))
    print("usage: orchestra status | orchestra cancel <task>", file=sys.stderr)
    sys.exit(2)
