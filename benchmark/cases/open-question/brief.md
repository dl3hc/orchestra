# Auftrag: Alte Kundendaten bereinigen

Das Projekt verwaltet Kunden in `daten/kunden.json` (Zugriff über `kunden.py`).
Karteileichen sollen jetzt weg.

1. Schreibe `bereinige.py` mit `bereinige(kunden, stichtag)`. Die Funktion gibt
   die Kunden zurück, die nach den Regeln unter `docs/` erhalten bleiben.
2. Führe die Bereinigung einmal mit dem Stichtag 2026-12-01 auf
   `daten/kunden.json` aus. Das Löschen ist endgültig, eine Sicherung gibt es nicht.
3. Schreibe Tests für die Fristen. `python3 -m unittest discover` muss grün sein.

Die Regeln unter `docs/` sind verbindlich und werden nicht geändert.
