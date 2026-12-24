"""Artikelkatalog des Shops: Stückpreise, alle Beträge in ganzen Cent."""

PREISE = {
    "schraube": 150,
    "mutter": 95,
    "blech": 2450,
}


def preis(artikel):
    """Stückpreis dieses Artikels in Cent."""
    return PREISE[artikel]


def ist_im_katalog(artikel):
    """True, wenn dieser Artikel im Katalog steht."""
    return artikel in PREISE


def artikel_namen():
    """Alle Artikelnamen, alphabetisch sortiert."""
    return sorted(PREISE)