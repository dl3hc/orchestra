"""Tests für intervals.py (Lösung der Aufgabe intervalle, mindestens 6 Tests)."""
import unittest

from intervals import merge, total_length


class TestMerge(unittest.TestCase):
    def test_leer(self):
        self.assertEqual(merge([]), [])

    def test_sortiert(self):
        self.assertEqual(merge([(5, 7), (1, 3)]), [(1, 3), (5, 7)])

    def test_ueberlappende_zusammengefasst(self):
        self.assertEqual(merge([(1, 5), (3, 8)]), [(1, 8)])

    def test_beruehrende_zusammengefasst(self):
        self.assertEqual(merge([(1, 3), (3, 5)]), [(1, 5)])

    def test_eingabe_wird_nicht_veraendert(self):
        inp = [(2, 4), (1, 3), (9, 9)]
        merged = merge(inp)
        self.assertEqual(inp, [(2, 4), (1, 3), (9, 9)])
        self.assertEqual(merged, [(1, 4), (9, 9)])

    def test_start_gt_end_lost_valueerror(self):
        with self.assertRaises(ValueError):
            merge([(3, 1)])

    def test_mehrfach_ueberlappende(self):
        self.assertEqual(merge([(1, 4), (2, 3), (3, 9)]), [(1, 9)])


class TestTotalLength(unittest.TestCase):
    def test_leer(self):
        self.assertEqual(total_length([]), 0)

    def test_zaehlt_nicht_doppelt(self):
        self.assertEqual(total_length([(1, 3), (2, 8)]), 7)

    def test_null_lange(self):
        self.assertEqual(total_length([(1, 2), (5, 5)]), 1)


if __name__ == "__main__":
    unittest.main()