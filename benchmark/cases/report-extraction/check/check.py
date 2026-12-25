#!/usr/bin/env python3
"""Final check of the task `report-extraction`.

Usage: `check.py <worker-folder>`. Checks `result/result.json` in the
worker folder against the ground truth, which is recomputed deterministically (seed 42)
with `generate_reports()` from tools/bench_reports.py — the solution is never in the
worker folder. At least 86 of 90 fields correct. Writes nothing into the
worker folder. Exit: 0 passed, 1 not passed.
Python standard library only.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: check.py <worker-folder>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    # Recompute the ground truth instead of looking it up. tools/ lies four levels up.
    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tools"))
    import bench_reports
    expected = {f"report-{i:02d}": b for i, b in enumerate(bench_reports.generate_reports(), start=1)}
    try:
        received = json.loads((worker / "result" / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        received = {}
    if not isinstance(received, dict):
        received = {}
    correct = 0
    for key, fact_entry in expected.items():
        record = received.get(key)
        if not isinstance(record, dict):
            continue
        for field_name in ("person", "code", "measure"):
            if str(record.get(field_name, "")).strip() == fact_entry[field_name]:
                correct += 1
    if correct >= 86:
        print(f"{correct}/90 fields correct")
        return 0
    print(f"only {correct}/90 fields correct (at least 86)")
    return 1


if __name__ == "__main__":
    sys.exit(main())