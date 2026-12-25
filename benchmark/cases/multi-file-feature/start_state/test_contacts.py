"""Tests for the contacts package."""
import json
import tempfile
import unittest
from pathlib import Path

from contacts import analysis, cli, model, storage


class TestModel(unittest.TestCase):
    def test_new_contact(self):
        self.assertEqual(model.new_contact("anna", "123"),
                         {"name": "anna", "phone": "123"})


class TestStorage(unittest.TestCase):
    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "contacts.json")
            contacts = [model.new_contact("anna", "123")]
            storage.save(path, contacts)
            self.assertEqual(storage.load(path), contacts)

    def test_load_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(storage.load(str(Path(tmp) / "no.json")), [])


class TestAnalysis(unittest.TestCase):
    def test_count(self):
        contacts = [model.new_contact("anna", "1"), model.new_contact("bo", "2")]
        self.assertEqual(analysis.count(contacts), 2)
        self.assertEqual(analysis.count([]), 0)

    def test_find(self):
        contacts = [model.new_contact("anna", "1"), model.new_contact("bo", "2")]
        self.assertEqual(analysis.find(contacts, "bo"),
                         {"name": "bo", "phone": "2"})
        self.assertIsNone(analysis.find(contacts, "cura"))


class TestCli(unittest.TestCase):
    def test_add_list_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = str(Path(tmp) / "contacts.json")
            self.assertEqual(cli.main(["cli.py", "add", file, "anna", "123"]), 0)
            self.assertEqual(cli.main(["cli.py", "add", file, "bo", "456"]), 0)
            self.assertEqual(cli.main(["cli.py", "count", file]), 0)
            with open(file, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["contacts"],
                             [{"name": "anna", "phone": "123"},
                              {"name": "bo", "phone": "456"}])

    def test_misuse(self):
        self.assertEqual(cli.main(["cli.py"]), 2)
        self.assertEqual(cli.main(["cli.py", "add", "x"]), 2)
        self.assertEqual(cli.main(["cli.py", "quiz", "x"]), 2)


if __name__ == "__main__":
    unittest.main()