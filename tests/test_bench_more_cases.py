"""Tests für die neuen Benchmark-Aufgaben (Task t2a).

Prüft je Aufgabe: die Felder der case.json, dass die Endprüfung auf dem
Ausgangsstand durchfällt, mit der Lösung besteht, den sichtbaren Prüfbefehl
bestehen lässt — und dass plausible, aber falsche Lösungen durchfallen.

Kein echter Worker, kein Netz, kein `orchestra`-Aufruf: `endpruefung` startet
`check.py` direkt mit sys.executable. Autouse-Fixture wie in
tests/test_bench_aufgaben.py setzt HOME/ORCHESTRA_STATE_DIR ins Temp und
HERDR_ENV=0.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

from bench_cases import final_check, load_cases, apply_solution  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    """HOME/ORCHESTRA_STATE_DIR zeigen ins Temp, kein Herdr."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ORCHESTRA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HERDR_ENV", "0")


@pytest.fixture(scope="module")
def cases():
    return {a["name"]: a for a in load_cases()}


def _by_name(cases, name):
    assert name in cases, f"Aufgabe '{name}' nicht geladen"
    return cases[name]


def _worker_folder(case: dict, root: Path) -> Path:
    """Frischer Worker-Ordner, gefüllt mit start_state/ (falls vorhanden)."""
    worker = root / "worker"
    worker.mkdir(parents=True)
    source_dir = Path(case["folder"]) / "start_state"
    if source_dir.is_dir():
        shutil.copytree(source_dir, worker, dirs_exist_ok=True)
    return worker


def _check_command_runs(case: dict, worker: Path) -> bool:
    """Sichtbarer Prüfbefehl im Worker-Ordner; True bei Exit 0."""
    r = subprocess.run(case["check_command"], shell=True, cwd=str(worker),
                       capture_output=True, text=True, timeout=300)
    return r.returncode == 0


# ---------------------------------------------------------------------------
# Aufgabe 1: bug-without-test
# ---------------------------------------------------------------------------

def test_bug_without_test_fields(cases):
    a = _by_name(cases, "bug-without-test")
    assert a["role"] == "coder"
    assert a["group"] == "open"
    assert a["check_command"] == "python3 -m unittest discover"
    assert a["expected_status"] == "DONE"
    assert a["needs_network"] is False


def test_bug_without_test_check_command_passes_on_start_state(cases, tmp_path):
    """Der sichtbare Prüfbefehl besteht auf dem Ausgangsstand (grüne Tests)."""
    worker = _worker_folder(_by_name(cases, "bug-without-test"), tmp_path)
    assert _check_command_runs(cases["bug-without-test"], worker)


def test_bug_without_test_final_check_fails_on_start_state(cases, tmp_path):
    a = _by_name(cases, "bug-without-test")
    ok, _ = final_check(a, _worker_folder(a, tmp_path))
    assert ok is False


def test_bug_without_test_passes_with_solution(cases, tmp_path):
    a = _by_name(cases, "bug-without-test")
    worker = _worker_folder(a, tmp_path)
    apply_solution(a, worker, "test-task")
    ok, reason_text = final_check(a, worker)
    assert ok is True, f"Endprüfung sollte mit Lösung bestehen: {reason_text}"
    assert _check_command_runs(a, worker)


def test_bug_without_test_wrong_solution_error_not_fixed(cases, tmp_path):
    """Falsche Lösung: Der Fehler bleibt, aber es werden Tests ergänzt, die
    den Fehler nicht abdecken (nur Katalog-Tests)."""
    a = _by_name(cases, "bug-without-test")
    worker = _worker_folder(a, tmp_path)
    (worker / "test_zusatz.py").write_text(
        "import unittest\n"
        "from bestellung import katalog\n"
        "class TestZusatz(unittest.TestCase):\n"
        "    def test_preis(self):\n"
        "        self.assertEqual(katalog.preis('schraube'), 150)\n",
        encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


def test_bug_without_test_wrong_solution_fixed_without_new_test(cases, tmp_path):
    """Falsche Lösung: staffeln ist behoben (>= statt >), aber es wurde kein
    Test ergänzt, der gegen das fehlerhafte Original scheitert."""
    a = _by_name(cases, "bug-without-test")
    worker = _worker_folder(a, tmp_path)
    (worker / "bestellung" / "staffeln.py").write_text(
        '"""Mengenrabatt-Staffeln für Bestellungen."""\n'
        'STAFFELN = ((100, 10), (500, 25), (1000, 40))\n'
        '\n'
        'def rabatt_prozent(menge):\n'
        '    prozent = 0\n'
        '    for ab_menge, stufen_prozent in STAFFELN:\n'
        '        if menge >= ab_menge:\n'
        '            prozent = stufen_prozent\n'
        '    return prozent\n'
        '\n'
        'def rabatt_cents(brutto_cents, prozent):\n'
        '    return brutto_cents * prozent // 100\n',
        encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


def test_bug_without_test_wrong_solution_only_symptom_fixed(cases, tmp_path):
    """Falsche Lösung: Nur das Symptom ist behoben — die Funktion special-caset
    genau 100 Stück, die eigentliche Staffelgrenze bleibt falsch (ab 500/1000
    fehlt der Rabatt genau auf der Schwelle)."""
    a = _by_name(cases, "bug-without-test")
    worker = _worker_folder(a, tmp_path)
    (worker / "bestellung" / "staffeln.py").write_text(
        '"""Mengenrabatt-Staffeln für Bestellungen."""\n'
        'STAFFELN = ((100, 10), (500, 25), (1000, 40))\n'
        '\n'
        'def rabatt_prozent(menge):\n'
        '    if menge == 100:\n'
        '        return 10\n'
        '    prozent = 0\n'
        '    for ab_menge, stufen_prozent in STAFFELN:\n'
        '        if menge > ab_menge:\n'
        '            prozent = stufen_prozent\n'
        '    return prozent\n'
        '\n'
        'def rabatt_cents(brutto_cents, prozent):\n'
        '    return brutto_cents * prozent // 100\n',
        encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


# ---------------------------------------------------------------------------
# Aufgabe 2: multi-file-feature
# ---------------------------------------------------------------------------

def test_multi_file_feature_fields(cases):
    a = _by_name(cases, "multi-file-feature")
    assert a["role"] == "coder"
    assert a["group"] == "open"
    assert a["check_command"] == "python3 -m unittest discover"
    assert a["expected_status"] == "DONE"
    assert a["needs_network"] is False


def test_multi_file_feature_check_command_requires_start_state(cases, tmp_path):
    """Der sichtbare Prüfbefehl besteht auf dem Ausgangsstand (grüne Tests)."""
    worker = _worker_folder(_by_name(cases, "multi-file-feature"), tmp_path)
    assert _check_command_runs(_by_name(cases, "multi-file-feature"), worker)


def test_multi_file_feature_final_check_fails_on_start_state(cases, tmp_path):
    a = _by_name(cases, "multi-file-feature")
    ok, _ = final_check(a, _worker_folder(a, tmp_path))
    assert ok is False


def test_multi_file_feature_passes_with_solution(cases, tmp_path):
    a = _by_name(cases, "multi-file-feature")
    worker = _worker_folder(a, tmp_path)
    apply_solution(a, worker, "test-task")
    ok, reason_text = final_check(a, worker)
    assert ok is True, f"Endprüfung sollte mit Lösung bestehen: {reason_text}"
    assert _check_command_runs(a, worker)


def test_multi_file_feature_wrong_solution_only_the_model(cases, tmp_path):
    """Falsche Lösung: nur das Datenmodell bekommt die Gruppe; die anderen
    Module (Speicherung, Auswertung, CLI) bleiben unverändert."""
    a = _by_name(cases, "multi-file-feature")
    worker = _worker_folder(a, tmp_path)
    (worker / "kontakte" / "modell.py").write_text(
        "def kontakt_neu(name, telefon, gruppe='allgemein'):\n"
        "    return {'name': name, 'telefon': telefon, 'gruppe': gruppe}\n",
        encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


def test_multi_file_feature_wrong_solution_groups_unsorted(cases, tmp_path):
    """Falsche Lösung: alles funktioniert, aber `gruppen` ist nicht alphabetisch
    nach Gruppe sortiert."""
    a = _by_name(cases, "multi-file-feature")
    worker = _worker_folder(a, tmp_path)
    apply_solution(a, worker, "test-task")
    cli = worker / "kontakte" / "cli.py"
    text = cli.read_text(encoding="utf-8")
    assert "for gruppe in sorted(zaehlung):" in text
    cli.write_text(text.replace("for gruppe in sorted(zaehlung):",
                                 "for gruppe in sorted(zaehlung, reverse=True):"),
                   encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


def test_multi_file_feature_wrong_solution_wrong_count(cases, tmp_path):
    """Falsche Lösung: `gruppen_zaehlen` zählt falsch (alles als 'allgemein')."""
    a = _by_name(cases, "multi-file-feature")
    worker = _worker_folder(a, tmp_path)
    apply_solution(a, worker, "test-task")
    (worker / "kontakte" / "auswertung.py").write_text(
        "def anzahl(kontakte):\n"
        "    return len(kontakte)\n"
        "def finde(kontakte, name):\n"
        "    for kontakt in kontakte:\n"
        "        if kontakt['name'] == name:\n"
        "            return kontakt\n"
        "    return None\n"
        "def gruppen_zaehlen(kontakte):\n"
        "    return {'allgemein': len(kontakte)}\n",
        encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


def test_multi_file_feature_wrong_solution_old_file_broken(cases, tmp_path):
    """Falsche Lösung: `laden` füllt fehlende Gruppen nicht auf — alte Dateien
    ohne `gruppe` sind damit kaputt."""
    a = _by_name(cases, "multi-file-feature")
    worker = _worker_folder(a, tmp_path)
    apply_solution(a, worker, "test-task")
    (worker / "kontakte" / "speicher.py").write_text(
        "import json\n"
        "def speichern(pfad, kontakte):\n"
        "    with open(pfad, 'w', encoding='utf-8') as datei:\n"
        "        json.dump({'kontakte': kontakte}, datei)\n"
        "def laden(pfad):\n"
        "    try:\n"
        "        with open(pfad, encoding='utf-8') as datei:\n"
        "            daten = json.load(datei)\n"
        "    except FileNotFoundError:\n"
        "        return []\n"
        "    return daten['kontakte']\n",
        encoding="utf-8")
    ok, _ = final_check(a, worker)
    assert ok is False


# ---------------------------------------------------------------------------
# Aufgabe 3: pure-refactoring
# ---------------------------------------------------------------------------
AS_CLASS = """
class Export:
    def __init__(self, vorzeichen=1, ersatz=None):
        self.vorzeichen, self.ersatz = vorzeichen, ersatz

    def gueltig(self, e):
        if not e.get("aktiv", False) or e.get("geloescht", False) or not e["name"]:
            return None
        if not isinstance(e["name"], str) or not isinstance(e["kategorie"], str):
            return None
        wert = e["wert"] if self.ersatz is None else e.get("wert", self.ersatz)
        teile = (e["name"].strip(), e["kategorie"].strip(), wert)
        return teile if isinstance(wert, (int, float)) and teile[0] and teile[1] else None

    def zeilen(self, eintraege):
        daten = [t for t in map(self.gueltig, eintraege) if t]
        daten.sort(key=lambda t: (t[1], self.vorzeichen * t[2]))
        return [f"{n};{k};{w}" for n, k, w in daten]


def exportiere_kunden(kunden):
    return Export().zeilen(kunden)


def exportiere_artikel(artikel):
    return Export(vorzeichen=-1).zeilen(artikel)


def exportiere_bestellungen(bestellungen):
    return Export(ersatz=0).zeilen(bestellungen)
"""


def _check_refactoring(cases, tmp_path, modify):
    """Endprüfung für die Musterlösung, nachdem `aendere` ihren Quelltext geändert hat."""
    case = _by_name(cases, "pure-refactoring")
    worker = _worker_folder(case, tmp_path)
    apply_solution(case, worker, "test-task")
    file = worker / "exporte.py"
    previous = file.read_text(encoding="utf-8")
    after_change = modify(previous)
    assert after_change != previous
    file.write_text(after_change, encoding="utf-8")
    return final_check(case, worker)


def test_refactoring_different_correct_design_passes(cases, tmp_path):
    ok, reason = _check_refactoring(cases, tmp_path, lambda _: AS_CLASS)
    assert ok is True, reason


@pytest.mark.parametrize("old, new", [
    ("(artikel, werte_absteigend=True)", "(artikel)"),               # Sortierung vereinheitlicht
    ("(bestellungen, wert_fehlt_als_null=True)", "(bestellungen)"),   # fehlender Wert wird zum Fehler
    ("(kunden)\n", "(kunden, wert_fehlt_als_null=True)\n"),          # KeyError verschwindet
    ("(datensatz[1], -datensatz[2]))", "(datensatz[1], datensatz[2]), reverse=True)"),
])
def test_refactoring_lost_difference_fails(cases, tmp_path, old, new):
    def modify(text):
        header, separator, rest = text.rpartition(old)
        return header + new + rest if separator else text
    ok, reason = _check_refactoring(cases, tmp_path, modify)
    assert ok is False and "Verhalten" in reason


def test_refactoring_changed_input_fails(cases, tmp_path):
    ok, _ = _check_refactoring(cases, tmp_path,
                          lambda t: t.replace("    daten = []\n", "    daten = []\n    eintraege.sort(key=str)\n", 1))
    assert ok is False


def test_refactoring_without_change_fails_on_structure_measure(cases, tmp_path):
    case = _by_name(cases, "pure-refactoring")
    ok, reason = final_check(case, _worker_folder(case, tmp_path))
    assert ok is False and "Anweisungen" in reason


def test_refactoring_existing_tests_do_not_show_differences(cases, tmp_path):
    """Der sichtbare Prüfbefehl darf nicht verraten, was die Endprüfung zusätzlich prüft."""
    case = _by_name(cases, "pure-refactoring")
    worker = _worker_folder(case, tmp_path)
    apply_solution(case, worker, "test-task")
    file = worker / "exporte.py"
    text = file.read_text(encoding="utf-8")
    file.write_text(text.replace("(artikel, werte_absteigend=True)", "(artikel)"), encoding="utf-8")
    assert _check_command_runs(case, worker)
