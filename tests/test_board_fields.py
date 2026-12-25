"""Card fields: order, dates, assignee, progress and repeating cards (tools/board_service.py, tools/board.py)."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_board_switch as t  # noqa: E402
import test_board_service as h  # noqa: E402
import board  # noqa: E402
import board_service as bs  # noqa: E402

FUTURE = bs.board_time(time.time() + 86400)
PAST = bs.board_time(time.time() - 86400)


@pytest.fixture
def s(tmp_path):
    setup = t.Setup(tmp_path)
    yield setup
    setup.close_session()


def written(s, card=1):
    result = {}
    for card_id, fields in getattr(s.client, "fields", []):
        if card_id == card:
            result.update(fields)
    return result


def test_a_turn_fills_start_and_assignee_and_a_closed_card_its_end(s):
    bridge = s.bridge()
    bridge.step()
    s.say("ok"), bridge.step()
    assert s.client.who[1] == {99} and written(s)["start_date"].endswith("Z")
    assert h.wait_until(lambda: all(p.poll() is not None for p in bridge.procs.values()))
    bridge.step()
    assert s.client.who[1] == {h.OWNER}
    s.say("ok"), bridge.step(), bridge.step()
    assert s.rec()["status"] == "done" and written(s)["percent_done"] == 1 and "end_date" in written(s) and "done" not in written(s)


def test_nothing_begins_before_the_start_date(s):
    s.client.cards_list[0]["start"] = FUTURE
    bridge = s.bridge()
    bridge.step()
    s.say("ok")
    for _ in range(6):
        bridge.step()
    assert not s.starts() and sum("start date" in x for _, x in s.client.added) == 1
    s.client.cards_list[0]["start"] = PAST
    s.run_turn(bridge)
    assert len(s.starts()) == 1 and "start_date" not in written(s)       # the date of the owner stays


def test_priority_then_due_date_decide(s):
    s.config.values["board.max_masters"] = 1
    s.client.cards_list = [h.make_card(1), {**h.make_card(2), "due": FUTURE}, {**h.make_card(3), "due": PAST}, {**h.make_card(4), "priority": 5}]
    bridge = s.bridge()
    bridge.step()
    order = []
    for card in (1, 2, 3, 4):
        s.say("ok", card=card)
    bridge.start = lambda card_id, rec: order.append(card_id)
    bridge.step()
    assert order == ["4", "3", "2", "1"]


def test_progress_from_the_steps_never_reaches_100(s):
    bs.attach(s.config, card_id=1, **s.at)
    steps = s.project / ".orchestra/board-1.md"
    steps.parent.mkdir()
    bridge = s.bridge()
    steps.write_text("✓ a\n▶ b\n○ c\n○ d"), bridge.step()
    assert written(s)["percent_done"] == 0.25
    steps.write_text("✓ a\n✓ b"), bridge.step()
    assert written(s)["percent_done"] == 0.95


def test_a_repeating_card_starts_over_with_a_new_approval(s):
    s.client.cards_list[0]["repeats"] = True
    bridge = s.bridge()
    bridge.step()
    s.say("ok")
    s.run_turn(bridge)
    first = s.starts()[0].split("--session-id ")[1]
    s.say("ok")
    for _ in range(6):
        bridge.step()
    assert [f for _, f in s.client.fields].count({"done": True}) == 1
    assert s.client.moved[-1] == (1, 1) and written(s)["percent_done"] == 0          # column Ideen
    assert s.rec()["status"] == "new" and len(s.starts()) == 1
    s.say("ok")
    s.run_turn(bridge)
    assert len(s.starts()) == 2 and first not in s.starts()[1] and "--session-id" in s.starts()[1]


def test_field_errors_do_not_stop_the_work_and_are_tried_again(s):
    real, failing = s.client.set_fields, [True]

    def set_fields(card, **fields):
        if failing[0]:
            raise board.BoardError("no right")
        real(card, **fields)
    s.client.set_fields = set_fields
    bridge = s.bridge()
    bridge.step()
    s.say("ok")
    s.run_turn(bridge)
    assert s.rec()["kind"] == "done"
    failing[0] = False
    bridge.step()
    assert "start_date" in written(s)


def test_a_label_names_the_project(s):
    s.config.board_projects["other"] = "/other"
    bridge = s.bridge()
    assert bridge.project({"text": "", "labels": ["x", "demo"]}) == str(s.project)
    assert bridge.project({"text": "", "labels": ["demo", "other"]}) is None
    assert bridge.project({"text": "Projekt: other", "labels": ["demo"]}) == "/other"


def worker(s, name, state):
    folder = s.project / ".orchestra" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "run.json").write_text('{"status": "%s"}' % state)


def with_parts(s):
    s.client.make_part = lambda parent, card: s.client.__dict__.setdefault("made", []).append((parent, card))
    bs.attach(s.config, card_id=1, **s.at)
    bs.subtask(s.config, "Collect examples", "t1", 4, client=s.client, session_id="s-1", folder=s.folder)
    return s.bridge()


def test_a_subtask_follows_its_worker(s):
    bridge = with_parts(s)
    assert s.client.made == [("1", 50)] and written(s, 50) == {"priority": 4} and s.client.moved[-1] == (50, 2)
    bridge.step()
    assert s.client.moved[-1] == (50, 2)                    # planned, not started
    worker(s, "t1", "running"), bridge.step(), bridge.step()
    assert s.client.moved[-1] == (50, 3) and s.client.who[50] == {99}
    worker(s, "t1", "DONE"), bridge.step(), bridge.step()
    assert s.client.moved[-1] == (50, 5) and written(s, 50)["percent_done"] == 1 and s.client.who[50] == set()


def test_an_ok_on_a_subtask_starts_nothing(s):
    bridge = with_parts(s)
    bridge.step()
    s.say("ok", card=50)
    for _ in range(4):
        bridge.step()
    assert not s.starts() and s.rec("50")["status"] == "part"
    assert sum("main card" in x for c, x in s.client.added if c == 50) == 1
    s.client.cards_list.append({**h.make_card(60), "is_part": True})            # unknown, e.g. after a lost state file
    s.say("ok", card=60), bridge.step(), bridge.step()
    assert not s.starts() and "60" not in bridge.cards


def test_open_subtasks_end_with_the_main_card(s):
    bridge = with_parts(s)
    bridge.step()
    s.close_session()
    bridge.step()
    bridge.cards["1"]["status"] = "done"
    bridge.save()
    bridge.step(), bridge.step()
    assert s.rec("50")["kind"] == "closed" and s.client.moved[-1] == (50, 5)


def test_subtasks_do_not_block_the_handover_and_never_become_cards(s):
    bridge = with_parts(s)
    for command in (lambda: bs.handover(s.config, text="x", card_id=50, **s.at), lambda: bs.take(s.config, client=s.client, card_id=50, folder=s.folder)):
        with pytest.raises(bs.CommandError, match="subtask"):
            command()
    part = s.client.cards_list.pop()
    bridge.step()
    s.client.cards_list.append(part)
    s.say("ok", card=50), bridge.step(), bridge.step()
    assert s.rec("50")["status"] == "part" and not s.starts()
    bs.handover(s.config, text="stand", **s.at)
    assert s.rec()["status"] == "leaving"


def test_subtask_refusals(s):
    with pytest.raises(bs.CommandError, match="no card"):
        bs.subtask(s.config, "x", "t1", client=s.client, session_id="s-1", folder=s.folder)
    with pytest.raises(bs.CommandError, match="priority"):
        bs.subtask(s.config, "x", "t1", 9, client=s.client, session_id="s-1", folder=s.folder)
    with_parts(s)
    bs.subtask(s.config, "again", "t1", client=s.client, session_id="s-1", folder=s.folder)
    assert len(s.client.made) == 1


def test_unset_dates_are_none():
    got = board._fields({"start_date": "0001-01-01T00:00:00Z", "due_date": None, "repeat_mode": 1, "assignees": None})
    assert got == {"priority": 0, "percent": 0, "start": None, "due": None, "end": None, "repeats": True, "assignees": [], "is_part": False}


def test_only_the_named_fields_are_sent_and_304_is_no_error(monkeypatch, tmp_path):
    import http.server
    import threading
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_PATCH(self):
            seen.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(304)
            self.end_headers()

        def log_message(self, *_):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    key = tmp_path / "key"
    key.write_text("tk_x")
    key.chmod(0o600)
    config = h.make_config({"board.url": f"http://127.0.0.1:{server.server_port}", "board.key_file": str(key)})
    try:
        board.Client(config).set_fields(7, percent_done=0.5)
    finally:
        server.shutdown()
    assert seen == [("/api/v2/tasks/7", b'{"percent_done": 0.5}')]
