"""Tests for exports.py: the three exports filter, sort and
format records into semicolon-separated CSV lines."""
import unittest

from exports import export_articles, export_orders, export_customers


def _entry(name="Anna", category="Member", value=1, active=True, deleted=False):
    """Build one complete, valid entry."""
    return {"name": name, "category": category, "value": value,
            "active": active, "deleted": deleted}


class TestExports(unittest.TestCase):

    def test_empty_input_gives_empty_list(self):
        self.assertEqual(export_customers([]), [])
        self.assertEqual(export_articles([]), [])
        self.assertEqual(export_orders([]), [])

    def test_only_active_entries_come_into_the_export(self):
        entries = [_entry(name="Anna"), _entry(name="Plank", active=False)]
        without_flag = _entry(name="Clemens")
        del without_flag["active"]
        self.assertEqual(export_customers(entries + [without_flag]),
                         ["Anna;Member;1"])

    def test_deleted_entries_stay_out(self):
        entries = [_entry(name="Anna"),
                     _entry(name="Plank", deleted=True)]
        self.assertEqual(export_customers(entries), ["Anna;Member;1"])

    def test_invalid_names_are_filtered(self):
        entries = [_entry(name=""), _entry(name=None), _entry(name=0),
                     _entry(name=5), _entry(name="   "), _entry(name="Anna")]
        self.assertEqual(export_customers(entries), ["Anna;Member;1"])

    def test_invalid_categories_are_filtered(self):
        entries = [_entry(category=5), _entry(category=None),
                     _entry(category=""), _entry(category="   "),
                     _entry(category="Member")]
        self.assertEqual(export_customers(entries), ["Anna;Member;1"])

    def test_invalid_values_are_filtered(self):
        entries = [_entry(value="five"), _entry(value=None),
                     _entry(value=[1]), _entry(value=3)]
        self.assertEqual(export_customers(entries), ["Anna;Member;3"])

    def test_names_and_categories_are_stripped(self):
        entries = [_entry(name="  Anna  ", category="  Member  ")]
        self.assertEqual(export_customers(entries), ["Anna;Member;1"])

    def test_sorted_by_category(self):
        entries = [_entry(name="Zeta", category="Tools", value=1),
                     _entry(name="Alpha", category="Wood", value=1),
                     _entry(name="Beta", category="Tools", value=1)]
        self.assertEqual(export_customers(entries),
                         ["Zeta;Tools;1", "Beta;Tools;1", "Alpha;Wood;1"])

    def test_lines_contain_name_category_and_value(self):
        entries = [_entry(name="Anna", category="Fee", value=10),
                     _entry(name="Plank", category="Wood", value=2.5),
                     _entry(name="Clemens", category="Bookcase", value=True)]
        self.assertEqual(export_customers(entries),
                         ["Clemens;Bookcase;True", "Anna;Fee;10", "Plank;Wood;2.5"])

    def test_the_three_exports_deliver_the_same_for_equal_input(self):
        entries = [_entry(name="Anna", category="Member", value=1),
                     _entry(name="Plank", category="Wood", value=2),
                     _entry(name="Clemens", category="Bookcase", value=3)]
        expected = ["Clemens;Bookcase;3", "Anna;Member;1", "Plank;Wood;2"]
        self.assertEqual(export_customers(entries), expected)
        self.assertEqual(export_articles(entries), expected)
        self.assertEqual(export_orders(entries), expected)


if __name__ == "__main__":
    unittest.main()
