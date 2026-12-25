#!/usr/bin/env python3
"""Final check of the task `bug-without-test`.

Usage: `check.py <worker-folder>`.

Checks two things:
1. The behavior of the `order` package is correct — also in cases the
   task does not mention (the boundaries of the quantity discount tiers at
   exactly 100/500/1000 pieces, quantity 0, rounding, summary, IO; the
   input is not changed, the discount applies per line item).
2. The worker's tests pass against the worker's code and fail
   against the original, buggy package (in a temp copy).

The worker folder is not changed. Exit: 0 passed, 1 not passed.
Only Python standard library, no pytest.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_START_STATE = Path(__file__).resolve().parents[1] / "start_state"

BEHAVIOR_CHECK = '''\
"""Hidden behavior check for the order package (final check)."""
import tempfile
from pathlib import Path

from order import (orders, catalog, invoice, tiers, tax, summary)


def main():
    # Cases the task does not mention: the tier boundaries.
    assert tiers.discount_percent(0) == 0, "Quantity 0: no discount"
    assert tiers.discount_percent(99) == 0, "99 pieces: not yet a tier"
    assert tiers.discount_percent(100) == 10, "exactly 100 pieces: 10 %"
    assert tiers.discount_percent(101) == 10, "101 pieces: 10 %"
    assert tiers.discount_percent(500) == 25, "exactly 500 pieces: 25 %"
    assert tiers.discount_percent(501) == 25, "501 pieces: 25 %"
    assert tiers.discount_percent(1000) == 40, "exactly 1000 pieces: 40 %"
    assert tiers.discount_percent(1001) == 40, "1001 pieces: 40 %"
    assert tiers.discount_cents(115, 10) == 11, "Discount rounded down to the cent"
    assert tiers.discount_cents(15000, 0) == 0, "0 % discount"

    assert tax.tax_cents(0) == 0, "Tax on 0"
    assert tax.tax_cents(2565) == 487, "Tax 19 % of 2565"
    assert tax.net_from_gross(16065) == 13500, "Net from gross"

    assert catalog.price("sheet") == 2450, "Catalog price"
    assert catalog.is_in_catalog("nut"), "Article in catalog"
    assert catalog.article_names() == ["nut", "screw", "sheet"], "sorted"

    # Invoices at the boundaries and next to them, other articles included.
    assert invoice.line("screw", 100) == {
        "net": 15000, "discount": 1500, "tax": 2565, "gross": 16065}, "100 screws"
    assert invoice.line("nut", 500) == {
        "net": 47500, "discount": 11875, "tax": 6768, "gross": 42393}, "500 nuts"
    assert invoice.line("sheet", 1000) == {
        "net": 2450000, "discount": 980000, "tax": 279300,
        "gross": 1749300}, "1000 sheets"
    assert invoice.line("screw", 99) == {
        "net": 14850, "discount": 0, "tax": 2821, "gross": 17671}, "99 screws"
    assert invoice.line("screw", 0) == {
        "net": 0, "discount": 0, "tax": 0, "gross": 0}, "0 pieces"

    # Summary over multiple line items; the discount applies per line item.
    items = [{"article": "screw", "quantity": 100},
             {"article": "screw", "quantity": 900},
             {"article": "nut", "quantity": 1000}]
    original = [dict(p) for p in items]
    result = summary.summarize(items)
    assert result["screw"] == {"quantity": 1000, "net": 150000,
                               "discount": 35250, "tax": 21802,
                               "gross": 136552}, "Summary screws"
    assert result["nut"] == {"quantity": 1000, "net": 95000,
                             "discount": 38000, "tax": 10830,
                             "gross": 67830}, "Summary nuts"
    assert summary.sort_by_gross(result) == ["screw", "nut"], "Sort order"
    assert items == original, "Input must not be changed"

    # IO and validation of the orders.
    assert orders.total_quantity(items) == 2000, "Total quantity"
    assert orders.group_by_article(items) == {
        "screw": 1000, "nut": 1000}, "Grouping"
    for invalid in ([{"article": "gear", "quantity": 1}],
                    [{"article": "screw", "quantity": -1}]):
        try:
            orders.validate(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError(f"validate does not reject {invalid}")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "orders.json"
        orders.write_orders(path, items)
        assert orders.read_orders(path) == items, "Write-read round trip"
    print("behavior ok")


main()
'''


def _run(cmd, cwd, env=None, time_limit=120):
    """Run the command; returns (returncode, stdout, stderr)."""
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
    """Short reason: last non-empty line, otherwise a default message."""
    for text in (stdout, stderr):
        lines = [z for z in text.splitlines() if z.strip()]
        if lines:
            return lines[-1].strip()
    return "no output"


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: check.py <worker-folder>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    if not worker.is_dir():
        print(f"Not passed: worker folder {worker} does not exist")
        return 1

    with tempfile.TemporaryDirectory(prefix="bench-bug-without-test-") as tmp:
        tmp_path = Path(tmp)

        # 1. Behavior: correct amounts also in unnamed cases.
        check_folder = tmp_path / "behavior"
        check_folder.mkdir()
        script_path = check_folder / "behavior_check.py"
        script_path.write_text(BEHAVIOR_CHECK, encoding="utf-8")
        rc, out, err = _run([sys.executable, str(script_path)], cwd=check_folder,
                             env={"PYTHONPATH": str(worker)})
        if rc != 0:
            print(f"Not passed: behavior of the order package is wrong: "
                  f"{_error_message(out, err)}")
            return 1

        # 2a. The worker's tests pass against the worker's code. The tests
        #     only run in a temp copy, never in the worker folder itself.
        copy_dir = tmp_path / "copy_dir"
        try:
            shutil.copytree(worker, copy_dir)
        except OSError as e:
            print(f"Not passed: worker folder not readable: {e}")
            return 1
        rc, out, err = _run([sys.executable, "-m", "unittest", "discover"],
                             cwd=copy_dir)
        if rc != 0:
            print(f"Not passed: the worker's tests are not green: "
                  f"{_error_message(out, err)}")
            return 1

        # 2b. The same tests must fail against the original, buggy package
        #     (second temp copy: replace the order package with the original).
        copy_original = tmp_path / "copy_original"
        try:
            shutil.copytree(worker, copy_original)
            original = REPO_START_STATE / "order"
            target = copy_original / "order"
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(original, target)
        except OSError as e:
            print(f"Not passed: copy failed: {e}")
            return 1
        rc, out, err = _run([sys.executable, "-m", "unittest", "discover"],
                             cwd=copy_original)
        # Only a violated expectation is evidence. An ERROR also arises when
        # the tests import a new helper function of the worker that does not
        # exist in the original.
        if not any(line.startswith("FAIL:") for line in err.splitlines()):
            print("Not passed: no worker test fails against the original, "
                  "buggy package — they do not cover the bug")
            return 1

    print("Final check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
