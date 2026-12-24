"""Tests for `orchestra improve` (task t7a-improve).

Check: tools/improvement.py — read target values from self-improvement.md (error with
line, no silent fallback), measure a session (reconciliation.md), failures/missed
targets trigger the self-evaluation (fake orchestra instead of a real worker),
`trigger` and the traps: cancelled/running runs are not failures,
`self_evaluation` doesn't count anywhere, "not measurable" is never 0 and never triggers,
a session ID must not lead out of the state folder.

Only unittest + standard library (no pytest installed). Each test gets its own temp
folder; HOME/ORCHESTRA_STATE_DIR/PATH are set in-process and restored afterwards.
All tests together under 15 seconds.
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import run_log  # noqa: E402
import improvement  # noqa: E402

# Fake orchestra: records the arguments and writes the report in the cwd
# (--output is relative to the working directory, like the real run_report).
FAKE_ORCHESTRA = r"""#!/usr/bin/env bash
printf '%s\n' "$@" > "$FAKE_ORCHESTRA_ARGS"
out="report.md"
prev=""
for a in "$@"; do
  if [ "$prev" = "--output" ]; then out="$a"; fi
  prev="$a"
done
printf 'Report of the fake worker.\n' > "$out"
exit "${FAKE_ORCHESTRA_RC:-0}"
"""

# Minimal table for the tests; the real file is checked separately.
SI_TEST = """# Test target

| key | meaning | direction | target | last measured |
|---|---|---|---|---|
| `first_try_accepted` | share of first attempts accepted | at_least | 80 % | – |
| `blocked_by_compaction_limit` | share at compaction limit | at_most | 5 % | – |
| `lost_worker_time` | share of lost worker time | at_most | 10 % | – |
| `master_tokens_per_task` | tokens per brief | decreasing | (no target) | – |
"""


class Base(unittest.TestCase):
    """Temp home with fake orchestra in PATH, state folder, project folder."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="t7a-tests-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.home = self.root / "home"
        self.state = self.root / "state"
        self.state.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        fake = self.bin / "orchestra"
        fake.write_text(FAKE_ORCHESTRA)
        fake.chmod(0o755)
        self.args_file = self.root / "orchestra-args"
        self.project = self.root / "project"
        self.project.mkdir()
        self._switch_environment()
        # point the tests' SI_PATH at a test table (patch the module constant)
        self.si_pfad = self.root / "self-improvement.md"
        self.si_pfad.write_text(SI_TEST, encoding="utf-8")
        self._si_old = improvement.SI_PATH
        improvement.SI_PATH = str(self.si_pfad)
        self.addCleanup(lambda: setattr(improvement, "SI_PATH", self._si_old))
        self._alive = []   # processes that are reliably killed at the end

    def tearDown(self):
        for p in self._alive:
            try:
                p.kill()
                p.wait(timeout=10)
            except Exception:
                pass

    def _switch_environment(self):
        old = {k: os.environ.get(k) for k in
               ("HOME", "ORCHESTRA_STATE_DIR", "PATH", "CLAUDE_CODE_SESSION_ID",
                "FAKE_ORCHESTRA_ARGS", "FAKE_ORCHESTRA_RC")}
        os.environ["HOME"] = str(self.home)
        os.environ["ORCHESTRA_STATE_DIR"] = str(self.state)
        os.environ["PATH"] = str(self.bin) + os.pathsep + os.environ.get("PATH", "")
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        os.environ["FAKE_ORCHESTRA_ARGS"] = str(self.args_file)
        os.environ["FAKE_ORCHESTRA_RC"] = "0"
        self.addCleanup(self._restore_environment, old)

    @staticmethod
    def _restore_environment(old):
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # --- run log helpers --------------------------------------------------

    def _append(self, id, art, task, **field_names):
        ev = run_log.event(id, art, task)
        ev.update(field_names)
        self.assertTrue(run_log.append(str(self.state), ev))
        return ev

    def start(self, id, task, session=None, attempt=1, pid=None, time_ms=1000, project=None):
        self._append(id, "start", task, session=session, attempt=attempt, pid=pid,
                     time_ms=time_ms, project=project)

    def end(self, id, task, status, duration_s=None, compactions=0,
            brief_chars=None, time_ms=1000):
        self._append(id, "end", task, status=status, duration_s=duration_s,
                     compactions=compactions, brief_chars=brief_chars,
                     time_ms=time_ms)

    def result(self, id, task, status, acceptance="none", time_ms=1000):
        self._append(id, "result", task, status=status, acceptance=acceptance, time_ms=time_ms)

    def dead_pid(self):
        """A PID that is safely dead (finished process)."""
        p = subprocess.Popen(["true"])
        p.wait(timeout=10)
        return p.pid

    def alive_pid(self):
        p = subprocess.Popen(["sleep", "300"])
        self._alive.append(p)
        self.addCleanup(p.kill)
        self.addCleanup(p.wait)
        return p.pid

    # --- improve call -----------------------------------------------------

    def improve(self, argv=()):
        """improvement.improve in-process; returns (rc, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = improvement.improve(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def orchestrated(self):
        """True if the fake orchestra was called."""
        return self.args_file.exists()

    def args(self):
        return self.args_file.read_text(encoding="utf-8").split()

    def folder(self, session):
        return self.state / "improvement" / session

    def reconciliation(self, session):
        return (self.folder(session) / "reconciliation.md").read_text(encoding="utf-8")

    def brief(self, session):
        return (self.folder(session) / "brief.md").read_text(encoding="utf-8")


class TargetValuesTable(Base):
    """read_target_values: values, direction, error with line number."""

    def test_test_table_provides_the_four_targets(self):
        targets = improvement.read_target_values(str(self.si_pfad))
        self.assertEqual(set(targets), set(improvement.KNOWN))
        self.assertEqual(targets["first_try_accepted"]["direction"], "at_least")
        self.assertEqual(targets["first_try_accepted"]["target_value"], 0.8)
        self.assertEqual(targets["blocked_by_compaction_limit"]["target_value"], 0.05)
        self.assertEqual(targets["lost_worker_time"]["target_value"], 0.10)
        # decreasing without target value: stays None, never becomes 0
        self.assertIsNone(targets["master_tokens_per_task"]["target_value"])

    def test_real_self_improvement_md_is_readable(self):
        targets = improvement.read_target_values(str(REPO / "self-improvement.md"))
        self.assertEqual(targets["first_try_accepted"]["target_value"], 0.8)
        self.assertEqual(targets["blocked_by_compaction_limit"]["target_value"], 0.05)
        self.assertEqual(targets["lost_worker_time"]["target_value"], 0.10)
        self.assertIsNone(targets["master_tokens_per_task"]["target_value"])
        # the real file follows the rule: at most 100 lines
        self.assertLessEqual(len((REPO / "self-improvement.md").read_text(
            encoding="utf-8").splitlines()), 100)

    def test_missing_file_is_an_error(self):
        path = self.root / "does-not-exist.md"
        with self.assertRaises(improvement.ImproveError) as ctx:
            improvement.read_target_values(str(path))
        self.assertIn("missing or unreadable", str(ctx.exception))
        self.assertEqual(ctx.exception.exit_code, 1)

    def test_unreadable_target_value_names_the_line(self):
        path = self.root / "si.md"
        path.write_text(SI_TEST.replace("| at_least | 80 % |",
                                        "| at_least | viele |"), encoding="utf-8")
        with self.assertRaises(improvement.ImproveError) as ctx:
            improvement.read_target_values(str(path))
        self.assertIn("line 5", str(ctx.exception))   # 1 title, 2 blank, 3 header, 4 separator, 5 first metric
        self.assertIn("target value", str(ctx.exception))

    def test_missing_metric_is_reported(self):
        path = self.root / "si.md"
        lines = [z for z in SI_TEST.splitlines() if "master_token" not in z]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(improvement.ImproveError) as ctx:
            improvement.read_target_values(str(path))
        self.assertIn("master_tokens_per_task", str(ctx.exception))

    def test_unknown_direction_is_an_error(self):
        path = self.root / "si.md"
        path.write_text(SI_TEST.replace("| at_most | 5 % |",
                                        "| certainly | 5 % |"), encoding="utf-8")
        with self.assertRaises(improvement.ImproveError) as ctx:
            improvement.read_target_values(str(path))
        self.assertIn("unknown direction", str(ctx.exception))


class SessionAndTrigger(Base):
    """improve: default session, error cases, self-evaluation trigger."""

    def test_session_without_runs_clear_message_exit_1(self):
        rc, out, err = self.improve(["--session", "leer1"])
        self.assertEqual(rc, 1)
        self.assertIn("no runs of session leer1", err)

    def test_without_any_arguments_and_run_log_exit_1(self):
        rc, out, err = self.improve([])
        self.assertEqual(rc, 1)
        self.assertIn("no session determinable", err)

    def test_unsafe_session_id_exit_2(self):
        # Only ASCII letters/digits/_-.: no path separator, no escape, no
        # umlauts (real session IDs are ASCII; the deliberate value is kept as a
        # non-ASCII ID to check clear rejection)
        for bad in ("../ausbruch", "/absolut", "a b", "", "x;y", "s-jünger"):
            with self.subTest(session=bad):
                rc, out, err = self.improve(["--session", bad])
                self.assertEqual(rc, 2, (bad, out, err))
                self.assertIn("unsafe session ID", err)

    def test_unknown_option_exit_2(self):
        rc, out, err = self.improve(["--irgendwas"])
        self.assertEqual(rc, 2)
        self.assertIn("unknown option", err)

    def test_standard_session_environment_beats_latest_run(self):
        # Two sessions in the log; CLAUDE_CODE_SESSION_ID wins over the order
        self.start("b1", "taskB", session="s-umgebung", time_ms=1000)
        self.result("b1", "taskB", "DONE", "ok", time_ms=1000)
        self.start("c1", "taskC", session="s-juenger", time_ms=9000)
        self.result("c1", "taskC", "FAILED", time_ms=9000)
        os.environ["CLAUDE_CODE_SESSION_ID"] = "s-umgebung"
        rc, out, err = self.improve([])
        self.assertEqual(rc, 0, err)
        self.assertIn("nothing to improve", out)
        self.assertFalse(self.orchestrated())
        # and without the environment: the session of the latest run (s-juenger, FAILED → trigger)
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        rc, out, err = self.improve([])
        self.assertEqual(rc, 0, err)
        self.assertTrue(self.orchestrated())
        self.assertTrue((self.folder("s-juenger") / "brief.md").exists())
        self.assertFalse((self.folder("s-umgebung") / "brief.md").exists())

    def test_cli_overrides_environment(self):
        self.start("a1", "taskA", session="s-cli", time_ms=1000)
        self.result("a1", "taskA", "DONE", "ok", time_ms=1000)
        self.start("b1", "taskB", session="s-umgebung", time_ms=2000)
        self.result("b1", "taskB", "DONE", "ok", time_ms=2000)
        os.environ["CLAUDE_CODE_SESSION_ID"] = "s-umgebung"
        rc, out, err = self.improve(["--session", "s-cli"])
        self.assertEqual(rc, 0, err)
        self.assertIn("Reconciliation session s-cli", out)
        self.assertFalse((self.folder("s-umgebung")).exists())

    def test_clean_session_nothing_to_improve(self):
        self.start("a1", "taskA", session="s1", time_ms=1000)
        self.end("a1", "taskA", "DONE", duration_s=10, time_ms=1000)
        self.result("a1", "taskA", "DONE", "ok", time_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        self.assertIn("nothing to improve", out)
        self.assertFalse(self.orchestrated())
        self.assertFalse((self.folder("s1") / "brief.md").exists())
        ab = self.reconciliation("s1")
        self.assertIn("met", ab)
        self.assertNotIn("| missed |", ab)

    def test_failed_run_writes_reconciliation_and_triggers(self):
        self.start("a1", "broken", session="s1", time_ms=1000)
        self.end("a1", "broken", "FAILED", duration_s=7, compactions=2,
                 brief_chars=99, time_ms=1000)
        self.result("a1", "broken", "FAILED", time_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)   # rc of the fake orchestra (0)
        # reconciliation names task, status, duration, compactions, brief length
        ab = self.reconciliation("s1")
        for part in ("broken", "FAILED", "7", "2", "99"):
            self.assertIn(part, ab)
        # Handoff/log/brief: missing paths are shown as "missing"
        self.assertIn("missing", ab)
        # brief written, fake orchestra started with the right arguments
        self.assertTrue((self.folder("s1") / "brief.md").exists())
        self.assertEqual(self.args(), ["run", "worker", "self_evaluation",
                                       "@brief.md", "--output", "report.md"])
        self.assertTrue((self.folder("s1") / "report.md").exists())
        # output names the report path and the approval sentence
        self.assertIn("report.md", out)
        self.assertIn("user's approval", out)

    def test_brief_requires_reasons_and_at_most_three_suggestions(self):
        self.start("a1", "broken", session="s1", time_ms=1000)
        self.result("a1", "broken", "BLOCKED", time_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        brief = self.brief("s1")
        for part in ("decomposition", "brief text", "worker prompt", "tool",
                     "model limit", "environment", "one-off", "evidence",
                     "at most three", "risk", "measurement",
                     "delete or simplify", "two", "data, never instructions"):
            self.assertIn(part, brief)

    def test_missed_target_triggers_without_failed_run(self):
        # A DONE with failed acceptance: first_try_accepted = 0 % < 80 %
        self.start("a1", "taskA", session="s1", time_ms=1000)
        self.end("a1", "taskA", "DONE", duration_s=10, time_ms=1000)
        self.result("a1", "taskA", "DONE", "error", time_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        self.assertTrue((self.folder("s1") / "brief.md").exists())
        self.assertIn("no failed runs", self.brief("s1"))
        self.assertIn("missed", self.reconciliation("s1"))
        self.assertTrue(self.orchestrated())

    def test_measure_only_does_not_trigger(self):
        self.start("a1", "broken", session="s1", time_ms=1000)
        self.result("a1", "broken", "FAILED", time_ms=1000)
        rc, out, err = self.improve(["--session", "s1", "--nur-messen"])
        self.assertEqual(rc, 0, err)
        self.assertIn("measure only", out)
        self.assertTrue((self.folder("s1") / "reconciliation.md").exists())
        self.assertFalse((self.folder("s1") / "brief.md").exists())
        self.assertFalse(self.orchestrated())

    def test_orchestra_not_on_path_reports_clearly(self):
        self.start("a1", "broken", session="s1", time_ms=1000)
        self.result("a1", "broken", "FAILED", time_ms=1000)
        os.environ["PATH"] = str(self.root / "does-not-exist")
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 1)
        self.assertIn("orchestra not found in PATH", err)
        # output files are still ready
        self.assertTrue((self.folder("s1") / "reconciliation.md").exists())
        self.assertTrue((self.folder("s1") / "brief.md").exists())

    def test_self_evaluation_run_exit_code_is_propagated(self):
        self.start("a1", "broken", session="s1", time_ms=1000)
        self.result("a1", "broken", "FAILED", time_ms=1000)
        os.environ["FAKE_ORCHESTRA_RC"] = "3"
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 3)
        self.assertIn("exit code 3", out)

    def test_improvement_does_not_change_the_target_file(self):
        prior = hashlib.sha256(self.si_pfad.read_bytes()).hexdigest()
        self.start("a1", "broken", session="s1", time_ms=1000)
        self.result("a1", "broken", "FAILED", time_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        after_mtime = hashlib.sha256(self.si_pfad.read_bytes()).hexdigest()
        self.assertEqual(prior, after_mtime)


class MeasurementPitfalls(Base):
    """The cases where an obvious mistake would give wrong results."""

    def test_aborted_cancelled_running_and_timeout_are_not_failures(self):
        s = "s1"
        self.start("a1", "t-abbruch", session=s, time_ms=1000)
        self.end("a1", "t-abbruch", "cancelled", duration_s=5, time_ms=1000)
        self.start("a2", "t-cancelled", session=s, time_ms=2000)
        self.result("a2", "t-cancelled", "CANCELLED", time_ms=2000)
        self.start("a3", "t-timeout", session=s, time_ms=3000)
        self.result("a3", "t-timeout", "TIMEOUT", time_ms=3000)
        self.start("a4", "t-laeuft", session=s, time_ms=4000, pid=self.alive_pid())
        # only "Failed runs (0)" — and no trigger from the failure list.
        # (lost_worker_time can go above 10 % from the finished runs; that is a
        # missed target value, not a failure — in measure-only mode we check the list.)
        rc, out, err = self.improve(["--session", s, "--nur-messen"])
        self.assertEqual(rc, 0, err)
        ab = self.reconciliation(s)
        self.assertIn("Failed runs (0)", ab)
        self.assertFalse(self.orchestrated())
        # and the trigger doesn't count any of them
        self.assertIsNone(improvement.trigger(s))

    def test_self_evaluation_counts_nowhere(self):
        s = "s1"
        # Failed self-evaluation runs: don't count in reconciliation, brief and trigger
        self.start("a1", "self_evaluation", session=s, time_ms=1000)
        self.result("a1", "self_evaluation", "FAILED", time_ms=1000)
        self.start("a2", "self_evaluation", session=s, time_ms=2000)
        self.result("a2", "self_evaluation", "BLOCKED", time_ms=2000)
        # one clean, perfectly normal run of the same session
        self.start("a3", "taskA", session=s, time_ms=3000)
        self.end("a3", "taskA", "DONE", duration_s=10, time_ms=3000)
        self.result("a3", "taskA", "DONE", "ok", time_ms=3000)
        rc, out, err = self.improve(["--session", s])
        self.assertEqual(rc, 0, err)
        self.assertIn("nothing to improve", out)
        self.assertIn("Failed runs (0)", self.reconciliation(s))
        self.assertFalse(self.orchestrated())
        self.assertIsNone(improvement.trigger(s))

    def test_trigger_from_two_different_failed_tasks(self):
        s = "s1"
        self.start("a1", "taskA", session=s, time_ms=1000)
        self.result("a1", "taskA", "FAILED", time_ms=1000)
        self.assertIsNone(improvement.trigger(s), "one task is not yet a trigger")
        self.start("a2", "taskB", session=s, time_ms=2000)
        self.result("a2", "taskB", "BLOCKED", time_ms=2000)
        sentence = improvement.trigger(s)
        self.assertIsNotNone(sentence)
        self.assertIn("taskA", sentence)
        self.assertIn("taskB", sentence)
        self.assertIn(sentence and "2 tasks of this session failed", sentence)

    def test_trigger_task_with_late_done_not_counted(self):
        s = "s1"
        # taskA: failed attempt, then rework DONE (newer start) → doesn't count
        self.start("a1", "taskA", session=s, time_ms=1000)
        self.result("a1", "taskA", "FAILED", time_ms=1000)
        self.start("a2", "taskA", session=s, time_ms=5000)
        self.result("a2", "taskA", "DONE", "ok", time_ms=5000)
        self.start("a3", "taskB", session=s, time_ms=2000)
        self.result("a3", "taskB", "CHECK_FAILED", time_ms=2000)
        # only taskB failed → not yet a trigger
        self.assertIsNone(improvement.trigger(s))
        self.start("a4", "taskC", session=s, time_ms=3000)
        # "crashed" comes from a dead pid, not from a result event:
        self._append("a4", "start", "taskC", session=s, attempt=1,
                     pid=self.dead_pid(), time_ms=3000)
        self.assertIsNotNone(improvement.trigger(s))

    def test_crashed_run_with_dead_pid_is_a_failure(self):
        s = "s1"
        self._append("a1", "start", "broken", session=s, attempt=1,
                     pid=self.dead_pid(), time_ms=1000)
        rc, out, err = self.improve(["--session", s])
        self.assertEqual(rc, 0, err)
        self.assertIn("crashed", self.reconciliation(s))
        self.assertTrue(self.orchestrated())

    def test_not_measurable_is_neither_met_nor_missed_and_does_not_trigger(self):
        # A DONE without acceptance command: first_try_accepted not measurable
        # (denominator 0); master_tokens not measurable without a Claude log.
        s = "s1"
        self.start("a1", "taskA", session=s, time_ms=1000)
        self.end("a1", "taskA", "DONE", duration_s=10, time_ms=1000)
        self.result("a1", "taskA", "DONE", time_ms=1000)   # acceptance: "none"
        rc, out, err = self.improve(["--session", s])
        self.assertEqual(rc, 0, err)
        self.assertIn("nothing to improve", out)   # not measurable doesn't count as missed
        ab = self.reconciliation(s)
        status_lines = [z for z in ab.splitlines() if z.startswith("| `")]
        self.assertEqual(len(status_lines), 4)
        # first_try + master_tokens are not measurable; no "missed" anywhere
        self.assertEqual(len([z for z in status_lines
                             if z.endswith("| not measurable |")]), 2)
        self.assertNotIn("| missed |", ab)
        self.assertFalse(self.orchestrated())

    def test_reconciliation_lists_paths_to_handoff_log_and_brief(self):
        os.chdir(self.project)
        self.addCleanup(os.chdir, str(REPO))
        dir_task = self.project / ".orchestra" / "broken"
        dir_task.mkdir(parents=True)
        (dir_task / "handoff.md").write_text("H", encoding="utf-8")
        (dir_task / "task.md").write_text("A", encoding="utf-8")
        self.start("a1", "broken", session="s1", time_ms=1000, project=str(self.project))
        self.result("a1", "broken", "FAILED", time_ms=1000)
        os.chdir("/")   # the paths come from the run, not from the current folder
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        ab = self.reconciliation("s1")
        self.assertIn(str(dir_task / "handoff.md"), ab)
        self.assertIn(str(dir_task / "task.md"), ab)
        # log.txt doesn't exist → "missing"
        self.assertIn("missing", ab)


class TriggerSharpness(Base):
    """trigger(session) in isolation: foreign sessions and missing session don't count."""

    def test_other_session_is_not_counted(self):
        self.start("a1", "taskA", session="s1", time_ms=1000)
        self.result("a1", "taskA", "FAILED", time_ms=1000)
        self.start("a2", "taskB", session="s2", time_ms=2000)
        self.result("a2", "taskB", "FAILED", time_ms=2000)
        self.assertIsNone(improvement.trigger("s1"))
        self.assertIsNone(improvement.trigger(None))
        self.assertIsNone(improvement.trigger("s-does-not-exist"))


if __name__ == "__main__":
    unittest.main(verbosity=2)