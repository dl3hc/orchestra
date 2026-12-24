"""Tests for the report generator of the benchmark."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench_reports  # noqa: E402


def test_berichte_laenge_und_determinismus():
    berichte = bench_reports.generate_berichte()
    assert len(berichte) == 30
    assert all(9000 <= len(b["text"]) <= 11000 for b in berichte)
    assert bench_reports.generate_berichte() == berichte


def test_jeder_bericht_hat_drei_fakten_und_ablenker():
    for b in bench_reports.generate_berichte():
        t = b["text"]
        # Echte Fakten sind wörtlich im Text.
        assert b["person"] in t
        assert b["code"] in t
        assert b["massnahme"] in t
        # Ablenker: andere Person, anderer (behobener) Code, verworfene Maßnahme.
        assert b["decoy_person"] != b["person"]
        assert b["decoy_code"] != b["code"]
        assert b["decoy_massnahme"] != b["massnahme"]
        assert b["decoy_person"] in t
        assert b["decoy_code"] in t
        assert b["decoy_massnahme"] in t
        # Der alte Code steht ausdrücklich als behoben in einer Formulierung.
        assert any(b["decoy_code"] in s and "behoben" in s
                   for s in t.split(". ") + t.split("\n\n"))


def test_fakten_sind_mindestens_fünf_mal_frei_formuliert():
    """Personen-Fakt: 30 Berichte, mindestens 5 verschiedene Satzformulierungen."""
    formen = set()
    for b in bench_reports.generate_berichte():
        treffer = [s.strip() for s in b["text"].replace("\n", " ").split(".")
                   if b["person"] in s]
        assert treffer, "Person fehlt im Bericht"
        for s in treffer:
            formen.add(s.replace(b["person"], "<NAME>").strip())
    assert len(formen) >= 5
