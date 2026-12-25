"""tools/claude_usage.py: unclear answers must be unknown, never "enough left"."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import claude_usage as usage  # noqa: E402

TEXT = """You are currently using your subscription to power your Claude Code usage

Current session: 27% used · 3h 52m of 5h · resets Dec 25, 7:50pm (Europe/Berlin)
Current week (all models): 14% used · day 6 of 7 · resets Dec 27, 10am (Europe/Berlin)
Current week (Some model): 91% used · resets Dec 27, 10am (Europe/Berlin)

  75%  Start fresh when you switch tasks
"""


def fake(tmp_path, output, code=0):
    script = tmp_path / "claude"
    script.write_text(f"#!/bin/sh\ncat <<'EOF'\n{output}\nEOF\nexit {code}\n")
    script.chmod(0o755)
    return [str(script)]


def test_reads_session_and_week():
    got = usage.parse(TEXT)
    assert got["session"] == {"used": 27.0, "resets": "Dec 25, 7:50pm (Europe/Berlin)"}
    assert got["week"]["used"] == 14.0
    assert usage.highest(got) == 27.0
    assert usage.sentence(got) == "Claude: 5 h 27 % (↻ Dec 25, 7:50pm) · 7 d 14 % (↻ Dec 27, 10am)"


@pytest.mark.parametrize("text", ["", None, "Current session: 27% used", "Current week (all models): 14% used", "You use an API key"])
def test_incomplete_is_unknown(text):
    assert usage.parse(text) is None
    assert "unknown" in usage.sentence(usage.parse(text))


def test_a_missing_reset_time_is_no_error():
    assert usage.parse("Current session: 0% used\nCurrent week (all models): 3% used")["session"] == {"used": 0.0, "resets": ""}


def test_read(tmp_path):
    good = {"type": "result", "is_error": False, "result": TEXT}
    assert usage.read(fake(tmp_path, json.dumps(good)))["week"]["used"] == 14.0
    assert usage.read(fake(tmp_path, json.dumps([{"type": "system"}, good])))["session"]["used"] == 27.0
    assert usage.read(fake(tmp_path, json.dumps(good), code=1)) is None
    assert usage.read(fake(tmp_path, json.dumps({**good, "is_error": True}))) is None
    assert usage.read(fake(tmp_path, "not json")) is None
    assert usage.read([str(tmp_path / "missing")]) is None
