"""Tests for tools/board.py (the Vikunja board connection) and the board part of the configuration.

A fake Vikunja HTTP server (http.server in a thread) stands in for the real board: no real
server, no network beyond 127.0.0.1, nothing installed. Every rule of the brief gets a test:
paging (≤50 per page, also inside every column and for comments), the key never in any output,
foreign authors never count for approval(), cross-host and cross-scheme redirects must not carry
the key, board off changes nothing, approval() word rules, notify() failure only warns,
project configs cannot set [board].
"""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import board  # noqa: E402
import orch_config  # noqa: E402

TOKEN = "vkn_test_token_42secret"


def empty_env(tmp):
    """env dict that points the configuration files at the temp directory."""
    return {"ORCHESTRA_ENV": os.path.join(tmp, "does-not-exist.env"),
            "ORCHESTRA_CONFIG": os.path.join(tmp, "config.toml")}


def write_user_config(tmp, text):
    with open(os.path.join(tmp, "config.toml"), "w", encoding="utf-8") as file:
        file.write(text)


def write_key_file(tmp, token=TOKEN, mode=0o600):
    path = os.path.join(tmp, "board-token")
    with open(path, "w", encoding="utf-8") as file:
        file.write(token + "\n")
    os.chmod(path, mode)
    return path


# ---------------------------------------------------------------------------
# fake Vikunja server
# ---------------------------------------------------------------------------

class FakeVikunja:
    """State of the fake board: tasks, comments, buckets, and everything the server saw."""

    def __init__(self):
        self.project = 1
        self.views = [{"id": 7, "view_kind": "kanban"}, {"id": 8, "view_kind": "filter"}]
        self.buckets = [{"id": 100, "title": "Ideas"}]
        self.tasks = []            # [{"id", "title", "description", "bucket_id", "created_by", "created"}]
        self.comments = {}         # task id -> [{"id", "author", "comment", "created"}]
        self.user = {"id": 99, "username": "bot-orchestra"}
        self.requests = []         # (method, path, authorization header or None)
        self.moves = []            # recorded {"task_id", "bucket"}
        self.created_tasks = []    # recorded bodies of PUT /projects/{id}/tasks
        self.user_redirect = None  # when set: /api/v1/user answers 302 to this Location (once)
        self.redirects = 0
        self.force_status = None   # when set: every API path answers this status
        self.body_log = []         # recorded JSON bodies of PUT/POST


class FakeHandler(BaseHTTPRequestHandler):
    vikunja = None  # set per test class instance

    def log_message(self, *args):
        pass

    # -- helpers ------------------------------------------------------------
    def _auth(self):
        return self.headers.get("Authorization")

    def _record(self, method, body):
        state = self.vikunja
        state.requests.append((method, self.path, self._auth()))
        if body is not None:
            state.body_log.append(body)

    def _send(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _raw(self, status, headers=(), body=b""):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        return json.loads(raw) if raw else None

    def _query(self):
        return urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)

    # -- routes -----------------------------------------------------------------
    def do_GET(self):
        state = self.vikunja
        self._record("GET", None)
        if state.force_status is not None and not self.path.startswith("/api/v1/evil"):
            return self._raw(state.force_status)
        path = urllib.parse.urlsplit(self.path).path
        query = self._query()
        parts = [p for p in path.split("/") if p]  # api, v1, ...
        try:
            if path == "/api/v1/user":
                if state.user_redirect and state.redirects < 1:
                    state.redirects += 1
                    return self._raw(302, [("Location", state.user_redirect)])
                return self._send(state.user)
            # /api/v1/projects/{project}/...
            if len(parts) >= 4 and parts[2] == "projects":
                project = parts[3]
                if project != str(state.project):
                    return self._raw(404)
                if len(parts) == 5 and parts[4] == "views":
                    return self._send(state.views)
                if len(parts) >= 6 and parts[4] == "views":
                    view, what = parts[5], parts[6] if len(parts) > 6 else ""
                    if what == "buckets":
                        if len(parts) == 8 and parts[7] == "tasks":
                            return self._send({"ok": True})
                        return self._send(state.buckets)
                    if what == "tasks":
                        return self._send(self._column_response(query))
                if len(parts) == 5 and parts[4] == "tasks" and len(parts) == 5:
                    return self._send([])
            # /api/v1/tasks/{id}/comments — at most 50 per page, oldest first
            m = re.fullmatch(r"/api/v1/tasks/(\d+)/comments", path)
            if m:
                comments = sorted(state.comments.get(int(m.group(1)), []), key=lambda c: c["id"])
                per_page = min(int(query.get("per_page", ["50"])[0]), 50)   # the server caps at 50
                page = int(query.get("page", ["1"])[0])
                start = (page - 1) * per_page
                return self._send(comments[start:start + per_page])
        except Exception:
            pass
        return self._raw(404)

    def _column_response(self, query):
        """The real server answers a kanban tasks query with a list of COLUMNS, each holding at most
        `per_page` of its tasks (or null when empty); the number of columns is the same on every page."""
        state = self.vikunja
        per_page = min(int(query.get("per_page", ["50"])[0]), 50)   # the server caps at 50
        page = int(query.get("page", ["1"])[0])
        columns = []
        for bucket in state.buckets:
            tasks = sorted((t for t in state.tasks if t.get("bucket_id") == bucket["id"]),
                          key=lambda t: t["id"])
            start = (page - 1) * per_page
            batch = tasks[start:start + per_page]
            columns.append({"id": bucket["id"], "title": bucket["title"], "count": len(tasks),
                            "tasks": batch if batch else None})
        return columns

    def do_PUT(self):
        state = self.vikunja
        body = self._read_body()
        self._record("PUT", body)
        if state.force_status is not None:
            return self._raw(state.force_status)
        path = urllib.parse.urlsplit(self.path).path
        parts = [p for p in path.split("/") if p]
        try:
            if len(parts) >= 5 and parts[2] == "projects" and parts[3] == str(state.project):
                if parts[4] == "tasks":
                    state.created_tasks.append(body)
                    task = {"id": len(state.tasks) + 1, "title": body.get("title"),
                            "description": body.get("description"), "bucket_id": None,
                            "created_by": state.user, "created": "2026-01-01T00:00:00+00:00"}
                    state.tasks.append(task)
                    return self._send(task, 201)
                if parts[4] == "views" and len(parts) >= 6:
                    # create a bucket (column): PUT .../views/{view}/buckets
                    if len(parts) == 7 and parts[6] == "buckets":
                        new = {"id": max([b["id"] for b in state.buckets] + [0]) + 1, "title": body.get("title")}
                        state.buckets.append(new)
                        return self._send(new, 201)
            m = re.fullmatch(r"/api/v1/tasks/(\d+)/comments", path)
            if m:
                task_id = int(m.group(1))
                comment = {"id": len(state.comments.get(task_id, [])) + 1, "author": state.user,
                           "comment": body.get("comment"), "created": "2026-01-02T00:00:00+00:00"}
                state.comments.setdefault(task_id, []).append(comment)
                return self._send(comment, 201)
        except Exception:
            pass
        return self._raw(404)

    def do_POST(self):
        state = self.vikunja
        body = self._read_body()
        self._record("POST", body)
        path = urllib.parse.urlsplit(self.path).path
        parts = [p for p in path.split("/") if p]
        # move: POST /api/v1/projects/{p}/views/{v}/buckets/{b}/tasks  {"task_id": n}
        if len(parts) == 9 and parts[2] == "projects" and parts[4] == "views" and parts[6] == "buckets" \
                and parts[8] == "tasks":
            state.moves.append({"task_id": (body or {}).get("task_id"), "bucket": parts[7]})
            return self._send({"ok": True})
        return self._raw(404)


class FakeNtfy:
    """Records the message bodies that notify() sends."""

    def __init__(self):
        self.bodies = []


class NtfyHandler(BaseHTTPRequestHandler):
    ntfy = None

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.ntfy.bodies.append(self.rfile.read(length).decode("utf-8"))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


def serve(handler_cls, state):
    # a per-server subclass keeps each server's state separate (the handlers are class-level)
    cls = type("BoundHandler", (handler_cls,), {"vikunja": state, "ntfy": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), cls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def board_url(server):
    return f"http://127.0.0.1:{server.server_address[1]}"


def make_config(tmp, url="none", key_file=None, project=0, owner_id=0, notify_url="none", columns=None):
    """A configuration loaded from a generated user config.toml in tmp."""
    lines = ["[board]"]
    lines.append(f'url = "{url}"')
    if key_file:
        lines.append(f'key_file = "{key_file}"')
    lines.append(f"project = {project}")
    lines.append(f"owner_id = {owner_id}")
    lines.append(f'notify_url = "{notify_url}"')
    if columns:
        lines.append("")
        lines.append("[board.column]")
        for name, title in columns.items():
            lines.append(f'{name} = "{title}"')
    write_user_config(tmp, "\n".join(lines) + "\n")
    return orch_config.load_config(project=None, env=empty_env(tmp))


@contextlib.contextmanager
def environ(**updates):
    old = {name: os.environ.get(name) for name in updates}
    os.environ.update(updates)
    try:
        yield
    finally:
        for name, value in old.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def run_main(args):
    """Run board.main() and capture stdout/stderr: (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = board.main(["board.py"] + args)
    return code, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------------------
# tests
# ---------------------------------------------------------------------------

class TestConfig(unittest.TestCase):
    def test_board_off_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = orch_config.load_config(project=None, env=empty_env(tmp))
        self.assertEqual(config.values["board.url"], "none")
        self.assertEqual(config.values["board.project"], 0)
        self.assertEqual(config.values["board.notify_url"], "none")
        # the default column titles of the brief
        self.assertEqual(config.values["board.column.ideas"], "Ideas")
        self.assertEqual(config.values["board.column.done"], "Done")
        self.assertEqual(config.errors, [])

    def test_board_settings_are_checked_like_the_others(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_user_config(tmp, '[board]\nurl = "ftp://example.com"\n')
            config = orch_config.load_config(project=None, env=empty_env(tmp))
        self.assertTrue(any("board.url" in m["text"] for m in config.errors))

    def test_project_config_cannot_set_board(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = os.path.join(tmp, "project")
            os.makedirs(os.path.join(project, ".orchestra"))
            with open(os.path.join(project, ".orchestra", "config.toml"), "w", encoding="utf-8") as file:
                file.write('[board]\nurl = "http://evil.example.com"\nproject = 666\n'
                          'owner_id = 1\n[board.column]\nideas = "hacked"\n')
            config = orch_config.load_config(project=project, env=empty_env(tmp))
        self.assertEqual(config.values["board.url"], "none")
        self.assertEqual(config.values["board.project"], 0)
        self.assertEqual(config.values["board.owner_id"], 0)
        self.assertEqual(config.values["board.column.ideas"], "Ideas")
        self.assertTrue(any(m["level"] == "hint" and "must not be set in this file" in m["text"]
                            for m in config.messages))

    def test_board_projects_must_be_absolute_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_user_config(tmp, '[board.projects]\ngood = "/home/me/service"\nbad = "relative/path"\n')
            config = orch_config.load_config(project=None, env=empty_env(tmp))
        self.assertEqual(config.board_projects, {"good": "/home/me/service"})
        self.assertTrue(any("absolute folder" in m["text"] for m in config.errors))

    def test_key_file_mode_is_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp, mode=0o644)
            config = make_config(tmp, url="http://127.0.0.1:9", key_file=key)
            self.assertTrue(any("board.key_file" in m["text"] and "chmod 600" in m["text"] for m in config.errors))
            key = write_key_file(tmp, mode=0o600)
            config = make_config(tmp, url="http://127.0.0.1:9", key_file=key)
            self.assertFalse([m for m in config.errors if "board.key_file" in m["text"]])


class TestHtmlToText(unittest.TestCase):
    def test_line_breaks_are_kept(self):
        self.assertEqual(board.html_to_text("<p>one</p><p>two</p>"), "one\n\ntwo")
        self.assertEqual(board.html_to_text("line<br>break"), "line\nbreak")
        self.assertEqual(board.html_to_text("<b>bold</b> text"), "bold text")
        self.assertEqual(board.html_to_text(""), "")
        self.assertEqual(board.html_to_text(None), "")

    def test_entities_are_unescaped(self):
        self.assertEqual(board.html_to_text("<p>a &amp; b</p>"), "a & b")


class TestApproval(unittest.TestCase):
    OWNER = 42
    SEEN = "2026-01-01T10:00:00+00:00"

    def card(self, seen=None):
        return {"title": "t", "description": "d", "seen": self.SEEN if seen is None else seen}

    def comment(self, author_id, text, time, cid):
        return {"id": cid, "author_id": author_id, "time": time, "text": text}

    def test_approval_word_newer_than_text_is_approved(self):
        comments = [self.comment(self.OWNER, "ok", "2026-01-01T10:00:01+00:00", 1)]
        self.assertTrue(board.approval(self.card(), comments, self.OWNER))

    def test_text_first_seen_together_with_its_approval_is_approved(self):
        """The approval itself sets the card's `updated` to its own second."""
        comments = [self.comment(self.OWNER, "ok", self.SEEN, 1)]
        self.assertTrue(board.approval(self.card(), comments, self.OWNER))

    def test_approval_older_than_text_is_not_approved(self):
        comments = [self.comment(self.OWNER, "ok", "2026-01-01T09:59:59+00:00", 1)]
        self.assertFalse(board.approval(self.card(), comments, self.OWNER))

    def test_every_approval_word_in_any_shape(self):
        for word in ("ok", "go", "los", "freigegeben"):
            for shape in (word, word.upper(), f" {word} ", f"{word}.", f"{word}!", f"{word}.!"):
                comments = [self.comment(self.OWNER, shape, "2026-01-01T10:00:01+00:00", 1)]
                self.assertTrue(board.approval(self.card(), comments, self.OWNER), (word, shape))

    def test_not_exactly_an_approval_word_never_approves(self):
        for text in ("okay", "ok go", "no", "go home", "los! please wait", ""):
            comments = [self.comment(self.OWNER, text, "2026-01-01T10:00:01+00:00", 1)]
            self.assertFalse(board.approval(self.card(), comments, self.OWNER), text)

    def test_foreign_authors_never_count(self):
        comments = [self.comment(7, "ok", "2026-01-01T10:00:01+00:00", 1),
                    self.comment(8, "go", "2026-01-01T10:00:02+00:00", 2)]
        self.assertFalse(board.approval(self.card(), comments, self.OWNER))

    def test_a_later_non_approval_comment_of_the_owner_cancels(self):
        comments = [self.comment(self.OWNER, "ok", "2026-01-01T10:00:01+00:00", 1),
                    self.comment(self.OWNER, "wait", "2026-01-01T10:00:02+00:00", 2)]
        self.assertFalse(board.approval(self.card(), comments, self.OWNER))

    def test_foreign_non_approval_comments_do_not_cancel(self):
        comments = [self.comment(self.OWNER, "ok", "2026-01-01T10:00:01+00:00", 1),
                    self.comment(7, "wait", "2026-01-01T10:00:02+00:00", 2)]
        self.assertTrue(board.approval(self.card(), comments, self.OWNER))

    def test_no_owner_comment_is_not_approved(self):
        self.assertFalse(board.approval(self.card(), [], self.OWNER))
        self.assertFalse(board.approval(self.card(), [self.comment(7, "ok", "2026-01-01T10:00:01+00:00", 1)],
                                         self.OWNER))

    def test_same_second_ties_break_by_comment_id(self):
        time = self.SEEN
        later = "2026-01-01T10:00:00+00:00"  # same second as seen on purpose
        comments = [self.comment(self.OWNER, "wait", later, 5),
                    self.comment(self.OWNER, "ok", later, 3)]
        # the newest owner comment (id 5) is not an approval word -> not approved
        self.assertFalse(board.approval(self.card(), comments, self.OWNER))
        comments = [self.comment(self.OWNER, "ok", later, 5),
                    self.comment(self.OWNER, "wait", later, 3)]
        self.assertTrue(board.approval(self.card(), comments, self.OWNER))

    def test_card_without_seen_is_an_error(self):
        with self.assertRaises(ValueError):
            board.approval({"title": "t"}, [], self.OWNER)

    def test_times_may_be_numbers_or_naive_strings(self):
        comments = [self.comment(self.OWNER, "go", "2026-01-01T10:00:01", 1)]
        self.assertTrue(board.approval({"title": "t", "description": "d", "seen": 0}, comments, self.OWNER))


class TestClient(unittest.TestCase):
    def setUp(self):
        self.state = FakeVikunja()
        self.state.tasks = [{"id": n, "title": f"task {n}", "description": "", "bucket_id": 100,
                             "created_by": {"id": 5, "username": "someone"},
                             "created": "2026-01-01T00:00:00+00:00"} for n in range(1, 121)]
        self.server = serve(FakeHandler, self.state)
        self.addCleanup(self.server.server_close)
        self.url = board_url(self.server)

    def test_list_cards_reads_all_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=self.url, key_file=key, project=1)
            client = board.Client(config)
            cards = client.cards()
        self.assertEqual(len(cards), 120)                       # 50 + 50 + 20, all pages read
        self.assertEqual([c["id"] for c in cards], list(range(1, 121)))
        self.assertEqual(cards[0]["column"], "Ideas")
        self.assertEqual(cards[0]["creator_id"], 5)
        pages = sorted({p for p in self.state.requests if p[1].startswith("/api/v1/projects/1/views/7/tasks")
                        for p in [urllib.parse.parse_qs(urllib.parse.urlsplit(p[1]).query)["page"][0]]})
        self.assertEqual(pages, ["1", "2", "3"])
        self.assertTrue(all(self._auth_ok() for _ in [0]))

    def _auth_ok(self):
        return all(auth == f"Bearer {TOKEN}" for _, path, auth in self.state.requests if path.startswith("/api/v1"))

    def test_the_key_is_never_in_a_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            for url in ("http://127.0.0.1:9", self.url):
                config = make_config(tmp, url=url, key_file=key, project=1)
                client = board.Client(config)
                try:
                    client.cards()
                except board.BoardError as exc:
                    self.assertNotIn(TOKEN, str(exc))
                self.assertNotIn(TOKEN, json.dumps({"url": url}))

    def test_unreachable_board_is_one_sentence(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url="http://127.0.0.1:9", key_file=key, project=1)
            with self.assertRaises(board.BoardError) as caught:
                board.Client(config).current_user()
        self.assertIn("cannot reach", str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_refused_key_is_one_sentence_without_the_key(self):
        self.state.force_status = 401
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=self.url, key_file=key, project=1)
            with self.assertRaises(board.BoardError) as caught:
                board.Client(config).current_user()
        self.assertIn("refused", str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_project_not_shared_is_understandable(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=self.url, key_file=key, project=666)
            with self.assertRaises(board.BoardError) as caught:
                board.Client(config).cards()
        self.assertIn("project 666 is not visible", str(caught.exception))

    def test_unexpected_answer_is_one_sentence(self):
        self.state.force_status = 200
        # force_status sends an empty body with 200 -> not JSON is avoided: empty body -> None -> shape error
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=self.url, key_file=key, project=1)
            with self.assertRaises(board.BoardError):
                board.Client(config).cards()

    def test_create_move_comment_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=self.url, key_file=key, project=1)
            client = board.Client(config)
            task_id = client.create_card("new card", "some text")
            self.assertEqual(task_id, 121)
            client.move_card(task_id, 100)
            client.add_comment(task_id, "ok.")
            comments = client.comments(task_id)
        self.assertEqual(self.state.created_tasks[-1], {"title": "new card", "description": "some text"})
        self.assertEqual(self.state.moves, [{"task_id": 121, "bucket": "100"}])
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0]["author_id"], 99)
        self.assertEqual(comments[0]["text"], "ok.")

    def test_comments_html_becomes_plain_text(self):
        self.state.comments[121] = [{"id": 1, "author": {"id": 42}, "comment": "<p>first</p><p>second<br>line</p>",
                                     "created": "2026-01-01T00:00:00+00:00"}]
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=self.url, key_file=key, project=1)
            comments = board.Client(config).comments(121)
        self.assertEqual(comments[0]["text"], "first\n\nsecond\nline")
        self.assertEqual(comments[0]["author_id"], 42)

    def test_comments_read_all_pages(self):
        # the real server returns at most 50 comments per page, oldest first; all pages must be read
        self.state.comments[121] = [{"id": n, "author": {"id": 42}, "comment": f"c{n}",
                                     "created": "2026-01-01T00:00:00+00:00"} for n in range(1, 121)]
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=self.url, key_file=key, project=1)
            comments = board.Client(config).comments(121)
        self.assertEqual([c["id"] for c in comments], list(range(1, 121)))

    def test_a_later_stop_on_a_later_page_cancels_the_approval(self):
        # an old "ok" must not stay valid when the owner wrote "stop" on a later page
        self.state.comments[121] = (
            [{"id": 1, "author": {"id": 42}, "comment": "ok", "created": "2026-01-01T00:00:00+00:00"}]
            + [{"id": n, "author": {"id": 7}, "comment": f"c{n}", "created": "2026-01-01T00:00:00+00:00"}
               for n in range(2, 120)]
            + [{"id": 120, "author": {"id": 42}, "comment": "stop", "created": "2026-01-01T00:00:00+00:00"}])
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=self.url, key_file=key, project=1)
            comments = board.Client(config).comments(121)
        self.assertEqual(len(comments), 120)
        self.assertFalse(board.approval({"title": "t", "description": "d", "seen": 0}, comments, 42))

    def test_401_on_user_names_both_causes_and_the_right(self):
        self.state.force_status = 401
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=self.url, key_file=key, project=1)
            with self.assertRaises(board.BoardError) as caught:
                board.Client(config).current_user()
        message = str(caught.exception)
        self.assertIn("refused", message)
        self.assertIn("wrong or expired", message)          # cause 1: the key
        self.assertIn("right", message)                     # cause 2: a missing right
        self.assertIn("other: user", message)                # the right /user needs
        self.assertNotIn(TOKEN, message)

    def test_403_means_no_access_to_the_project(self):
        self.state.force_status = 403
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=self.url, key_file=key, project=1)
            with self.assertRaises(board.BoardError) as caught:
                board.Client(config).cards()
        self.assertIn("project 1", str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_plain_text_is_escaped_on_the_way_in(self):
        # the server stores comments and descriptions unchanged, so add_comment and create_card
        # must escape plain text to HTML (line breaks kept); html_to_text reads it back the same
        text = "a <script>x</script> & 1<2\n\nline 2 <b>"
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=self.url, key_file=key, project=1)
            client = board.Client(config)
            client.add_comment(121, text)
            client.create_card("<t>", text)
        stored_comment = self.state.comments[121][0]["comment"]
        stored_description = self.state.created_tasks[-1]["description"]
        stored_title = self.state.created_tasks[-1]["title"]
        for stored in (stored_comment, stored_description):
            self.assertNotIn("<script", stored)
        self.assertEqual(board.html_to_text(stored_comment), text)
        self.assertEqual(board.html_to_text(stored_description), text)
        self.assertEqual(stored_title, "<t>")      # the board shows titles as plain text


class TestRedirect(unittest.TestCase):
    def test_cross_host_redirect_cannot_carry_the_key(self):
        state = FakeVikunja()
        server = serve(FakeHandler, state)
        self.addCleanup(server.server_close)
        evil_state = FakeVikunja()
        evil = serve(FakeHandler, evil_state)
        self.addCleanup(evil.server_close)
        state.user_redirect = board_url(evil) + "/api/v1/user"
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=board_url(server), key_file=key, project=1)
            with self.assertRaises(board.BoardError) as caught:
                board.Client(config).current_user()
        self.assertIn("another host", str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertEqual(evil_state.requests, [])          # the evil host saw nothing

    def test_same_host_redirect_is_followed(self):
        state = FakeVikunja()
        server = serve(FakeHandler, state)
        self.addCleanup(server.server_close)
        state.user_redirect = board_url(server) + "/api/v1/user"   # same netloc -> allowed
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=board_url(server), key_file=key, project=1)
            user = board.Client(config).current_user()
        self.assertEqual(user["username"], "bot-orchestra")

    def test_scheme_change_on_the_same_host_is_refused(self):
        # https -> http on the same host would carry the key over an unencrypted link
        state = FakeVikunja()
        server = serve(FakeHandler, state)
        self.addCleanup(server.server_close)
        port = server.server_address[1]
        state.user_redirect = f"https://127.0.0.1:{port}/api/v1/user"   # same host, other scheme
        with tempfile.TemporaryDirectory() as tmp:
            key = write_key_file(tmp)
            config = make_config(tmp, url=board_url(server), key_file=key, project=1)
            with self.assertRaises(board.BoardError) as caught:
                board.Client(config).current_user()
        self.assertIn("scheme", str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception))


class TestNotify(unittest.TestCase):
    def test_notify_sends_fixed_neutral_text_and_the_link(self):
        ntfy = FakeNtfy()
        server = serve(NtfyHandler, ntfy)
        self.addCleanup(server.server_close)
        with tempfile.TemporaryDirectory() as tmp:
            config = make_config(tmp, notify_url=board_url(server))
            self.assertTrue(board.notify(config, "http://board.example.com/tasks/7"))
        self.assertEqual(len(ntfy.bodies), 1)
        body = ntfy.bodies[0]
        self.assertIn(board.NOTIFY_TEXT, body)
        self.assertIn("http://board.example.com/tasks/7", body)

    def test_notify_never_contains_project_name_title_or_content(self):
        ntfy = FakeNtfy()
        server = serve(NtfyHandler, ntfy)
        self.addCleanup(server.server_close)
        with tempfile.TemporaryDirectory() as tmp:
            config = make_config(tmp, notify_url=board_url(server))
            board.notify(config, "http://board.example.com/tasks/7")
        body = ntfy.bodies[0]
        for forbidden in ("project", "Ideas", "Approved", "task 1", "secret"):
            self.assertNotIn(forbidden, body)

    def test_notify_failure_only_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = make_config(tmp, notify_url="http://127.0.0.1:9")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                result = board.notify(config, "http://board/tasks/1")
        self.assertFalse(result)
        self.assertIn("warning", err.getvalue())

    def test_notify_off_is_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = make_config(tmp, notify_url="none")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertFalse(board.notify(config, "http://board/tasks/1"))
        self.assertEqual(out.getvalue() + err.getvalue(), "")


class TestReadme(unittest.TestCase):
    def test_readme_example_uses_self_hosted_addresses_and_names_the_rights(self):
        text = (REPO / "README.md").read_text(encoding="utf-8")
        self.assertIn("http://vikunja.lan:3456", text)      # the board address of the example
        self.assertNotIn("ntfy.sh", text)                   # notify goes to a self-hosted ntfy
        # the rights the API token needs, named; no delete rights
        self.assertIn("other: user", text)
        self.assertIn("no delete", text.lower())


class TestCommandLine(unittest.TestCase):
    DEFAULT_TITLES = ["Ideas", "Approved", "In progress", "Waiting for you", "Done"]

    def setUp(self):
        self.state = FakeVikunja()
        self.state.buckets = [{"id": 100 + n, "title": t} for n, t in enumerate(self.DEFAULT_TITLES)]
        self.server = serve(FakeHandler, self.state)
        self.addCleanup(self.server.server_close)
        self.url = board_url(self.server)
        self.tmp = None

    def config_env(self, tmp, **kwargs):
        key = write_key_file(tmp)
        url = kwargs.pop("url", self.url)
        project = kwargs.pop("project", 1)
        owner_id = kwargs.pop("owner_id", 42)
        self._tmp_env = empty_env(tmp)
        write_user_config(tmp, f'[board]\nurl = "{url}"\nkey_file = "{key}"\n'
                               f"project = {project}\nowner_id = {owner_id}\n")
        return self._tmp_env

    def test_board_off_says_so_and_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_user_config(tmp, "[board]\nurl = \"none\"\n")
            with environ(**self._env_for(tmp)):
                code, out, err = run_main(["check"])
            self.assertEqual(code, 0)
            self.assertIn("off", out)
            with environ(**self._env_for(tmp)):
                code, out, err = run_main(["setup"])
            self.assertEqual(code, 0)
            self.assertIn("off", out)
        self.assertEqual(self.state.requests, [])            # the board was never contacted

    def _env_for(self, tmp):
        return {"ORCHESTRA_ENV": os.path.join(tmp, "no.env"), "ORCHESTRA_CONFIG": os.path.join(tmp, "config.toml")}

    def test_check_passes_for_a_healthy_board(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.config_env(tmp)
            with environ(**env):
                code, out, err = run_main(["check"])
            self.assertEqual(code, 0, out + err)
            self.assertIn("bot-orchestra", out)
            self.assertIn("passed", out)

    def test_check_fails_for_a_non_bot_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.config_env(tmp)
            self.state.user = {"id": 99, "username": "someone"}
            with environ(**env):
                code, out, err = run_main(["check"])
            self.assertEqual(code, 1)
            self.assertIn("bot-", out)
            self.assertNotIn(TOKEN, out + err)

    def test_check_fails_when_owner_is_the_bot_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.config_env(tmp, owner_id=99)
            with environ(**env):
                code, out, err = run_main(["check"])
            self.assertEqual(code, 1)
            self.assertIn("bot itself", out)

    def test_check_reports_missing_columns_and_setup_creates_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.config_env(tmp)
            self.state.buckets = self.state.buckets[:1]   # only "Ideas" is there
            with environ(**env):
                code, out, err = run_main(["check"])
            self.assertEqual(code, 1)
            self.assertIn("columns missing", out)
            for title in ("Approved", "In progress", "Waiting for you", "Done"):
                self.assertIn(title, out)
            with environ(**env):
                code, out, err = run_main(["setup"])
            self.assertEqual(code, 0, out + err)
            self.assertEqual([b["title"] for b in self.state.buckets],
                             ["Ideas", "Approved", "In progress", "Waiting for you", "Done"])
            with environ(**env):
                code, out, err = run_main(["check"])
            self.assertEqual(code, 0, out + err)

    def test_check_brief_prints_one_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.config_env(tmp)
            with environ(**env):
                code, out, err = run_main(["check", "--brief"])
            self.assertEqual(code, 0)
            self.assertEqual(len(out.strip().splitlines()), 1)
            self.state.force_status = 401
            with environ(**env):
                code, out, err = run_main(["check", "--brief"])
            self.assertEqual(code, 1)
            self.assertEqual(len(out.strip().splitlines()), 1)
            self.assertNotIn(TOKEN, out)

    def test_check_reports_unreachable_board_without_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self.config_env(tmp, url="http://127.0.0.1:9")
            with environ(**env):
                code, out, err = run_main(["check"])
            self.assertEqual(code, 1)
            self.assertIn("cannot reach", out + err)
            self.assertNotIn(TOKEN, out + err)

    def test_unknown_subcommand_shows_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_user_config(tmp, "[board]\nurl = \"none\"\n")
            with environ(**self._env_for(tmp)):
                code, out, err = run_main(["nonsense"])
            self.assertEqual(code, 2)
            self.assertIn("usage", err)

    def test_doctor_shows_a_board_line_only_when_on(self):
        # the doctor block of bin/orchestra: gated on board.url != none
        doctor = (REPO / "bin" / "orchestra").read_text(encoding="utf-8")
        self.assertIn('config get board.url', doctor)
        self.assertIn('board.py" check --brief', doctor)


if __name__ == "__main__":
    unittest.main()