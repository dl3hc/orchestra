"""Tests für das Laufprotokoll (Task t1b-tests).

Prüfen: tools/run_log.py (Anhängen, Zusammenführen zu Versuchen, Kennzahlen,
90-Tage-Cleanup) und die Anbindung (`orchestra run`/`orchestra worker`/`orchestra stats`).
Getestet wird das echte bin/orchestra per subprocess; `opencode` ist eine Attrappe in
$HOME/.local/bin (Muster: tests/test_orchestra_run.py). Nur unittest + Standardbibliothek,
kein pytest. Jeder Test bekommt eigenen Temp-Ordner mit HOME, ORCHESTRA_STATE_DIR,
ORCHESTRA_ENV=/dev/null-artigem Pfad, HERDR_ENV=0 und ORCHESTRA_POLL=1.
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
import run_log  # noqa: E402  (In-Process-Tests für reine Funktionen)

# Attrappe für opencode: Verhalten per FAKE_MODE, Task-Name via --title-Argument.
FAKE_OPENCODE = r"""#!/usr/bin/env bash
task=""; prev=""
for a in "$@"; do if [ "$prev" = --title ]; then task="$a"; fi; prev="$a"; done
n=$(cat "$FAKE_CALLS" 2>/dev/null || echo 0); n=$((n+1)); echo "$n" > "$FAKE_CALLS"
case "${FAKE_MODE:-done}" in
  done)  echo "ORCHESTRA_DONE $task"; exit 0 ;;
  crash) exit 3 ;;
  blocked) echo "ORCHESTRA_BLOCKED $task"; exit 0 ;;
  checkfail-once)
    # Abnahme schlägt nur beim ersten Worker-Aufruf fehl
    if [ "$n" = 1 ]; then touch "$CHECK_FAIL_FILE"; else rm -f "$CHECK_FAIL_FILE"; fi
    echo "ORCHESTRA_DONE $task"; exit 0 ;;
  hang)
    # hängt, bis die Aufsicht es beendet (SIGTERM-Test); kein verwaister sleep: exec
    exec sleep 300 ;;
  *) echo "unbekanntes FAKE_MODE" >&2; exit 2 ;;
esac
"""


class Base(unittest.TestCase):
    """GemeinsameFixture: Temp-HOME mit Attrappe, State-Ordner, Git-Repo als Projekt."""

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
        self._started = []   # Popen-Objekte, die am Ende sichert getötet werden

    def tearDown(self):
        # Alle gestarteten Aufsichtsprozesse beendet machen (pid-Dateien), dann aufräumen.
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
        # State-Ordner ggf. zurück machbar machen (Fall 7 chmod-tet ihn)
        for path in (self.state, self.state / "slots"):
            try:
                os.chmod(path, 0o755)
            except OSError:
                pass

    def env(self, **overrides) -> dict:
        """Umgebung wie im Betrieb: HOME zeigt ins Temp, kein Herdr, Attrappe im PATH."""
        e = {k: v for k, v in os.environ.items() if k != "HERDR_ENV"}
        e.update({
            "HOME": str(self.home),
            "ORCHESTRA_STATE_DIR": str(self.state),
            "ORCHESTRA_ENV": str(self.root / "gibt-es-nicht.env"),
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
        """Auf die pid-Datei eines Arbeiters warten; Rückgabe: pid."""
        ende = time.monotonic() + timeout
        path = self.project / ".orchestra" / task / "pid"
        while time.monotonic() < ende:
            try:
                return int(path.read_text().strip())
            except (OSError, ValueError):
                time.sleep(0.05)
        self.fail(f"keine pid-Datei für {task} nach {timeout} s")

    def events(self):
        """(Ereignisse, korrupte Zeilen) aus dem echten Protokoll (In-Process)."""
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
        """Zwei Versuche: erst DONE mit fehlgeschlagener Abnahme, dann DONE/ok."""
        env = self.env(FAKE_MODE="checkfail-once")
        r = self.orchestra("run", "coder", "t1", "Auftrag t1",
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
        # je genau ein start/end/result pro Versuch
        for v in attempts_by.values():
            self.assertTrue(v.get("hat_end") and v.get("hat_result"))
        self.assertEqual(self.event_count("result"), 2)

    def test_case2_run_with_crash_and_one_retry(self):
        """Zwei Versuche FAILED (crash + --retries 1), je genau einmal aufgeführt."""
        env = self.env(FAKE_MODE="crash")
        r = self.orchestra("run", "coder", "t2", "Auftrag t2",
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
        # je genau einmal: pro Versuch genau ein start, end und result
        self.assertEqual(self.event_count("start"), 2)
        self.assertEqual(self.event_count("end"), 2)
        self.assertEqual(self.event_count("result"), 2)

    def event_count(self, art):
        return sum(1 for ev in self.events()[0] if ev.get("event") == art)


class Case3WorkerDirect(Base):

    def test_case3_worker_direct(self):
        """`orchestra worker` ohne Bericht: Status DONE, Abnahme none, nicht als verloren."""
        env = self.env(FAKE_MODE="done")
        r = self.orchestra("worker", "coder", "t3", "Auftrag t3", env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        attempts = self.attempts()
        self.assertEqual(len(attempts), 1)
        v = attempts[0]
        self.assertEqual(v["worker_status"], "DONE")
        self.assertIsNone(v.get("result_status"))      # kein `result`-Ereignis (kein run_report)
        self.assertNotIn("acceptance", v)
        self.assertEqual(v["attempt"], 1)

        # Kennzahlen: DONE → zählt nicht als verlorene Worker-Zeit; Abnahme „keine“.
        data = self.stats_json()
        lost_worker_time_metric = data["metrics"]["lost_worker_time"]
        self.assertEqual(lost_worker_time_metric["runs"], 0)
        self.assertEqual(lost_worker_time_metric["value"], 0)
        r_text = self.orchestra("stats", env=env, timeout=60)
        self.assertEqual(r_text.returncode, 0, r_text.stderr)
        self.assertIn("Abnahme none", r_text.stdout)
        self.assertIn("0 Läufe ohne DONE", r_text.stdout)


class Case4Sigterm(Base):

    def wait_for_termination(self, pid, timeout=30):
        ende = time.monotonic() + timeout
        while time.monotonic() < ende:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            time.sleep(0.05)
        return False

    def test_case4a_sigterm_during_run(self):
        """SIGTERM an den Aufsicht while er opencode beaufsichtigt: genau ein Versuch, abgebrochen."""
        env = self.env(FAKE_MODE="hang")
        p = subprocess.Popen([ORCHESTRA, "worker", "coder", "t4a", "Auftrag t4a"],
                             cwd=self.project, env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._started.append(p)
        pid = self.wait_for_pid_file("t4a")
        time.sleep(1.0)   # Signal-Handler in run_worker ist registriert (pid-Datei vorher!)
        os.kill(pid, signal.SIGTERM)
        self.assertTrue(self.wait_for_termination(pid), "run_worker lief nach SIGTERM weiter")
        p.wait(timeout=30)

        attempts = self.attempts()
        self.assertEqual(len(attempts), 1)
        v = attempts[0]
        self.assertEqual(v["worker_status"], "cancelled")
        self.assertEqual(v["attempt"], 1)
        self.assertEqual(self.event_count_attempt(v["id"], "end"), 1)

    def test_case4b_sigterm_while_waiting_for_slot(self):
        """SIGTERM an einen Worker, der auf einen freien Platz wartet: abgebrochen, ein Versuch."""
        env = self.env(FAKE_MODE="hang")
        p_a = subprocess.Popen([ORCHESTRA, "worker", "coder", "t4a", "Auftrag a"],
                               cwd=self.project, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._started.append(p_a)
        pid_a = self.wait_for_pid_file("t4a")
        # A hat den einzigen Slot belegt, bevor B startet: auf die Slot-Datei warten.
        slot = self.state / "slots" / "slot-1"
        ende = time.monotonic() + 30
        while time.monotonic() < ende and not slot.exists():
            time.sleep(0.05)
        self.assertTrue(slot.exists(), "A hat keinen Slot belegt")
        time.sleep(0.5)

        p_b = subprocess.Popen([ORCHESTRA, "worker", "coder", "t4b", "Auftrag b"],
                               cwd=self.project, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._started.append(p_b)
        pid_b = self.wait_for_pid_file("t4b")
        time.sleep(1.0)   # B wartet jetzt auf den Slot von A
        os.kill(pid_b, signal.SIGTERM)
        self.assertTrue(self.wait_for_termination(pid_b), "B lief nach SIGTERM weiter")
        p_b.wait(timeout=30)

        attempts_b = [v for v in self.attempts() if v.get("task") == "t4b"]
        self.assertEqual(len(attempts_b), 1)
        self.assertEqual(attempts_b[0]["worker_status"], "cancelled")
        self.assertEqual(attempts_b[0]["attempt"], 1)

        # A läuft noch (hält den Slot) und wird ebenfalls beendet: auch das ist ein abgebrochener Versuch.
        os.kill(pid_a, signal.SIGTERM)
        self.assertTrue(self.wait_for_termination(pid_a), "A lief nach SIGTERM weiter")
        p_a.wait(timeout=30)
        attempts_a = [v for v in self.attempts() if v.get("task") == "t4a"]
        self.assertEqual(len(attempts_a), 1)
        self.assertEqual(attempts_a[0]["worker_status"], "cancelled")

    def event_count_attempt(self, run_id, art):
        return sum(1 for ev in self.events()[0]
                   if ev.get("id") == run_id and ev.get("event") == art)


class Case5StartWithoutEnd(Base):
    """`start`-Ereignis ohne `end`: Status folgt dem Lebenszeichen der pid."""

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
        """Eine kaputte Zeile wird gezählt und übersprungen, gültige Zeilen bleiben."""
        path = self.state / run_log.LOG_NAME
        good = json.dumps(run_log.event("id-1", "start", "t6"))
        path.write_text(good + "\n"          # gültig
                       + "kein json\n"       # kaputt → zählt
                       + "[1, 2, 3]\n"      # gültiges JSON, aber kein Objekt → zählt als kaputt
                       + "\n",               # leer → wird übersprungen, nicht gezählt
                       encoding="utf-8")
        events, corrupt = run_log.read_events(str(self.state))
        self.assertEqual(corrupt, 2)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["id"], "id-1")
        # CLI zeigt die Zählung, bricht aber nicht ab
        r = self.orchestra("stats", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2 beschädigte Zeilen übersprungen", r.stdout)
        self.assertIn("id-1", r.stdout + json.dumps(self.stats_json()))

    def test_case6_empty_log_is_not_measurable(self):
        """Leeres/fehlendes Protokoll: keine Läufe, alle Kennzahlen nicht messbar/null."""
        # erst ohne Datei, dann mit leerer Datei — beide Male dasselbe Bild
        for content in (None, ""):
            with self.subTest(content=content):
                path = self.state / run_log.LOG_NAME
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text("", encoding="utf-8")
                r = self.orchestra("stats", timeout=60)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("(keine Läufe aufgezeichnet)", r.stdout)
                # alle vier Kennzahlenzeilen sagen „nicht messbar“
                self.assertEqual(sum("nicht messbar" in z for z in r.stdout.splitlines()), 4)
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
        """State-Ordner ohne Schreibrecht: Anhängen scheitert still, der Lauf verhält sich
        wie sonst (Exit-Code und erste Berichtszeile)."""
        # slots/ muss beschreibbar bleiben (acquire_slot legt dort Slot-Dateien an);
        # nur der State-Ordner selbst wird unbeschreibbar.
        (self.state / "slots").mkdir()
        os.chmod(self.state, 0o555)
        env = self.env(FAKE_MODE="done")
        r = self.orchestra("run", "coder", "t7", "Auftrag t7", env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("ORCHESTRA_DONE t7"), r.stdout[:200])
        # nichts wurde protokolliert: Weder Protokoll- noch Lock-Datei entstanden
        self.assertFalse((self.state / run_log.LOG_NAME).exists())
        self.assertFalse((self.state / run_log.LOCK_NAME).exists())
        # stats liest unverändert: 0 Versuche, nicht messbar
        data = self.stats_json(env=env)
        self.assertEqual(data["attempts"], [])
        self.assertIsNone(data["metrics"]["first_try_accepted"]["value"])


class Case8Cleanup(Base):

    def test_case8_older_than_90_days_removed_younger_and_broken_remain_parallel_appender(self):
        """`aufraeumen`: Einträge über 90 Tage weg, jüngere + kaputte Zeilen bleiben;
        gleichzeitig anhängende Prozesse verlieren keine Zeile."""
        now = int(time.time() * 1000)
        old_ms = now - 91 * 86400 * 1000          # 91 Tage her → muss weg
        path = self.state / run_log.LOG_NAME
        old = dict(run_log.event("alt-id", "start", "t8"), time_ms=old_ms, worker_time=None)
        path.write_text(json.dumps(old) + "\n"
                       + "kaputte zeile\n"           # ohne Datum → bleibt immer liegen
                       + json.dumps(run_log.event("neu-id", "start", "t8")) + "\n",
                       encoding="utf-8")

        # Paralleler Appender: 30 neue Ereignisse (alle „jetzt“ → dürfen nie verloren gehen)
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

        # Genau der alte Eintrag ist removed; alle 30 ángfügten + der junge sind drin
        self.assertEqual(removed_lines, 1)
        events, corrupt = run_log.read_events(str(self.state))
        ids = {ev.get("id") for ev in events}
        self.assertEqual(len(ids), 31)
        self.assertNotIn("alt-id", ids)
        self.assertIn("neu-id", ids)
        for i in range(30):
            self.assertIn(f"app-{i}", ids)
        self.assertEqual(corrupt, 1)                 # kaputte Zeile hat den Cleanup überlebt


class Case9MasterToken(Base):

    SESSION_XYZ = "sess-xyz-123"

    def test_case9_master_token_across_project_folders(self):
        """Session-Log eines anderen Projektordners wird gefunden; Summe / abgeschlossene
        Aufträge; zwei überlappende Aufträge zählen die Token nicht doppelt."""
        # Schein-Claude-Protokoll unter einem Projektordner, der nichts mit dem Task zu tun hat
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
                  line("m1", 100, 50, 1000),       # gleiche message.id → zählt nur einmal
                  line("m2", 200, 0, 300),
                  json.dumps({"type": "user", "message": {"id": "m3",
                                                          "usage": {"input_tokens": 9999}}}),
                  "kaputte zeile\n"]
        (folder / f"{self.SESSION_XYZ}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        # gesamt = (100+50) + 1000 (m1) + (200+0) + 300 (m2) = 1650; output zählt nicht mit

        # Zwei zeitlich überlappende Aufträge mit derselben Session
        env = self.env(FAKE_MODE="done", CLAUDE_CODE_SESSION_ID=self.SESSION_XYZ,
                       ORCHESTRA_MAX_WORKERS="2")
        p_a = subprocess.Popen([ORCHESTRA, "run", "coder", "t9a", "Auftrag t9a"],
                               cwd=self.project, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        p_b = subprocess.Popen([ORCHESTRA, "run", "coder", "t9b", "Auftrag t9b"],
                               cwd=self.project, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._started += [p_a, p_b]
        self.assertEqual(p_a.wait(timeout=120), 0)
        self.assertEqual(p_b.wait(timeout=120), 0)

        data = self.stats_json(session=self.SESSION_XYZ, env=env)
        # Beide Aufträge sind der Session zugeordnet und abgeschlossen
        self.assertEqual({v["task"] for v in data["attempts"]}, {"t9a", "t9b"})
        mt = data["metrics"]["master_tokens_per_task"]
        self.assertIsNone(mt["reason"])
        self.assertEqual(mt["completed_tasks"], 2)
        self.assertEqual(mt["tokens_total"], 1650)   # nicht 2×1650 → keine Doppelzählung
        self.assertEqual(mt["value"], 825.0)          # Summe geteilt durch abgeschlossene Aufträge

        # Ohne --session: kein Master-Log → nicht messbar (null, nicht 0)
        data_without = self.stats_json(env=env)
        self.assertIsNone(data_without["metrics"]["master_tokens_per_task"]["value"])


class Case10QuoteFirstAttempt(Base):

    def test_case10_blocked_counts_in_denominator_done_without_acceptance_not_counted(self):
        """Quote „beim ersten Versuch“: BLOCKED in Versuch 1 zählt im Nenner,
        DONE ohne Abnahme-Befehl zählt nicht mit."""
        # 1) BLOCKED im ersten Versuch → zählt im Nenner, zählt nicht im Zähler
        rb = self.orchestra("run", "coder", "t10a", "Auftrag t10a",
                            env=self.env(FAKE_MODE="blocked"), timeout=120)
        self.assertEqual(rb.returncode, 2, rb.stdout + rb.stderr)
        # 2) DONE ohne Abnahme-Befehl → zählt weder im Zähler noch im Nenner
        rd = self.orchestra("run", "coder", "t10b", "Auftrag t10b",
                            env=self.env(FAKE_MODE="done"), timeout=120)
        self.assertEqual(rd.returncode, 0, rd.stdout + rd.stderr)
        # 3) DONE mit bestandener Abnahme → zählt im Zähler und im Nenner
        rc = self.orchestra("run", "coder", "t10c", "Auftrag t10c",
                            "--check", "true", env=self.env(FAKE_MODE="done"), timeout=120)
        self.assertEqual(rc.returncode, 0, rc.stdout + rc.stderr)

        data = self.stats_json()
        q = data["metrics"]["first_try_accepted"]
        self.assertEqual(q["denominator"], 2)            # BLOCKED + DONE/ok — aber nicht DONE/„keine“
        self.assertEqual(q["numerator"], 1)           # nur das DONE mit ok
        self.assertAlmostEqual(q["value"], 0.5)
        rt = self.orchestra("stats", timeout=60)
        self.assertIn("Anteil beim ersten Versuch abgenommen: 1 von 2 (50 %)", rt.stdout)


class Case11TaskFilter(Base):
    """`orchestra stats --task <name>`: exakter Namensvergleich nach dem Zusammenführen,
    UND mit --session, ohne Projektfilter; mit --task nie master_token_je_auftrag."""

    SESSION_XYZ = "sess-task-filter"

    def write_attempt(self, task, session=None, attempt=1, status="DONE",
                          acceptance="ok", duration=5.0, project="proj-a", run_id=None):
        """Ein vollständiges Ereignis-Set (start/end/result) direkt ins Protokoll schreiben."""
        entry_id = run_id or f"lauf-{task}-{attempt}-{session or 'without'}"
        field_names = {"session": session, "attempt": attempt, "project": project}
        evs = [dict(run_log.event(entry_id, "start", task), **field_names),
               dict(run_log.event(entry_id, "end", task), **field_names,
                    status=status, duration_s=duration),
               dict(run_log.event(entry_id, "result", task), **field_names,
                    status=status, acceptance=acceptance)]
        for ev in evs:
            self.assertTrue(run_log.append(str(self.state), ev))

    def test_task_filter_exact_name_without_partial_matches(self):
        """`--task t1` zeigt nur den Task t1, nicht t1-api; ohne Filter bleibt alles sichtbar."""
        self.write_attempt("t1", session="s1")
        self.write_attempt("t1-api", session="s2")
        self.write_attempt("t2", session="s1")

        data = self.stats_json()  # ohne --task: unverändert alle drei
        self.assertEqual({v["task"] for v in data["attempts"]}, {"t1", "t1-api", "t2"})

        for args, expected in [(["--task", "t1"], {"t1"}),
                               (["--task", "t1-api"], {"t1-api"}),
                               (["--task", "t2"], {"t2"})]:
            with self.subTest(args=args):
                r = self.orchestra("stats", *args, "--json", timeout=60)
                self.assertEqual(r.returncode, 0, r.stderr)
                payload = json.loads(r.stdout)  # stdout bleibt gültiges JSON
                self.assertEqual({v["task"] for v in payload["attempts"]}, expected)

        # Textausgabe listet nur den gefilterten Task
        r = self.orchestra("stats", "--task", "t1", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("t1", r.stdout)
        self.assertNotIn("t1-api", r.stdout)

    def test_task_and_session_as_and_in_any_order(self):
        """--task und --session zusammen: UND, in beliebiger Reihenfolge identisch."""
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
        # keine Überschneidung → leer, aber kein Fehler
        self.assertEqual(je(filter_runs("--task", "t2", "--session", "s2")), [])

    def test_task_filter_without_project_filter_shows_all_projects(self):
        """Derselbe Task-Name in mehreren Projekten: alle Treffer, kein Projektfilter."""
        self.write_attempt("tx", session="s1", project="proj-a", run_id="id-a")
        self.write_attempt("tx", session="s2", project="proj-b", run_id="id-b")

        payload = json.loads(self.orchestra("stats", "--task", "tx", "--json",
                                            timeout=60).stdout)
        self.assertEqual(len(payload["attempts"]), 2)
        self.assertEqual({v["project"] for v in payload["attempts"]}, {"proj-a", "proj-b"})

    def test_master_token_with_task_filter_not_measurable(self):
        """Mit --task ist master_token_je_auftrag immer null — auch bei --session und
        vorhandenem Claude-Protokoll (die Session-Token sind keinem Task zuzuordnen)."""
        # Vorlage: DONE/ok-Auftrag der Session, damit die Kennzahl ohne Filter messbar wäre
        self.write_attempt("t1", session=self.SESSION_XYZ)
        # Schein-Claude-Protokoll wie in Fall9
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

        # Ohne --task: messbar (Beweis, dass das Protokoll gefunden wird)
        without = self.stats_json(session=self.SESSION_XYZ)
        mt = without["metrics"]["master_tokens_per_task"]
        self.assertIsNotNone(mt["value"])
        self.assertIsNone(mt["reason"])

        # Mit --task: nie messbar, mit verständlichem Grund — in beiden Filter-Reihenfolgen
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
        """--task ohne Treffer: leere Liste, Quoten nicht messbar (nie 0 %), Hinweis auf
        stderr mit dem Task-Namen, Exit 0; JSON gültig, Hinweis nicht auf stdout."""
        self.write_attempt("t1", session="s1")

        # Textausgabe: Exit 0, Hinweis auf stderr nennt den Task, stdout ohne den Filterbegriff
        r = self.orchestra("stats", "--task", "t9", timeout=60)
        self.assertEqual(r.returncode, 0)
        self.assertIn("t9", r.stderr)
        self.assertNotIn("t9", r.stdout)

        # Die Session hat Läufe, nur nicht von diesem Task
        r = self.orchestra("stats", "--session", "s1", "--task", "t9", timeout=60)
        self.assertIn("kein Lauf des Tasks t9 in der Session s1", r.stderr)
        self.assertNotIn("keine Läufe der Session", r.stderr)

        # JSON-Ausgabe bleibt gültiges JSON mit leerer Liste und nicht messbaren Quoten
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
        """`--task` ohne Wert: Fehlermeldung und usage auf stderr, Exit 2."""
        r = self.orchestra("stats", "--task", timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--task", r.stderr)
        self.assertIn("usage: orchestra stats [--session ID] [--task NAME] [--json]",
                      r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertNotIn("unbekannte Option", r.stderr)
        # eine folgende Option ist kein Task-Name
        r = self.orchestra("stats", "--task", "--json", timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--task erwartet einen Wert", r.stderr)
        # unbekannte Option zeigt jetzt ebenfalls die erweiterte usage-Zeile
        r = self.orchestra("stats", "--falsch", timeout=60)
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