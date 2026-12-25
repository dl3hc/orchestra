"""Teams: checking team.json, expanding results, running with a fake worker program, scout and split."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import orch_config
import team

BIN = str(REPO / "bin" / "orchestra")

# Runs the shell code from $HOME/do/<task> (or a prefix of the task name), then reports DONE.
FAKE = r"""#!/usr/bin/env bash
prev=""; for a in "$@"; do [ "$prev" = --title ] && task="$a"; prev="$a"; done
echo "start $task" >> "$HOME/order"
cp ".orchestra/$task/task.md" "$HOME/brief-$task"
name="$task"; while [ -n "$name" ] && [ ! -f "$HOME/do/$name" ]; do name="${name%?}"; done
end=DONE; export dir=".orchestra/$task"
[ -z "$name" ] || . "$HOME/do/$name"
sleep 0.2
echo "end $task" >> "$HOME/order"
echo "ORCHESTRA_$end $task"
"""


def worker(name, **fields):
    return {"name": name, "profile": "write", "brief": "Do it.", "check": "test -d .", **fields}


def a_team(*workers, **fields):
    return {"name": "t", "goal": "The goal.", "workers": list(workers), **fields}


EXPLORE = worker("explore", profile="read", result="places.json", fields={"file": "text", "line": "number"})


@pytest.fixture
def config(tmp_path):
    return orch_config.load_config(env={"ORCHESTRA_ENV": str(tmp_path / "x"), "ORCHESTRA_CONFIG": str(tmp_path / "y")})


@pytest.fixture
def project(tmp_path, monkeypatch):
    home, folder = tmp_path / "home", tmp_path / "project"
    (home / "bin").mkdir(parents=True)
    (home / "do").mkdir()
    folder.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
    (home / "bin" / "opencode").write_text(FAKE)
    (home / "bin" / "opencode").chmod(0o755)
    (home / "config.toml").write_text('[services]\nmemory = "none"\n[workers]\nmax_parallel = 2\n')
    env = {k: v for k, v in os.environ.items() if k != "HERDR_ENV" and not k.startswith("ORCHESTRA_")}
    env.update(HOME=str(home), PATH=f"{home / 'bin'}:{env['PATH']}", ORCHESTRA_CONFIG=str(home / "config.toml"),
               ORCHESTRA_ENV=str(home / "none"), ORCHESTRA_STATE_DIR=str(tmp_path / "state"), ORCHESTRA_POLL="1")

    class Project:
        dir, home_dir = folder, home

        def behave(self, task, code):
            (home / "do" / task).write_text(code)

        def call(self, *args):
            return subprocess.run([BIN, *args], cwd=folder, env=env, capture_output=True, text=True, timeout=90)

        def team(self, content, *args):
            (folder / "team.json").write_text(json.dumps(content))
            return self.call("team", "run", "team.json", *args)

        def order(self):
            path = home / "order"
            return path.read_text().splitlines() if path.exists() else []

        def brief(self, task):
            return (home / f"brief-{task}").read_text()
    return Project()


# --- check ------------------------------------------------------------------------

def test_valid_team(config, tmp_path):
    good = a_team(EXPLORE, worker("convert", for_each="explore", brief="Convert {item.file}", check="test -f {item.file}"),
                  worker("review", profile="read", after=["convert"], result="r.md", check="test -s {result}"))
    assert team.check(good, config, str(tmp_path)) == []


@pytest.mark.parametrize("workers,part", [
    ([worker("a", profile="admin")], "workers[a].profile: unknown profile"),
    ([worker("a", permissions=["all"])], "permissions come only from the profile"),
    ([worker("a", tools=["shell"])], "permissions come only from the profile"),
    ([worker("a", colour="red")], "unknown field"),
    ([worker("a", model="gone")], "workers[a].model"),
    ([worker("a", check="true")], "proves nothing"),
    ([{k: v for k, v in worker("a").items() if k != "check"}], "workers[a].check: missing"),
    ([worker("a"), worker("a")], "used twice"),
    ([worker("a", after=["b"])], "'b' does not exist"),
    ([worker("a", after=["b"]), worker("b", after=["c"]), worker("c", after=["a"])], "circle between a, b, c"),
    ([worker("a", result="../x")], "file name without folder"),
    ([worker("a", result="handoff.md")], "file name without folder"),
    ([worker("a", result="r.json", fields={"x": "date"})], "type one of"),
    ([worker("a", brief="Use {item.x}")], "without for_each"),
    ([worker("a", check="test -s {result}")], "{result} without result"),
    ([EXPLORE, worker("b", for_each="explore", check="test {item}")], "whole object"),
    ([EXPLORE, worker("b", for_each="explore", check="test {item.path}")], "no field 'path'"),
    ([worker("a"), worker("b", for_each="a")], "needs fields"),
    ([worker("a" * 40)], "at most 41 characters"),
    ([worker("a", brief="@missing.md")], "missing.md"),
    ([worker("a", timeout=True)], "timeout: must be a int"),
    ([worker("a", after="b")], "after: must be a list"),
    ([7], "workers[0]: must be an object"),
    ([worker(f"w{i}") for i in range(31)], "at most 30"),
])
def test_problems_name_field_and_reason(config, tmp_path, workers, part):
    problems = team.check(a_team(*workers), config, str(tmp_path))
    assert any(part in p for p in problems), problems


@pytest.mark.parametrize("value", [[], {}, {"name": "t"}, {"name": 1, "goal": 2, "workers": 3},
                                   {"name": "t", "goal": "g", "workers": [{"name": ["x"], "after": [1]}]}])
def test_wrong_shape_does_not_crash(config, tmp_path, value):
    assert team.check(value, config, str(tmp_path))


def test_check_command_uses_no_model(project):
    (project.dir / "team.json").write_text(json.dumps(a_team(worker("a"))))
    assert project.call("team", "check", "team.json").returncode == 0
    (project.dir / "team.json").write_text("{broken")
    r = project.call("team", "check", "team.json")
    assert r.returncode == 2 and "not valid JSON" in r.stdout
    assert project.order() == []


# --- values from results -------------------------------------------------------------

@pytest.mark.parametrize("value", ["a; touch hacked", "$(touch hacked)", "`touch hacked`", "a' ; touch hacked; '", 'a"b', "a b",
                                   "a\ntouch hacked", "a\n", "-rf", "../up", "a/../../b", "/etc/passwd", "a|b", "a&b", "~root", "", "ä", ["x"], {"a": 1}])
def test_unsafe_values_never_reach_a_command(value):
    with pytest.raises(team.TeamError):
        team.fill("cat '{item.x}'", {"x": value}, None, shell=True)


def test_safe_values_and_text_inserted_once():
    assert team.fill("pytest {item.x}", {"x": "tests/test_a.py::test_b[1-2]"}, None, shell=True) == "pytest 'tests/test_a.py::test_b[1-2]'"
    assert team.fill("{item.x} {result}", {"x": "{result} $(id)"}, "out.md") == "{result} $(id) out.md"
    assert team.fill("{item}", {"x": 1}, None) == '{"x": 1}'


def test_result_fields(tmp_path):
    path = tmp_path / "r.json"
    fields = {"file": "text", "line": "number"}
    for content, part in (([{"file": "a", "line": "3"}], "[0].line: must be number"), ([{"file": "a"}], "[0].line: missing"),
                          ({"file": "a"}, "must be a JSON list"), ([{"file": "a", "line": True}], "must be number"), (["a"], "must be an object")):
        path.write_text(json.dumps(content))
        assert any(part in p for p in team.result_problems(str(path), fields))
    path.write_text("[]")
    assert team.result_problems(str(path), fields) == []


# --- running ----------------------------------------------------------------------------

def test_team_passes_results_on_and_expands(project):
    project.behave("t-explore", """echo '[{"file": "a.txt", "line": 1}, {"file": "b.txt", "line": 2}]' > $dir/places.json""")
    project.behave("t-convert-1", "echo x > a.txt")
    project.behave("t-convert-2", "echo x > b.txt")
    r = project.team(a_team(EXPLORE, worker("convert", for_each="explore", brief="Convert {item.file}.", check="test -f {item.file}"),
                            worker("review", profile="read", after=["convert"])))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.startswith("TEAM_DONE t")
    brief = project.brief("t-convert-2")
    assert "Convert b.txt." in brief and ".orchestra/t-explore/places.json" in brief and "The goal." in brief
    order = project.order()
    assert order.index("end t-explore") < order.index("start t-convert-1")
    assert order[2:6] in ([f"{e} t-convert-{n}" for n in (1, 2) for e in ("start", "end")],
                          [f"{e} t-convert-{n}" for n in (2, 1) for e in ("start", "end")])     # writers never overlap
    assert order[-1] == "end t-review"


def test_wrong_result_goes_back_to_the_same_worker(project):
    project.behave("t-explore", """if grep -q 'Acceptance feedback' $dir/task.md; then echo '[]' > $dir/places.json
        else echo '[{"file": "a.txt"}]' > $dir/places.json; fi""")
    r = project.team(a_team(EXPLORE, worker("convert", for_each="explore", brief="{item.file}")))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "[0].line: missing" in project.brief("t-explore")
    assert "the list was empty" in r.stdout
    assert not [z for z in project.order() if "convert" in z]


def test_malicious_element_starts_nothing(project):
    project.behave("t-explore", """echo '[{"file": "x; touch hacked", "line": 1}]' > $dir/places.json""")
    r = project.team(a_team(EXPLORE, worker("convert", for_each="explore", check="test -f {item.file}")))
    assert r.returncode == 1 and "is not allowed in a check command" in r.stdout
    assert not (project.dir / "hacked").exists()
    assert not [z for z in project.order() if "convert" in z]


def test_too_many_elements_start_nothing(project):
    project.behave("t-explore", """python3 -c 'import json; print(json.dumps([{"file": "a", "line": n} for n in range(40)]))' > $dir/places.json""")
    r = project.team(a_team(EXPLORE, worker("convert", for_each="explore")))
    assert r.returncode == 1 and "at most 30" in r.stdout
    assert len(project.order()) == 2


def test_failure_skips_successors_and_continue_keeps_the_rest(project):
    project.behave("t-b", "end=BLOCKED; printf '## Decision needed\\nRed or blue?\\n## Suggestions\\n' > $dir/handoff.md")
    content = a_team(worker("a"), worker("b", after=["a"]), worker("c", after=["b"]))
    r = project.team(content)
    assert r.returncode == 1 and "TEAM_INCOMPLETE" in r.stdout
    assert "Decision needed: Red or blue?" in r.stdout and "t-c: not started" in r.stdout
    project.behave("t-b", ":")
    r = project.team(content, "--continue")
    assert r.returncode == 0, r.stdout
    assert project.order().count("start t-a") == 1 and "already done" in r.stdout
    content["workers"][0]["brief"] = "Do something else."
    project.team(content, "--continue")
    assert project.order().count("start t-a") == 2


def test_reader_that_writes_stops_the_team(project):
    project.behave("t-look", "echo x > foreign.txt")
    r = project.team(a_team(worker("look", profile="read"), worker("next", after=["look"])))
    assert r.returncode == 1 and "t-look: CHECK_FAILED" in r.stdout and "t-next: not started" in r.stdout
    assert (project.dir / "foreign.txt").exists()


# --- scout and split ------------------------------------------------------------------------

def report_text(sections, place):
    return "\\n".join(f"## {s}" for s in sections) + f"\\n`{place}`\\n"


def test_scout_checks_places(project):
    (project.dir / "code.py").write_text("one\ntwo\n")
    good, bad = (report_text(team.SCOUT_SECTIONS, p) for p in ("code.py:2", "code.py:9"))
    project.behave("look", f"grep -q 'has only 2 lines' $dir/task.md && printf '{good}' > $dir/result.md || printf '{bad}' > $dir/result.md")
    r = project.call("scout", "look", "Where is two?")
    assert r.returncode == 0, r.stdout + r.stderr
    assert project.order().count("start look") == 2 and "Where is two?" in project.brief("look")


def test_scout_project_writes_the_overview_for_later_workers(project):
    (project.dir / "code.py").write_text("one\n")
    project.behave("overview", f"printf '{report_text(team.OVERVIEW_SECTIONS, 'code.py:1')}' > .orchestra/overview.md")
    r = project.call("scout", "--project")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (project.dir / ".orchestra" / "overview.md").is_file()


def blocked(project, reason, **call):
    folder = project.dir / ".orchestra" / "big"
    folder.mkdir(parents=True)
    (folder / "brief.md").write_text("Read all files.")
    (folder / "run.json").write_text('{"status": "BLOCKED"}')
    (folder / "stats.json").write_text(json.dumps({"reason": reason}))
    (folder / "call.json").write_text(json.dumps({"role": "worker", "check": "test -f all.txt", **call}))
    (folder / "handoff.md").write_text("## Decision needed\nWhich format?\n")
    return folder


def test_split_only_for_tasks_that_were_too_large(project):
    blocked(project, None)
    r = project.call("split", "big")
    assert r.returncode == 2 and "Which format?" in r.stdout and project.order() == []


def test_split_proposes_and_starts_once(project):
    folder = blocked(project, "compaction_limit")
    parts = {"name": "big-p", "goal": "All files.", "split_from": "big", "workers": [
        worker("a", profile="worker"), worker("b", profile="worker", after=["a"], check="test -d .")]}
    plan = project.home_dir / "plan.json"
    plan.write_text(json.dumps(parts))
    fixed = json.loads(plan.read_text())
    fixed["workers"][1]["check"] = "test -d . && test -f all.txt"
    (project.home_dir / "fixed.json").write_text(json.dumps(fixed))
    project.behave("big-split", "grep -q 'must run the original check' $dir/task.md && cp $HOME/fixed.json $dir/team.json || cp $HOME/plan.json $dir/team.json")
    project.behave("big-p-b", "echo x > all.txt")
    r = project.call("split", "big")
    assert r.returncode == 0 and "Proposal: .orchestra/big-split/team.json" in r.stdout, r.stdout + r.stderr
    assert not [z for z in project.order() if "big-p" in z]            # nothing starts without --start
    r = project.call("split", "big", "--start")
    assert r.returncode == 0 and "TEAM_DONE big-p" in r.stdout, r.stdout + r.stderr
    part = project.dir / ".orchestra" / "big-p-a"
    (part / "run.json").write_text('{"status": "BLOCKED"}')
    r = project.call("split", "big-p-a")
    assert r.returncode == 2 and "not split again" in r.stderr


RECORD = """
python3 - "$task" "$PWD" <<'PY'
import json, os, sqlite3, sys, time
path = os.path.expanduser("~/.local/share/opencode/opencode.db")
os.makedirs(os.path.dirname(path), exist_ok=True)
con = sqlite3.connect(path)
con.execute("CREATE TABLE IF NOT EXISTS session_v2 (id, parent_id, title, directory, time_created)")
con.execute("CREATE TABLE IF NOT EXISTS session_message (session_id, type, data)")
con.execute("INSERT INTO session_v2 VALUES (?, NULL, ?, ?, ?)", (sys.argv[1], sys.argv[1], sys.argv[2], int(time.time() * 1000) + 1))
for _ in range(%d):
    con.execute("INSERT INTO session_message VALUES (?, 'compaction', '{}')", sys.argv[1:2])
con.execute("INSERT INTO session_message VALUES (?, 'assistant', ?)",
            (sys.argv[1], json.dumps({"tokens": {"input": 900, "output": 200, "cache": {"read": 5000}}})))
con.commit()
PY
exec sleep 30
"""


def test_reasons_of_a_real_run_decide_about_splitting(project):
    """The compaction limit is recorded by the supervisor and makes the task splittable; the token limit does not."""
    project.behave("big", RECORD % 6)
    r = project.call("run", "write", "big", "Read all files.", "--check", "test -f all.txt")
    assert r.returncode == 2, r.stdout + r.stderr
    stats = json.loads((project.dir / ".orchestra" / "big" / "stats.json").read_text())
    assert (stats["reason"], stats["billed_tokens"]) == ("compaction_limit", 1100)
    project.behave("big-split", "cp $dir/task.md $HOME/seen; end=BLOCKED")
    project.call("split", "big")
    assert "test -f all.txt" in (project.home_dir / "seen").read_text()

    with open(project.home_dir / "config.toml", "a") as fh:
        fh.write("max_tokens_per_run = 1000\n")
    project.behave("dear", RECORD % 0)
    r = project.call("run", "write", "dear", "Read all files.")
    assert r.returncode == 2 and "tokens without cache: 1100" in r.stdout
    assert json.loads((project.dir / ".orchestra" / "dear" / "stats.json").read_text())["reason"] == "token_limit"
    assert project.call("split", "dear").returncode == 2
