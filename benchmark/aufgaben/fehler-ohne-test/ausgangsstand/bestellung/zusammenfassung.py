"""Zusammenfassung über eine Liste von Bestellungen; Beträge in ganzen Cent."""
from bestellung import rechnung


def zusammenfassen(positionen):
    """Pro Artikel die Beträge aller Positionen zusammenzählen.

    Rückgabe: Dict je Artikelname mit den Schlüsseln 'menge', 'netto',
    'rabatt', 'steuer' und 'brutto' (alle ganzen Cent).
    """
    ergebnis = {}
    for position in positionen:
        betraege = rechnung.position(position["artikel"], position["menge"])
        eintrag = ergebnis.setdefault(
            position["artikel"],
            {"menge": 0, "netto": 0, "rabatt": 0, "steuer": 0, "brutto": 0},
        )
        eintrag["menge"] += position["menge"]
        for schluessel in ("netto", "rabatt", "steuer", "brutto"):
            eintrag[schluessel] += betraege[schluessel]
    return ergebnis


def sortiere_nach_brutto(zusammengefasst):
    """Artikelnamen nach Bruttbetrag sortieren, höchster zuerst."""
    return sorted(zusammengefasst,
                  key=lambda artikel: zusammengefasst[artikel]["brutto"],
                  reverse=True)