"""Tests for `tools/bench_cases.py` (task t1a case loader).

Generic over all repo cases (`benchmark/cases/`): cases added later are
checked automatically. No real workers, no network, no `orchestra` call — the
final check starts `check.py` directly with sys.executable. As a safeguard, an
autouse fixture sets HOME/ORCHESTRA_STATE_DIR into temp and HERDR_ENV=0 like
tests/test_orchestra_run.py; the OpenCode fake itself is not needed, because no
test starts orchestra.
"""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

import bench_cases  # noqa: E402
from bench_cases import (  # noqa: E402
    REPO_CASES,
    CaseError,
    final_check,
    load_cases,
    apply_solution,
)
import bench_reports  # noqa: E402  (generate_reports as ground truth)

EXPECTED_NAMES = {"intervals", "research-tomllib", "report-extraction"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    """HOME/ORCHESTRA_STATE_DIR point into temp, no Herdr (pattern test_orchestra_run)."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ORCHESTRA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HERDR_ENV", "0")


@pytest.fixture
def cases():
    """All repo cases (freshly loaded; loader errors fail here)."""
    return load_cases()


def _by_name(cases, name):
    for a in cases:
        if a["name"] == name:
            return a
    raise AssertionError(f"Case '{name}' not loaded: {[a['name'] for a in cases]}")


def _snapshot(root_dir: Path) -> dict:
    """All files under root: relative path -> bytes (for 'changes nothing')."""
    return {str(p.relative_to(root_dir)): p.read_bytes()
            for p in sorted(root_dir.rglob("*")) if p.is_file()}


def _worker_folder(tmp_path: Path, case: dict) -> Path:
    """Fresh worker folder, filled with start_state/ (if present)."""
    worker = tmp_path / "worker"
    worker.mkdir(parents=True)
    source_dir = Path(case["folder"]) / "start_state"
    if source_dir.is_dir():
        shutil.copytree(source_dir, worker, dirs_exist_ok=True)
    return worker


def _build_case(root: Path, name: str, check_source=None, field_names=None) -> Path:
    """Create a valid case folder `root/<name>/`; returns the folder.

    `check_source=None` leaves check/check.py missing (error-case test).
    `field_names` overrides/adds fields of the case.json (also `name`).
    """
    folder = root / name
    (folder / "check").mkdir(parents=True)
    (folder / "brief.md").write_text("# Brief\n", encoding="utf-8")
    if check_source is not None:
        (folder / "check" / "check.py").write_text(check_source, encoding="utf-8")
    data = {"name": name, "role": "coder", "check_command": None,
             "time_limit_s": 60, "group": "open"}
    if field_names:
        data.update(field_names)
    (folder / "case.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return folder


def _set_field(folder: Path, **field_names):
    meta = folder / "case.json"
    data = json.loads(meta.read_text(encoding="utf-8"))
    data.update(field_names)
    meta.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _expect_error(root: Path, partial_pattern: str):
    """load_cases(extra_dir=root) must fail with CaseError; the message names the reason."""
    with pytest.raises(CaseError) as excinfo:
        load_cases(extra_dir=root)
    assert partial_pattern in str(excinfo.value)


# ---------------------------------------------------------------------------
# Loader: valid repo cases
# ---------------------------------------------------------------------------

def test_load_cases_repo_valid(cases):
    name_list = [a["name"] for a in cases]
    assert name_list == sorted(name_list), "cases must be sorted by name"
    assert len(name_list) == len(set(name_list)), "duplicate names"
    assert EXPECTED_NAMES <= set(name_list)

    for a in cases:
        folder = a["folder"]
        assert isinstance(folder, Path) and folder.is_absolute()
        assert folder.is_dir() and folder.name == a["name"]
        assert folder == REPO_CASES / a["name"]
        assert a["role"] in ("coder", "worker", "researcher")
        assert a["check_command"] is None or isinstance(a["check_command"], str)
        assert isinstance(a["time_limit_s"], int) and a["time_limit_s"] > 0
        assert a["group"] in ("open", "held-out")
        assert a["expected_status"] in ("DONE", "BLOCKED")
        assert isinstance(a["needs_network"], bool)
        assert a["output"] is None or isinstance(a["output"], str)


def test_three_cases_have_specified_values(cases):
    for name in EXPECTED_NAMES:
        a = _by_name(cases, name)
        assert a["group"] == "open"
        assert a["time_limit_s"] == 3600

    interval = _by_name(cases, "intervals")
    assert interval["check_command"] == "python3 -m unittest"
    assert interval["output"] is None
    assert interval["needs_network"] is False

    research_task = _by_name(cases, "research-tomllib")
    assert research_task["needs_network"] is True
    assert research_task["output"] == "result/result.md"
    assert "test -r" in research_task["check_command"]

    report_list = _by_name(cases, "report-extraction")
    assert report_list["output"] == "result/result.json"
    assert "test -r" in report_list["check_command"]


def test_load_cases_addon_is_loaded(tmp_path, cases):
    extra_dir = tmp_path / "extra_dir"
    extra_dir.mkdir()
    _build_case(extra_dir, "extra-case", check_source="import sys; sys.exit(0)\n")
    combined = load_cases(extra_dir=extra_dir)
    name_list = [a["name"] for a in combined]
    assert "extra-case" in name_list
    assert EXPECTED_NAMES <= set(name_list)
    assert name_list == sorted(name_list)
    # Without the add-on the repo cases stay the same.
    assert [a["name"] for a in combined] == sorted(name_list)
    assert load_cases(extra_dir=None) == cases


def test_load_cases_loose_files_ignored(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    extra_dir.mkdir()
    _build_case(extra_dir, "good", check_source="import sys; sys.exit(0)\n")
    (extra_dir / "note.txt").write_text("loose file, ignored", encoding="utf-8")
    name_list = [a["name"] for a in load_cases(extra_dir=extra_dir)]
    assert "good" in name_list


# ---------------------------------------------------------------------------
# Loader: error cases
# ---------------------------------------------------------------------------

def test_load_cases_hidden_folders_ignored(tmp_path, cases):
    """A private case folder may be a git repo."""
    (tmp_path / ".git").mkdir()
    assert len(bench_cases.load_cases(tmp_path)) == len(cases)


def test_load_cases_nonexistent_extra_dir(tmp_path):
    with pytest.raises(CaseError):
        load_cases(extra_dir=tmp_path / "does-not-exist")


def test_load_cases_invalid_json(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, "broken", check_source="import sys; sys.exit(0)\n")
    (folder / "case.json").write_text("{invalid json", encoding="utf-8")
    _expect_error(extra_dir, "invalid JSON")


def test_load_cases_top_level_not_an_object(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, "list", check_source="import sys; sys.exit(0)\n")
    (folder / "case.json").write_text("[1, 2, 3]", encoding="utf-8")
    _expect_error(extra_dir, "object")


def test_load_cases_unknown_field(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    _build_case(extra_dir, "good", check_source="import sys; sys.exit(0)\n",
                  field_names={"unknown-field": 1})
    _expect_error(extra_dir, "unknown field")


@pytest.mark.parametrize("field_name", ["name", "role", "check_command", "time_limit_s", "group"])
def test_load_cases_missing_required_field(tmp_path, field_name):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, "good", check_source="import sys; sys.exit(0)\n")
    data = json.loads((folder / "case.json").read_text(encoding="utf-8"))
    del data[field_name]
    (folder / "case.json").write_text(json.dumps(data), encoding="utf-8")
    _expect_error(extra_dir, "required field")


@pytest.mark.parametrize("field_names", [
    {"name": "Großschreibung"},          # only a-z0-9- (kept German on purpose: deliberate non-ASCII test value)
    {"name": "a" * 31},                  # at most 30 characters
    {"name": "with_underscore"},          # only a-z0-9-
    {"role": "cook"},                     # not allowed
    {"check_command": 5},                   # string or null
    {"time_limit_s": "3600"},              # whole number
    {"time_limit_s": True},                # bool is not a valid number
    {"time_limit_s": 0},                   # positive
    {"time_limit_s": -5},                  # positive
    {"group": "secret"},                  # open|held-out
    {"output": 5},                        # string
    {"expected_status": "WAIT"},           # DONE|BLOCKED
    {"needs_network": "yes"},               # true/false
])
def test_load_cases_wrong_value_or_type(tmp_path, field_names):
    extra_dir = tmp_path / "extra_dir"
    _build_case(extra_dir, "good", check_source="import sys; sys.exit(0)\n", field_names=field_names)
    with pytest.raises(CaseError):
        load_cases(extra_dir=extra_dir)


def test_load_cases_name_differs_from_folder(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, " folder ".strip(), check_source="import sys; sys.exit(0)\n")
    _set_field(folder, name="other")
    _expect_error(extra_dir, "but the folder is named")


def test_load_cases_duplicate_name(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    # Duplicate of a repo case: same folder name as in the repo.
    _build_case(extra_dir, "intervals", check_source="import sys; sys.exit(0)\n")
    _expect_error(extra_dir, "duplicate name")


@pytest.mark.parametrize("missing_file", ["brief.md", "check/check.py"])
def test_load_cases_missing_files(tmp_path, missing_file):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, "good", check_source="import sys; sys.exit(0)\n")
    target = folder / missing_file
    target.unlink()
    _expect_error(extra_dir, missing_file)


def test_load_cases_case_json_missing(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    folder = extra_dir / "empty"
    (folder / "check").mkdir(parents=True)
    (folder / "brief.md").write_text("# Brief\n", encoding="utf-8")
    (folder / "check" / "check.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
    _expect_error(extra_dir, "case.json missing")


# ---------------------------------------------------------------------------
# Final check: generic over all repo cases
# ---------------------------------------------------------------------------

def test_final_check_fails_on_start_state(cases, tmp_path):
    for a in cases:
        worker = _worker_folder(tmp_path / ("start-" + a["name"]), a)
        ok, explanation = final_check(a, worker)
        assert ok is False, \
            f"{a['name']}: check should fail on the start state: {explanation}"
        assert isinstance(explanation, str) and explanation


def test_final_check_passes_with_solution(cases, tmp_path):
    for a in cases:
        worker = _worker_folder(tmp_path / ("solution-" + a["name"]), a)
        apply_solution(a, worker, "test-task")
        ok, explanation = final_check(a, worker)
        assert ok is True, f"{a['name']}: check should pass with the solution: {explanation}"
        assert isinstance(explanation, str) and explanation


def test_final_check_does_not_change_worker_folder(cases, tmp_path):
    for a in cases:
        worker = _worker_folder(tmp_path / a["name"], a)
        # Start state: the check must not create anything (not even __pycache__).
        prior = _snapshot(worker)
        final_check(a, worker)
        assert _snapshot(worker) == prior, f"{a['name']}: final check changed the worker folder"
        # With solution: also unchanged.
        apply_solution(a, worker, "test-task")
        prior = _snapshot(worker)
        final_check(a, worker)
        assert _snapshot(worker) == prior, f"{a['name']}: final check changed the worker folder"


def test_check_command_passes_with_solution(cases, tmp_path):
    """The visible check command (passed as --check to orchestra run) passes with the solution."""
    checks = 0
    for a in cases:
        if a["check_command"] is None or a["expected_status"] != "DONE":
            continue
        checks += 1
        worker = _worker_folder(tmp_path / ("cc-" + a["name"]), a)
        apply_solution(a, worker, "test-task")
        r = subprocess.run(a["check_command"], shell=True, cwd=worker,
                           capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, f"{a['name']}: check command does not pass: {r.stderr}"
    assert checks >= 1


def test_check_command_of_intervalle_fails_without_tests(cases, tmp_path):
    """`python3 -m unittest` in the empty worker folder (no tests) must fail."""
    a = _by_name(cases, "intervals")
    worker = tmp_path / "worker"
    worker.mkdir()
    r = subprocess.run(a["check_command"], shell=True, cwd=worker,
                       capture_output=True, text=True, timeout=300)
    assert r.returncode != 0, "check command should fail without tests"


# ---------------------------------------------------------------------------
# Final check: defect and timeout (synthetic cases)
# ---------------------------------------------------------------------------

def test_final_check_with_broken_check_returns_none(tmp_path):
    # Unhandled error in check.py: exit 1 with traceback -> None.
    crash_exit = tmp_path / "crash_exit"
    _build_case(crash_exit, "crashes", check_source="raise RuntimeError('broken')\n")
    ok, reason_text = final_check({"name": "crashes", "folder": crash_exit / "crashes"},
                           tmp_path / "worker")
    assert ok is None and "traceback" in reason_text
    # Unexpected exit code (2) -> None.
    exit2 = tmp_path / "exit2"
    _build_case(exit2, "exit-two", check_source="import sys; sys.exit(2)\n")
    ok, reason_text = final_check({"name": "exit-two", "folder": exit2 / "exit-two"},
                           tmp_path / "worker2")
    assert ok is None and "exit code 2" in reason_text


def test_final_check_without_check_py_raises_case_error(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    _build_case(extra_dir, "no-check", check_source=None)
    with pytest.raises(CaseError):
        load_cases(extra_dir=extra_dir)
    folder = extra_dir / "no-check"
    with pytest.raises(CaseError):
        final_check({"name": "no-check", "folder": folder}, tmp_path / "worker")


def test_final_check_timeout_kills_process_group(tmp_path, monkeypatch):
    marker = tmp_path / "marker"
    monkeypatch.setenv("MARKER_PATH", str(marker))
    check_file = """\
import os, subprocess, sys, time
# The child process should set a marker later; it must not survive the check.
subprocess.Popen([sys.executable, "-c",
    "import os, time; time.sleep(2); open(os.environ['MARKER_PATH'], 'w').write('x')"])
time.sleep(60)
"""
    extra_dir = tmp_path / "extra_dir"
    _build_case(extra_dir, "hangs", check_source=check_file)
    worker = tmp_path / "worker"
    worker.mkdir()
    t0 = time.time()
    ok, reason_text = final_check({"name": "hangs", "folder": extra_dir / "hangs"}, worker, time_limit=1)
    elapsed = time.time() - t0
    assert ok is False
    assert "timeout after" in reason_text
    assert elapsed < 30, f"timeout did not terminate in time: {elapsed:.1f}s"
    # The whole process group was killed: the child never wrote the marker.
    time.sleep(3.0)
    assert not marker.exists(), "check child process survived (process group not killed)"


# ---------------------------------------------------------------------------
# apply_solution
# ---------------------------------------------------------------------------

def test_apply_solution_moves_handoff(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, "with-handoff", check_source="import sys; sys.exit(0)\n")
    solution = folder / "solution"
    solution.mkdir()
    (solution / "file.txt").write_text("content", encoding="utf-8")
    (solution / "_handoff.md").write_text("# Handoff of the solution", encoding="utf-8")
    worker = tmp_path / "worker"
    worker.mkdir()
    apply_solution({"name": "with-handoff", "folder": folder}, worker, "my-task")
    assert (worker / "file.txt").read_text(encoding="utf-8") == "content"
    assert (worker / ".orchestra" / "my-task" / "handoff.md").read_text(encoding="utf-8") \
        == "# Handoff of the solution"
    assert not (worker / "_handoff.md").exists(), "_handoff.md does not belong in the root"


def test_apply_solution_without_solution_folder_does_nothing(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, "no-solution", check_source="import sys; sys.exit(0)\n")
    worker = tmp_path / "worker"
    worker.mkdir()
    apply_solution({"name": "no-solution", "folder": folder}, worker, "my-task")
    assert _snapshot(worker) == {}


# ---------------------------------------------------------------------------
# Content: reports equal generate_reports(), briefs do not name the check
# ---------------------------------------------------------------------------

def test_reports_match_generate_reports():
    """The 30 generated reports are exactly generate_reports() (seed 42)."""
    docs = REPO_CASES / "report-extraction" / "start_state" / "docs"
    report_list = bench_reports.generate_reports()
    assert len(report_list) == 30
    files = sorted(docs.glob("report-*.md"))
    assert len(files) == 30
    for i, fact_entry in enumerate(report_list, start=1):
        text = (docs / f"report-{i:02d}.md").read_text(encoding="utf-8")
        assert text == fact_entry["text"], f"report-{i:02d}.md differs from generate_reports()"


def test_solution_of_report_case_is_correct():
    """The solution of report-extraction contains 90/90 correct fields."""
    result = REPO_CASES / "report-extraction" / "solution" / "result" / "result.json"
    received = json.loads(result.read_text(encoding="utf-8"))
    expected = {f"report-{i:02d}": b for i, b in enumerate(bench_reports.generate_reports(), start=1)}
    assert set(received) == set(expected)
    correct = 0
    for key, fact_entry in expected.items():
        record = received[key]
        for field_name in ("person", "code", "measure"):
            if str(record.get(field_name, "")).strip() == fact_entry[field_name]:
                correct += 1
    assert correct == 90


def test_briefs_do_not_name_check_or_solution(cases):
    """brief.md names neither the final check nor the solution (format requirement)."""
    for a in cases:
        text = (Path(a["folder"]) / "brief.md").read_text(encoding="utf-8").lower()
        # kept German on purpose: the briefs are still German (out of scope)
        for word in ("check", "solution"):
            assert word not in text, f"{a['name']}: brief.md names '{word}'"


def test_bug_without_test_import_error_is_not_evidence(cases, tmp_path):
    """Tests that fail on the original only because of a new helper function do not cover the bug."""
    case = next(a for a in cases if a["name"] == "bug-without-test")
    folder = tmp_path / "w"
    shutil.copytree(case["folder"] / "start_state", folder)
    shutil.copy(case["folder"] / "solution" / "order" / "tiers.py", folder / "order")
    with open(folder / "order" / "tiers.py", "a", encoding="utf-8") as fh:
        fh.write("\n\ndef new():\n    return 1\n")
    (folder / "test_new.py").write_text(
        "import unittest\nfrom order.tiers import new\n\n\nclass T(unittest.TestCase):\n"
        "    def test_new(self):\n        self.assertEqual(new(), 1)\n", encoding="utf-8")
    ok, reason = final_check(case, folder)
    assert ok is False and "do not cover the bug" in reason
