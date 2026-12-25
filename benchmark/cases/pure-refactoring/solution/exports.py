"""Exports for records of the club database.

The three exports `export_customers`, `export_articles` and
`export_orders` share a common flow that now stands in only one place
(`_export_all`). The public names and signatures stay as in the starting
state.

The two differences between the exports remain intentionally preserved
and are controlled via parameters:

- `value_missing_as_zero`: if the "value" key is missing, it counts as
  0 (otherwise the key is required);
- `values_descending`: sort descending by value within a category
  (otherwise ascending).
"""


def _export_all(entries, value_missing_as_zero=False, values_descending=False):
    """The common flow of all three exports.

    Go through the entries, filter by active flag and deleted mark,
    check name, category and value, sort by category and value and
    build semicolon-separated lines.
    """
    data = []
    for entry in entries:
        # Without an active flag the entry does not come into the export.
        if not entry.get("active", False):
            continue
        # Deleted entries stay outside.
        if entry.get("deleted", False):
            continue
        # An entry without a name cannot be designated.
        if not entry["name"]:
            continue
        # Names must be text, so that the line is correct.
        if not isinstance(entry["name"], str):
            continue
        # The category orders an entry; without text no line.
        if not isinstance(entry["category"], str):
            continue
        # The value must be a number; depending on the export the key
        # is either required or a missing one counts as 0.
        value = entry.get("value", 0) if value_missing_as_zero else entry["value"]
        if not isinstance(value, (int, float)):
            continue
        # Leading/trailing spaces do not disturb the line.
        name = entry["name"].strip()
        category = entry["category"].strip()
        if not name or not category:
            continue
        data.append((name, category, value))
    # Sorting: first category, then value — ascending, or with
    # `values_descending` descending by value.
    if values_descending:
        ordered = sorted(data, key=lambda row: (row[1], -row[2]))
    else:
        ordered = sorted(data, key=lambda row: (row[1], row[2]))
    lines = []
    for name, category, value in ordered:
        # One line per entry: name; category; value.
        lines.append(f"{name};{category};{value}")
    return lines


def export_customers(customers):
    """Exports active customers as a list of CSV lines."""
    return _export_all(customers)


def export_articles(articles):
    """Exports active articles as a list of CSV lines."""
    return _export_all(articles, values_descending=True)


def export_orders(orders):
    """Exports active orders as a list of CSV lines."""
    return _export_all(orders, value_missing_as_zero=True)
