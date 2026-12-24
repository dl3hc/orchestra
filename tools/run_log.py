#!/usr/bin/env python3
"""Laufprotokoll (`runs.jsonl`) und `orchestra stats`.

Jeder Worker-Versuch wird mit drei Ereignissen protokolliert, die eine gemeinsame `id`
tragen (`orchestra worker` legt sie mit Session, Versuch und Auftragslänge in
`.orchestra/<task>/run_info.json` ab, weil Umgebungsvariablen ein Herdr-Pane nicht erreichen):

- `start`  (run_worker): Zeit, Session, Projekt, Rolle, Task, Versuch, pid — vor dem Start.
- `end`    (run_worker): Dauer, Wartezeit, Komprimierungen, größter Kontext,
  Ausgabe-Token, Status, Grund, Exit-Code, Auftragslänge — nach dem Ende von opencode.
- `result` (run_report): Status der orchestrierten Gesamtwertung (DONE/BLOCKED/FAILED/
  CHECK_FAILED/TIMEOUT) und Abnahme (ok/fehler/keine) — je Versuch genau einmal.
  DONE mit Abnahme `fehler` heißt: Der Worker bessert in einem weiteren Versuch nach.

`orchestra stats [--session ID] [--task NAME] [--json]` führt die Ereignisse je Versuch
zusammen und rechnet die Kennzahlen aus self-improvement.md. `--session` und `--task`
filtern (zusammen als UND, exakter Namensvergleich nach dem Zusammenführen).

Anhängen: eine JSON-Zeile pro Ereignis, ein einziger os.write auf einen O_APPEND-Descriptor
unter exklusiver flock-Sperre (`<state>/runs.lock`). Jeder Schreiber hält dasselbe Lock,
der 90-Tage-Cleanup schreibt über eine temporäre Datei und os.replace — dadurch gehen bei
gleichzeitigen Läufen nie Zeilen verloren. Protokollieren darf nie den Worker abbrechen:
alle Fehler hier werden verschluckt (Rückgabe False/0/None).

Nur Python-Standardbibliothek; Linux und macOS.
"""
import fcntl
import glob
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone

MAX_AGE_DAYS = 90            # Protokolleinträge älter als 90 Tage werden beim Start eines Laufs entfernt
LOCK_NAME = "runs.lock"    # Sperre für Anhängen und Cleanup (gleiches Lock für alle Schreiber)
LOG_NAME = "runs.jsonl"
# Logs written before the switch to English stay readable: their file, field names and values.
OLD_LOG_NAME = "laeufe.jsonl"
OLD_FIELDS = {"zeit": "time", "zeit_ms": "time_ms", "rolle": "role", "projekt": "project", "versuch": "attempt",
              "auftrag_zeichen": "brief_chars", "grund": "reason", "dauer_s": "duration_s", "wartezeit_s": "wait_time_s",
              "komprimierungen": "compactions", "max_kontext": "max_context", "ausgabe_token": "output_tokens",
              "abnahme": "acceptance", "ausgabe": "output"}
OLD_VALUES = {"abgebrochen": "cancelled", "keine": "none", "fehler": "error",
              "komprimierungsgrenze": "compaction_limit", "zusammenfassung_zu_lang": "summary_too_long"}
CANCELLED = ("CANCELLED", "cancelled")


def state_dir():
    """State-Ordner: ORCHESTRA_STATE_DIR oder ~/.local/state/orchestra."""
    return os.environ.get("ORCHESTRA_STATE_DIR") or os.path.expanduser(
        os.path.join("~", ".local", "state", "orchestra"))


def log_path(dir_=None):
    """Pfad der laufenden Protokoll-Datei."""
    return os.path.join(dir_ or state_dir(), LOG_NAME)


def _now_ms():
    return int(time.time() * 1000)


def _iso(time_ms):
    """Epochen-ms als ISO-8601 (UTC), für lesbare Ausgaben."""
    try:
        return datetime.fromtimestamp(time_ms / 1000.0, tz=timezone.utc).isoformat(timespec="seconds")
    except (OSError, ValueError, OverflowError):
        return None


def _lock(dir_):
    """Exklusive flock-Sperre öffnen (Datei <dir>/runs.lock). Rückgabe: Dateideskriptor.
    Fehlt der Ordner oder ist er nicht schreibbar, wirft os OSError — Aufrufer verschluckt das."""
    os.makedirs(dir_, exist_ok=True)
    fd = os.open(os.path.join(dir_, LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o666)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


# ---------------------------------------------------------------------------
# Anhängen
# ---------------------------------------------------------------------------

def event(event_id, event_kind, task, dir_state=None):
    """Gemeinsame Felder eines Ereignisses: id, event, zeit, task. Rolle/Projekt/Session
    ergänzt der Aufrufer (run_worker kennt sie, run_report nicht)."""
    now = _now_ms()
    ev = {"id": event_id, "event": event_kind, "task": task,
          "time_ms": now, "time": _iso(now)}
    return ev


def append(dir_=None, ev=None):
    """Ein Ereignis als JSON-Zeile anhängen. Rückgabe True/False — Fehler (Ordner nicht
    schreibbar, Platte voll) werden verschluckt: das Protokollieren ändert nie das
    Verhalten oder den Exit-Code eines Laufs."""
    try:
        dir_ = dir_ or state_dir()
        fd = _lock(dir_)
        try:
            line = (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8")
            log_fd = os.open(os.path.join(dir_, LOG_NAME), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
            try:
                os.write(log_fd, line)   # ein write unter Sperre: atomar gegen andere Schreiber
            finally:
                os.close(log_fd)
        finally:
            os.close(fd)                  # Schließen löst die Sperre
        return True
    except (OSError, TypeError, ValueError):
        return False


def read_events(dir_=None):
    """(Ereignisse, Anzahl beschädigter Zeilen). Datei fehlt oder ist unlesbar → ([], 0).
    Beschädigte Zeilen werden übersprungen und gezählt, sie verhindern die Auswertung nicht."""
    folder, events, corrupt = dir_ or state_dir(), [], 0
    for name in (OLD_LOG_NAME, LOG_NAME):
        try:
            with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as fh:
                lines = [line for line in fh if line.strip()]
        except OSError:
            continue
        for line in lines:
            try:
                ev = json.loads(line)
            except ValueError:
                ev = None
            if not isinstance(ev, dict):
                corrupt += 1
                continue
            if name == OLD_LOG_NAME:
                ev = {OLD_FIELDS.get(k, k): OLD_VALUES.get(v, v) if k in ("status", "grund", "abnahme") else v
                      for k, v in ev.items()}
            events.append(ev)
    return events, corrupt


def run_info(dir_task):
    """Angaben zum Lauf aus `.orchestra/<task>/run_info.json`; fehlt oder kaputt → {}."""
    try:
        with open(os.path.join(dir_task, "run_info.json"), encoding="utf-8") as fh:
            info = json.load(fh)
        return info if isinstance(info, dict) else {}
    except (OSError, ValueError):
        return {}


def write_run_info(dir_task):
    """`run_info.json` für einen neuen Lauf anlegen (Aufruf durch `orchestra worker`)."""
    try:
        attempt = max(1, int(os.environ.get("ORCHESTRA_ATTEMPT", "1")))
    except ValueError:
        attempt = 1
    try:
        with open(os.path.join(dir_task, "task.md"), encoding="utf-8", errors="replace") as fh:
            characters = len(fh.read())
    except OSError:
        characters = None
    info = {"id": uuid.uuid4().hex, "session": os.environ.get("CLAUDE_CODE_SESSION_ID") or None,
            "attempt": attempt, "brief_chars": characters,
            "output": os.environ.get("ORCHESTRA_OUTPUT") or None}
    with open(os.path.join(dir_task, "run_info.json"), "w", encoding="utf-8") as fh:
        json.dump(info, fh)


def clean_up(dir_=None, max_age_days=MAX_AGE_DAYS, now_ms=None):
    """Einträge älter als max_alt_tage Tage entfernen, ohne gleichzeitig angehängte Zeilen
    zu verlieren: unter derselben exclusiven Sperre wie alle Schreiber gelesen, gefiltert,
    in eine temporäre Datei geschrieben und per os.replace ersetzt. Beschädigte Zeilen bleiben
    liegen (sie haben kein Datum, nach dem sie ausgelert werden könnten).
    Rückgabe: Anzahl entfernter Einträge; bei jedem Fehler 0 (nie ein Abbruch)."""
    try:
        dir_ = dir_ or state_dir()
        cutoff = (now_ms if now_ms is not None else _now_ms()) - max_age_days * 86400 * 1000
        fd = _lock(dir_)
        try:
            path = os.path.join(dir_, LOG_NAME)
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    lines = fh.readlines()
            except OSError:
                return 0
            keep_lines = []
            for line in lines:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    ev = json.loads(stripped)
                except ValueError:
                    keep_lines.append(line)          # ohne Datum nicht alterbar → behalten
                    continue
                worker_time = ev.get("time_ms") if isinstance(ev, dict) else None
                if isinstance(worker_time, (int, float)) and worker_time < cutoff:
                    continue                          # zu alt → entfernen
                keep_lines.append(line)
            removed_lines = len(lines) - len(keep_lines)
            if removed_lines:
                tmp = path + f".tmp.{os.getpid()}"
                with open(tmp, "w", encoding="utf-8", errors="replace") as fh:
                    fh.writelines(keep_lines)
                os.replace(tmp, path)                  # atomar: laufende Schreiber öffnen danach den neuen Pfad
            return removed_lines
        finally:
            os.close(fd)
    except OSError:
        return 0


# ---------------------------------------------------------------------------
# Zusammenführen zu Versuchen
# ---------------------------------------------------------------------------

def _alive(pid):
    """Prozess am Leben? (kill -0; PermissionError heißt: lebt, gehört aber einem anderen Nutzer.)"""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as fh:
            if fh.read().rpartition(")")[2].split()[:1] == ["Z"]:
                return False   # beendet, nur vom Elternprozess noch nicht abgeholt
    except OSError:
        pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def merge(events):
    """Ereignisse je Versuch (id) zusammenführen; Reihenfolge nach Startzeit.

    merged status: result-Status (DONE/BLOCKED/FAILED/CHECK_FAILED/TIMEOUT) wenn vorhanden,
    sonst der End-Status des Aufsichtsprozesses (DONE/BLOCKED/FAILED/abgebrochen),
    sonst Lebenszeichen der pid: `läuft` oder `abgestürzt`."""
    attempts = {}
    for ev in events:
        if not isinstance(ev, dict):
            continue
        entry_id = ev.get("id")
        if not isinstance(entry_id, str) or not entry_id:
            continue
        v = attempts.setdefault(entry_id, {"id": entry_id})
        art = ev.get("event")
        for field_name in ("task", "role", "project", "session", "attempt", "pid",
                     "duration_s", "wait_time_s", "compactions", "max_context",
                     "output_tokens", "brief_chars", "reason", "exit_code", "time_ms"):
            if field_name in ev and v.get(field_name) is None:
                v[field_name] = ev[field_name]
        if art == "start":
            v["start_ms"] = ev.get("time_ms")
            if "attempt" in ev:
                v["attempt"] = ev["attempt"]
        elif art == "end":
            v["worker_status"] = ev.get("status")
            v["hat_end"] = True
        elif art == "result":
            v["result_status"] = ev.get("status")
            v["acceptance"] = ev.get("acceptance")
            v["hat_result"] = True
    output = []
    for v in attempts.values():
        pid = v.get("pid")
        if v.get("result_status") is not None:
            status = v["result_status"]
        elif v.get("worker_status") is not None:
            status = v["worker_status"]
        elif isinstance(pid, int) and pid > 0:
            status = "running" if _alive(pid) else "crashed"
        else:
            status = None                      # nicht bestimmbar (wird als „unbekannt" gezeigt)
        v["status"] = status
        output.append(v)
    output.sort(key=lambda v: (v.get("start_ms") or 0, v["id"]))
    return output


# ---------------------------------------------------------------------------
# Kennzahlen
# ---------------------------------------------------------------------------

def _quote(counter, denominator):
    """Anteil als (wert, zaehler, nenner); ohne Nenner nicht messbar (nie 0)."""
    return {"value": (counter / denominator) if denominator else None, "numerator": counter, "denominator": denominator}


def _find_master_log(session_id):
    """Claude-Protokoll der Master-Session. Der Projektordner im Pfad ist der Startordner des
    Masters, nicht unbedingt der des Tasks, deshalb überall nach der Session-ID suchen."""
    if not session_id:
        return None
    pattern = os.path.join(os.path.expanduser("~"), ".claude", "projects", "*", glob.escape(session_id) + ".jsonl")
    matches = glob.glob(pattern)
    return matches[0] if matches else None


def metrics(all_items, master_log=None, task_filter=None):
    """Die Kennzahlen aus self-improvement.md — nur die hier messbaren.
    Nicht Messbares ist None (JSON: null), nie 0.

    task_filter: mit `--task` ist `master_token_je_auftrag` immer nicht messbar —
    die gelesenen Token gehören der ganzen Session und lassen sich keinem einzelnen
    Task zuordnen (auch nicht bei gleichzeitigen --session-Filter)."""
    # Bewusst abgebrochene Läufe sagen nichts über die Qualität aus und zählen in keiner Quote.
    attempts = [v for v in all_items if v.get("status") not in CANCELLED]
    has_ended = [v for v in attempts if v.get("status") != "running"]
    # Erste Versuche mit Ergebnis; DONE ohne Abnahme-Befehl sagt nichts über die Abnahme aus.
    first_run = [v for v in attempts if v.get("attempt") == 1 and v.get("result_status")
             and not (v["result_status"] == "DONE" and v.get("acceptance") not in ("ok", "error"))]
    first_attempts = _quote(sum(1 for v in first_run if v["result_status"] == "DONE" and v.get("acceptance") == "ok"),
                           len(first_run))
    is_blocked = sum(1 for v in has_ended if v.get("reason") == "compaction_limit")
    blocked_share = _quote(is_blocked, len(has_ended))
    # Verloren: beendet ohne verwertbares Ergebnis. Wird nachgebessert (DONE, Abnahme fehler), baut der
    # nächste Versuch darauf auf, das zählt nicht als verloren.
    not_done = [v for v in has_ended if v.get("status") != "DONE"]
    durations = [v["duration_s"] for v in not_done if isinstance(v.get("duration_s"), (int, float))]
    measurable = bool(has_ended) and (not not_done or bool(durations))
    lost_worker_time = {"value": sum(durations) if measurable else None,
                 "runs": len(not_done), "ohne_dauer": len(not_done) - len(durations)}
    # Gelesene Token der ganzen Session durch die abgeschlossenen Aufträge. Zeitfenster je Auftrag
    # würden sich bei gleichzeitigen Aufträgen überlappen und doppelt zählen.
    master = {"value": None, "completed_tasks": 0,
              "reason": "nur mit --session und vorhandenem Claude-Protokoll"}
    if task_filter is not None:
        # Session-Token sind einer Session zugeordnet, nicht einem Task → nie messbar,
        # auch wenn ein Claude-Protokoll vorhanden ist.
        master["reason"] = ("Task-Filter: die Token der ganzen Session lassen sich "
                           "keinem einzelnen Task zuordnen")
    elif master_log:
        finished = {(v.get("project"), v.get("task")) for v in attempts
                  if v.get("status") == "DONE" and v.get("acceptance") != "error"}
        try:
            from claude_log import claude_log_stats
            read_stats = claude_log_stats(master_log, 0, float("inf"))
        except (ImportError, OSError):
            read_stats = None
        if not finished:
            master["reason"] = "kein abgeschlossener Auftrag"
        elif read_stats and read_stats["calls"]:
            total = read_stats["new"] + read_stats["cache_read"]
            master = {"value": total / len(finished), "completed_tasks": len(finished),
                      "tokens_total": total, "reason": None}
    return {"attempts": len(all_items),
            "first_try_accepted": first_attempts,
            "blocked_by_compaction_limit": blocked_share,
            "lost_worker_time": lost_worker_time,
            "master_tokens_per_task": master}


# ---------------------------------------------------------------------------
# `orchestra stats`
# ---------------------------------------------------------------------------

def _fmt(value, unit=""):
    """Anzeige eines Werts oder „nicht messbar"."""
    if value is None:
        return "nicht messbar"
    if isinstance(value, float):
        return f"{value:.1f}{unit}"
    return f"{value}{unit}"


def _percent(quote):
    """„3 von 5 (60 %)“ oder „nicht messbar“."""
    if quote["denominator"] == 0:
        return "nicht messbar"
    return f"{quote['numerator']} von {quote['denominator']} ({quote['value'] * 100:.0f} %)"


def stats(argv):
    """`orchestra stats [--session ID] [--task NAME] [--json]` — Liste der Läufe und
    Kennzahlen. `--task` filtert exakt auf den Task-Namen (nach dem Zusammenführen zu
    Versuchen); mit `--session` gilt beides zusammen als UND."""
    session_filter = None
    task_filter = None
    as_json = False
    usage = "usage: orchestra stats [--session ID] [--task NAME] [--json]"
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--session" and i + 1 < len(argv):
            session_filter = argv[i + 1]; i += 2
        elif arg == "--task" and i + 1 < len(argv) and not argv[i + 1].startswith("-"):
            task_filter = argv[i + 1]; i += 2
        elif arg == "--json":
            as_json = True; i += 1
        else:
            if arg == "--task":
                print("stats: --task erwartet einen Wert (Name des Tasks)", file=sys.stderr)
            else:
                print(f"stats: unbekannte Option: {arg}", file=sys.stderr)
            print(usage, file=sys.stderr)
            return 2
    dir_ = state_dir()
    events, corrupt = read_events(dir_)
    attempts = merge(events)
    if task_filter is not None:
        # exakter Namensvergleich, kein Teiltreffer; ohne Projektfilter: derselbe
        # Task-Name in mehreren Projekten zeigt alle Treffer
        attempts = [v for v in attempts if v.get("task") == task_filter]
    if session_filter is not None:
        attempts = [v for v in attempts if v.get("session") == session_filter]
    session_ids = sorted({v["session"] for v in attempts if v.get("session")})
    master_log = _find_master_log(session_filter)
    metrics_data = metrics(attempts, master_log, task_filter)

    if as_json:
        print(json.dumps({"protokoll": log_path(dir_), "attempts": attempts,
                          "corrupt_lines": corrupt, "metrics": metrics_data}, ensure_ascii=False))
        return 0

    print(f"Laufprotokoll: {log_path(dir_)}  ({len(attempts)} Versuche, "
          f"{corrupt} beschädigte Zeilen übersprungen)")
    if not attempts:
        print("(keine Läufe aufgezeichnet)")
    for v in attempts:
        worker_time = v.get("time") or (v.get("start_ms") and _iso(v["start_ms"]) or "–")
        session = (v.get("session") or "–")
        session = session if len(session) <= 12 else session[:12] + "…"
        acceptance = v.get("acceptance") or "none"
        duration = _fmt(v.get("duration_s"), " s")
        print(f"{worker_time}  {v.get('task') or '–'}  Versuch {v.get('attempt') or '–'}  "
              f"{v.get('status') or 'unknown'}{' (' + v['reason'] + ')' if v.get('reason') else ''}  Dauer {duration}  Abnahme {acceptance}  "
              f"Session {session}")
    print("Kennzahlen:")
    print(f"  Anteil beim ersten Versuch abgenommen: {_percent(metrics_data['first_try_accepted'])}")
    print(f"  Anteil BLOCKED wegen Komprimierungsgrenze: "
          f"{_percent(metrics_data['blocked_by_compaction_limit'])}")
    lost_worker_time_metric = metrics_data["lost_worker_time"]
    if lost_worker_time_metric["value"] is None:
        print("  Verlorene Worker-Zeit: nicht messbar")
    else:
        extra_dir = f" ({lost_worker_time_metric['ohne_dauer']} ohne Dauerangabe)" if lost_worker_time_metric["ohne_dauer"] else ""
        print(f"  Verlorene Worker-Zeit: {_fmt(lost_worker_time_metric['value'], ' s')} "
              f"({lost_worker_time_metric['runs']} Läufe ohne DONE){extra_dir}")
    mt = metrics_data["master_tokens_per_task"]
    if mt["value"] is None:
        print(f"  Vom Master gelesene Token je abgeschlossenem Auftrag: nicht messbar ({mt['reason']})")
    else:
        print(f"  Vom Master gelesene Token je abgeschlossenem Auftrag: {mt['value']:.0f} "
              f"({mt['completed_tasks']} abgeschlossene Aufträge, "
              f"insgesamt {mt['tokens_total']})")
    if task_filter is not None and not attempts:
        in_session = f" in der Session {session_filter}" if session_filter else ""
        print(f"(kein Lauf des Tasks {task_filter}{in_session})", file=sys.stderr)
    elif session_filter and not session_ids:
        print(f"(keine Läufe der Session {session_filter})", file=sys.stderr)
    return 0


def main(argv):
    if len(argv) >= 2 and argv[1] == "stats":
        return stats(argv[2:])
    if len(argv) == 3 and argv[1] == "run-info":   # intern, von `orchestra worker`
        write_run_info(argv[2])
        return 0
    print("usage: run_log.py stats [--session ID] [--task NAME] [--json]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))