"""Value-added tax on net amounts; all amounts are whole cents."""

RATE_PERCENT = 19


def tax_cents(net_cents):
    """Value-added tax in cents: 19 % of the amount, rounded down to the cent."""
    return net_cents * RATE_PERCENT // 100


def net_from_gross(gross_cents):
    """Net portion of a gross amount, rounded down to the cent."""
    return gross_cents * 100 // (100 + RATE_PERCENT)
