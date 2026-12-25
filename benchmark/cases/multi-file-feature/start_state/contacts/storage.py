"""Save and load contact lists as a JSON file."""
import json


def save(path, contacts):
    """Write contacts as a JSON file."""
    with open(path, "w", encoding="utf-8") as file:
        json.dump({"contacts": contacts}, file)


def load(path):
    """Read contacts from a JSON file; if the file is missing, there are none."""
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        return []
    return data["contacts"]