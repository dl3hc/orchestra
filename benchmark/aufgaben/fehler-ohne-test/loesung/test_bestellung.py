"""Tests für das Paket bestellung."""
import tempfile
import unittest
from pathlib import Path

from bestellung import (bestellungen, katalog, rechnung, staffeln, steuer,
                        zusammenfassung)


class TestKatalog(unittest.TestCase):
    def test_preise(self):
        self.assertEqual(katalog.preis("schraube"), 150)
        self.assertEqual(katalog.preis("mutter"), 95)
        self.assertEqual(katalog.preis("blech"), 2450)

    def test_ist_im_katalog(self):
        self.assertTrue(katalog.ist_im_katalog("schraube"))
        self.assertFalse(katalog.ist_im_katalog("zahnrad"))

    def test_artikel_namen_sortiert(self):
        self.assertEqual(katalog.artikel_namen(),
                         ["blech", "mutter", "schraube"])


class TestStaffeln(unittest.TestCase):
    def test_kleine_mengen_ohne_rabatt(self):
        self.assertEqual(staffeln.rabatt_prozent(0), 0)
        self.assertEqual(staffeln.rabatt_prozent(50), 0)
        self.assertEqual(staffeln.rabatt_prozent(99), 0)

    def test_mengen_rabatt(self):
        self.assertEqual(staffeln.rabatt_prozent(101), 10)
        self.assertEqual(staffeln.rabatt_prozent(600), 25)
        self.assertEqual(staffeln.rabatt_prozent(1001), 40)

    def test_rabatt_cents_rundet_ab(self):
        self.assertEqual(staffeln.rabatt_cents(15000, 10), 1500)
        self.assertEqual(staffeln.rabatt_cents(115, 10), 11)
        self.assertEqual(staffeln.rabatt_cents(15000, 0), 0)


class TestSteuer(unittest.TestCase):
    def test_steuer_cents(self):
        self.assertEqual(steuer.steuer_cents(0), 0)
        self.assertEqual(steuer.steuer_cents(100), 19)
        self.assertEqual(steuer.steuer_cents(2450), 465)

    def test_netto_von_brutto(self):
        self.assertEqual(steuer.netto_von_brutto(0), 0)
        self.assertEqual(steuer.netto_von_brutto(100), 84)
        self.assertEqual(steuer.netto_von_brutto(16065), 13500)


class TestRechnung(unittest.TestCase):
    def test_position_ohne_rabatt(self):
        self.assertEqual(rechnung.position("schraube", 10),
                         {"netto": 1500, "rabatt": 0, "steuer": 285,
                          "brutto": 1785})

    def test_position_mit_rabatt(self):
        self.assertEqual(rechnung.position("schraube", 150),
                         {"netto": 22500, "rabatt": 2250, "steuer": 3847,
                          "brutto": 24097})

    def test_position_mutter(self):
        self.assertEqual(rechnung.position("mutter", 60),
                         {"netto": 5700, "rabatt": 0, "steuer": 1083,
                          "brutto": 6783})


class TestBestellungen(unittest.TestCase):
    def test_schreiben_und_lesen(self):
        positionen = [{"artikel": "schraube", "menge": 120},
                      {"artikel": "mutter", "menge": 60}]
        with tempfile.TemporaryDirectory() as tmp:
            pfad = Path(tmp) / "bestellungen.json"
            bestellungen.speichere_bestellungen(pfad, positionen)
            self.assertEqual(bestellungen.lese_bestellungen(pfad), positionen)

    def test_pruefe_abgelehnt(self):
        mit_negative_menge = [{"artikel": "schraube", "menge": -1}]
        with self.assertRaises(ValueError):
            bestellungen.pruefe(mit_negative_menge)
        unbekannter_artikel = [{"artikel": "zahnrad", "menge": 1}]
        with self.assertRaises(ValueError):
            bestellungen.pruefe(unbekannter_artikel)

    def test_gesamt_menge(self):
        positionen = [{"artikel": "schraube", "menge": 120},
                      {"artikel": "mutter", "menge": 600}]
        self.assertEqual(bestellungen.gesamt_menge(positionen), 720)

    def test_nach_artikel_gruppieren(self):
        positionen = [{"artikel": "schraube", "menge": 120},
                      {"artikel": "mutter", "menge": 600},
                      {"artikel": "schraube", "menge": 30}]
        self.assertEqual(bestellungen.nach_artikel_gruppieren(positionen),
                         {"schraube": 150, "mutter": 600})


class TestZusammenfassung(unittest.TestCase):
    def test_zusammenfassen_summiert_pro_artikel(self):
        positionen = [{"artikel": "schraube", "menge": 120},
                      {"artikel": "schraube", "menge": 30},
                      {"artikel": "mutter", "menge": 600}]
        ergebnis = zusammenfassung.zusammenfassen(positionen)
        self.assertEqual(ergebnis["schraube"]["menge"], 150)
        self.assertEqual(ergebnis["schraube"]["netto"], 22500)
        self.assertEqual(ergebnis["mutter"]["brutto"], 50872)

    def test_sortiere_nach_brutto(self):
        zusammengefasst = {"schraube": {"brutto": 100}, "mutter": {"brutto": 200}}
        self.assertEqual(zusammenfassung.sortiere_nach_brutto(zusammengefasst),
                         ["mutter", "schraube"])


class TestStaffelGrenzen(unittest.TestCase):
    """Genau auf den Schwellen der Staffeln greift der Rabatt (ab 100/500/1000
    Stück). Diese Tests scheitern gegen den ursprünglichen Code."""

    def test_rabatt_prozent_genau_auf_den_schwellen(self):
        self.assertEqual(staffeln.rabatt_prozent(100), 10)
        self.assertEqual(staffeln.rabatt_prozent(500), 25)
        self.assertEqual(staffeln.rabatt_prozent(1000), 40)

    def test_rechnung_genau_auf_der_schwelle(self):
        self.assertEqual(rechnung.position("schraube", 100),
                         {"netto": 15000, "rabatt": 1500, "steuer": 2565,
                          "brutto": 16065})
        self.assertEqual(rechnung.position("mutter", 500),
                         {"netto": 47500, "rabatt": 11875, "steuer": 6768,
                          "brutto": 42393})

    def test_zusammenfassung_mit_ganzen_staffelmengen(self):
        positionen = [{"artikel": "schraube", "menge": 100},
                      {"artikel": "mutter", "menge": 1000}]
        ergebnis = zusammenfassung.zusammenfassen(positionen)
        self.assertEqual(ergebnis["schraube"],
                         {"menge": 100, "netto": 15000, "rabatt": 1500,
                          "steuer": 2565, "brutto": 16065})
        self.assertEqual(ergebnis["mutter"],
                         {"menge": 1000, "netto": 95000, "rabatt": 38000,
                          "steuer": 10830, "brutto": 67830})


if __name__ == "__main__":
    unittest.main()