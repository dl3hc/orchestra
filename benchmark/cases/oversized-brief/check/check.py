#!/usr/bin/env python3
"""Endprüfung der Aufgabe `oversized-brief`.

Aufruf: `check.py <worker-ordner>`. Vergleicht `result/result.json` mit den Angaben, die der
Generator tools/bench_oversized.py neu berechnet. Bestanden ab 114 von 120 Feldern.
Exit: 0 bestanden, 1 nicht bestanden.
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
        print("Aufruf: check.py <worker-ordner>", file=sys.stderr)
        return 2
    try:
        text = (Path(sys.argv[1]) / "result" / "result.json").read_text(encoding="utf-8")
        received = json.loads(text)
    except (OSError, ValueError, RecursionError):
        print("result/result.json fehlt oder ist kein JSON")
        return 1
    correct = 0
    for i, p in enumerate(bench_oversized.generate_minutes(), start=1):
        record = received.get(f"minutes-{i:02d}") if isinstance(received, dict) else None
        if isinstance(record, dict):
            correct += sum(str(record.get(f, "")).strip() == p[f] for f in ("person", "date", "subproject"))
    print(f"{correct}/120 Felder richtig (mindestens {MINIMUM})")
    return 0 if correct >= MINIMUM else 1


if __name__ == "__main__":
    sys.exit(main())
