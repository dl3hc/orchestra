"""Quantity discount tiers for orders.

Each tier applies from the given quantity: from 100 pieces 10 %, from 500
pieces 25 %, from 1000 pieces 40 %.
"""

# (threshold quantity in pieces, discount in percent), ascending by threshold.
TIERS = ((100, 10), (500, 25), (1000, 40))


def discount_percent(quantity):
    """Discount in percent for this quantity; 0 if no tier applies."""
    percent = 0
    for threshold, tier_percent in TIERS:
        if quantity >= threshold:
            percent = tier_percent
    return percent


def discount_cents(gross_cents, percent):
    """Discount amount in whole cents; rounded down to the whole cent."""
    return gross_cents * percent // 100
