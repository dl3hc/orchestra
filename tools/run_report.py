#!/usr/bin/env python3
"""`orchestra run` — start workers, wait, run the acceptance check, print exactly one short report.

Called by bin/orchestra (case run):

    run_report.py <role> <task> <brief-file> [--check "<command>"] [--retries N]
                  [--timeout S] [--after <task>[,<task>]] --orchestra <path-to-orchestra>

Flow:
- Start state (only when a Git repo): capture working tree + non-ignored unversioned files
  as a snapshot via a TEMPORARY index (GIT_INDEX_FILE). The real index, stash
  and branches stay untouched.
- Start workers: each via `orchestra worker` (same code as `orchestra worker`,
  also with a Herdr pane). Without Herdr the worker runs in the background; its live output goes
  only to log.txt, never to our stdout.
- Wait: via `orchestra wait` (DONE/BLOCKED/FAILED/TIMEOUT — identical semantics).
- --check: after ORCHESTRA_DONE run the command with bash -c in the project folder, output to
  .orchestra/<task>/check.txt. Exit != 0 → brief = original brief + section
  "## Acceptance feedback (attempt k)" and restart the worker, at most --retries times
  (default 2). The feedback replaces the previous one. On BLOCKED/TIMEOUT no restart; on FAILED
  (crash, truncated answer) continue once from the handoff, counts as an attempt.
- --after <task>[,<task>]: waits for the predecessor tasks of the same project (.orchestra/<task>/run.json);
  starts only when all are DONE. Otherwise immediately ORCHESTRA_SKIPPED (exit 6), without starting a worker.
  Whoever waits for predecessors takes no worker slot; the time limit counts only from the real start.
- Short report (at most 6000 characters) on stdout: status line, run statistics (stats.json),
  acceptance, warnings (deleted files, removed test functions, new skip/xfail),
  changed files (+/-), handoff (trimmed in the middle if needed).

Exit codes: 0 DONE (acceptance OK or none), 1 FAILED, 2 BLOCKED, 3 acceptance failed,
4 timeout, 5 CANCELLED (orchestra cancel), 6 SKIPPED (--after: a predecessor is not DONE → task not started).
Every run writes .orchestra/<task>/run.json (status, pid, time, predecessors; atomically via
tmp + os.replace). --after waits for the predecessor tasks of the same project and starts
only when all are DONE. Python standard library only; Linux and macOS.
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

import memory_service
import models
import orch_config
import run_log

REPORT_LIMIT = 5880          # at most 6000 characters together with MEMORY_NOTE
# The master reads the report anyway: a reminder here saves the stop hook's question (memory_hook.py).
MEMORY_NOTE = "Before the final report: MEMORY-CHECK (record durable, verified knowledge, otherwise nothing)"
CHECK_TAIL_LINES = 30          # lines of the acceptance output in the report (ERROR case)
FEEDBACK_TAIL_LINES = 60       # lines of the acceptance output in the new brief
MAX_CHANGED_ENTRIES = 30
CHECK_TIMEOUT = 1800           # seconds; a hanging acceptance check should not block the run forever


# ---------------------------------------------------------------------------
# Git: before/after snapshot via a temporary index
# ---------------------------------------------------------------------------

class GitState:
    """Snapshot of the working tree (including non-ignored, unversioned files).

    The snapshot uses a temporary index (GIT_INDEX_FILE): the real index, stash and
    branches stay untouched; existing uncommitted user changes are not touched either
    (read only)."""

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
        """Tree hash of the current working tree or None (no repo / error)."""
        if not self.enabled:
            return None
        fd, idx = tempfile.mkstemp(prefix="orchestra-run-index-")
        os.close(fd)
        os.unlink(idx)   # let git create the index anew
        env = dict(os.environ, GIT_INDEX_FILE=idx)
        try:
            self._git(["add", "-A"], env=env, check=True)
            r = self._git(["write-tree"], env=env, check=True)
            return r.stdout.decode().strip() or None
        except (RuntimeError, OSError):
            self.enabled = False      # snapshot broken: treat warnings/files as "no git repo"
            return None
        finally:
            try:
                os.unlink(idx)
            except OSError:
                pass

    def prefix(self):
        """Path of the project folder in the repository, "" or with a slash at the end: git names paths from the top."""
        r = self._git(["rev-parse", "--show-prefix"])
        return r.stdout.decode(errors="replace").strip("\n") if r is not None and r.returncode == 0 else ""

    def files(self, tree):
        """Set of paths in a tree hash."""
        if not tree:
            return set()
        r = self._git(["ls-tree", "-r", "--name-only", tree])
        if r is None or r.returncode != 0:
            return set()
        out = r.stdout.decode(errors="replace")
        return {l for l in out.splitlines() if l}

    def diff(self, before, after):
        """Diff of two trees without context lines (text)."""
        r = self._git(["diff", "--no-ext-diff", "--no-color", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/",
                       "-U0", before, after])
        return r.stdout.decode(errors="replace") if r is not None and r.returncode == 0 else ""

    def numstat(self, before, after):
        """[(added, deleted lines, path)] between two trees.

        Without rename detection: every change is an addition (+N -0), a deletion (+0 -N)
        or a modification. Git reports binary files as '-' → None."""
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
# Warnings: deleted files, removed test functions, new skip/xfail
# ---------------------------------------------------------------------------

TEST_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)|^\s*(?:it|test)\(\s*(['\"`].+?['\"`])|^func\s+(Test\w+)")
TEST_OFF = re.compile(r"\bskip(?:if|test)?\b|\bxfail\b|\b(?:it|test|describe)\.skip\b|\bx(?:it|describe)\(", re.I)


def _is_test_file(path):
    """Heuristic: test file = file name contains 'test' (test_x.py, x_test.go, a.test.js, …)."""
    return "test" in os.path.basename(path).lower()


def compute_warnings(git, before_tree, after_tree):
    """Rule-based warnings from the diff of the two states (empty = none): deleted files, test functions
    that no longer appear in any test file (moving does not count), newly added skip/xfail in test files."""
    if not git.enabled or not before_tree or not after_tree:
        return ["no git repo"]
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
    gone = [f"{n}  (formerly: {f})" for n, f in removed.items() if n not in added]
    return [f"{title}: {len(items)}; " + "; ".join(i[:160] for i in items[:10]) + (" …" if len(items) > 10 else "")
            for title, items in (("deleted files", deleted), ("removed test functions", gone),
                                 ("new skip/xfail", skips)) if items]


# ---------------------------------------------------------------------------
# Worker start, wait, acceptance
# ---------------------------------------------------------------------------

def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def start_worker(orchestra_bin, role, task, brief_path, project, attempt=1, output=None, model=None):
    """Start `orchestra worker` in the background. Without Herdr the worker's live output
    must not land on our stdout → everything to /dev/null (the worker itself writes to
    log.txt). With Herdr the pane branch of `orchestra worker` handles that."""
    return subprocess.Popen(
        [orchestra_bin, "worker", role, task, f"@{brief_path}"],
        cwd=project, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, env=dict(os.environ, ORCHESTRA_ATTEMPT=str(attempt), ORCHESTRA_OUTPUT=output or "",
                 ORCHESTRA_MODEL=model or "", ORCHESTRA_ROLE=role),
    )


def old_pid_of(dir_):
    try:
        with open(os.path.join(dir_, "pid"), encoding="ascii") as fh:
            return fh.read().strip()
    except OSError:
        return None


def wait_for_new_pid(dir_, old_pid, timeout=60):
    """Wait for a new worker run to start: `orchestra worker` discards log.txt and
    pid, run_worker writes the new pid file. Without this wait `wait` could see the old
    (dead) pid file of the predecessor and report FAILED."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pid = old_pid_of(dir_)
        if pid and pid != old_pid:
            return pid
        time.sleep(0.05)
    return None


def wait_for_slot(dir_):
    """Until the worker has its machine-wide slot (file `started`) or has ended: the time limit
    counts only from then."""
    while not os.path.exists(os.path.join(dir_, "started")):
        pid = old_pid_of(dir_)
        if not pid or not run_log._alive(int(pid)):
            return
        time.sleep(0.2)


def close_pane(dir_):
    """Close the Herdr pane (errors are ignored)."""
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
    """Wait until the supervisor process (run_worker) is really dead.

    Without this the end would be a race: `wait` reports DONE as soon as the final message
    is in the log — but run_worker writes stats.json only in its aftermath (after
    opencode ends). Only when the pid is no longer alive is the follow-up work finished.
    On TIMEOUT there is no wait: there the worker deliberately keeps running."""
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
            return   # alive (foreign user) — not our process, nothing to wait for
        time.sleep(0.05)


def wait_for_finish(orchestra_bin, task, timeout):
    """`orchestra wait <task> <timeout>` — keep the semantics unchanged.
    Returns DONE | BLOCKED | FAILED | TIMEOUT."""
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
    """Last non-empty line from log.txt without color codes (usually the error message)."""
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", read_text(os.path.join(dir_, "log.txt")))
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return lines[-1][:300] if lines else "(none)"


running_acceptance = None     # Popen of the currently running acceptance command


def run_check(check_cmd, project, dir_):
    """Run the acceptance command with bash -c in the project folder; combined output to check.txt."""
    global running_acceptance
    check_path = os.path.join(dir_, "check.txt")
    with open(check_path, "w", encoding="utf-8") as fh:
        try:
            # Own process group, so `orchestra cancel` and the time limit also end child processes.
            running_acceptance = subprocess.Popen(["bash", "-c", check_cmd], cwd=project, start_new_session=True,
                                                stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT)
            rc = running_acceptance.wait(timeout=CHECK_TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(running_acceptance.pid, signal.SIGKILL)
            running_acceptance.wait()
            fh.write(f"\nAcceptance command aborted after {CHECK_TIMEOUT} s.\n")
            rc = 124
        except OSError as exc:
            fh.write(f"Acceptance command not startable: {exc}\n")
            rc = 127
        finally:
            running_acceptance = None
    return rc


def feedback_brief(original_brief, check_cmd, rc, check_path, try_no):
    """Original brief + section with the acceptance feedback (attempt k).
    The feedback replaces the previous one (rebuilt per attempt), it does not accumulate."""
    tail = read_text(check_path).splitlines()
    tail_tail = tail[-FEEDBACK_TAIL_LINES:]
    return (original_brief.rstrip("\n")
            + f"\n\n## Acceptance feedback (attempt {try_no})\n\n"
            + f"Command: {check_cmd}\nExit code: {rc}\n\n"
            + "Last lines of the output:\n\n"
            + "\n".join(tail_tail)
            + "\n\nFix the cause in the code. Do not delete, weaken, or "
              "skip tests unless the brief requires it.\n")


def load_stats(dir_):
    try:
        with open(os.path.join(dir_, "stats.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------------------
# Short report
# ---------------------------------------------------------------------------

def _fmt_int(v):
    return "–" if v is None else str(v)


def _fmt_s(v):
    return "–" if v is None else f"{v} s"


def fit_middle(text, limit, note):
    """Trim text to at most `limit` characters: remove the middle, with a note pointing to the file."""
    if len(text) <= limit:
        return text
    marker = f"\n…[trimmed in the middle — full state: {note}]…\n"
    keep = max(0, limit - len(marker))
    head = keep // 2
    tail = keep - head
    return text[:head] + marker + text[-tail:]


def build_report(status_line, attempts, stats, check_line, check_tail_lines,
                 warnings, changed, handoff_text, handoff_path, extra_note=None):
    """Build the short report and bring it to REPORT_LIMIT characters."""
    head = [status_line,
            f"Runs: {attempts} | Duration of last run: {_fmt_s(stats.get('duration_s'))} | "
            f"Compactions: {_fmt_int(stats.get('compactions'))} | "
            f"max. context: {_fmt_int(stats.get('max_context'))}",
            check_line]
    if stats.get("model"):
        tokens = stats.get("billed_tokens")
        head.insert(2, f"Model: {stats['model']}" + (f" | tokens without cache: {tokens}" if tokens else ""))
    if extra_note:
        head.append(extra_note)
    if check_tail_lines:
        head.append("Acceptance output (last lines):")
        head.extend("  " + l for l in check_tail_lines)
    if warnings:
        head.append("Warnings:")
        head.extend("  - " + w for w in warnings)
    else:
        head.append("Warnings: none")
    if changed is None:
        head.append("Changed files: no git repo")
    elif not changed:
        head.append("Changed files: none")
    else:
        head.append("Changed files:")
        head.extend(f"  +{add if add is not None else '?'} -{delete if delete is not None else '?'} {path}"
                    for add, delete, path in changed)
    body = ""
    if handoff_text.strip():
        head.append("Handoff:")
        body = handoff_text.rstrip("\n")
        head.append(body)
    else:
        head.append("Handoff: none")

    report = "\n".join(head)
    if len(report) > REPORT_LIMIT:
        # The handoff is the only unbounded section: trim it in the middle until it fits.
        overhead = len(report) - len(body)
        budget = max(0, REPORT_LIMIT - overhead - 1)
        body = fit_middle(body, budget, handoff_path)
        report = "\n".join(head[:-1]) + "\n" + body
    if len(report) > REPORT_LIMIT and check_tail_lines:
        # Pathological case: even the acceptance output is too long → trim that too.
        report = fit_middle(report, REPORT_LIMIT, "this report")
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
# Run state: .orchestra/<task>/run.json, --after (predecessors), worker limit per project
# ---------------------------------------------------------------------------

NAME_OK = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")   # task names like in bin/orchestra
ORCHESTRA_DIR = ".orchestra"


def run_json_path(project, task):
    """.orchestra/<task>/run.json of a project (project folder, absolute)."""
    return os.path.join(os.path.abspath(project), ORCHESTRA_DIR, task, "run.json")


def write_run_json(project, task, record):
    """Write run.json atomically (tmp + os.replace). Errors are swallowed: a run
    does not fail on the state log."""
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
    """Contents of run.json or None (missing, corrupt, not an object)."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def pid_alive(pid):
    """Does the PID still belong to a run_report process? Via /proc/<pid>/cmdline — this also
    catches PID reuse by another process. Without /proc (macOS) os.kill fallback.
    Dead PID, reuse, missing/invalid PID → False."""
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
        # process gone — or no /proc (macOS): then signal-0 fallback.
        try:
            os.kill(pid_i, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True      # alive (foreign user), but not recognizable as run_report
        except OSError:
            return False
        return True
    except PermissionError:
        return False         # exists, belongs to another user → not our run_report
    except OSError:
        return False


def wait_for_predecessor(predecessor, project):
    """Blocks until all predecessor tasks (same project) are DONE; poll 1 s.

    Returns: None (all DONE) or (name, reason, kind) with kind "missing" (no run.json →
    immediate error, no waiting) or "failed" (→ task is skipped)."""
    open_items = list(predecessor)
    while open_items:
        remaining = []
        for name in open_items:
            record = read_run_json(run_json_path(project, name))
            if record is None:
                return name, f"Predecessor {name} has no readable run.json (.orchestra/{name}/run.json missing)", "missing"
            status = str(record.get("status") or "")
            if status == "DONE":
                continue
            if status in ("waiting", "running"):
                if pid_alive(record.get("pid")):
                    remaining.append(name)      # still alive: keep watching
                    continue
                return name, f"Predecessor {name} is no longer active (PID dead or reused) — counts as failed", "failed"
            return name, f"Predecessor {name} ended with {status}", "failed"
        open_items = remaining
        if open_items:
            time.sleep(1)
    return None


def fetch_project_slot(project, provider=None):
    """Holds a slot for one of at most ORCHESTRA_MAX_WORKERS (default 1; for another
    provider its max_parallel) concurrent runs of THIS project: run_worker.acquire_slot with a
    project-specific state subfolder (<state>/projects/<sha256(abspath)[:16]>/slots).
    The descriptor stays open until the process ends (flock drops with the process).
    Returns: fd or None — if the state folder cannot be created (e.g. read-only),
    there is no limit, the run proceeds anyway."""
    try:
        import run_worker   # lazy: run_worker imports run_report at module level → no cycle
        max_workers = orch_config.validate(orch_config.load_config(project), "workers.max_parallel")
        state = os.environ.get("ORCHESTRA_STATE_DIR") or os.path.expanduser(run_worker.STATE_DIR_DEFAULT)
        key = hashlib.sha256(os.path.abspath(project).encode("utf-8")).hexdigest()[:16]
        base_dir = os.path.join(state, "projects", key)
        stop_event = threading.Event()       # signals kill the process anyway (see _install_signals)
        with contextlib.redirect_stdout(sys.stderr):   # "waiting for a slot" is info, not a report
            fd = run_worker.acquire_slot(provider.max_parallel if provider else max_workers, base_dir, stop_event,
                                         provider.slots if provider else "slots")
        return fd if fd is not None and fd >= 0 else None
    except Exception:
        return None


def others_active(project, task, since):
    """Other tasks of this project that may write and ran at the same time or ended after `since` (seconds)."""
    base, found = os.path.join(project, ".orchestra"), []
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        run = read_run_json(run_json_path(project, name)) if name != task else None
        if run and run_log.run_info(os.path.join(base, name)).get("role") in models.READ_ONLY:
            continue
        if run and ((run.get("status") == "running" and pid_alive(run.get("pid")))
                    or (run.get("status") not in ("waiting", "running", "SKIPPED") and (run.get("worker_time") or 0) >= since)):
            found.append(name)
    return found


def master_line(setting, begin_ms):
    """Mode and what the master has newly read since the start of this run (without cache), if measurable."""
    mode = orch_config.validate(setting, "master.mode")
    line = f"Mode: {mode}"
    log = run_log._find_master_log(os.environ.get("CLAUDE_CODE_SESSION_ID"))
    if not log:
        return line
    try:
        from claude_log import claude_log_stats
        new = claude_log_stats(log, begin_ms, float("inf"))["new"]
    except Exception:
        return line
    line += f" | Master newly read {new} tokens in the meantime"
    budget = orch_config.validate(setting, "master.budget_tokens")
    if mode == "ausgewogen":
        line += f" (budget {budget})" + (": exceeded; until the next report only hand out and accept tasks" if new > budget else "")
    return line


def _install_signals(feedback):
    """SIGTERM/SIGINT/SIGHUP: write run.json with the end status, then resend the signal
    with standard handling (death semantics as before: exit 128+signo)."""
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
# Main flow
# ---------------------------------------------------------------------------

def main(argv):
    if len(argv) < 4:
        print("usage: run_report.py <role> <task> <brief-file> "
              "[--check \"<command>\"] [--output <file>] [--retries N] [--timeout S] "
              "[--after <task>[,<task>]] [--model <model>] --orchestra <path>",
              file=sys.stderr)
        return 2
    role, task, brief_file = argv[1], argv[2], argv[3]
    check_cmd = None
    retries = 2
    timeout = None      # seconds; without --timeout from workers.timeout_minutes
    orchestra_bin = None
    output = model_reference = None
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
        elif arg == "--model" and i + 1 < len(argv):
            model_reference = argv[i + 1]; i += 2
        elif arg == "--orchestra" and i + 1 < len(argv):
            orchestra_bin = argv[i + 1]; i += 2
        elif arg == "--after":
            if i + 1 >= len(argv):
                print("run: --after needs a value: <task>[,<task>]", file=sys.stderr)
                return 2
            names = [n.strip() for n in argv[i + 1].split(",") if n.strip()]
            for name in names:
                if not NAME_OK.match(name):
                    print(f"run: invalid predecessor name: {name} "
                          "(only a-z 0-9 _ -, max 41 characters)", file=sys.stderr)
                    return 2
                if name == task:
                    print("run: --after: task depends on itself", file=sys.stderr)
                    return 2
            predecessor = list(dict.fromkeys(names))   # remove duplicates, order stays
            i += 2
        else:
            print(f"run: unknown option: {arg}", file=sys.stderr)
            return 2
    if orchestra_bin is None or not os.path.exists(orchestra_bin):
        # $0 was just a name from the PATH (or missing): search via PATH.
        orchestra_bin = shutil.which(orchestra_bin or "orchestra") or "orchestra"
    else:
        orchestra_bin = os.path.realpath(orchestra_bin)

    project = os.getcwd()
    setting = orch_config.load_config(project)
    try:
        model = models.for_profile(setting, role, model_reference)
    except models.ModelError as exc:
        print(f"orchestra: {exc}", file=sys.stderr)
        return 2
    if timeout is None:
        timeout = orch_config.validate(setting, "workers.timeout_minutes") * 60
    dir_ = os.path.join(project, ".orchestra", task)
    os.makedirs(dir_, exist_ok=True)
    brief_path = os.path.join(dir_, "brief.md")
    original_brief = read_text(brief_file) or read_text(os.path.join(dir_, "task.md"))
    if not original_brief:
        print(f"orchestra: brief is empty: {brief_file}", file=sys.stderr)
        return 2

    so_far = read_run_json(run_json_path(project, task)) or {}
    if so_far.get("status") in ("waiting", "running") and pid_alive(so_far.get("pid")):
        print(f"orchestra: Task {task} is already running (cancel: orchestra cancel {task})", file=sys.stderr)
        return 2

    # run.json: this run maintains it (pid = run_report itself). A signal must
    # not leave a "running" entry with a seemingly alive PID.
    def _handle_signal(signum):
        write_run_json(project, task, dict(
            status=f"ABGEBROCHEN (Signal {signum})", pid=os.getpid(), worker_time=time.time(),
            predecessor=predecessor or None))
    _install_signals(_handle_signal)

    def _cancel(_signum, _frame):   # SIGUSR1 from `orchestra cancel`: no restart, no acceptance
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

    # --after: wait for the predecessor tasks; start only when all are DONE.
    if predecessor:
        result = wait_for_predecessor(predecessor, project)
        if result is not None:
            name, reason, kind = result
            if kind == "missing":
                print(f"orchestra: {reason}", file=sys.stderr)
                return 2
            print(f"ORCHESTRA_SKIPPED {task}")
            print(f"{task} was not started: {reason}")
            write_run_json(project, task, dict(
                status="SKIPPED", pid=os.getpid(), worker_time=time.time(),
                predecessor=predecessor, reason=reason))
            return 6

    with open(os.path.join(dir_, "call.json"), "w", encoding="utf-8") as fh:     # for `orchestra split`
        json.dump({"role": role, "check": check_cmd, "output": output, "model": model_reference}, fh, ensure_ascii=False)

    if output:   # the required file belongs to the acceptance: if missing, the worker fixes it
        file = shlex.quote(output)
        is_missing = shlex.quote(f"Result file missing or empty: {os.path.join(project, output)}")
        check_code = f"test -s {file} || {{ echo {is_missing}; exit 1; }}"
        check_cmd = f"{check_code}; {check_cmd}" if check_cmd else check_code

    git = GitState(project)
    # Before-snapshot and worker limit only when the run really starts (after
    # predecessor waiting and slot acquisition): a waiting run should not consume a time limit
    # and not take the old state in advance.
    slot_fd = fetch_project_slot(project, model.provider)   # stays open until process end (flock)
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
    prefix = git.prefix() if git.enabled else ""
    allowed = os.path.normpath(prefix + os.path.relpath(os.path.join(project, output), project)) if output else None
    written = set()      # by the worker of a reading profile; what the acceptance command creates is not its fault

    def note_written(since):
        written.update(p for _, _, p in git.numstat(since, git.snapshot())
                       if p != allowed and not p.startswith(prefix + ".orchestra/"))

    def log_result(result, acceptance="none"):
        """`result` for the just-finished attempt; nothing without a new run ID (worker never started)."""
        nonlocal last_id
        run_id = run_log.run_info(dir_).get("id")
        if run_id and run_id != last_id:
            last_id = run_id
            run_log.append(None, dict(run_log.event(run_id, "result", task),
                                            status=result, acceptance=acceptance))

    for try_no in range(1, max_attempts + 1):
        # Before an automatic restart close the old pane (Herdr); ignore errors.
        if attempts:
            close_pane(dir_)
        with open(brief_path, "w", encoding="utf-8") as fh:
            fh.write(brief_current)
        old_pid = old_pid_of(dir_)
        attempt_tree = git.snapshot() if role in models.READ_ONLY else None
        start_worker(orchestra_bin, role, task, brief_path, project, try_no, output, model_reference)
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
            wait_pid_dead(old_pid_of(dir_))   # only check and let it fix things once the worker is fully finished
            if attempt_tree:
                note_written(attempt_tree)
                attempt_tree = None
            check_rc = run_check(check_cmd, project, dir_)
            if check_rc == 0:
                log_result(status, "ok")
                break
            if try_no < max_attempts:
                log_result(status, "error")
                # Feedback replaces the previous one: rebuild the brief, restart the worker.
                brief_current = feedback_brief(original_brief, check_cmd, check_rc,
                                               os.path.join(dir_, "check.txt"), try_no)
                continue
            status = "CHECK_FAILED"
            log_result(status, "error")
            break
        log_result(status)
        if status == "FAILED" and not crash_restarted and try_no < max_attempts:
            # Aborted (e.g. answer truncated at the output limit): let it continue once from the handoff.
            crash_restarted = True
            wait_pid_dead(old_pid_of(dir_))
            brief_current = brief_current.rstrip("\n") + (
                f"\n\n## Note: The previous run was aborted\n\nLast output: {last_log_line(dir_)}\n\n"
                "First check with `git status` and `git diff` what is already done, and continue there in small steps.\n")
            continue
        # BLOCKED / TIMEOUT / repeated FAILED: no automatic restart.
        break

    if status == "DONE" and check_cmd is not None and check_rc != 0:
        status = "CHECK_FAILED"

    # Wait for the supervisor process to finish, so that stats.json is complete.
    if status in ("DONE", "FAILED", "BLOCKED"):
        wait_pid_dead(old_pid_of(dir_))

    # Take the after-state only after the last run.
    if attempt_tree:
        note_written(attempt_tree)
    after_tree = git.snapshot()
    warnings = compute_warnings(git, before_tree, after_tree)
    changed, violation = None, False
    if git.enabled and before_tree and after_tree:
        entries = [(a, d, p) for a, d, p in git.numstat(before_tree, after_tree)
                   if not p.startswith(prefix + ".orchestra/")]
        entries.sort(key=lambda e: e[2])
        changed = entries[:MAX_CHANGED_ENTRIES]
        written = [p for _, _, p in entries if p in written]      # still changed at the end
        if role in models.READ_ONLY and written:
            others = others_active(project, task, begin_ms / 1000)
            line = f"profile {role} may only read, but files changed: {', '.join(written[:5])}"
            if others:      # their changes cannot be told apart from ours
                line += f" (possibly by {', '.join(others)})"
            elif status == "DONE":
                status, violation = "CHECK_FAILED", True
                if last_id:     # the attempt is already recorded as DONE; the later entry counts
                    run_log.append(None, dict(run_log.event(last_id, "result", task), status=status, acceptance="error"))
                line += "; the changes are still there, look at them before you discard anything"
            warnings = list(warnings or []) + [line]

    check_line = "Acceptance: none"
    check_tail_lines = []
    if check_cmd is not None:
        if status == "FAILED" and log_exists(dir_):
            # The worker aborted, its work may still be usable: acceptance for information only.
            rc = run_check(check_cmd, project, dir_)
            check_line = f"Acceptance on the aborted state: {'OK' if rc == 0 else 'ERROR'} ({check_cmd})"
            if rc:
                check_tail_lines = read_text(os.path.join(dir_, "check.txt")).splitlines()[-CHECK_TAIL_LINES:]
        elif status == "CHECK_FAILED" and not violation:
            check_line = f"Acceptance: ERROR ({check_cmd})"
            check_tail_lines = read_text(os.path.join(dir_, "check.txt")).splitlines()[-CHECK_TAIL_LINES:]
        elif status == "DONE" or violation:
            check_line = f"Acceptance: OK ({check_cmd})"
        else:
            check_line = f"Acceptance: not run ({check_cmd})"

    extra_note = f"Aborted: {last_log_line(dir_)}" if status == "FAILED" else None
    if status == "TIMEOUT":
        extra_note = ("Note: The worker keeps running (orchestra wait hit the timeout "
                      f"limit). Follow along: orchestra watch {task}")

    if output:
        try:
            file_size = os.path.getsize(os.path.join(project, output))
        except OSError:
            file_size = 0
        if file_size:
            line = f"Result file: {output} ({file_size} bytes{'' if status == 'DONE' else ', partial result'})"
        else:
            line = f"Result file: {output} is missing or empty"
            if status == "DONE":
                warnings = list(warnings or []) + [line]
        extra_note = f"{extra_note}\n{line}" if extra_note else line

    stats = load_stats(dir_)
    report = build_report(STATUS_FIRST_LINE[status](task), attempts, stats,
                          check_line, check_tail_lines, warnings, changed,
                          read_text(os.path.join(dir_, "handoff.md")),
                          os.path.join(dir_, "handoff.md"), extra_note)
    # Only now is the run considered finished: successors (--after) start after acceptance and after-state.
    write_run_json(project, task, dict(
        status=status, pid=os.getpid(), worker_time=time.time(), predecessor=predecessor or None))
    print(report)
    print(master_line(orch_config.load_config(project), begin_ms))   # reload: the mode may have changed
    if status != "DONE":
        try:
            from improvement import trigger
            hint = trigger(os.environ.get("CLAUDE_CODE_SESSION_ID"))
        except Exception:
            hint = None   # the evaluation must never fail a run
        if hint:
            print(hint)
    if setting.values["services.memory"] != "none":
        outage = memory_service.reachable(setting)
        print(f"Memory not reachable ({outage}): the worker ran without it, nothing can be written now." if outage else MEMORY_NOTE)

    if status == "DONE":
        close_pane(dir_)   # after DONE close the pane (ignore errors), otherwise leave it
    return STATUS_EXIT[status]


if __name__ == "__main__":
    sys.exit(main(sys.argv))