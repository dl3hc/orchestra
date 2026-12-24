#!/usr/bin/env python3
"""Supervision of exactly one worker — called via exec by `orchestra _run`.

Flow (brief t6-run):
1. Write own PID to .orchestra/<task>/pid (needed by `orchestra wait`) so that a
   crash can be detected.
2. Acquire a slot: machine-wide at most ORCHESTRA_MAX_WORKERS (default 1, invalid values
   or < 1 → 1) workers at the same time, across projects too. Implementation: per slot a
   file <state>/slots/slot-i with an exclusive flock lock (LOCK_EX|LOCK_NB); the file handle
   stays open until the process ends and gets the close-on-exec flag so it is not inherited
   by opencode (a crash of the supervisor process frees the slot, because the
   kernel closes the open handles).
3. Start `opencode run --agent <role> --auto --title <task> --file .orchestra/<task>/task.md <msg>`;
   text msg unchanged from the previous `_run`; pass stdout/stderr through unbuffered.
4. Monitor compactions: every ORCHESTRA_POLL (default 5) seconds query the OpenCode database
   read-only (path overridable via
   ORCHESTRA_OPENCODE_DB). Only sessions after the start of this run (title==task,
   directory==project folder) plus their children; count messages with type "compaction".
   More than ORCHESTRA_MAX_COMPACTIONS (default 3) → keep going only while the result grows from one
   compaction to the next (class Limit), never above 5. Otherwise terminate opencode (SIGTERM,
   after 10 s SIGKILL), print a message, last line ORCHESTRA_BLOCKED <task>. Read errors are never
   termination-relevant.
5. After the end write .orchestra/<task>/stats.json (values that cannot be determined: null).
6. Pass through the exit code of opencode; 0 for BLOCKED by the limit. SIGTERM/SIGINT to
   run_worker also terminates opencode.

Only Python standard library; runs on Linux and macOS (no flock/timeout/jq, no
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
    """Integer from the environment; invalid values (empty, not a number) → default."""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def main(argv):
    if len(argv) != 3:
        print("usage: run_worker.py <role> <task>", file=sys.stderr)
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

    # 1. Own PID: `orchestra wait` detects crashes via it (kill -0). The file stays in place.
    with open(os.path.join(dir_, "pid"), "w", encoding="utf-8") as fh:
        fh.write(f"{os.getpid()}\n")
    try:
        os.unlink(os.path.join(dir_, "stats.json"))   # never show values of an earlier run as those of this run
    except OSError:
        pass

    # Run log (tools/run_log.py): errors there never change the run.
    info = run_log.run_info(dir_)
    run_id = info.get("id") or uuid.uuid4().hex
    output = info.get("output")     # result file from `orchestra run --output`
    run_log.clean_up(state_dir)
    run_log.append(state_dir, dict(
        run_log.event(run_id, "start", task), role=role, project=project, pid=os.getpid(),
        session=info.get("session"), attempt=info.get("attempt"), brief_chars=info.get("brief_chars")))

    def final_step(status, reason, *values):
        """Write stats.json and the `end` event; values as in write_stats from duration_s on."""
        stats = write_stats(dir_, *values)
        run_log.append(state_dir, dict(
            run_log.event(run_id, "end", task), status=status, reason=reason, **stats))

    proc = None
    stop_signal = None          # signal that reached us (→ terminate opencode, exit 128+n)
    stopped = threading.Event()

    def on_signal(signum, _frame):
        nonlocal stop_signal
        stop_signal = signum
        stopped.set()
        # Pass the same signal to opencode; crash detection runs via the pid file.
        if proc is not None and proc.poll() is None:
            for pid in [proc.pid] + descendants(proc.pid):   # collect children now, later they are orphaned
                try:
                    os.kill(pid, signum)
                except OSError:
                    pass

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGHUP, on_signal)   # Herdr pane was closed

    # 2. Acquire a slot (blocks until a slot is free; reports exactly once).
    t_wait = time.monotonic()
    slot_fd = acquire_slot(max_workers, state_dir, stopped)
    wait_time_s = time.monotonic() - t_wait
    if not stopped.is_set():
        open(os.path.join(dir_, "started"), "w").close()   # from here on the time limit of `orchestra run` counts
    if stopped.is_set():
        # SIGTERM/SIGINT while waiting for a slot: terminate immediately.
        final_step("cancelled", None, time.monotonic() - t_start, wait_time_s, 0, None, None, None)
        sys.exit(128 + (stop_signal or signal.SIGTERM))

    # Text msg unchanged from the previous bin/orchestra _run:
    msg = (f"Task name: {task}. The brief is in the attached file "
           f".orchestra/{task}/task.md. If .orchestra/{task}/handoff.md already exists, "
           f"continue there.")
    if output:
        msg += (f" Result file: {os.path.join(project, output)} (exactly this path, not the task folder). Write it section by section from the start. After every compaction "
                f"of your context, first add the partial result there and name what is still missing.")
    role_model = f"workers.roles.{role}.model"
    model = orch_config.validate(setting, role_model if role_model in orch_config.SCHEMA else "workers.model")
    overview = os.path.join(".orchestra", "overview.md")
    if os.path.exists(os.path.join(project, overview)):
        msg += (f" Read {overview} first: project structure and findings so far. Check findings marked as unverified "
                f"before you rely on them.")
    cmd = ["opencode", "run", "--agent", role, "--model", model, "--auto", "--title", task,
           "--file", os.path.join(".orchestra", task, "task.md"), msg]

    proc = subprocess.Popen(cmd, cwd=project)  # stdout/stderr inherited → pass through unbuffered

    # 4. Monitor compactions while opencode runs. The poll interval applies to the
    # database; the end of opencode is noticed with finer granularity so that a
    # fast worker does not add poll_interval seconds of latency.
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
    # One last query after the end: count messages that may not be committed yet.
    if not stopped.is_set():
        compactions, max_context, output_token_count = db_stats(db_path, task, project, start_ms)

    rc = proc.returncode
    duration_s = time.monotonic() - t_start

    if stopped.is_set():
        kill_proc(proc)   # in case opencode ignores the signal
        # SIGTERM/SIGINT to us: opencode is terminated, exit code like death by signal (128+n).
        final_step("cancelled", None, duration_s, wait_time_s, compactions, max_context, output_token_count, None)
        os.close(slot_fd)
        sys.exit(128 + (stop_signal or signal.SIGTERM))

    if blocked_by_limit:
        print(f"orchestra: {compactions} compactions, limit {max_compactions} (with a growing result {boundary.hard}). "
              f"Brief is too large for one worker: split it and restart.", flush=True)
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


HARD_LIMIT = 5     # compactions that even a run with a growing result never exceeds


class Limit:
    """Decides at each new compaction whether the run must end.

    Above the soft limit it continues only if the result has changed since the previous
    compaction. fingerprint() provides its fingerprint, None = not measurable."""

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
            print(f"orchestra: {count} compactions (limit {self.soft}). The brief is probably too large.",
                  flush=True)
        return self.finish_run


def output_size(project, output):
    """Fingerprint of the result: content of the result file, otherwise the Git state without .orchestra/.
    None if the file is missing or empty, or without a Git repository."""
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
    """One slot = one file with an exclusive flock lock. Blocks until free; exactly one
    message when waiting is needed. The handle gets CLOSE-ON-EXEC (not inheritable by opencode)
    and stays open until the process ends — a crash frees the slot.
    Waits on `stopped`: SIGTERM/SIGINT while waiting ends the wait.
    Returns: file descriptor or -1 (terminated by signal)."""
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
            fcntl.fcntl(fd, fcntl.F_SETFD, fcntl.FD_CLOEXEC)   # do not inherit by opencode
            return fd
        if not reported:
            print(f"orchestra: waiting for a free worker slot (at most {max_workers} at the same time)",
                  flush=True)
            reported = True
        time.sleep(2)
    return -1


def reported_done(dir_, task):
    """Has the worker already printed its completion message? Then it counts, even above the limit."""
    try:
        with open(os.path.join(dir_, "log.txt"), encoding="utf-8", errors="replace") as fh:
            return re.search(rf"ORCHESTRA_(DONE|BLOCKED) {re.escape(task)}", fh.read()) is not None
    except OSError:
        return False


def db_stats(db_path, task, project, start_ms):
    """Query the OpenCode database read-only: (compactions, max_context, output_tokens).

    Only sessions created after start_ms (title==task, directory==project folder),
    plus their children (parent_id, recursively). Any error (file missing, locked, different
    schema) → (0, None, None), never a termination. Tokens/computation:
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
        # Missing, locked, different schema: never lead to termination.
        return 0, None, None
    finally:
        try:
            con.close()
        except Exception:
            pass


def descendants(pid):
    """PIDs of all child processes of pid, also indirect ones (via /proc; empty without /proc)."""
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
    """Terminate opencode, then everything it started that is still alive (e.g. long tests)."""
    children_map = descendants(proc.pid) if proc.poll() is None else []
    _kill_opencode(proc)
    for pid in children_map:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def _kill_opencode(proc):
    """Terminate opencode: SIGTERM, after 10 s SIGKILL. Returns the exit code (or None)."""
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


# Known messages at the end of log.txt → cause in the run log, so errors can be counted across sessions
ERROR_PATTERNS = (
    ("Compaction summary reached the output token limit", "summary_too_long"),
    ("Unsupported package", "opencode_start_error"),
    ("Agent not found", "opencode_start_error"),
)


def error_cause(dir_):
    """Cause of a run without a completion message from the last 50 log lines, otherwise `unknown`."""
    try:
        with open(os.path.join(dir_, "log.txt"), encoding="utf-8", errors="replace") as fh:
            ende = "".join(fh.readlines()[-50:])
    except OSError:
        return "unknown"
    return next((root_cause for pattern, root_cause in ERROR_PATTERNS if pattern in ende), "unknown")


def reported_status(dir_, task):
    """Completion message from log.txt as DONE or BLOCKED, without message FAILED (like `orchestra wait`)."""
    for _ in range(5):   # tee may still be writing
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
    """stats.json with the measured values of the run; values that cannot be determined are null."""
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
        pass   # not determinable — the brief does not fail because of the report
    return stats


if __name__ == "__main__":
    main(sys.argv)
