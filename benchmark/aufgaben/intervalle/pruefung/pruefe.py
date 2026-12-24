#!/usr/bin/env python3
"""Endprüfung der Aufgabe `intervalle` (Art a-coder, unittest statt pytest).

Aufruf: `pruefe.py <worker-ordner>`. Eigene Prüftests werden in das aktuelle
Arbeitsverzeichnis geschrieben (endpruefung startet die Prüfung in einem eigenen
Temp-Ordner) und mit PYTHONPATH=<worker-ordner> laufen gelassen. Der
Worker-Ordner selbst wird nicht verändert. Exit: 0 bestanden, 1 nicht bestanden.
Nur Python-Standardbibliothek.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

EMBEDDED_TESTS = '''\
"""Eingebettete Prüftests für intervals.py (Art a-coder)."""
import unittest

from intervals import merge, total_length


class TestIntervals(unittest.TestCase):
    def test_leer(self):
        self.assertEqual(merge([]), [])
        self.assertEqual(total_length([]), 0)

    def test_sortiert(self):
        self.assertEqual(merge([(5, 7), (1, 3)]), [(1, 3), (5, 7)])

    def test_ueberlappende_zusammengefasst(self):
        self.assertEqual(merge([(1, 5), (3, 8)]), [(1, 8)])

    def test_beruehrende_zusammengefasst(self):
        self.assertEqual(merge([(1, 3), (3, 5)]), [(1, 5)])

    def test_eingabe_wird_nicht_veraendert(self):
        inp = [(2, 4), (1, 3), (9, 9)]
        merged = merge(inp)
        self.assertEqual(inp, [(2, 4), (1, 3), (9, 9)])
        self.assertEqual(merged, [(1, 4), (9, 9)])

    def test_start_gt_end_lost_valueerror(self):
        with self.assertRaises(ValueError):
            merge([(3, 1)])

    def test_total_length_zaehlt_nicht_doppelt(self):
        self.assertEqual(total_length([(1, 3), (2, 8)]), 7)
        self.assertEqual(total_length([(1, 2), (5, 5)]), 1)


if __name__ == "__main__":
    unittest.main()
'''


def main() -> int:
    if len(sys.argv) != 2:
        print("Aufruf: pruefe.py <worker-ordner>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    test_file = Path.cwd() / "test_pruefung_intervalle.py"
    test_file.write_text(EMBEDDED_TESTS, encoding="utf-8")
    # Projekt des Workers vorn in PYTHONPATH; einen vorhandenen Pfad behalten.
    pp = os.pathsep.join(filter(None, [str(worker), os.environ.get("PYTHONPATH")]))
    env = dict(os.environ, PYTHONPATH=pp)   # cwd ist der Temp-Ordner der Endprüfung
    r = subprocess.run([sys.executable, "-m", "unittest", "test_pruefung_intervalle"],
                       cwd=Path.cwd(), env=env, capture_output=True, text=True, timeout=300)
    if r.returncode == 0:
        print("Prüftests grün")
        return 0
    # Auch ein Importfehler der Worker-Datei endet hier mit 1 (nicht bestanden),
    # nicht mit „defekt“: das Traceback nennt den Worker-Code, nicht diese Datei.
    meldung = (r.stdout.strip() + "\n" + r.stderr.strip()).strip().splitlines()
    print(f"Prüftests nicht bestanden: {meldung[-1] if meldung else 'keine Ausgabe'}")
    return 1


if __name__ == "__main__":
    sys.exit(main())