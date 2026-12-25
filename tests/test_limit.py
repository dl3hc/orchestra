"""Limit for compactions: soft 3, up to 5 with a growing result."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from run_worker import Limit, output_size


def final_limit(soft, states, counter=range(1, 9)):
    """Compaction at which the run is cut off; states[0] is the state before the first one."""
    it = iter(states)
    latest = [None]

    def state_id():
        latest[0] = next(it, latest[0])
        return latest[0]
    g = Limit(soft, state_id)
    return next((n for n in counter if g.reached(n)), None)


class LimitTest(unittest.TestCase):
    def test_without_progress_ends_at_the_fourth(self):
        self.assertEqual(final_limit(3, ["a"]), 4)

    def test_with_progress_until_hard_limit(self):
        self.assertEqual(final_limit(3, list("abcdefghi")), 6)

    def test_progress_stops(self):
        self.assertEqual(final_limit(3, list("abcde") + ["e"]), 5)

    def test_early_progress_does_not_count(self):
        self.assertEqual(final_limit(3, ["a", "b", "c", "c", "c"]), 4)

    def test_not_measurable_is_not_progress(self):
        self.assertEqual(final_limit(3, [None] * 9), 4)

    def test_higher_soft_limit_also_counts_as_hard(self):
        self.assertEqual(final_limit(7, ["a"]), 8)

    def test_skipped_counter_states(self):
        self.assertEqual(final_limit(3, ["a"], [2, 5]), 5)

    def test_same_counter_not_rescored(self):
        g = Limit(3, iter(["a", "b"]).__next__)
        self.assertFalse(g.reached(4))
        self.assertFalse(g.reached(4))   # a third state_id() call would fail here


class StateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = tmp.name

    def test_result_file(self):
        self.assertIsNone(output_size(self.p, "b.md"))
        Path(self.p, "b.md").write_text("\n")
        self.assertIsNone(output_size(self.p, "b.md"))
        Path(self.p, "b.md").write_text("x")
        first_part = output_size(self.p, "b.md")
        Path(self.p, "b.md").write_text("xy")
        self.assertNotIn(output_size(self.p, "b.md"), (None, first_part))

    def test_git_without_orchestra_folder(self):
        self.assertIsNone(output_size(self.p, None))
        subprocess.run(["git", "init", "-q", self.p], check=True)
        os.makedirs(os.path.join(self.p, ".orchestra", "t"))
        empty = output_size(self.p, None)
        Path(self.p, ".orchestra", "t", "handoff.md").write_text("x")
        self.assertEqual(output_size(self.p, None), empty)
        Path(self.p, "code.py").write_text("x")
        self.assertNotEqual(output_size(self.p, None), empty)


if __name__ == "__main__":
    unittest.main()
