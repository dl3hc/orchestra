#!/usr/bin/env python3
"""Final check of the case `multi-file-feature`.

Usage: `check.py <worker-folder>`.

Checks three things:
1. The behavior of the package `contacts` is correct: new group with default,
   old files without a group remain readable, `count_by_group` counts correctly.
2. The command line works end-to-end (add with and without --group, new command
   groups in the required form and sort order, exit codes unchanged).
3. The extension actually affects four modules (model, storage, analysis,
   cli): each must have changed compared to the start state.

The worker folder is not changed. Exit: 0 passed, 1 not passed.
Python standard library only, no pytest.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_START_STATE = Path(__file__).resolve().parents[1] / "start_state" / "contacts"
MODULE = ("model.py", "storage.py", "analysis.py", "cli.py")

BEHAVIOR_CHECK = '''\
"""Hidden behavior check for the contacts package (final check)."""
import json
import tempfile
from pathlib import Path

from contacts import analysis, model, storage

with tempfile.TemporaryDirectory() as tmp:
    tmp_path = Path(tmp)

    # Data model: default group and optional keyword argument.
    contact = model.new_contact("anna", "123")
    assert contact == {"name": "anna", "phone": "123", "group": "general"}, contact
    assert model.new_contact("bo", "456", group="family")["group"] == "family"

    # Read old file content without group: default is filled in.
    old = tmp_path / "old.json"
    old.write_text(json.dumps({"contacts": [{"name": "curt", "phone": "789"}]}),
                   encoding="utf-8")
    loaded = storage.load(str(old))
    assert loaded == [{"name": "curt", "phone": "789", "group": "general"}], loaded

    # Written file contains the group.
    new = tmp_path / "new.json"
    storage.save(str(new), [contact])
    data = json.loads(new.read_text(encoding="utf-8"))
    assert data["contacts"] == [contact], data

    # Analysis: number per group.
    contacts = [
        model.new_contact("anna", "1"),
        model.new_contact("bo", "2", group="family"),
        model.new_contact("cura", "3", group="work"),
        model.new_contact("dido", "4"),
    ]
    assert analysis.count_by_group([]) == {}, "empty list"
    expected = {"general": 2, "family": 1, "work": 1}
    actual = analysis.count_by_group(contacts)
    assert dict(actual) == expected, actual

print("behavior ok")
'''


def _run(cmd, cwd, env=None, time_limit=120):
    """Run a command; returns (returncode, stdout, stderr)."""
    proc_env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", HERDR_ENV="0")
    if env:
        proc_env.update(env)
    try:
        r = subprocess.run(cmd, cwd=str(cwd), env=proc_env,
                           capture_output=True, text=True, timeout=time_limit)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "Timeout"


def _error_message(stdout, stderr):
    """Short reason: last non-empty line, otherwise default message."""
    for text in (stdout, stderr):
        lines = [z for z in text.splitlines() if z.strip()]
        if lines:
            return lines[-1].strip()
    return "no output"


def _cli_lines(stdout):
    """CLI output of the groups command as a list (group, count)."""
    pairs = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        group, separator, count = line.partition(": ")
        if not separator:
            raise ValueError(f"Line without format '{{group}}: {{count}}': {line!r}")
        pairs.append((group, int(count.strip())))
    return pairs


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: check.py <worker-folder>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    if not worker.is_dir():
        print(f"Not passed: worker folder {worker} does not exist")
        return 1

    with tempfile.TemporaryDirectory(prefix="bench-multi-file-feature-") as tmp:
        tmp_path = Path(tmp)

        # 1. Behavior of the Python API.
        check_folder = tmp_path / "behavior"
        check_folder.mkdir()
        script_path = check_folder / "check_behavior.py"
        script_path.write_text(BEHAVIOR_CHECK, encoding="utf-8")
        rc, out, err = _run([sys.executable, str(script_path)], cwd=check_folder,
                             env={"PYTHONPATH": str(worker)})
        if rc != 0:
            print(f"Not passed: behavior of contacts is wrong: {_error_message(out, err)}")
            return 1

        # 2. Command line end-to-end.
        data = tmp_path / "contacts.json"
        rc, out, err = _run([sys.executable, "-m", "contacts.cli", "add",
                              str(data), "anna", "123"], cwd=worker)
        if rc != 0:
            print(f"Not passed: add fails: {_error_message(out, err)}")
            return 1
        rc, out, err = _run([sys.executable, "-m", "contacts.cli", "add",
                              str(data), "bo", "456", "--group", "family"], cwd=worker)
        if rc != 0:
            print(f"Not passed: add with --group fails: "
                  f"{_error_message(out, err)}")
            return 1

        # Old file content without group must remain readable via the CLI.
        old = tmp_path / "old.json"
        old.write_text(json.dumps({"contacts": [{"name": "curt", "phone": "789"}]}),
                       encoding="utf-8")
        rc, out, err = _run([sys.executable, "-m", "contacts.cli", "groups",
                              str(old)], cwd=worker)
        if rc != 0:
            print(f"Not passed: groups on old file without group "
                  f"fails: {_error_message(out, err)}")
            return 1
        try:
            pairs = _cli_lines(out)
        except ValueError as errors:
            print(f"Not passed: groups output has wrong format: {errors}")
            return 1
        if pairs != [("general", 1)]:
            print(f"Not passed: groups on old file: expected "
                  f"[('general', 1)], got {pairs}")
            return 1

        rc, out, err = _run([sys.executable, "-m", "contacts.cli", "groups",
                              str(data)], cwd=worker)
        if rc != 0:
            print(f"Not passed: groups fails: {_error_message(out, err)}")
            return 1
        try:
            pairs = _cli_lines(out)
        except ValueError as errors:
            print(f"Not passed: groups output has wrong format: {errors}")
            return 1
        if pairs != sorted(pairs) or dict(pairs) != {"general": 1, "family": 1}:
            print(f"Not passed: groups output (sorted alphabetically by group, "
                  f"format '{{group}}: {{count}}'): {pairs}")
            return 1

        # Existing commands and exit codes unchanged.
        rc, out, err = _run([sys.executable, "-m", "contacts.cli", "count",
                              str(data)], cwd=worker)
        if rc != 0 or out.strip() != "2":
            print(f"Not passed: count no longer works: rc={rc} {out!r}")
            return 1
        rc, out, err = _run([sys.executable, "-m", "contacts.cli", "list",
                              str(data)], cwd=worker)
        if rc != 0 or "anna" not in out or "bo" not in out:
            print(f"Not passed: list no longer works: rc={rc} {out!r}")
            return 1
        for args in (["add", str(data)], ["quiz", str(data)], []):
            rc, _out, _err = _run([sys.executable, "-m", "contacts.cli", *args],
                                    cwd=worker)
            if rc != 2:
                print(f"Not passed: exit code on misuse {args} is {rc}, "
                      f"expected 2")
                return 1

        # 3. Structure: all four modules were changed.
        for module in MODULE:
            worker_file = worker / "contacts" / module
            original = REPO_START_STATE / module
            if not worker_file.is_file():
                print(f"Not passed: contacts/{module} is missing")
                return 1
            if worker_file.read_bytes() == original.read_bytes():
                print(f"Not passed: contacts/{module} was not changed compared to "
                      f"the start state — the extension should affect "
                      f"four modules")
                return 1

    print("Final check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())