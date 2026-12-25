#!/usr/bin/env python3
"""Final check of the task `oversized-brief`.

Call: `check.py <worker-folder>`. Compares `result/result.json` with the facts that the
generator tools/bench_oversized.py recomputes. Passed from 114 of 120 fields.
Exit: 0 passed, 1 not passed.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tools"))
import bench_oversized  # noqa: E402

MINIMUM = 114


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: check.py <worker-folder>", file=sys.stderr)
        return 2
    try:
        text = (Path(sys.argv[1]) / "result" / "result.json").read_text(encoding="utf-8")
        received = json.loads(text)
    except (OSError, ValueError, RecursionError):
        print("result/result.json is missing or is not JSON")
        return 1
    correct = 0
    for i, p in enumerate(bench_oversized.generate_minutes(), start=1):
        record = received.get(f"minutes-{i:02d}") if isinstance(received, dict) else None
        if isinstance(record, dict):
            correct += sum(str(record.get(f, "")).strip() == p[f] for f in ("person", "date", "subproject"))
    print(f"{correct}/120 fields correct (at least {MINIMUM})")
    return 0 if correct >= MINIMUM else 1


if __name__ == "__main__":
    sys.exit(main())
