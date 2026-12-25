#!/usr/bin/env python3
"""The bridge between the board and Orchestra masters: `orchestra board run` and `orchestra board status`.

A card approved by the owner starts a master (Claude Code without a terminal). Its questions and results become comments, the
owner's comments continue the same session. This program decides everything here, no AI does. Rules it must never break:

- Only comments of board.owner_id count. Without a valid approval of the current text nothing starts.
- A card labelled `lokal`/`local`, or whose labels cannot be read, never reaches Claude.
- At most one master per card: the state is saved BEFORE a start, and the child itself writes its pid.
- A result is stored before it is posted. A crash in between repeats a comment at worst, it never loses a result.
"""
import argparse
import fcntl
import hashlib
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import board
import claude_usage
import run_log
import task_control

REPO = Path(os.path.realpath(__file__)).parent.parent
LOCAL_LABELS = ("lokal", "local")
DONE, QUESTION = "BOARD_DONE", "BOARD_QUESTION"
COMMENT_LIMIT = 20_000
DAY = 24 * 3600

STEP_MARKS = {"✓": "✓", "[x]": "✓", "▶": "▶", "[>]": "▶", "○": "○", "[ ]": "○"}
MAX_STEPS, STEP_LENGTH = 5, 80

RULES = f"""This work runs over the user's task board. Nobody sits at the terminal.
- Your last message is posted on the card as a comment and read on a phone: result or question first, then open points, as short as possible
  (rarely more than 1,000 characters). Put long reports into a file and name it. It must be understandable without anything else.
- Keep the file {{steps}} current, the user sees it on the card: at most {MAX_STEPS} lines, one per step of your plan, each under {STEP_LENGTH} characters, in the
  language of the card, in plain words without task names. Start each line with "✓ " (done), "▶ " (running) or "○ " (open). Write it when the plan
  stands and when a step changes, not more often.
- If a reminder (for example MEMORY-CHECK) makes you write once more after your result, repeat the complete result as your last message and do not
  mention the reminder or the memory: only the last message is posted.
- If the card needs two or more workers, show each of them as a subtask, once, before you start it:
  {{orchestra}} board subtask "<what it does, in plain words>" --task <task name> --priority <1 to 5>
  The bridge keeps it up to date. For a single worker the steps are enough.
- If you need a decision, end your turn with the question, its options and your recommendation. The answer comes as the next message.
- Push, merge, release, deployment, deletion and installing software need an explicit OK for exactly that action. The approval that
  started this card does not cover them: ask.
- An action that was denied: do not work around it, ask.
- The last line of your last message is exactly {DONE} (the task is finished) or {QUESTION} (you need an answer)."""

class StateError(Exception):
    """The state file cannot be used; starting without it could run cards twice."""


class LockTimeout(Exception):
    """The state lock was held by someone else longer than the wait allowed."""


class CommandError(Exception):
    """A command was refused; the message is shown and the exit code is 1."""


# ---------------------------------------------------------------------------
# the shared state lock (state.lock): the bridge and every command change the
# same state file, one writer at a time; free while the bridge sleeps.
# ---------------------------------------------------------------------------

def acquire_state_lock(folder, timeout=60.0):
    """Exclusive flock on folder/state.lock, waiting at most `timeout` seconds. Returns the fd."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(folder / "state.lock", os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise LockTimeout(f"{folder / 'state.lock'} is held by another bridge or command for more than {timeout:g} s") from None
            time.sleep(0.05)


def release_state_lock(fd):
    """Unlock and close; the lock must be free again before a command takes over a session."""
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------
# process identity: a session is recognized by pid AND start time, so a pid that
# another process reused counts as gone.
# ---------------------------------------------------------------------------

def start_identity(pid):
    """A value that changes when a pid is reused: the process start time (Linux: /proc, otherwise ps)."""
    if not pid:
        return None
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace").rpartition(")")[2].split()
        return "start:" + fields[19]                      # field 22 of stat: start time in clock ticks
    except (OSError, IndexError, ValueError):
        pass
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10).stdout.strip()
        return "lstart:" + out if out else None
    except (OSError, subprocess.SubprocessError):
        return None


def identity_alive(pid, start):
    """True while the process with this pid still has the stored start time."""
    if not pid or not run_log._alive(pid):
        return False
    if start is None:
        return True                                        # no start time stored: pid alone, best effort
    return start_identity(pid) == start


def process_name(pid):
    """The command name of a process, or '' when it cannot be read."""
    try:
        return Path(f"/proc/{pid}/comm").read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        pass
    try:
        return subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def parent_pid(pid):
    try:
        return int(Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace").rpartition(")")[2].split()[1])
    except (OSError, IndexError, ValueError):
        pass
    try:
        return int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True, timeout=10).stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def claude_ancestor(pid=None):
    """The pid of the nearest ancestor process named `claude`, or None."""
    pid = pid or os.getpid()
    for _ in range(64):
        if process_name(pid) == "claude":
            return pid
        ppid = parent_pid(pid)
        if not ppid or ppid <= 1 or ppid == pid:
            return None
        pid = ppid
    return None


def text_hash(card):
    return hashlib.sha256((card["title"] + "\0" + card["text"]).encode()).hexdigest()


def is_word(text, words):
    return (text or "").strip().lower().rstrip(".!") in words


def is_local(labels):
    return any(x.strip().lower() in LOCAL_LABELS for x in labels)


def split_text(text, limit=COMMENT_LIMIT):
    """Parts of at most `limit` characters, cut at a line break if possible; nothing is lost."""
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 1, limit) + 1 or limit
        parts.append(text[:cut])
        text = text[cut:]
    return parts + [text]


def read_result(raw, code):
    """(kind, comment text) from the output of a turn. Anything unclear is a question, never `done`."""
    result = None
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            data = next((x for x in reversed(data) if isinstance(x, dict) and x.get("type") == "result"), None)
        result = data if isinstance(data, dict) else None
    except ValueError:
        pass
    if result is None:
        return "question", f"The master ended without a readable answer (exit code {code}). A comment continues the work."
    lines = str(result.get("result") or "").rstrip().split("\n")
    marker = lines[-1].strip().strip("`*")
    if marker in (DONE, QUESTION):
        lines.pop()
    text = "\n".join(lines).strip() or "(no text)"
    kind = "done" if marker == DONE else "question"
    if result.get("is_error") or code not in (0, None):
        kind, text = "question", f"The master ended with an error (exit code {code}). A comment continues the work.\n\n{text}"
    elif marker not in (DONE, QUESTION):
        text += "\n\n(The master did not say whether the task is finished.)"
    denied = [d for d in result.get("permission_denials") or [] if isinstance(d, dict)]
    if denied:
        text += "\n\nNot carried out, because it needs a permission:"
        for d in denied[:20]:
            given = d.get("tool_input")
            what = given.get("command") or given.get("file_path") or given if isinstance(given, dict) else given
            text += f"\n- {d.get('tool_name')}: {' '.join(str(what).split())[:300]}"
    return kind, text


def new_record():
    return {"status": "new", "kind": "", "hash": "", "seen": "", "session": None, "folder": None, "handled": 0, "starts": [], "began": 0,
            "outbox": [], "noted": [], "carry": [], "result_comment": 0, "status_comment": None, "status_text": "", "sent": "", "updated": "",
            "calm": 0, "ready": None, "desk_pid": None, "desk_start": None, "rules": False, "closing_line": None, "usage_seen": 0, "quota_asked": 0,
            "fields": {}, "who": None, "percent": None, "ended": None, "parent": None, "worker": None}


def is_usage(text):
    return is_word((text or "").strip().lstrip("/").rstrip("?"), ("usage",))


class Bridge:
    """usage: function that returns the state of the Claude quota (claude_usage.read); None: there is no quota to look after."""

    def __init__(self, config, client=None, folder=None, clock=time.time, orchestra=None, log=None, grace=10.0, usage=None):
        self.usage = usage
        self.config, self.clock, self.grace = config, clock, grace
        self.client = client or board.Client(config)
        self.owner = config.values["board.owner_id"]
        self.orchestra = [str(x) for x in (orchestra or [REPO / "bin/orchestra"])]
        self.log = log or (lambda text: print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True))
        self.folder = Path(folder or os.path.join(run_log.state_dir(), "board"))
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.folder / state_name(config)
        self.cards = load_state(self.path)
        self.procs, self.columns, self.bot = {}, None, None

    # -- state ------------------------------------------------------------

    def save(self):
        temporary = self.path.with_suffix(".tmp")
        with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "cards": self.cards}, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary, self.path)

    def file(self, rec, kind):
        return self.folder / f"{rec['session']}.{kind}"

    # -- posting ----------------------------------------------------------

    def queue(self, rec, text="", column=None, notify=False, result=False):
        rec["outbox"].append({"comments": split_text(text) if text else [], "column": column, "notify": notify, "result": result})
        self.save()

    def note(self, rec, key, text, column="waiting", notify=True):
        """Say something once per reason."""
        if key not in rec["noted"]:
            rec["noted"].append(key)
            self.queue(rec, text, column, notify)

    def show(self, card_id, rec):
        """Write planned fields and the assignee. They are for the overview only: an error never stops the work, the next look tries again."""
        if rec["ended"] and not rec["outbox"]:   # a repeating card: marking it as done makes the board open it again with new dates
            rec["fields"], rec["ended"] = {**rec["fields"], "done": True}, None
        if not rec["fields"] and not rec["who"]:
            return
        try:
            if rec["fields"]:
                if rec["fields"].get("done"):    # first and alone, and saved at once: sent twice it would shift the dates twice
                    self.client.set_fields(int(card_id), done=True)
                    del rec["fields"]["done"]
                    self.save()
                    self.client.move_card(int(card_id), self.column("ideas"))
                if rec["fields"]:
                    self.client.set_fields(int(card_id), **rec["fields"])
                rec["fields"] = {}
            if rec["who"]:
                if self.bot is None:
                    self.bot = self.client.current_user()["id"]
                now = self.client.card(int(card_id))["assignees"]
                wanted = {"bot": {self.bot}, "owner": {self.owner}, "nobody": set()}[rec["who"]]
                for user in sorted(wanted - set(now)):
                    self.client.assign(int(card_id), user)
                for user in sorted(({self.bot, self.owner} - wanted) & set(now)):     # other people stay assigned
                    self.client.unassign(int(card_id), user)
                rec["who"] = None
            self.save()
        except (board.BoardError, OSError, ValueError) as exc:
            self.log(f"card {card_id}: fields not written ({exc})")

    def flush(self, card_id, rec):
        if rec["closing_line"]:                  # the status comment of the finished turn shrinks to one line
            self.client.edit_comment(int(card_id), *rec["closing_line"])
            rec["closing_line"] = None
            self.save()
        while rec["outbox"]:
            item = rec["outbox"][0]
            while item["comments"]:
                posted = self.client.add_comment(int(card_id), item["comments"][0])
                item["comments"].pop(0)
                if item["result"]:
                    rec["result_comment"] = posted
                self.save()
            if item["column"]:
                self.client.move_card(int(card_id), self.column(item["column"]))
            if item["notify"]:
                board.notify(self.config, board.card_link(self.config, card_id))
            rec["outbox"].pop(0)
            self.save()

    def column(self, name):
        title = self.config.values[f"board.column.{name}"]
        if not self.columns or title not in self.columns:
            self.columns = {b["title"]: b["id"] for b in self.client.buckets(self.client.kanban_view())}
        if title not in self.columns:
            raise board.BoardError(f"column {title!r} is missing (orchestra board setup creates it)")
        return self.columns[title]

    # -- processes --------------------------------------------------------

    def pid(self, rec):
        try:
            return int(self.file(rec, "pid").read_text())
        except (OSError, ValueError):
            return None

    def alive(self, card_id, rec):
        """Is the master of this card running? A process of an earlier bridge is recognized by the session id in its command line."""
        proc = self.procs.get(card_id)
        if proc:
            return proc.poll() is None
        pid = self.pid(rec)
        if not pid or not run_log._alive(pid):
            return False
        args = subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(pid)], capture_output=True, text=True).stdout
        return rec["session"] in args

    def session_alive(self, rec):
        """Is the session at the computer (status desk/leaving) still open? Recognized by pid AND start time."""
        return identity_alive(rec.get("desk_pid"), rec.get("desk_start"))

    def workers(self, rec, since=0):
        """Tasks in the folder that were started by this session: [name, …]; with `since` only those active after that time."""
        root = Path(rec["folder"]) / ".orchestra"
        if not root.is_dir():
            return []
        return sorted(d.name for d in root.iterdir() if d.is_dir() and run_log.run_info(str(d)).get("session") == rec["session"]
                      and (not since or _changed(d / "run.json") >= since))

    def steps_file(self, card_id, rec):
        return Path(rec["folder"]) / ".orchestra" / f"board-{card_id}.md"

    def overview(self, card_id, rec):
        """What the card shows during a turn: start, the steps the master names, the workers as numbers. Short whatever the master writes."""
        lines = [("▶ " if rec["status"] == "running" else "▶ 🖥 ") + clock_text(rec["began"])]
        try:
            with open(self.steps_file(card_id, rec), encoding="utf-8", errors="replace") as fh:
                written = fh.read(4000).split("\n")
        except OSError:
            written = []
        for line in written:
            line = " ".join(line.strip().removeprefix("- ").split())
            mark = next((m for m in STEP_MARKS if line.startswith(m)), None)
            if mark and line[len(mark):].strip() and len(lines) <= MAX_STEPS:
                step = line[len(mark):].strip()
                lines.append(f"{STEP_MARKS[mark]} {step if len(step) <= STEP_LENGTH else step[:STEP_LENGTH - 1] + '…'}")
        counts = {"✓": 0, "▶": 0, "○": 0, "✗": 0}
        for task in self.workers(rec, rec["began"]):
            state = (task_control.read_run_json(task_control.run_json_path(rec["folder"], task)) or {}).get("status")
            counts[{"DONE": "✓", "running": "▶", "waiting": "○"}.get(state, "✗")] += 1
        if any(counts.values()):
            lines.append("Worker: " + " · ".join(f"{mark} {n}" for mark, n in counts.items() if n))
        return "\n".join(lines)

    def end(self, card_id, rec, reason):
        """End the master and its workers; the session stays and a comment continues it."""
        pid = self.procs[card_id].pid if card_id in self.procs else self.pid(rec)
        if pid and self.alive(card_id, rec):
            for sig, limit in ((signal.SIGTERM, self.grace), (signal.SIGKILL, 5.0)):
                try:
                    os.killpg(pid, sig)
                except ProcessLookupError:
                    break
                until = time.monotonic() + limit
                while self.alive(card_id, rec) and time.monotonic() < until:
                    time.sleep(0.02)
                if not self.alive(card_id, rec):
                    break
        for task in self.workers(rec):
            state = task_control.read_run_json(task_control.run_json_path(rec["folder"], task)) or {}
            if state.get("status") in ("waiting", "running"):
                subprocess.run([*self.orchestra, "cancel", task], cwd=rec["folder"], capture_output=True, timeout=60)
        self.finished(card_id, rec, "question", f"{reason} A comment continues the work.")

    def finished(self, card_id, rec, kind, text):
        self.procs.pop(card_id, None)
        if self.usage:
            text += "\n\n" + claude_usage.sentence(self.usage())
        if rec["status_comment"]:
            count = len(self.workers(rec, rec["began"]))
            line = ("✓ " if kind == "done" else "⏸ ") + clock_text(rec["began"]) + "–" + clock_text(self.clock())
            rec["closing_line"] = [rec["status_comment"], line + (f" · Worker: {count}" if count else "")]
        rec.update(status="waiting", kind=kind, status_comment=None, status_text="", who="owner")
        self.queue(rec, text, "waiting", notify=True, result=True)      # saves both together
        self.log(f"card {card_id}: turn ended ({kind})")
        for kind_ in ("out", "err", "pid"):
            self.file(rec, kind_).unlink(missing_ok=True)

    def reap(self):
        """Take over finished turns and end those that take too long. Works without the board."""
        for card_id, rec in self.cards.items():
            if rec["status"] != "running":
                continue
            if self.alive(card_id, rec):
                if self.clock() - rec["began"] > self.config.values["board.turn_minutes"] * 60:
                    self.end(card_id, rec, f"Stopped: longer than {self.config.values['board.turn_minutes']} minutes (board.turn_minutes).")
                continue
            code = self.procs[card_id].returncode if card_id in self.procs else None
            try:
                raw = self.file(rec, "out").read_text(encoding="utf-8", errors="replace")
            except OSError:
                raw = ""
            if not raw.strip() and card_id not in self.procs:
                self.finished(card_id, rec, "question", "The work was interrupted (bridge or computer restarted). A comment continues it.")
            else:
                self.finished(card_id, rec, *read_result(raw, code))

    # -- cards --------------------------------------------------------------

    def look(self, card):
        """Bring the state of one card up to date. Returns the time of the triggering comment if a master is to start, otherwise None."""
        card_id, done = str(card["id"]), card["column"] == self.config.values["board.column.done"]
        rec = self.cards.get(card_id)
        if rec is not None and rec["status"] == "part":
            return self.look_at_part(card, rec)
        if rec is None:
            if done or card.get("is_part"):      # a subtask never starts a master of its own
                return None
            rec = self.cards[card_id] = new_record()
        if rec["status"] == "gone":
            rec["status"] = "waiting" if rec["session"] else "new"
        if done and rec["status"] == "new":
            return None
        rec["title"] = card["title"]
        current = text_hash(card)
        if current != rec["hash"]:
            rec.update(hash=current, seen=card["updated"])
            self.save()
        if card["labels"] is None:
            self.log(f"card {card_id}: labels cannot be read, left alone")
            return None
        if is_local(card["labels"]):
            if rec["status"] == "running":
                self.end(card_id, rec, "Stopped: the card was labelled as local.")
            self.note(rec, "local", "Local cards are not supported yet. This card is not given to Claude.")
            self.flush(card_id, rec)
            return None
        self.flush(card_id, rec)
        # A comment changes `updated`. Unchanged for several looks: nothing new to read (`updated` has only full seconds).
        rec["calm"] = rec["calm"] + 1 if card["updated"] == rec["updated"] else 0
        rec["updated"] = card["updated"]
        if rec["calm"] > 3 and rec["status"] not in ("desk", "leaving"):
            return rec["ready"]
        rec["ready"] = None
        comments = self.client.comments(card["id"])
        asked = [c["id"] for c in comments if c["author_id"] == self.owner and is_usage(c["text"])]
        if asked and asked[-1] > rec["usage_seen"]:
            rec["usage_seen"] = asked[-1]
            self.queue(rec, claude_usage.sentence(self.usage()) if self.usage else "This master has no Claude quota.")
        comments = [c for c in comments if not is_usage(c["text"])]
        mine = [c for c in comments if c["author_id"] == self.owner and c["id"] > rec["handled"]]
        if rec["status"] in ("desk", "leaving"):
            # A session at the computer is worked by exactly one side: the bridge starts nothing for it.
            if self.session_alive(rec):
                if mine:
                    self.note(rec, f"at-computer:{rec['status']}:{rec['session']}",
                              "The session is still open at the computer; your comment counts as soon as it is handed over."
                              if rec["status"] == "desk" else
                              "The session at the computer must be closed first (/exit); the board goes on after that.")
                self.flush(card_id, rec)
                return None
            # The process is gone: the session was closed at the computer, the board goes on.
            handed_over = rec["status"] == "leaving"
            rec.update(status="waiting", kind="question", status_comment=None, status_text="")
            if handed_over:
                self.save()
            else:
                self.queue(rec, "The session was closed at the computer. A comment continues it.", "waiting", notify=True)
        if rec["status"] == "new":
            fresh = [c for c in comments if c["id"] > rec["handled"]]      # a repeated card needs a new approval
            if board.approval({"seen": rec["seen"]}, fresh, self.owner):
                rec["ready"] = mine[-1]["time"]
            elif mine and is_word(mine[-1]["text"], board.APPROVAL_WORDS):
                self.note(rec, "changed:" + current, "The card was changed after your approval. Please approve it again.", None)
        elif rec["status"] == "running":
            stop = [c for c in mine if is_word(c["text"], ("stop",))]
            if stop:
                rec["carry"] += [c["text"] for c in mine if c["id"] < stop[-1]["id"] and c not in stop]
                rec["handled"] = stop[-1]["id"]
                self.end(card_id, rec, "Stopped by you.")
        elif mine:
            closes = len(mine) == 1 and mine[0]["id"] > rec["result_comment"] and is_word(mine[0]["text"], board.APPROVAL_WORDS)
            if rec["status"] == "waiting" and rec["kind"] == "done" and closes:
                self.finish(card, rec, mine[0]["id"])
            else:
                rec["ready"] = mine[-1]["time"]
        elif done and rec["status"] == "waiting":
            self.finish(card, rec, rec["handled"])     # the owner moved it there
        self.flush(card_id, rec)
        return rec["ready"]

    def look_at_part(self, card, rec):
        """A subtask only shows a worker; comments belong on the main card."""
        self.flush(str(card["id"]), rec)
        if card["updated"] != rec["updated"]:
            rec["updated"] = card["updated"]
            if any(c["author_id"] == self.owner for c in self.client.comments(card["id"])):
                self.note(rec, "part", f"This card only shows a worker. Please comment on the main card: {board.card_link(self.config, rec['parent'])}")
                self.flush(str(card["id"]), rec)

    def parts(self):
        """Take over the state of the workers into their subtasks."""
        for rec in self.cards.values():
            if rec["status"] != "part" or rec["kind"] == "closed":
                continue
            parent = self.cards.get(rec["parent"])
            info = task_control.read_run_json(task_control.run_json_path(rec["folder"], rec["worker"])) or {}
            state = info.get("status") if _changed(task_control.run_json_path(rec["folder"], rec["worker"])) >= rec["began"] else None
            if state in ("running", "waiting") and rec["kind"] != "working":
                rec.update(kind="working", who="bot")
                rec["fields"].setdefault("start_date", board_time(self.clock()))
                self.queue(rec, column="in_progress")
            elif state == "DONE":
                rec.update(kind="closed", who="nobody")
                rec["fields"].update(percent_done=1, end_date=board_time(self.clock()))
                self.queue(rec, column="done")
            elif parent is None or parent["status"] in ("done", "gone") or parent["session"] != rec["session"]:
                rec.update(kind="closed", who="nobody")
                self.queue(rec, "Not finished: the main card was closed.", "done")

    def finish(self, card, rec, handled):
        """The owner closed the card. A repeating one starts over: new session, new approval, dates moved by the board."""
        if card.get("repeats"):
            title, usage_seen, starts, calm = rec["title"], rec["usage_seen"], rec["starts"], rec["calm"]
            keep = {"hash": rec["hash"], "seen": rec["seen"], "updated": rec["updated"], "title": title, "usage_seen": usage_seen, "starts": starts, "calm": calm}
            rec.clear()
            rec.update({**new_record(), **keep, "handled": handled, "ended": True, "fields": {"percent_done": 0}})
            self.queue(rec, "Finished. This card repeats: the next round needs a new \"ok\".")
        else:
            rec.update(status="done", handled=handled)
            rec["fields"].update(percent_done=1, end_date=board_time(self.clock()))
            self.queue(rec, column="done")

    def project(self, card):
        """Folder for a card: the name on a line `Projekt: …`/`Project: …`, or the only one configured. None if unclear."""
        names = [line.split(":", 1)[1].strip() for line in card["text"].split("\n")
                 if ":" in line and line.split(":", 1)[0].strip().lower() in ("projekt", "project")]
        known = self.config.board_projects
        names = names or [label for label in card.get("labels") or [] if label in known]
        if len(names) == 1:
            return known.get(names[0])
        return next(iter(known.values())) if not names and len(known) == 1 else None

    def start(self, card_id, rec):
        """Start or continue the master of a card. Everything that decides is read again directly before."""
        card = self.client.card(int(card_id))
        if card["labels"] is None or is_local(card["labels"]) or (rec["status"] == "new" and text_hash(card) != rec["hash"]):
            rec["calm"] = 0
            return False                     # the next look handles it
        comments = [c for c in self.client.comments(int(card_id)) if not is_usage(c["text"])]
        mine = [c for c in comments if c["author_id"] == self.owner and c["id"] > rec["handled"]]
        if not mine or (rec["status"] == "new" and not board.approval({"seen": rec["seen"]}, [c for c in comments if c["id"] > rec["handled"]], self.owner)):
            rec["calm"] = 0
            return False
        if rec["status"] != "new" and text_hash(card) != rec["sent"]:      # an answer covers only the text that stood there when it was written
            if text_hash(card) != rec["hash"]:
                rec["calm"] = 0
                return False
            if int(board._parse_time(mine[-1]["time"])) < int(board._parse_time(rec["seen"])):
                self.note(rec, f"changed:{rec['hash']}:{mine[-1]['id']}", "The card was changed after your comment. Please comment again, then the work "
                                                                          "continues with the new text.")
                return False
        now = self.clock()
        if rec["status"] == "new" and later(card.get("start"), now):
            self.note(rec, f"start:{card['start']}:{mine[-1]['id']}", "Approved. It begins at the start date of the card.")
            return False
        starts = [t for t in rec["starts"] if now - t < DAY]
        if len(starts) >= self.config.values["board.max_turns"]:
            self.note(rec, f"turns:{mine[-1]['id']}", f"Limit reached: {len(starts)} starts within 24 hours (board.max_turns). "
                                                      "The work continues by itself when the limit allows it.")
            return False
        folder = rec["folder"] or self.project(card)
        if folder not in self.config.board_projects.values() or not os.path.isdir(folder):
            names = ", ".join(sorted(self.config.board_projects)) or "none configured in [board.projects]"
            self.note(rec, "folder:" + rec["hash"], f"Which project? Add a line \"Projekt: <name>\" to the card and approve it again. Known: {names}")
            return False
        if self.usage and not self.quota_allows(rec, mine):
            return False
        if rec["quota_asked"]:                   # the OK for the quota is no message for the master
            mine_texts = [c["text"] for c in mine if c["id"] <= rec["quota_asked"] or not is_word(c["text"], board.APPROVAL_WORDS)]
        else:
            mine_texts = [c["text"] for c in mine]
        first = rec["session"] is None
        rec["folder"] = folder
        prompt = self.prompt(card, rec, mine_texts, first)
        # Saved before the start: if anything breaks from here on, the card counts as running and is never started a second time.
        rec.update(status="running", kind="", session=rec["session"] or str(uuid.uuid4()), folder=folder, handled=mine[-1]["id"], carry=[], ready=None,
                   began=now, starts=starts + [now], sent=text_hash(card), status_comment=None, status_text="", rules=True, quota_asked=0, who="bot")
        if not card.get("start"):
            rec["fields"]["start_date"] = board_time(now)
        rec["outbox"].append({"comments": [], "column": "in_progress", "notify": False, "result": False})
        self.save()
        for old in (*(self.file(rec, kind) for kind in ("out", "err", "pid")), self.steps_file(card_id, rec)):
            old.unlink(missing_ok=True)
        command = [*self.orchestra, "master", "-p", "--output-format", "json", "--permission-mode", self.config.values["board.permission_mode"],
                   "--session-id" if first else "--resume", rec["session"]]
        # Without the ceiling set to 0, Claude Code ends workers that still run in the background after a while.
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID")}
        env["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"] = "0"
        try:
            with open(self.file(rec, "out"), "wb") as out, open(self.file(rec, "err"), "wb") as err:
                proc = subprocess.Popen(["/bin/sh", "-c", f'echo $$ > {shlex.quote(str(self.file(rec, "pid")))}; exec "$@"', "sh", *command],
                                        cwd=folder, env=env, stdin=subprocess.PIPE, stdout=out, stderr=err, start_new_session=True)
        except OSError as exc:
            self.finished(card_id, rec, "question", f"The master could not be started ({exc}).")
            return False
        self.procs[card_id] = proc
        threading.Thread(target=_feed, args=(proc, prompt.encode()), daemon=True).start()
        self.log(f"card {card_id}: {'started' if first else 'continued'}, session {rec['session']}")
        self.flush(card_id, rec)
        return True

    def quota_allows(self, rec, mine):
        """Below the limit: yes. Otherwise, or if the state is unknown, only with a separate OK given after the question."""
        if rec["quota_asked"]:
            newer = [c for c in mine if c["id"] > rec["quota_asked"]]
            if not newer:
                return False
            if is_word(newer[-1]["text"], board.APPROVAL_WORDS):
                return True
        usage, limit = self.usage(), self.config.values["board.quota_percent"]
        if usage is not None and claude_usage.highest(usage) < limit:
            return True
        rec["quota_asked"] = mine[-1]["id"]
        self.queue(rec, f"{claude_usage.sentence(usage)}\nNot started (limit {limit} %, board.quota_percent). \"ok\" starts it anyway, or comment later.",
                   "waiting", notify=True)
        return False

    def prompt(self, card, rec, texts, first):
        texts = rec["carry"] + texts
        rules = RULES.replace("{steps}", str(self.steps_file(card["id"], rec))).replace("{orchestra}", str(REPO / "bin/orchestra"))
        if first:
            notes = [t for t in texts if not is_word(t, board.APPROVAL_WORDS)]
            parts = [rules, f"# The user's task\n{card['title']}\n\n{card['text']}".rstrip()]
            return "\n\n".join(parts + (["# The user's comments\n" + "\n\n".join(notes)] if notes else []))
        parts = [] if rec["rules"] else [rules]  # a session that was opened at the computer does not know them yet
        parts.append("Answer of the user from the board:\n" + "\n\n".join(texts))
        if text_hash(card) != rec["sent"]:
            parts.append(f"The user has also changed the task. It now reads:\n{card['title']}\n\n{card['text']}")
        return "\n\n".join(parts + [f"The rules for the board still apply; last line {DONE} or {QUESTION}."])

    def progress(self):
        """One comment per turn that shows what is going on; edited only if something changed."""
        for card_id, rec in self.cards.items():
            if rec["status"] not in ("running", "desk") or rec["outbox"]:
                continue
            text = self.overview(card_id, rec)
            marks = [line[0] for line in text.split("\n")[1:] if line[:1] in STEP_MARKS.values()]
            percent = round(marks.count("✓") / len(marks), 2) if marks else None
            if percent is not None and min(percent, 0.95) != rec["percent"]:       # 100 % only when the owner closes the card
                rec["percent"] = rec["fields"]["percent_done"] = min(percent, 0.95)
            if text == rec["status_text"]:
                continue
            if rec["status_comment"]:
                self.client.edit_comment(int(card_id), rec["status_comment"], text)
            else:
                rec["status_comment"] = self.client.add_comment(int(card_id), text)
            rec["status_text"] = text
            self.save()

    # -- loop -----------------------------------------------------------------

    def step(self):
        """One look at everything. Errors of the board are logged and tried again at the next look.
        The state lock is held while looking, so a command cannot change the state at the same time."""
        try:
            fd = acquire_state_lock(self.folder)
        except LockTimeout as exc:
            self.log(f"state: {exc}")
            return
        try:
            self.cards = load_state(self.path)     # the file is the truth; self.procs stays in memory
            self._step()
        finally:
            os.close(fd)

    def _step(self):
        self.reap()
        try:
            cards = self.client.cards()
        except board.BoardError as exc:
            self.log(f"board: {exc}")
            return
        present, ready = {str(c["id"]) for c in cards}, []
        for card_id, rec in self.cards.items():
            if card_id not in present and rec["status"] == "part":
                rec.update(kind="closed", outbox=[], fields={}, who=None)      # stays a subtask, whatever happens to the card
            elif card_id not in present and rec["status"] != "gone":
                if rec["status"] == "running":
                    self.end(card_id, rec, "The card is gone.")
                rec.update(status="gone", outbox=[])
                self.save()
        for card in cards:
            try:
                since = self.look(card)
                if since:
                    due = board._parse_time(card["due"]) if card.get("due") else float("inf")
                    ready.append((-(card.get("priority") or 0), due, since, str(card["id"])))
            except (board.BoardError, ValueError, OSError, subprocess.SubprocessError) as exc:
                self.log(f"card {card['id']}: {exc}")
        for *_, card_id in sorted(ready):
            if sum(r["status"] == "running" for r in self.cards.values()) >= self.config.values["board.max_masters"]:
                break
            try:
                self.start(card_id, self.cards[card_id])
                self.flush(card_id, self.cards[card_id])
            except (board.BoardError, ValueError, OSError, subprocess.SubprocessError) as exc:
                self.log(f"card {card_id}: {exc}")
        self.parts()
        try:
            self.progress()
        except board.BoardError as exc:
            self.log(f"board: {exc}")
        for card_id, rec in self.cards.items():
            if rec["status"] != "gone":
                self.show(card_id, rec)
        self.save()

    def close(self):
        """End all masters and say so on their cards."""
        fd = acquire_state_lock(self.folder)
        try:
            self.cards = load_state(self.path)
            for card_id, rec in self.cards.items():
                if rec["status"] == "running":
                    self.end(card_id, rec, "Stopped: the bridge was shut down.")
                try:
                    self.flush(card_id, rec)
                except board.BoardError as exc:
                    self.log(f"card {card_id}: {exc} (posted at the next start)")
        finally:
            os.close(fd)


def board_time(moment):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def later(value, now):
    """Is this date of the board (None: not set) still to come?"""
    return bool(value) and board._parse_time(value) > now


def clock_text(moment):
    return time.strftime("%H:%M", time.localtime(moment))


def _changed(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return 0


def _feed(proc, data):
    try:
        with proc.stdin as pipe:
            pipe.write(data)
    except OSError:
        pass                                 # the process ended early: reap() reports it


# ---------------------------------------------------------------------------
# the by-hand switch between a session at the computer and the board:
# attach, handover, take. They change the same state file as the bridge, under
# the same lock; the bridge never ends or takes over an open session by itself.
# ---------------------------------------------------------------------------

def _session_id(session_id):
    session_id = session_id or os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not session_id:
        raise CommandError("this must run inside a session: CLAUDE_CODE_SESSION_ID is not set")
    return session_id


def _project_folder(config, cwd):
    """The [board.projects] folder that contains the current directory (the most specific one), or none."""
    cwd = os.path.realpath(cwd)
    matches = [os.path.realpath(folder) for folder in config.board_projects.values()
               if cwd == os.path.realpath(folder) or cwd.startswith(os.path.realpath(folder) + os.sep)]
    if not matches:
        names = ", ".join(sorted(config.board_projects)) or "none configured in [board.projects]"
        raise CommandError(f"{cwd} is not one of the project folders: {names}")
    return max(matches, key=len)


def _check_connectable(bridge, card, rec, session_id):
    """The refusals attach and handover share: nothing may change when one of them hits."""
    if card["labels"] is None:
        raise CommandError(f"card {card['id']}: labels cannot be read, it is left alone")
    if is_local(card["labels"]):
        raise CommandError(f"card {card['id']} is labelled local: it is never given to a session")
    if card["column"] == bridge.config.values["board.column.done"]:
        raise CommandError(f"card {card['id']} is in the Done column")
    if rec is not None:
        if rec["status"] == "part":
            raise CommandError(f"card {card['id']} is a subtask: use the main card {rec['parent']}")
        if rec["status"] == "running":
            raise CommandError(f"card {card['id']} is running as a board master; stop it first (comment \"stop\")")
        if rec["session"] and rec["session"] != session_id:
            raise CommandError(f"card {card['id']} belongs to another session ({rec['session']})")
    for other_id, other in bridge.cards.items():
        if other.get("session") == session_id and other["status"] != "part" and str(other_id) != str(card["id"]):
            raise CommandError(f"the session {session_id} is already connected with card {other_id}")


def _connect(config, status_, column, text, client, card_id, title, session_id, cwd, pid, folder):
    """Connect the session of the caller with a card. Everything is checked before anything changes."""
    session_id = _session_id(session_id)
    project = _project_folder(config, cwd or os.getcwd())
    pid = pid or claude_ancestor()
    if not pid:
        raise CommandError("no ancestor process named `claude` was found: this must run inside a Claude session")
    client = client or board.Client(config)
    bridge = Bridge(config, client=client, folder=folder)
    fd = acquire_state_lock(bridge.folder)
    try:
        bridge.cards = load_state(bridge.path)
        connected = next((i for i, r in bridge.cards.items() if r["session"] == session_id and r["status"] not in ("gone", "part")), None)
        if card_id is None and connected:
            card_id = connected
        if card_id is None:
            if not title:
                raise CommandError("name a card id, or --title for a new card")
            card_id = client.create_card(title)
        card = next((c for c in client.cards() if str(c["id"]) == str(card_id)), None)
        if card is None:
            raise CommandError(f"card {card_id} is not on the board")
        card_id = str(card["id"])
        rec = bridge.cards.get(card_id)
        _check_connectable(bridge, card, rec, session_id)
        known = rec is not None and rec["session"] == session_id
        rec = {**new_record(), **(rec or {})}
        bridge.cards[card_id] = rec
        if not known:                            # what stands on the card so far is told to the session here, not a second time later
            mine = [c for c in client.comments(card["id"]) if c["author_id"] == bridge.owner]
            print(f"Card {card_id}: {card['title']}\n{card['text']}\n" + "".join(f"Comment of the user: {c['text']}\n" for c in mine))
            rec.update(handled=max([rec["handled"], *(c["id"] for c in mine)]), hash=text_hash(card), seen=card["updated"], sent=text_hash(card),
                       rules=False)
        if rec["status"] not in ("desk", "leaving"):
            rec.update(began=time.time(), status_comment=None, status_text="")
        rec.update(status=status_, kind="question", session=session_id, folder=project, desk_pid=pid, desk_start=start_identity(pid), ready=None)
        rec["noted"] = [key for key in rec["noted"] if not key.startswith("at-computer:")]
        if status_ == "leaving" and rec["status_comment"]:
            rec["closing_line"] = [rec["status_comment"], f"⏸ 🖥 {clock_text(rec['began'])}–{clock_text(time.time())}"]
            rec.update(status_comment=None, status_text="")
        bridge.queue(rec, text, column, notify=status_ == "leaving", result=bool(text))
        bridge.flush(card_id, rec)
        return card_id, bridge.steps_file(card_id, rec)
    finally:
        release_state_lock(fd)


def attach(config, client=None, card_id=None, title=None, session_id=None, cwd=None, pid=None, folder=None):
    """`orchestra board attach [<card id> | --title …]`: a session at the computer works on the card (status desk)."""
    card_id, steps = _connect(config, "desk", "in_progress", "", client, card_id, title, session_id, cwd, pid, folder)
    print(f"This session is connected with card {card_id}. The user sees the steps in {steps} on the card: at most {MAX_STEPS} short lines in plain words, "
          "each starting with \"✓ \" (done), \"▶ \" (running) or \"○ \" (open). Hand over with: orchestra board handover --text-file -")
    return 0


def handover(config, client=None, text=None, text_file=None, card_id=None, title=None, session_id=None, cwd=None, pid=None, folder=None):
    """`orchestra board handover --text-file <file|-> [<card id> | --title …]`: post where the work stands; the board goes on after /exit."""
    if text_file is not None:
        text = sys.stdin.read() if text_file == "-" else Path(text_file).read_text(encoding="utf-8")
    if not (text or "").strip():
        raise CommandError("handover needs a text: where the work stands and what is open (--text-file <file>, or - for stdin)")
    card_id, _ = _connect(config, "leaving", "waiting", text.strip(), client, card_id, title, session_id, cwd, pid, folder)
    print(f"Card {card_id} was handed over. The session must be closed now (/exit); after that a comment on the card continues it.")
    return 0


def subtask(config, title, worker, priority=0, client=None, session_id=None, folder=None):
    """`orchestra board subtask "<title>" --task <worker task>`: run by the master of a card; shows one worker as a subtask."""
    session_id = _session_id(session_id)
    if not title.strip():
        raise CommandError("the subtask needs a title")
    if not 0 <= priority <= 5:
        raise CommandError("priority: 1 (low) to 5 (urgent)")
    client = client or board.Client(config)
    bridge = Bridge(config, client=client, folder=folder)
    fd = acquire_state_lock(bridge.folder)
    try:
        bridge.cards = load_state(bridge.path)
        parent = next((i for i, r in bridge.cards.items() if r["session"] == session_id and r["status"] in ("running", "desk")), None)
        if parent is None:
            raise CommandError("this session has no card on the board")
        known = next((i for i, r in bridge.cards.items() if r["status"] == "part" and r["kind"] != "closed" and r["session"] == session_id
                      and r["worker"] == worker), None)
        if known:
            print(f"Task {worker} is already shown as card {known}.")
            return 0
        card_id = client.create_card(title.strip()[:200])
        rec = bridge.cards[str(card_id)] = {**new_record(), "status": "part", "title": title.strip()[:200], "session": session_id, "parent": parent,
                                            "worker": worker, "folder": bridge.cards[parent]["folder"], "began": time.time()}
        if priority:
            rec["fields"]["priority"] = priority
        bridge.save()                            # known from here on: it can never count as a card of its own
        client.make_part(parent, card_id)
        bridge.queue(rec, column="approved")
        bridge.flush(str(card_id), rec)
        bridge.show(str(card_id), rec)
    finally:
        release_state_lock(fd)
    print(f"Subtask {card_id} shows task {worker}.")
    return 0


def take(config, client=None, card_id=None, folder=None):
    """`orchestra board take <card id>`: continue the card's session in this terminal instead of the bridge."""
    client = client or board.Client(config)
    bridge = Bridge(config, client=client, folder=folder)
    fd = acquire_state_lock(bridge.folder)
    try:
        bridge.cards = load_state(bridge.path)
        rec = bridge.cards.get(str(card_id))
        if rec is None or not rec.get("session"):
            raise CommandError(f"card {card_id} has no session: `orchestra board attach` it first")
        if rec["status"] == "part":
            raise CommandError(f"card {card_id} is a subtask: use the main card {rec['parent']}")
        if rec["status"] == "running":
            raise CommandError(f"card {card_id} runs as a board master: comment \"stop\" or wait until it ends")
        if rec["status"] in ("desk", "leaving") and identity_alive(rec.get("desk_pid"), rec.get("desk_start")):
            raise CommandError(f"card {card_id} is open at the computer (session {rec['session']})")
        project = rec["folder"]
        if not project or not os.path.isdir(project):
            raise CommandError(f"the folder of card {card_id} ({project or 'none'}) does not exist")
        mine = [c for c in client.comments(int(card_id)) if c["author_id"] == bridge.config.values["board.owner_id"]
                and c["id"] > rec["handled"]]
        texts = rec["carry"] + [c["text"] for c in mine if not is_usage(c["text"])]
        if mine:
            rec["handled"] = mine[-1]["id"]
        rec["carry"] = []
        try:
            bridge.flush(str(card_id), rec)
        except board.BoardError as exc:
            print(f"warning: the outbox was not posted ({exc})", file=sys.stderr)
        rec.update(status="desk", desk_pid=os.getpid(), desk_start=start_identity(os.getpid()),
                   began=time.time(), status_comment=None, status_text="", rules=False)
        bridge.queue(rec, column="in_progress")
    finally:
        release_state_lock(fd)
    # The lock is free again; this process keeps its pid and becomes the session.
    orchestra = str(REPO / "bin/orchestra")
    prompt = ["The user is back at the computer; the rules for the board no longer apply." + ("\nComments from the board not answered yet:\n" +
              "\n\n".join(texts) if texts else " Say in two sentences where the work stands.")]
    try:
        os.chdir(project)
        os.execvp(orchestra, [orchestra, "master", "--resume", str(rec["session"]), *prompt])
    except OSError as exc:
        fd = acquire_state_lock(bridge.folder)
        try:
            bridge.cards = load_state(bridge.path)
            rec = bridge.cards.get(str(card_id))
            if rec is not None:
                rec.update(status="waiting", desk_pid=None, desk_start=None, carry=texts)
                bridge.save()
        finally:
            release_state_lock(fd)
        raise CommandError(f"the session could not be taken over ({exc}); the card waits for a comment") from None


def state_name(config):
    """One state file per board: card numbers mean something else on another board."""
    return "state-" + hashlib.sha256(f"{config.values['board.url'].rstrip('/')}#{config.values['board.project']}".encode()).hexdigest()[:12] + ".json"


def load_state(path):
    try:
        cards = json.loads(Path(path).read_text(encoding="utf-8"))["cards"]
        if not isinstance(cards, dict) or not all(isinstance(rec, dict) for rec in cards.values()):
            raise TypeError
        return {card_id: {**new_record(), **rec} for card_id, rec in cards.items()}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError):
        raise StateError(f"{path} cannot be read. Without it cards could run twice, so the bridge does not start. "
                         "Restore the file, or move it away if no card is being worked on.") from None


def run(config, folder=None):
    folder = Path(folder or os.path.join(run_log.state_dir(), "board"))
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(folder / "lock", "a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.seek(0)
            print(f"orchestra: a bridge is already running (pid {lock.read().strip() or 'unknown'})", file=sys.stderr)
            return 1
        lock.truncate(0)
        lock.write(str(os.getpid()))
        lock.flush()
        if board.check(config):
            return 1
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        quota = claude_usage.read if config.values["master.backend"] == "claude-code" else None
        bridge = Bridge(config, folder=folder, usage=quota)
        bridge.log(f"bridge runs, looks every {config.values['board.interval']} s")
        while not stop.is_set():
            bridge.step()
            stop.wait(config.values["board.interval"])
        bridge.close()
        bridge.log("bridge ended")
    return 0


def status(config, folder=None):
    cards = load_state(Path(folder or os.path.join(run_log.state_dir(), "board")) / state_name(config))
    known = [(i, r) for i, r in cards.items() if r["session"] or r["status"] != "new"]
    for card_id, rec in known:
        shown = {"desk": "at the computer", "leaving": "waiting for the session to be closed"}.get(rec["status"], rec["status"])
        print(f"{card_id:>5}  {shown:<8} {rec.get('title', '')[:60]}  {rec['session'] or ''}")
    if not known:
        print("The bridge knows no started card.")
    return 0


def main(command, config, args=()):
    if not board.enabled(config):
        print("Board is off (board.url = none)")
        return 0
    ap = argparse.ArgumentParser(prog=f"orchestra board {command}")
    if command in ("attach", "handover", "take"):
        ap.add_argument("card", type=int, nargs=None if command == "take" else "?")
    if command in ("attach", "handover"):
        ap.add_argument("--title")
    if command == "handover":
        ap.add_argument("--text-file", required=True)
    if command == "subtask":
        ap.add_argument("title")
        ap.add_argument("--task", required=True)
        ap.add_argument("--priority", type=int, default=0)
    given = ap.parse_args(list(args))
    try:
        if command == "subtask":
            return subtask(config, given.title, given.task, given.priority)
        if command == "attach":
            return attach(config, card_id=given.card, title=given.title)
        if command == "handover":
            return handover(config, text_file=given.text_file, card_id=given.card, title=given.title)
        if command == "take":
            return take(config, card_id=given.card)
        return run(config) if command == "run" else status(config)
    except (StateError, CommandError, LockTimeout, board.BoardError, OSError) as exc:
        print(f"orchestra: {exc}", file=sys.stderr)
        return 1
