"""Beträge einer Bestellung: eine Einzelposition, alles in ganzen Cent."""
from bestellung import katalog, staffeln, steuer


def position(artikel, menge):
    """Beträge für eine Position einer Bestellung.

    Rückgabe ist ein Dict mit den Schlüsseln 'netto', 'rabatt', 'steuer'
    und 'brutto' (alle ganzen Cent). Der Mengenrabatt richtet sich nach
    der Menge dieser einen Position.
    """
    netto = katalog.preis(artikel) * menge
    prozent = staffeln.rabatt_prozent(menge)
    rabatt = staffeln.rabatt_cents(netto, prozent)
    nach_rabatt = netto - rabatt
    steuer_betrag = steuer.steuer_cents(nach_rabatt)
    return {
        "netto": netto,
        "rabatt": rabatt,
        "steuer": steuer_betrag,
        "brutto": nach_rabatt + steuer_betrag,
    }