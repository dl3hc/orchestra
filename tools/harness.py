#!/usr/bin/env python3
"""The worker program behind one interface: start command, measured values, start errors, short tests.

Everything specific to OpenCode lives here and in orch_config.render_opencode (its configuration file).
`workers.harness` selects the class; so far only "opencode" exists.

Command line: harness.py doctor <timeout_s>   → one line "ok …" or "no …" for `orchestra doctor`
"""
import collections
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

Usage = collections.namedtuple("Usage", "compactions max_context output_tokens billed_tokens")
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class OpenCode:
    program = "opencode"
    database = os.path.join("~", ".local", "share", "opencode", "opencode.db")
    # Known messages at the end of log.txt → cause in the run log, so errors can be counted across sessions
    error_patterns = (
        ("Compaction summary reached the output token limit", "summary_too_long"),
        ("Unsupported package", "opencode_start_error"),
        ("Agent not found", "opencode_start_error"),
    )

    def command(self, agent, model, task, message):
        # --standalone: a private server. Otherwise a background service that happens to run answers with the
        # configuration it was started with, and roles, models or rules of this run are missing.
        return [self.program, "run", "--standalone", "--agent", agent, "--model", model.id, "--auto", "--title", task,
                "--file", os.path.join(".orchestra", task, "task.md"), message]

    def environment(self, model, default, env=None):
        """Environment of a run. The configuration file holds the compaction values of the default model only."""
        env = dict(os.environ if env is None else env)
        if model.compaction != default.compaction and "OPENCODE_CONFIG_CONTENT" not in env:
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps({"compaction": model.compaction})
        return env

    def database_path(self):
        return os.environ.get("ORCHESTRA_OPENCODE_DB") or os.path.expanduser(self.database)

    @staticmethod
    def usage(db_path, task, project, start_ms):
        """Query the OpenCode database read-only: Usage(compactions, max_context, output_tokens, billed_tokens).

        Only sessions created after start_ms (title==task, directory==project folder),
        plus their children (parent_id, recursively). Any error (file missing, locked, different
        schema) → Usage(0, None, None, None), never a termination. Tokens/computation:
        ctx = input + cache.read + cache.write + output + reasoning; billed is the sum over all
        answers without what was read from the cache."""
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        except sqlite3.Error:
            return Usage(0, None, None, None)
        try:
            con.row_factory = sqlite3.Row
            matched = [(r["id"], r["parent_id"]) for r in con.execute(
                "SELECT id, parent_id FROM session_v2 WHERE title = ? AND directory = ? "
                "AND time_created >= ?", (task, project, start_ms))]
            matched_ids = {i for i, _ in matched}
            main = [i for i, parent in matched if parent not in matched_ids]
            known = set(main)
            frontier = set(main)
            while frontier:
                q = ",".join("?" * len(frontier))
                children = {r["id"] for r in con.execute(
                    f"SELECT id FROM session_v2 WHERE parent_id IN ({q})", sorted(frontier))}
                children -= known
                if not children:
                    break
                known |= children
                frontier = children
            compactions = 0
            max_context = None
            output_token_count = billed = 0
            if known:
                q = ",".join("?" * len(known))
                for row in con.execute(
                        f"SELECT type, data FROM session_message WHERE session_id IN ({q})",
                        sorted(known)):
                    if row["type"] == "compaction":
                        compactions += 1
                        continue
                    if row["type"] != "assistant":
                        continue
                    try:
                        d = json.loads(row["data"])
                    except ValueError:
                        continue
                    tokens = d.get("tokens") or {}
                    inp = tokens.get("input", 0) or 0
                    out = tokens.get("output", 0) or 0
                    reason = tokens.get("reasoning", 0) or 0
                    cache = tokens.get("cache") or {}
                    cache_read = cache.get("read", 0) or 0
                    cache_write = cache.get("write", 0) or 0
                    output_token_count += out + reason
                    billed += inp + cache_write + out + reason
                    ctx = inp + cache_read + cache_write + out + reason
                    max_context = ctx if max_context is None else max(max_context, ctx)
            return Usage(compactions, max_context, output_token_count, billed)
        except Exception:
            # Missing, locked, different schema: never lead to termination.
            return Usage(0, None, None, None)
        finally:
            try:
                con.close()
            except Exception:
                pass
    def _short_run(self, arguments, timeout, env=None):
        """Short real run in an empty folder: (exit code or None on timeout, output, error output, files, seconds)."""
        folder = tempfile.mkdtemp(prefix="orchestra-doctor-")
        work = os.path.join(folder, "work")       # no project configuration to be found here
        os.mkdir(work)
        start, code = time.monotonic(), None
        try:
            with open(os.path.join(folder, "out"), "wb") as out, open(os.path.join(folder, "err"), "wb") as err:
                proc = subprocess.Popen([self.program, "run", "--standalone", *arguments], stdin=subprocess.DEVNULL,
                                        stdout=out, stderr=err, cwd=work, env=env, start_new_session=True)
                try:
                    code = proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:      # end the whole process group (macOS has no `timeout`)
                    for sig in (signal.SIGTERM, signal.SIGKILL):
                        try:
                            os.killpg(proc.pid, sig)
                        except OSError:
                            break
                        time.sleep(0.3)
                    proc.wait(timeout=5)
            texts = []
            for name in ("out", "err"):
                with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as fh:
                    texts.append([z for z in (ANSI.sub("", l).strip() for l in fh) if z])
            files = {}
            for name in os.listdir(work):
                if os.path.isfile(os.path.join(work, name)):
                    with open(os.path.join(work, name), encoding="utf-8", errors="replace") as fh:
                        files[name] = fh.read(200)
            return code, texts[0], texts[1], files, time.monotonic() - start
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    @staticmethod
    def _reason(code, out, err, timeout):
        if code is None:
            reason = "no answer after %g s" % timeout + (f"; last stderr line: {err[-1]}" if err else "")
        else:
            reason = next((l for l in err if "Error:" in l), None) or (err or out or [f"exit code {code}"])[-1]
        if any("Unsupported package" in l for l in out + err):
            reason += " — provider package is missing in opencode.jsonc, run install.sh again"
        return reason

    def doctor(self, timeout):
        """Only a real start shows cold start errors and a broken configuration on disk. (ok, text)"""
        try:
            code, out, err, _, seconds = self._short_run(["--agent", "worker", "Answer only with OK"], timeout)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"cannot be run: {exc}"
        if code == 0 and any(l.rstrip(".").strip() == "OK" for l in out):
            return True, "OK (%.1f s)" % seconds
        return False, self._reason(code, out, err, timeout)

    def tool_test(self, config, model, timeout=180):
        """Many models answer but fail at using tools: have a file written and check it. (ok, text)"""
        import models
        env = self.environment(model, models.resolve(config, config.values["workers.model"]))
        try:
            code, out, err, files, seconds = self._short_run(
                ["--agent", "worker", "--model", model.id, "--auto",
                 "Create the file probe.txt with exactly the content: orchestra 4711"], timeout, env)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"cannot be run: {exc}"
        if files.get("probe.txt", "").strip() == "orchestra 4711":
            return True, "uses tools: file written (%.1f s)" % seconds
        if code == 0:
            return False, "answers, but did not write the requested file: not suitable as a worker"
        return False, self._reason(code, out, err, timeout)


PROGRAMS = {"opencode": OpenCode}


def current(config):
    return PROGRAMS[config.values["workers.harness"]]()


if __name__ == "__main__":
    import orch_config
    try:
        seconds = float(sys.argv[2])
    except (IndexError, ValueError):
        seconds = 120.0
    passed, line = current(orch_config.load_config()).doctor(seconds)
    print(("ok" if passed else "no") + " Short OpenCode call: " + line)
