"""Tests for the order package."""
import tempfile
import unittest
from pathlib import Path

from order import (orders, catalog, invoice, tiers, tax, summary)


class TestCatalog(unittest.TestCase):
    def test_prices(self):
        self.assertEqual(catalog.price("screw"), 150)
        self.assertEqual(catalog.price("nut"), 95)
        self.assertEqual(catalog.price("sheet"), 2450)

    def test_is_in_catalog(self):
        self.assertTrue(catalog.is_in_catalog("screw"))
        self.assertFalse(catalog.is_in_catalog("gear"))

    def test_article_names_sorted(self):
        self.assertEqual(catalog.article_names(),
                         ["nut", "screw", "sheet"])


class TestTiers(unittest.TestCase):
    def test_small_quantities_without_discount(self):
        self.assertEqual(tiers.discount_percent(0), 0)
        self.assertEqual(tiers.discount_percent(50), 0)
        self.assertEqual(tiers.discount_percent(99), 0)

    def test_quantity_discount(self):
        self.assertEqual(tiers.discount_percent(101), 10)
        self.assertEqual(tiers.discount_percent(600), 25)
        self.assertEqual(tiers.discount_percent(1001), 40)

    def test_discount_cents_rounds_down(self):
        self.assertEqual(tiers.discount_cents(15000, 10), 1500)
        self.assertEqual(tiers.discount_cents(115, 10), 11)
        self.assertEqual(tiers.discount_cents(15000, 0), 0)


class TestTax(unittest.TestCase):
    def test_tax_cents(self):
        self.assertEqual(tax.tax_cents(0), 0)
        self.assertEqual(tax.tax_cents(100), 19)
        self.assertEqual(tax.tax_cents(2450), 465)

    def test_net_from_gross(self):
        self.assertEqual(tax.net_from_gross(0), 0)
        self.assertEqual(tax.net_from_gross(100), 84)
        self.assertEqual(tax.net_from_gross(16065), 13500)


class TestInvoice(unittest.TestCase):
    def test_line_without_discount(self):
        self.assertEqual(invoice.line("screw", 10),
                         {"net": 1500, "discount": 0, "tax": 285,
                          "gross": 1785})

    def test_line_with_discount(self):
        self.assertEqual(invoice.line("screw", 150),
                         {"net": 22500, "discount": 2250, "tax": 3847,
                          "gross": 24097})

    def test_line_nut(self):
        self.assertEqual(invoice.line("nut", 60),
                         {"net": 5700, "discount": 0, "tax": 1083,
                          "gross": 6783})


class TestOrders(unittest.TestCase):
    def test_write_and_read(self):
        items = [{"article": "screw", "quantity": 120},
                 {"article": "nut", "quantity": 60}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "orders.json"
            orders.write_orders(path, items)
            self.assertEqual(orders.read_orders(path), items)

    def test_validate_rejected(self):
        with_negative_quantity = [{"article": "screw", "quantity": -1}]
        with self.assertRaises(ValueError):
            orders.validate(with_negative_quantity)
        unknown_article = [{"article": "gear", "quantity": 1}]
        with self.assertRaises(ValueError):
            orders.validate(unknown_article)

    def test_total_quantity(self):
        items = [{"article": "screw", "quantity": 120},
                 {"article": "nut", "quantity": 600}]
        self.assertEqual(orders.total_quantity(items), 720)

    def test_group_by_article(self):
        items = [{"article": "screw", "quantity": 120},
                 {"article": "nut", "quantity": 600},
                 {"article": "screw", "quantity": 30}]
        self.assertEqual(orders.group_by_article(items),
                         {"screw": 150, "nut": 600})


class TestSummary(unittest.TestCase):
    def test_summarize_sums_per_article(self):
        items = [{"article": "screw", "quantity": 120},
                 {"article": "screw", "quantity": 30},
                 {"article": "nut", "quantity": 600}]
        result = summary.summarize(items)
        self.assertEqual(result["screw"]["quantity"], 150)
        self.assertEqual(result["screw"]["net"], 22500)
        self.assertEqual(result["nut"]["gross"], 50872)

    def test_sort_by_gross(self):
        summarized = {"screw": {"gross": 100}, "nut": {"gross": 200}}
        self.assertEqual(summary.sort_by_gross(summarized),
                         ["nut", "screw"])


class TestTierThresholds(unittest.TestCase):
    """Exactly at the tier thresholds the discount applies (from 100/500/1000
    pieces). These tests fail against the original code."""

    def test_discount_percent_exactly_at_the_thresholds(self):
        self.assertEqual(tiers.discount_percent(100), 10)
        self.assertEqual(tiers.discount_percent(500), 25)
        self.assertEqual(tiers.discount_percent(1000), 40)

    def test_invoice_exactly_at_the_threshold(self):
        self.assertEqual(invoice.line("screw", 100),
                         {"net": 15000, "discount": 1500, "tax": 2565,
                          "gross": 16065})
        self.assertEqual(invoice.line("nut", 500),
                         {"net": 47500, "discount": 11875, "tax": 6768,
                          "gross": 42393})

    def test_summary_with_whole_tier_quantities(self):
        items = [{"article": "screw", "quantity": 100},
                 {"article": "nut", "quantity": 1000}]
        result = summary.summarize(items)
        self.assertEqual(result["screw"],
                         {"quantity": 100, "net": 15000, "discount": 1500,
                          "tax": 2565, "gross": 16065})
        self.assertEqual(result["nut"],
                         {"quantity": 1000, "net": 95000, "discount": 38000,
                          "tax": 10830, "gross": 67830})


if __name__ == "__main__":
    unittest.main()
