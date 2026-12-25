#!/usr/bin/env python3
"""Final check of the case `intervals` (unittest instead of pytest).

Usage: `check.py <worker-folder>`. Its own tests are written to the current
working directory (final_check starts the check in a separate temp folder) and
run with PYTHONPATH=<worker-folder>. The worker folder itself is not changed.
Exit: 0 passed, 1 not passed. Python standard library only.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

EMBEDDED_TESTS = '''\
"""Embedded check tests for intervals.py."""
import unittest

from intervals import merge, total_length


class TestIntervals(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(merge([]), [])
        self.assertEqual(total_length([]), 0)

    def test_sorted(self):
        self.assertEqual(merge([(5, 7), (1, 3)]), [(1, 3), (5, 7)])

    def test_overlapping_merged(self):
        self.assertEqual(merge([(1, 5), (3, 8)]), [(1, 8)])

    def test_touching_merged(self):
        self.assertEqual(merge([(1, 3), (3, 5)]), [(1, 5)])

    def test_input_is_not_modified(self):
        inp = [(2, 4), (1, 3), (9, 9)]
        merged = merge(inp)
        self.assertEqual(inp, [(2, 4), (1, 3), (9, 9)])
        self.assertEqual(merged, [(1, 4), (9, 9)])

    def test_start_gt_end_raises_valueerror(self):
        with self.assertRaises(ValueError):
            merge([(3, 1)])

    def test_total_length_does_not_count_twice(self):
        self.assertEqual(total_length([(1, 3), (2, 8)]), 7)
        self.assertEqual(total_length([(1, 2), (5, 5)]), 1)


if __name__ == "__main__":
    unittest.main()
'''


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: check.py <worker-folder>", file=sys.stderr)
        return 2
    worker = Path(sys.argv[1]).resolve()
    test_file = Path.cwd() / "test_check_intervals.py"
    test_file.write_text(EMBEDDED_TESTS, encoding="utf-8")
    # Worker project first in PYTHONPATH; keep an existing path.
    pp = os.pathsep.join(filter(None, [str(worker), os.environ.get("PYTHONPATH")]))
    env = dict(os.environ, PYTHONPATH=pp)   # cwd is the temp folder of the final check
    r = subprocess.run([sys.executable, "-m", "unittest", "test_check_intervals"],
                       cwd=Path.cwd(), env=env, capture_output=True, text=True, timeout=300)
    if r.returncode == 0:
        print("check tests green")
        return 0
    # An import error in the worker file also ends here with 1 (not passed),
    # not as a broken check: the traceback names the worker code, not this file.
    message = (r.stdout.strip() + "\n" + r.stderr.strip()).strip().splitlines()
    print(f"check tests failed: {message[-1] if message else 'no output'}")
    return 1


if __name__ == "__main__":
    sys.exit(main())