#!/usr/bin/env python3
"""The connection to the self-hosted Vikunja board: settings, a small client, the approval rule, notify().

board.url = "none" switches the board off everywhere; then nothing changes and every command says so.
The API token lives in a file (board.key_file, mode 0600), never in the config and never in any message.
Vikunja facts used here (tested with 2.9.1): API v1 at <url>/api/v1, header Authorization: Bearer <token>.

Command line (orchestra board …): check | setup | run | status | attach | handover | take (from run on: board_service.py)
"""
import datetime
import html
import html.parser
import json
import os
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

APPROVAL_WORDS = ("ok", "go", "los", "freigegeben")   # the only texts that approve, exactly
PER_PAGE = 50                                          # the server returns at most 50 per page
BLOCK_TAGS = ("p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
              "blockquote", "pre", "table", "tr", "section", "article")


class BoardError(Exception):
    """One understandable sentence; never contains the API token."""


# ---------------------------------------------------------------------------
# configuration helpers
# ---------------------------------------------------------------------------

def enabled(config):
    return config.values["board.url"] != "none"


def api_base(url):
    return url.rstrip("/") + "/api/v1"


def _key(config):
    path = config.values.get("board.key_file") or ""
    if not path:
        raise BoardError("board.key_file is not set: it must name a file (mode 0600) with the bot's API token")
    import models
    try:
        return models.read_key(path)
    except (models.ModelError, OSError) as exc:
        raise BoardError(str(exc)) from None


# ---------------------------------------------------------------------------
# HTML -> plain text (the web interface writes comments and descriptions as HTML)
# ---------------------------------------------------------------------------

class _PlainText(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append("\n")
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(text):
    """Plain text with the line breaks kept: <br> and block tags become a newline, everything else goes."""
    if not text:
        return ""
    parser = _PlainText()
    parser.feed(text)
    parser.close()
    result = "".join(parser.parts)
    while "\n\n\n" in result:          # nested block tags can stack empty lines
        result = result.replace("\n\n\n", "\n\n")
    return result.strip("\n")


# ---------------------------------------------------------------------------
# HTTP: timeouts, one-sentence errors, no redirect may carry the key to another host
# ---------------------------------------------------------------------------

class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """Follows redirects, but never to another host and never to another scheme: the Authorization header
    must not leave the board, and the key must not cross over an unencrypted link."""

    def __init__(self, base_url):
        super().__init__()
        home = urllib.parse.urlsplit(base_url)
        self.home = home.netloc
        self.home_scheme = home.scheme

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        other = urllib.parse.urlsplit(newurl)
        if other.netloc and other.netloc != self.home:
            raise BoardError(f"the board redirected to another host ({other.netloc}); "
                            f"the key must not leave {self.home} — check board.url")
        if other.scheme and other.scheme != self.home_scheme:
            raise BoardError(f"the board redirected to {other.scheme} on the same host ({self.home}); "
                            f"the key must not change scheme ({self.home_scheme} -> {other.scheme}) "
                            f"— check board.url")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _to_html(text):
    """Plain text the server stores as HTML: escape it so no markup can hide; line breaks become <br>.
    html_to_text() reads it back as the same plain text."""
    return html.escape(text or "").replace("\n", "<br>")


def _labels(task):
    """Titles of the labels; None if the answer does not say (then nobody may assume there are none)."""
    labels = task.get("labels", False)
    if labels is None:
        return []
    if not isinstance(labels, list) or not all(isinstance(x, dict) and isinstance(x.get("title"), str) for x in labels):
        return None
    return [x["title"] for x in labels]


def _moment(value):
    """A date field as a board time string, or None: the board stores "not set" as the year 1."""
    return value if isinstance(value, str) and value and not value.startswith("0001-") else None


def _fields(task):
    """The fields for planning, the same for a card from the list and one read directly."""
    return {"priority": task.get("priority") or 0, "percent": task.get("percent_done") or 0,
            "start": _moment(task.get("start_date")), "due": _moment(task.get("due_date")), "end": _moment(task.get("end_date")),
            "repeats": bool(task.get("repeat_after")) or (task.get("repeat_mode") or 0) == 1,
            "assignees": [x.get("id") for x in task.get("assignees") or [] if isinstance(x, dict)],
            "is_part": bool((task.get("related_tasks") or {}).get("parenttask"))}


class Client:
    """Small Vikunja client: cards, comments, columns. Every answer is read to the end, every page is fetched."""

    def __init__(self, config, time_limit=10.0):
        self.url = config.values["board.url"]
        self.project = config.values["board.project"]
        self.token = _key(config)
        self.time_limit = time_limit
        self.opener = urllib.request.build_opener(_SameHostRedirect(self.url))

    # -- low level ------------------------------------------------------

    def _open(self, req):
        req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with self.opener.open(req, timeout=self.time_limit) as answer:
                body = answer.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code == 304:                  # PATCH: the fields have these values already
                return None
            raise BoardError(self._http_sentence(exc)) from None
        except urllib.error.URLError as exc:
            reason = getattr(exc.reason, "strerror", None) or str(getattr(exc, "reason", exc))
            raise BoardError(f"cannot reach {self.url} ({reason})") from None
        except (socket.timeout, TimeoutError, OSError) as exc:
            raise BoardError(f"cannot reach {self.url} ({exc})") from None
        except BoardError:
            raise
        try:
            return json.loads(body) if body.strip() else None
        except ValueError:
            raise BoardError(f"unexpected answer from {self.url}: not JSON") from None

    def _http_sentence(self, exc):
        """401 -> the key was refused: wrong/expired or a right is missing; 403 -> no access to the project;
        404 on a project path -> the project is not shared; else the status."""
        url = getattr(exc, "url", "") or ""
        path = urllib.parse.urlsplit(url).path
        if exc.code == 401:
            sentence = ("the API token was refused by %s: it is wrong or expired, "
                       "or the token lacks a right it needs — check board.key_file and the token's rights"
                       % self.url)
            if path.endswith("/user"):
                sentence += f"; the right /user needs is \"other: user\""
            return sentence
        if exc.code == 403:
            where = f"project {self.project}" if self.project else "the project"
            return (f"no access to {where} on {self.url}: the token has no right for it "
                    f"(not shared with the bot?)")
        if exc.code == 404 and self.project and f"/projects/{self.project}" in url:
            return f"project {self.project} is not visible to this token on {self.url} (not shared with the bot?)"
        return f"{self.url} answered {exc.code} {exc.reason}"

    def _get(self, path):
        return self._open(urllib.request.Request(api_base(self.url) + path, method="GET"))

    def _put(self, path, data):
        return self._open(urllib.request.Request(api_base(self.url) + path, data=json.dumps(data).encode("utf-8"),
                                                 method="PUT", headers={"Content-Type": "application/json"}))

    def _post(self, path, data):
        return self._open(urllib.request.Request(api_base(self.url) + path, data=json.dumps(data).encode("utf-8"),
                                                 method="POST", headers={"Content-Type": "application/json"}))

    def _paged(self, path):
        """Read all pages: the server returns at most 50 per page; stop at the first short page."""
        items = []
        for page in range(1, 1001):
            sep = "&" if "?" in path else "?"
            batch = self._get(f"{path}{sep}page={page}&per_page={PER_PAGE}")
            if not isinstance(batch, list):
                raise BoardError(f"unexpected answer from {self.url}: {path} is not a list")
            items.extend(batch)
            if len(batch) < PER_PAGE:
                return items

    # -- board ----------------------------------------------------------

    def kanban_view(self):
        """Id of the kanban view of the configured project; the columns (buckets) hang under it."""
        if not self.project:
            raise BoardError("board.project is not set: it is the Vikunja project id (a number, from the board URL)")
        views = self._get(f"/projects/{self.project}/views")
        if not isinstance(views, list):
            raise BoardError(f"unexpected answer from {self.url}: the views are not a list")
        for view in views:
            if isinstance(view, dict) and view.get("view_kind") == "kanban":
                return view["id"]
        raise BoardError(f"project {self.project} has no kanban view on {self.url}")

    def buckets(self, view):
        """The columns: [{"id": …, "title": …}, …]."""
        found = self._paged(f"/projects/{self.project}/views/{view}/buckets")
        return [{"id": b.get("id"), "title": b.get("title")} for b in found if isinstance(b, dict)]

    def cards(self):
        """All cards of the kanban view: id, title, text, column title, column id, creator id, created, updated.
        The server answers a tasks query with the COLUMNS, each holding at most PER_PAGE of its tasks
        (or null when empty); we read pages until no column returns a full page."""
        view = self.kanban_view()
        cards = []
        for page in range(1, 1001):
            columns = self._get(f"/projects/{self.project}/views/{view}/tasks"
                                f"?page={page}&per_page={PER_PAGE}")
            if not isinstance(columns, list):
                raise BoardError(f"unexpected answer from {self.url}: the columns are not a list")
            full_page = False
            for column in columns:
                if not isinstance(column, dict):
                    raise BoardError(f"unexpected answer from {self.url}: a column is not an object")
                column_id, column_title = column.get("id"), column.get("title")
                tasks = column.get("tasks") or []
                if not isinstance(tasks, list):
                    raise BoardError(f"unexpected answer from {self.url}: the tasks of a column are not a list")
                if len(tasks) >= PER_PAGE:
                    full_page = True
                for task in tasks:
                    if not isinstance(task, dict):
                        raise BoardError(f"unexpected answer from {self.url}: a card is not an object")
                    creator = task.get("created_by")
                    cards.append({
                        "labels": _labels(task),
                        "id": task.get("id"),
                        "title": task.get("title") or "",
                        "text": html_to_text(task.get("description") or ""),
                        "column": column_title,
                        "bucket_id": column_id,
                        "creator_id": creator.get("id") if isinstance(creator, dict) else None,
                        "created": task.get("created"),
                        "updated": task.get("updated"),
                        **_fields(task),
                    })
            if not full_page:
                return cards
        raise BoardError(f"the board keeps paging ({self.url}): more than 50,000 cards in one column")

    def comments(self, task_id):
        """All comments of a card: [{"id", "author_id", "time", "text"}, …] (oldest first; order_by not trusted).
        The server returns at most PER_PAGE comments per page; every page is read, a missing page is an error."""
        found = self._paged(f"/tasks/{task_id}/comments")
        comments = []
        for comment in found:
            if not isinstance(comment, dict):
                raise BoardError(f"unexpected answer from {self.url}: a comment is not an object")
            author = comment.get("author")
            comments.append({
                "id": comment.get("id"),
                "author_id": author.get("id") if isinstance(author, dict) else comment.get("author_id"),
                "time": comment.get("created"),
                "text": html_to_text(comment.get("comment") or ""),
            })
        return comments

    def create_card(self, title, description=""):
        """Create a card; the description is escaped to HTML, the title is plain text for the board; returns its id."""
        created = self._put(f"/projects/{self.project}/tasks",
                            {"title": title, "description": _to_html(description)})
        if not isinstance(created, dict) or created.get("id") is None:
            raise BoardError(f"unexpected answer from {self.url}: the new card has no id")
        return created["id"]

    def move_card(self, task_id, bucket_id):
        """Move a card to another column (bucket)."""
        self._post(f"/projects/{self.project}/views/{self.kanban_view()}/buckets/{bucket_id}/tasks",
                   {"task_id": task_id})

    def card(self, task_id):
        """One card, read directly: id, title, text, labels."""
        task = self._get(f"/tasks/{task_id}")
        if not isinstance(task, dict) or task.get("id") != task_id:
            raise BoardError(f"unexpected answer from {self.url}: card {task_id} could not be read")
        return {"id": task_id, "title": task.get("title") or "", "text": html_to_text(task.get("description") or ""),
                "labels": _labels(task), **_fields(task)}

    def set_fields(self, task_id, **fields):
        """Change only the named fields (percent_done, start_date, end_date, done, …).
        Never through POST /api/v1/tasks/{id}: that resets every field that is not sent, the description included."""
        self._open(urllib.request.Request(f"{self.url.rstrip('/')}/api/v2/tasks/{int(task_id)}", data=json.dumps(fields).encode("utf-8"),
                                          method="PATCH", headers={"Content-Type": "application/merge-patch+json"}))

    def make_part(self, parent_id, task_id):
        """Show the card task_id as a subtask of parent_id."""
        self._put(f"/tasks/{parent_id}/relations", {"other_task_id": int(task_id), "relation_kind": "subtask"})

    def assign(self, task_id, user_id):
        self._put(f"/tasks/{task_id}/assignees", {"user_id": user_id})

    def unassign(self, task_id, user_id):
        self._open(urllib.request.Request(f"{api_base(self.url)}/tasks/{task_id}/assignees/{user_id}", method="DELETE"))

    def add_comment(self, task_id, text):
        """Write a comment; returns its id."""
        created = self._put(f"/tasks/{task_id}/comments", {"comment": _to_html(text)})
        if not isinstance(created, dict) or created.get("id") is None:
            raise BoardError(f"unexpected answer from {self.url}: the new comment has no id")
        return created["id"]

    def edit_comment(self, task_id, comment_id, text):
        self._post(f"/tasks/{task_id}/comments/{comment_id}", {"comment": _to_html(text)})

    def current_user(self):
        """The account of the API token: {"id": …, "username": …}. GET /user returns the current user."""
        user = self._get("/user")
        if not isinstance(user, dict) or user.get("id") is None:
            raise BoardError(f"unexpected answer from {self.url}: /user has no id")
        return {"id": user.get("id"), "username": user.get("username") or ""}


# ---------------------------------------------------------------------------
# the approval rule (pure, no network)
# ---------------------------------------------------------------------------

def _parse_time(value):
    """Seconds since the epoch, from a Vikunja time string, an ISO string or a number. Naive times are UTC."""
    if isinstance(value, bool):
        raise ValueError(f"not a time: {value!r}")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.datetime.fromisoformat(text)
        except ValueError:
            raise ValueError(f"not a time: {value!r}") from None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=datetime.timezone.utc)
        return moment.timestamp()
    raise ValueError(f"not a time: {value!r}")


def _is_approval_word(text):
    """Exactly an approval word, ignoring case, surrounding spaces and a final dot or exclamation mark."""
    return (text or "").strip().lower().rstrip(".!") in APPROVAL_WORDS


def approval(card, comments, owner_id):
    """True only if the newest comment of owner_id is exactly an approval word and the card text has not changed since.

    card["seen"]: the board's `updated` time of the card at the moment its current text was first seen. `updated` is never older
    than the last text change, and a comment sets it to its own time. So a text first seen together with its approval has
    seen == time of the approval; anything changed later gives a later time. Both are board times (no clock difference),
    compared in full seconds because the board stores `updated` that way.
    comments: [{"id", "author_id", "time", "text"}, …] as produced by Client.comments().
    Comments of any other id never count, whatever their text says.
    """
    try:
        seen = _parse_time(card["seen"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("card must have a 'seen' time: when the current text was first seen") from None
    owner_comments = [c for c in comments or () if isinstance(c, dict) and c.get("author_id") == owner_id]
    if not owner_comments:
        return False
    newest = max(owner_comments, key=lambda c: (_parse_time(c["time"]), c.get("id") or 0))
    if not _is_approval_word(newest.get("text")):
        return False
    return int(_parse_time(newest["time"])) >= int(seen)


# ---------------------------------------------------------------------------
# notify (ntfy): fixed neutral text + card link, never project name, title or content
# ---------------------------------------------------------------------------

NOTIFY_TEXT = "Orchestra: a card waits for your decision."


def card_link(config, card_id):
    """Best-effort link to a card on the board (frontend route is not part of the API; adjust if it differs)."""
    return f"{config.values['board.url'].rstrip('/')}/tasks/{card_id}"


def notify(config, link, time_limit=5.0):
    """POST a fixed neutral text and the card link to board.notify_url. Failure only warns, never raises."""
    url = config.values["board.notify_url"]
    if url == "none":
        return False
    body = f"{NOTIFY_TEXT}\n{link}".encode("utf-8")
    try:
        request = urllib.request.Request(url, data=body, headers={"Title": "Orchestra board"})
        with urllib.request.urlopen(request, timeout=time_limit) as answer:
            answer.read()
        return True
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or exc
        print(f"warning: notify failed ({reason}); the board works on, no message was sent", file=sys.stderr)
        return False


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------

def column_titles(config):
    """The configured column titles, in reading order."""
    return [config.values[f"board.column.{name}"] for name in ("ideas", "approved", "in_progress", "waiting", "done")]


def _report(lines, brief):
    for mark, text in lines:
        print(f"{'✓' if mark == 'ok' else '✗'} {text}")


def check(config, brief=False):
    """Settings, connection, account is a bot, project visible, columns present/missing, owner is not the bot.
    Changes nothing. Off: says so, exit 0."""
    if not enabled(config):
        print("Board is off (board.url = none)")
        return 0
    lines, failures = [], 0

    def ok(text):
        lines.append(("ok", text))

    def bad(text):
        nonlocal failures
        failures += 1
        lines.append(("bad", text))

    # settings
    board_errors = [m["text"] for m in config.errors if (m["key"] or "").startswith("board.")]
    for text in board_errors:
        bad(text)
    if config.values["board.project"] == 0:
        bad("board.project is not set: it is the Vikunja project id (a number, from the board URL)")
    if config.values["board.owner_id"] == 0:
        bad("board.owner_id is not set: it is the user id of the human whose word counts")

    # connection and the account of the token
    user = None
    if not board_errors and config.values["board.project"]:
        try:
            user = Client(config).current_user()
        except BoardError as exc:
            bad(str(exc))
        if user:
            if user["username"].startswith("bot-"):
                ok(f"signed in as the bot account {user['username']!r} (id {user['id']})")
            else:
                bad(f"the token belongs to {user['username']!r} (id {user['id']}), not to a bot account "
                    "(the user name must start with \"bot-\")")
            if config.values["board.owner_id"] == user["id"]:
                bad("board.owner_id is the bot itself: no approval can ever count")
            else:
                ok(f"owner_id {config.values['board.owner_id']} is not the bot")

            # project visible, columns present or missing
            try:
                client = Client(config)
                view = client.kanban_view()
                titles = [b["title"] for b in client.buckets(view) if b["title"]]
                missing = [title for title in column_titles(config) if title not in titles]
                if missing:
                    bad("columns missing on the board: " + ", ".join(repr(title) for title in missing)
                        + " (orchestra board setup creates them)")
                else:
                    ok("all columns are present")
            except BoardError as exc:
                bad(str(exc))

    if brief:
        if failures:
            print(next(text for mark, text in lines if mark == "bad"))
            return 1
        print(f"Board {config.values['board.url']}: all checks passed")
        return 0
    _report(lines, brief)
    print(f"Board check: {'failed' if failures else 'passed'} "
          f"({config.values['board.url']}, project {config.values['board.project']})")
    return 1 if failures else 0


def setup(config):
    """Create the missing columns on the board. Off: says so, exit 0."""
    if not enabled(config):
        print("Board is off (board.url = none)")
        return 0
    try:
        client = Client(config)
        view = client.kanban_view()
        titles = [b["title"] for b in client.buckets(view) if b["title"]]
        missing = [title for title in column_titles(config) if title not in titles]
        if not missing:
            print("All columns are present")
            return 0
        for title in missing:
            client._put(f"/projects/{client.project}/views/{view}/buckets", {"title": title})
            print(f"✓ created column {title!r}")
        return 0
    except BoardError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1


def main(argv):
    import orch_config
    config = orch_config.load_config()
    args = argv[1:]
    if args[:1] == ["check"]:
        return check(config, brief="--brief" in args[1:])
    if args[:1] == ["setup"]:
        return setup(config)
    if args[:1] and args[0] in ("run", "status", "attach", "handover", "take", "subtask"):
        import board_service
        return board_service.main(args[0], config, args[1:])
    print("usage: orchestra board [check | setup | run | status | attach | handover | take | subtask]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))