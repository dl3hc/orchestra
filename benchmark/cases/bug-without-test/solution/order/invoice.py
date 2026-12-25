"""Amounts of an order: a single line item, all in whole cents."""
from order import catalog, tiers, tax


def line(article, quantity):
    """Amounts for one line item of an order.

    The return value is a dict with the keys 'net', 'discount', 'tax'
    and 'gross' (all whole cents). The quantity discount depends on
    the quantity of this one line item.
    """
    net = catalog.price(article) * quantity
    percent = tiers.discount_percent(quantity)
    discount = tiers.discount_cents(net, percent)
    after_discount = net - discount
    tax_amount = tax.tax_cents(after_discount)
    return {
        "net": net,
        "discount": discount,
        "tax": tax_amount,
        "gross": after_discount + tax_amount,
    }
