#!/usr/bin/env python3
"""Endprüfung der Aufgabe `umbau-gleiches-verhalten`.

Aufruf: `pruefe.py <worker-ordner>`. Prüft das Strukturmaß aus dem Auftrag, das Verhalten gegen das
ursprüngliche Modul (Ergebnisse, Ausnahmen, unveränderte Eingabe) und die Tests des Workers samt den
ursprünglichen Tests. Alles läuft in Temp-Kopien. Exit: 0 bestanden, 1 nicht bestanden.
"""
from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

AUSGANG = Path(__file__).resolve().parents[1] / "ausgangsstand"
FUNKTIONEN = ("exportiere_kunden", "exportiere_artikel", "exportiere_bestellungen")
JE_FUNKTION, GESAMT = 12, 40

VERGLEICH = '''\
import copy, importlib.util, random, sys

def lade(name, pfad):
    spec = importlib.util.spec_from_file_location(name, pfad)
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul

def ergebnis(funktion, eingabe):
    kopie = copy.deepcopy(eingabe)
    try:
        aus = ("ok", type(funktion(kopie)).__name__, funktion(kopie))
    except Exception as fehler:
        aus = ("fehler", type(fehler).__name__)
    return aus, repr(kopie) == repr(eingabe)

original, neu = lade("original", sys.argv[1]), lade("neu", sys.argv[2])
zufall = random.Random(7)
AUSWAHL = {
    "name": ["Anna", "Bohle", "Clemens", " Dora ", "", "  ", None, 5],
    "kategorie": ["Holz", "Holz", "Metall", " Metall", "", None, 3],
    "wert": [1, 1, 2, 2.0, 2.5, -3, 0, True, "4", None],
    "aktiv": [True, True, True, True, 1, False, None],
    "geloescht": [False, False, False, False, 0, True],
}
GUT = {"name": 4, "kategorie": 4, "wert": 8, "aktiv": 5, "geloescht": 5}
faelle = [[], [{}], [{"aktiv": True}], None, 5]
for i in range(1500):
    streng = i % 3 == 0          # nur gültige Einträge: hier entscheidet die Reihenfolge
    fall = []
    for _ in range(zufall.randint(1, 7)):
        eintrag = {k: zufall.choice(w[:GUT[k]] if streng else w) for k, w in AUSWAHL.items()}
        if not streng and zufall.random() < 0.1:
            del eintrag[zufall.choice(list(eintrag))]
        fall.append(eintrag)
    faelle.append(fall)
for wert in (1, None):           # fehlender Wert allein, ohne andere Fehlerquelle
    eintrag = {"name": "Anna", "kategorie": "Holz", "aktiv": True}
    faelle.append([eintrag, dict(eintrag, name="Bohle", wert=wert)])
for fall in faelle:
    for name in sys.argv[3:]:
        soll, ist = ergebnis(getattr(original, name), fall), ergebnis(getattr(neu, name), fall)
        if repr(soll) != repr(ist):
            print(f"{name}({fall!r}): vorher {soll!r}, jetzt {ist!r}"[:600])
            sys.exit(1)
'''


def anweisungen(knoten) -> int:
    return sum(isinstance(k, ast.stmt) for k in ast.walk(knoten))


def strukturfehler(pfad: Path) -> str | None:
    try:
        baum = ast.parse(pfad.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError) as fehler:
        return f"exporte.py nicht lesbar: {fehler}"
    for name in FUNKTIONEN:
        for k in baum.body:
            if isinstance(k, ast.FunctionDef) and k.name == name and anweisungen(k) - 1 > JE_FUNKTION:
                return f"{name} hat {anweisungen(k) - 1} Anweisungen, erlaubt sind {JE_FUNKTION}"
    gesamt = anweisungen(baum)
    return f"exporte.py hat {gesamt} Anweisungen, erlaubt sind {GESAMT}" if gesamt > GESAMT else None


def lauf(args, cwd) -> tuple[bool, str]:
    try:
        r = subprocess.run([sys.executable, *map(str, args)], cwd=cwd, capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    except subprocess.TimeoutExpired:
        return False, "Zeitüberschreitung"
    return r.returncode == 0, ((r.stdout.strip() or r.stderr.strip()).splitlines() or ["keine Ausgabe"])[-1]


def main() -> int:
    if len(sys.argv) != 2:
        print("Aufruf: pruefe.py <worker-ordner>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    fehler = strukturfehler(worker / "exporte.py")
    if fehler:
        print(fehler)
        return 1
    with tempfile.TemporaryDirectory(prefix="bench-umbau-") as tmp:
        kopie = Path(tmp) / "kopie"
        shutil.copytree(worker, kopie)
        ok, zeile = lauf(["-c", VERGLEICH, AUSGANG / "exporte.py", kopie / "exporte.py", *FUNKTIONEN], kopie)
        if not ok:
            print(f"Verhalten geändert: {zeile}")
            return 1
        shutil.copy(AUSGANG / "test_exporte.py", kopie / "test_ursprung.py")
        ok, zeile = lauf(["-m", "unittest", "discover"], kopie)
        if not ok:
            print(f"Tests nicht grün: {zeile}")
            return 1
    print("Struktur, Verhalten und Tests in Ordnung")
    return 0


if __name__ == "__main__":
    sys.exit(main())
