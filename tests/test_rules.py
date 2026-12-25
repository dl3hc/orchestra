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


def test_workers_block_instead_of_asking():
    """The question tool is denied, and the rules say what to do instead."""
    conf = (REPO / "config/opencode/opencode.jsonc").read_text()
    assert re.search(r'"action": "question", "resource": "\*",\s*"effect": "deny"', conf)
    text = " ".join((REPO / "config/opencode/AGENTS.md").read_text().split())
    rule = text.split("You cannot ask questions", 1)[1].split(" - ", 1)[0]
    for part in ("change **nothing**", "independent parts", "Decision needed", "ORCHESTRA_BLOCKED"):
        assert part in rule
    for f in (REPO / "config/opencode").rglob("*.md"):
        assert "continue with the rest" not in " ".join(f.read_text().split()), f


def test_memory_rules_explain_the_hook():
    rules = (REPO / "config/claude/rules/memory/memory.md").read_text()
    assert hook.MARK in rules and "Open from earlier sessions" in rules
    assert "Open from earlier sessions" in (REPO / "tools/memory_hook.py").read_text()
