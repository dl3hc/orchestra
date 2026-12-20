#!/usr/bin/env python3
"""Aufsicht über genau einen Worker — wird von `orchestra _run` per exec aufgerufen.

Ablauf (Auftrag t6-run):
1. Eigene PID nach .orchestra/<task>/pid schreiben (braucht `orchestra wait`), damit ein
   Absturz erkannt wird.
2. Platz holen: maschinenweit höchstens ORCHESTRA_MAX_WORKERS (Standard 1, ungültige Werte
   oder < 1 → 1) Worker gleichzeitig, auch über mehrere Projekte. Umsetzung: je Slot eine
   Datei <state>/slots/slot-i mit exklusiver flock-Sperre (LOCK_EX|LOCK_NB); das Dateihandle
   bleibt bis zum Prozessende offen und bekommt das Close-on-Exec-Flag, damit es nicht an
   opencode vererbt wird (ein Absturz des Aufsicht-Prozesses gibt den Platz frei, weil der
   Kernel die offenen Handles schließt).
3. `opencode run --agent <rolle> --auto --title <task> --file .orchestra/<task>/task.md <msg>`
   starten; Text msg unverändert wie im bisherigen `_run`; stdout/stderr ungepuffert
   durchreichen.
4. Komprimierungen überwachen: alle ORCHESTRA_POLL (Standard 5) Sekunden die OpenCode-Datenbank
   nur lesend abfragen (Pfad wie in tools/bench_suite.py, überschreibbar per
   ORCHESTRA_OPENCODE_DB). Nur Sitzungen nach dem Start dieses Laufs (title==task,
   directory==Projektordner) plus deren Kinder; Nachrichten mit type "compaction" zählen.
   Mehr als ORCHESTRA_MAX_COMPACTIONS (Standard 5) → opencode beenden (SIGTERM, nach 10 s
   SIGKILL), Meldung ausgeben, letzte Zeile ORCHESTRA_BLOCKED <task>. Lesefehler sind nie
   abbruchrelevant.
5. Nach dem Ende .orchestra/<task>/stats.json schreiben (nicht ermittelbare Werte: null).
6. Exit-Code von opencode weitergeben; bei BLOCKED durch die Grenze 0. SIGTERM/SIGINT an
   run_worker beendet auch opencode.

Nur Python-Standardbibliothek; läuft auf Linux und macOS (kein flock/timeout/jq, kein
readlink -f).
"""
import fcntl
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time

STATE_DIR_DEFAULT = os.path.join("~", ".local", "state", "orchestra")
OPENCODE_DB_DEFAULT = os.path.join("~", ".local", "share", "opencode", "opencode.db")


def _env_int(name, default):
    """Ganzzahl aus der Umgebung; ungültige Werte (leer, Nicht-Zahl) → Default."""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_min1(name, default):
    """Ganzzahl >= 1; ungültige Werte oder Werte < 1 → 1."""
    v = _env_int(name, default)
    return v if v >= 1 else 1


def main(argv):
    if len(argv) != 3:
        print("usage: run_worker.py <rolle> <task>", file=sys.stderr)
        return 2
    role, task = argv[1], argv[2]
    project = os.getcwd()
    dir_ = os.path.join(project, ".orchestra", task)
    os.makedirs(dir_, exist_ok=True)

    max_workers = _env_min1("ORCHESTRA_MAX_WORKERS", 1)
    poll_interval = max(1, _env_int("ORCHESTRA_POLL", 5))
    max_compactions = max(0, _env_int("ORCHESTRA_MAX_COMPACTIONS", 5))
    db_path = os.environ.get("ORCHESTRA_OPENCODE_DB") or os.path.expanduser(OPENCODE_DB_DEFAULT)
    state_dir = os.environ.get("ORCHESTRA_STATE_DIR") or os.path.expanduser(STATE_DIR_DEFAULT)

    start_ms = int(time.time() * 1000)
    t_start = time.monotonic()

    # 1. Eigene PID: `orchestra wait` erkennt darüber Abstürze (kill -0). Datei bleibt liegen.
    with open(os.path.join(dir_, "pid"), "w", encoding="utf-8") as fh:
        fh.write(f"{os.getpid()}\n")
    try:
        os.unlink(os.path.join(dir_, "stats.json"))   # Werte eines früheren Laufs nie als die dieses Laufs zeigen
    except OSError:
        pass

    proc = None
    stop_signal = None          # Signal, das uns erreicht hat (→ opencode beenden, Exit 128+n)
    stopped = threading.Event()

    def on_signal(signum, _frame):
        nonlocal stop_signal
        stop_signal = signum
        stopped.set()
        # Dasselbe Signal an opencode weitergeben; Absturzerkennung läuft über die pid-Datei.
        if proc is not None and proc.poll() is None:
            try:
                os.kill(proc.pid, signum)
            except OSError:
                pass

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGHUP, on_signal)   # Herdr-Pane wurde geschlossen

    # 2. Platz holen (blockiert, bis ein Slot frei ist; meldet genau einmal).
    t_wait = time.monotonic()
    slot_fd = acquire_slot(max_workers, state_dir, stopped)
    wartezeit_s = time.monotonic() - t_wait
    if stopped.is_set():
        # SIGTERM/SIGINT während des Wartens auf einen Platz: sofort beenden.
        write_stats(dir_, time.monotonic() - t_start, wartezeit_s, 0, None, None, None)
        sys.exit(128 + (stop_signal or signal.SIGTERM))

    # Text msg unverändert wie im bisherigen bin/orchestra _run:
    msg = (f"Task-Name: {task}. Der Auftrag steht in der angehängten Datei "
           f".orchestra/{task}/task.md. Gibt es .orchestra/{task}/handoff.md schon, "
           f"setze dort fort.")
    cmd = ["opencode", "run", "--agent", role, "--auto", "--title", task,
           "--file", os.path.join(".orchestra", task, "task.md"), msg]

    proc = subprocess.Popen(cmd, cwd=project)  # stdout/stderr erben → durchgehen ungepuffert

    # 4. Komprimierungen überwachen, während opencode läuft. Der Poll-Rhythmus gilt für die
    # Datenbank; das Ende von opencode wird mit feinerer Granularität bemerkt, damit ein
    # schneller Worker keine poll_interval Sekunde Latenz hinzufügt.
    komprimierungen, max_kontext, ausgabe_token = 0, None, None
    blocked_by_limit = False
    while not stopped.is_set():
        deadline = time.monotonic() + poll_interval
        while time.monotonic() < deadline and proc.poll() is None and not stopped.is_set():
            time.sleep(0.2)
        if stopped.is_set() or proc.poll() is not None:
            break
        komprimierungen, max_kontext, ausgabe_token = db_stats(db_path, task, project, start_ms)
        if komprimierungen > max_compactions and not reported_done(dir_, task):
            blocked_by_limit = True
            kill_proc(proc)
            break
    # Eine letzte Abfrage nach dem Ende: eventuell noch nicht committede Nachrichten zählen mit.
    if not stopped.is_set():
        komprimierungen, max_kontext, ausgabe_token = db_stats(db_path, task, project, start_ms)

    rc = proc.returncode
    dauer_s = time.monotonic() - t_start

    if stopped.is_set():
        kill_proc(proc)   # falls opencode das Signal ignoriert
        # SIGTERM/SIGINT an uns: opencode ist beendet, Exit-Code wie bei Signal-Tod (128+n).
        write_stats(dir_, dauer_s, wartezeit_s, komprimierungen, max_kontext, ausgabe_token, None)
        os.close(slot_fd)
        sys.exit(128 + (stop_signal or signal.SIGTERM))

    if blocked_by_limit:
        print(f"orchestra: {komprimierungen} Komprimierungen, Grenze {max_compactions}. "
              f"Auftrag ist zu groß für einen Worker: teilen und neu starten.", flush=True)
        print(f"ORCHESTRA_BLOCKED {task}", flush=True)
        write_stats(dir_, dauer_s, wartezeit_s, komprimierungen, max_kontext, ausgabe_token, 0)
        os.close(slot_fd)
        sys.exit(0)

    write_stats(dir_, dauer_s, wartezeit_s, komprimierungen, max_kontext, ausgabe_token, rc)
    os.close(slot_fd)
    sys.exit(rc if rc is not None else 0)


def acquire_slot(max_workers, state_dir, stopped):
    """Ein Slot = eine Datei mit exklusiver flock-Sperre. Blockiert bis frei; genau eine
    Meldung, wenn gewartet werden muss. Das Handle bekommt CLOSE-ON-EXEC (nicht an opencode
    vererbbar) und bleibt offen bis zum Prozessende — ein Absturz gibt den Platz frei.
    `stopped` abwartend: SIGTERM/SIGINT während des Wartens beendet die Wartezeit.
    Rückgabe: Dateideskriptor oder -1 (beendet per Signal)."""
    slots_dir = os.path.join(state_dir, "slots")
    os.makedirs(slots_dir, exist_ok=True)
    gemeldet = False
    while not stopped.is_set():
        for i in range(1, max_workers + 1):
            path = os.path.join(slots_dir, f"slot-{i}")
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                continue
            fcntl.fcntl(fd, fcntl.F_SETFD, fcntl.FD_CLOEXEC)   # nicht an opencode vererben
            return fd
        if not gemeldet:
            print(f"orchestra: wartet auf freien Worker-Platz (höchstens {max_workers} gleichzeitig)",
                  flush=True)
            gemeldet = True
        time.sleep(2)
    return -1


def reported_done(dir_, task):
    """Hat der Worker seine Abschlussmeldung schon ausgegeben? Dann zählt sie, auch über der Grenze."""
    try:
        with open(os.path.join(dir_, "log.txt"), encoding="utf-8", errors="replace") as fh:
            return re.search(rf"ORCHESTRA_(DONE|BLOCKED) {re.escape(task)}", fh.read()) is not None
    except OSError:
        return False


def db_stats(db_path, task, project, start_ms):
    """OpenCode-Datenbank nur lesend abfragen: (komprimierungen, max_kontext, ausgabe_token).

    Nur Sitzungen, die nach start_ms angelegt wurden (title==task, directory==Projektordner),
    plus deren Kinder (parent_id, rekursiv). Jeder Fehler (Datei fehlt, gesperrt, anderes
    Schema) → (0, None, None), nie ein Abbruch. Token/Berechnung wie in tools/bench_suite.py:
    ctx = input + cache.read + cache.write + output + reasoning."""
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except sqlite3.Error:
        return 0, None, None
    try:
        con.row_factory = sqlite3.Row
        matched = [(r["id"], r["parent_id"]) for r in con.execute(
            "SELECT id, parent_id FROM session_v2 WHERE title = ? AND directory = ? "
            "AND time_created >= ?", (task, project, start_ms))]
        matched_ids = {i for i, _ in matched}
        main = [i for i, parent in matched if parent not in matched_ids]
        known = set(main)
        frontier = set(main)
        while frontier:
            q = ",".join("?" * len(frontier))
            children = {r["id"] for r in con.execute(
                f"SELECT id FROM session_v2 WHERE parent_id IN ({q})", sorted(frontier))}
            children -= known
            if not children:
                break
            known |= children
            frontier = children
        komprimierungen = 0
        max_kontext = None
        ausgabe_token = 0
        if known:
            q = ",".join("?" * len(known))
            for row in con.execute(
                    f"SELECT type, data FROM session_message WHERE session_id IN ({q})",
                    sorted(known)):
                if row["type"] == "compaction":
                    komprimierungen += 1
                    continue
                if row["type"] != "assistant":
                    continue
                try:
                    d = json.loads(row["data"])
                except ValueError:
                    continue
                tokens = d.get("tokens") or {}
                inp = tokens.get("input", 0) or 0
                out = tokens.get("output", 0) or 0
                reason = tokens.get("reasoning", 0) or 0
                cache = tokens.get("cache") or {}
                cache_read = cache.get("read", 0) or 0
                cache_write = cache.get("write", 0) or 0
                ausgabe_token += out + reason
                ctx = inp + cache_read + cache_write + out + reason
                max_kontext = ctx if max_kontext is None else max(max_kontext, ctx)
        return komprimierungen, max_kontext, ausgabe_token
    except Exception:
        # Fehlt, gesperrt, anderes Schema: nie zum Abbruch führen.
        return 0, None, None
    finally:
        try:
            con.close()
        except Exception:
            pass


def kill_proc(proc):
    """opencode beenden: SIGTERM, nach 10 s SIGKILL. Gibt den Exit-Code zurück (oder None)."""
    try:
        proc.terminate()
    except OSError:
        pass
    try:
        return proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            return proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            return None


def write_stats(dir_, dauer_s, wartezeit_s, komprimierungen, max_kontext, ausgabe_token, exit_code):
    """stats.json mit den Messwerten des Laufs; nicht ermittelbare Werte sind null."""
    stats = {
        "dauer_s": round(dauer_s, 1),
        "wartezeit_s": round(wartezeit_s, 1),
        "komprimierungen": komprimierungen,
        "max_kontext": max_kontext,
        "ausgabe_token": ausgabe_token,
        "exit_code": exit_code,
    }
    try:
        with open(os.path.join(dir_, "stats.json"), "w", encoding="utf-8") as fh:
            json.dump(stats, fh, ensure_ascii=False)
            fh.write("\n")
    except OSError:
        pass   # nicht ermittelbar — der Auftrag läuft nicht des Reports wegen schief


if __name__ == "__main__":
    main(sys.argv)
