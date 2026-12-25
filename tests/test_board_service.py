"""Tests for tools/board_service.py (task t7-bridge-tests).

The bridge between a Vikunja board and Orchestra masters. Tests use a fake client
(cards, card, comments, add_comment, edit_comment, move_card, buckets, kanban_view),
a fake orchestra script that logs its arguments and stdin and prints a JSON result,
and an injectable clock. No network, no real claude/orchestra, no sleeping over 0.3 s.
"""
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import board                                    # noqa: E402
import board_service                               # noqa: E402
import run_log                                      # noqa: E402
from board_service import Bridge, StateError, read_result, split_text  # noqa: E402

OWNER = 7
OTHER = 8


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def make_config(values=None, projects=None):
    vals = {
        "board.url": "https://board.example",
        "board.project": 5,
        "board.owner_id": OWNER,
        "board.notify_url": "none",          # never touches the network
        "board.column.ideas": "Ideen",
        "board.column.approved": "Freigegeben",
        "board.column.in_progress": "In Arbeit",
        "board.column.waiting": "Wartet",
        "board.column.done": "Fertig",
        "board.turn_minutes": 30,
        "board.max_turns": 10,
        "board.max_masters": 5,
        "board.permission_mode": "acceptEdits",
        "board.interval": 1,
    }
    vals.update(values or {})
    cfg = type("Config", (), {})()
    cfg.values = vals
    cfg.board_projects = projects if projects is not None else {}
    cfg.errors = []
    return cfg


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


class FakeClient:
    """Stands in for board.Client. `fail` maps method name -> exception to raise."""

    def __init__(self, fail=None):
        self.cards_list = []            # as Client.cards(): id, title, text, column, labels, updated
        self._comments = {}             # card id -> [comment dicts], oldest first
        self._next_comment_id = 100
        self.added = []                 # (card_id, text) in post order
        self.moved = []                 # (card_id, bucket_id)
        self.edits = []                 # (card_id, comment_id, text)
        self.fail = fail or {}           # method name -> exception instance/class
        self.calls = []                 # method names, in order
        self.card_override = None        # optional {card_id: card dict} used by card()

    def _boom(self, method):
        exc = self.fail.get(method)
        if exc is not None:
            raise exc

    def cards(self):
        self.calls.append("cards")
        self._boom("cards")
        return [dict(c) for c in self.cards_list]

    def card(self, task_id):
        self.calls.append("card")
        self._boom("card")
        if self.card_override and task_id in self.card_override:
            return dict(self.card_override[task_id])
        for c in self.cards_list:
            if c["id"] == task_id:
                return {**c, "assignees": sorted(getattr(self, "who", {}).get(task_id, ()))}
        raise board.BoardError(f"card {task_id} not found")

    def comments(self, task_id):
        self.calls.append("comments")
        self._boom("comments")
        return [dict(c) for c in self._comments.get(task_id, [])]

    def add_comment(self, task_id, text):
        self.calls.append("add_comment")
        self._boom("add_comment")
        self._next_comment_id += 1
        self._comments.setdefault(task_id, []).append(
            {"id": self._next_comment_id, "author_id": 99, "time": 0, "text": text})
        self.added.append((task_id, text))
        return self._next_comment_id

    def edit_comment(self, task_id, comment_id, text):
        self.calls.append("edit_comment")
        self._boom("edit_comment")
        self.edits.append((task_id, comment_id, text))

    def move_card(self, task_id, bucket_id):
        self.calls.append("move_card")
        self._boom("move_card")
        self.moved.append((task_id, bucket_id))

    def set_fields(self, task_id, **fields):
        self.fields = getattr(self, "fields", []) + [(task_id, fields)]

    def assign(self, task_id, user_id):
        self.who = getattr(self, "who", {})
        self.who.setdefault(task_id, set()).add(user_id)

    def unassign(self, task_id, user_id):
        self.who[task_id].discard(user_id)

    def current_user(self):
        return {"id": 99, "username": "bot"}

    def kanban_view(self):
        self.calls.append("kanban_view")
        self._boom("kanban_view")
        return 42

    def buckets(self, view):
        self.calls.append("buckets")
        self._boom("buckets")
        return [{"id": 1, "title": "Ideen"}, {"id": 2, "title": "Freigegeben"},
                {"id": 3, "title": "In Arbeit"}, {"id": 4, "title": "Wartet"},
                {"id": 5, "title": "Fertig"}]


def make_card(cid, title="Task", text="", column="Wartet", labels=None, updated=1000):
    return {"id": cid, "title": title, "text": text, "column": column,
            "labels": [] if labels is None else labels, "updated": updated,
            "bucket_id": 4, "created_by": None, "created": updated}


def add_comment(client, cid, author_id, text, time_, comment_id=None):
    if comment_id is None:
        client._next_comment_id += 1
        comment_id = client._next_comment_id
    client._comments.setdefault(cid, []).append(
        {"id": comment_id, "author_id": author_id, "time": time_, "text": text})
    return comment_id


def write_script(tmp_path, body, name="orchestra.sh"):
    script = Path(tmp_path) / name
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o755)
    return str(script)


def wait_until(pred, timeout=3.0):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


@pytest.fixture
def env(monkeypatch):
    """Sets env vars for the fake orchestra script; returns a helper."""
    def set_(**kwargs):
        for k, v in kwargs.items():
            monkeypatch.setenv("FAKE_BS_" + k, str(v))
    return set_


# ---------------------------------------------------------------------------
# requirement 4: result parsing (read_result is pure)
# ---------------------------------------------------------------------------

def result_json(text, **extra):
    data = {"result": text}
    data.update(extra)
    return json.dumps(data)


def test_read_result_done():
    kind, text = read_result(result_json("All done.\nBOARD_DONE"), 0)
    assert kind == "done"
    assert text == "All done."


def test_read_result_done_marker_case_and_fences():
    kind, _ = read_result(result_json("x\n`BOARD_DONE`"), 0)
    assert kind == "done"


def test_read_result_question_marker():
    kind, text = read_result(result_json("What now?\nBOARD_QUESTION"), 0)
    assert kind == "question"
    assert "What now?" in text


def test_read_result_no_marker_is_question():
    kind, text = read_result(result_json("just text"), 0)
    assert kind == "question"
    assert "did not say whether" in text


def test_read_result_is_error_overrides_done():
    kind, text = read_result(result_json("x\nBOARD_DONE", is_error=True), 0)
    assert kind == "question"
    assert "error" in text.lower()


def test_read_result_exit_code_1_overrides_done():
    kind, text = read_result(result_json("x\nBOARD_DONE"), 1)
    assert kind == "question"
    assert "exit code 1" in text


def test_read_result_no_json():
    kind, text = read_result("this is not json", 0)
    assert kind == "question"
    assert "without a readable answer" in text


def test_read_result_empty_output():
    kind, _ = read_result("", 0)
    assert kind == "question"


def test_read_result_list_form_takes_last_result():
    raw = json.dumps([{"type": "assistant"}, {"type": "result", "result": "a\nBOARD_DONE"}])
    kind, text = read_result(raw, 0)
    assert kind == "done"
    assert text == "a"


def test_read_result_list_without_result_entry():
    raw = json.dumps([{"type": "assistant"}])
    kind, _ = read_result(raw, 0)
    assert kind == "question"


def test_read_result_denied_actions_are_named():
    raw = result_json("tried it\nBOARD_DONE", permission_denials=[
        {"tool_name": "shell", "tool_input": {"command": "git push origin main"}},
        {"tool_name": "file", "tool_input": {"file_path": "/etc/hosts"}},
    ])
    kind, text = read_result(raw, 0)
    assert kind == "done"                      # denial does not make it a question
    assert "Not carried out" in text
    assert "git push origin main" in text
    assert "/etc/hosts" in text
    assert "shell" in text and "file" in text


# ---------------------------------------------------------------------------
# helpers for the start path
# ---------------------------------------------------------------------------

HANG_SCRIPT = 'cat >> "$FAKE_BS_STDIN" 2>/dev/null; [ -n "$FAKE_BS_HANG" ] && sleep "$FAKE_BS_HANG"; [ -n "$FAKE_BS_OUT" ] && printf %s "$FAKE_BS_OUT"; exit "${FAKE_BS_EXIT:-0}"'
LOG_SCRIPT = 'printf \'%s | %s\\n\' "$PWD" "$*" >> "$FAKE_BS_ARGS"; cat >> "$FAKE_BS_STDIN" 2>/dev/null; [ -n "$FAKE_BS_HANG" ] && sleep "$FAKE_BS_HANG"; [ -n "$FAKE_BS_OUT" ] && printf %s "$FAKE_BS_OUT"; exit "${FAKE_BS_EXIT:-0}"'


@pytest.fixture
def paths(tmp_path):
    folder = tmp_path / "state"
    args = tmp_path / "args.log"
    stdin = tmp_path / "stdin.log"
    return folder, args, stdin


def make_bridge(config, client, tmp_path, clock, script=None, grace=0.2):
    script = script or write_script(tmp_path, LOG_SCRIPT)
    return Bridge(config, client=client, folder=tmp_path, clock=clock,
                  orchestra=[script], grace=grace)


def started(args_log):
    return Path(args_log).exists() and "master" in Path(args_log).read_text()


def assert_not_started(args_log):
    time.sleep(0.1)          # grace: a (wrong) start would write its log now
    assert not started(args_log)


# ---------------------------------------------------------------------------
# requirement 1: only an approval word of the owner starts anything
# ---------------------------------------------------------------------------

def test_no_start_without_approval(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: none")]
    env(ARGS=args, STDIN=stdin, HANG=30)
    bridge = make_bridge(make_config(), client, tmp_path, Clock())
    bridge.step()
    assert_not_started(args)
    bridge.step()
    assert_not_started(args)


def test_owner_approval_starts(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    bridge = make_bridge(make_config(projects={"main": str(tmp_path)}), client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: started(args), 1.0)
    assert bridge.cards["11"]["status"] == "running"
    assert bridge.cards["11"]["session"]
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)


def test_other_account_never_counts(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, updated=1000)]
    add_comment(client, 11, OTHER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    bridge = make_bridge(make_config(), client, tmp_path, Clock())
    bridge.step()
    bridge.step()
    assert_not_started(args)


def test_owner_non_approval_comment_does_not_start(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, updated=1000)]
    add_comment(client, 11, OWNER, "please do it", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    bridge = make_bridge(make_config(), client, tmp_path, Clock())
    bridge.step()
    bridge.step()
    assert_not_started(args)


def test_text_changed_after_approval_blocks_start_and_hints_once(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    # The owner approved at time 1000, but the text was changed afterwards (updated=2000),
    # so the approval is no longer valid for the current text.
    client.cards_list = [make_card(11, text="second", updated=2000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    bridge = make_bridge(make_config(), client, tmp_path, Clock())
    bridge.step()
    bridge.step()
    assert_not_started(args)
    hints = [t for _, t in client.added if "changed after your approval" in t]
    assert len(hints) == 1


def test_unchanged_text_approval_starts(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="first", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    bridge = make_bridge(make_config(projects={"main": str(tmp_path)}), client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: started(args), 1.0)
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)


def test_approval_word_with_trailing_punct_counts(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, updated=1000)]
    add_comment(client, 11, OWNER, "OK.", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    bridge = make_bridge(make_config(projects={"main": str(tmp_path)}), client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: started(args), 1.0)
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)


# ---------------------------------------------------------------------------
# requirement 2: lokal/local labels and unreadable labels never reach Claude
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("labels", [["lokal"], ["Local"], [" LOKAL "], ["x", "local"]])
def test_local_label_never_starts(env, paths, tmp_path, labels):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, updated=1000, labels=labels)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    bridge = make_bridge(make_config(), client, tmp_path, Clock())
    bridge.step()
    bridge.step()
    assert_not_started(args)
    assert any("not supported" in t for _, t in client.added)


def test_none_labels_never_starts(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, updated=1000, labels=None)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    bridge = make_bridge(make_config(), client, tmp_path, Clock())
    bridge.step()
    bridge.step()
    assert_not_started(args)


def test_label_appearing_between_look_and_start_blocks_start(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    bridge = make_bridge(make_config(), client, tmp_path, Clock())
    # cards() says no labels, but the direct read in start() says lokal
    client.card_override = {11: {"id": 11, "title": "Task", "text": "", "labels": ["lokal"]}}
    bridge.step()
    bridge.step()
    assert_not_started(args)


def test_local_label_while_running_ends_the_process(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    bridge = make_bridge(make_config(projects={"main": str(tmp_path)}), client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: started(args), 1.0)
    pid = bridge.procs["11"].pid
    client.cards_list[0]["labels"] = ["lokal"]
    bridge.step()
    assert wait_until(lambda: not run_log._alive(pid))
    assert any("local" in t.lower() for _, t in client.added)


# ---------------------------------------------------------------------------
# requirement 10: splitting long comments, unreadable state
# ---------------------------------------------------------------------------

def test_split_text_without_loss():
    text = "line\n" * 9000                      # 45,000 characters
    parts = split_text(text)
    assert all(len(p) <= board_service.COMMENT_LIMIT for p in parts)
    assert "".join(parts) == text
    assert len(parts) >= 3


def test_split_text_short_text_unchanged():
    assert split_text("abc") == ["abc"]
    assert split_text("") == [""]


def test_split_text_no_newlines():
    text = "x" * 45_000
    parts = split_text(text)
    assert all(len(p) <= board_service.COMMENT_LIMIT for p in parts)
    assert "".join(parts) == text


def test_unreadable_state_file_raises_state_error(tmp_path):
    folder = tmp_path / "state"
    folder.mkdir()
    config = make_config()
    path = folder / board_service.state_name(config)
    path.write_text("{ not json")
    with pytest.raises(StateError):
        Bridge(config, client=FakeClient(), folder=folder)
    path.write_text(json.dumps({"version": 1, "cards": []}))
    with pytest.raises(StateError):
        Bridge(config, client=FakeClient(), folder=folder)


def test_load_state_missing_file_is_empty(tmp_path):
    assert board_service.load_state(tmp_path / "missing.json") == {}


# ---------------------------------------------------------------------------
# helpers for the lifecycle tests
# ---------------------------------------------------------------------------

def comment_on(client, cid, author_id, text, time_):
    """An owner comment on a real board also bumps the card's `updated`; the fake must do the same."""
    add_comment(client, cid, author_id, text, time_)
    for c in client.cards_list:
        if c["id"] == cid:
            c["updated"] = max(c["updated"], time_)


def master_count(args_log):
    if not Path(args_log).exists():
        return 0
    return sum(1 for line in Path(args_log).read_text().splitlines() if "master" in line)


def session_of(args_log):
    for line in Path(args_log).read_text().splitlines():
        if "--session-id" in line:
            return line.split("--session-id")[1].strip().split()[0]
    return None


# ---------------------------------------------------------------------------
# requirement 3 + 7: state saved before the start, a restarted bridge takes over
# ---------------------------------------------------------------------------

def test_state_saved_before_start_and_handover_to_new_bridge(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    bridge1 = make_bridge(config, client, tmp_path, Clock())
    bridge1.step()
    assert wait_until(lambda: master_count(args) == 1, 1.0)
    pid = bridge1.procs["11"].pid
    # the state file already counts the card as running, with the session id
    state = json.loads((tmp_path / board_service.state_name(config)).read_text())
    assert state["cards"]["11"]["status"] == "running"
    assert state["cards"]["11"]["session"]
    # the child wrote its own pid file
    assert wait_until(lambda: (tmp_path / f"{state['cards']['11']['session']}.pid").exists(), 1.0)

    # a second bridge on the same folder takes the running process over: it must NOT start it again
    bridge2 = make_bridge(config, client, tmp_path, Clock())
    bridge2.step()
    time.sleep(0.1)
    assert master_count(args) == 1
    assert bridge2.cards["11"]["status"] == "running"

    # the master dies: the next bridge reports the interruption, it does not start a second master
    os.kill(pid, signal.SIGKILL)
    assert wait_until(lambda: not run_log._alive(pid))
    bridge3 = make_bridge(config, client, tmp_path, Clock())
    bridge3.step()
    assert master_count(args) == 1                 # never started twice
    assert any("interrupted" in t for _, t in client.added)
    assert bridge3.cards["11"]["status"] == "waiting"


# ---------------------------------------------------------------------------
# requirement 5: closing a card, carry-over, session continues
# ---------------------------------------------------------------------------

def test_owner_approval_closes_a_done_card(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    out = result_json("All done.\nBOARD_DONE")
    env(ARGS=args, STDIN=stdin, OUT=out)                      # no HANG: the turn ends at once
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: bridge.procs.get("11") and bridge.procs["11"].poll() is not None, 2.0)
    bridge.step()                                              # reap -> result posted, card moved to Wartet
    assert any(t.startswith("All done.") for _, t in client.added)
    assert (11, 4) in client.moved                               # bucket 4 = Wartet
    assert bridge.cards["11"]["kind"] == "done"

    # the owner closes with exactly one approval comment newer than the result
    comment_on(client, 11, OWNER, "ok", 2000)
    bridge.step()
    assert bridge.cards["11"]["status"] == "done"
    assert (11, 5) in client.moved                               # bucket 5 = Fertig


def test_close_needs_exactly_one_approval_comment(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, OUT=result_json("x\nBOARD_DONE"))
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: bridge.procs.get("11") and bridge.procs["11"].poll() is not None, 2.0)
    bridge.step()
    comment_on(client, 11, OWNER, "ok", 2000)
    comment_on(client, 11, OWNER, "ok", 2001)
    bridge.step()
    assert bridge.cards["11"]["status"] != "done"                # two comments: not closed


def test_stop_carries_earlier_comments_and_resumes_same_session(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: master_count(args) == 1, 1.0)
    pid = bridge.procs["11"].pid
    first_session = session_of(args)

    # while it runs: an earlier comment and then "stop"
    comment_on(client, 11, OWNER, "please continue", 2000)
    comment_on(client, 11, OWNER, "stop", 2001)
    bridge.step()
    assert wait_until(lambda: not run_log._alive(pid))
    assert any("Stopped by you" in t for _, t in client.added)

    # the next approval resumes the SAME session and carries the earlier comment
    comment_on(client, 11, OWNER, "ok", 3000)
    bridge.step()
    assert wait_until(lambda: master_count(args) == 2, 1.0)
    lines = Path(args).read_text().splitlines()
    second = [ln for ln in lines if "--resume" in ln or "--session-id" in ln][-1]
    assert "--resume" in second
    assert first_session in second
    assert wait_until(lambda: Path(stdin).exists() and "please continue" in Path(stdin).read_text(), 1.0)
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)


def test_first_prompt_has_no_comment_section_for_a_pure_approval(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: Path(stdin).exists(), 1.0)
    text = Path(stdin).read_text()
    assert "The user's task" in text
    assert "The user's comments" not in text                     # the approval word is not a comment
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)


# ---------------------------------------------------------------------------
# requirement 6: turn_minutes and max_turns
# ---------------------------------------------------------------------------

def test_turn_minutes_ends_a_long_turn(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    clock = Clock()
    bridge = make_bridge(config, client, tmp_path, clock)
    bridge.step()
    assert wait_until(lambda: bridge.cards["11"]["status"] == "running", 1.0)
    pid = bridge.procs["11"].pid
    clock.advance(30 * 60 + 1)                                    # longer than board.turn_minutes
    bridge.step()
    assert wait_until(lambda: not run_log._alive(pid))
    assert any("longer than 30 minutes" in t for _, t in client.added)
    assert bridge.cards["11"]["status"] == "waiting"


def test_max_turns_limit(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    config.values["board.max_turns"] = 2
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()                                                   # start 1
    assert wait_until(lambda: master_count(args) == 1, 1.0)
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)
    bridge.procs.clear()
    comment_on(client, 11, OWNER, "stop", 2000)
    bridge.step()
    comment_on(client, 11, OWNER, "ok", 3000)
    bridge.step()                                                  # start 2 (resume)
    assert wait_until(lambda: master_count(args) == 2, 1.0)
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)
    bridge.procs.clear()
    comment_on(client, 11, OWNER, "stop", 4000)
    bridge.step()
    comment_on(client, 11, OWNER, "ok", 5000)
    bridge.step()
    bridge.step()
    assert master_count(args) == 2                                     # no third start
    assert any("Limit reached" in t and "max_turns" in t for _, t in client.added)


# ---------------------------------------------------------------------------
# requirement 8: the board is unreachable
# ---------------------------------------------------------------------------

def test_cards_error_is_logged_and_retried(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient(fail={"cards": board.BoardError("boom")})
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    bridge.step()
    assert_not_started(args)
    client.fail.clear()
    bridge.step()
    assert wait_until(lambda: master_count(args) == 1, 1.0)
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)


def test_comments_error_does_not_kill_the_look(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient(fail={"comments": board.BoardError("comments down")})
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert_not_started(args)
    client.fail.clear()
    bridge.step()
    assert wait_until(lambda: master_count(args) == 1, 1.0)
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)


# ---------------------------------------------------------------------------
# requirement 9: which project folder a card gets
# ---------------------------------------------------------------------------

def test_project_resolution_is_explicit_only(tmp_path):
    client = FakeClient()
    bridge = make_bridge(make_config(projects={"main": "/a", "zwo": "/b"}), client, tmp_path, Clock())
    assert bridge.project({"text": "Projekt: zwo"}) == "/b"
    assert bridge.project({"text": "first line\nProject: main\nmore"}) == "/a"
    assert bridge.project({"text": "Projekt: main"}) == "/a"        # case-sensitive name match
    assert bridge.project({"text": "no line here"}) is None          # two projects, no line: unclear
    assert bridge.project({"text": "Projekt: unknown"}) is None
    single = make_bridge(make_config(projects={"only": "/c"}), client, tmp_path, Clock())
    assert single.project({"text": "no line here"}) == "/c"          # exactly one configured: it is used


def test_unclear_project_blocks_start_with_a_hint(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: unknown", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    bridge.step()
    assert_not_started(args)
    assert any("Which project?" in t for _, t in client.added)


# ---------------------------------------------------------------------------
# requirement 10 (integration): long results are split when posted
# ---------------------------------------------------------------------------

def test_long_result_is_posted_in_parts(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    out = result_json("x" * 45_000 + "\nBOARD_DONE")
    env(ARGS=args, STDIN=stdin, OUT=out)
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: bridge.procs.get("11") and bridge.procs["11"].poll() is not None, 2.0)
    bridge.step()
    posted = [t for cid, t in client.added if t.startswith("x")]
    assert len(posted) >= 3
    assert all(len(t) <= board_service.COMMENT_LIMIT for t in posted)
    assert "".join(posted) == "x" * 45_000


# ---------------------------------------------------------------------------
# requirement 2: lokal label while waiting also blocks a continuation
# ---------------------------------------------------------------------------

def test_local_label_while_waiting_blocks_continuation(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, OUT=result_json("done\nBOARD_DONE"))
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: bridge.procs.get("11") and bridge.procs["11"].poll() is not None, 2.0)
    bridge.step()
    assert bridge.cards["11"]["status"] == "waiting"
    # the owner labels it local and then comments: nothing may start again
    before = master_count(args)
    client.cards_list[0]["labels"] = ["lokal"]
    comment_on(client, 11, OWNER, "continue please", 2000)
    bridge.step()
    time.sleep(0.1)
    assert master_count(args) == before                  # no second start
    assert any("Local cards" in t for _, t in client.added)


# ---------------------------------------------------------------------------
# requirement 5: closing semantics
# ---------------------------------------------------------------------------

def test_approval_during_turn_does_not_close(env, paths, tmp_path):
    """An approval comment written while the master runs continues it; it does not close the card."""
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: bridge.cards["11"]["status"] == "running", 1.0)
    comment_on(client, 11, OWNER, "ok", 2000)          # approval while running: not a close
    bridge.step()
    assert bridge.cards["11"]["status"] == "running"
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)


def test_comment_on_closed_card_reopens_it(env, paths, tmp_path):
    """A card that was closed (status done) starts again when the owner comments on it."""
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, OUT=result_json("done\nBOARD_DONE"))
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: bridge.procs.get("11") and bridge.procs["11"].poll() is not None, 2.0)
    bridge.step()                                        # result posted, status waiting
    comment_on(client, 11, OWNER, "ok", 2000)
    bridge.step()
    assert bridge.cards["11"]["status"] == "done"          # closed
    comment_on(client, 11, OWNER, "do more please", 3000)  # reopens it
    bridge.step()
    assert wait_until(lambda: bridge.cards["11"]["status"] == "running", 1.0)
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)


def test_unknown_card_in_done_column_is_ignored(env, paths, tmp_path):
    """A card in the Done column the bridge does not know stays unknown, even with an approval."""
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", column="Fertig", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    bridge.step()
    assert_not_started(args)
    assert "11" not in bridge.cards


# ---------------------------------------------------------------------------
# requirement 6: max_masters, the oldest approval first
# ---------------------------------------------------------------------------

def test_max_masters_starts_the_oldest_approval_first(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000),
                         make_card(12, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1500)            # older approval
    add_comment(client, 12, OWNER, "ok", 2500)            # newer approval
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)}, values={"board.max_masters": 1})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: master_count(args) == 1, 1.0)
    time.sleep(0.1)
    assert master_count(args) == 1                        # only one master
    lines = Path(args).read_text().splitlines()
    assert len(lines) == 1
    # the running master belongs to the card with the older approval
    assert bridge.cards["11"]["status"] == "running"
    assert bridge.cards["12"]["status"] != "running"
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)

# ---------------------------------------------------------------------------
# requirement 3: a crash between state and start never double-starts, never loses a result
# ---------------------------------------------------------------------------

def test_popen_failure_says_so_and_never_starts_twice(env, paths, tmp_path, monkeypatch):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})

    def boom(*a, **k):
        raise OSError("fork failed")

    monkeypatch.setattr(board_service.subprocess, "Popen", boom)
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert bridge.cards["11"]["status"] == "waiting"      # the question is queued, nothing runs
    monkeypatch.undo()

    bridge2 = make_bridge(config, client, tmp_path, Clock())   # a new bridge takes over
    bridge2.step()
    assert_not_started(args)
    assert any("could not be started" in t for _, t in client.added)
    assert bridge2.cards["11"]["status"] == "waiting"
    bridge2.step()
    assert_not_started(args)                               # never a second start for the same comment


def test_add_comment_failure_keeps_the_result_for_the_next_bridge(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient(fail={"add_comment": board.BoardError("posting down")})
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, OUT=result_json("All done.\nBOARD_DONE"))
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()                                            # starts the master
    assert wait_until(lambda: bridge.procs.get("11") and bridge.procs["11"].poll() is not None, 2.0)
    bridge.step()                                              # reap wants to post, add_comment fails
    assert not any(t.startswith("All done.") for _, t in client.added)
    client.fail.clear()
    bridge2 = make_bridge(config, client, tmp_path, Clock())     # new bridge: the result is not lost
    bridge2.step()
    assert wait_until(lambda: any(t.startswith("All done.") for _, t in client.added), 1.0)
    bridge2.step()
    assert sum(1 for _, t in client.added if t.startswith("All done.")) == 1   # exactly once


def test_move_card_failure_is_retried_until_the_card_moves(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient(fail={"move_card": board.BoardError("moving down")})
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, OUT=result_json("All done.\nBOARD_DONE"))
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: bridge.procs.get("11") and bridge.procs["11"].poll() is not None, 2.0)
    bridge.step()
    assert not client.moved                                        # the move failed
    client.fail.clear()
    bridge2 = make_bridge(config, client, tmp_path, Clock())         # new bridge retries
    bridge2.step()
    assert (11, 3) in client.moved                                    # In Arbeit
    assert wait_until(lambda: any(t.startswith("All done.") for _, t in client.added), 1.0)
    bridge2.step()
    assert (11, 4) in client.moved                                    # Wartet
    assert sum(1 for _, t in client.added if t.startswith("All done.")) == 1   # exactly once


# ---------------------------------------------------------------------------
# requirement 7: a new bridge while the old process runs
# ---------------------------------------------------------------------------

def test_new_bridge_takes_over_a_finished_turns_result(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, OUT=result_json("All done.\nBOARD_DONE"))
    config = make_config(projects={"main": str(tmp_path)})
    bridge1 = make_bridge(config, client, tmp_path, Clock())
    bridge1.step()
    assert wait_until(lambda: bridge1.procs.get("11") and bridge1.procs["11"].poll() is not None, 2.0)
    # the old bridge is gone; a new one must post the finished result and not start anything again
    bridge2 = make_bridge(config, client, tmp_path, Clock())
    bridge2.step()
    assert wait_until(lambda: any(t.startswith("All done.") for _, t in client.added), 1.0)
    time.sleep(0.1)
    assert master_count(args) == 1
    assert bridge2.cards["11"]["status"] == "waiting"


# ---------------------------------------------------------------------------
# requirement 8: BoardError from any method, one after the other
# ---------------------------------------------------------------------------

BOARD_METHODS = ["cards", "card", "comments", "add_comment", "edit_comment",
                 "move_card", "kanban_view", "buckets"]


@pytest.mark.parametrize("method", BOARD_METHODS)
def test_board_error_from_any_method_does_not_escape_step(env, paths, tmp_path, method):
    folder, args, stdin = paths
    client = FakeClient(fail={method: board.BoardError(f"{method} down")})
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000),
                         make_card(12, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    add_comment(client, 12, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()                       # must not raise
    client.fail.clear()
    bridge.step()                       # everything goes on afterwards
    assert wait_until(lambda: master_count(args) == 2, 1.0)
    for pid in [bridge.procs["11"].pid, bridge.procs["12"].pid]:
        os.killpg(pid, signal.SIGKILL)


def test_cards_error_keeps_other_cards_going(env, paths, tmp_path):
    """While cards() fails nothing happens; once it works again both approved cards start."""
    folder, args, stdin = paths
    client = FakeClient(fail={"cards": board.BoardError("down")})
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000),
                         make_card(12, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    add_comment(client, 12, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    bridge.step()
    assert_not_started(args)
    client.fail.clear()
    bridge.step()
    assert wait_until(lambda: master_count(args) == 2, 1.0)
    for pid in [bridge.procs["11"].pid, bridge.procs["12"].pid]:
        os.killpg(pid, signal.SIGKILL)


# ---------------------------------------------------------------------------
# requirement 9: a path in the card is never used as a project
# ---------------------------------------------------------------------------

def test_path_in_card_is_never_used_as_folder(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: /etc\nmore text", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    bridge.step()
    assert_not_started(args)
    assert any("Which project?" in t for _, t in client.added)


def test_removing_project_from_config_blocks_continuing(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: master_count(args) == 1, 1.0)
    pid = bridge.procs["11"].pid
    os.killpg(pid, signal.SIGKILL)                       # end the first turn
    assert wait_until(lambda: not run_log._alive(pid))
    config.board_projects = {}                             # the project is removed
    comment_on(client, 11, OWNER, "go on", 2000)
    bridge.step()
    time.sleep(0.1)
    assert master_count(args) == 1                          # no new start
    assert any("Which project?" in t for _, t in client.added)


# ---------------------------------------------------------------------------
# requirement 10: a second bridge (run()) returns 1
# ---------------------------------------------------------------------------

def test_run_returns_1_when_lock_is_held(tmp_path):
    import fcntl
    config = make_config()
    with open(tmp_path / "lock", "a+", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert board_service.run(config, folder=tmp_path) == 1   # never reaches board.check


def test_max_turns_limit_resets_after_a_day(env, paths, tmp_path):
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, HANG=30)
    clock = Clock()
    config = make_config(projects={"main": str(tmp_path)})
    config.values["board.max_turns"] = 2
    bridge = make_bridge(config, client, tmp_path, clock)
    bridge.step()                                                    # start 1
    assert wait_until(lambda: master_count(args) == 1, 1.0)
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)
    bridge.procs.clear()
    comment_on(client, 11, OWNER, "stop", 2000)
    bridge.step()
    comment_on(client, 11, OWNER, "ok", 3000)
    bridge.step()                                                      # start 2 (resume)
    assert wait_until(lambda: master_count(args) == 2, 1.0)
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)
    bridge.procs.clear()
    comment_on(client, 11, OWNER, "stop", 4000)
    bridge.step()
    comment_on(client, 11, OWNER, "ok", 5000)
    bridge.step()
    bridge.step()
    assert master_count(args) == 2                                       # limit reached
    clock.advance(board_service.DAY + 1)
    comment_on(client, 11, OWNER, "stop", 6000)
    bridge.step()
    comment_on(client, 11, OWNER, "ok", 7000)
    bridge.step()
    assert wait_until(lambda: master_count(args) == 3, 1.0)                  # after 24 h: allowed again
    os.killpg(bridge.procs["11"].pid, signal.SIGKILL)


def test_text_changed_after_the_answer_is_not_passed_on(env, paths, tmp_path):
    """Also while a session waits, a comment only covers the text that stood there when it was written."""
    folder, args, stdin = paths
    client = FakeClient()
    client.cards_list = [make_card(11, text="Projekt: main", updated=1000)]
    add_comment(client, 11, OWNER, "ok", 1000)
    env(ARGS=args, STDIN=stdin, OUT=result_json("Which one?\nBOARD_QUESTION"))
    config = make_config(projects={"main": str(tmp_path)})
    bridge = make_bridge(config, client, tmp_path, Clock())
    bridge.step()
    assert wait_until(lambda: bridge.procs.get("11") and bridge.procs["11"].poll() is not None, 2.0)
    bridge.step()                                        # question posted, status waiting
    comment_on(client, 11, OWNER, "the first one", 2000)
    client.cards_list[0].update(text="Projekt: main\nsomething else", updated=2500)   # changed by anybody after the answer
    for _ in range(6):
        bridge.step()
    assert master_count(args) == 1 and bridge.cards["11"]["status"] == "waiting"
    assert sum("changed after your comment" in t for _, t in client.added) == 1       # said once
    comment_on(client, 11, OWNER, "yes, like that", 3000)
    # changed again between the look and the start: that is caught as well
    client.card_override = {11: {**client.cards_list[0], "text": "Projekt: main\nchanged in between"}}
    bridge.step()
    assert master_count(args) == 1
    client.card_override = None
    bridge.step()
    assert wait_until(lambda: master_count(args) == 2, 2.0)
    assert wait_until(lambda: "something else" in Path(stdin).read_text(), 2.0)
    prompt = Path(stdin).read_text()
    assert "the first one" in prompt and "yes, like that" in prompt                   # no answer is lost
