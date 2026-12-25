"""Tests for `orchestra wait` (task t3-wait-crash).

Check that `wait` detects crashed workers (FAILED instead of hanging until timeout), evaluates
the start grace period and does not confuse a restart of an already finished task
with the old completion message. The real bin/orchestra is tested
via subprocess; `opencode` is a fake in $HOME/.local/bin.
"""
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

ORCHESTRA = str(Path(__file__).resolve().parents[1] / "bin" / "orchestra")
TASK = "t1"

# Fake for opencode: behaviour via FAKE_MODE, arguments are logged.
FAKE_OPENCODE = r"""#!/usr/bin/env bash
echo "$@" >> "$FAKE_ARGS_LOG"
task=""
prev=""
for a in "$@"; do
  if [ "$prev" = --title ]; then task="$a"; fi
  prev="$a"
done
case "${FAKE_MODE:-done}" in
  done)    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  blocked) echo "ORCHESTRA_BLOCKED $task"; exit 0 ;;
  crash)   echo "Error: worker crashed" >&2; exit 1 ;;
  slow)    sleep 3; echo "ORCHESTRA_DONE $task"; exit 0 ;;
  sleep)   echo $$ > "$FAKE_PID_FILE"; sleep 300; exit 0 ;;
  *)       echo "unknown FAKE_MODE" >&2; exit 2 ;;
esac
"""


@pytest.fixture
def env(tmp_path):
    """Environment like in production: HOME points into temp, no Herdr, fake in PATH."""
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    fake = home / ".local" / "bin" / "opencode"
    fake.write_text(FAKE_OPENCODE)
    fake.chmod(0o755)
    e = {k: v for k, v in os.environ.items() if k != "HERDR_ENV"}
    e["HOME"] = str(home)
    e["FAKE_MODE"] = "done"
    e["FAKE_ARGS_LOG"] = str(tmp_path / "args.log")
    e["FAKE_PID_FILE"] = str(tmp_path / "fake.pid")
    return e


@pytest.fixture
def project(tmp_path):
    p = tmp_path / "project"
    p.mkdir()
    return p


@pytest.fixture
def procs():
    """Terminate all started processes at the end of the test (whole process group)."""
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


def start_worker(project, env, procs, **env_extra):
    """Start `orchestra worker` in the background (without Herdr the worker runs in the foreground)."""
    e = dict(env, **env_extra)
    p = subprocess.Popen(
        [ORCHESTRA, "worker", "coder", TASK, "Brief for the worker"],
        cwd=project, env=e, start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    procs.append(p)
    return p


def wait_for_pid(project, timeout=10):
    pidfile = Path(project) / ".orchestra" / TASK / "pid"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pidfile.exists():
            return int(pidfile.read_text().strip())
        time.sleep(0.05)
    raise AssertionError(f"pid file did not appear: {pidfile}")


def wait_for_new_run(project, old_pid, timeout=10):
    """Wait for the start of a new worker run: worker) deletes log.txt and pid,
    _run writes the new pid file. Otherwise wait could still see the old log.txt of
    the predecessor before the new run has discarded it."""
    pidfile = Path(project) / ".orchestra" / TASK / "pid"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if int(pidfile.read_text().strip()) != old_pid:
                return
        except (FileNotFoundError, ValueError):
            pass
        time.sleep(0.05)
    raise AssertionError("new worker run did not start")


def run_wait(project, env, timeout_arg="30"):
    return subprocess.run(
        [ORCHESTRA, "wait", TASK, timeout_arg],
        cwd=project, env=env, capture_output=True, text=True, timeout=60,
    )


def test_wait_done(env, project, procs):
    env["FAKE_MODE"] = "done"
    start_worker(project, env, procs)
    r = run_wait(project, env)
    assert r.returncode == 0
    assert f"ORCHESTRA_DONE {TASK}" in r.stdout


def test_wait_blocked(env, project, procs):
    env["FAKE_MODE"] = "blocked"
    start_worker(project, env, procs)
    r = run_wait(project, env)
    assert r.returncode == 0
    assert f"ORCHESTRA_BLOCKED {TASK}" in r.stdout


def test_wait_crash_fast_failed(env, project, procs):
    env["FAKE_MODE"] = "crash"
    start_worker(project, env, procs)
    t0 = time.monotonic()
    r = run_wait(project, env)
    assert time.monotonic() - t0 < 10
    assert r.returncode == 1
    assert f"ORCHESTRA_FAILED {TASK}" in r.stdout
    assert "Error: worker crashed" in r.stderr  # last lines of the log on stderr


def test_wait_slow_worker_still_done(env, project, procs):
    env["FAKE_MODE"] = "slow"
    start_worker(project, env, procs)
    r = run_wait(project, env)
    assert r.returncode == 0
    assert f"ORCHESTRA_DONE {TASK}" in r.stdout


def test_wait_sigkilled_worker_failed(env, project, procs):
    env["FAKE_MODE"] = "sleep"
    start_worker(project, env, procs)
    pid = wait_for_pid(project)
    os.kill(pid, signal.SIGKILL)
    r = run_wait(project, env)
    assert r.returncode == 1
    assert f"ORCHESTRA_FAILED {TASK}" in r.stdout


def test_wait_no_pid_file_grace_failed(env, project, procs):
    # Worker was never started: no pid file → FAILED after grace period.
    e = dict(env, ORCHESTRA_START_GRACE="1")
    r = run_wait(project, e)
    assert r.returncode == 1
    assert f"ORCHESTRA_FAILED {TASK}" in r.stdout
    assert "worker not started" in r.stderr


def test_wait_timeout(env, project, procs):
    env["FAKE_MODE"] = "sleep"
    start_worker(project, env, procs)
    wait_for_pid(project)
    r = run_wait(project, env, timeout_arg="2")
    assert r.returncode == 0
    assert f"TIMEOUT {TASK}" in r.stdout


def test_restart_after_done_reports_failed_not_old_done(env, project, procs):
    env["FAKE_MODE"] = "done"
    start_worker(project, env, procs)
    old_pid = wait_for_pid(project)
    r = run_wait(project, env)
    assert r.returncode == 0 and f"ORCHESTRA_DONE {TASK}" in r.stdout
    # New run of the same task, this time with a crashing worker:
    env["FAKE_MODE"] = "crash"
    start_worker(project, env, procs)
    wait_for_new_run(project, old_pid)
    r = run_wait(project, env)
    assert r.returncode == 1
    assert f"ORCHESTRA_FAILED {TASK}" in r.stdout
    assert "ORCHESTRA_DONE" not in r.stdout


def test_run_passes_args_to_opencode(env, project, procs):
    env["FAKE_MODE"] = "done"
    start_worker(project, env, procs)
    r = run_wait(project, env)
    assert r.returncode == 0
    args = Path(env["FAKE_ARGS_LOG"]).read_text()
    assert "run --standalone --agent coder --model ollama/qwen4_64k:latest --auto --title t1 --file .orchestra/t1/task.md" in args
    assert f"Task name: {TASK}." in args


def test_role_is_never_run_as_shell_code(env, project):
    r = subprocess.run([ORCHESTRA, "worker", "coder; touch hacked;", TASK, "Brief"], cwd=project, env=env,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 1 and "unknown profile" in r.stderr
    assert not (project / "hacked").exists()
