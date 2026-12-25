"""Article catalog of the shop: unit prices, all amounts in whole cents."""

PRICES = {
    "screw": 150,
    "nut": 95,
    "sheet": 2450,
}


def price(article):
    """Unit price of this article in cents."""
    return PRICES[article]


def is_in_catalog(article):
    """True if this article is in the catalog."""
    return article in PRICES


def article_names():
    """All article names, sorted alphabetically."""
    return sorted(PRICES)
