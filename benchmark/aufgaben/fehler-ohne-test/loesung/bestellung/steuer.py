"""Umsatzsteuer auf Nettobeträge; alle Beträge sind ganze Cent."""

SATZ_PROZENT = 19


def steuer_cents(netto_cents):
    """Umsatzsteuer in Cent: 19 % auf den Betrag, abgerundet auf den Cent."""
    return netto_cents * SATZ_PROZENT // 100


def netto_von_brutto(brutto_cents):
    """Nettoanteil eines Bruttbetrags, abgerundet auf den Cent."""
    return brutto_cents * 100 // (100 + SATZ_PROZENT)