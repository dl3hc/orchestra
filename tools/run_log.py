#!/usr/bin/env python3
"""Run log (`runs.jsonl`) and `orchestra stats`.

Every worker attempt is logged with three events sharing one `id` (`orchestra worker`
stores them with session, attempt and brief length in `.orchestra/<task>/run_info.json`,
because environment variables do not reach a Herdr pane):

- `start`  (run_worker): time, session, project, role, task, attempt, pid — before the start.
- `end`    (run_worker): duration, wait time, compactions, largest context,
  output tokens, status, reason, exit code, brief length — after opencode ends.
- `result` (run_report): status of the orchestrated overall rating (DONE/BLOCKED/FAILED/
  CHECK_FAILED/TIMEOUT) and acceptance (ok/error/none) — exactly once per attempt.
  DONE with acceptance `error` means: the worker fixes it in a further attempt.

`orchestra stats [--session ID] [--task NAME] [--json]` merges the events per attempt
and computes the metrics from self-improvement.md. `--session` and `--task`
filter (together as AND, exact name comparison after merging).

Appending: one JSON line per event, a single os.write on an O_APPEND descriptor
under an exclusive flock lock (`<state>/runs.lock`). Every writer holds the same lock;
the 90-day cleanup writes via a temporary file and os.replace — so lines are never lost
during concurrent runs. Logging must never abort the worker:
all errors here are swallowed (returns False/0/None).

Python standard library only; Linux and macOS.
"""
import fcntl
import glob
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone

MAX_AGE_DAYS = 90            # log entries older than 90 days are removed when a run starts
LOCK_NAME = "runs.lock"    # lock for appending and cleanup (same lock for all writers)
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
    """State folder: ORCHESTRA_STATE_DIR or ~/.local/state/orchestra."""
    return os.environ.get("ORCHESTRA_STATE_DIR") or os.path.expanduser(
        os.path.join("~", ".local", "state", "orchestra"))


def log_path(dir_=None):
    """Path of the current log file."""
    return os.path.join(dir_ or state_dir(), LOG_NAME)


def _now_ms():
    return int(time.time() * 1000)


def _iso(time_ms):
    """Epoch ms as ISO-8601 (UTC), for readable output."""
    try:
        return datetime.fromtimestamp(time_ms / 1000.0, tz=timezone.utc).isoformat(timespec="seconds")
    except (OSError, ValueError, OverflowError):
        return None


def _lock(dir_):
    """Open an exclusive flock lock (file <dir>/runs.lock). Returns: file descriptor.
    If the folder is missing or not writable, os raises OSError — the caller swallows it."""
    os.makedirs(dir_, exist_ok=True)
    fd = os.open(os.path.join(dir_, LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o666)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


# ---------------------------------------------------------------------------
# Appending
# ---------------------------------------------------------------------------

def event(event_id, event_kind, task, dir_state=None):
    """Common fields of an event: id, event, time, task. Role/project/session
    are added by the caller (run_worker knows them, run_report does not)."""
    now = _now_ms()
    ev = {"id": event_id, "event": event_kind, "task": task,
          "time_ms": now, "time": _iso(now)}
    return ev


def append(dir_=None, ev=None):
    """Append one event as a JSON line. Returns True/False — errors (folder not
    writable, disk full) are swallowed: logging never changes the
    behavior or exit code of a run."""
    try:
        dir_ = dir_ or state_dir()
        fd = _lock(dir_)
        try:
            line = (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8")
            log_fd = os.open(os.path.join(dir_, LOG_NAME), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
            try:
                os.write(log_fd, line)   # one write under the lock: atomic against other writers
            finally:
                os.close(log_fd)
        finally:
            os.close(fd)                  # closing releases the lock
        return True
    except (OSError, TypeError, ValueError):
        return False


def read_events(dir_=None):
    """(events, number of corrupt lines). File missing or unreadable → ([], 0).
    Corrupt lines are skipped and counted; they do not block the evaluation."""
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
    """Run details from `.orchestra/<task>/run_info.json`; missing or broken → {}."""
    try:
        with open(os.path.join(dir_task, "run_info.json"), encoding="utf-8") as fh:
            info = json.load(fh)
        return info if isinstance(info, dict) else {}
    except (OSError, ValueError):
        return {}


def write_run_info(dir_task):
    """Create `run_info.json` for a new run (called by `orchestra worker`)."""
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
            "output": os.environ.get("ORCHESTRA_OUTPUT") or None,
            "model": os.environ.get("ORCHESTRA_MODEL") or None,
            "role": os.environ.get("ORCHESTRA_ROLE") or None}
    with open(os.path.join(dir_task, "run_info.json"), "w", encoding="utf-8") as fh:
        json.dump(info, fh)


def clean_up(dir_=None, max_age_days=MAX_AGE_DAYS, now_ms=None):
    """Remove entries older than max_age_days days without losing lines appended at the
    same time: read, filter, write to a temporary file and replace via os.replace, all
    under the same exclusive lock as every writer. Corrupt lines stay
    (they have no date to age them out).
    Returns: number of removed entries; 0 on any error (never an abort)."""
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
                    keep_lines.append(line)          # no date, cannot age out → keep
                    continue
                worker_time = ev.get("time_ms") if isinstance(ev, dict) else None
                if isinstance(worker_time, (int, float)) and worker_time < cutoff:
                    continue                          # too old → remove
                keep_lines.append(line)
            removed_lines = len(lines) - len(keep_lines)
            if removed_lines:
                tmp = path + f".tmp.{os.getpid()}"
                with open(tmp, "w", encoding="utf-8", errors="replace") as fh:
                    fh.writelines(keep_lines)
                os.replace(tmp, path)                  # atomic: running writers then open the new path
            return removed_lines
        finally:
            os.close(fd)
    except OSError:
        return 0


# ---------------------------------------------------------------------------
# Merge into attempts
# ---------------------------------------------------------------------------

def _alive(pid):
    """Process alive? (kill -0; PermissionError means: alive, but owned by another user.)"""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as fh:
            if fh.read().rpartition(")")[2].split()[:1] == ["Z"]:
                return False   # finished, not yet reaped by the parent process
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
    """Merge events per attempt (id); order by start time.

    merged status: the result status (DONE/BLOCKED/FAILED/CHECK_FAILED/TIMEOUT) if present,
    else the supervisor process's end status (DONE/BLOCKED/FAILED/cancelled),
    else a sign of life from the pid: `running` or `crashed`."""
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
            status = None                      # not determinable (shown as unknown)
        v["status"] = status
        output.append(v)
    output.sort(key=lambda v: (v.get("start_ms") or 0, v["id"]))
    return output


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def _quote(counter, denominator):
    """Share as (value, numerator, denominator); without a denominator not measurable (never 0)."""
    return {"value": (counter / denominator) if denominator else None, "numerator": counter, "denominator": denominator}


def _find_master_log(session_id):
    """Claude log of the master session. The project folder in the path is the start folder of
    the master, not necessarily that of the task, so search everywhere for the session ID."""
    if not session_id:
        return None
    pattern = os.path.join(os.path.expanduser("~"), ".claude", "projects", "*", glob.escape(session_id) + ".jsonl")
    matches = glob.glob(pattern)
    return matches[0] if matches else None


def metrics(all_items, master_log=None, task_filter=None):
    """The metrics from self-improvement.md — only the ones measurable here.
    Not measurable is None (JSON: null), never 0.

    task_filter: with `--task`, `master_tokens_per_task` is always not measurable —
    the read tokens belong to the whole session and cannot be assigned to a single
    task (also with a concurrent --session filter)."""
    # Deliberately cancelled runs say nothing about quality and count in no share.
    attempts = [v for v in all_items if v.get("status") not in CANCELLED]
    has_ended = [v for v in attempts if v.get("status") != "running"]
    # First attempts with a result; DONE without an acceptance command says nothing about acceptance.
    first_run = [v for v in attempts if v.get("attempt") == 1 and v.get("result_status")
             and not (v["result_status"] == "DONE" and v.get("acceptance") not in ("ok", "error"))]
    first_attempts = _quote(sum(1 for v in first_run if v["result_status"] == "DONE" and v.get("acceptance") == "ok"),
                           len(first_run))
    is_blocked = sum(1 for v in has_ended if v.get("reason") == "compaction_limit")
    blocked_share = _quote(is_blocked, len(has_ended))
    # Lost: ended without a usable result. If it is reworked (DONE, acceptance error), the
    # next attempt builds on it; that does not count as lost.
    not_done = [v for v in has_ended if v.get("status") != "DONE"]
    durations = [v["duration_s"] for v in not_done if isinstance(v.get("duration_s"), (int, float))]
    measurable = bool(has_ended) and (not not_done or bool(durations))
    lost_worker_time = {"value": sum(durations) if measurable else None,
                 "runs": len(not_done), "ohne_dauer": len(not_done) - len(durations)}
    # Read tokens of the whole session divided by the completed briefs. Per-brief time
    # windows would overlap for concurrent briefs and count twice.
    master = {"value": None, "completed_tasks": 0,
              "reason": "only with --session and a present Claude log"}
    if task_filter is not None:
        # Session tokens belong to a session, not a task → never measurable,
        # even with a Claude log present.
        master["reason"] = ("Task filter: the tokens of the whole session cannot "
                           "be assigned to a single task")
    elif master_log:
        finished = {(v.get("project"), v.get("task")) for v in attempts
                  if v.get("status") == "DONE" and v.get("acceptance") != "error"}
        try:
            from claude_log import claude_log_stats
            read_stats = claude_log_stats(master_log, 0, float("inf"))
        except (ImportError, OSError):
            read_stats = None
        if not finished:
            master["reason"] = "no completed brief"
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
    """Display of a value or 'not measurable'."""
    if value is None:
        return "not measurable"
    if isinstance(value, float):
        return f"{value:.1f}{unit}"
    return f"{value}{unit}"


def _percent(quote):
    """'3 of 5 (60 %)' or 'not measurable'."""
    if quote["denominator"] == 0:
        return "not measurable"
    return f"{quote['numerator']} of {quote['denominator']} ({quote['value'] * 100:.0f} %)"


def stats(argv):
    """`orchestra stats [--session ID] [--task NAME] [--json]` — list of runs and
    metrics. `--task` filters exactly on the task name (after merging into
    attempts); with `--session` both apply together as AND."""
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
                print("stats: --task expects a value (the task name)", file=sys.stderr)
            else:
                print(f"stats: unknown option: {arg}", file=sys.stderr)
            print(usage, file=sys.stderr)
            return 2
    dir_ = state_dir()
    events, corrupt = read_events(dir_)
    attempts = merge(events)
    if task_filter is not None:
        # exact name comparison, no partial match; without a project filter: the
        # same task name in several projects shows all matches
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

    print(f"Run log: {log_path(dir_)}  ({len(attempts)} attempts, "
          f"{corrupt} corrupt lines skipped)")
    if not attempts:
        print("(no runs recorded)")
    for v in attempts:
        worker_time = v.get("time") or (v.get("start_ms") and _iso(v["start_ms"]) or "–")
        session = (v.get("session") or "–")
        session = session if len(session) <= 12 else session[:12] + "…"
        acceptance = v.get("acceptance") or "none"
        duration = _fmt(v.get("duration_s"), " s")
        print(f"{worker_time}  {v.get('task') or '–'}  Attempt {v.get('attempt') or '–'}  "
              f"{v.get('status') or 'unknown'}{' (' + v['reason'] + ')' if v.get('reason') else ''}  "
              f"Duration {duration}  Acceptance {acceptance}  "
              f"Session {session}")
    print("Metrics:")
    print(f"  Accepted at first attempt: {_percent(metrics_data['first_try_accepted'])}")
    print(f"  Share BLOCKED due to compaction limit: "
          f"{_percent(metrics_data['blocked_by_compaction_limit'])}")
    lost_worker_time_metric = metrics_data["lost_worker_time"]
    if lost_worker_time_metric["value"] is None:
        print("  Lost worker time: not measurable")
    else:
        extra_dir = f" ({lost_worker_time_metric['ohne_dauer']} without duration)" if lost_worker_time_metric["ohne_dauer"] else ""
        print(f"  Lost worker time: {_fmt(lost_worker_time_metric['value'], ' s')} "
              f"({lost_worker_time_metric['runs']} runs without DONE){extra_dir}")
    mt = metrics_data["master_tokens_per_task"]
    if mt["value"] is None:
        print(f"  Tokens read by master per completed brief: not measurable ({mt['reason']})")
    else:
        print(f"  Tokens read by master per completed brief: {mt['value']:.0f} "
              f"({mt['completed_tasks']} completed briefs, "
              f"{mt['tokens_total']} total)")
    if task_filter is not None and not attempts:
        in_session = f" in session {session_filter}" if session_filter else ""
        print(f"(no run of task {task_filter}{in_session})", file=sys.stderr)
    elif session_filter and not session_ids:
        print(f"(no runs of session {session_filter})", file=sys.stderr)
    return 0


def main(argv):
    if len(argv) >= 2 and argv[1] == "stats":
        return stats(argv[2:])
    if len(argv) == 3 and argv[1] == "run-info":   # internal, from `orchestra worker`
        write_run_info(argv[2])
        return 0
    print("usage: run_log.py stats [--session ID] [--task NAME] [--json]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))