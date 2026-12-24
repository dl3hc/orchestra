"""Mengenrabatt-Staffeln für Bestellungen.

Jede Staffel gilt ab der angegebenen Menge: ab 100 Stück 10 %, ab 500
Stück 25 %, ab 1000 Stück 40 %.
"""

# (Ab-Menge in Stück, Rabatt in Prozent), aufsteigend nach Ab-Menge.
STAFFELN = ((100, 10), (500, 25), (1000, 40))


def rabatt_prozent(menge):
    """Rabatt in Prozent für diese Stückzahl; 0, wenn keine Staffel greift."""
    prozent = 0
    for ab_menge, stufen_prozent in STAFFELN:
        if menge >= ab_menge:
            prozent = stufen_prozent
    return prozent


def rabatt_cents(brutto_cents, prozent):
    """Rabattbetrag in ganzen Cent; abgerundet auf den ganzen Cent."""
    return brutto_cents * prozent // 100