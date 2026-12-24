#!/usr/bin/env python3
"""Endprüfung der Aufgabe `report-extraction`.

Aufruf: `check.py <worker-ordner>`. Prüft `result/result.json` im
Worker-Ordner gegen die Ground Truth, die deterministisch (Seed 42) mit
`generate_berichte()` aus tools/bench_reports.py neu gerechnet wird — die
Lösung steht nie im Worker-Ordner. Mindestens 86 von 90 Feldern richtig. Schreibt nichts in den
Worker-Ordner. Exit: 0 bestanden, 1 nicht bestanden.
Nur Python-Standardbibliothek.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        print("Aufruf: check.py <worker-ordner>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    # Ground truth neu rechnen statt gespeichert nachschlagen. tools/ liegt vier Ebenen höher.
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
        print(f"{correct}/90 Felder richtig")
        return 0
    print(f"nur {correct}/90 Felder richtig (mindestens 86)")
    return 1


if __name__ == "__main__":
    sys.exit(main())