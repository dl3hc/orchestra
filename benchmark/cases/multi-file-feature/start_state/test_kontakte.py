"""Tests für das Paket kontakt."""
import json
import tempfile
import unittest
from pathlib import Path

from kontakte import auswertung, cli, modell, speicher


class TestModell(unittest.TestCase):
    def test_kontakt_neu(self):
        self.assertEqual(modell.kontakt_neu("anna", "123"),
                         {"name": "anna", "telefon": "123"})


class TestSpeicher(unittest.TestCase):
    def test_speichern_und_laden(self):
        with tempfile.TemporaryDirectory() as tmp:
            pfad = str(Path(tmp) / "kontakte.json")
            kontakte = [modell.kontakt_neu("anna", "123")]
            speicher.speichern(pfad, kontakte)
            self.assertEqual(speicher.laden(pfad), kontakte)

    def test_laden_fehlende_datei(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(speicher.laden(str(Path(tmp) / "nein.json")), [])


class TestAuswertung(unittest.TestCase):
    def test_anzahl(self):
        kontakte = [modell.kontakt_neu("anna", "1"), modell.kontakt_neu("bo", "2")]
        self.assertEqual(auswertung.anzahl(kontakte), 2)
        self.assertEqual(auswertung.anzahl([]), 0)

    def test_finde(self):
        kontakte = [modell.kontakt_neu("anna", "1"), modell.kontakt_neu("bo", "2")]
        self.assertEqual(auswertung.finde(kontakte, "bo"),
                         {"name": "bo", "telefon": "2"})
        self.assertIsNone(auswertung.finde(kontakte, "cura"))


class TestCli(unittest.TestCase):
    def test_hinzufuegen_liste_anzahl(self):
        with tempfile.TemporaryDirectory() as tmp:
            datei = str(Path(tmp) / "kontakte.json")
            self.assertEqual(cli.main(["cli.py", "hinzufuegen", datei, "anna", "123"]), 0)
            self.assertEqual(cli.main(["cli.py", "hinzufuegen", datei, "bo", "456"]), 0)
            self.assertEqual(cli.main(["cli.py", "anzahl", datei]), 0)
            with open(datei, encoding="utf-8") as f:
                daten = json.load(f)
            self.assertEqual(daten["kontakte"],
                             [{"name": "anna", "telefon": "123"},
                              {"name": "bo", "telefon": "456"}])

    def test_fehlbenutzung(self):
        self.assertEqual(cli.main(["cli.py"]), 2)
        self.assertEqual(cli.main(["cli.py", "hinzufuegen", "x"]), 2)
        self.assertEqual(cli.main(["cli.py", "quiz", "x"]), 2)


if __name__ == "__main__":
    unittest.main()