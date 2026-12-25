"""Summary over a list of orders; amounts in whole cents."""
from order import invoice


def summarize(items):
    """Sum the amounts of all line items per article.

    Return value: a dict per article name with the keys 'quantity', 'net',
    'discount', 'tax' and 'gross' (all whole cents).
    """
    result = {}
    for item in items:
        amounts = invoice.line(item["article"], item["quantity"])
        entry = result.setdefault(
            item["article"],
            {"quantity": 0, "net": 0, "discount": 0, "tax": 0, "gross": 0},
        )
        entry["quantity"] += item["quantity"]
        for key in ("net", "discount", "tax", "gross"):
            entry[key] += amounts[key]
    return result


def sort_by_gross(summarized):
    """Sort article names by gross amount, highest first."""
    return sorted(summarized,
                  key=lambda article: summarized[article]["gross"],
                  reverse=True)
