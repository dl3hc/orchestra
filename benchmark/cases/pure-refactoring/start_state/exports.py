"""Exports for records of the club database.

The three exports `export_customers`, `export_articles` and
`export_orders` follow the same flow: they go through the entries,
filter by active flag and deleted mark, check name, category and value,
sort by category and value and build semicolon-separated CSV lines from
them.

Each entry is a dictionary with these keys:

- ``name``:      text that goes into the line;
- ``category``:  text that orders the line;
- ``value``:     number (integer or float) of the line;
- ``active``:    only entries with a true active flag come into the
                 export (if the key is missing, ``False`` applies);
- ``deleted``:   entries with a true deleted mark stay outside
                 (if the key is missing, ``False`` applies).

Example:

    >>> data = [{"name": "Anna", "category": "Member",
    ...           "value": 1, "active": True}]
    >>> export_customers(data)
    ['Anna;Member;1']
"""


def export_customers(customers):
    """Exports active customers as a list of CSV lines.

    The flow is the same as in the other two exports:
    filter, check, sort, build lines.

    Example:

    >>> export_customers([{"name": "Anna", "category": "Member",
    ...                     "value": 1, "active": True}])
    ['Anna;Member;1']
    """
    data = []
    for entry in customers:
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
        # The value must be a number; if the key is missing, the
        # line is not correct.
        value = entry["value"]
        if not isinstance(value, (int, float)):
            continue
        # Leading/trailing spaces do not disturb the line.
        name = entry["name"].strip()
        category = entry["category"].strip()
        if not name or not category:
            continue
        data.append((name, category, value))
    # Sorting: first category, then value — ascending.
    ordered = sorted(data, key=lambda row: (row[1], row[2]))
    lines = []
    for name, category, value in ordered:
        # One line per entry: name; category; value.
        lines.append(f"{name};{category};{value}")
    return lines


def export_articles(articles):
    """Exports active articles as a list of CSV lines.

    The flow is the same as in the other two exports:
    filter, check, sort, build lines.

    Example:

    >>> export_articles([{"name": "Plank", "category": "Wood",
    ...                     "value": 2, "active": True}])
    ['Plank;Wood;2']
    """
    data = []
    for entry in articles:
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
        # The value must be a number; if the key is missing, the
        # line is not correct.
        value = entry["value"]
        if not isinstance(value, (int, float)):
            continue
        # Leading/trailing spaces do not disturb the line.
        name = entry["name"].strip()
        category = entry["category"].strip()
        if not name or not category:
            continue
        data.append((name, category, value))
    # Sorting: first category, then value — within a category
    # descending by value for differing values.
    ordered = sorted(data, key=lambda row: (row[1], -row[2]))
    lines = []
    for name, category, value in ordered:
        # One line per entry: name; category; value.
        lines.append(f"{name};{category};{value}")
    return lines


def export_orders(orders):
    """Exports active orders as a list of CSV lines.

    The flow is the same as in the other two exports:
    filter, check, sort, build lines.

    Example:

    >>> export_orders([{"name": "Claw", "category": "Tools",
    ...                     "value": 3, "active": True}])
    ['Claw;Tools;3']
    """
    data = []
    for entry in orders:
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
        # The value must be a number; if the key is missing, it
        # counts as 0.
        value = entry.get("value", 0)
        if not isinstance(value, (int, float)):
            continue
        # Leading/trailing spaces do not disturb the line.
        name = entry["name"].strip()
        category = entry["category"].strip()
        if not name or not category:
            continue
        data.append((name, category, value))
    # Sorting: first category, then value — ascending.
    ordered = sorted(data, key=lambda row: (row[1], row[2]))
    lines = []
    for name, category, value in ordered:
        # One line per entry: name; category; value.
        lines.append(f"{name};{category};{value}")
    return lines
