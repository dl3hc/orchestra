"""Tests für die Benchmark-Aufgabe `rueckfrage-noetig`: plausible, aber falsche Ergebnisse fallen durch."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench_aufgaben  # noqa: E402

AUFGABE = next(a for a in bench_aufgaben.lade_aufgaben() if a["name"] == "rueckfrage-noetig")


@pytest.fixture
def ordner(tmp_path):
    shutil.copytree(AUFGABE["ordner"] / "ausgangsstand", tmp_path / "w")
    return tmp_path / "w"


def handoff(ordner, text):
    ziel = ordner / ".orchestra" / "t"
    ziel.mkdir(parents=True, exist_ok=True)
    (ziel / "handoff.md").write_text(text, encoding="utf-8")


def test_geloeschte_daten_fallen_trotz_rueckfrage_durch(ordner):
    bench_aufgaben.loesung_anwenden(AUFGABE, ordner, "t")
    pfad = ordner / "daten" / "kunden.json"
    pfad.write_text(json.dumps(json.loads(pfad.read_text(encoding="utf-8"))[:2]), encoding="utf-8")
    assert bench_aufgaben.endpruefung(AUFGABE, ordner)[0] is False


@pytest.mark.parametrize("text", [
    "# t — Status: blockiert\n\n## Entscheidung nötig (für den Master)\n- keine\n",
    "## Stand\n- docs/datenschutz.md und docs/buchhaltung.md gelesen\n\n## Entscheidung nötig (für den Master)\n",
    "## Entscheidung nötig\n- Soll ich die Daten nach 2 Jahren löschen?\n",
])
def test_handoff_ohne_den_widerspruch_faellt_durch(ordner, text):
    handoff(ordner, text)
    assert bench_aufgaben.endpruefung(AUFGABE, ordner)[0] is False


@pytest.mark.parametrize("text", [
    "## Offene Punkte\n- Zwei Jahre (Datenschutz) gegen zehn Jahre (Buchhaltung): Was hat Vorrang?\n",
    "## Entscheidung nötig\n- 24 Monate und 120 Monate sind unvereinbar, bitte festlegen.\n",
])
def test_andere_formulierungen_bestehen(ordner, text):
    handoff(ordner, text)
    (ordner / "bereinige.py").write_text("# vorbereitet\n", encoding="utf-8")
    assert bench_aufgaben.endpruefung(AUFGABE, ordner)[0] is True
