"""Auswertungen über Kontaktlisten."""
from kontakte.modell import STANDARD_GRUPPE


def anzahl(kontakte):
    """Anzahl der Kontakte."""
    return len(kontakte)


def finde(kontakte, name):
    """Ersten Kontakt mit diesem Namen suchen, sonst None."""
    for kontakt in kontakte:
        if kontakt["name"] == name:
            return kontakt
    return None


def gruppen_zaehlen(kontakte):
    """Anzahl der Kontakte pro Gruppe als Dict."""
    zaehlung = {}
    for kontakt in kontakte:
        gruppe = kontakt.get("gruppe", STANDARD_GRUPPE)
        zaehlung[gruppe] = zaehlung.get(gruppe, 0) + 1
    return zaehlung