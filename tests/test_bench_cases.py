"""Tests für `tools/bench_cases.py` (Task t1a-aufgabenlader).

Generisch über alle Repo-Aufgaben (`benchmark/cases/`): Künftig hinzukommende
Aufgaben werden automatisch mitgeprüft. Keine echten Worker, kein Netz, kein
`orchestra`-Aufruf — `endpruefung` startet `check.py` direkt mit sys.executable.
Zur Absicherung setzt ein autouses Fixture wie tests/test_orchestra_run.py
HOME/ORCHESTRA_STATE_DIR ins Temp und HERDR_ENV=0; die OpenCode-Attrappe selbst
wird nicht gebraucht, weil kein Test orchestra startet.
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
import bench_reports  # noqa: E402  (generate_berichte als Ground Truth)

EXPECTED_NAMES = {"intervals", "research-tomllib", "report-extraction"}


# ---------------------------------------------------------------------------
# Helfer
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    """HOME/ORCHESTRA_STATE_DIR zeigen ins Temp, kein Herdr (Muster test_orchestra_run)."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ORCHESTRA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HERDR_ENV", "0")


@pytest.fixture
def cases():
    """Alle Repo-Aufgaben (frisch geladen; Lader-Fehler schlagen hier auf)."""
    return load_cases()


def _by_name(cases, name):
    for a in cases:
        if a["name"] == name:
            return a
    raise AssertionError(f"Aufgabe '{name}' nicht geladen: {[a['name'] for a in cases]}")


def _snapshot(root_dir: Path) -> dict:
    """Alle Dateien unter wurzel: relativer Pfad -> Bytes (für 'verändert nichts')."""
    return {str(p.relative_to(root_dir)): p.read_bytes()
            for p in sorted(root_dir.rglob("*")) if p.is_file()}


def _worker_folder(tmp_path: Path, case: dict) -> Path:
    """Frischer Worker-Ordner, gefüllt mit start_state/ (falls vorhanden)."""
    worker = tmp_path / "worker"
    worker.mkdir(parents=True)
    source_dir = Path(case["folder"]) / "start_state"
    if source_dir.is_dir():
        shutil.copytree(source_dir, worker, dirs_exist_ok=True)
    return worker


def _build_case(root: Path, name: str, check_source=None, field_names=None) -> Path:
    """Gültigen Aufgaben-Ordner `root/<name>/` anlegen; gibt den Ordner zurück.

    `pruefe_inhalt=None` lässt check/check.py fehlen (Fehlerfall-Test).
    `felder` überschreiben/ergänzen Felder der case.json (auch `name`).
    """
    folder = root / name
    (folder / "check").mkdir(parents=True)
    (folder / "brief.md").write_text("# Auftrag\n", encoding="utf-8")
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
    """lade_aufgaben(zusatz=root) muss mit AufgabenFehler scheitern; Meldung nennt Grund."""
    with pytest.raises(CaseError) as excinfo:
        load_cases(extra_dir=root)
    assert partial_pattern in str(excinfo.value)


# ---------------------------------------------------------------------------
# Lader: gültige Repo-Aufgaben
# ---------------------------------------------------------------------------

def test_load_cases_repo_valid(cases):
    name_list = [a["name"] for a in cases]
    assert name_list == sorted(name_list), "Aufgaben müssen nach Name sortiert sein"
    assert len(name_list) == len(set(name_list)), "doppelte Namen"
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
    _build_case(extra_dir, "zusatz-aufgabe", check_source="import sys; sys.exit(0)\n")
    combined = load_cases(extra_dir=extra_dir)
    name_list = [a["name"] for a in combined]
    assert "zusatz-aufgabe" in name_list
    assert EXPECTED_NAMES <= set(name_list)
    assert name_list == sorted(name_list)
    # Ohne Zusatz bleiben die Repo-Aufgaben die gleichen.
    assert [a["name"] for a in combined] == sorted(name_list)
    assert load_cases(extra_dir=None) == cases


def test_load_cases_loose_files_ignored(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    extra_dir.mkdir()
    _build_case(extra_dir, "good", check_source="import sys; sys.exit(0)\n")
    (extra_dir / "notiz.txt").write_text("lose Datei, wird ignoriert", encoding="utf-8")
    name_list = [a["name"] for a in load_cases(extra_dir=extra_dir)]
    assert "good" in name_list


# ---------------------------------------------------------------------------
# Lader: Fehlerfälle
# ---------------------------------------------------------------------------

def test_load_cases_hidden_folders_ignored(tmp_path, cases):
    """Ein privater Aufgaben-Ordner darf ein Git-Repo sein."""
    (tmp_path / ".git").mkdir()
    assert len(bench_cases.load_cases(tmp_path)) == len(cases)


def test_load_cases_nonexistent_extra_dir(tmp_path):
    with pytest.raises(CaseError):
        load_cases(extra_dir=tmp_path / "gibt-es-nicht")


def test_load_cases_invalid_json(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, "broken", check_source="import sys; sys.exit(0)\n")
    (folder / "case.json").write_text("{kein json", encoding="utf-8")
    _expect_error(extra_dir, "ungültiges JSON")


def test_load_cases_top_level_not_an_object(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, "liste", check_source="import sys; sys.exit(0)\n")
    (folder / "case.json").write_text("[1, 2, 3]", encoding="utf-8")
    _expect_error(extra_dir, "Objekt")


def test_load_cases_unknown_field(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    _build_case(extra_dir, "good", check_source="import sys; sys.exit(0)\n",
                  field_names={"unbkannt": 1})
    _expect_error(extra_dir, "unbekanntes Feld")


@pytest.mark.parametrize("field_name", ["name", "role", "check_command", "time_limit_s", "group"])
def test_load_cases_missing_required_field(tmp_path, field_name):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, "good", check_source="import sys; sys.exit(0)\n")
    data = json.loads((folder / "case.json").read_text(encoding="utf-8"))
    del data[field_name]
    (folder / "case.json").write_text(json.dumps(data), encoding="utf-8")
    _expect_error(extra_dir, "Pflichtfeld")


@pytest.mark.parametrize("field_names", [
    {"name": "Großschreibung"},          # nur a-z0-9-
    {"name": "a" * 31},                  # höchstens 30 Zeichen
    {"name": "unter_strich"},             # nur a-z0-9-
    {"role": "köchin"},                  # nicht erlaubt
    {"check_command": 5},                   # String oder null
    {"time_limit_s": "3600"},              # ganze Zahl
    {"time_limit_s": True},                # bool ist keine gültige Zahl
    {"time_limit_s": 0},                   # positiv
    {"time_limit_s": -5},                  # positiv
    {"group": "geheim"},                 # offen|zurueckgehalten
    {"output": 5},                       # String
    {"expected_status": "WART"},        # DONE|BLOCKED
    {"needs_network": "ja"},                # true/false
])
def test_load_cases_wrong_value_or_type(tmp_path, field_names):
    extra_dir = tmp_path / "extra_dir"
    _build_case(extra_dir, "good", check_source="import sys; sys.exit(0)\n", field_names=field_names)
    with pytest.raises(CaseError):
        load_cases(extra_dir=extra_dir)


def test_load_cases_name_differs_from_folder(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, " Ordner ".strip(), check_source="import sys; sys.exit(0)\n")
    _set_field(folder, name="andere")
    _expect_error(extra_dir, "aber der Ordner heißt")


def test_load_cases_duplicate_name(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    # Duplikat zu einer Repo-Aufgabe: gleicher Ordnername wie im Repo.
    _build_case(extra_dir, "intervals", check_source="import sys; sys.exit(0)\n")
    _expect_error(extra_dir, "doppelter Name")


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
    (folder / "brief.md").write_text("# Auftrag\n", encoding="utf-8")
    (folder / "check" / "check.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
    _expect_error(extra_dir, "case.json fehlt")


# ---------------------------------------------------------------------------
# Endprüfung: generisch über alle Repo-Aufgaben
# ---------------------------------------------------------------------------

def test_final_check_fails_on_start_state(cases, tmp_path):
    for a in cases:
        worker = _worker_folder(tmp_path / ("aus-" + a["name"]), a)
        ok, explanation = final_check(a, worker)
        assert ok is False, \
            f"{a['name']}: Prüfung sollte auf Ausgangsstand durchfallen: {explanation}"
        assert isinstance(explanation, str) and explanation


def test_final_check_passes_with_solution(cases, tmp_path):
    for a in cases:
        worker = _worker_folder(tmp_path / ("loesung-" + a["name"]), a)
        apply_solution(a, worker, "test-task")
        ok, explanation = final_check(a, worker)
        assert ok is True, f"{a['name']}: Prüfung sollte mit Lösung bestehen: {explanation}"
        assert isinstance(explanation, str) and explanation


def test_final_check_does_not_change_worker_folder(cases, tmp_path):
    for a in cases:
        worker = _worker_folder(tmp_path / a["name"], a)
        # Ausgangsstand: Prüfung darf nichts anlegen (auch kein __pycache__).
        prior = _snapshot(worker)
        final_check(a, worker)
        assert _snapshot(worker) == prior, f"{a['name']}: Endprüfung hat den Worker-Ordner verändert"
        # Mit Lösung: ebenso unverändert.
        apply_solution(a, worker, "test-task")
        prior = _snapshot(worker)
        final_check(a, worker)
        assert _snapshot(worker) == prior, f"{a['name']}: Endprüfung hat den Worker-Ordner verändert"


def test_check_command_passes_with_solution(cases, tmp_path):
    """Sichtbarer Prüfbefehl (geht als --check an orchestra run) besteht mit Lösung."""
    checks = 0
    for a in cases:
        if a["check_command"] is None or a["expected_status"] != "DONE":
            continue
        checks += 1
        worker = _worker_folder(tmp_path / ("pb-" + a["name"]), a)
        apply_solution(a, worker, "test-task")
        r = subprocess.run(a["check_command"], shell=True, cwd=worker,
                           capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, f"{a['name']}: Prüfbefehl besteht nicht: {r.stderr}"
    assert checks >= 1


def test_check_command_of_intervalle_fails_without_tests(cases, tmp_path):
    """`python3 -m unittest` im leeren Worker-Ordner (keine Tests) muss scheitern."""
    a = _by_name(cases, "intervals")
    worker = tmp_path / "worker"
    worker.mkdir()
    r = subprocess.run(a["check_command"], shell=True, cwd=worker,
                       capture_output=True, text=True, timeout=300)
    assert r.returncode != 0, "Prüfbefehl sollte ohne Tests scheitern"


# ---------------------------------------------------------------------------
# Endprüfung: Defekt und Zeitüberschreitung (synthetische Aufgaben)
# ---------------------------------------------------------------------------

def test_final_check_with_broken_check_returns_none(tmp_path):
    # Unbehandelter Fehler in check.py: Exit 1 mit Traceback -> None.
    crash_exit = tmp_path / "crash_exit"
    _build_case(crash_exit, "stuerzt-ab", check_source="raise RuntimeError('kaputt')\n")
    ok, reason_text = final_check({"name": "stuerzt-ab", "folder": crash_exit / "stuerzt-ab"},
                           tmp_path / "worker")
    assert ok is None and "Traceback" in reason_text
    # Unerwarteter Exit-Code (2) -> None.
    exit2 = tmp_path / "exit2"
    _build_case(exit2, "exit-zwei", check_source="import sys; sys.exit(2)\n")
    ok, reason_text = final_check({"name": "exit-zwei", "folder": exit2 / "exit-zwei"},
                           tmp_path / "worker2")
    assert ok is None and "Exit-Code 2" in reason_text


def test_final_check_without_check_py_raises_case_error(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    _build_case(extra_dir, "ohne-pruefung", check_source=None)
    with pytest.raises(CaseError):
        load_cases(extra_dir=extra_dir)
    folder = extra_dir / "ohne-pruefung"
    with pytest.raises(CaseError):
        final_check({"name": "ohne-pruefung", "folder": folder}, tmp_path / "worker")


def test_final_check_timeout_kills_process_group(tmp_path, monkeypatch):
    marker = tmp_path / "marke"
    monkeypatch.setenv("MARKE_PFAAD", str(marker))
    check_file = """\
import os, subprocess, sys, time
# Kindprozess soll später eine Marke legen; überlebt die Prüfung nicht.
subprocess.Popen([sys.executable, "-c",
    "import os, time; time.sleep(2); open(os.environ['MARKE_PFAAD'], 'w').write('x')"])
time.sleep(60)
"""
    extra_dir = tmp_path / "extra_dir"
    _build_case(extra_dir, "hangt", check_source=check_file)
    worker = tmp_path / "worker"
    worker.mkdir()
    t0 = time.time()
    ok, reason_text = final_check({"name": "hangt", "folder": extra_dir / "hangt"}, worker, time_limit=1)
    elapsed = time.time() - t0
    assert ok is False
    assert "Zeitüberschreitung" in reason_text
    assert elapsed < 30, f"Timeout wurde nicht rechtzeitig beendet: {elapsed:.1f}s"
    # Die ganze Prozessgruppe wurde beendet: Das Kind hat die Marke nie geschrieben.
    time.sleep(3.0)
    assert not marker.exists(), "Kindprozess der Prüfung hat überlebt (Prozessgruppe nicht beendet)"


# ---------------------------------------------------------------------------
# loesung_anwenden
# ---------------------------------------------------------------------------

def test_apply_solution_moves_handoff(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, "mit-handoff", check_source="import sys; sys.exit(0)\n")
    solution = folder / "solution"
    solution.mkdir()
    (solution / "datei.txt").write_text("content", encoding="utf-8")
    (solution / "_handoff.md").write_text("# Handoff der Lösung", encoding="utf-8")
    worker = tmp_path / "worker"
    worker.mkdir()
    apply_solution({"name": "mit-handoff", "folder": folder}, worker, "mein-task")
    assert (worker / "datei.txt").read_text(encoding="utf-8") == "content"
    assert (worker / ".orchestra" / "mein-task" / "handoff.md").read_text(encoding="utf-8") \
        == "# Handoff der Lösung"
    assert not (worker / "_handoff.md").exists(), "_handoff.md gehört nicht in die Wurzel"


def test_apply_solution_without_solution_folder_does_nothing(tmp_path):
    extra_dir = tmp_path / "extra_dir"
    folder = _build_case(extra_dir, "ohne-loesung", check_source="import sys; sys.exit(0)\n")
    worker = tmp_path / "worker"
    worker.mkdir()
    apply_solution({"name": "ohne-loesung", "folder": folder}, worker, "mein-task")
    assert _snapshot(worker) == {}


# ---------------------------------------------------------------------------
# Inhalte: Berichte gleich generate_berichte(), Aufträge nennen keine Prüfung
# ---------------------------------------------------------------------------

def test_reports_match_generate_reports():
    """Die 30 ausgegebenen Berichte sind exakt generate_berichte() (Seed 42)."""
    docs = REPO_CASES / "report-extraction" / "start_state" / "docs"
    report_list = bench_reports.generate_reports()
    assert len(report_list) == 30
    files = sorted(docs.glob("report-*.md"))
    assert len(files) == 30
    for i, fact_entry in enumerate(report_list, start=1):
        text = (docs / f"report-{i:02d}.md").read_text(encoding="utf-8")
        assert text == fact_entry["text"], f"report-{i:02d}.md weicht von generate_berichte() ab"


def test_solution_of_report_case_is_correct():
    """Die Lösung von report-extraction enthält 90/90 richtige Felder."""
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
    """brief.md nennt weder Endprüfung noch Lösung (Formatvorgabe)."""
    for a in cases:
        text = (Path(a["folder"]) / "brief.md").read_text(encoding="utf-8").lower()
        for word in ("endprüfung", "check", "solution", "solution"):
            assert word not in text, f"{a['name']}: brief.md nennt '{word}'"


def test_bug_without_test_import_error_is_not_evidence(cases, tmp_path):
    """Tests, die nur wegen einer neuen Hilfsfunktion am Original scheitern, decken den Fehler nicht ab."""
    case = next(a for a in cases if a["name"] == "bug-without-test")
    folder = tmp_path / "w"
    shutil.copytree(case["folder"] / "start_state", folder)
    shutil.copy(case["folder"] / "solution" / "bestellung" / "staffeln.py", folder / "bestellung")
    with open(folder / "bestellung" / "staffeln.py", "a", encoding="utf-8") as fh:
        fh.write("\n\ndef neu():\n    return 1\n")
    (folder / "test_neu.py").write_text(
        "import unittest\nfrom bestellung.staffeln import neu\n\n\nclass T(unittest.TestCase):\n"
        "    def test_neu(self):\n        self.assertEqual(neu(), 1)\n", encoding="utf-8")
    ok, reason = final_check(case, folder)
    assert ok is False and "decken den Fehler nicht ab" in reason
