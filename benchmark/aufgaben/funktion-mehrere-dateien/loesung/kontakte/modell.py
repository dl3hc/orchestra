"""Datenmodell für Kontakte."""

STANDARD_GRUPPE = "allgemein"


def kontakt_neu(name, telefon, gruppe=STANDARD_GRUPPE):
    """Neuen Kontakt als Dict anlegen."""
    return {"name": name, "telefon": telefon, "gruppe": gruppe}