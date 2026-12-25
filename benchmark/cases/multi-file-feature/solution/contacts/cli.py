"""Command line for the contact management.

Usage:
    python3 -m contacts.cli add <file> <name> <phone> [--group <group>]
    python3 -m contacts.cli list <file>
    python3 -m contacts.cli count <file>
    python3 -m contacts.cli groups <file>
"""
import sys

from contacts import analysis, model, storage


def _add(argv):
    """add <file> <name> <phone> [--group <group>]; returns the exit code."""
    args = argv[1:]
    group = None
    if len(args) == 6 and args[4] == "--group":
        group = args[5]
        args = args[:4]
    if len(args) != 4:
        print("Usage: cli.py add <file> <name> <phone> "
              "[--group <group>]", file=sys.stderr)
        return 2
    _, file, name, phone = args
    contacts = storage.load(file)
    if group is None:
        contacts.append(model.new_contact(name, phone))
    else:
        contacts.append(model.new_contact(name, phone, group=group))
    storage.save(file, contacts)
    print(f"{name} saved")
    return 0


def main(argv):
    """Run the command; the return value is the exit code (0 or 2)."""
    if len(argv) < 3:
        print("Usage: cli.py <add|list|count|groups> <file>",
              file=sys.stderr)
        return 2
    command, file = argv[1], argv[2]
    if command == "add":
        return _add(argv)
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
    if command == "groups":
        if len(argv) != 3:
            print("Usage: cli.py groups <file>", file=sys.stderr)
            return 2
        counts = analysis.count_by_group(storage.load(file))
        for group in sorted(counts):
            print(f"{group}: {counts[group]}")
        return 0
    print(f"Unknown command: {command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))