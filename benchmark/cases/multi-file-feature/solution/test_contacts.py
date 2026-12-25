"""Tests for the contacts package."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from contacts import analysis, cli, model, storage


def _cli_stdout(main_argv):
    """Call cli.main and return (exit_code, output lines)."""
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli.main(main_argv)
    return code, output.getvalue().splitlines()


class TestModel(unittest.TestCase):
    def test_new_contact_with_default_group(self):
        self.assertEqual(model.new_contact("anna", "123"),
                         {"name": "anna", "phone": "123", "group": "general"})

    def test_new_contact_with_group(self):
        contact = model.new_contact("bo", "456", group="family")
        self.assertEqual(contact["group"], "family")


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

    def test_load_older_file_without_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.json"
            path.write_text(json.dumps({"contacts": [{"name": "curt", "phone": "789"}]}),
                            encoding="utf-8")
            self.assertEqual(storage.load(str(path)),
                             [{"name": "curt", "phone": "789", "group": "general"}])


class TestAnalysis(unittest.TestCase):
    def test_count(self):
        contacts = [model.new_contact("anna", "1"), model.new_contact("bo", "2")]
        self.assertEqual(analysis.count(contacts), 2)
        self.assertEqual(analysis.count([]), 0)

    def test_find(self):
        contacts = [model.new_contact("anna", "1"), model.new_contact("bo", "2")]
        self.assertEqual(analysis.find(contacts, "bo"),
                         {"name": "bo", "phone": "2", "group": "general"})
        self.assertIsNone(analysis.find(contacts, "cura"))

    def test_count_by_group(self):
        contacts = [model.new_contact("anna", "1"),
                    model.new_contact("bo", "2", group="family"),
                    model.new_contact("cura", "3", group="work"),
                    model.new_contact("dido", "4")]
        self.assertEqual(analysis.count_by_group([]), {})
        self.assertEqual(analysis.count_by_group(contacts),
                         {"general": 2, "family": 1, "work": 1})


class TestCli(unittest.TestCase):
    def test_add_list_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = str(Path(tmp) / "contacts.json")
            self.assertEqual(cli.main(["cli.py", "add", file, "anna", "123"]), 0)
            self.assertEqual(cli.main(["cli.py", "add", file, "bo", "456"]), 0)
            code, lines = _cli_stdout(["cli.py", "count", file])
            self.assertEqual(code, 0)
            self.assertEqual(lines, ["2"])
            with open(file, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["contacts"],
                             [{"name": "anna", "phone": "123", "group": "general"},
                              {"name": "bo", "phone": "456", "group": "general"}])

    def test_add_with_group_and_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = str(Path(tmp) / "contacts.json")
            self.assertEqual(cli.main(["cli.py", "add", file, "anna", "123",
                                       "--group", "work"]), 0)
            self.assertEqual(cli.main(["cli.py", "add", file, "bo", "456"]), 0)
            self.assertEqual(cli.main(["cli.py", "add", file, "cura", "789",
                                       "--group", "family"]), 0)
            with open(file, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["contacts"][0]["group"], "work")
            code, lines = _cli_stdout(["cli.py", "groups", file])
            self.assertEqual(code, 0)
            self.assertEqual(lines, ["family: 1", "general: 1", "work: 1"])

    def test_groups_on_older_file_without_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "old.json"
            file.write_text(json.dumps({"contacts": [{"name": "curt", "phone": "789"}]}),
                            encoding="utf-8")
            code, lines = _cli_stdout(["cli.py", "groups", str(file)])
            self.assertEqual(code, 0)
            self.assertEqual(lines, ["general: 1"])

    def test_misuse(self):
        self.assertEqual(cli.main(["cli.py"]), 2)
        self.assertEqual(cli.main(["cli.py", "add", "x"]), 2)
        self.assertEqual(cli.main(["cli.py", "quiz", "x"]), 2)


if __name__ == "__main__":
    unittest.main()