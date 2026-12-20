"""Regeltexte müssen zu Konfiguration und Hook passen (sonst lernen Worker und Claude-Sitzungen Falsches)."""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import memory_hook as hook  # noqa: E402


def test_worker_kennen_genau_die_gesperrten_befehle():
    conf = (REPO / "config/opencode/opencode.jsonc").read_text()
    denied = {m.rstrip("*").strip() for m in re.findall(r'"action": "shell", "resource": "([^"]+)",\s*"effect": "deny"', conf)}
    text = (REPO / "config/opencode/AGENTS.md").read_text()
    line = text.split("Diese Befehle sind gesperrt", 1)[1].split("Enthält eine Kette", 1)[0]
    assert denied and set(re.findall(r"`([^`]+)`", line)) == denied


def test_memory_regeln_erklaeren_den_hook():
    rules = (REPO / "config/claude/rules/memory/memory.md").read_text()
    assert hook.MARK in rules and "Offen aus früheren Sitzungen" in rules
    assert "Offen aus früheren Sitzungen" in (REPO / "tools/memory_hook.py").read_text()
