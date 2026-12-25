"""Tests for `orchestra doctor` (task t4-doctor).

Check that doctor makes a real short call to OpenCode (`opencode run
--standalone --agent worker "Answer only with OK"`) and reports startup errors as ✗:
success only on exit 0 + stdout line "OK"; package error/timeout/wrong answer as ✗ on
a SINGLE line without ANSI codes; doctor keeps exit code 0 and cleans up the temp folder.
The real bin/orchestra is tested via subprocess; `opencode` is a fake in
$HOME/.local/bin. All network addresses point to closed port 9, so the tests
need no real network and no real OpenCode.
"""
import os
import re
import signal
import subprocess
import time
from pathlib import Path

import pytest

ORCHESTRA = str(Path(__file__).resolve().parents[1] / "bin" / "orchestra")

# Fake for opencode: behaviour via FAKE_MODE, arguments are logged.
FAKE_OPENCODE = r"""#!/usr/bin/env bash
echo "$@" >> "$FAKE_ARGS_LOG"
# doctor checks programs with `opencode --version`: this must never hang, only `run` does.
if [ "${1:-}" = --version ]; then echo "opencode v2.6.4-fake"; exit 0; fi
case "${FAKE_MODE:-ok}" in
  ok)    echo "OK"; exit 0 ;;
  dot)   echo "OK."; exit 0 ;;
  exit0) exit 0 ;;
  wrong) echo "NOT OK"; exit 0 ;;
  pkg)   printf '\033[91m\033[1mError: \033[0mUnsupported package for ollama/qwen4_64k:latest: \n' >&2; exit 1 ;;
  hang)  for i in 1 2 3; do
           printf '\033[93m\033[1m! \033[0mretrying (attempt %s): ECONNREFUSED 127.0.0.1:11434\n' "$i" >&2
         done
         echo $$ > "$FAKE_PID_FILE"
         sleep 300 & echo $! > "$FAKE_CHILD_PID_FILE"
         wait ;;
  *)     echo "unknown FAKE_MODE" >&2; exit 2 ;;
esac
"""

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


@pytest.fixture
def env(tmp_path):
    """Environment like in production: HOME points into temp, fake on PATH, all addresses dead."""
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    fake = home / ".local" / "bin" / "opencode"
    fake.write_text(FAKE_OPENCODE)
    fake.chmod(0o755)
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    e = {k: v for k, v in os.environ.items() if k != "HERDR_ENV"}
    e.update({
        "HOME": str(home),
        "ORCHESTRA_ENV": str(tmp_path / "does-not-exist.env"),
        "ORCHESTRA_OLLAMA_URL": "http://127.0.0.1:9",
        "ORCHESTRA_MEMORY_URL": "http://127.0.0.1:9",
        "SEARXNG_URL": "",
        "FAKE_MODE": "ok",
        "FAKE_ARGS_LOG": str(tmp_path / "args.log"),
        "FAKE_PID_FILE": str(tmp_path / "fake.pid"),
        "FAKE_CHILD_PID_FILE": str(tmp_path / "fake_child.pid"),
        "TMPDIR": str(tmpdir),   # the doctor short call puts its temp folder here (and removes it)
    })
    return e


def run_doctor(env, timeout=90):
    return subprocess.run(
        [ORCHESTRA, "doctor"], env=env, capture_output=True, text=True, timeout=timeout,
    )


def crosses(out):
    """Return all ✗ lines without ANSI color codes (the reason must be color-free)."""
    return [ANSI.sub("", line) for line in out.splitlines() if "✗" in line]


def tail_from_cross(line):
    """Return one (already ANSI-free) ✗ line starting from the ✗ character."""
    return line[line.index("✗"):]


def test_doctor_opencode_ok(env, tmp_path):
    """Success: exit 0 and stdout line 'OK' → ✓ with duration; the hint line comes before it."""
    env["FAKE_MODE"] = "ok"
    r = run_doctor(env)
    assert r.returncode == 0                      # doctor keeps exit code 0
    assert "Short OpenCode call (can take up to 120 s)" in r.stdout
    assert re.search(r"Short OpenCode call: OK \(\d+\.\d s\)", r.stdout)


def test_doctor_opencode_ok_with_dot(env):
    """stdout line 'OK.' (with dot) counts the same as 'OK'."""
    env["FAKE_MODE"] = "dot"
    r = run_doctor(env)
    assert r.returncode == 0
    assert re.search(r"Short OpenCode call: OK \(\d+\.\d s\)", r.stdout)


def test_doctor_package_error(env):
    """Package error: the ✗ line starts exactly with '✗ Short OpenCode call: <reason>' (no internal
    'no ' prefix), the reason contains the hint, no ANSI codes in the reason."""
    env["FAKE_MODE"] = "pkg"
    r = run_doctor(env)
    assert r.returncode == 0                       # doctor keeps going after a ✗
    reasons = crosses(r.stdout)
    assert any("Unsupported package" in line for line in reasons)
    hint = [line for line in reasons if "provider package is missing in opencode.jsonc" in line]
    assert hint, f"hint missing in: {r.stdout!r}"
    for line in hint:                                # the reason itself is color-free
        assert "\x1b" not in line.split("✗", 1)[1].split("\x1b[0m", 1)[-1]
        assert tail_from_cross(line).startswith(
            "✗ Short OpenCode call: Error: Unsupported package for ollama/qwen4_64k:latest:"
            " — provider package is missing in opencode.jsonc, run install.sh again"
        )


def test_doctor_timeout(env):
    """Timeout (ORCHESTRA_DOCTOR_TIMEOUT=1): ends quickly, reports no answer + retry line,
    the whole process group of the fake (incl. child process sleep) is terminated."""
    env["FAKE_MODE"] = "hang"
    env["ORCHESTRA_DOCTOR_TIMEOUT"] = "1"
    t0 = time.monotonic()
    r = run_doctor(env)
    assert time.monotonic() - t0 < 30
    assert r.returncode == 0
    assert "no answer after 1 s" in r.stdout
    assert "retrying" in r.stdout and "ECONNREFUSED" in r.stdout
    assert any(tail_from_cross(line).startswith(   # exactly '✗ Short OpenCode call: <reason>'
        "✗ Short OpenCode call: no answer after 1 s; last stderr line:"
    ) for line in crosses(r.stdout))
    # Child process (sleep 300) and fake are dead after the timeout
    time.sleep(0.5)
    for pidfile in ("FAKE_PID_FILE", "FAKE_CHILD_PID_FILE"):
        pid = int(Path(env[pidfile]).read_text().strip())
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_doctor_exit0_without_ok(env):
    """exit code 0, but no 'OK' line → ✗ with exact reason 'exit code 0'."""
    env["FAKE_MODE"] = "exit0"
    r = run_doctor(env)
    assert r.returncode == 0
    assert any("exit code 0" in line for line in crosses(r.stdout))
    assert any(tail_from_cross(line).startswith("✗ Short OpenCode call: exit code 0")
               for line in crosses(r.stdout))


def test_doctor_wrong_answer(env):
    """Wrong answer ('NOT OK' on exit 0) → ✗ with exactly the answer as reason."""
    env["FAKE_MODE"] = "wrong"
    r = run_doctor(env)
    assert r.returncode == 0
    assert any("NOT OK" in line for line in crosses(r.stdout))
    assert any(tail_from_cross(line).startswith("✗ Short OpenCode call: NOT OK")
               for line in crosses(r.stdout))


def test_doctor_args_contain_standalone_not_auto(env):
    """The short call contains --standalone and deliberately no --auto."""
    env["FAKE_MODE"] = "ok"
    run_doctor(env)
    run_lines = [l for l in Path(env["FAKE_ARGS_LOG"]).read_text().splitlines()
                 if l.startswith("run ")]
    assert len(run_lines) == 1, run_lines
    assert "--standalone" in run_lines[0]
    assert "--auto" not in run_lines[0]
    assert 'Answer only with OK' in run_lines[0]


def test_doctor_removes_temp_dir(env, tmp_path):
    """The fresh temp folder of the short call is removed again (node-compile-cache from npx
    is foreign and is not counted)."""
    env["FAKE_MODE"] = "ok"
    run_doctor(env)
    assert list((tmp_path / "tmp").glob("orchestra-doctor-*")) == []


def test_doctor_skips_call_without_opencode(env):
    """Without opencode installed the short call is skipped (doctor already reports a ✗ for the program)."""
    env["FAKE_MODE"] = "ok"
    Path(env["HOME"], ".local", "bin", "opencode").unlink()   # remove the fake
    env["PATH"] = "/usr/bin:/bin"   # no opencode, but bash/python3/curl/grep are present
    r = run_doctor(env)
    assert r.returncode == 0
    assert "Short OpenCode call" not in r.stdout


def test_doctor_reports_windows_opencode_in_wsl(env, tmp_path):
    """WSL: opencode from a Windows drive → clear ✗ line, no short call."""
    win_bin = tmp_path / "mnt" / "c" / "npm"
    win_bin.mkdir(parents=True)
    Path(env["HOME"], ".local", "bin", "opencode").rename(win_bin / "opencode")
    env.update({"WSL_DISTRO_NAME": "Ubuntu", "ORCHESTRA_WIN_ROOT": str(tmp_path / "mnt"),
                "PATH": f"/usr/bin:/bin:{win_bin}"})
    r = run_doctor(env)
    assert r.returncode == 0
    assert any(tail_from_cross(line).startswith("✗ opencode is the Windows program")
               for line in crosses(r.stdout))
    assert "Short OpenCode call" not in r.stdout
