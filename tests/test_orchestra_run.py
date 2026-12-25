"""Tests for `orchestra run` and tools/run_worker.py (task t6-run).

Checks: machine-wide worker limit (second worker waits), slot release after SIGKILL of the
supervisor, compaction limit -> BLOCKED, missing OpenCode DB does not disturb, acceptance
(--check) with restart and feedback in the brief, warnings (deleted test file/function),
preexisting user changes + git index untouched, report length <= 6000 characters,
exit codes. Tested is the real bin/orchestra via subprocess; `opencode` is a
fake in $HOME/.local/bin (pattern: tests/test_orchestra_wait.py). Without network, without Herdr,
without a real server; each test gets its own ORCHESTRA_STATE_DIR and HOME.
"""
import os
import signal
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

ORCHESTRA = str(Path(__file__).resolve().parents[1] / "bin" / "orchestra")

# Fake for opencode: behavior via FAKE_MODE, arguments are logged.
FAKE_OPENCODE = r"""#!/usr/bin/env bash
echo "$@" >> "$FAKE_ARGS_LOG"
task=""; prev=""
for a in "$@"; do if [ "$prev" = --title ]; then task="$a"; fi; prev="$a"; done
n=$(cat "$FAKE_CALLS" 2>/dev/null || echo 0); n=$((n+1)); echo "$n" > "$FAKE_CALLS"
case "${FAKE_MODE:-done}" in
  done)
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  sleep)
    # for limit testing: own start/end timestamps (ms, portable via python3),
    # then wait FAKE_SLEEP seconds
    echo "S $(python3 -c 'import time; print(int(time.time()*1000))')" >> "$FAKE_TIMINGS"
    sleep "${FAKE_SLEEP:-1}"
    echo "E $(python3 -c 'import time; print(int(time.time()*1000))')" >> "$FAKE_TIMINGS"
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  hang)
    # hangs until the supervisor ends it (SIGTERM/SIGKILL tests); remember own pid.
    # exec sleep: so no `sleep` is left as an orphan process.
    echo $$ > "$FAKE_PID_FILE"; exec sleep 300 ;;
  wipe-test-file)
    # removes an existing test file (for the warning "removed test functions")
    rm -f "$WIPE_FILE"
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  fdcheck)
    # checks whether the supervisor's slot FD was inherited by us (must not be, CLOEXEC)
    n=0
    for fd in /proc/self/fd/*; do
      tgt=$(readlink "$fd" 2>/dev/null) || continue
      case "$tgt" in "$ORCHESTRA_STATE_DIR"/*) n=$((n+1));; esac
    done
    echo "SLOT_FDS=$n" > "$FAKE_FD_RESULT"
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  checkfail-once)
    # acceptance fails only on the first worker run
    if [ "$n" = 1 ]; then touch "$CHECK_FAIL_FILE"; else rm -f "$CHECK_FAIL_FILE"; fi
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  checkfail-always)
    touch "$CHECK_FAIL_FILE"
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  blocked) echo "ORCHESTRA_BLOCKED $task"; exit 0 ;;
  crash)   exit 3 ;;
  crash-once) if [ "$n" = 1 ]; then echo "Error: truncated"; exit 1; fi; echo "ORCHESTRA_DONE $task"; exit 0 ;;
  done-hang)
    # reports DONE but does not exit immediately (compaction limit must not override this)
    echo "ORCHESTRA_DONE $task"; sleep 3; exit 0 ;;
  edit) bash -c "$FAKE_EDIT"; echo "ORCHESTRA_DONE $task"; exit 0 ;;
  *) echo "unknown FAKE_MODE" >&2; exit 2 ;;
esac
"""


@pytest.fixture
def env(tmp_path):
    """Environment as in production: HOME points into temp, no Herdr, fake in PATH."""
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    fake = home / ".local" / "bin" / "opencode"
    fake.write_text(FAKE_OPENCODE)
    fake.chmod(0o755)
    e = {k: v for k, v in os.environ.items() if k != "HERDR_ENV"}
    e["HOME"] = str(home)
    e["FAKE_MODE"] = "done"
    e["FAKE_ARGS_LOG"] = str(tmp_path / "args.log")
    e["FAKE_CALLS"] = str(tmp_path / "calls")
    e["FAKE_TIMINGS"] = str(tmp_path / "timings")
    e["FAKE_PID_FILE"] = str(tmp_path / "fake.pid")
    e["CHECK_FAIL_FILE"] = str(tmp_path / "checkfail")
    e["FAKE_FD_RESULT"] = str(tmp_path / "fd_result")
    e["WIPE_FILE"] = str(tmp_path / "project" / "tests" / "test_a.py")
    e["ORCHESTRA_STATE_DIR"] = str(tmp_path / "state")
    e["ORCHESTRA_ENV"] = str(tmp_path / "does-not-exist.env")
    return e


@pytest.fixture
def project(tmp_path):
    """Project folder with a git repo and an initial commit."""
    p = tmp_path / "project"
    p.mkdir()
    tests = p / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("def test_alpha():\n    assert True\n")
    (p / "readme.md").write_text("initial\n")
    subprocess.run(["git", "init", "-q", "."], cwd=p, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=p, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=p, check=True)
    subprocess.run(["git", "add", "-A"], cwd=p, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=p, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return p


@pytest.fixture
def procs():
    """End all started processes at test end (whole process group)."""
    started = []
    yield started
    for p in started:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    for p in started:
        try:
            p.wait(timeout=5)
        except Exception:
            pass


def start_run(project, env, procs, task="t1", brief="A brief", *args):
    """Start `orchestra run`; returns the Popen (reports on stdout)."""
    e = dict(env)
    p = subprocess.Popen(
        [ORCHESTRA, "run", "coder", task, brief, *args],
        cwd=project, env=e, start_new_session=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    procs.append(p)
    return p


def finish(p, timeout=60):
    """Wait for the run; (stdout, stderr, returncode)."""
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        out, err = p.communicate()
        raise AssertionError(f"`orchestra run` hangs (timeout {timeout}s): {err}")
    return out, err, p.returncode


def read_timings(env):
    """[(start_ms, end_ms)] per worker call, in start order.

    The fake writes "S <ms>" and "E <ms>" per call; we collect only the numbers
    (every odd position is a timestamp) and form pairs."""
    token_list = Path(env["FAKE_TIMINGS"]).read_text().split()
    nums = [int(t) for i, t in enumerate(token_list) if i % 2 == 1]
    assert len(nums) % 2 == 0, token_list
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums), 2)]


def make_fake_db(db_path, task, directory, n_compactions):
    """Fake database in the OpenCode schema.

    time_created deliberately in the future (+5 s): run_worker only counts sessions from its
    start time; the row is inserted here BEFORE the run. directory must match the
    resolved path of the worker's os.getcwd() (symlinks, e.g. /tmp on macOS)."""
    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT, "
                "directory TEXT, time_created INTEGER)")
    con.execute("CREATE TABLE session_message (session_id TEXT, type TEXT, data TEXT)")
    con.execute("INSERT INTO session_v2 VALUES ('s1', NULL, ?, ?, ?)",
                (task, str(Path(directory).resolve()), int(time.time() * 1000) + 5000))
    for i in range(n_compactions):
        con.execute("INSERT INTO session_message VALUES ('s1', 'compaction', '{}')")
    con.commit()
    con.close()


# ---------------------------------------------------------------------------
# Machine-wide worker limit
# ---------------------------------------------------------------------------

def test_second_worker_waits_until_first_finished(env, project, procs):
    """ORCHESTRA_MAX_WORKERS=1: the second worker waits until the first is done —
    the live timestamps of the two opencode calls do not overlap."""
    env["FAKE_MODE"] = "sleep"
    env["FAKE_SLEEP"] = "1"
    p1 = start_run(project, env, procs, task="first_part")
    p2 = start_run(project, env, procs, task="two")
    out1, err1, rc1 = finish(p1)
    out2, err2, rc2 = finish(p2)
    assert rc1 == 0 and rc2 == 0, (err1, err2)
    assert "ORCHESTRA_DONE first_part" in out1
    assert "ORCHESTRA_DONE two" in out2
    spans = read_timings(env)
    assert len(spans) == 2, spans
    spans.sort()
    assert spans[1][0] >= spans[0][1], f"workers overlapped: {spans}"
    # Exactly one of the two runs had to wait and reports that exactly once. In the same project `run`
    # is already waiting (stderr), not only the worker; which one it was is a start race.
    messages = (err1 + err2).count("waiting for a free worker slot")
    assert messages == 1, messages


def test_slot_freed_after_sigkill_of_supervisor(env, project, procs):
    """When run_worker (supervisor) is killed with SIGKILL, that frees the slot: the next
    worker runs through immediately instead of waiting endlessly."""
    env["FAKE_MODE"] = "hang"
    # without restart: otherwise the first run keeps its slot in the project until the restart is also over
    p1 = start_run(project, env, procs, "first", "A brief", "--retries", "0")
    pidfile = Path(project) / ".orchestra" / "first" / "pid"
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not pidfile.exists():
        time.sleep(0.05)
    assert pidfile.exists(), "supervisor pid file did not appear"
    supervisor_pid = int(pidfile.read_text().strip())
    os.kill(supervisor_pid, signal.SIGKILL)
    # Second worker with normal behavior: without slot release it would never finish.
    env2 = dict(env, FAKE_MODE="done")
    p2 = start_run(project, env2, procs, task="second")
    out, err, rc = finish(p2, timeout=30)
    assert rc == 0, err
    assert "ORCHESTRA_DONE second" in out
    # Clean up the orphaned fake process of the first run (hang, sleep 300).
    try:
        os.kill(int(Path(env["FAKE_PID_FILE"]).read_text().strip()), signal.SIGKILL)
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------------------
# Compaction limit
# ---------------------------------------------------------------------------

def test_too_many_compactions_blocks_and_kills_opencode(env, project, procs):
    """More compactions than the limit -> opencode ended, BLOCKED message, exit 2."""
    env["FAKE_MODE"] = "hang"          # fake hangs so the supervisor can intervene
    env["ORCHESTRA_POLL"] = "1"
    env["ORCHESTRA_MAX_COMPACTIONS"] = "2"
    db = Path(project) / "fake-opencode.db"
    make_fake_db(db, "t1", project, 3)
    env["ORCHESTRA_OPENCODE_DB"] = str(db)
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 2                      # BLOCKED -> exit code 2
    assert out.splitlines()[0] == "ORCHESTRA_BLOCKED t1"
    assert "Compactions: 3" in out       # from stats.json in the report
    # The supervisor's limit message is in the worker log (not in the report)
    log = Path(project) / ".orchestra" / "t1" / "log.txt"
    assert "limit 2" in log.read_text()


def test_missing_db_does_not_disturb(env, project, procs):
    """Missing OpenCode DB does not disturb: run ends normally."""
    env["ORCHESTRA_OPENCODE_DB"] = str(Path(project) / "does-not-exist.db")
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    assert "ORCHESTRA_DONE t1" in out


# ---------------------------------------------------------------------------
# Acceptance (--check)
# ---------------------------------------------------------------------------

def test_run_without_check(env, project, procs):
    env["FAKE_MODE"] = "done"
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    assert out.splitlines()[0] == "ORCHESTRA_DONE t1"
    # Without Herdr the worker's live output must not land on stdout: directly after
    # the status line the stats block follows (no interwoven worker output).
    assert out.splitlines()[1].startswith("Runs:")
    assert "Acceptance: none" in out
    assert "Runs: 1" in out


def test_slot_fd_not_inherited_by_opencode(env, project, procs):
    """The supervisor's slot FD gets close-on-exec: opencode (fake) does not see it."""
    if not Path("/proc").exists():
        pytest.skip("checks /proc — Linux only")
    env["FAKE_MODE"] = "fdcheck"
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    result = Path(env["FAKE_FD_RESULT"]).read_text()
    assert "SLOT_FDS=0" in result, result


def test_check_fails_once_then_improved(env, project, procs):
    """Acceptance fails on the first run -> restart; the new brief contains the
    feedback exactly once (it replaces the previous one)."""
    env["FAKE_MODE"] = "checkfail-once"
    p = start_run(project, env, procs, "t1", "A brief",
                  "--check", 'test ! -e "$CHECK_FAIL_FILE"')
    out, err, rc = finish(p)
    assert rc == 0, err
    assert out.splitlines()[0] == "ORCHESTRA_DONE t1"
    assert "Acceptance: OK" in out
    assert "Runs: 2" in out
    task_md = Path(project) / ".orchestra" / "t1" / "task.md"
    content = task_md.read_text()
    assert content.count("## Acceptance feedback") == 1
    assert "attempt 1" in content
    assert "Fix the cause in the code." in content
    assert 'test ! -e "$CHECK_FAIL_FILE"' in content


def test_check_fails_forever_exit_3(env, project, procs):
    """Acceptance still fails after all attempts -> first line ORCHESTRA_CHECK_FAILED, exit 3."""
    env["FAKE_MODE"] = "checkfail-always"
    p = start_run(project, env, procs, "t1", "A brief",
                  "--check", 'test ! -e "$CHECK_FAIL_FILE"', "--retries", "1")
    out, err, rc = finish(p)
    assert rc == 3
    assert out.splitlines()[0] == "ORCHESTRA_CHECK_FAILED t1"
    assert "Acceptance: ERROR" in out
    # Feedback appears exactly once in the brief (attempt 1 = the failed first run;
    # after that there is no further restart, so nothing accumulates)
    content = (Path(project) / ".orchestra" / "t1" / "task.md").read_text()
    assert content.count("## Acceptance feedback") == 1
    assert "attempt 1" in content


# ---------------------------------------------------------------------------
# Warnings, user changes, git index
# ---------------------------------------------------------------------------

def test_deleted_test_function_warns(env, project, procs):
    """The worker removes a test file with a test function -> warning in the report."""
    env["FAKE_MODE"] = "wipe-test-file"
    wipe = Path(project) / "tests" / "test_a.py"
    assert wipe.exists()
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    assert "removed test functions" in out
    assert "test_alpha  (formerly: tests/test_a.py)" in out


def test_preexisting_user_changes_stay_out_and_index_untouched(env, project, procs):
    """Preexisting uncommitted user changes (modified + untracked) do not appear
    in the report's "Changed files" section, and the real git index stays unchanged."""
    (project / "readme.md").write_text("initial\n+user change\n")   # modified
    (project / "new-untracked.txt").write_text("user\n")              # untracked
    index_before = (project / ".git" / "index").read_bytes()
    env["FAKE_MODE"] = "done"
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    assert "Changed files: none" in out
    assert "new-untracked.txt" not in out
    assert (project / ".git" / "index").read_bytes() == index_before
    # The user change is of course still there (untouched)
    assert "user change" in (project / "readme.md").read_text()


def test_report_within_6000_chars(env, project, procs):
    """Huge handoff is trimmed in the middle; the report stays <= 6000 characters."""
    huge = ("Line with some content, to make the handoff long.\n" * 2000)
    d = Path(project) / ".orchestra" / "t1"
    d.mkdir(parents=True, exist_ok=True)
    (d / "handoff.md").write_text(huge)
    p = start_run(project, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    assert len(out.rstrip("\n")) <= 6000
    assert "trimmed in the middle" in out


def test_no_git_repo_still_reports(env, project, procs):
    """Without a git repo: warnings and changed files say "no git repo", otherwise normal."""
    non_git = Path(env["HOME"]).parent / "nongit"
    non_git.mkdir()
    env["WIPE_FILE"] = str(non_git / "test_a.py")
    p = start_run(non_git, env, procs)
    out, err, rc = finish(p)
    assert rc == 0, err
    assert out.splitlines()[0] == "ORCHESTRA_DONE t1"
    assert "Warnings:" in out and "no git repo" in out
    assert "Changed files: no git repo" in out


# ---------------------------------------------------------------------------
# bash syntax of the scripts
# ---------------------------------------------------------------------------

def test_aborted_worker_is_resumed_once(env, project, procs, tmp_path):
    env["FAKE_MODE"] = "crash-once"
    out, _, rc = finish(start_run(project, env, procs))
    assert rc == 0 and "Runs: 2" in out
    assert "Last output: Error: truncated" in (project / ".orchestra/t1/task.md").read_text()
    env["FAKE_MODE"] = "crash"
    out, _, rc = finish(start_run(project, env, procs, "t2", "A brief", "--check", "true"))
    assert rc == 1 and out.startswith("ORCHESTRA_FAILED t2") and "Runs: 2" in out
    assert "Acceptance on the aborted state: OK" in out and "Aborted:" in out


@pytest.mark.parametrize("mode, status, code", [("blocked", "BLOCKED", 2)])
def test_acceptance_is_never_claimed(env, project, procs, mode, status, code):
    """Without DONE no acceptance runs, the report must not claim one either; do not show old measurements."""
    d = project / ".orchestra" / "t1"
    d.mkdir(parents=True)
    (d / "stats.json").write_text('{"dauer_s": 987.6}')   # old field name, machine value: kept
    env["FAKE_MODE"] = mode
    out, _, rc = finish(start_run(project, env, procs, "t1", "A brief", "--check", "touch acceptance-ran"))
    assert rc == code and out.startswith(f"ORCHESTRA_{status} t1")
    assert "Acceptance: not run" in out and "987.6" not in out
    assert not (project / "check-ran").exists()


def test_finished_worker_not_blocked(env, project, procs, tmp_path):
    db = tmp_path / "oc.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT, directory TEXT, time_created INTEGER)")
    con.execute("CREATE TABLE session_message (session_id TEXT, type TEXT, data TEXT)")
    con.execute("INSERT INTO session_v2 VALUES ('s', NULL, 't1', ?, ?)", (str(project), int(time.time() * 1000) + 60000))
    con.executemany("INSERT INTO session_message VALUES ('s', 'compaction', ?)", [("{}",)] * 9)
    con.commit()
    con.close()
    env.update(FAKE_MODE="done-hang", ORCHESTRA_OPENCODE_DB=str(db), ORCHESTRA_POLL="1")
    out, _, rc = finish(start_run(project, env, procs))
    assert rc == 0 and out.startswith("ORCHESTRA_DONE t1") and "Compactions: 9" in out


def test_warnings_without_false_alarm(env, project, procs):
    """Moved tests and split( are not removed tests; skip and non-ASCII filenames are shown correctly."""
    (project / "tests" / "test_b.py").write_text("x = 'a b'.split(' ')\n\ndef test_beta():\n    pass\n")
    env["FAKE_MODE"] = "edit"
    # café.txt deliberately non-ASCII: the test checks that such filenames are shown correctly.
    env["FAKE_EDIT"] = ("mv tests/test_a.py tests/test_new.py; echo 'def test_beta(a): pass' > tests/test_b.py; "
                        "echo '@pytest.mark.skip' >> tests/test_b.py; echo hello > café.txt")
    out, _, rc = finish(start_run(project, env, procs))
    assert rc == 0 and "removed test functions" not in out
    assert "new skip/xfail: 1" in out and "+1 -0 café.txt" in out


def test_bash_syntax():
    repo = Path(__file__).resolve().parents[1]
    for script in ("bin/orchestra", "install.sh"):
        r = subprocess.run(["bash", "-n", str(repo / script)],
                           capture_output=True, text=True)
        assert r.returncode == 0, f"bash -n {script}: {r.stderr}"