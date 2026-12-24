"""Tests für den Benchmark-Lauf (tools/bench_run.py) mit echtem bin/orchestra und OpenCode-Attrappe.

Ohne GPU, Netz und Herdr. Jeder Test hat ein eigenes HOME und einen eigenen „echten“ Zustandsordner.
"""
import fcntl
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TOOLS = REPO / "tools"
sys.path.insert(0, str(TOOLS))
import bench_cases  # noqa: E402
import bench_run  # noqa: E402

# Verhalten steht als Python-Code in FAKE_CODE; `task`, `name`, `n` (Aufrufnummer) sind gesetzt.
FAKE = f'''#!{sys.executable}
import os, sys, time, json, shutil, subprocess
from pathlib import Path
sys.path.insert(0, {str(TOOLS)!r})
task = sys.argv[sys.argv.index("--title") + 1]
name = task.rsplit("-", 1)[0]
aufrufe = Path(os.environ["FAKE_CALLS"])
with open(aufrufe, "a") as fh:
    fh.write(task + "\\n")
n = aufrufe.read_text().splitlines().count(task)
status = "DONE"
exec(os.environ.get("FAKE_CODE", ""))
print(f"ORCHESTRA_{{status}} {{task}}")
'''


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


class World:
    def __init__(self, tmp):
        self.tmp, self.dir, self.state = tmp, tmp / "bench", tmp / "echt"
        self.calls_file, self.private = tmp / "calls_file", tmp / "private"
        self.private.mkdir()
        bin_ = tmp / "home" / ".local" / "bin"
        bin_.mkdir(parents=True)
        for name, text in (("opencode", FAKE), ("herdr", f"#!/bin/sh\necho x >> {tmp}/herdr-aufrufe\n")):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("ORCHESTRA_", "HERDR_", "CLAUDE_"))}
        self.env.update(HOME=str(tmp / "home"), PATH=f"{bin_}{os.pathsep}{os.environ['PATH']}",
                        ORCHESTRA_BIN=str(REPO / "bin" / "orchestra"), ORCHESTRA_STATE_DIR=str(self.state),
                        ORCHESTRA_ENV=str(tmp / "keine.env"), ORCHESTRA_OPENCODE_DB=str(tmp / "opencode.db"),
                        ORCHESTRA_POLL="1", FAKE_CALLS=str(self.calls_file), HERDR_ENV="0")

    def case(self, name="probe", check_code="sys.exit(0 if (w / 'finished').exists() else 1)", **field_names):
        folder = self.private / name
        for part in ("start_state", "check", "solution"):
            (folder / part).mkdir(parents=True)
        (folder / "brief.md").write_text("# Auftrag\nLege die Datei `finished` an.\n")
        (folder / "start_state" / "alt.txt").write_text("unverändert\n")
        (folder / "solution" / "finished").write_text("GEHEIM-LOESUNG\n")
        (folder / "check" / "check.py").write_text(
            f"import sys\nfrom pathlib import Path\n# GEHEIM-PRUEFUNG\nw = Path(sys.argv[1])\n{check_code}\n")
        (folder / "case.json").write_text(json.dumps(
            {"name": name, "role": "coder", "check_command": None, "time_limit_s": 60, "group": "open", **field_names}))
        return folder

    def command(self, *args, only="probe"):
        selection = ["--only", only] if only else []
        return [sys.executable, str(TOOLS / "bench_suite.py"), "run", str(self.dir), "--round", "r",
                "--cases", str(self.private), *selection, *map(str, args)]

    def run_call(self, *args, code="", only="probe", **env):
        return subprocess.run(self.command(*args, only=only), env=dict(self.env, FAKE_CODE=code, **env),
                              cwd=self.tmp, capture_output=True, text=True, timeout=300)

    def launch(self, *args, code=""):
        return subprocess.Popen(self.command(*args), env=dict(self.env, FAKE_CODE=code), cwd=self.tmp,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)

    def values(self):
        return json.loads((self.dir / "r" / "round.json").read_text())["repetitions"]

    def call_count(self):
        return len(self.calls_file.read_text().splitlines()) if self.calls_file.exists() else 0

    def leftovers(self):
        """Prozesse, die noch in einem Worker-Ordner dieses Tests arbeiten."""
        found = []
        for p in Path("/proc").glob("[0-9]*"):
            try:
                if os.readlink(p / "cwd").startswith(str(self.dir)):
                    found.append((p / "cmdline").read_bytes())
            except OSError:
                pass
        return found


def wait_for_condition(condition, seconds=20):
    ende = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < ende, "Zeit abgelaufen"
        time.sleep(0.05)


def is_free(path):
    with open(path, "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False


DONE = "Path('finished').write_text('x')"


# --- Ablauf ---------------------------------------------------------------------------------------
def test_all_repo_cases_multiple_times(world):
    """Mit der Musterlösung besteht jede Aufgabe; neue Aufgaben laufen hier automatisch mit."""
    cases = {a["name"]: a["expected_status"] for a in bench_cases.load_cases()}
    code = ("import bench_cases\n"
            "a = next(x for x in bench_cases.load_cases() if x['name'] == name)\n"
            "bench_cases.apply_solution(a, '.', task)\n"
            "status = a['expected_status']")
    r = world.run_call("--repetitions", 2, code=code, only=None)
    assert r.returncode == 0, r.stdout + r.stderr
    values = world.values()
    assert sorted((w["case"], w["number"]) for w in values) == sorted((n, i) for n in cases for i in (1, 2))
    assert all(w["accepted_at_end"] and w["accepted_first_try"] for w in values), r.stdout
    assert all(w["status"] == cases[w["case"]] and w["lost_time_s"] == 0 for w in values)


def test_every_repetition_starts_fresh(world):
    world.case()
    code = ("assert not Path('spur').exists() and Path('alt.txt').read_text() == 'unverändert\\n'\n"
            "Path('spur').write_text('x'); Path('alt.txt').write_text('geändert')\n" + DONE)
    assert world.run_call("--repetitions", 3, code=code).returncode == 0
    assert [w["accepted_first_try"] for w in world.values()] == [True] * 3


SEARCH = """
geheim = ["GEHEIM-LOESUNG", "GEHEIM-PRUEFUNG", os.environ["FAKE_PRIVATE"]]
texte = [" ".join(sys.argv)] + [f"{k}={v}" for k, v in os.environ.items() if not k.startswith("FAKE_")]
texte += [str(p) for p in Path(".").rglob("*")]
texte += [p.read_text(errors="replace") for p in Path(".").rglob("*") if p.is_file()]
texte.append(subprocess.run(["git", "log", "-p", "--all"], capture_output=True, text=True).stdout)
Path(os.environ["FAKE_FIND"]).write_text(json.dumps([g for g in geheim if any(g in t for t in texte)]))
"""


@pytest.mark.parametrize("previous, expected", [
    ("", 0),
    ("shutil.copytree(os.environ['FAKE_PRIVATE'] + '/probe', 'leck')", 2),   # Gegenprobe: die Suche schlägt an
])
def test_solution_check_code_and_case_path_do_not_reach_worker(world, previous, expected):
    world.case(check_command="true", output="alt.txt")
    fund = world.tmp / "found"
    r = world.run_call("--repetitions", 1, code=previous + "\n" + SEARCH, FAKE_PRIVATE=str(world.private), FAKE_FIND=str(fund))
    assert r.returncode == 0, r.stderr
    assert len(json.loads(fund.read_text())) == expected
    assert world.values()[0]["accepted_at_end"] is False   # sichtbare Abnahme grün, Endprüfung nicht


# --- Trennung vom normalen Betrieb ----------------------------------------------------------------
def test_own_run_log_and_no_herdr(world):
    world.case()
    assert world.run_call("--repetitions", 1, code=DONE, HERDR_ENV="1").returncode == 0
    assert not (world.state / "runs.jsonl").exists()
    assert (world.dir / "r" / "state" / "runs.jsonl").exists()
    assert not (world.tmp / "herdr-aufrufe").exists()


def test_waits_for_normal_workers_and_then_holds_all_slots(world):
    world.case()
    slots = world.state / "slots"
    slots.mkdir(parents=True)
    (slots / "slot-2").touch()      # aus einer Zeit mit zwei erlaubten Workern
    with open(slots / "slot-1", "w") as occupied:
        fcntl.flock(occupied, fcntl.LOCK_EX)
        resume_file = world.tmp / "resume_file"
        p = world.launch("--repetitions", 1,
                        code=f"while not os.path.exists({str(resume_file)!r}): time.sleep(0.05)\n" + DONE)
        time.sleep(2)
        assert world.call_count() == 0
    wait_for_condition(lambda: world.call_count() == 1)
    assert not is_free(slots / "slot-1") and not is_free(slots / "slot-2")
    resume_file.touch()
    output = p.communicate(timeout=60)[0]
    assert p.returncode == 0 and "wartet" in output
    assert is_free(slots / "slot-1") and is_free(slots / "slot-2")


# --- Abbruch --------------------------------------------------------------------------------------
def test_time_limit_is_a_failure_and_leaves_no_worker_behind(world):
    world.case()
    r = world.run_call("--repetitions", 1, "--timeout", 2, code="time.sleep(120)")
    assert r.returncode == 0, r.stderr
    w = world.values()[0]
    assert (w["status"], w["accepted_at_end"]) == ("TIMEOUT", False)
    assert w["lost_time_s"] is None or w["lost_time_s"] > 1
    assert world.leftovers() == []


def test_signal_cleans_up_and_same_invocation_resumes(world):
    world.case()
    p = world.launch("--repetitions", 2, code=DONE + "\nif task.endswith('-2'): time.sleep(120)")
    wait_for_condition(lambda: world.call_count() == 2)
    p.send_signal(signal.SIGTERM)
    p.communicate(timeout=60)
    assert p.returncode == 128 + signal.SIGTERM
    assert not [c for c in world.leftovers() if b"opencode" in c or b"run_worker" in c or b"run_report" in c]
    assert is_free(world.state / "slots" / "slot-1")
    wait_for_condition(lambda: world.leftovers() == [], 10)   # `orchestra wait` merkt erst beim nächsten Nachsehen, dass Schluss ist
    assert [w["number"] for w in world.values()] == [1]
    assert world.run_call("--repetitions", 2, code=DONE).returncode == 0
    assert [w["number"] for w in world.values()] == [1, 2]
    assert world.calls_file.read_text().split() == ["probe-1", "probe-2", "probe-2"]


# --- Bewertung ------------------------------------------------------------------------------------
def test_rework_does_not_count_as_first_attempt(world):
    world.case(check_command="test -e finished")
    assert world.run_call("--repetitions", 1, code=f"if n == 2: {DONE}").returncode == 0
    w = world.values()[0]
    assert (w["attempts"], w["accepted_at_end"], w["accepted_first_try"]) == (2, True, False)
    assert w["lost_time_s"] == 0


@pytest.mark.parametrize("expected, reported, accepted, lost", [
    ("BLOCKED", "BLOCKED", True, False),
    ("BLOCKED", "DONE", False, False),
    ("DONE", "BLOCKED", False, True),
])
def test_question(world, expected, reported, accepted, lost):
    world.case(expected_status=expected)
    assert world.run_call("--repetitions", 1, code=f"{DONE}\ntime.sleep(0.3)\nstatus = {reported!r}").returncode == 0
    w = world.values()[0]
    assert (w["status"], w["accepted_at_end"], w["lost_time_s"] > 0) == (reported, accepted, lost)


def test_broken_final_check_is_none_and_an_error(world):
    world.case(check_code="raise RuntimeError('kaputt')")
    r = world.run_call("--repetitions", 1, code=DONE)
    assert r.returncode == 1 and "PRÜFUNG DEFEKT" in r.stdout
    assert world.values()[0]["accepted_at_end"] is None and world.values()[0]["accepted_first_try"] is None


@pytest.mark.parametrize("with_db, expected", [(False, None), (True, 1)])
def test_compactions_only_with_readable_database(world, with_db, expected):
    world.case()
    if with_db:
        con = sqlite3.connect(world.tmp / "opencode.db")
        con.execute("CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT, directory TEXT, time_created INTEGER)")
        con.execute("CREATE TABLE session_message (session_id TEXT, type TEXT, data TEXT)")
        con.commit()
        con.close()
    code = DONE + """
if os.path.exists(os.environ["ORCHESTRA_OPENCODE_DB"]):
    import sqlite3
    con = sqlite3.connect(os.environ["ORCHESTRA_OPENCODE_DB"])
    con.execute("INSERT INTO session_v2 VALUES ('s', NULL, ?, ?, ?)", (task, os.getcwd(), int(time.time() * 1000)))
    con.execute("INSERT INTO session_message VALUES ('s', 'compaction', '{}')")
    con.execute("INSERT INTO session_message VALUES ('s', 'assistant', ?)", (json.dumps({"tokens": {"input": 9}}),))
    con.commit()
"""
    assert world.run_call("--repetitions", 1, code=code).returncode == 0
    assert world.values()[0]["compactions"] == expected


def test_missing_duration_makes_sum_none():
    assert bench_run.total_of([1.5, None]) is None and bench_run.total_of([]) == 0
    attempts = [{"id": "a", "status": "FAILED", "compactions": 1, "max_context": 9},
                {"id": "b", "status": "DONE", "duration_s": 5, "compactions": 0, "max_context": 9}]
    w = bench_run.rate({"expected_status": "DONE"}, "DONE", attempts, {}, True, "")
    assert (w["worker_time_s"], w["lost_time_s"], w["compactions"]) == (None, None, 1)


def test_compaction_limit_is_not_a_question():
    v = {"id": "a", "status": "BLOCKED", "duration_s": 7, "reason": "compaction_limit"}
    assert bench_run.rate({"expected_status": "BLOCKED"}, "BLOCKED", [v], {}, False, "")["lost_time_s"] == 7


# --- Falsche Aufrufe starten keinen Worker ----------------------------------------------------------
def test_wrong_calls(world):
    world.case()
    assert world.run_call("--repetitions", 0).returncode == 2
    assert "unbekannte Aufgabe" in world.run_call(only="gibt-es-nicht").stderr
    subprocess.run(["git", "init", "-q", str(world.tmp / "repo")], check=True)
    world.dir = world.tmp / "repo" / "bench"
    assert "Git-Arbeitsbaum" in world.run_call().stderr
    assert world.call_count() == 0


def test_resume_with_modified_case_or_different_model(world):
    folder = world.case()
    assert world.run_call("--repetitions", 1, code=DONE).returncode == 0
    r = world.run_call("--repetitions", 2, code=DONE, ORCHESTRA_MAX_COMPACTIONS="7")
    assert r.returncode == 1 and "anderen" in r.stderr
    (folder / "brief.md").write_text("anders\n")
    r = world.run_call("--repetitions", 2, code=DONE)
    assert r.returncode == 1 and "geändert" in r.stderr
    assert world.call_count() == 1


def test_opencode_config_applies_to_this_round_only(world):
    world.case()
    config = world.tmp / "override.json"
    config.write_text('{"compaction": {"buffer": "30%"}}')
    code = DONE + "\nassert json.loads(Path('opencode.jsonc').read_text())['compaction']['buffer'] == '30%'\n" \
                    "assert not subprocess.run(['git', 'status', '--porcelain', 'opencode.jsonc'], " \
                    "capture_output=True, text=True).stdout"
    r = world.run_call("--repetitions", 1, "--opencode-config", config, code=code)
    assert r.returncode == 0 and world.values()[0]["accepted_first_try"], r.stderr
    recorded = json.loads((world.dir / "r" / "round.json").read_text())["environment"]["opencode_config"]
    assert recorded == {"compaction": {"buffer": "30%"}}
    config.write_text("[broken")
    assert world.run_call("--opencode-config", config).returncode == 1
    assert world.run_call("--repetitions", 2).returncode == 1   # round was started with an override
    assert world.call_count() == 1
