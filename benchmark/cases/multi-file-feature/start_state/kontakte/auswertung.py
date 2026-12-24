"""Auswertungen über Kontaktlisten."""


def anzahl(kontakte):
    """Anzahl der Kontakte."""
    return len(kontakte)


def finde(kontakte, name):
    """Ersten Kontakt mit diesem Namen suchen, sonst None."""
    for kontakt in kontakte:
        if kontakt["name"] == name:
            return kontakt
    return None