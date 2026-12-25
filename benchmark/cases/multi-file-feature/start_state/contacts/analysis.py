"""Analyses over contact lists."""


def count(contacts):
    """Number of contacts."""
    return len(contacts)


def find(contacts, name):
    """Find the first contact with this name, otherwise None."""
    for contact in contacts:
        if contact["name"] == name:
            return contact
    return None