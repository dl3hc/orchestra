"""Data model for contacts."""

DEFAULT_GROUP = "general"


def new_contact(name, phone, group=DEFAULT_GROUP):
    """Create a new contact as a dict."""
    return {"name": name, "phone": phone, "group": group}