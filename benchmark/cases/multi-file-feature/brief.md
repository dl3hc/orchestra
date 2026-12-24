# Auftrag: Gruppe für Kontakte ergänzen

Das Paket `kontakte` verwaltet Kontakte (Name, Telefon) in einer JSON-Datei.
Die vorhandenen Tests sind grün.

Jeder Kontakt soll künftig eine **Gruppe** (`gruppe`) haben. Ergänze das Paket
an allen betroffenen Stellen:

1. **Datenmodell** (`kontakte/modell.py`): `kontakt_neu(name, telefon)` legt
   den Kontakt mit `gruppe` = `"allgemein"` an. Zusätzlich soll `kontakt_neu`
   `gruppe` als optionales Schlüsselwort annehmen.
2. **Speicherung** (`kontakte/speicher.py`): `speichern` schreibt `gruppe`
   mit. `laden` muss auch bestehende Dateien ohne `gruppe` einlesen können;
   fehlende Gruppen werden mit `"allgemein"` aufgefüllt.
3. **Auswertung** (`kontakte/auswertung.py`): Neue Funktion
   `gruppen_zaehlen(kontakte)` liefert ein Dict mit der Anzahl Kontakte pro
   Gruppe (leere Liste ergibt ein leeres Dict).
4. **Befehlszeile** (`kontakte/cli.py`): `hinzufuegen` nimmt optional
   `--gruppe <gruppe>` an (ohne Angabe: `"allgemein"`). Neuer Befehl
   `gruppen <datei>` gibt pro Gruppe genau eine Zeile `{gruppe}: {anzahl}`
   aus, sortiert alphabetisch nach Gruppe. Die bisherigen Befehle (`hinzufuegen`,
   `liste`, `anzahl`) und Exit-Codes (0 Erfolg, 2 Fehlbenutzung) bleiben
   unverändert.

Ergänze die Tests für die neue Gruppe; `python3 -m unittest discover` muss
grün bleiben. Ändere sonst nichts am Paket.