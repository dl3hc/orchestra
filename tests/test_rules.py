"""Rule texts must match configuration and hook (otherwise workers and Claude sessions learn the wrong thing)."""
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import memory_hook as hook  # noqa: E402


def _denied():
    conf = (REPO / "config/opencode/opencode.jsonc").read_text()
    return re.findall(r'"action": "shell", "resource": "([^"]+)",\s*"effect": "deny"', conf)


def test_workers_know_the_forbidden_commands_exactly():
    """Every command named in the rules is blocked, and every blocked pattern is named."""
    text = (REPO / "config/opencode/AGENTS.md").read_text()
    line = text.split("These commands are blocked", 1)[1].split("If a chain contains", 1)[0]
    denied, named = _denied(), re.findall(r"`([^`]+)`", line)
    assert denied and named
    assert [n for n in named if not any(fnmatchcase(n, d) for d in denied)] == []
    assert [d for d in denied if not any(fnmatchcase(n, d) for n in named)] == []


def test_installing_is_blocked_but_not_its_neighbours():
    def blocked(command):
        return any(fnmatchcase(command, d) for d in _denied())
    for command in ("pip3 install --user pytest", "pip3.14 install x", "python3 -m pip install --user --break-system-packages pytest",
                    "python3 /tmp/get-pip.py --user", "/usr/bin/python3 -m pip install x", "npm install -g x", "npm i"):
        assert blocked(command), command
    for command in ("pip list", "python3 -m pip --version", "npm ci", "npm info x", "npm test", "apt list", "go test ./...",
                    "bash -n install.sh", "grep -n pip install.sh", "python3 -m pytest -q"):
        assert not blocked(command), command
    text = " ".join((REPO / "config/opencode/AGENTS.md").read_text().split())
    assert "Decision needed" in text.split("- Install nothing", 1)[1].split(" - ", 1)[0]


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
