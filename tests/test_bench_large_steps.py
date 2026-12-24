"""Tests for the benchmark task `large-steps` and its generator."""
import json
import re
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench_aufgaben  # noqa: E402
import bench_large_steps as gen  # noqa: E402

TASK = next(a for a in bench_aufgaben.lade_aufgaben() if a["name"] == "large-steps")
START = TASK["ordner"] / "ausgangsstand"


def check(folder):
    return bench_aufgaben.endpruefung(TASK, folder)


@pytest.fixture
def folder(tmp_path):
    shutil.copytree(START, tmp_path / "w")
    return tmp_path / "w"


def write_result(folder, result):
    (folder / "results").mkdir(exist_ok=True)
    (folder / "results" / "result.json").write_text(json.dumps(result), encoding="utf-8")


def test_committed_files_match_the_generator(tmp_path):
    gen.write_task(tmp_path)
    for new in (p for p in tmp_path.rglob("*") if p.is_file()):
        assert (TASK["ordner"] / new.relative_to(tmp_path)).read_bytes() == new.read_bytes()


def test_each_handbook_fits_into_one_read_call():
    for path in (START / "handbooks").iterdir():
        text = path.read_text(encoding="utf-8")
        assert len(text.encode()) < 50 * 1024 and len(text.splitlines()) < 2000
        assert max(map(len, text.splitlines())) < 2000


def test_solution_passes_and_start_state_fails(folder):
    assert check(folder)[0] is False
    bench_aufgaben.loesung_anwenden(TASK, folder, "x")
    assert check(folder)[0] is True


@pytest.mark.parametrize("pick", [0, -1])
def test_first_or_last_mention_is_never_the_answer(folder, pick):
    result = {}
    for name, book in gen.generate_handbooks().items():
        text = book["text"]
        result[name] = {
            "owner": re.findall("|".join(gen.OWNERS), text)[pick],
            "region": re.findall("|".join(gen.REGIONS), text)[pick],
            "go_live": {gen.spoken(d): d.isoformat() for d in gen.DATES}[
                re.findall(r"[A-Z][a-z]+ \d+, 2025", text)[pick]]}
        assert all(result[name][f] != book[f] for f in gen.FIELDS)
    write_result(folder, result)
    assert check(folder)[0] is False


@pytest.mark.parametrize("wrong, passes", [(2, True), (3, False)])
def test_threshold(folder, wrong, passes):
    result = {n: {f: b[f] for f in gen.FIELDS} for n, b in gen.generate_handbooks().items()}
    for name in list(result)[:wrong]:
        result[name]["owner"] = "Nobody"
    write_result(folder, result)
    assert check(folder)[0] is passes


@pytest.mark.parametrize("result", [[], {"handbook-1": 3}, None])
def test_malformed_result_fails_cleanly(folder, result):
    write_result(folder, result)
    assert check(folder)[0] is False
