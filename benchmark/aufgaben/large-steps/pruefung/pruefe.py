#!/usr/bin/env python3
"""Final check of `large-steps`: pruefe.py <worker folder>. Passes with 22 of 24 correct fields."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tools"))
import bench_large_steps as gen  # noqa: E402

REQUIRED = 22


def main() -> int:
    try:
        got = json.loads((Path(sys.argv[1]) / "results" / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        print("results/result.json is missing or not JSON")
        return 1
    correct = 0
    for name, book in gen.generate_handbooks().items():
        entry = got.get(name) if isinstance(got, dict) else None
        if isinstance(entry, dict):
            correct += sum(str(entry.get(f, "")).strip() == book[f] for f in gen.FIELDS)
    print(f"{correct}/24 fields correct (at least {REQUIRED})")
    return 0 if correct >= REQUIRED else 1


if __name__ == "__main__":
    sys.exit(main())
