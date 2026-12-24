#!/usr/bin/env python3
"""Endprüfung der Aufgabe `zu-grosser-auftrag`.

Aufruf: `pruefe.py <worker-ordner>`. Vergleicht `ergebnis/result.json` mit den Angaben, die der
Generator tools/bench_zu_gross.py neu berechnet. Bestanden ab 114 von 120 Feldern.
Exit: 0 bestanden, 1 nicht bestanden.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tools"))
import bench_zu_gross  # noqa: E402

MINDESTENS = 114


def main() -> int:
    if len(sys.argv) != 2:
        print("Aufruf: pruefe.py <worker-ordner>", file=sys.stderr)
        return 2
    try:
        text = (Path(sys.argv[1]) / "ergebnis" / "result.json").read_text(encoding="utf-8")
        bekommen = json.loads(text)
    except (OSError, ValueError, RecursionError):
        print("ergebnis/result.json fehlt oder ist kein JSON")
        return 1
    richtig = 0
    for i, p in enumerate(bench_zu_gross.generate_protokolle(), start=1):
        eintrag = bekommen.get(f"protokoll-{i:02d}") if isinstance(bekommen, dict) else None
        if isinstance(eintrag, dict):
            richtig += sum(str(eintrag.get(f, "")).strip() == p[f] for f in ("person", "datum", "teilprojekt"))
    print(f"{richtig}/120 Felder richtig (mindestens {MINDESTENS})")
    return 0 if richtig >= MINDESTENS else 1


if __name__ == "__main__":
    sys.exit(main())
