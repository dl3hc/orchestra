"""Tests for the report generator of the benchmark."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench_reports  # noqa: E402


def test_reports_length_and_determinism():
    report_list = bench_reports.generate_reports()
    assert len(report_list) == 30
    assert all(9000 <= len(b["text"]) <= 11000 for b in report_list)
    assert bench_reports.generate_reports() == report_list


def test_every_report_has_three_facts_and_distractors():
    for b in bench_reports.generate_reports():
        t = b["text"]
        # Real facts appear verbatim in the text.
        assert b["person"] in t
        assert b["code"] in t
        assert b["measure"] in t
        # Decoys: a different person, a different (fixed) code, a discarded measure.
        assert b["decoy_person"] != b["person"]
        assert b["decoy_code"] != b["code"]
        assert b["decoy_measure"] != b["measure"]
        assert b["decoy_person"] in t
        assert b["decoy_code"] in t
        assert b["decoy_measure"] in t
        # The old code explicitly appears as fixed in one phrasing.
        # (asserted word stays German: the generated reports are German, bench_reports.py is out of scope)
        assert any(b["decoy_code"] in s and "behoben" in s
                   for s in t.split(". ") + t.split("\n\n"))


def test_facts_are_phrased_freely_at_least_five_times():
    """Person fact: 30 reports, at least 5 different sentence phrasings."""
    phrasings = set()
    for b in bench_reports.generate_reports():
        matches = [s.strip() for s in b["text"].replace("\n", " ").split(".")
                   if b["person"] in s]
        assert matches, "person missing from the report"
        for s in matches:
            phrasings.add(s.replace(b["person"], "<NAME>").strip())
    assert len(phrasings) >= 5
