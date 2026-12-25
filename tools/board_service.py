#!/usr/bin/env python3
"""The bridge between the board and Orchestra masters: `orchestra board run` and `orchestra board status`.

A card approved by the owner starts a master (Claude Code without a terminal). Its questions and results become comments, the
owner's comments continue the same session. This program decides everything here, no AI does. Rules it must never break:

- Only comments of board.owner_id count. Without a valid approval of the current text nothing starts.
- A card labelled `lokal`/`local`, or whose labels cannot be read, never reaches Claude.
- At most one master per card: the state is saved BEFORE a start, and the child itself writes its pid.
- A result is stored before it is posted. A crash in between repeats a comment at worst, it never loses a result.
"""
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
import run_log
import task_control

REPO = Path(os.path.realpath(__file__)).parent.parent
LOCAL_LABELS = ("lokal", "local")
DONE, QUESTION = "BOARD_DONE", "BOARD_QUESTION"
COMMENT_LIMIT = 20_000
DAY = 24 * 3600

RULES = f"""You were started from the user's task board. Nobody sits at the terminal.
- Your last message is posted on the card as a comment. It must be understandable without anything else: result first, then open points.
- If you need a decision, end your turn with the question, its options and your recommendation. The answer comes as the next message.
- Push, merge, release, deployment, deletion and installing software need an explicit OK for exactly that action. The approval that
  started this card does not cover them: ask.
- An action that was denied: do not work around it, ask.
- The last line of your last message is exactly {DONE} (the task is finished) or {QUESTION} (you need an answer)."""


class StateError(Exception):
    """The state file cannot be used; starting without it could run cards twice."""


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


class Bridge:
    def __init__(self, config, client=None, folder=None, clock=time.time, orchestra=None, log=None, grace=10.0):
        self.config, self.clock, self.grace = config, clock, grace
        self.client = client or board.Client(config)
        self.owner = config.values["board.owner_id"]
        self.orchestra = [str(x) for x in (orchestra or [REPO / "bin/orchestra"])]
        self.log = log or (lambda text: print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True))
        self.folder = Path(folder or os.path.join(run_log.state_dir(), "board"))
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.folder / state_name(config)
        self.cards = load_state(self.path)
        self.procs, self.columns = {}, None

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

    def flush(self, card_id, rec):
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

    def workers(self, rec):
        """Tasks in the folder that were started by this session: [name, …]."""
        root = Path(rec["folder"]) / ".orchestra"
        if not root.is_dir():
            return []
        return sorted(d.name for d in root.iterdir() if d.is_dir() and run_log.run_info(str(d)).get("session") == rec["session"])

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
        rec.update(status="waiting", kind=kind, status_comment=None, status_text="")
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
        if rec is None:
            if done:
                return None
            rec = self.cards[card_id] = {"status": "new", "kind": "", "hash": "", "seen": "", "session": None, "folder": None, "handled": 0,
                                         "starts": [], "began": 0, "outbox": [], "noted": [], "carry": [], "result_comment": 0,
                                         "status_comment": None, "status_text": "", "sent": "", "updated": "", "calm": 0, "ready": None}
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
        if rec["calm"] > 3:
            return rec["ready"]
        rec["ready"] = None
        comments = self.client.comments(card["id"])
        mine = [c for c in comments if c["author_id"] == self.owner and c["id"] > rec["handled"]]
        if rec["status"] == "new":
            if board.approval({"seen": rec["seen"]}, comments, self.owner):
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
                rec.update(status="done", handled=mine[0]["id"])
                self.queue(rec, column="done")
            else:
                rec["ready"] = mine[-1]["time"]
        elif done and rec["status"] == "waiting":
            rec["status"] = "done"           # the owner moved it there
            self.save()
        self.flush(card_id, rec)
        return rec["ready"]

    def project(self, card):
        """Folder for a card: the name on a line `Projekt: …`/`Project: …`, or the only one configured. None if unclear."""
        names = [line.split(":", 1)[1].strip() for line in card["text"].split("\n")
                 if ":" in line and line.split(":", 1)[0].strip().lower() in ("projekt", "project")]
        known = self.config.board_projects
        if len(names) == 1:
            return known.get(names[0])
        return next(iter(known.values())) if not names and len(known) == 1 else None

    def start(self, card_id, rec):
        """Start or continue the master of a card. Everything that decides is read again directly before."""
        card = self.client.card(int(card_id))
        if card["labels"] is None or is_local(card["labels"]) or (rec["status"] == "new" and text_hash(card) != rec["hash"]):
            rec["calm"] = 0
            return False                     # the next look handles it
        comments = self.client.comments(int(card_id))
        mine = [c for c in comments if c["author_id"] == self.owner and c["id"] > rec["handled"]]
        if not mine or (rec["status"] == "new" and not board.approval({"seen": rec["seen"]}, comments, self.owner)):
            rec["calm"] = 0
            return False
        now = self.clock()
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
        first = rec["session"] is None
        prompt = self.prompt(card, rec, [c["text"] for c in mine], first)
        # Saved before the start: if anything breaks from here on, the card counts as running and is never started a second time.
        rec.update(status="running", kind="", session=rec["session"] or str(uuid.uuid4()), folder=folder, handled=mine[-1]["id"], carry=[], ready=None,
                   began=now, starts=starts + [now], sent=text_hash(card), status_comment=None, status_text="")
        rec["outbox"].append({"comments": [], "column": "in_progress", "notify": False, "result": False})
        self.save()
        for kind in ("out", "err", "pid"):
            self.file(rec, kind).unlink(missing_ok=True)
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

    def prompt(self, card, rec, texts, first):
        texts = rec["carry"] + texts
        if first:
            notes = [t for t in texts if not is_word(t, board.APPROVAL_WORDS)]
            parts = [RULES, f"# The user's task\n{card['title']}\n\n{card['text']}".rstrip()]
            return "\n\n".join(parts + (["# The user's comments\n" + "\n\n".join(notes)] if notes else []))
        parts = ["Answer of the user from the board:\n" + "\n\n".join(texts)]
        if text_hash(card) != rec["sent"]:
            parts.append(f"The user has also changed the task. It now reads:\n{card['title']}\n\n{card['text']}")
        return "\n\n".join(parts + [f"The rules from the start still apply; last line {DONE} or {QUESTION}."])

    def progress(self):
        """One comment per turn that shows what is going on; edited only if something changed."""
        for card_id, rec in self.cards.items():
            if rec["status"] != "running" or rec["outbox"]:
                continue
            text = "Working since " + time.strftime("%H:%M", time.localtime(rec["began"])) + ". Comment \"stop\" to end it."
            for task in self.workers(rec):
                text += f"\n- {task}: {task_control.sentence(task, rec['folder'])}"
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
        """One look at everything. Errors of the board are logged and tried again at the next look."""
        self.reap()
        try:
            cards = self.client.cards()
        except board.BoardError as exc:
            self.log(f"board: {exc}")
            return
        present, ready = {str(c["id"]) for c in cards}, []
        for card_id, rec in self.cards.items():
            if card_id not in present and rec["status"] != "gone":
                if rec["status"] == "running":
                    self.end(card_id, rec, "The card is gone.")
                rec.update(status="gone", outbox=[])
                self.save()
        for card in cards:
            try:
                since = self.look(card)
                if since:
                    ready.append((since, str(card["id"])))
            except (board.BoardError, ValueError, OSError, subprocess.SubprocessError) as exc:
                self.log(f"card {card['id']}: {exc}")
        for _, card_id in sorted(ready):
            if sum(r["status"] == "running" for r in self.cards.values()) >= self.config.values["board.max_masters"]:
                break
            try:
                self.start(card_id, self.cards[card_id])
                self.flush(card_id, self.cards[card_id])
            except (board.BoardError, ValueError, OSError, subprocess.SubprocessError) as exc:
                self.log(f"card {card_id}: {exc}")
        try:
            self.progress()
        except board.BoardError as exc:
            self.log(f"board: {exc}")
        self.save()

    def close(self):
        """End all masters and say so on their cards."""
        for card_id, rec in self.cards.items():
            if rec["status"] == "running":
                self.end(card_id, rec, "Stopped: the bridge was shut down.")
            try:
                self.flush(card_id, rec)
            except board.BoardError as exc:
                self.log(f"card {card_id}: {exc} (posted at the next start)")


def _feed(proc, data):
    try:
        with proc.stdin as pipe:
            pipe.write(data)
    except OSError:
        pass                                 # the process ended early: reap() reports it


def state_name(config):
    """One state file per board: card numbers mean something else on another board."""
    return "state-" + hashlib.sha256(f"{config.values['board.url'].rstrip('/')}#{config.values['board.project']}".encode()).hexdigest()[:12] + ".json"


def load_state(path):
    try:
        cards = json.loads(Path(path).read_text(encoding="utf-8"))["cards"]
        if not isinstance(cards, dict):
            raise TypeError
        return cards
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
        bridge = Bridge(config, folder=folder)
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
        print(f"{card_id:>5}  {rec['status']:<8} {rec.get('title', '')[:60]}  {rec['session'] or ''}")
    if not known:
        print("The bridge knows no started card.")
    return 0


def main(command, config):
    if not board.enabled(config):
        print("Board is off (board.url = none)")
        return 0
    try:
        return run(config) if command == "run" else status(config)
    except (StateError, board.BoardError) as exc:
        print(f"orchestra: {exc}", file=sys.stderr)
        return 1
