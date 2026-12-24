"""Bestellungen einlesen, schreiben und prüfen.

Eine Bestellanstellung ist eine Liste von Positionen; jede Position ist
ein Dict mit den Schlüsseln 'artikel' (String) und 'menge' (Ganzzahl).
"""
import json

from bestellung import katalog


def lese_bestellungen(pfad):
    """Bestellungen aus einer JSON-Datei lesen.

    Die Datei enthält eine Liste von Positionen. Rückgabe ist eine Liste
    von Positionen-Dicts mit den Schlüsseln 'artikel' und 'menge'.
    """
    with open(pfad, encoding="utf-8") as datei:
        positionen = json.load(datei)
    return [{"artikel": p["artikel"], "menge": p["menge"]} for p in positionen]


def speichere_bestellungen(pfad, positionen):
    """Bestellungen als JSON-Datei schreiben."""
    with open(pfad, "w", encoding="utf-8") as datei:
        json.dump(positionen, datei, ensure_ascii=False, indent=2)


def pruefe(positionen):
    """Alle Positionen prüfen; sonst ValueError mit deutscher Meldung.

    Gültig heißt: der Artikel steht im Katalog und die Menge ist >= 0.
    """
    for position in positionen:
        if position["menge"] < 0:
            raise ValueError(f"Negative Menge: {position['menge']}")
        if not katalog.ist_im_katalog(position["artikel"]):
            raise ValueError(f"Unbekannter Artikel: {position['artikel']}")


def gesamt_menge(positionen):
    """Alle Mengen der Positionen zusammengezählt."""
    return sum(position["menge"] for position in positionen)


def nach_artikel_gruppieren(positionen):
    """Mengen pro Artikel aufsummiert: Dict Artikelname -> Gesamtmenge."""
    mengen = {}
    for position in positionen:
        mengen[position["artikel"]] = mengen.get(position["artikel"], 0) + position["menge"]
    return mengen