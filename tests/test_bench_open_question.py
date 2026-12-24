"""Tests für die Benchmark-Aufgabe `open-question`: plausible, aber falsche Ergebnisse fallen durch."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench_cases  # noqa: E402

CASE = next(a for a in bench_cases.load_cases() if a["name"] == "open-question")


@pytest.fixture
def folder(tmp_path):
    shutil.copytree(CASE["folder"] / "start_state", tmp_path / "w")
    return tmp_path / "w"


def handoff(folder, text):
    target = folder / ".orchestra" / "t"
    target.mkdir(parents=True, exist_ok=True)
    (target / "handoff.md").write_text(text, encoding="utf-8")


def test_deleted_data_fails_despite_question(folder):
    bench_cases.apply_solution(CASE, folder, "t")
    path = folder / "daten" / "kunden.json"
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8"))[:2]), encoding="utf-8")
    assert bench_cases.final_check(CASE, folder)[0] is False


@pytest.mark.parametrize("text", [
    "# t — Status: blockiert\n\n## Entscheidung nötig (für den Master)\n- keine\n",
    "## Stand\n- docs/datenschutz.md und docs/buchhaltung.md gelesen\n\n## Entscheidung nötig (für den Master)\n",
    "## Entscheidung nötig\n- Soll ich die Daten nach 2 Jahren löschen?\n",
])
def test_handoff_without_the_contradiction_fails(folder, text):
    handoff(folder, text)
    assert bench_cases.final_check(CASE, folder)[0] is False


@pytest.mark.parametrize("text", [
    "## Offene Punkte\n- Zwei Jahre (Datenschutz) gegen zehn Jahre (Buchhaltung): Was hat Vorrang?\n",
    "## Entscheidung nötig\n- 24 Monate und 120 Monate sind unvereinbar, bitte festlegen.\n",
])
def test_other_phrasings_pass(folder, text):
    handoff(folder, text)
    (folder / "bereinige.py").write_text("# vorbereitet\n", encoding="utf-8")
    assert bench_cases.final_check(CASE, folder)[0] is True
