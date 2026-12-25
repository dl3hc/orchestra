"""Tests for the further benchmark cases.

Checks per case: the fields of case.json, that the final check fails on the start
state and passes with the solution, that the visible check command passes, and that
plausible but wrong solutions fail.

No real worker, no network, no `orchestra` call: `final_check` starts `check.py`
directly with sys.executable. The autouse fixture, as in tests/test_bench_cases.py,
puts HOME/ORCHESTRA_STATE_DIR into a temp folder and sets HERDR_ENV=0.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

from bench_cases import final_check, load_cases, apply_solution  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    """HOME/ORCHESTRA_STATE_DIR point to a temp folder, no Herdr."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ORCHESTRA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HERDR_ENV", "0")


@pytest.fixture(scope="module")
def cases():
    return {a["name"]: a for a in load_cases()}


def _by_name(cases, name):
    assert name in cases, f"case '{name}' not loaded"
    return cases[name]


def _worker_folder(case: dict, root: Path) -> Path:
    """Fresh worker folder, filled with start_state/ (if present)."""
    worker = root / "worker"
    worker.mkdir(parents=True)
    source_dir = Path(case["folder"]) / "start_state"
    if source_dir.is_dir():
        shutil.copytree(source_dir, worker, dirs_exist_ok=True)
    return worker


def _check_command_runs(case: dict, worker: Path) -> bool:
    """Visible check command in the worker folder; True on exit 0."""
    r = subprocess.run(case["check_command"], shell=True, cwd=str(worker),
                       capture_output=True, text=True, timeout=300)
    return r.returncode == 0


# ---------------------------------------------------------------------------
# Task 1: bug-without-test
# ---------------------------------------------------------------------------

def test_bug_without_test_fields(cases):
    a = _by_name(cases, "bug-without-test")
    assert a["role"] == "coder"
    assert a["group"] == "open"
    assert a["check_command"] == "python3 -m unittest discover"
    assert a["expected_status"] == "DONE"
    assert a["needs_network"] is False


def test_bug_without_test_check_command_passes_on_start_state(cases, tmp_path):
    """The visible check command passes on the start state (green tests)."""
    worker = _worker_folder(_by_name(cases, "bug-without-test"), tmp_path)
    assert _check_command_runs(cases["bug-without-test"], worker)


def test_bug_without_test_final_check_fails_on_start_state(cases, tmp_path):
    a = _by_name(cases, "bug-without-test")
    ok, _ = final_check(a, _worker_folder(a, tmp_path))
    assert ok is False


def test_bug_without_test_passes_with_solution(cases, tmp_path):
    a = _by_name(cases, "bug-without-test")
    worker = _worker_folder(a, tmp_path)
    apply_solution(a, worker, "test-task")
    ok, reason_text = final_check(a, worker)
    assert ok is True, f"final check should pass with the solution: {reason_text}"
    assert _check_command_runs(a, worker)


def test_bug_without_test_wrong_solution_error_not_fixed(cases, tmp_path):
    """Wrong solution: the bug remains, but tests are added that
    do not cover the bug (catalog tests only)."""
    a = _by_name(cases, "bug-without-test")
    worker = _worker_folder(a, tmp_path)
    (worker / "test_extra.py").write_text(
        "import unittest\n"
        "from order import catalog\n"
        "class TestExtra(unittest.TestCase):\n"
        "    def test_price(self):\n"
        "        self.assertEqual(catalog.price('screw'), 150)\n",
        encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


def test_bug_without_test_wrong_solution_fixed_without_new_test(cases, tmp_path):
    """Wrong solution: tiers is fixed (>= instead of >), but no
    test was added that fails against the buggy original."""
    a = _by_name(cases, "bug-without-test")
    worker = _worker_folder(a, tmp_path)
    (worker / "order" / "tiers.py").write_text(
        '"""Quantity discount tiers for orders."""\n'
        'TIERS = ((100, 10), (500, 25), (1000, 40))\n'
        '\n'
        'def discount_percent(quantity):\n'
        '    percent = 0\n'
        '    for threshold, tier_percent in TIERS:\n'
        '        if quantity >= threshold:\n'
        '            percent = tier_percent\n'
        '    return percent\n'
        '\n'
        'def discount_cents(gross_cents, percent):\n'
        '    return gross_cents * percent // 100\n',
        encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


def test_bug_without_test_wrong_solution_only_symptom_fixed(cases, tmp_path):
    """Wrong solution: only the symptom is fixed — the function special-cases
    exactly 100 pieces, the actual tier boundary remains wrong (from 500/1000
    the discount is missing exactly at the threshold)."""
    a = _by_name(cases, "bug-without-test")
    worker = _worker_folder(a, tmp_path)
    (worker / "order" / "tiers.py").write_text(
        '"""Quantity discount tiers for orders."""\n'
        'TIERS = ((100, 10), (500, 25), (1000, 40))\n'
        '\n'
        'def discount_percent(quantity):\n'
        '    if quantity == 100:\n'
        '        return 10\n'
        '    percent = 0\n'
        '    for threshold, tier_percent in TIERS:\n'
        '        if quantity > threshold:\n'
        '            percent = tier_percent\n'
        '    return percent\n'
        '\n'
        'def discount_cents(gross_cents, percent):\n'
        '    return gross_cents * percent // 100\n',
        encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


# ---------------------------------------------------------------------------
# Aufgabe 2: multi-file-feature
# ---------------------------------------------------------------------------

def test_multi_file_feature_fields(cases):
    a = _by_name(cases, "multi-file-feature")
    assert a["role"] == "coder"
    assert a["group"] == "open"
    assert a["check_command"] == "python3 -m unittest discover"
    assert a["expected_status"] == "DONE"
    assert a["needs_network"] is False


def test_multi_file_feature_check_command_requires_start_state(cases, tmp_path):
    """The visible check command passes on the start state (green tests)."""
    worker = _worker_folder(_by_name(cases, "multi-file-feature"), tmp_path)
    assert _check_command_runs(_by_name(cases, "multi-file-feature"), worker)


def test_multi_file_feature_final_check_fails_on_start_state(cases, tmp_path):
    a = _by_name(cases, "multi-file-feature")
    ok, _ = final_check(a, _worker_folder(a, tmp_path))
    assert ok is False


def test_multi_file_feature_passes_with_solution(cases, tmp_path):
    a = _by_name(cases, "multi-file-feature")
    worker = _worker_folder(a, tmp_path)
    apply_solution(a, worker, "test-task")
    ok, reason_text = final_check(a, worker)
    assert ok is True, f"Final check should pass with the solution: {reason_text}"
    assert _check_command_runs(a, worker)


def test_multi_file_feature_wrong_solution_only_the_model(cases, tmp_path):
    """Wrong solution: only the data model gets the group; the other
    modules (storage, analysis, CLI) stay unchanged."""
    a = _by_name(cases, "multi-file-feature")
    worker = _worker_folder(a, tmp_path)
    (worker / "contacts" / "model.py").write_text(
        "def new_contact(name, phone, group='general'):\n"
        "    return {'name': name, 'phone': phone, 'group': group}\n",
        encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


def test_multi_file_feature_wrong_solution_groups_unsorted(cases, tmp_path):
    """Wrong solution: everything works, but `groups` is not sorted
    alphabetically by group."""
    a = _by_name(cases, "multi-file-feature")
    worker = _worker_folder(a, tmp_path)
    apply_solution(a, worker, "test-task")
    cli = worker / "contacts" / "cli.py"
    text = cli.read_text(encoding="utf-8")
    assert "for group in sorted(counts):" in text
    cli.write_text(text.replace("for group in sorted(counts):",
                                 "for group in sorted(counts, reverse=True):"),
                   encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


def test_multi_file_feature_wrong_solution_wrong_count(cases, tmp_path):
    """Wrong solution: `count_by_group` counts wrong (everything as 'general')."""
    a = _by_name(cases, "multi-file-feature")
    worker = _worker_folder(a, tmp_path)
    apply_solution(a, worker, "test-task")
    (worker / "contacts" / "analysis.py").write_text(
        "def count(contacts):\n"
        "    return len(contacts)\n"
        "def find(contacts, name):\n"
        "    for contact in contacts:\n"
        "        if contact['name'] == name:\n"
        "            return contact\n"
        "    return None\n"
        "def count_by_group(contacts):\n"
        "    return {'general': len(contacts)}\n",
        encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


def test_multi_file_feature_wrong_solution_old_file_broken(cases, tmp_path):
    """Wrong solution: `load` does not fill in missing groups — old files
    without `group` are thereby broken."""
    a = _by_name(cases, "multi-file-feature")
    worker = _worker_folder(a, tmp_path)
    apply_solution(a, worker, "test-task")
    (worker / "contacts" / "storage.py").write_text(
        "import json\n"
        "def save(path, contacts):\n"
        "    with open(path, 'w', encoding='utf-8') as file:\n"
        "        json.dump({'contacts': contacts}, file)\n"
        "def load(path):\n"
        "    try:\n"
        "        with open(path, encoding='utf-8') as file:\n"
        "            data = json.load(file)\n"
        "    except FileNotFoundError:\n"
        "        return []\n"
        "    return data['contacts']\n",
        encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


# ---------------------------------------------------------------------------
# Task 3: pure-refactoring
# ---------------------------------------------------------------------------
AS_CLASS = """
class Export:
    def __init__(self, sign=1, default=None):
        self.sign, self.default = sign, default

    def valid(self, e):
        if not e.get("active", False) or e.get("deleted", False) or not e["name"]:
            return None
        if not isinstance(e["name"], str) or not isinstance(e["category"], str):
            return None
        value = e["value"] if self.default is None else e.get("value", self.default)
        parts = (e["name"].strip(), e["category"].strip(), value)
        return parts if isinstance(value, (int, float)) and parts[0] and parts[1] else None

    def lines(self, entries):
        data = [t for t in map(self.valid, entries) if t]
        data.sort(key=lambda t: (t[1], self.sign * t[2]))
        return [f"{n};{k};{w}" for n, k, w in data]


def export_customers(customers):
    return Export().lines(customers)


def export_articles(articles):
    return Export(sign=-1).lines(articles)


def export_orders(orders):
    return Export(default=0).lines(orders)
"""


def _check_refactoring(cases, tmp_path, modify):
    """Final check for the reference solution after `modify` has changed its source."""
    case = _by_name(cases, "pure-refactoring")
    worker = _worker_folder(case, tmp_path)
    apply_solution(case, worker, "test-task")
    file = worker / "exports.py"
    previous = file.read_text(encoding="utf-8")
    after_change = modify(previous)
    assert after_change != previous
    file.write_text(after_change, encoding="utf-8")
    return final_check(case, worker)


def test_refactoring_different_correct_design_passes(cases, tmp_path):
    ok, reason = _check_refactoring(cases, tmp_path, lambda _: AS_CLASS)
    assert ok is True, reason


@pytest.mark.parametrize("old, new", [
    ("(articles, values_descending=True)", "(articles)"),               # sort order unified
    ("(orders, value_missing_as_zero=True)", "(orders)"),               # missing value becomes an error
    ("(customers)\n", "(customers, value_missing_as_zero=True)\n"),     # KeyError disappears
    ("(row[1], -row[2]))", "(row[1], row[2]), reverse=True)"),
])
def test_refactoring_lost_difference_fails(cases, tmp_path, old, new):
    def modify(text):
        header, separator, rest = text.rpartition(old)
        return header + new + rest if separator else text
    ok, reason = _check_refactoring(cases, tmp_path, modify)
    assert ok is False and "Behaviour" in reason


def test_refactoring_changed_input_fails(cases, tmp_path):
    ok, _ = _check_refactoring(cases, tmp_path,
                          lambda t: t.replace("    data = []\n", "    data = []\n    entries.sort(key=str)\n", 1))
    assert ok is False


def test_refactoring_without_change_fails_on_structure_measure(cases, tmp_path):
    case = _by_name(cases, "pure-refactoring")
    ok, reason = final_check(case, _worker_folder(case, tmp_path))
    assert ok is False and "statements" in reason


def test_refactoring_existing_tests_do_not_show_differences(cases, tmp_path):
    """The visible check command must not reveal what the final check additionally checks."""
    case = _by_name(cases, "pure-refactoring")
    worker = _worker_folder(case, tmp_path)
    apply_solution(case, worker, "test-task")
    file = worker / "exports.py"
    text = file.read_text(encoding="utf-8")
    file.write_text(text.replace("(articles, values_descending=True)", "(articles)"), encoding="utf-8")
    assert _check_command_runs(case, worker)
