"""Tests für das Paket kontakt."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from kontakte import auswertung, cli, modell, speicher


def _cli_stdout(main_argv):
    """cli.main aufrufen und (exit_code, Ausgabezeilen) zurückgeben."""
    ausgabe = io.StringIO()
    with contextlib.redirect_stdout(ausgabe):
        code = cli.main(main_argv)
    return code, ausgabe.getvalue().splitlines()


class TestModell(unittest.TestCase):
    def test_kontakt_neu_mit_default_gruppe(self):
        self.assertEqual(modell.kontakt_neu("anna", "123"),
                         {"name": "anna", "telefon": "123", "gruppe": "allgemein"})

    def test_kontakt_neu_mit_gruppe(self):
        kontakt = modell.kontakt_neu("bo", "456", gruppe="familie")
        self.assertEqual(kontakt["gruppe"], "familie")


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

    def test_laden_aeltere_datei_ohne_gruppe(self):
        with tempfile.TemporaryDirectory() as tmp:
            pfad = Path(tmp) / "alt.json"
            pfad.write_text(json.dumps({"kontakte": [{"name": "curt", "telefon": "789"}]}),
                            encoding="utf-8")
            self.assertEqual(speicher.laden(str(pfad)),
                             [{"name": "curt", "telefon": "789", "gruppe": "allgemein"}])


class TestAuswertung(unittest.TestCase):
    def test_anzahl(self):
        kontakte = [modell.kontakt_neu("anna", "1"), modell.kontakt_neu("bo", "2")]
        self.assertEqual(auswertung.anzahl(kontakte), 2)
        self.assertEqual(auswertung.anzahl([]), 0)

    def test_finde(self):
        kontakte = [modell.kontakt_neu("anna", "1"), modell.kontakt_neu("bo", "2")]
        self.assertEqual(auswertung.finde(kontakte, "bo"),
                         {"name": "bo", "telefon": "2", "gruppe": "allgemein"})
        self.assertIsNone(auswertung.finde(kontakte, "cura"))

    def test_gruppen_zaehlen(self):
        kontakte = [modell.kontakt_neu("anna", "1"),
                    modell.kontakt_neu("bo", "2", gruppe="familie"),
                    modell.kontakt_neu("cura", "3", gruppe="arbeit"),
                    modell.kontakt_neu("dido", "4")]
        self.assertEqual(auswertung.gruppen_zaehlen([]), {})
        self.assertEqual(auswertung.gruppen_zaehlen(kontakte),
                         {"allgemein": 2, "familie": 1, "arbeit": 1})


class TestCli(unittest.TestCase):
    def test_hinzufuegen_liste_anzahl(self):
        with tempfile.TemporaryDirectory() as tmp:
            datei = str(Path(tmp) / "kontakte.json")
            self.assertEqual(cli.main(["cli.py", "hinzufuegen", datei, "anna", "123"]), 0)
            self.assertEqual(cli.main(["cli.py", "hinzufuegen", datei, "bo", "456"]), 0)
            code, zeilen = _cli_stdout(["cli.py", "anzahl", datei])
            self.assertEqual(code, 0)
            self.assertEqual(zeilen, ["2"])
            with open(datei, encoding="utf-8") as f:
                daten = json.load(f)
            self.assertEqual(daten["kontakte"],
                             [{"name": "anna", "telefon": "123", "gruppe": "allgemein"},
                              {"name": "bo", "telefon": "456", "gruppe": "allgemein"}])

    def test_hinzufuegen_mit_gruppe_und_gruppen(self):
        with tempfile.TemporaryDirectory() as tmp:
            datei = str(Path(tmp) / "kontakte.json")
            self.assertEqual(cli.main(["cli.py", "hinzufuegen", datei, "anna", "123",
                                       "--gruppe", "arbeit"]), 0)
            self.assertEqual(cli.main(["cli.py", "hinzufuegen", datei, "bo", "456"]), 0)
            self.assertEqual(cli.main(["cli.py", "hinzufuegen", datei, "cura", "789",
                                       "--gruppe", "familie"]), 0)
            with open(datei, encoding="utf-8") as f:
                daten = json.load(f)
            self.assertEqual(daten["kontakte"][0]["gruppe"], "arbeit")
            code, zeilen = _cli_stdout(["cli.py", "gruppen", datei])
            self.assertEqual(code, 0)
            self.assertEqual(zeilen, ["allgemein: 1", "arbeit: 1", "familie: 1"])

    def test_gruppen_auf_alter_datei_ohne_gruppe(self):
        with tempfile.TemporaryDirectory() as tmp:
            datei = Path(tmp) / "alt.json"
            datei.write_text(json.dumps({"kontakte": [{"name": "curt", "telefon": "789"}]}),
                            encoding="utf-8")
            code, zeilen = _cli_stdout(["cli.py", "gruppen", str(datei)])
            self.assertEqual(code, 0)
            self.assertEqual(zeilen, ["allgemein: 1"])

    def test_fehlbenutzung(self):
        self.assertEqual(cli.main(["cli.py"]), 2)
        self.assertEqual(cli.main(["cli.py", "hinzufuegen", "x"]), 2)
        self.assertEqual(cli.main(["cli.py", "quiz", "x"]), 2)


if __name__ == "__main__":
    unittest.main()