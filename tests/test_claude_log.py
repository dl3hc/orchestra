"""Tests for tools/claude_log.py."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from claude_log import claude_log_stats  # noqa: E402


def line(mid, second, new, cache_read, output, type_="assistant"):
    return json.dumps({"type": type_, "timestamp": f"1970-01-01T00:00:0{second}Z",
                       "message": {"id": mid, "usage": {
                           "input_tokens": new, "cache_creation_input_tokens": new,
                           "cache_read_input_tokens": cache_read, "output_tokens": output}}})


def test_counts_each_message_once_and_only_inside_the_window(tmp_path):
    log = tmp_path / "log.jsonl"
    log.write_text("\n".join([
        line("m1", 2, 10, 100, 50),
        line("m2", 4, 1, 7, 2),              # end of the window is inclusive
        line("early", "0.1", 10, 100, 50),
        line("late", "4.1", 10, 100, 50),
        "not json",
        line("m1", 3, 99, 99, 99),           # same id: the last line wins
        line("m3", 3, 10, 100, 50, "user"),
    ]) + "\n", encoding="utf-8")
    assert claude_log_stats(log, 1000, 4000) == {"calls": 2, "new": 200, "cache_read": 106, "output": 101}
