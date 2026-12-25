#!/usr/bin/env python3
"""Final check of the task `pure-refactoring`.

Usage: `check.py <worker-folder>`. Checks the structure limit from the task, the behaviour against the
original module (results, exceptions, unchanged input) and the worker's tests together with the
original tests. Everything runs in temp copies. Exit: 0 passed, 1 failed.
"""
from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

START_STATE = Path(__file__).resolve().parents[1] / "start_state"
FUNCTIONS = ("export_customers", "export_articles", "export_orders")
PER_FUNCTION, TOTAL = 12, 40

COMPARISON = '''\
import copy, importlib.util, random, sys

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def result(function, data):
    copy_of = copy.deepcopy(data)
    try:
        out = ("ok", type(function(copy_of)).__name__, function(copy_of))
    except Exception as error:
        out = ("error", type(error).__name__)
    return out, repr(copy_of) == repr(data)

original, new = load("original", sys.argv[1]), load("new", sys.argv[2])
rng = random.Random(7)
CHOICES = {
    "name": ["Anna", "Plank", "Clemens", " Dora ", "", "  ", None, 5],
    "category": ["Wood", "Wood", "Metal", " Metal", "", None, 3],
    "value": [1, 1, 2, 2.0, 2.5, -3, 0, True, "4", None],
    "active": [True, True, True, True, 1, False, None],
    "deleted": [False, False, False, False, 0, True],
}
VALID_COUNTS = {"name": 4, "category": 4, "value": 8, "active": 5, "deleted": 5}
cases = [[], [{}], [{"active": True}], None, 5]
for i in range(1500):
    strict = i % 3 == 0          # only valid entries: here the order decides
    case = []
    for _ in range(rng.randint(1, 7)):
        entry = {k: rng.choice(w[:VALID_COUNTS[k]] if strict else w) for k, w in CHOICES.items()}
        if not strict and rng.random() < 0.1:
            del entry[rng.choice(list(entry))]
        case.append(entry)
    cases.append(case)
for value in (1, None):           # missing value alone, without another source of error
    entry = {"name": "Anna", "category": "Wood", "active": True}
    cases.append([entry, dict(entry, name="Plank", value=value)])
for case in cases:
    for name in sys.argv[3:]:
        expected, actual = result(getattr(original, name), case), result(getattr(new, name), case)
        if repr(expected) != repr(actual):
            print(f"{name}({case!r}): before {expected!r}, now {actual!r}"[:600])
            sys.exit(1)
'''


def instructions(node) -> int:
    return sum(isinstance(k, ast.stmt) for k in ast.walk(node))


def structure_errors(path: Path) -> str | None:
    try:
        tree_of = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError) as errors:
        return f"exports.py unreadable: {errors}"
    for name in FUNCTIONS:
        for k in tree_of.body:
            if isinstance(k, ast.FunctionDef) and k.name == name and instructions(k) - 1 > PER_FUNCTION:
                return f"{name} has {instructions(k) - 1} statements, allowed are {PER_FUNCTION}"
    total = instructions(tree_of)
    return f"exports.py has {total} statements, allowed are {TOTAL}" if total > TOTAL else None


def run_call(args, cwd) -> tuple[bool, str]:
    try:
        r = subprocess.run([sys.executable, *map(str, args)], cwd=cwd, capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    except subprocess.TimeoutExpired:
        return False, "Timeout"
    return r.returncode == 0, ((r.stdout.strip() or r.stderr.strip()).splitlines() or ["no output"])[-1]


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: check.py <worker-folder>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    errors = structure_errors(worker / "exports.py")
    if errors:
        print(errors)
        return 1
    with tempfile.TemporaryDirectory(prefix="bench-refactoring-") as tmp:
        copy_dir = Path(tmp) / "copy_dir"
        shutil.copytree(worker, copy_dir)
        ok, line = run_call(["-c", COMPARISON, START_STATE / "exports.py", copy_dir / "exports.py", *FUNCTIONS], copy_dir)
        if not ok:
            print(f"Behaviour changed: {line}")
            return 1
        shutil.copy(START_STATE / "test_exports.py", copy_dir / "test_original.py")
        ok, line = run_call(["-m", "unittest", "discover"], copy_dir)
        if not ok:
            print(f"Tests not green: {line}")
            return 1
    print("Structure, behaviour and tests are fine")
    return 0


if __name__ == "__main__":
    sys.exit(main())
