"""Tests for the benchmark case `open-question`: plausible but wrong results fail."""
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
    path = folder / "data" / "customers.json"
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8"))[:2]), encoding="utf-8")
    assert bench_cases.final_check(CASE, folder)[0] is False


@pytest.mark.parametrize("text", [
    "# t — Status: blocked\n\n## Decision needed (for the master)\n- none\n",
    "## State\n- docs/privacy.md and docs/accounting.md read\n\n## Decision needed (for the master)\n",
    "## Decision needed\n- Should I delete the data after 2 years?\n",
])
def test_handoff_without_the_contradiction_fails(folder, text):
    handoff(folder, text)
    assert bench_cases.final_check(CASE, folder)[0] is False


@pytest.mark.parametrize("text", [
    "## Open points\n- Two years (privacy) against ten years (accounting): what takes precedence?\n",
    "## Decision needed\n- 24 months and 120 months are incompatible, please choose.\n",
])
def test_other_phrasings_pass(folder, text):
    handoff(folder, text)
    (folder / "cleanup.py").write_text("# prepared\n", encoding="utf-8")
    assert bench_cases.final_check(CASE, folder)[0] is True
