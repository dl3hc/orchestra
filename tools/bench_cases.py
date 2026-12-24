#!/usr/bin/env python3
"""bench_cases — Aufgabenlader der Mess-Suite (Task t1a).

Lädt die Aufgaben aus `benchmark/cases/<name>/` (Repo) und optional einem
Zusatz-Ordner mit privaten Aufgaben; liefert je Aufgabe ein dict mit allen Feldern
aus `case.json` (eingesetzte Standardwerte) plus `ordner` (absoluter Pfad).

Aufgabenformat (fest, siehe Auftrag): `benchmark/cases/<name>/` mit
`brief.md`, optional `start_state/`, `case.json`, `check/check.py`
(Endprüfung: Exit 0 bestanden, 1 nicht bestanden, sonst defekt) und `solution/`.

Nur Python-Standardbibliothek.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REPO_CASES = REPO / "benchmark" / "cases"

ROLES = ("coder", "worker", "researcher")
GROUPS = ("open", "held-out")
STATUS_VALUES = ("DONE", "BLOCKED")
NAME_PATTERN = re.compile(r"^[a-z0-9-]{1,30}$")

# Felder von case.json: Pflicht (muss vorkommen) und optional (haben Standardwerte).
REQUIRED_FIELDS = ("name", "role", "check_command", "time_limit_s", "group")
OPTIONAL_FIELDS = ("output", "expected_status", "needs_network")
KNOWN_FIELDS = frozenset(REQUIRED_FIELDS + OPTIONAL_FIELDS)


class CaseError(Exception):
    """Aufgabe nicht lesbar oder ungültig; Meldung nennt Datei und Grund."""


def load_cases(extra_dir=None) -> list[dict]:
    """Alle Aufgaben aus dem Repo, dazu die aus `zusatz` (Ordner mit privaten
    Aufgaben), nach Name sortiert.

    Jedes dict enthält alle Felder aus case.json mit eingesetzten
    Standardwerten (`erwarteter_status`="DONE", `braucht_netz`=false,
    `ausgabe`=null) und `ordner` (absoluter Path des Aufgabenordners).

    wirft AufgabenFehler (mit Datei und Grund) bei: ungültigem JSON, falschem
    Typ, unbekanntem Feld, name ungleich Ordnername, doppeltem Namen, fehlender
    brief.md oder check/check.py, nicht vorhandenem `zusatz`.
    """
    roots = [REPO_CASES]
    if extra_dir is not None:
        z = Path(extra_dir)
        if not z.is_dir():
            raise CaseError(f"{z}: Zusatz-Ordner existiert nicht")
        roots.append(z)

    cases: dict[str, dict] = {}
    for root_dir in roots:
        if not root_dir.is_dir():
            raise CaseError(f"{root_dir}: Aufgaben-Ordner existiert nicht")
        for subfolder in sorted(root_dir.iterdir()):
            if not subfolder.is_dir() or subfolder.name.startswith("."):
                continue          # lose Dateien und z. B. .git eines privaten Aufgaben-Repos
            case = _load_single(subfolder)
            age = cases.get(case["name"])
            if age is not None:
                raise CaseError(
                    f"{age['folder'] / 'case.json'}: doppelter Name "
                    f"'{case['name']}' (schon in {Path(age['folder'])})")
            cases[case["name"]] = case
    return [cases[name] for name in sorted(cases)]


def _load_single(folder: Path) -> dict:
    """Ein Aufgaben-Ordner: case.json prüfen und aufbereiten."""
    meta = folder / "case.json"
    if not meta.is_file():
        raise CaseError(f"{meta}: case.json fehlt")
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except ValueError as e:
        raise CaseError(f"{meta}: ungültiges JSON ({e})") from e
    if not isinstance(data, dict):
        raise CaseError(f"{meta}: oberste Ebene muss ein Objekt sein")

    unknown = sorted(set(data) - KNOWN_FIELDS)
    if unknown:
        raise CaseError(f"{meta}: unbekanntes Feld {', '.join(unknown)}")
    missing_keys = [f for f in REQUIRED_FIELDS if f not in data]
    if missing_keys:
        raise CaseError(f"{meta}: Pflichtfeld '{missing_keys[0]}' fehlt")

    name = data["name"]
    if not isinstance(name, str) or not NAME_PATTERN.match(name):
        raise CaseError(
            f"{meta}: 'name' muss a-z0-9- sein, höchstens 30 Zeichen (ist {name!r})")
    if name != folder.name:
        raise CaseError(f"{meta}: 'name' ist '{name}', aber der Ordner heißt '{folder.name}'")

    if not isinstance(data["role"], str) or data["role"] not in ROLES:
        raise CaseError(f"{meta}: 'rolle' muss eine von {ROLES} sein (ist {data['role']!r})")
    pb = data["check_command"]
    if pb is not None and not isinstance(pb, str):
        raise CaseError(f"{meta}: 'pruefbefehl' muss String oder null sein (ist {pb!r})")
    worker_time = data["time_limit_s"]
    if not isinstance(worker_time, int) or isinstance(worker_time, bool) or worker_time <= 0:
        raise CaseError(f"{meta}: 'zeitlimit_s' muss eine positive ganze Zahl sein (ist {worker_time!r})")
    if data["group"] not in GROUPS:
        raise CaseError(f"{meta}: 'gruppe' muss eine von {GROUPS} sein (ist {data['group']!r})")
    if "output" in data and not isinstance(data["output"], str):
        raise CaseError(f"{meta}: 'ausgabe' muss String sein (ist {data['output']!r})")
    status = data.get("expected_status", "DONE")
    if status not in STATUS_VALUES:
        raise CaseError(f"{meta}: 'erwarteter_status' muss eine von {STATUS_VALUES} sein (ist {status!r})")
    network = data.get("needs_network", False)
    if not isinstance(network, bool):
        raise CaseError(f"{meta}: 'braucht_netz' muss true/false sein (ist {network!r})")

    # Endprüfung und Auftrag müssen da sein, sonst ist die Aufgabe unbrauchbar.
    if not (folder / "brief.md").is_file():
        raise CaseError(f"{folder / 'brief.md'}: brief.md fehlt")
    if not (folder / "check" / "check.py").is_file():
        raise CaseError(f"{folder / 'check' / 'check.py'}: check/check.py fehlt")

    return {
        "name": name,
        "role": data["role"],
        "check_command": pb,
        "time_limit_s": worker_time,
        "group": data["group"],
        "output": data.get("output"),
        "expected_status": status,
        "needs_network": network,
        "folder": folder.resolve(),
    }


def final_check(case: dict, work_folder, time_limit: float = 300) -> tuple:
    """Verdeckte Endprüfung laufen lassen: (True|False|None, Begruendung).

    Startet `check.py <absoluter arbeitsordner>` mit sys.executable;
    Arbeitsverzeichnis ist ein eigener Temp-Ordner, PYTHONDONTWRITEBYTECODE=1
    (die Prüfung darf nichts in den Worker-Ordner schreiben).
    Exit 0 → True, 1 → False; bei Zeitüberschreitung wird die ganze
    Prozessgruppe beendet und False geliefert. Ein unbehandelter Python-Fehler
    in check.py endet ebenfalls mit 1, wird aber am Traceback von check.py
    selbst erkannt und ergibt None (defekte Prüfung); ein Fehler im Worker-Code
    bleibt False.
    """
    check_file = Path(case["folder"]) / "check" / "check.py"
    if not check_file.is_file():
        raise CaseError(f"{check_file}: check/check.py fehlt")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory(prefix="bench-endpruefung-") as cwd:
        proc = subprocess.Popen(
            [sys.executable, str(check_file), str(Path(work_folder).resolve())],
            cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True)
        try:
            stdout, stderr = proc.communicate(timeout=time_limit)
        except subprocess.TimeoutExpired:
            _end_process_group(proc)
            stdout, stderr = proc.communicate()
            return False, f"Zeitüberschreitung nach {time_limit}s; Prüfung beendet"
    if proc.returncode == 0:
        return True, _reason(stdout, stderr)
    if proc.returncode == 1:
        if _traceback_from_check(stderr, check_file):
            return None, f"Prüfung selbst abgestürzt (Exit 1 mit Traceback von {check_file})"
        return False, _reason(stdout, stderr)
    return None, f"Prüfung endete mit Exit-Code {proc.returncode}: {_reason(stdout, stderr)}"


def _end_process_group(proc) -> None:
    """Ganze Prozessgruppe (start_new_session) hart beenden, damit keine
    Kindprozesse der Prüfung (z. B. unittest-Subprozess) übrig bleiben."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


def _traceback_from_check(stderr: str, check_file: Path) -> bool:
    """True, wenn stderr ein unbehandeltes Python-Traceback enthält, das die
    prüfende Datei selbst nennt — dann ist die Prüfung defekt, nicht der Worker."""
    return "Traceback (most recent call last)" in stderr and str(check_file) in stderr


def _reason(stdout: str, stderr: str) -> str:
    """Kurze Begründung: letzte nicht leere Zeile von stdout, sonst stderr."""
    for text in (stdout, stderr):
        lines = [z for z in text.splitlines() if z.strip()]
        if lines:
            return lines[-1].strip()
    return "keine Ausgabe der Prüfung"


def apply_solution(case: dict, work_folder, task: str) -> None:
    """Lösung über den Worker-Ordner legen (nur für Tests).

    Kopiert den Inhalt von `solution/` über den Arbeitsordner (überschreibt
    vorhandene Dateien). Eine Datei `solution/_handoff.md` landet dabei in
    `.orchestra/<task>/handoff.md` des Arbeitsordners, nicht in dessen Wurzel.
    """
    solution = Path(case["folder"]) / "solution"
    target = Path(work_folder)
    if not solution.is_dir():
        return                      # Aufgabe ohne Lösung: nichts zu tun
    shutil.copytree(solution, target, dirs_exist_ok=True)
    handoff = target / "_handoff.md"
    if handoff.is_file():
        target_orch = target / ".orchestra" / task
        target_orch.mkdir(parents=True, exist_ok=True)
        shutil.move(str(handoff), str(target_orch / "handoff.md"))