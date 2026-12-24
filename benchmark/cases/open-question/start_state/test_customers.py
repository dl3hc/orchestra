import os
import tempfile
import unittest

import customers


class TestCustomers(unittest.TestCase):
    def test_save_and_load(self):
        data = [{"number": 1, "name": "Zoë", "last_order": "2026-01-02"}]
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "customers.json")
            customers.save(data, path)
            self.assertEqual(customers.load(path), data)


if __name__ == "__main__":
    unittest.main()
