"""Rule texts must match configuration and hook (otherwise workers and Claude sessions learn the wrong thing)."""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import memory_hook as hook  # noqa: E402


def test_workers_know_the_forbidden_commands_exactly():
    conf = (REPO / "config/opencode/opencode.jsonc").read_text()
    denied = {m.rstrip("*").strip() for m in re.findall(r'"action": "shell", "resource": "([^"]+)",\s*"effect": "deny"', conf)}
    text = (REPO / "config/opencode/AGENTS.md").read_text()
    line = text.split("These commands are blocked", 1)[1].split("If a chain contains", 1)[0]
    assert denied and set(re.findall(r"`([^`]+)`", line)) == denied


def test_memory_rules_explain_the_hook():
    rules = (REPO / "config/claude/rules/memory/memory.md").read_text()
    assert hook.MARK in rules and "Open from earlier sessions" in rules
    assert "Open from earlier sessions" in (REPO / "tools/memory_hook.py").read_text()
