"""Benchmark run via `orchestra run` (bench_suite.py run).

Each repetition gets a fresh worker folder from `start_state/`, runs with its own
ORCHESTRA_STATE_DIR and is afterwards rated by a final_check outside the worker folder.
Case format, loader and final_check: tools/bench_cases.py.

Layout in DIR/<round>/: round.json, state/ (run_log), work/<case>-<number>/.

GPU protection: This state has its own worker slots. So during every repetition the benchmark
holds all slots of the real state; normal workers wait and get their turn between two
repetitions. HERDR_ENV=0 is required: A Herdr pane does not inherit the environment; the
worker would use the real state and wait there for the slot held by the benchmark.

Anything not measured is None (JSON: null), never 0. Python standard library only.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import task_control
import bench_cases
import models
import orch_config
import run_log
import run_report

FORMAT = 1
ROUND_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,60}$")


class RunError(Exception):
    """The benchmark itself failed (not the case)."""


class Cancelled(BaseException):
    """Signal to the benchmark; BaseException so no `except Exception` swallows it."""


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------
def _git(folder, *args):
    r = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def check_target_folder(dir_: Path) -> None:
    """In a Git work tree the worker would see foreign files; in the Orchestra repo, the solutions."""
    present = dir_
    while not present.exists():
        present = present.parent
    if (_git(present, "rev-parse", "--is-inside-work-tree") == "true"
            or dir_.is_relative_to(Path(__file__).resolve().parents[1])):
        raise RunError(f"{dir_} lies in a Git work tree; choose a result folder outside")


def orchestra_state(orchestra: str) -> str | None:
    """Commit of the Orchestra actually measured, with a suffix for uncommitted changes."""
    path = shutil.which(orchestra)
    if not path:
        raise RunError(f"orchestra not found: {orchestra}")
    repo = Path(path).resolve().parent
    commit = _git(repo, "rev-parse", "HEAD")
    return commit + "-modified" if commit and _git(repo, "status", "--porcelain") else commit


def read_opencode_config(path: str | None) -> str | None:
    """Text of an OpenCode config that overrides the installed one for this round only."""
    if path is None:
        return None
    try:
        text = Path(path).read_text(encoding="utf-8")
        if not isinstance(json.loads(text), dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError) as exc:
        raise RunError(f"--opencode-config {path}: {exc}") from exc
    return text


def measurement_env(orchestra: str, role: str | None, opencode_config: str | None, model: str | None = None) -> dict:
    setting = orch_config.load_config(None)
    name_list = [n for n in orch_config.SCHEMA if n == "workers.model" or re.fullmatch(r"workers\.roles\.\w+\.model", n)]
    return {"orchestra": orchestra_state(orchestra),
            "models": {n: orch_config.validate(setting, n) for n in name_list},
            "context": orch_config.validate(setting, "workers.context"),
            "max_compactions": orch_config.validate(setting, "workers.max_compactions"),
            "forced_role": role,
            "opencode_config": json.loads(opencode_config) if opencode_config else None,
            **({"model": models.resolve(setting, model).id} if model else {})}


def case_state(case: dict) -> str:
    """Checksum of the case folder: changed cases are no longer comparable."""
    h = hashlib.sha256()
    for path in sorted(p for p in case["folder"].rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        h.update(str(path.relative_to(case["folder"])).encode() + b"\0" + path.read_bytes() + b"\0")
    return h.hexdigest()[:16]


@contextlib.contextmanager
def real_slots(state_dir: str):
    """Hold all worker slots of the real state; waits while normal work is running."""
    folder = Path(state_dir) / "slots"
    folder.mkdir(parents=True, exist_ok=True)
    numbers = [int(p.name[5:]) for p in folder.glob("slot-*") if p.name[5:].isdigit()]
    count = max([orch_config.validate(orch_config.load_config(None), "workers.max_parallel"), *numbers])
    handles, reported = [], False
    try:
        for i in range(1, count + 1):   # fixed order: two benchmarks do not lock each other out
            fd = os.open(folder / f"slot-{i}", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o666)
            handles.append(fd)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if not reported:
                        print("bench: waiting for the running workers to finish", file=sys.stderr, flush=True)
                        reported = True
                    time.sleep(0.5)
        yield
    finally:
        for fd in handles:
            os.close(fd)


# ---------------------------------------------------------------------------
# A repetition
# ---------------------------------------------------------------------------
def create_work_folder(case: dict, target: Path, opencode_config: str | None) -> None:
    target.mkdir(parents=True)
    source_dir = case["folder"] / "start_state"
    if source_dir.is_dir():
        shutil.copytree(source_dir, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    for cmd in (["init", "-q"], ["add", "-A"],
                ["-c", "user.name=bench-suite", "-c", "user.email=bench@localhost",
                 "commit", "-q", "--allow-empty", "-m", "start_state"]):
        r = subprocess.run(["git", "-C", str(target), *cmd], capture_output=True, text=True)
        if r.returncode != 0:
            raise RunError(f"git {cmd[0]} in {target}: {r.stderr.strip()}")
    # Not in .gitignore: that belongs to the worker's project.
    with open(target / ".git" / "info" / "exclude", "a", encoding="utf-8") as fh:
        fh.write(".orchestra/\n")
        if opencode_config:
            # A project file, not the environment: OpenCode's background service ignores our environment.
            if (target / "opencode.jsonc").exists():
                raise RunError(f"{case['name']} has its own opencode.jsonc, --opencode-config would replace it")
            (target / "opencode.jsonc").write_text(opencode_config, encoding="utf-8")
            fh.write("/opencode.jsonc\n")


def worker_alive(task: str, folder: Path) -> bool:
    pid = run_report.old_pid_of(str(folder / ".orchestra" / task))
    return task_control.belongs_to(pid, "run_worker.py", task, str(folder))


def stop_worker(orchestra: str, task: str, folder: Path, env: dict) -> None:
    """Stop supervisor and worker. If one remains, the benchmark must not keep measuring."""
    if not (folder / ".orchestra" / task).is_dir():
        return
    subprocess.run([orchestra, "cancel", task], cwd=folder, env=env, capture_output=True, start_new_session=True)
    if worker_alive(task, folder):
        raise RunError(f"worker {task} cannot be stopped")


def attempts_of(state: Path, task: str, since_ms: int) -> list[dict]:
    events, damaged = run_log.read_events(str(state))
    if damaged:
        raise RunError(f"{run_log.log_path(str(state))}: {damaged} damaged line(s), measurements incomplete")
    return [v for v in run_log.merge(events)
            if v.get("task") == task and (v.get("start_ms") or 0) >= since_ms]


def total_of(values: list) -> float | int | None:
    """If a value is missing the sum is not measurable; with no values it is 0 (nothing incurred)."""
    return None if any(not isinstance(w, (int, float)) for w in values) else sum(values)


def compactions_of(attempt: dict):
    """run_worker reports 0 even when the OpenCode database was unreadable; then max_context is missing."""
    return attempt.get("compactions") if attempt.get("max_context") is not None else None


def rate(case: dict, status: str, attempts: list[dict], statuses: dict,
            final_check: bool | None, explanation: str) -> dict:
    """Measurements of one repetition. statuses: attempt statuses from before the cleanup."""
    expected = case["expected_status"]

    def lost(v):
        s = statuses.get(v["id"], v.get("status"))
        open_question = s == "BLOCKED" and expected == "BLOCKED" and v.get("reason") != "compaction_limit"
        return s != "DONE" and not open_question

    if status != expected or final_check is False:
        at_end = False
    else:
        at_end = final_check   # None: check broken, not measurable
    return {"status": status, "final_check": final_check, "explanation": explanation,
            "accepted_at_end": at_end,
            "accepted_first_try": at_end if len(attempts) == 1 else (None if at_end is None else False),
            "attempts": len(attempts),
            "worker_time_s": total_of([v.get("duration_s") for v in attempts]),
            "lost_time_s": total_of([v.get("duration_s") for v in attempts if lost(v)]),
            "compactions": total_of([compactions_of(v) for v in attempts])}


def repetition(case: dict, number: int, round_: Path, orchestra: str,
                 role: str | None, time_limit: int | None, opencode_config: str | None, model: str | None = None) -> dict:
    task = f"{case['name']}-{number}"
    folder, state = round_ / "work" / task, round_ / "state"
    env = dict(os.environ, ORCHESTRA_STATE_DIR=str(state), HERDR_ENV="0", PWD=str(folder))
    env.pop("OLDPWD", None)
    if folder.exists():   # Leftover from an aborted benchmark
        stop_worker(orchestra, task, folder, env)
        shutil.rmtree(folder)
    create_work_folder(case, folder, opencode_config)
    role = role or case["role"]
    cmd = [orchestra, "run", role, task, f"@{case['folder'] / 'brief.md'}",
           "--timeout", str(time_limit or case["time_limit_s"])]
    if model:
        cmd += ["--model", model]
    if case["check_command"]:
        cmd += ["--check", case["check_command"]]
    if case["output"]:
        cmd += ["--output", case["output"]]
    begin_ms, start = int(time.time() * 1000), time.monotonic()
    # Own session: Ctrl-C hits only the benchmark, which then shuts down in an orderly way. No subprocess.run: that
    # would kill the supervisor first on a signal and leave the worker or acceptance orphaned.
    proc = subprocess.Popen(cmd, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        messages = proc.communicate()[1]
        duration = time.monotonic() - start
        statuses = {v["id"]: v.get("status") for v in attempts_of(state, task, begin_ms)}
    finally:
        stop_worker(orchestra, task, folder, env)   # after TIMEOUT the worker would otherwise keep running
        if proc.poll() is None:                # signal before the run has been recorded
            proc.kill()
            proc.wait()
            stop_worker(orchestra, task, folder, env)
    attempts = attempts_of(state, task, begin_ms)   # only now is the duration of a TIMEOUT final too
    run_call = run_report.read_run_json(run_report.run_json_path(str(folder), task)) or {}
    if not attempts or run_call.get("status") not in run_report.STATUS_EXIT:
        reason = (messages.strip().splitlines() or ["no message"])[-1]
        raise RunError(f"{task}: worker not started or run incomplete (exit {proc.returncode}): {reason}")
    checked, explanation = bench_cases.final_check(case, folder)
    return {"case": case["name"], "case_state": case_state(case), "group": case["group"],
            "role": role, "number": number,
            **rate(case, run_call["status"], attempts, statuses, checked, explanation),
            "total_duration_s": duration}


# ---------------------------------------------------------------------------
# Round
# ---------------------------------------------------------------------------
def save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_result(path: Path) -> dict:
    """Read round.json; raise RunError on foreign or broken content."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RunError(f"{path} not readable: {exc}") from exc
    if (not isinstance(data, dict) or data.get("format") != FORMAT
            or not isinstance(data.get("repetitions"), list) or not isinstance(data.get("environment"), dict)):
        raise RunError(f"{path} is not a benchmark result in format {FORMAT}")
    return data


def select_cases(extra_dir: str | None, group: str, only: str | None) -> list[dict]:
    cases = [a for a in bench_cases.load_cases(extra_dir) if group in ("all", a["group"])]
    if only:
        name_list = {n.strip() for n in only.split(",") if n.strip()}
        unknown = name_list - {a["name"] for a in cases}
        if unknown:
            raise RunError(f"unknown case in this selection: {', '.join(sorted(unknown))}")
        cases = [a for a in cases if a["name"] in name_list]
    if not cases:
        raise RunError("no case selected")
    return cases


@contextlib.contextmanager
def _signals():
    def on_stop_signal(signum, _frame):
        for s in previous:   # a second signal must not interrupt the cleanup
            signal.signal(s, signal.SIG_IGN)
        raise Cancelled(signum)
    previous = {}
    if threading.current_thread() is threading.main_thread():
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            previous[s] = signal.signal(s, on_stop_signal)
    try:
        yield
    finally:
        for s, old in previous.items():
            signal.signal(s, old)


def execute_round(args) -> int:
    dir_ = Path(args.dir).resolve()
    if not ROUND_OK.match(args.round):
        raise RunError(f"invalid round {args.round!r} (letters, digits, . _ -)")
    cases = select_cases(args.cases, args.group, args.only)
    check_target_folder(dir_)
    orchestra = shutil.which(os.environ.get("ORCHESTRA_BIN", "orchestra")) or ""
    opencode_config = read_opencode_config(args.opencode_config)
    environment = measurement_env(orchestra, args.role, opencode_config, args.model)
    round_, real_state = dir_ / args.round, run_log.state_dir()
    (round_ / "state").mkdir(parents=True, exist_ok=True)
    path = round_ / "round.json"
    with open(round_ / "lock", "w") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunError(f"round {args.round} is already running") from None
        if path.exists():
            data = load_result(path)
            if data["environment"] != environment:
                raise RunError(f"round {args.round} was started with a different Orchestra state or different "
                                 "settings; choose a new --round")
        else:
            data = {"format": FORMAT, "round": args.round, "start": run_log._iso(int(time.time() * 1000)),
                     "environment": environment, "repetitions": []}
            save(path, data)
        finished = {(w["case"], w["number"]): w["case_state"] for w in data["repetitions"]}
        for a in cases:
            if any(name == a["name"] and state_id != case_state(a) for (name, _), state_id in finished.items()):
                raise RunError(f"case {a['name']} changed since the round started; choose a new --round")
        errors = 0
        # In turn instead of case by case: server fluctuations then hit all cases.
        for number in range(1, args.repetitions + 1):
            for a in cases:
                if (a["name"], number) in finished:
                    continue
                try:
                    with real_slots(real_state):
                        w = repetition(a, number, round_, orchestra, args.role, args.timeout, opencode_config, args.model)
                except RunError as exc:
                    print(f"ERROR: {exc}", file=sys.stderr, flush=True)
                    errors += 1
                    if worker_alive(f"{a['name']}-{number}", round_ / "work" / f"{a['name']}-{number}"):
                        return 1   # otherwise two workers would compute at the same time
                    continue
                data["repetitions"].append(w)
                save(path, data)
                if w["final_check"] is None:
                    errors += 1
                word = {True: "OK", False: "NOT PASSED", None: "CHECK BROKEN"}[w["accepted_at_end"]]
                print(f"{word} {a['name']}-{number}: {w['status']}, {w['attempts']} attempt(s), {w['explanation']}",
                      flush=True)
    print(f"Result: {path}")
    return 1 if errors else 0


def cmd_run(args) -> int:
    try:
        with _signals():
            return execute_round(args)
    except (RunError, bench_cases.CaseError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Cancelled as exc:
        print("bench: aborted; the same invocation continues the round", file=sys.stderr)
        return 128 + exc.args[0]
