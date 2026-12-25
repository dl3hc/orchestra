"""Analyses over contact lists."""
from contacts.model import DEFAULT_GROUP


def count(contacts):
    """Number of contacts."""
    return len(contacts)


def find(contacts, name):
    """Find the first contact with this name, otherwise None."""
    for contact in contacts:
        if contact["name"] == name:
            return contact
    return None


def count_by_group(contacts):
    """Number of contacts per group as a dict."""
    counts = {}
    for contact in contacts:
        group = contact.get("group", DEFAULT_GROUP)
        counts[group] = counts.get(group, 0) + 1
    return counts