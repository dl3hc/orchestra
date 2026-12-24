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
   nur lesend abfragen (Pfad überschreibbar per
   ORCHESTRA_OPENCODE_DB). Nur Sitzungen nach dem Start dieses Laufs (title==task,
   directory==Projektordner) plus deren Kinder; Nachrichten mit type "compaction" zählen.
   Mehr als ORCHESTRA_MAX_COMPACTIONS (Standard 3) → nur weiter, solange das Ergebnis von einer
   Komprimierung zur nächsten wächst (class Grenze), nie über 5. Sonst opencode beenden (SIGTERM,
   nach 10 s SIGKILL), Meldung ausgeben, letzte Zeile ORCHESTRA_BLOCKED <task>. Lesefehler sind nie
   abbruchrelevant.
5. Nach dem Ende .orchestra/<task>/stats.json schreiben (nicht ermittelbare Werte: null).
6. Exit-Code von opencode weitergeben; bei BLOCKED durch die Grenze 0. SIGTERM/SIGINT an
   run_worker beendet auch opencode.

Nur Python-Standardbibliothek; läuft auf Linux und macOS (kein flock/timeout/jq, kein
readlink -f).
"""
import fcntl
import hashlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

import orch_config
import run_log
from run_report import GitState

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


def main(argv):
    if len(argv) != 3:
        print("usage: run_worker.py <rolle> <task>", file=sys.stderr)
        return 2
    role, task = argv[1], argv[2]
    project = os.getcwd()
    dir_ = os.path.join(project, ".orchestra", task)
    os.makedirs(dir_, exist_ok=True)

    setting = orch_config.load_config(project)
    max_workers = orch_config.validate(setting, "workers.max_parallel")
    poll_interval = max(1, _env_int("ORCHESTRA_POLL", 5))
    max_compactions = orch_config.validate(setting, "workers.max_compactions")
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

    # Laufprotokoll (tools/run_log.py): Fehler dort ändern nie den Lauf.
    info = run_log.run_info(dir_)
    run_id = info.get("id") or uuid.uuid4().hex
    output = info.get("output")     # Ergebnisdatei aus `orchestra run --output`
    run_log.clean_up(state_dir)
    run_log.append(state_dir, dict(
        run_log.event(run_id, "start", task), role=role, project=project, pid=os.getpid(),
        session=info.get("session"), attempt=info.get("attempt"), brief_chars=info.get("brief_chars")))

    def final_step(status, reason, *values):
        """stats.json und das `end`-Ereignis schreiben; werte wie bei write_stats ab dauer_s."""
        stats = write_stats(dir_, *values)
        run_log.append(state_dir, dict(
            run_log.event(run_id, "end", task), status=status, reason=reason, **stats))

    proc = None
    stop_signal = None          # Signal, das uns erreicht hat (→ opencode beenden, Exit 128+n)
    stopped = threading.Event()

    def on_signal(signum, _frame):
        nonlocal stop_signal
        stop_signal = signum
        stopped.set()
        # Dasselbe Signal an opencode weitergeben; Absturzerkennung läuft über die pid-Datei.
        if proc is not None and proc.poll() is None:
            for pid in [proc.pid] + descendants(proc.pid):   # Kinder jetzt sammeln, später sind sie verwaist
                try:
                    os.kill(pid, signum)
                except OSError:
                    pass

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGHUP, on_signal)   # Herdr-Pane wurde geschlossen

    # 2. Platz holen (blockiert, bis ein Slot frei ist; meldet genau einmal).
    t_wait = time.monotonic()
    slot_fd = acquire_slot(max_workers, state_dir, stopped)
    wait_time_s = time.monotonic() - t_wait
    if not stopped.is_set():
        open(os.path.join(dir_, "started"), "w").close()   # ab hier zählt das Zeitlimit von `orchestra run`
    if stopped.is_set():
        # SIGTERM/SIGINT während des Wartens auf einen Platz: sofort beenden.
        final_step("cancelled", None, time.monotonic() - t_start, wait_time_s, 0, None, None, None)
        sys.exit(128 + (stop_signal or signal.SIGTERM))

    # Text msg unverändert wie im bisherigen bin/orchestra _run:
    msg = (f"Task-Name: {task}. Der Auftrag steht in der angehängten Datei "
           f".orchestra/{task}/task.md. Gibt es .orchestra/{task}/handoff.md schon, "
           f"setze dort fort.")
    if output:
        msg += (f" Ergebnisdatei: {os.path.join(project, output)} (genau dieser Pfad, nicht der Task-Ordner). Schreibe sie von Anfang an abschnittsweise. Nach jeder Zusammenfassung "
                f"deines Kontexts ergänzt du dort zuerst das Teilergebnis und nennst, was noch fehlt.")
    role_model = f"workers.roles.{role}.model"
    model = orch_config.validate(setting, role_model if role_model in orch_config.SCHEMA else "workers.model")
    overview = os.path.join(".orchestra", "overview.md")
    if os.path.exists(os.path.join(project, overview)):
        msg += (f" Lies zuerst {overview}: Aufbau des Projekts und bisherige Befunde. Als ungeprüft "
                f"gekennzeichnete Befunde prüfst du, bevor du dich darauf stützt.")
    cmd = ["opencode", "run", "--agent", role, "--model", model, "--auto", "--title", task,
           "--file", os.path.join(".orchestra", task, "task.md"), msg]

    proc = subprocess.Popen(cmd, cwd=project)  # stdout/stderr erben → durchgehen ungepuffert

    # 4. Komprimierungen überwachen, während opencode läuft. Der Poll-Rhythmus gilt für die
    # Datenbank; das Ende von opencode wird mit feinerer Granularität bemerkt, damit ein
    # schneller Worker keine poll_interval Sekunde Latenz hinzufügt.
    compactions, max_context, output_token_count = 0, None, None
    blocked_by_limit = False
    boundary = Limit(max_compactions, lambda: output_size(project, output))
    while not stopped.is_set():
        deadline = time.monotonic() + poll_interval
        while time.monotonic() < deadline and proc.poll() is None and not stopped.is_set():
            time.sleep(0.2)
        if stopped.is_set() or proc.poll() is not None:
            break
        compactions, max_context, output_token_count = db_stats(db_path, task, project, start_ms)
        if boundary.reached(compactions) and not reported_done(dir_, task):
            blocked_by_limit = True
            kill_proc(proc)
            break
    # Eine letzte Abfrage nach dem Ende: eventuell noch nicht committede Nachrichten zählen mit.
    if not stopped.is_set():
        compactions, max_context, output_token_count = db_stats(db_path, task, project, start_ms)

    rc = proc.returncode
    duration_s = time.monotonic() - t_start

    if stopped.is_set():
        kill_proc(proc)   # falls opencode das Signal ignoriert
        # SIGTERM/SIGINT an uns: opencode ist beendet, Exit-Code wie bei Signal-Tod (128+n).
        final_step("cancelled", None, duration_s, wait_time_s, compactions, max_context, output_token_count, None)
        os.close(slot_fd)
        sys.exit(128 + (stop_signal or signal.SIGTERM))

    if blocked_by_limit:
        print(f"orchestra: {compactions} Komprimierungen, Grenze {max_compactions} (mit wachsendem Ergebnis {boundary.hard}). "
              f"Auftrag ist zu groß für einen Worker: teilen und neu starten.", flush=True)
        print(f"ORCHESTRA_BLOCKED {task}", flush=True)
        final_step("BLOCKED", "compaction_limit",
                  duration_s, wait_time_s, compactions, max_context, output_token_count, 0)
        os.close(slot_fd)
        sys.exit(0)

    status = reported_status(dir_, task)
    final_step(status, error_cause(dir_) if status == "FAILED" else None,
              duration_s, wait_time_s, compactions, max_context, output_token_count, rc)
    os.close(slot_fd)
    sys.exit(rc if rc is not None else 0)


HARD_LIMIT = 5     # Komprimierungen, die auch ein Lauf mit wachsendem Ergebnis nie überschreitet


class Limit:
    """Entscheidet bei jeder neuen Komprimierung, ob der Lauf enden muss.

    Über der weichen Grenze geht es nur weiter, wenn sich das Ergebnis seit der vorigen
    Komprimierung geändert hat. stand() liefert dessen Fingerabdruck, None = nicht messbar."""

    def __init__(self, soft, state_id):
        self.soft, self.hard = soft, max(soft, HARD_LIMIT)
        self.state_id, self.seen, self.latest, self.finish_run = state_id, 0, state_id(), False

    def reached(self, count):
        if count <= self.seen:
            return self.finish_run
        self.seen = count
        new = self.state_id()
        grown = new is not None and new != self.latest
        self.latest = new
        self.finish_run = count > self.hard or (count > self.soft and not grown)
        if count >= self.soft and not self.finish_run:
            print(f"orchestra: {count} Komprimierungen (Grenze {self.soft}). Der Auftrag ist wahrscheinlich zu groß.",
                  flush=True)
        return self.finish_run


def output_size(project, output):
    """Fingerabdruck des Ergebnisses: Inhalt der Ergebnisdatei, sonst der Git-Stand ohne .orchestra/.
    None, wenn die Datei fehlt oder leer ist bzw. ohne Git-Repository."""
    if output:
        try:
            with open(os.path.join(project, output), "rb") as fh:
                content = fh.read()
        except OSError:
            return None
        return hashlib.sha256(content).hexdigest() if content.strip() else None
    git = GitState(project)
    tree = git.snapshot()
    r = git._git(["ls-tree", "-r", "--full-tree", tree]) if tree else None
    if r is None or r.returncode != 0:
        return None
    lines = [z for z in r.stdout.splitlines() if b".orchestra/" not in z.partition(b"\t")[2]]
    return hashlib.sha256(b"\n".join(lines)).hexdigest()


def acquire_slot(max_workers, state_dir, stopped):
    """Ein Slot = eine Datei mit exklusiver flock-Sperre. Blockiert bis frei; genau eine
    Meldung, wenn gewartet werden muss. Das Handle bekommt CLOSE-ON-EXEC (nicht an opencode
    vererbbar) und bleibt offen bis zum Prozessende — ein Absturz gibt den Platz frei.
    `stopped` abwartend: SIGTERM/SIGINT während des Wartens beendet die Wartezeit.
    Rückgabe: Dateideskriptor oder -1 (beendet per Signal)."""
    slots_dir = os.path.join(state_dir, "slots")
    os.makedirs(slots_dir, exist_ok=True)
    reported = False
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
        if not reported:
            print(f"orchestra: wartet auf freien Worker-Platz (höchstens {max_workers} gleichzeitig)",
                  flush=True)
            reported = True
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
    Schema) → (0, None, None), nie ein Abbruch. Token/Berechnung:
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
        compactions = 0
        max_context = None
        output_token_count = 0
        if known:
            q = ",".join("?" * len(known))
            for row in con.execute(
                    f"SELECT type, data FROM session_message WHERE session_id IN ({q})",
                    sorted(known)):
                if row["type"] == "compaction":
                    compactions += 1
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
                output_token_count += out + reason
                ctx = inp + cache_read + cache_write + out + reason
                max_context = ctx if max_context is None else max(max_context, ctx)
        return compactions, max_context, output_token_count
    except Exception:
        # Fehlt, gesperrt, anderes Schema: nie zum Abbruch führen.
        return 0, None, None
    finally:
        try:
            con.close()
        except Exception:
            pass


def descendants(pid):
    """PIDs aller Kindprozesse von pid, auch indirekter (über /proc; ohne /proc leer)."""
    children_map = {}
    try:
        for name in os.listdir("/proc"):
            if name.isdigit():
                try:
                    with open(f"/proc/{name}/stat", encoding="ascii", errors="replace") as fh:
                        parent_ids = int(fh.read().rpartition(")")[2].split()[1])
                except (OSError, ValueError, IndexError):
                    continue
                children_map.setdefault(parent_ids, []).append(int(name))
    except OSError:
        return []
    all_items, open_items = [], [pid]
    while open_items:
        new = children_map.get(open_items.pop(), [])
        all_items += new
        open_items += new
    return all_items


def kill_proc(proc):
    """opencode beenden, danach alles, was es gestartet hat und noch lebt (z. B. lange Tests)."""
    children_map = descendants(proc.pid) if proc.poll() is None else []
    _kill_opencode(proc)
    for pid in children_map:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def _kill_opencode(proc):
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


# Bekannte Meldungen am Ende von log.txt → Ursache im Laufprotokoll, damit sich Fehler über Sessions zählen lassen
ERROR_PATTERNS = (
    ("Compaction summary reached the output token limit", "summary_too_long"),
    ("Unsupported package", "opencode_start_error"),
    ("Agent not found", "opencode_start_error"),
)


def error_cause(dir_):
    """Ursache eines Laufs ohne Abschlussmeldung aus den letzten 50 Logzeilen, sonst `unbekannt`."""
    try:
        with open(os.path.join(dir_, "log.txt"), encoding="utf-8", errors="replace") as fh:
            ende = "".join(fh.readlines()[-50:])
    except OSError:
        return "unknown"
    return next((root_cause for pattern, root_cause in ERROR_PATTERNS if pattern in ende), "unknown")


def reported_status(dir_, task):
    """Abschlussmeldung aus log.txt als DONE oder BLOCKED, ohne Meldung FAILED (wie `orchestra wait`)."""
    for _ in range(5):   # tee schreibt evtl. noch
        try:
            with open(os.path.join(dir_, "log.txt"), encoding="utf-8", errors="replace") as fh:
                matches = re.findall(rf"ORCHESTRA_(DONE|BLOCKED) {re.escape(task)}", fh.read())
        except OSError:
            matches = []
        if matches:
            return matches[-1]
        time.sleep(0.1)
    return "FAILED"


def write_stats(dir_, duration_s, wait_time_s, compactions, max_context, output_token_count, exit_code):
    """stats.json mit den Messwerten des Laufs; nicht ermittelbare Werte sind null."""
    stats = {
        "duration_s": round(duration_s, 1),
        "wait_time_s": round(wait_time_s, 1),
        "compactions": compactions,
        "max_context": max_context,
        "output_tokens": output_token_count,
        "exit_code": exit_code,
    }
    try:
        with open(os.path.join(dir_, "stats.json"), "w", encoding="utf-8") as fh:
            json.dump(stats, fh, ensure_ascii=False)
            fh.write("\n")
    except OSError:
        pass   # nicht ermittelbar — der Auftrag läuft nicht des Reports wegen schief
    return stats


if __name__ == "__main__":
    main(sys.argv)
