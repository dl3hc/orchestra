"""Dependencies (--after), cancellation (cancel), status and time limit of `orchestra run`.

The classes are independent and can be run at the same time, e.g. `python3 -m unittest tests.test_ablauf.Kette`."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ORCHESTRA = str(REPO / "bin" / "orchestra")
sys.path.insert(0, str(REPO / "tools"))
from task_control import belongs_to

# Behavior per task name: long* hangs, short* takes 3 s, crash* crashes, everything else is done at once.
OPENCODE = r'''#!/bin/bash
t=$(printf '%s\n' "$@" | grep task.md | head -1); t=$(basename "$(dirname "$t")")
case $t in long*) sleep 47;; short*) sleep 3;; crash*) echo "Error: Compaction summary reached the output token limit"; exit 1;; esac
date +%s.%N > "$t.txt"; echo "ORCHESTRA_DONE $t"
'''


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        opencode = self.t / "home" / ".local" / "bin" / "opencode"
        opencode.parent.mkdir(parents=True)
        opencode.write_text(OPENCODE)
        opencode.chmod(0o755)
        self.p = self.project("proj")
        self.env = dict(os.environ, HOME=str(self.t / "home"), ORCHESTRA_STATE_DIR=str(self.t / "state"),
                        ORCHESTRA_ENV="/dev/null", HERDR_ENV="0", ORCHESTRA_POLL="1", ORCHESTRA_MAX_WORKERS="1")

    def project(self, name):
        p = self.t / name
        p.mkdir()
        subprocess.run(["git", "init", "-q", str(p)], check=True)
        return p

    def run_(self, task, *args, cwd=None):
        p = subprocess.Popen([ORCHESTRA, "run", "coder", task, "x", *args], cwd=cwd or self.p, env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        return p

    def finish(self, p):
        return p.communicate(timeout=50)[0], p.returncode

    def cli(self, *args, cwd=None):
        r = subprocess.run([ORCHESTRA, *args], cwd=cwd or self.p, env=self.env, capture_output=True, text=True)
        return r.stdout + r.stderr, r.returncode

    def wait_for_status(self, task, text, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            line = next((z for z in self.cli("status")[0].splitlines() if z.split()[:1] == [task]), "")
            if text in line:
                return
            time.sleep(0.2)
        self.fail(f"{task}: {text!r} not reached, last {line!r}")


class Chain(Base):
    def test_successor_starts_only_after_acceptance(self):
        a = self.run_("short1", "--check", "sleep 2; date +%s.%N > ende1")
        self.wait_for_status("short1", "running")
        b = self.run_("ok", "--after", "short1")
        self.wait_for_status("ok", "for short1")
        self.assertEqual(self.finish(a)[1], 0)
        self.assertEqual(self.finish(b)[1], 0)
        self.assertGreater(float((self.p / "ok.txt").read_text()), float((self.p / "ende1").read_text()))

    def test_failed_predecessor_skips_the_whole_chain(self):
        self.assertEqual(self.finish(self.run_("crash", "--retries", "0"))[1], 1)
        text, rc = self.finish(self.run_("n1", "--after", "crash"))
        self.assertEqual((text.splitlines()[0], rc), ("ORCHESTRA_SKIPPED n1", 6))
        self.assertIn("crash ended with FAILED", text)
        self.assertEqual(self.finish(self.run_("n2", "--after", "n1"))[1], 6)
        self.assertFalse((self.p / "n1.txt").exists())

    def test_unknown_predecessor_and_self_reference(self):
        self.assertEqual(self.finish(self.run_("a", "--after", "missing"))[1], 2)
        self.assertEqual(self.finish(self.run_("b", "--after", "b"))[1], 2)


class Cancelled(Base):
    def test_running_worker(self):
        a = self.run_("long1")
        self.wait_for_status("long1", "running")
        b = self.run_("n", "--after", "long1")
        self.wait_for_status("n", "for long1")
        self.assertIn("already running", self.finish(self.run_("long1"))[0])
        time.sleep(1)
        self.assertEqual(self.cli("cancel", "long1")[1], 0)
        self.assertEqual(self.finish(a), ("ORCHESTRA_CANCELLED long1\n", 5))
        self.assertEqual(self.finish(b)[1], 6)
        time.sleep(0.5)
        rest = subprocess.run(["pgrep", "-f", str(self.t)], capture_output=True, text=True).stdout.split()
        self.assertEqual(rest, [], "Processes of the cancelled run are still alive")
        self.assertIn("CANCELLED", self.cli("stats")[0])
        text, rc = self.cli("cancel", "long1")
        self.assertEqual(rc, 1)
        self.assertIn("is not running", text)
        self.assertEqual(self.cli("cancel", "missing")[1], 1)

    def test_foreign_pid_not_recognized_as_own(self):
        self.assertFalse(belongs_to(os.getpid(), "run_worker.py", "t", str(self.p)))
        self.assertFalse(belongs_to(None, "run_worker.py", "t", str(self.p)))


class CancelledAcceptance(Base):
    def test_acceptance_ends_including_child_process(self):
        a = self.run_("ok", "--check", "sleep 53")
        self.wait_for_status("ok", "acceptance")
        self.assertEqual(self.cli("cancel", "ok")[1], 0)
        self.assertEqual(self.finish(a)[1], 5)
        time.sleep(0.3)
        self.assertNotEqual(subprocess.run(["pgrep", "-xf", "sleep 53"], capture_output=True).returncode, 0)


class Evidence(Base):
    def test_previous_log_remains_and_cause_in_the_run_log(self):
        self.finish(self.run_("crash", "--retries", "1"))   # crash, one restart
        d = self.p / ".orchestra" / "crash"
        self.assertIn("Compaction summary", (d / "log-previous.txt").read_text())
        self.assertEqual(self.cli("stats")[0].count("FAILED (summary_too_long)"), 2)


class ResultFile(Base):
    def test_missing_file_is_a_failed_acceptance(self):
        text, rc = self.finish(self.run_("ok", "--output", "my report.md", "--retries", "0"))
        self.assertEqual(rc, 3)
        self.assertIn("Result file missing or empty: " + str(self.p / "my report.md"), text)

    def test_existing_file_and_own_acceptance(self):
        self.assertEqual(self.finish(self.run_("ok", "--output", "ok.txt"))[1], 0)   # the fake opencode writes it
        self.assertEqual(self.finish(self.run_("ok", "--output", "ok.txt", "--check", "false", "--retries", "0"))[1], 3)


class Slot(Base):
    def test_waiting_for_slot_uses_no_time_limit_and_is_cancellable(self):
        other_dir = self.project("proj2")
        long = self.run_("long", cwd=other_dir)
        time.sleep(1)
        wait_proc = self.run_("ok", "--timeout", "4")
        self.wait_for_status("ok", "worker slot")
        time.sleep(5)
        self.assertIsNone(wait_proc.poll())
        route = self.run_("route")
        self.wait_for_status("route", "slot in the project")
        self.assertEqual(self.cli("cancel", "route")[1], 0)
        self.assertEqual(self.finish(route)[1], 5)
        self.assertEqual(self.cli("cancel", "long", cwd=other_dir)[1], 0)
        self.assertEqual(self.finish(long)[1], 5)
        self.assertEqual(self.finish(wait_proc)[1], 0)


class StatusWithoutRunJson(Base):
    """Runs without run.json: started directly with `orchestra worker` or from before its introduction."""

    def create(self, task, log=None, pid="999999999", handoff="in progress"):
        d = self.p / ".orchestra" / task
        d.mkdir(parents=True)
        (d / "handoff.md").write_text(f"# {task} — Status: {handoff}\n")
        if pid is not None:
            (d / "pid").write_text(pid + "\n")
        if log is not None:
            (d / "log.txt").write_text(log)

    def line(self, task):
        collected, code = self.cli("status")
        self.assertEqual(code, 0, collected)
        return next(z.split(None, 1)[1] for z in collected.splitlines() if z.split()[:1] == [task])

    def test_final_message_in_log_takes_precedence_over_handoff(self):
        self.create("boundary", "orchestra: 6 compactions\nORCHESTRA_BLOCKED boundary\n")
        self.create("good", "ORCHESTRA_DONE good\n")
        self.create("last-line", "ORCHESTRA_DONE last-line\nORCHESTRA_BLOCKED last-line\n")
        self.assertEqual(self.line("boundary"), "BLOCKED")
        self.assertEqual(self.line("good"), "DONE")
        self.assertEqual(self.line("last-line"), "BLOCKED")

    def test_dead_process_without_message_not_working(self):
        self.create("tot", "Error: crashed\n")
        self.create("ohnelog")
        self.create("fremd", "", pid=str(os.getpid()))   # the pid is meanwhile used by another process
        for task in ("tot", "ohnelog", "fremd"):
            self.assertEqual(self.line(task), "ended without a final message")

    def test_without_pid_handoff_stays(self):
        self.create("nurhandoff", pid=None, handoff="finished")
        self.assertEqual(self.line("nurhandoff"), "Status: finished")

    def test_directly_started_worker(self):
        collected, code = self.cli("worker", "coder", "direkt", "x")
        self.assertEqual(code, 0, collected)
        self.assertFalse((self.p / ".orchestra" / "direkt" / "run.json").exists())
        self.wait_for_status("direkt", "DONE")


class Help(Base):
    def test_help_is_success_unknown_command_not_success(self):
        for option in ("--help", "-h"):
            collected, code = self.cli(option)
            self.assertEqual(code, 0)
            self.assertIn("orchestra stats", collected)
        collected, code = self.cli("missing")
        self.assertEqual(code, 1)
        self.assertIn("orchestra stats", collected)


if __name__ == "__main__":
    unittest.main()
