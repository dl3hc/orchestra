#!/usr/bin/env python3
"""bench_cases — case loader of the measurement suite.

Loads the cases from `benchmark/cases/<name>/` (repo) and optionally from an
extra folder with private cases; returns per case a dict with all fields from
`case.json` (defaults applied) plus `folder` (absolute path).

Case format (fixed, see brief): `benchmark/cases/<name>/` with `brief.md`,
optionally `start_state/`, `case.json`, `check/check.py` (final check: exit 0
passed, 1 failed, otherwise defective) and `solution/`.

Python standard library only.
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

# Fields of case.json: required (must be present) and optional (have defaults).
REQUIRED_FIELDS = ("name", "role", "check_command", "time_limit_s", "group")
OPTIONAL_FIELDS = ("output", "expected_status", "needs_network")
KNOWN_FIELDS = frozenset(REQUIRED_FIELDS + OPTIONAL_FIELDS)


class CaseError(Exception):
    """Case unreadable or invalid; message names the file and reason."""


def load_cases(extra_dir=None) -> list[dict]:
    """All cases from the repo, plus those from `extra_dir` (folder with private
    cases), sorted by name.

    Each dict contains all fields from case.json with the defaults applied
    (`expected_status`="DONE", `needs_network`=false, `output`=null) and
    `folder` (absolute path of the case folder).

    Raises CaseError (with file and reason) on: invalid JSON, wrong type, unknown
    field, name not equal to folder name, duplicate name, missing brief.md or
    check/check.py, missing `extra_dir`.
    """
    roots = [REPO_CASES]
    if extra_dir is not None:
        z = Path(extra_dir)
        if not z.is_dir():
            raise CaseError(f"{z}: extra folder does not exist")
        roots.append(z)

    cases: dict[str, dict] = {}
    for root_dir in roots:
        if not root_dir.is_dir():
            raise CaseError(f"{root_dir}: cases folder does not exist")
        for subfolder in sorted(root_dir.iterdir()):
            if not subfolder.is_dir() or subfolder.name.startswith("."):
                continue          # stray files and e.g. .git of a private case repo
            case = _load_single(subfolder)
            age = cases.get(case["name"])
            if age is not None:
                raise CaseError(
                    f"{age['folder'] / 'case.json'}: duplicate name "
                    f"'{case['name']}' (already in {Path(age['folder'])})")
            cases[case["name"]] = case
    return [cases[name] for name in sorted(cases)]


def _load_single(folder: Path) -> dict:
    """One case folder: validate and normalize case.json."""
    meta = folder / "case.json"
    if not meta.is_file():
        raise CaseError(f"{meta}: case.json missing")
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except ValueError as e:
        raise CaseError(f"{meta}: invalid JSON ({e})") from e
    if not isinstance(data, dict):
        raise CaseError(f"{meta}: top level must be an object")

    unknown = sorted(set(data) - KNOWN_FIELDS)
    if unknown:
        raise CaseError(f"{meta}: unknown field {', '.join(unknown)}")
    missing_keys = [f for f in REQUIRED_FIELDS if f not in data]
    if missing_keys:
        raise CaseError(f"{meta}: required field '{missing_keys[0]}' missing")

    name = data["name"]
    if not isinstance(name, str) or not NAME_PATTERN.match(name):
        raise CaseError(
            f"{meta}: 'name' must be a-z0-9-, at most 30 characters (is {name!r})")
    if name != folder.name:
        raise CaseError(f"{meta}: 'name' is '{name}', but the folder is named '{folder.name}'")

    if not isinstance(data["role"], str) or data["role"] not in ROLES:
        raise CaseError(f"{meta}: 'role' must be one of {ROLES} (is {data['role']!r})")
    pb = data["check_command"]
    if pb is not None and not isinstance(pb, str):
        raise CaseError(f"{meta}: 'check_command' must be a string or null (is {pb!r})")
    worker_time = data["time_limit_s"]
    if not isinstance(worker_time, int) or isinstance(worker_time, bool) or worker_time <= 0:
        raise CaseError(f"{meta}: 'time_limit_s' must be a positive integer (is {worker_time!r})")
    if data["group"] not in GROUPS:
        raise CaseError(f"{meta}: 'group' must be one of {GROUPS} (is {data['group']!r})")
    if "output" in data and not isinstance(data["output"], str):
        raise CaseError(f"{meta}: 'output' must be a string (is {data['output']!r})")
    status = data.get("expected_status", "DONE")
    if status not in STATUS_VALUES:
        raise CaseError(f"{meta}: 'expected_status' must be one of {STATUS_VALUES} (is {status!r})")
    network = data.get("needs_network", False)
    if not isinstance(network, bool):
        raise CaseError(f"{meta}: 'needs_network' must be true/false (is {network!r})")

    # Final check and brief must be present, otherwise the case is unusable.
    if not (folder / "brief.md").is_file():
        raise CaseError(f"{folder / 'brief.md'}: brief.md missing")
    if not (folder / "check" / "check.py").is_file():
        raise CaseError(f"{folder / 'check' / 'check.py'}: check/check.py missing")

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
    """Run the hidden final check: (True|False|None, reason).

    Starts `check.py <absolute work folder>` with sys.executable; the working
    directory is its own temp folder, PYTHONDONTWRITEBYTECODE=1 (the check must
    not write anything into the worker folder). Exit 0 → True, 1 → False; on
    timeout the whole process group is killed and False is returned. An
    unhandled Python error in check.py also ends with 1, but is recognized via
    the traceback from check.py itself and yields None (defective check); an
    error in the worker code stays False.
    """
    check_file = Path(case["folder"]) / "check" / "check.py"
    if not check_file.is_file():
        raise CaseError(f"{check_file}: check/check.py missing")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory(prefix="bench-final-check-") as cwd:
        proc = subprocess.Popen(
            [sys.executable, str(check_file), str(Path(work_folder).resolve())],
            cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True)
        try:
            stdout, stderr = proc.communicate(timeout=time_limit)
        except subprocess.TimeoutExpired:
            _end_process_group(proc)
            stdout, stderr = proc.communicate()
            return False, f"timeout after {time_limit}s; check terminated"
    if proc.returncode == 0:
        return True, _reason(stdout, stderr)
    if proc.returncode == 1:
        if _traceback_from_check(stderr, check_file):
            return None, f"the check itself crashed (exit 1 with traceback from {check_file})"
        return False, _reason(stdout, stderr)
    return None, f"check ended with exit code {proc.returncode}: {_reason(stdout, stderr)}"


def _end_process_group(proc) -> None:
    """Kill the whole process group (start_new_session) so that no child
    processes of the check (e.g. a unittest subprocess) remain."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


def _traceback_from_check(stderr: str, check_file: Path) -> bool:
    """True if stderr contains an unhandled Python traceback naming the checking
    file itself — then the check is defective, not the worker."""
    return "Traceback (most recent call last)" in stderr and str(check_file) in stderr


def _reason(stdout: str, stderr: str) -> str:
    """Short reason: last non-empty line of stdout, else stderr."""
    for text in (stdout, stderr):
        lines = [z for z in text.splitlines() if z.strip()]
        if lines:
            return lines[-1].strip()
    return "no output from the check"


def apply_solution(case: dict, work_folder, task: str) -> None:
    """Apply the solution onto the worker folder (tests only).

    Copies the contents of `solution/` onto the work folder (overwrites existing
    files). A file `solution/_handoff.md` ends up in `.orchestra/<task>/handoff.md`
    of the work folder, not in its root.
    """
    solution = Path(case["folder"]) / "solution"
    target = Path(work_folder)
    if not solution.is_dir():
        return                      # case without solution: nothing to do
    shutil.copytree(solution, target, dirs_exist_ok=True)
    handoff = target / "_handoff.md"
    if handoff.is_file():
        target_orch = target / ".orchestra" / task
        target_orch.mkdir(parents=True, exist_ok=True)
        shutil.move(str(handoff), str(target_orch / "handoff.md"))