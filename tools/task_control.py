#!/usr/bin/env python3
"""`orchestra status` und `orchestra cancel <task>`, aufgerufen im Projektordner.

Grundlage: .orchestra/<task>/run.json (von tools/run_report.py), pid (von tools/run_worker.py) und handoff.md.
Nur Python-Standardbibliothek."""
import os
import re
import signal
import sys
import time

import run_log
from run_report import NAME_OK, old_pid_of, pid_alive, read_text, read_run_json, run_json_path


def belongs_to(pid, script_path, task, project):
    """Ist pid wirklich `skript` für diesen Task in diesem Projekt? PIDs werden wiederverwendet, deshalb
    vor jedem Signal prüfen. Ohne /proc lässt es sich nicht feststellen → False."""
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as fh:
            args = fh.read().decode(errors="replace").split("\0")
        return (any(os.path.basename(a) == script_path for a in args[:3]) and task in args
                and os.path.realpath(f"/proc/{int(pid)}/cwd") == os.path.realpath(project))
    except (OSError, TypeError, ValueError):
        return False


def _wait_for_end(pid, seconds):
    ende = time.monotonic() + seconds
    while time.monotonic() < ende:
        if not run_log._alive(pid):
            return True
        time.sleep(0.1)
    return False


def cancel(task, project):
    dir_ = os.path.join(project, ".orchestra", task)
    if not NAME_OK.match(task) or not os.path.isdir(dir_):
        print(f"orchestra: unbekannter Task: {task}", file=sys.stderr)
        return 1
    run_call = read_run_json(run_json_path(project, task)) or {}
    has_ended = False
    # Erst die Aufsicht `run`, sonst startet sie den Worker neu.
    pid = run_call.get("pid")
    if run_call.get("status") in ("waiting", "running") and belongs_to(pid, "run_report.py", task, project):
        os.kill(pid, signal.SIGUSR1)
        if not _wait_for_end(pid, 10):
            print(f"orchestra: Aufsicht (pid {pid}) reagiert nicht, nichts weiter beendet", file=sys.stderr)
            return 1
        has_ended = True
    # Dann der Worker. War `run` gerade beim Start, erscheint seine pid-Datei erst gleich.
    ende = time.monotonic() + (3 if has_ended and run_call["status"] == "running" else 0)
    while True:
        pid = old_pid_of(dir_)
        if belongs_to(pid, "run_worker.py", task, project):
            pid = int(pid)
            os.kill(pid, signal.SIGTERM)
            if not _wait_for_end(pid, 20):
                print(f"orchestra: Worker (pid {pid}) reagiert nicht", file=sys.stderr)
                return 1
            run_id = run_log.run_info(dir_).get("id")
            if run_id:
                run_log.append(None, dict(run_log.event(run_id, "result", task),
                                                status="CANCELLED", acceptance="none"))
            has_ended = True
            break
        if time.monotonic() >= ende:
            break
        time.sleep(0.1)
    if not has_ended:
        print(f"orchestra: Task {task} läuft nicht, nichts zu beenden", file=sys.stderr)
        return 1
    print(f"Task {task} abgebrochen. Der bisherige Stand bleibt liegen.")
    return 0


def _since(worker_time):
    minutes = int(max(0, time.time() - (worker_time or time.time())) // 60)
    return "seit weniger als einer Minute" if minutes < 1 else f"seit {minutes} min"


def sentence(task, project):
    dir_ = os.path.join(project, ".orchestra", task)
    run_call = read_run_json(run_json_path(project, task)) or {}
    status, worker_time = run_call.get("status"), run_call.get("time")
    worker_exists = belongs_to(old_pid_of(dir_), "run_worker.py", task, project)
    is_started = os.path.exists(os.path.join(dir_, "started"))
    if status in ("waiting", "running") and pid_alive(run_call.get("pid")):
        if status == "waiting":
            open_items = [v for v in run_call.get("predecessor") or []
                     if (read_run_json(run_json_path(project, v)) or {}).get("status") != "DONE"]
            return f"wartet {_since(worker_time)} auf " + (", ".join(open_items) if open_items else "einen freien Platz im Projekt")
        if worker_exists:
            return f"läuft {_since(worker_time)}" if is_started else f"wartet {_since(worker_time)} auf einen freien Worker-Platz"
        return f"läuft {_since(worker_time)}, Abnahme oder Neustart"
    if worker_exists:
        return "läuft" if is_started else "wartet auf einen freien Worker-Platz"
    if status in ("waiting", "running"):
        return "unerwartet beendet"
    if status:
        return f"{status}" + (f": {run_call['reason']}" if run_call.get("reason") else "")
    # Ohne run.json (direkt mit `orchestra worker` gestartet oder älterer Lauf) zählen Log und Prozess. Der
    # Handoff bleibt bei Abbruch oder Komprimierungsgrenze auf „in Arbeit" stehen.
    pid = old_pid_of(dir_)
    if pid and (os.path.isdir("/proc/self") or not run_log._alive(int(pid) if pid.isdigit() else 0)):
        messages = re.findall(rf"ORCHESTRA_(DONE|BLOCKED) {re.escape(task)}", read_text(os.path.join(dir_, "log.txt")))
        return messages[-1] if messages else "beendet ohne Abschlussmeldung"
    header = (read_text(os.path.join(dir_, "handoff.md")).splitlines() or [""])[0]
    return header.partition("— ")[2] or "nicht gestartet"


def status(project):
    base_dir = os.path.join(project, ".orchestra")
    tasks = sorted(t for t in os.listdir(base_dir) if os.path.isdir(os.path.join(base_dir, t))) if os.path.isdir(base_dir) else []
    if not tasks:
        print(f"(keine Tasks in {base_dir})")
    for t in tasks:
        print(f"{t:<28} {sentence(t, project)}")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["status"]:
        sys.exit(status(os.getcwd()))
    if sys.argv[1:2] == ["cancel"] and len(sys.argv) == 3:
        sys.exit(cancel(sys.argv[2], os.getcwd()))
    print("usage: orchestra status | orchestra cancel <task>", file=sys.stderr)
    sys.exit(2)
