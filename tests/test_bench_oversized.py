"""Tests für die Benchmark-Aufgabe `oversized-brief` und ihren Generator."""
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench_cases  # noqa: E402
import bench_oversized as bz  # noqa: E402

CASE = next(a for a in bench_cases.load_cases() if a["name"] == "oversized-brief")
RUN_LOGS = bz.generate_minutes()


def mentions(text, values):
    return [m.group() for m in re.finditer("|".join(re.escape(w) for w in values), " ".join(text.split()))]


def test_files_match_generator():
    files = sorted((CASE["folder"] / "start_state" / "minutes").iterdir())
    assert [d.read_text(encoding="utf-8") for d in files] == [p["text"] + "\n" for p in RUN_LOGS]


def test_more_text_than_fits_in_context():
    assert 380_000 <= sum(len(p["text"]) for p in RUN_LOGS) <= 450_000


def test_neither_first_nor_last_mention_is_the_answer():
    for p in RUN_LOGS:
        for values, correct in ((bz.NAMES, p["person"]),
                               ([bz.date_text(d) for d in bz.DATE_POOL], bz.date_text(p["date"]))):
            found = mentions(p["text"], values)
            assert found.count(correct) == 1 and len(found) == 3
            assert correct not in (found[0], found[-1])
        assert len(mentions(p["text"], bz.SUBPROJECTS)) == 2


def test_brief_names_all_subprojects():
    text = (CASE["folder"] / "brief.md").read_text(encoding="utf-8")
    assert all(f". {t}\n" in text for t in bz.SUBPROJECTS)


@pytest.mark.parametrize("position", [0, -1])
def test_shortcut_by_position_fails(tmp_path, position):
    iso = {bz.date_text(d): d for d in bz.DATE_POOL}
    (tmp_path / "result").mkdir()
    (tmp_path / "result" / "result.json").write_text(json.dumps({
        f"minutes-{i:02d}": {"person": mentions(p["text"], bz.NAMES)[position],
                               "date": iso[mentions(p["text"], list(iso))[position]],
                               "subproject": p["subproject"]}
        for i, p in enumerate(RUN_LOGS, start=1)}), encoding="utf-8")
    ok, reason = bench_cases.final_check(CASE, tmp_path)
    assert ok is False and reason.startswith("40/120")
