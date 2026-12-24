"""Token usage from a Claude Code session log (JSONL)."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


def claude_log_stats(path: Path, start_ms: int, end_ms: int) -> dict:
    """Claude-Protokoll: Zeilen mit type==assistant und message.usage, je message.id
    nur einmal (letzte Zeile gewinnt), Zeitraum start..end (inklusiv)."""
    best: dict[str, dict] = {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue  # kaputte Zeile überspringen
            if obj.get("type") != "assistant":
                continue
            usage = (obj.get("message") or {}).get("usage")
            if not isinstance(usage, dict):
                continue
            ts = obj.get("timestamp")
            if not isinstance(ts, str):
                continue
            try:
                ms = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000
            except ValueError:
                continue
            if not (start_ms <= ms <= end_ms):
                continue
            mid = (obj.get("message") or {}).get("id") or f"_{id(obj)}"
            best[mid] = usage  # letzte Zeile gewinnt
    return {"calls": len(best),
            "new": sum(u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                       for u in best.values()),
            "cache_read": sum(u.get("cache_read_input_tokens", 0) for u in best.values()),
            "output": sum(u.get("output_tokens", 0) for u in best.values())}
