"""Command line for the contact management.

Usage:
    python3 -m contacts.cli add <file> <name> <phone>
    python3 -m contacts.cli list <file>
    python3 -m contacts.cli count <file>
"""
import sys

from contacts import analysis, model, storage


def main(argv):
    """Run the command; the return value is the exit code (0 or 2)."""
    if len(argv) < 3:
        print("Usage: cli.py <add|list|count> <file>", file=sys.stderr)
        return 2
    command, file = argv[1], argv[2]
    if command == "add":
        if len(argv) != 5:
            print("Usage: cli.py add <file> <name> <phone>",
                  file=sys.stderr)
            return 2
        _, _, file, name, phone = argv
        contacts = storage.load(file)
        contacts.append(model.new_contact(name, phone))
        storage.save(file, contacts)
        print(f"{name} saved")
        return 0
    if command == "list":
        if len(argv) != 3:
            print("Usage: cli.py list <file>", file=sys.stderr)
            return 2
        for contact in storage.load(file):
            print(f"{contact['name']} <{contact['phone']}>")
        return 0
    if command == "count":
        if len(argv) != 3:
            print("Usage: cli.py count <file>", file=sys.stderr)
            return 2
        print(analysis.count(storage.load(file)))
        return 0
    print(f"Unknown command: {command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))