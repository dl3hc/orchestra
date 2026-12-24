"""Speichern und Laden von Kontaktlisten als JSON-Datei."""
import json


def speichern(pfad, kontakte):
    """Kontakte als JSON-Datei schreiben."""
    with open(pfad, "w", encoding="utf-8") as datei:
        json.dump({"kontakte": kontakte}, datei)


def laden(pfad):
    """Kontakte aus einer JSON-Datei lesen; fehlt die Datei, gibt es keine."""
    try:
        with open(pfad, encoding="utf-8") as datei:
            daten = json.load(datei)
    except FileNotFoundError:
        return []
    return daten["kontakte"]