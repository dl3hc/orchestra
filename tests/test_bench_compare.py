"""Tests for `bench_suite.py compare` (tools/bench_compare.py); expected values computed by hand."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import bench_compare as bv  # noqa: E402


def w(case, worker_time=10.0, *, first_try=True, at_end=True, lost=0, n_compact=1, group="open", state_id="s1"):
    return {"case": case, "case_state": state_id, "group": group, "accepted_first_try": first_try,
            "accepted_at_end": at_end, "worker_time_s": worker_time, "lost_time_s": lost, "compactions": n_compact}


def round_(*repetitions, **environment):
    return {"format": 1, "round": "r", "environment": {"context": 65536, **environment}, "repetitions": list(repetitions)}


def values(v, name):
    return next(x for x in v["cases"] if x["name"] == name)["values"]


def test_quotas_mean_spread_and_difference():
    a = round_(w("x", 10.0, n_compact=0), w("x", 20.0, n_compact=1), w("x", 30.0, n_compact=2, first_try=False, lost=6))
    b = round_(w("x", 40.0), w("x", 40.0, at_end=False, first_try=False), w("x", 40.0))
    x = values(bv.compare(a, b), "x")
    assert x["acceptance_first_try"]["a"] == {"value": pytest.approx(2 / 3), "measurable": 3, "of": 3, "count": 2}
    assert x["acceptance_at_end"]["difference"] == pytest.approx(-1 / 3)
    assert (x["worker_time_s"]["a"]["value"], x["worker_time_s"]["difference"]) == (20.0, 20.0)
    assert x["worker_time_spread_s"]["a"]["value"] == 10.0      # deviations -10, 0, 10; sqrt(200 / 2)
    assert x["worker_time_spread_s"]["b"]["value"] == 0.0       # measured zero spread, not "null"
    assert x["lost_time_s"]["a"]["value"] == 2.0
    assert x["compactions_spread"]["a"]["value"] == 1.0


def test_non_measurable_is_null_and_not_counted_in_denominator():
    a = round_(w("x", None, n_compact=None, at_end=None, first_try=None), w("x", 8.0, n_compact=None))
    x = values(bv.compare(a, round_(w("x", 5.0), w("x", 5.0))), "x")
    assert x["worker_time_s"]["a"] == {"value": 8.0, "measurable": 1, "of": 2}
    assert x["acceptance_at_end"]["a"]["measurable"] == 1
    assert x["compactions"]["a"]["value"] is None and x["compactions"]["difference"] is None
    assert x["worker_time_spread_s"]["a"]["value"] is None      # only one measurement


def test_total_counts_every_case_equally_and_only_shared():
    a = round_(w("x", 10.0), w("x", 10.0), w("x", 10.0), w("y", 30.0), w("only-a", 900.0))
    b = round_(w("x", 20.0), w("y", 50.0))
    v = bv.compare(a, b)
    worker_time = v["total"]["worker_time_s"]
    assert (worker_time["a"], worker_time["b"], worker_time["difference"]) == (20.0, 35.0, 15.0)
    assert worker_time["cases"] == ["x", "y"] and worker_time["skipped"] == ["only-a"]
    assert "without only-a" in bv.table_text(v) and "missing in B" in bv.table_text(v)


def test_only_one_sided_measurable_metric_excluded_from_total():
    v = bv.compare(round_(w("x", n_compact=None), w("y", n_compact=2)), round_(w("x", n_compact=1), w("y", n_compact=4)))
    assert (v["total"]["compactions"]["a"], v["total"]["compactions"]["b"]) == (2.0, 4.0)
    assert v["total"]["compactions"]["skipped"] == ["x"]
    assert v["total"]["worker_time_s"]["skipped"] == []


def test_modified_case_not_comparable():
    v = bv.compare(round_(w("x")), round_(w("x", state_id="s2")))
    assert v["total"]["worker_time_s"]["a"] is None
    assert "not comparable" in bv.table_text(v)


def test_groups_separated():
    a = round_(w("x", 10.0), w("z", 100.0, group="held-out"))
    v = bv.compare(a, a)
    assert v["groups"]["open"]["worker_time_s"]["a"] == 10.0
    assert v["groups"]["held-out"]["worker_time_s"]["a"] == 100.0


def test_notes_on_spread_repetitions_and_environment():
    a = round_(w("x", 10.0), w("x", 20.0), w("x", 30.0))
    b = round_(w("x", 15.0), w("x", 25.0), w("x", 35.0), context=32768)
    text = bv.table_text(bv.compare(a, b))
    assert "smaller than the spread" in text and "fewer than" not in text
    assert "context: A 65536 | B 32768" in text
    assert "fewer than 3 repetitions" in bv.table_text(bv.compare(round_(w("x")), round_(w("x"))))


def cli(*args):
    return subprocess.run([sys.executable, str(TOOLS / "bench_suite.py"), "compare", *map(str, args)],
                          capture_output=True, text=True)


def test_command_with_folder_and_file(tmp_path):
    (tmp_path / "round.json").write_text(json.dumps(round_(w("x", n_compact=None))), encoding="utf-8")
    r = cli(tmp_path, tmp_path / "round.json")
    assert r.returncode == 0 and "null" in r.stdout, r.stderr
    r = cli(tmp_path, tmp_path, "--json")
    assert json.loads(r.stdout)["total"]["compactions"]["a"] is None


@pytest.mark.parametrize("content", ["{broken", "[]", '{"format": 99}',
                                    '{"format": 1, "environment": {}, "repetitions": [{}]}'])
def test_foreign_input_is_an_error(tmp_path, content):
    (tmp_path / "round.json").write_text(content, encoding="utf-8")
    r = cli(tmp_path, tmp_path)
    assert r.returncode == 1 and r.stderr.startswith("ERROR") and "Traceback" not in r.stderr
    assert ("incomplete repetition" in r.stderr) == ("repetitions" in content)
