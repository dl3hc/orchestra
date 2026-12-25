"""Read, write and validate orders.

An order is a list of line items; each line item is
a dict with the keys 'article' (string) and 'quantity' (integer).
"""
import json

from order import catalog


def read_orders(path):
    """Read orders from a JSON file.

    The file contains a list of line items. The return value is a list
    of line-item dicts with the keys 'article' and 'quantity'.
    """
    with open(path, encoding="utf-8") as file:
        items = json.load(file)
    return [{"article": p["article"], "quantity": p["quantity"]} for p in items]


def write_orders(path, items):
    """Write orders as a JSON file."""
    with open(path, "w", encoding="utf-8") as file:
        json.dump(items, file, ensure_ascii=False, indent=2)


def validate(items):
    """Validate all line items; otherwise ValueError with an English message.

    Valid means: the article is in the catalog and the quantity is >= 0.
    """
    for item in items:
        if item["quantity"] < 0:
            raise ValueError(f"Negative quantity: {item['quantity']}")
        if not catalog.is_in_catalog(item["article"]):
            raise ValueError(f"Unknown article: {item['article']}")


def total_quantity(items):
    """Sum of all quantities of the line items."""
    return sum(item["quantity"] for item in items)


def group_by_article(items):
    """Quantities summed per article: dict article name -> total quantity."""
    quantities = {}
    for item in items:
        quantities[item["article"]] = quantities.get(item["article"], 0) + item["quantity"]
    return quantities
