import os
import tempfile
import unittest

import kunden


class TestKunden(unittest.TestCase):
    def test_speichern_und_laden(self):
        daten = [{"nummer": 1, "name": "Müller", "letzte_bestellung": "2026-01-02"}]
        with tempfile.TemporaryDirectory() as ordner:
            pfad = os.path.join(ordner, "kunden.json")
            kunden.speichern(daten, pfad)
            self.assertEqual(kunden.laden(pfad), daten)


if __name__ == "__main__":
    unittest.main()
