"""Grenze für Komprimierungen: weich 3, mit wachsendem Ergebnis bis 5."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from run_worker import Grenze, ergebnis_stand


def ende(weich, staende, zaehler=range(1, 9)):
    """Komprimierung, bei der abgebrochen wird; staende[0] ist der Stand vor der ersten."""
    it = iter(staende)
    letzter = [None]

    def stand():
        letzter[0] = next(it, letzter[0])
        return letzter[0]
    g = Grenze(weich, stand)
    return next((n for n in zaehler if g.erreicht(n)), None)


class GrenzeTest(unittest.TestCase):
    def test_ohne_fortschritt_endet_bei_der_vierten(self):
        self.assertEqual(ende(3, ["a"]), 4)

    def test_mit_fortschritt_bis_zur_harten_grenze(self):
        self.assertEqual(ende(3, list("abcdefghi")), 6)

    def test_fortschritt_hoert_auf(self):
        self.assertEqual(ende(3, list("abcde") + ["e"]), 5)

    def test_frueher_fortschritt_zaehlt_nicht(self):
        self.assertEqual(ende(3, ["a", "b", "c", "c", "c"]), 4)

    def test_nicht_messbar_ist_kein_fortschritt(self):
        self.assertEqual(ende(3, [None] * 9), 4)

    def test_hoehere_weiche_grenze_gilt_auch_als_harte(self):
        self.assertEqual(ende(7, ["a"]), 8)

    def test_uebersprungene_zaehlerstaende(self):
        self.assertEqual(ende(3, ["a"], [2, 5]), 5)

    def test_gleicher_zaehler_wird_nicht_neu_bewertet(self):
        g = Grenze(3, iter(["a", "b"]).__next__)
        self.assertFalse(g.erreicht(4))
        self.assertFalse(g.erreicht(4))   # ein dritter stand()-Aufruf würde hier scheitern


class StandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = tmp.name

    def test_ergebnisdatei(self):
        self.assertIsNone(ergebnis_stand(self.p, "b.md"))
        Path(self.p, "b.md").write_text("\n")
        self.assertIsNone(ergebnis_stand(self.p, "b.md"))
        Path(self.p, "b.md").write_text("x")
        eins = ergebnis_stand(self.p, "b.md")
        Path(self.p, "b.md").write_text("xy")
        self.assertNotIn(ergebnis_stand(self.p, "b.md"), (None, eins))

    def test_git_ohne_orchestra_ordner(self):
        self.assertIsNone(ergebnis_stand(self.p, None))
        subprocess.run(["git", "init", "-q", self.p], check=True)
        os.makedirs(os.path.join(self.p, ".orchestra", "t"))
        leer = ergebnis_stand(self.p, None)
        Path(self.p, ".orchestra", "t", "handoff.md").write_text("x")
        self.assertEqual(ergebnis_stand(self.p, None), leer)
        Path(self.p, "code.py").write_text("x")
        self.assertNotEqual(ergebnis_stand(self.p, None), leer)


if __name__ == "__main__":
    unittest.main()
