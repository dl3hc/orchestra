#!/usr/bin/env python3
"""Endprüfung der Aufgabe `berichte-auswerten`.

Aufruf: `pruefe.py <worker-ordner>`. Prüft `ergebnis/result.json` im
Worker-Ordner gegen die Ground Truth, die deterministisch (Seed 42) mit
`generate_berichte()` aus tools/bench_suite.py neu gerechnet wird — die
Lösung steht nie im Worker-Ordner. Mindestens 86 von 90 Feldern richtig
(wie check_c in tools/bench_suite.py). Schreibt nichts in den
Worker-Ordner. Exit: 0 bestanden, 1 nicht bestanden.
Nur Python-Standardbibliothek.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        print("Aufruf: pruefe.py <worker-ordner>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    # Ground truth neu rechnen statt gespeichert nachschlagen: dieselben Fakten
    # als check_c in tools/bench_suite.py. tools/ liegt vier Ebenen höher.
    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tools"))
    import bench_suite
    erwartet = {f"bericht-{i:02d}": b for i, b in enumerate(bench_suite.generate_berichte(), start=1)}
    try:
        bekommen = json.loads((worker / "ergebnis" / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        bekommen = {}
    if not isinstance(bekommen, dict):
        bekommen = {}
    richtig = 0
    for key, fakt in erwartet.items():
        eintrag = bekommen.get(key)
        if not isinstance(eintrag, dict):
            continue
        for feld in ("person", "code", "massnahme"):
            if str(eintrag.get(feld, "")).strip() == fakt[feld]:
                richtig += 1
    if richtig >= 86:
        print(f"{richtig}/90 Felder richtig")
        return 0
    print(f"nur {richtig}/90 Felder richtig (mindestens 86)")
    return 1


if __name__ == "__main__":
    sys.exit(main())