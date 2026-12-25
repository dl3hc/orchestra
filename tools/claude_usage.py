#!/usr/bin/env python3
"""How much of the Claude subscription is used? Reads `/usage` without a terminal; that starts no model and uses up nothing.

Checked with Claude Code 2.1.358. The answer is text meant for people. If it cannot be understood, read() returns None:
callers must treat that as "unknown", never as "enough left".
"""
import json
import re
import subprocess

LINE = re.compile(r"^Current (session|week)(?: \(all models\))?: (\d+(?:\.\d+)?)% used\b(.*)$", re.M)


def parse(text):
    """{"session": {"used": 27.0, "resets": "Dec 25, 7:50pm (Europe/Berlin)"}, "week": {…}} or None if one of the two is missing."""
    found = {}
    for name, used, rest in LINE.findall(text or ""):
        resets = re.search(r"\bresets (.+?)\s*$", rest)
        found.setdefault(name, {"used": float(used), "resets": resets.group(1) if resets else ""})
    return found if set(found) == {"session", "week"} else None


def read(command=("claude",), timeout=45):
    """The current state, or None if it is unknown (no subscription, not signed in, no network, other text)."""
    try:
        done = subprocess.run([*command, "-p", "/usage", "--output-format", "json", "--setting-sources", "", "--strict-mcp-config"],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        data = json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if isinstance(data, list):
        data = next((x for x in reversed(data) if isinstance(x, dict) and x.get("type") == "result"), None)
    if done.returncode or not isinstance(data, dict) or data.get("is_error"):
        return None
    return parse(str(data.get("result") or ""))


def highest(usage):
    return max(part["used"] for part in usage.values())


def sentence(usage):
    """One short line for the card, e.g. `Claude: 5 h 28 % (↻ Dec 25, 7:50pm) · 7 d 15 % (↻ Dec 27, 10am)`."""
    if usage is None:
        return "Claude: quota unknown (could not be read)"
    parts = []
    for name, label in (("session", "5 h"), ("week", "7 d")):
        resets = usage[name]["resets"].split(" (")[0]
        parts.append(f"{label} {usage[name]['used']:.0f} %" + (f" (↻ {resets})" if resets else ""))
    return "Claude: " + " · ".join(parts)


if __name__ == "__main__":
    print(sentence(read()))
