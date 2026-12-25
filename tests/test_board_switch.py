"""The switch between computer and board, the short progress display and the quota limit (tools/board_service.py).

A `sleep` stands in for the session at the computer; claude is never started.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_board_service as h  # noqa: E402  (its fake client and helpers)
import board_service as bs  # noqa: E402

LOW = {"session": {"used": 20.0, "resets": "Dec 25, 7:50pm (X)"}, "week": {"used": 10.0, "resets": ""}}
HIGH = {"session": {"used": 20.0, "resets": ""}, "week": {"used": 80.0, "resets": "Dec 27, 10am (X)"}}


class Client(h.FakeClient):
    def create_card(self, title, text=""):
        self.cards_list.append(h.make_card(50, title=title))
        return 50


class Setup:
    def __init__(self, tmp_path):
        self.project, self.folder = tmp_path / "project", tmp_path / "bridge"
        self.project.mkdir()
        self.config = h.make_config({"board.quota_percent": 80}, {"demo": str(self.project)})
        self.client = Client()
        self.client.cards_list = [h.make_card(1, title="Card one", text="Do it")]
        self.log = tmp_path / "starts.log"
        self.script = h.write_script(tmp_path, f'echo "$@" >> {self.log}; cat > {self.log}.stdin; echo \'{h.result_json("Result.\\nBOARD_DONE")}\'')
        self.sleeper = subprocess.Popen(["sleep", "60"])
        self.at = dict(client=self.client, session_id="s-1", cwd=str(self.project), pid=self.sleeper.pid, folder=self.folder)

    def bridge(self, usage=None):
        return bs.Bridge(self.config, client=self.client, folder=self.folder, orchestra=[self.script], log=lambda *_: None, grace=0.2, usage=usage)

    def rec(self, card="1"):
        return bs.load_state(self.folder / bs.state_name(self.config))[card]

    def close_session(self):
        self.sleeper.kill()
        self.sleeper.wait()

    def say(self, text, card=1):
        card_ = next(c for c in self.client.cards_list if c["id"] == card)
        card_["updated"] += 1
        return h.add_comment(self.client, card, h.OWNER, text, card_["updated"])

    def starts(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def run_turn(self, bridge):
        bridge.step()
        assert h.wait_until(lambda: bridge.procs and all(p.poll() is not None for p in bridge.procs.values()))
        bridge.step()


@pytest.fixture
def s(tmp_path):
    setup = Setup(tmp_path)
    yield setup
    setup.close_session()


# -- attach and handover: refusals change nothing -----------------------------

@pytest.mark.parametrize("change, message", [
    (lambda s: s.client.cards_list[0].update(labels=["lokal"]), "local"),
    (lambda s: s.client.cards_list[0].update(labels=None), "labels"),
    (lambda s: s.client.cards_list[0].update(column="Fertig"), "Done"),
    (lambda s: s.at.update(cwd="/"), "project folders"),
])
def test_refusals(s, change, message):
    change(s)
    if s.client.cards_list[0]["labels"] is None:
        s.client.cards = lambda: s.client.cards_list
    for command, more in ((bs.attach, {}), (bs.handover, {"text": "stand"})):
        with pytest.raises(bs.CommandError, match=message):
            command(s.config, card_id=1, **more, **s.at)
    assert not s.client.added and not s.client.moved
    assert not (s.folder / bs.state_name(s.config)).exists()


def test_refused_without_session_text_or_card(s, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    with pytest.raises(bs.CommandError, match="CLAUDE_CODE_SESSION_ID"):
        bs.attach(s.config, card_id=1, **{**s.at, "session_id": None})
    with pytest.raises(bs.CommandError, match="text"):
        bs.handover(s.config, text=" \n", card_id=1, **s.at)
    with pytest.raises(bs.CommandError, match="not on the board"):
        bs.attach(s.config, card_id=77, **s.at)


def test_one_session_one_card(s):
    s.client.cards_list.append(h.make_card(2))
    bs.attach(s.config, card_id=1, **s.at)
    with pytest.raises(bs.CommandError, match="already connected"):
        bs.attach(s.config, card_id=2, **s.at)
    with pytest.raises(bs.CommandError, match="another session"):
        bs.attach(s.config, card_id=1, **{**s.at, "session_id": "s-2"})


def test_refused_while_the_board_master_runs(s):
    bs.attach(s.config, card_id=1, **s.at)
    path = s.folder / bs.state_name(s.config)
    data = json.loads(path.read_text())
    data["cards"]["1"]["status"] = "running"
    path.write_text(json.dumps(data))
    with pytest.raises(bs.CommandError, match="running"):
        bs.handover(s.config, text="stand", **s.at)
    with pytest.raises(bs.CommandError, match="runs"):
        bs.take(s.config, client=s.client, card_id=1, folder=s.folder)


# -- one side at a time ---------------------------------------------------------

def test_nothing_starts_while_the_session_is_open_then_exactly_the_open_comments(s, capsys):
    s.say("old remark")
    bs.attach(s.config, card_id=1, **s.at)
    assert "old remark" in capsys.readouterr().out             # told to the session, not a second time later
    bridge = s.bridge()
    s.say("first"), bridge.step()
    s.say("second"), bridge.step()
    assert s.rec()["status"] == "desk"
    assert sum("still open" in text for _, text in s.client.added) == 1
    bs.handover(s.config, text="Half done. Which colour?", **s.at)
    assert s.client.added[-1][1].startswith("Half done")
    for _ in range(8):
        bridge.step()
    s.say("blue"), bridge.step()
    assert s.rec()["status"] == "leaving" and not s.starts()
    assert sum("must be closed" in text for _, text in s.client.added) == 1
    s.close_session()
    s.run_turn(bridge)
    assert len(s.starts()) == 1 and "--resume s-1" in s.starts()[0]
    prompt = Path(str(s.log) + ".stdin").read_text()
    assert all(word in prompt for word in ("first", "second", "blue", "BOARD_DONE")) and "old remark" not in prompt
    assert s.rec()["status"] == "waiting" and s.rec()["kind"] == "done"


def test_closed_without_handover(s):
    bs.attach(s.config, title="New work", **s.at)
    bridge = s.bridge()
    s.close_session()
    bridge.step(), bridge.step()
    assert s.rec("50")["status"] == "waiting" and not s.starts()
    assert sum("was closed at the computer" in text for _, text in s.client.added) == 1


def test_a_reused_pid_counts_as_gone(s):
    assert bs.identity_alive(s.sleeper.pid, bs.start_identity(s.sleeper.pid))
    assert not bs.identity_alive(s.sleeper.pid, "start:1")


def test_take(s, monkeypatch):
    bs.handover(s.config, text="stand", card_id=1, **s.at)
    with pytest.raises(bs.CommandError, match="open at the computer"):
        bs.take(s.config, client=s.client, card_id=1, folder=s.folder)
    s.close_session()
    s.say("please hurry")
    calls = []
    monkeypatch.setattr(os, "execvp", lambda file, args: calls.append(args))
    monkeypatch.chdir(s.project)
    bs.take(s.config, client=s.client, card_id=1, folder=s.folder)
    assert calls[0][1:4] == ["master", "--resume", "s-1"] and "please hurry" in calls[0][4]
    assert s.rec()["status"] == "desk" and s.rec()["desk_pid"] == os.getpid()
    s.bridge().step()
    assert not s.starts()


def test_take_that_fails_loses_no_comment(s, monkeypatch):
    bs.handover(s.config, text="stand", card_id=1, **s.at)
    s.close_session()
    s.say("please hurry")
    monkeypatch.chdir(s.project)

    def fail(*_):
        raise OSError("no")
    monkeypatch.setattr(os, "execvp", fail)
    with pytest.raises(bs.CommandError):
        bs.take(s.config, client=s.client, card_id=1, folder=s.folder)
    assert s.rec()["status"] == "waiting" and s.rec()["carry"] == ["please hurry"]


def test_two_processes_lose_no_change(s, tmp_path):
    code = ("import sys, json, time; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import board_service as b\n"
            "folder, key = Path(sys.argv[2]), sys.argv[3]\n"
            "for i in range(20):\n"
            "    fd = b.acquire_state_lock(folder); f = folder / 'x.json'\n"
            "    d = json.loads(f.read_text()) if f.exists() else {}\n"
            "    d[key + str(i)] = 1; time.sleep(0.002); f.write_text(json.dumps(d)); b.release_state_lock(fd)\n")
    procs = [subprocess.Popen([sys.executable, "-c", code, str(h.REPO / "tools"), str(tmp_path / "l"), k]) for k in "ab"]
    assert [p.wait(30) for p in procs] == [0, 0]
    assert len(json.loads((tmp_path / "l/x.json").read_text())) == 40


def test_commands_and_bridge_share_the_lock(s):
    fd = bs.acquire_state_lock(s.folder)
    try:
        with pytest.raises(bs.LockTimeout):
            bs.acquire_state_lock(s.folder, timeout=0.1)
    finally:
        bs.release_state_lock(fd)


def test_old_state_file_still_loads(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"version": 1, "cards": {"1": {"status": "waiting", "session": "s"}}}))
    rec = bs.load_state(path)["1"]
    assert rec["session"] == "s" and rec["desk_pid"] is None and rec["quota_asked"] == 0


# -- quota ------------------------------------------------------------------------

def test_below_the_limit_starts_and_shows_the_quota(s):
    bridge = s.bridge(lambda: LOW)
    bridge.step()
    s.say("ok")
    s.run_turn(bridge)
    assert len(s.starts()) == 1
    assert "Claude: 5 h 20 %" in s.client.added[-1][1]


@pytest.mark.parametrize("state", [HIGH, None])
def test_at_the_limit_or_unknown_asks_once_and_needs_a_separate_ok(s, state):
    asked = []
    bridge = s.bridge(lambda: asked.append(1) or state)
    bridge.step()
    s.say("ok")
    for _ in range(6):
        bridge.step()
    assert not s.starts() and len(asked) == 1
    assert sum("Not started" in text for _, text in s.client.added) == 1
    s.say("usage"), bridge.step()
    assert not s.starts()                                        # asking for the quota is no approval
    s.say("ok")
    s.run_turn(bridge)
    assert len(s.starts()) == 1 and s.rec()["quota_asked"] == 0


def test_a_later_comment_checks_the_quota_again(s):
    state = [LOW]
    bridge = s.bridge(lambda: state[0])
    bridge.step()
    s.say("ok")
    s.run_turn(bridge)
    state[0] = HIGH
    s.say("also this"), bridge.step()
    assert len(s.starts()) == 1
    s.say("and that"), bridge.step()
    assert len(s.starts()) == 1                                  # still above the limit, and no OK
    state[0] = LOW
    s.say("continue")
    s.run_turn(bridge)
    prompt = Path(str(s.log) + ".stdin").read_text()
    assert len(s.starts()) == 2 and all(word in prompt for word in ("also this", "and that", "continue"))


@pytest.mark.parametrize("text", ["usage", "/usage", "Usage?"])
def test_usage_comment_is_answered_without_a_start(s, text):
    bridge = s.bridge(lambda: LOW)
    bridge.step()
    s.say(text)
    bridge.step(), bridge.step()
    assert [t for _, t in s.client.added] == ["Claude: 5 h 20 % (↻ Dec 25, 7:50pm) · 7 d 10 %"]
    assert not s.starts()


# -- progress -----------------------------------------------------------------------

def test_progress_is_one_short_comment(s):
    bs.attach(s.config, card_id=1, **s.at)
    bridge = s.bridge()
    steps = s.project / ".orchestra" / "board-1.md"
    steps.parent.mkdir()
    steps.write_text("Heading is ignored\n✓ Examples collected\n- [>] " + "long " * 40 + "\n" + "\n".join(f"○ step {i}" for i in range(9)))
    now = time.time()
    for name, state in (("a", "DONE"), ("b", "running"), ("c", "FAILED")):
        (steps.parent / name).mkdir()
        (steps.parent / name / "run.json").write_text(json.dumps({"status": state, "pid": os.getpid(), "worker_time": now}))
        (steps.parent / name / "run_info.json").write_text(json.dumps({"session": "s-1"}))
    bridge.step(), bridge.step()
    status = [t for _, t in s.client.added if t.startswith("▶")]
    assert len(status) == 1
    lines = status[0].split("\n")
    assert len(lines) == 1 + bs.MAX_STEPS + 1 and lines[1] == "✓ Examples collected" and lines[2].endswith("…")
    assert max(map(len, lines)) <= bs.STEP_LENGTH + 2
    assert lines[-1] == "Worker: ✓ 1 · ▶ 1 · ✗ 1"
    steps.write_text("✓ Examples collected")
    bridge.step(), bridge.step()
    assert len([t for _, t in s.client.added if t.startswith("▶")]) == 1 and len(s.client.edits) == 1


def test_status_comment_shrinks_to_one_line_at_the_end(s):
    bs.attach(s.config, card_id=1, **s.at)
    s.bridge().step()
    bs.handover(s.config, text="stand", **s.at)
    assert "\n" not in s.client.edits[-1][2] and s.client.edits[-1][2].startswith("⏸")
