"""Tests for the run log (task t1b-tests).

Check: tools/run_log.py (appending, merging into attempts, metrics,
90-day cleanup) and the integration (`orchestra run`/`orchestra worker`/`orchestra stats`).
The real bin/orchestra is tested via subprocess; `opencode` is a fake in
$HOME/.local/bin (pattern: tests/test_orchestra_run.py). Only unittest + standard library,
no pytest. Each test gets its own temp folder with HOME, ORCHESTRA_STATE_DIR,
ORCHESTRA_ENV pointing to a does-not-exist path, HERDR_ENV=0 and ORCHESTRA_POLL=1.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ORCHESTRA = str(REPO / "bin" / "orchestra")
sys.path.insert(0, str(REPO / "tools"))
import run_log  # noqa: E402  (in-process tests for pure functions)

# Fake for opencode: behavior via FAKE_MODE, task name via the --title argument.
FAKE_OPENCODE = r"""#!/usr/bin/env bash
task=""; prev=""
for a in "$@"; do if [ "$prev" = --title ]; then task="$a"; fi; prev="$a"; done
n=$(cat "$FAKE_CALLS" 2>/dev/null || echo 0); n=$((n+1)); echo "$n" > "$FAKE_CALLS"
case "${FAKE_MODE:-done}" in
  done)  echo "ORCHESTRA_DONE $task"; exit 0 ;;
  crash) exit 3 ;;
  blocked) echo "ORCHESTRA_BLOCKED $task"; exit 0 ;;
  checkfail-once)
    # acceptance fails only on the first worker call
    if [ "$n" = 1 ]; then touch "$CHECK_FAIL_FILE"; else rm -f "$CHECK_FAIL_FILE"; fi
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  hang)
    # hangs until the supervisor kills it (SIGTERM test); no orphan sleep: exec
    exec sleep 300 ;;
  *) echo "unknown FAKE_MODE" >&2; exit 2 ;;
esac
"""


class Base(unittest.TestCase):
    """Shared fixture: temp HOME with the fake, state folder, git repo as project."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="t1b-tests-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.home = self.root / "home"
        (self.home / ".local" / "bin").mkdir(parents=True)
        fake = self.home / ".local" / "bin" / "opencode"
        fake.write_text(FAKE_OPENCODE)
        fake.chmod(0o755)
        self.state = self.root / "state"
        self.state.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        subprocess.run(["git", "init", "-q", "."], cwd=self.project, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["git", "config", "user.email", "t@t"], cwd=self.project, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=self.project, check=True)
        (self.project / "readme.md").write_text("initial\n")
        subprocess.run(["git", "add", "-A"], cwd=self.project, check=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=self.project, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._started = []   # Popen objects that are safely killed at the end

    def tearDown(self):
        # End all started supervisor processes (pid files), then clean up.
        for pid in self._pid_files():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        for proc in self._started:
            try:
                proc.kill()
                proc.wait(timeout=10)
            except Exception:
                pass
        # Make the state folder writable again if needed (case 7 chmods it)
        for path in (self.state, self.state / "slots"):
            try:
                os.chmod(path, 0o755)
            except OSError:
                pass

    def env(self, **overrides) -> dict:
        """Environment like in production: HOME points into temp, no Herdr, fake in PATH."""
        e = {k: v for k, v in os.environ.items() if k != "HERDR_ENV"}
        e.update({
            "HOME": str(self.home),
            "ORCHESTRA_STATE_DIR": str(self.state),
            "ORCHESTRA_ENV": str(self.root / "does-not-exist.env"),
            "HERDR_ENV": "0",
            "ORCHESTRA_POLL": "1",
            "ORCHESTRA_MAX_WORKERS": "1",
            "FAKE_MODE": "done",
            "FAKE_CALLS": str(self.root / "calls"),
            "CHECK_FAIL_FILE": str(self.root / "checkfail"),
        })
        e.pop("ORCHESTRA_ATTEMPT", None)
        e.update(overrides)
        return e

    def orchestra(self, *args, env=None, timeout=180) -> subprocess.CompletedProcess:
        return subprocess.run([ORCHESTRA, *args], cwd=self.project, env=env or self.env(),
                              capture_output=True, text=True, timeout=timeout)

    def _pid_files(self):
        pids = []
        for path in self.project.glob(".orchestra/*/pid"):
            try:
                pids.append(int(path.read_text().strip()))
            except (OSError, ValueError):
                pass
        return pids

    def wait_for_pid_file(self, task, timeout=30):
        """Wait for a worker's pid file; returns: pid."""
        deadline = time.monotonic() + timeout
        path = self.project / ".orchestra" / task / "pid"
        while time.monotonic() < deadline:
            try:
                return int(path.read_text().strip())
            except (OSError, ValueError):
                time.sleep(0.05)
        self.fail(f"no pid file for {task} after {timeout} s")

    def events(self):
        """(events, corrupt lines) from the real log (in-process)."""
        return run_log.read_events(str(self.state))

    def attempts(self):
        return run_log.merge(self.events()[0])

    def stats_json(self, session=None, env=None):
        args = ["stats", "--json"]
        if session:
            args += ["--session", session]
        r = self.orchestra(*args, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)


class Case1And2OrchestratedRun(Base):

    def test_case1_run_with_rework(self):
        """Two attempts: first DONE with failed acceptance, then DONE/ok."""
        env = self.env(FAKE_MODE="checkfail-once")
        r = self.orchestra("run", "coder", "t1", "Brief t1",
                           "--check", 'test ! -f "$CHECK_FAIL_FILE"', env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("ORCHESTRA_DONE t1"), r.stdout[:200])

        attempts = self.attempts()
        self.assertEqual(len(attempts), 2)
        attempts_by = {v["attempt"]: v for v in attempts}
        self.assertEqual(sorted(attempts_by), [1, 2])
        for v in attempts_by.values():
            self.assertEqual(v["worker_status"], "DONE")
            self.assertEqual(v["result_status"], "DONE")
        self.assertEqual(attempts_by[1]["acceptance"], "error")
        self.assertEqual(attempts_by[2]["acceptance"], "ok")
        # exactly one start/end/result per attempt
        for v in attempts_by.values():
            self.assertTrue(v.get("hat_end") and v.get("hat_result"))
        self.assertEqual(self.event_count("result"), 2)

    def test_case2_run_with_crash_and_one_retry(self):
        """Two FAILED attempts (crash + --retries 1), each listed exactly once."""
        env = self.env(FAKE_MODE="crash")
        r = self.orchestra("run", "coder", "t2", "Brief t2",
                           "--retries", "1", env=env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("ORCHESTRA_FAILED t2"), r.stdout[:200])

        attempts = self.attempts()
        self.assertEqual(len(attempts), 2)
        attempts_by = {v["attempt"]: v for v in attempts}
        self.assertEqual(sorted(attempts_by), [1, 2])
        for v in attempts_by.values():
            self.assertEqual(v["worker_status"], "FAILED")
            self.assertEqual(v["result_status"], "FAILED")
            self.assertEqual(v["acceptance"], "none")
        # exactly once each: per attempt exactly one start, end and result
        self.assertEqual(self.event_count("start"), 2)
        self.assertEqual(self.event_count("end"), 2)
        self.assertEqual(self.event_count("result"), 2)

    def event_count(self, art):
        return sum(1 for ev in self.events()[0] if ev.get("event") == art)


class Case3WorkerDirect(Base):

    def test_case3_worker_direct(self):
        """`orchestra worker` without report: status DONE, acceptance none, not counted as lost."""
        env = self.env(FAKE_MODE="done")
        r = self.orchestra("worker", "coder", "t3", "Brief t3", env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        attempts = self.attempts()
        self.assertEqual(len(attempts), 1)
        v = attempts[0]
        self.assertEqual(v["worker_status"], "DONE")
        self.assertIsNone(v.get("result_status"))      # no `result` event (no run_report)
        self.assertNotIn("acceptance", v)
        self.assertEqual(v["attempt"], 1)

        # Metrics: DONE → not counted as lost worker time; acceptance "none".
        data = self.stats_json()
        lost_worker_time_metric = data["metrics"]["lost_worker_time"]
        self.assertEqual(lost_worker_time_metric["runs"], 0)
        self.assertEqual(lost_worker_time_metric["value"], 0)
        r_text = self.orchestra("stats", env=env, timeout=60)
        self.assertEqual(r_text.returncode, 0, r_text.stderr)
        self.assertIn("Acceptance none", r_text.stdout)
        self.assertIn("0 runs without DONE", r_text.stdout)


class Case4Sigterm(Base):

    def wait_for_termination(self, pid, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            time.sleep(0.05)
        return False

    def test_case4a_sigterm_during_run(self):
        """SIGTERM to the supervisor while it supervises opencode: exactly one attempt, cancelled."""
        env = self.env(FAKE_MODE="hang")
        p = subprocess.Popen([ORCHESTRA, "worker", "coder", "t4a", "Brief t4a"],
                             cwd=self.project, env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._started.append(p)
        pid = self.wait_for_pid_file("t4a")
        time.sleep(1.0)   # signal handler in run_worker is registered (pid file before!)
        os.kill(pid, signal.SIGTERM)
        self.assertTrue(self.wait_for_termination(pid), "run_worker kept running after SIGTERM")
        p.wait(timeout=30)

        attempts = self.attempts()
        self.assertEqual(len(attempts), 1)
        v = attempts[0]
        self.assertEqual(v["worker_status"], "cancelled")
        self.assertEqual(v["attempt"], 1)
        self.assertEqual(self.event_count_attempt(v["id"], "end"), 1)

    def test_case4b_sigterm_while_waiting_for_slot(self):
        """SIGTERM to a worker waiting for a free slot: cancelled, one attempt."""
        env = self.env(FAKE_MODE="hang")
        p_a = subprocess.Popen([ORCHESTRA, "worker", "coder", "t4a", "Brief a"],
                               cwd=self.project, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._started.append(p_a)
        pid_a = self.wait_for_pid_file("t4a")
        # A occupies the only slot before B starts: wait for the slot file.
        slot = self.state / "slots" / "slot-1"
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not slot.exists():
            time.sleep(0.05)
        self.assertTrue(slot.exists(), "A did not occupy a slot")
        time.sleep(0.5)

        p_b = subprocess.Popen([ORCHESTRA, "worker", "coder", "t4b", "Brief b"],
                               cwd=self.project, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._started.append(p_b)
        pid_b = self.wait_for_pid_file("t4b")
        time.sleep(1.0)   # B now waits for A's slot
        os.kill(pid_b, signal.SIGTERM)
        self.assertTrue(self.wait_for_termination(pid_b), "B kept running after SIGTERM")
        p_b.wait(timeout=30)

        attempts_b = [v for v in self.attempts() if v.get("task") == "t4b"]
        self.assertEqual(len(attempts_b), 1)
        self.assertEqual(attempts_b[0]["worker_status"], "cancelled")
        self.assertEqual(attempts_b[0]["attempt"], 1)

        # A is still running (holds the slot) and is also terminated: that too is a cancelled attempt.
        os.kill(pid_a, signal.SIGTERM)
        self.assertTrue(self.wait_for_termination(pid_a), "A kept running after SIGTERM")
        p_a.wait(timeout=30)
        attempts_a = [v for v in self.attempts() if v.get("task") == "t4a"]
        self.assertEqual(len(attempts_a), 1)
        self.assertEqual(attempts_a[0]["worker_status"], "cancelled")

    def event_count_attempt(self, run_id, art):
        return sum(1 for ev in self.events()[0]
                   if ev.get("id") == run_id and ev.get("event") == art)


class Case5StartWithoutEnd(Base):
    """`start` event without `end`: status follows the liveness of the pid."""

    def test_case5_live_pid_is_running(self):
        p = subprocess.Popen(["sleep", "30"])
        self.addCleanup(p.kill)
        self.addCleanup(p.wait)
        ev = dict(run_log.event("run-alive", "start", "t5"),
                  pid=p.pid, session=None, attempt=1)
        self.assertTrue(run_log.append(str(self.state), ev))
        v = {x["id"]: x for x in run_log.merge(self.events()[0])}
        self.assertEqual(v["run-alive"]["status"], "running")
        self.assertNotIn("worker_status", v["run-alive"])
        p.kill()
        p.wait(timeout=10)
        v = {x["id"]: x for x in run_log.merge(self.events()[0])}
        self.assertEqual(v["run-alive"]["status"], "crashed")

    def test_case5_dead_pid_is_crashed(self):
        p = subprocess.Popen(["true"])
        p.wait(timeout=10)
        ev = dict(run_log.event("run-dead", "start", "t5"),
                  pid=p.pid, session=None, attempt=1)
        self.assertTrue(run_log.append(str(self.state), ev))
        v = {x["id"]: x for x in run_log.merge(self.events()[0])}
        self.assertEqual(v["run-dead"]["status"], "crashed")


class Case6BrokenLinesAndEmptyLog(Base):

    def test_case6_broken_line_counted_and_skipped(self):
        """A broken line is counted and skipped, valid lines remain."""
        path = self.state / run_log.LOG_NAME
        good = json.dumps(run_log.event("id-1", "start", "t6"))
        path.write_text(good + "\n"          # valid
                       + "not json\n"        # broken → counted
                       + "[1, 2, 3]\n"      # valid JSON, but not an object → counted as broken
                       + "\n",               # empty → skipped, not counted
                       encoding="utf-8")
        events, corrupt = run_log.read_events(str(self.state))
        self.assertEqual(corrupt, 2)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["id"], "id-1")
        # CLI shows the count but does not abort
        r = self.orchestra("stats", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2 corrupt lines skipped", r.stdout)
        self.assertIn("id-1", r.stdout + json.dumps(self.stats_json()))

    def test_case6_empty_log_is_not_measurable(self):
        """Empty/missing log: no runs, all metrics not measurable/null."""
        # first without file, then with empty file — same picture both times
        for content in (None, ""):
            with self.subTest(content=content):
                path = self.state / run_log.LOG_NAME
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text("", encoding="utf-8")
                r = self.orchestra("stats", timeout=60)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("(no runs recorded)", r.stdout)
                # all four metric lines say "not measurable"
                self.assertEqual(sum("not measurable" in z for z in r.stdout.splitlines()), 4)
                data = self.stats_json()
                self.assertEqual(data["attempts"], [])
                self.assertEqual(data["corrupt_lines"], 0)
                metrics_data = data["metrics"]
                self.assertEqual(metrics_data["attempts"], 0)
                self.assertIsNone(metrics_data["first_try_accepted"]["value"])
                self.assertIsNone(metrics_data["lost_worker_time"]["value"])
                self.assertIsNone(metrics_data["master_tokens_per_task"]["value"])


class OldLog(Base):
    def test_log_from_before_the_switch_to_english_stays_readable(self):
        self.state.mkdir(exist_ok=True)
        # Machine values of the old log format (field names and the acceptance
        # value); they stay in German on purpose — OLD_VALUES maps them to English.
        old = [{"id": "a", "event": "start", "task": "t", "zeit_ms": 1, "rolle": "coder", "projekt": "p", "versuch": 1},
               {"id": "a", "event": "end", "task": "t", "zeit_ms": 2, "status": "BLOCKED", "grund": "komprimierungsgrenze",
                "dauer_s": 3.0, "komprimierungen": 4},
               {"id": "a", "event": "result", "task": "t", "zeit_ms": 3, "status": "BLOCKED", "abnahme": "keine"}]
        (self.state / "laeufe.jsonl").write_text("".join(json.dumps(e) + "\n" for e in old) + "broken\n")
        run_log.append(str(self.state), run_log.event("b", "start", "t2"))
        events, corrupt = run_log.read_events(str(self.state))
        self.assertEqual((len(events), corrupt), (4, 1))
        self.assertEqual((events[1]["reason"], events[1]["duration_s"], events[1]["compactions"]), ("compaction_limit", 3.0, 4))
        self.assertEqual((events[0]["role"], events[0]["project"], events[2]["acceptance"]), ("coder", "p", "none"))


class Case7FolderNotWritable(Base):

    def test_case7_log_folder_not_writable(self):
        """State folder without write permission: appending fails silently, the run behaves
        as usual (exit code and first report line)."""
        # slots/ must stay writable (acquire_slot creates slot files there);
        # only the state folder itself becomes unwritable.
        (self.state / "slots").mkdir()
        os.chmod(self.state, 0o555)
        env = self.env(FAKE_MODE="done")
        r = self.orchestra("run", "coder", "t7", "Brief t7", env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("ORCHESTRA_DONE t7"), r.stdout[:200])
        # nothing was logged: neither log nor lock file was created
        self.assertFalse((self.state / run_log.LOG_NAME).exists())
        self.assertFalse((self.state / run_log.LOCK_NAME).exists())
        # stats reads unchanged: 0 attempts, not measurable
        data = self.stats_json(env=env)
        self.assertEqual(data["attempts"], [])
        self.assertIsNone(data["metrics"]["first_try_accepted"]["value"])


class Case8Cleanup(Base):

    def test_case8_older_than_90_days_removed_younger_and_broken_remain_parallel_appender(self):
        """`clean_up`: entries older than 90 days removed, younger + broken lines remain;
        concurrently appending processes lose no line."""
        now = int(time.time() * 1000)
        old_ms = now - 91 * 86400 * 1000          # 91 days ago → must be removed
        path = self.state / run_log.LOG_NAME
        old = dict(run_log.event("old-id", "start", "t8"), time_ms=old_ms, worker_time=None)
        path.write_text(json.dumps(old) + "\n"
                       + "broken line\n"            # no date → always remains
                       + json.dumps(run_log.event("new-id", "start", "t8")) + "\n",
                       encoding="utf-8")

        # Parallel appender: 30 new events (all "now" → must never be lost)
        script_path = (f"import sys, time; sys.path.insert(0, {str(REPO / 'tools')!r});"
                  " import run_log\n"
                  f"for i in range(30):\n"
                  f"    assert run_log.append({str(self.state)!r},"
                  " run_log.event(f'app-{i}', 'start', 't8'))\n"
                  "    time.sleep(0.02)\n")
        p = subprocess.Popen([sys.executable, "-c", script_path],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self._started.append(p)
        removed_lines = 0
        while p.poll() is None:
            removed_lines += run_log.clean_up(str(self.state))
            time.sleep(0.02)
        stdout, stderr = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, stderr)
        removed_lines += run_log.clean_up(str(self.state))

        # Exactly the old entry is removed; all 30 appended + the young one are in
        self.assertEqual(removed_lines, 1)
        events, corrupt = run_log.read_events(str(self.state))
        ids = {ev.get("id") for ev in events}
        self.assertEqual(len(ids), 31)
        self.assertNotIn("old-id", ids)
        self.assertIn("new-id", ids)
        for i in range(30):
            self.assertIn(f"app-{i}", ids)
        self.assertEqual(corrupt, 1)                 # the broken line survived the cleanup


class Case9MasterToken(Base):

    SESSION_XYZ = "sess-xyz-123"

    def test_case9_master_token_across_project_folders(self):
        """Session log of another project folder is found; sum / completed
        briefs; two overlapping briefs do not double-count the tokens."""
        # Fake Claude log under a project folder unrelated to the task
        folder = self.home / ".claude" / "projects" / "ander-proj"
        folder.mkdir(parents=True)

        def line(mid, inp, cache_create, cache_read):
            return json.dumps({"type": "assistant",
                              "message": {"id": mid,
                                          "usage": {"input_tokens": inp,
                                                  "cache_creation_input_tokens": cache_create,
                                                  "cache_read_input_tokens": cache_read,
                                                  "output_tokens": 7}},
                              "timestamp": "2026-01-01T00:00:00Z"})
        lines = [line("m1", 100, 50, 1000),
                  line("m1", 100, 50, 1000),       # same message.id → counted only once
                  line("m2", 200, 0, 300),
                  json.dumps({"type": "user", "message": {"id": "m3",
                                                          "usage": {"input_tokens": 9999}}}),
                  "broken line\n"]
        (folder / f"{self.SESSION_XYZ}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        # total = (100+50) + 1000 (m1) + (200+0) + 300 (m2) = 1650; output not counted

        # Two temporally overlapping briefs with the same session
        env = self.env(FAKE_MODE="done", CLAUDE_CODE_SESSION_ID=self.SESSION_XYZ,
                       ORCHESTRA_MAX_WORKERS="2")
        p_a = subprocess.Popen([ORCHESTRA, "run", "coder", "t9a", "Brief t9a"],
                               cwd=self.project, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        p_b = subprocess.Popen([ORCHESTRA, "run", "coder", "t9b", "Brief t9b"],
                               cwd=self.project, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._started += [p_a, p_b]
        self.assertEqual(p_a.wait(timeout=120), 0)
        self.assertEqual(p_b.wait(timeout=120), 0)

        data = self.stats_json(session=self.SESSION_XYZ, env=env)
        # Both briefs belong to the session and are completed
        self.assertEqual({v["task"] for v in data["attempts"]}, {"t9a", "t9b"})
        mt = data["metrics"]["master_tokens_per_task"]
        self.assertIsNone(mt["reason"])
        self.assertEqual(mt["completed_tasks"], 2)
        self.assertEqual(mt["tokens_total"], 1650)   # not 2×1650 → no double counting
        self.assertEqual(mt["value"], 825.0)          # sum divided by completed briefs

        # Without --session: no master log → not measurable (null, not 0)
        data_without = self.stats_json(env=env)
        self.assertIsNone(data_without["metrics"]["master_tokens_per_task"]["value"])


class Case10QuoteFirstAttempt(Base):

    def test_case10_blocked_counts_in_denominator_done_without_acceptance_not_counted(self):
        """Quote "accepted at first attempt": BLOCKED in attempt 1 counts in the denominator,
        DONE without an acceptance command does not count."""
        # 1) BLOCKED in the first attempt → counts in the denominator, not in the numerator
        rb = self.orchestra("run", "coder", "t10a", "Brief t10a",
                            env=self.env(FAKE_MODE="blocked"), timeout=120)
        self.assertEqual(rb.returncode, 2, rb.stdout + rb.stderr)
        # 2) DONE without an acceptance command → counts neither in numerator nor denominator
        rd = self.orchestra("run", "coder", "t10b", "Brief t10b",
                            env=self.env(FAKE_MODE="done"), timeout=120)
        self.assertEqual(rd.returncode, 0, rd.stdout + rd.stderr)
        # 3) DONE with passed acceptance → counts in numerator and denominator
        rc = self.orchestra("run", "coder", "t10c", "Brief t10c",
                            "--check", "true", env=self.env(FAKE_MODE="done"), timeout=120)
        self.assertEqual(rc.returncode, 0, rc.stdout + rc.stderr)

        data = self.stats_json()
        q = data["metrics"]["first_try_accepted"]
        self.assertEqual(q["denominator"], 2)            # BLOCKED + DONE/ok — but not DONE with no acceptance
        self.assertEqual(q["numerator"], 1)           # only the DONE with ok
        self.assertAlmostEqual(q["value"], 0.5)
        rt = self.orchestra("stats", timeout=60)
        self.assertIn("Accepted at first attempt: 1 of 2 (50 %)", rt.stdout)


class Case11TaskFilter(Base):
    """`orchestra stats --task <name>`: exact name comparison after merging,
    AND with --session, no project filter; with --task never master_tokens_per_task."""

    SESSION_XYZ = "sess-task-filter"

    def write_attempt(self, task, session=None, attempt=1, status="DONE",
                          acceptance="ok", duration=5.0, project="proj-a", run_id=None):
        """Write a complete event set (start/end/result) directly into the log."""
        entry_id = run_id or f"run-{task}-{attempt}-{session or 'without'}"
        field_names = {"session": session, "attempt": attempt, "project": project}
        evs = [dict(run_log.event(entry_id, "start", task), **field_names),
               dict(run_log.event(entry_id, "end", task), **field_names,
                    status=status, duration_s=duration),
               dict(run_log.event(entry_id, "result", task), **field_names,
                    status=status, acceptance=acceptance)]
        for ev in evs:
            self.assertTrue(run_log.append(str(self.state), ev))

    def test_task_filter_exact_name_without_partial_matches(self):
        """`--task t1` shows only task t1, not t1-api; without a filter everything stays visible."""
        self.write_attempt("t1", session="s1")
        self.write_attempt("t1-api", session="s2")
        self.write_attempt("t2", session="s1")

        data = self.stats_json()  # without --task: unchanged, all three
        self.assertEqual({v["task"] for v in data["attempts"]}, {"t1", "t1-api", "t2"})

        for args, expected in [(["--task", "t1"], {"t1"}),
                               (["--task", "t1-api"], {"t1-api"}),
                               (["--task", "t2"], {"t2"})]:
            with self.subTest(args=args):
                r = self.orchestra("stats", *args, "--json", timeout=60)
                self.assertEqual(r.returncode, 0, r.stderr)
                payload = json.loads(r.stdout)  # stdout stays valid JSON
                self.assertEqual({v["task"] for v in payload["attempts"]}, expected)

        # Text output lists only the filtered task
        r = self.orchestra("stats", "--task", "t1", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("t1", r.stdout)
        self.assertNotIn("t1-api", r.stdout)

    def test_task_and_session_as_and_in_any_order(self):
        """--task and --session together: AND, identical in any order."""
        self.write_attempt("t1", session="s1")
        self.write_attempt("t1", session="s2")
        self.write_attempt("t2", session="s1")

        def filter_runs(*args):
            r = self.orchestra("stats", *args, "--json", timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)["attempts"]

        je = lambda v: [(x["task"], x.get("session")) for x in v]
        self.assertEqual(je(filter_runs("--task", "t1", "--session", "s1")), [("t1", "s1")])
        self.assertEqual(je(filter_runs("--session", "s1", "--task", "t1")), [("t1", "s1")])
        self.assertEqual(je(filter_runs("--task", "t1", "--session", "s2")), [("t1", "s2")])
        # no overlap → empty, but no error
        self.assertEqual(je(filter_runs("--task", "t2", "--session", "s2")), [])

    def test_task_filter_without_project_filter_shows_all_projects(self):
        """Same task name in several projects: all matches, no project filter."""
        self.write_attempt("tx", session="s1", project="proj-a", run_id="id-a")
        self.write_attempt("tx", session="s2", project="proj-b", run_id="id-b")

        payload = json.loads(self.orchestra("stats", "--task", "tx", "--json",
                                            timeout=60).stdout)
        self.assertEqual(len(payload["attempts"]), 2)
        self.assertEqual({v["project"] for v in payload["attempts"]}, {"proj-a", "proj-b"})

    def test_master_token_with_task_filter_not_measurable(self):
        """With --task, master_tokens_per_task is always null — also with --session and
        an existing Claude log (the session tokens cannot be assigned to a task)."""
        # Setup: a DONE/ok brief of the session, so the metric would be measurable without a filter
        self.write_attempt("t1", session=self.SESSION_XYZ)
        # Fake Claude log like in case 9
        folder = self.home / ".claude" / "projects" / "ander-proj"
        folder.mkdir(parents=True)
        line = json.dumps({"type": "assistant",
                            "message": {"id": "m1",
                                        "usage": {"input_tokens": 100,
                                                 "cache_creation_input_tokens": 50,
                                                 "cache_read_input_tokens": 1000,
                                                 "output_tokens": 7}},
                            "timestamp": "2026-01-01T00:00:00Z"})
        (folder / f"{self.SESSION_XYZ}.jsonl").write_text(line + "\n", encoding="utf-8")

        # Without --task: measurable (proof that the log is found)
        without = self.stats_json(session=self.SESSION_XYZ)
        mt = without["metrics"]["master_tokens_per_task"]
        self.assertIsNotNone(mt["value"])
        self.assertIsNone(mt["reason"])

        # With --task: never measurable, with a clear reason — in both filter orders
        for args in (["--task", "t1", "--session", self.SESSION_XYZ],
                     ["--session", self.SESSION_XYZ, "--task", "t1"],
                     ["--task", "t1"]):
            with self.subTest(args=args):
                payload = json.loads(self.orchestra("stats", *args, "--json",
                                                    timeout=60).stdout)
                mt = payload["metrics"]["master_tokens_per_task"]
                self.assertIsNone(mt["value"])
                self.assertIsNotNone(mt["reason"])
                self.assertIn("Task", mt["reason"])

    def test_no_match_empty_list_rates_not_measurable_exit_0(self):
        """--task without a match: empty list, rates not measurable (never 0 %), note on
        stderr with the task name, exit 0; JSON valid, note not on stdout."""
        self.write_attempt("t1", session="s1")

        # Text output: exit 0, note on stderr names the task, stdout without the filter term
        r = self.orchestra("stats", "--task", "t9", timeout=60)
        self.assertEqual(r.returncode, 0)
        self.assertIn("t9", r.stderr)
        self.assertNotIn("t9", r.stdout)

        # The session has runs, just none of this task
        r = self.orchestra("stats", "--session", "s1", "--task", "t9", timeout=60)
        self.assertIn("(no run of task t9 in session s1)", r.stderr)
        self.assertNotIn("(no runs of session", r.stderr)

        # JSON output stays valid JSON with empty list and not measurable rates
        rj = self.orchestra("stats", "--task", "t9", "--json", timeout=60)
        self.assertEqual(rj.returncode, 0)
        payload = json.loads(rj.stdout)
        metrics_data = payload["metrics"]
        self.assertEqual(payload["attempts"], [])
        self.assertEqual(metrics_data["attempts"], 0)
        self.assertIsNone(metrics_data["first_try_accepted"]["value"])
        self.assertEqual(metrics_data["first_try_accepted"]["denominator"], 0)
        self.assertIsNone(metrics_data["blocked_by_compaction_limit"]["value"])
        self.assertIsNone(metrics_data["lost_worker_time"]["value"])
        self.assertIsNone(metrics_data["master_tokens_per_task"]["value"])

    def test_task_without_value_exit_2_with_usage(self):
        """`--task` without a value: error message and usage on stderr, exit 2."""
        r = self.orchestra("stats", "--task", timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--task", r.stderr)
        self.assertIn("usage: orchestra stats [--session ID] [--task NAME] [--json]",
                      r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertNotIn("unknown option", r.stderr)
        # a following option is not a task name
        r = self.orchestra("stats", "--task", "--json", timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn("stats: --task expects a value", r.stderr)
        # unknown option now also shows the extended usage line
        r = self.orchestra("stats", "--wrong", timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--task NAME", r.stderr)


class CancelledNotCounted(unittest.TestCase):
    def test_intentional_aborts_count_in_no_rate(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
        import run_log
        good = {"id": "1", "task": "a", "attempt": 1, "status": "DONE", "result_status": "DONE", "acceptance": "ok", "duration_s": 5.0}
        route = {"id": "2", "task": "b", "attempt": 1, "status": "CANCELLED", "result_status": "CANCELLED", "acceptance": "none", "duration_s": 9.0}
        k = run_log.metrics([good, route])
        self.assertEqual(k["first_try_accepted"]["value"], 1.0)
        self.assertEqual(k["blocked_by_compaction_limit"]["denominator"], 1)
        self.assertEqual(k["lost_worker_time"]["value"], 0)
        self.assertIsNone(run_log.metrics([route])["lost_worker_time"]["value"])


if __name__ == "__main__":
    unittest.main(verbosity=2)