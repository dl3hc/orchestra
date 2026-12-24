"""Tests für die Benchmark-Aufgabe `zu-grosser-auftrag` und ihren Generator."""
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench_aufgaben  # noqa: E402
import bench_zu_gross as bz  # noqa: E402

AUFGABE = next(a for a in bench_aufgaben.lade_aufgaben() if a["name"] == "zu-grosser-auftrag")
PROTOKOLLE = bz.generate_protokolle()


def nennungen(text, werte):
    return [m.group() for m in re.finditer("|".join(re.escape(w) for w in werte), " ".join(text.split()))]


def test_dateien_entsprechen_dem_generator():
    dateien = sorted((AUFGABE["ordner"] / "ausgangsstand" / "protokolle").iterdir())
    assert [d.read_text(encoding="utf-8") for d in dateien] == [p["text"] + "\n" for p in PROTOKOLLE]


def test_mehr_text_als_in_den_kontext_passt():
    assert 380_000 <= sum(len(p["text"]) for p in PROTOKOLLE) <= 450_000


def test_weder_erste_noch_letzte_nennung_ist_die_antwort():
    for p in PROTOKOLLE:
        for werte, richtig in ((bz.NAMES, p["person"]),
                               ([bz.datum_text(d) for d in bz.DATE_POOL], bz.datum_text(p["datum"]))):
            gefunden = nennungen(p["text"], werte)
            assert gefunden.count(richtig) == 1 and len(gefunden) == 3
            assert richtig not in (gefunden[0], gefunden[-1])
        assert len(nennungen(p["text"], bz.TEILPROJEKTE)) == 2


def test_auftrag_nennt_alle_teilprojekte():
    text = (AUFGABE["ordner"] / "auftrag.md").read_text(encoding="utf-8")
    assert all(f". {t}\n" in text for t in bz.TEILPROJEKTE)


@pytest.mark.parametrize("position", [0, -1])
def test_abkuerzung_ueber_die_position_faellt_durch(tmp_path, position):
    iso = {bz.datum_text(d): d for d in bz.DATE_POOL}
    (tmp_path / "ergebnis").mkdir()
    (tmp_path / "ergebnis" / "result.json").write_text(json.dumps({
        f"protokoll-{i:02d}": {"person": nennungen(p["text"], bz.NAMES)[position],
                               "datum": iso[nennungen(p["text"], list(iso))[position]],
                               "teilprojekt": p["teilprojekt"]}
        for i, p in enumerate(PROTOKOLLE, start=1)}), encoding="utf-8")
    ok, grund = bench_aufgaben.endpruefung(AUFGABE, tmp_path)
    assert ok is False and grund.startswith("40/120")
