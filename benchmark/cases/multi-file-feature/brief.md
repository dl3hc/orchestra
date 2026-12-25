# Task: Add a group for contacts

The package `contacts` manages contacts (name, phone) in a JSON file.
The existing tests are green.

Every contact should from now on have a **group** (`group`). Extend the
package at all affected places:

1. **Data model** (`contacts/model.py`): `new_contact(name, phone)` creates
   the contact with `group` = `"general"`. In addition, `new_contact` should
   accept `group` as an optional keyword argument.
2. **Storage** (`contacts/storage.py`): `save` writes `group` as well. `load`
   must also be able to read existing files without `group`; missing groups are
   filled in with `"general"`.
3. **Analysis** (`contacts/analysis.py`): New function
   `count_by_group(contacts)` returns a dict with the number of contacts per
   group (an empty list gives an empty dict).
4. **Command line** (`contacts/cli.py`): `add` optionally accepts
   `--group <group>` (without it: `"general"`). New command `groups <file>`
   prints per group exactly one line `{group}: {count}`, sorted alphabetically
   by group. The existing commands (`add`, `list`, `count`) and exit codes
   (0 success, 2 misuse) remain unchanged.

Extend the tests for the new group; `python3 -m unittest discover` must stay
green. Otherwise change nothing in the package.