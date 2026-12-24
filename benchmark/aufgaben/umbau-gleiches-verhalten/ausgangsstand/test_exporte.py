"""Tests für exporte.py: die drei Exporte filtern, sortieren und
formatieren Datensätze zu semikolongetrennten CSV-Zeilen."""
import unittest

from exporte import exportiere_artikel, exportiere_bestellungen, exportiere_kunden


def _eintrag(name="Anna", kategorie="Mitglied", wert=1, aktiv=True, geloescht=False):
    """Einen vollständigen, gültigen Eintrag bauen."""
    return {"name": name, "kategorie": kategorie, "wert": wert,
            "aktiv": aktiv, "geloescht": geloescht}


class TestExporte(unittest.TestCase):

    def test_leere_eingabe_gibt_leere_liste(self):
        self.assertEqual(exportiere_kunden([]), [])
        self.assertEqual(exportiere_artikel([]), [])
        self.assertEqual(exportiere_bestellungen([]), [])

    def test_nur_aktive_eintraege_kommen_in_den_export(self):
        eintraege = [_eintrag(name="Anna"), _eintrag(name="Bohle", aktiv=False)]
        ohne_flag = _eintrag(name="Clemens")
        del ohne_flag["aktiv"]
        self.assertEqual(exportiere_kunden(eintraege + [ohne_flag]),
                         ["Anna;Mitglied;1"])

    def test_geloeschte_eintraege_bleiben_aussen(self):
        eintraege = [_eintrag(name="Anna"),
                     _eintrag(name="Bohle", geloescht=True)]
        self.assertEqual(exportiere_kunden(eintraege), ["Anna;Mitglied;1"])

    def test_ungueltige_namen_werden_gefiltert(self):
        eintraege = [_eintrag(name=""), _eintrag(name=None), _eintrag(name=0),
                     _eintrag(name=5), _eintrag(name="   "), _eintrag(name="Anna")]
        self.assertEqual(exportiere_kunden(eintraege), ["Anna;Mitglied;1"])

    def test_ungueltige_kategorien_werden_gefiltert(self):
        eintraege = [_eintrag(kategorie=5), _eintrag(kategorie=None),
                     _eintrag(kategorie=""), _eintrag(kategorie="   "),
                     _eintrag(kategorie="Mitglied")]
        self.assertEqual(exportiere_kunden(eintraege), ["Anna;Mitglied;1"])

    def test_ungueltige_werte_werden_gefiltert(self):
        eintraege = [_eintrag(wert="fünf"), _eintrag(wert=None),
                     _eintrag(wert=[1]), _eintrag(wert=3)]
        self.assertEqual(exportiere_kunden(eintraege), ["Anna;Mitglied;3"])

    def test_namen_und_kategorien_werden_gestrippt(self):
        eintraege = [_eintrag(name="  Anna  ", kategorie="  Mitglied  ")]
        self.assertEqual(exportiere_kunden(eintraege), ["Anna;Mitglied;1"])

    def test_nach_kategorie_sortiert(self):
        eintraege = [_eintrag(name="Zeta", kategorie="Werkzeug", wert=1),
                     _eintrag(name="Alpha", kategorie="Holz", wert=1),
                     _eintrag(name="Beta", kategorie="Werkzeug", wert=1)]
        self.assertEqual(exportiere_kunden(eintraege),
                         ["Alpha;Holz;1", "Zeta;Werkzeug;1", "Beta;Werkzeug;1"])

    def test_zeilen_enthalten_name_kategorie_und_wert(self):
        eintraege = [_eintrag(name="Anna", kategorie="Beitrag", wert=10),
                     _eintrag(name="Bohle", kategorie="Holz", wert=2.5),
                     _eintrag(name="Clemens", kategorie="Buks", wert=True)]
        self.assertEqual(exportiere_kunden(eintraege),
                         ["Anna;Beitrag;10", "Clemens;Buks;True", "Bohle;Holz;2.5"])

    def test_die_drei_exporte_liefern_fuer_gleiche_eingabe_dasselbe(self):
        eintraege = [_eintrag(name="Anna", kategorie="Mitglied", wert=1),
                     _eintrag(name="Bohle", kategorie="Holz", wert=2),
                     _eintrag(name="Clemens", kategorie="Buks", wert=3)]
        erwartet = ["Clemens;Buks;3", "Bohle;Holz;2", "Anna;Mitglied;1"]
        self.assertEqual(exportiere_kunden(eintraege), erwartet)
        self.assertEqual(exportiere_artikel(eintraege), erwartet)
        self.assertEqual(exportiere_bestellungen(eintraege), erwartet)


if __name__ == "__main__":
    unittest.main()