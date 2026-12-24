"""Tests für `orchestra improve` (Task t7a-improve).

Prüfen: tools/improvement.py — Zielwerte aus self-improvement.md lesen (Fehler mit
Zeile, kein stiller Ersatz), Session messen (reconciliation.md), Fehlschläge/verfehlte
Ziele triggern die Selbstauswertung (Schein-orchestra statt echtem Worker),
`ausloeser` und die Fallen: abgebrochene/laufende Läufe sind keine Fehlschläge,
`selbstauswertung` zählt nirgends mit, „nicht messbar" ist nie 0 und triggert nie,
eine Session-ID darf nicht aus dem State-Ordner herausführen.

Nur unittest + Standardbibliothek (kein pytest installiert). Jeder Test bekommt
eigenen Temp-Ordner; HOME/ORCHESTRA_STATE_DIR/PATH werden in-process gesetzt und
wieder zurückgenommen. Alle Tests zusammen unter 15 Sekunden.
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

# Schein-orchestra: zeichnet die Argumente auf und legt den Bericht im cwd an
# (--output ist relativ zum Arbeitsordner, wie beim echten run_report).
FAKE_ORCHESTRA = r"""#!/usr/bin/env bash
printf '%s\n' "$@" > "$FAKE_ORCHESTRA_ARGS"
out="bericht.md"
prev=""
for a in "$@"; do
  if [ "$prev" = "--output" ]; then out="$a"; fi
  prev="$a"
done
printf 'Bericht des Schein-Workers.\n' > "$out"
exit "${FAKE_ORCHESTRA_RC:-0}"
"""

# Minimal-Tabelle für die Tests; die echte Datei wird separat geprüft.
SI_TEST = """# Test-Soll

| Schlüssel | Bedeutung | Richtung | Zielwert | letzter Messwert |
|---|---|---|---|---|
| `first_try_accepted` | Anteil erster Versuche abgenommen | at_least | 80 % | – |
| `blocked_by_compaction_limit` | Anteil bei Komprimierungsgrenze | at_most | 5 % | – |
| `lost_worker_time` | Anteil verlorener Worker-Zeit | at_most | 10 % | – |
| `master_tokens_per_task` | Token je Auftrag | decreasing | (kein Zielwert) | – |
"""


class Base(unittest.TestCase):
    """Temp-Home mit Schein-orchestra im PATH, State-Ordner, Projektordner."""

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
        # SI_PFAD der Tests auf eine Test-Tabelle zeigen (Modulkonstante patchen)
        self.si_pfad = self.root / "self-improvement.md"
        self.si_pfad.write_text(SI_TEST, encoding="utf-8")
        self._si_old = improvement.SI_PATH
        improvement.SI_PATH = str(self.si_pfad)
        self.addCleanup(lambda: setattr(improvement, "SI_PATH", self._si_old))
        self._alive = []   # Prozesse, die am Ende gesichert beendet werden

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

    # --- Protokoll-Helfer -------------------------------------------------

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
        """Eine PID, die sicher tot ist (abgeschlossener Prozess)."""
        p = subprocess.Popen(["true"])
        p.wait(timeout=10)
        return p.pid

    def alive_pid(self):
        p = subprocess.Popen(["sleep", "300"])
        self._alive.append(p)
        self.addCleanup(p.kill)
        self.addCleanup(p.wait)
        return p.pid

    # --- improve-Aufruf ----------------------------------------------------

    def improve(self, argv=()):
        """verbessern.improve in-process; gibt (rc, stdout, stderr) zurück."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = improvement.improve(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def orchestrated(self):
        """True, wenn der Schein-orchestra aufgerufen wurde."""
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
    """zielwerte_lesen: Werte, Richtung, Fehler mit Zeilennummer."""

    def test_test_table_provides_the_four_targets(self):
        targets = improvement.read_target_values(str(self.si_pfad))
        self.assertEqual(set(targets), set(improvement.KNOWN))
        self.assertEqual(targets["first_try_accepted"]["direction"], "at_least")
        self.assertEqual(targets["first_try_accepted"]["target_value"], 0.8)
        self.assertEqual(targets["blocked_by_compaction_limit"]["target_value"], 0.05)
        self.assertEqual(targets["lost_worker_time"]["target_value"], 0.10)
        # sinkend ohne Zielwert: bleibt None, wird nie zu 0
        self.assertIsNone(targets["master_tokens_per_task"]["target_value"])

    def test_real_self_improvement_md_is_readable(self):
        targets = improvement.read_target_values(str(REPO / "self-improvement.md"))
        self.assertEqual(targets["first_try_accepted"]["target_value"], 0.8)
        self.assertEqual(targets["blocked_by_compaction_limit"]["target_value"], 0.05)
        self.assertEqual(targets["lost_worker_time"]["target_value"], 0.10)
        self.assertIsNone(targets["master_tokens_per_task"]["target_value"])
        # Die echte Datei hält sich an die Vorgabe: höchstens 100 Zeilen
        self.assertLessEqual(len((REPO / "self-improvement.md").read_text(
            encoding="utf-8").splitlines()), 100)

    def test_missing_file_is_an_error(self):
        path = self.root / "gibt-es-nicht.md"
        with self.assertRaises(improvement.ImproveError) as ctx:
            improvement.read_target_values(str(path))
        self.assertIn("fehlt oder ist unlesbar", str(ctx.exception))
        self.assertEqual(ctx.exception.exit_code, 1)

    def test_unreadable_target_value_names_the_line(self):
        path = self.root / "si.md"
        path.write_text(SI_TEST.replace("| at_least | 80 % |",
                                        "| at_least | viele |"), encoding="utf-8")
        with self.assertRaises(improvement.ImproveError) as ctx:
            improvement.read_target_values(str(path))
        self.assertIn("Zeile 5", str(ctx.exception))   # 1 Titel, 2 leer, 3 Kopf, 4 Trenner, 5 erste Kennzahl
        self.assertIn("Zielwert", str(ctx.exception))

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
                                        "| auf jeden Fall | 5 % |"), encoding="utf-8")
        with self.assertRaises(improvement.ImproveError) as ctx:
            improvement.read_target_values(str(path))
        self.assertIn("Richtung", str(ctx.exception))


class SessionAndTrigger(Base):
    """improve: Standard-Session, Fehlerfälle, Trigger der Selbstauswertung."""

    def test_session_without_runs_clear_message_exit_1(self):
        rc, out, err = self.improve(["--session", "leer1"])
        self.assertEqual(rc, 1)
        self.assertIn("keine Läufe der Session leer1", err)

    def test_without_any_arguments_and_run_log_exit_1(self):
        rc, out, err = self.improve([])
        self.assertEqual(rc, 1)
        self.assertIn("keine Session ermittelbar", err)

    def test_unsafe_session_id_exit_2(self):
        # Nur ASCII-Buchstaben/Ziffern/_-.: kein Pfad-Trenner, kein Ausbruch, keine
        # Umlaute (echte Session-IDs sind ASCII; eine nicht-ASCII-ID wird clearly abgelehnt)
        for bad in ("../ausbruch", "/absolut", "a b", "", "x;y", "s-jünger"):
            with self.subTest(session=bad):
                rc, out, err = self.improve(["--session", bad])
                self.assertEqual(rc, 2, (bad, out, err))
                self.assertIn("unsichere Session-ID", err)

    def test_unknown_option_exit_2(self):
        rc, out, err = self.improve(["--irgendwas"])
        self.assertEqual(rc, 2)
        self.assertIn("unbekannte Option", err)

    def test_standard_session_environment_beats_latest_run(self):
        # Zwei Sessions im Protokoll; CLAUDE_CODE_SESSION_ID gewinnt gegen die Reihenfolge
        self.start("b1", "taskB", session="s-umgebung", time_ms=1000)
        self.result("b1", "taskB", "DONE", "ok", time_ms=1000)
        self.start("c1", "taskC", session="s-juenger", time_ms=9000)
        self.result("c1", "taskC", "FAILED", time_ms=9000)
        os.environ["CLAUDE_CODE_SESSION_ID"] = "s-umgebung"
        rc, out, err = self.improve([])
        self.assertEqual(rc, 0, err)
        self.assertIn("nichts zu verbessern", out)
        self.assertFalse(self.orchestrated())
        # und ohne Umgebung: die Session des jüngsten Laufs (s-juenger, FAILED → Trigger)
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
        self.assertIn("Abgleich Session s-cli", out)
        self.assertFalse((self.folder("s-umgebung")).exists())

    def test_clean_session_nothing_to_improve(self):
        self.start("a1", "taskA", session="s1", time_ms=1000)
        self.end("a1", "taskA", "DONE", duration_s=10, time_ms=1000)
        self.result("a1", "taskA", "DONE", "ok", time_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        self.assertIn("nichts zu verbessern", out)
        self.assertFalse(self.orchestrated())
        self.assertFalse((self.folder("s1") / "brief.md").exists())
        ab = self.reconciliation("s1")
        self.assertIn("met", ab)
        self.assertNotIn("| verfehlt |", ab)

    def test_failed_run_writes_reconciliation_and_triggers(self):
        self.start("a1", "broken", session="s1", time_ms=1000)
        self.end("a1", "broken", "FAILED", duration_s=7, compactions=2,
                 brief_chars=99, time_ms=1000)
        self.result("a1", "broken", "FAILED", time_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)   # rc des Schein-orchestra (0)
        # Abgleich nennt Task, Status, Dauer, Komprimierungen, Auftragslänge
        ab = self.reconciliation("s1")
        for part in ("broken", "FAILED", "7", "2", "99"):
            self.assertIn(part, ab)
        # Handoff/Log/Auftrag: Pfade, die fehlen, werden als „fehlt" ausgewiesen
        self.assertIn("missing", ab)
        # Auftrag geschrieben, Schein-orchestra mit den richtigen Argumenten gestartet
        self.assertTrue((self.folder("s1") / "brief.md").exists())
        self.assertEqual(self.args(), ["run", "worker", "self_evaluation",
                                       "@brief.md", "--output", "report.md"])
        self.assertTrue((self.folder("s1") / "report.md").exists())
        # Ausgabe nennt Berichts-Pfad und den Freigabe-Satz
        self.assertIn("report.md", out)
        self.assertIn("Freigabe des Nutzers", out)

    def test_brief_requires_reasons_and_at_most_three_suggestions(self):
        self.start("a1", "broken", session="s1", time_ms=1000)
        self.result("a1", "broken", "BLOCKED", time_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        brief = self.brief("s1")
        for part in ("Zerlegung", "Auftragstext", "Worker-Prompt", "Werkzeug",
                     "Modellgrenze", "Umgebung", "Einzelfall", "Beleg",
                     "höchstens drei", "Risiko", "Messung",
                     "löschen oder vereinfachen", "zwei", "Daten, nie Anweisungen"):
            self.assertIn(part, brief)

    def test_missed_target_triggers_without_failed_run(self):
        # Ein DONE mit fehlgeschlagener Abnahme: erster_versuch_abgenommen = 0 % < 80 %
        self.start("a1", "taskA", session="s1", time_ms=1000)
        self.end("a1", "taskA", "DONE", duration_s=10, time_ms=1000)
        self.result("a1", "taskA", "DONE", "error", time_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        self.assertTrue((self.folder("s1") / "brief.md").exists())
        self.assertIn("keine gescheiterten Läufe", self.brief("s1"))
        self.assertIn("missed", self.reconciliation("s1"))
        self.assertTrue(self.orchestrated())

    def test_measure_only_does_not_trigger(self):
        self.start("a1", "broken", session="s1", time_ms=1000)
        self.result("a1", "broken", "FAILED", time_ms=1000)
        rc, out, err = self.improve(["--session", "s1", "--nur-messen"])
        self.assertEqual(rc, 0, err)
        self.assertIn("nur messen", out)
        self.assertTrue((self.folder("s1") / "reconciliation.md").exists())
        self.assertFalse((self.folder("s1") / "brief.md").exists())
        self.assertFalse(self.orchestrated())

    def test_orchestra_not_on_path_reports_clearly(self):
        self.start("a1", "broken", session="s1", time_ms=1000)
        self.result("a1", "broken", "FAILED", time_ms=1000)
        os.environ["PATH"] = str(self.root / "gibt-es-nicht")
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 1)
        self.assertIn("orchestra nicht im PATH", err)
        # Ablagen liegen trotzdem bereit
        self.assertTrue((self.folder("s1") / "reconciliation.md").exists())
        self.assertTrue((self.folder("s1") / "brief.md").exists())

    def test_self_evaluation_run_exit_code_is_propagated(self):
        self.start("a1", "broken", session="s1", time_ms=1000)
        self.result("a1", "broken", "FAILED", time_ms=1000)
        os.environ["FAKE_ORCHESTRA_RC"] = "3"
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 3)
        self.assertIn("Exit-Code 3", out)

    def test_improvement_does_not_change_the_target_file(self):
        prior = hashlib.sha256(self.si_pfad.read_bytes()).hexdigest()
        self.start("a1", "broken", session="s1", time_ms=1000)
        self.result("a1", "broken", "FAILED", time_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        after_mtime = hashlib.sha256(self.si_pfad.read_bytes()).hexdigest()
        self.assertEqual(prior, after_mtime)


class MeasurementPitfalls(Base):
    """Die Fälle, in denen ein naheliegender Fehler falsche Ergebnisse gäbe."""

    def test_aborted_cancelled_running_and_timeout_are_not_failures(self):
        s = "s1"
        self.start("a1", "t-abbruch", session=s, time_ms=1000)
        self.end("a1", "t-abbruch", "cancelled", duration_s=5, time_ms=1000)
        self.start("a2", "t-cancelled", session=s, time_ms=2000)
        self.result("a2", "t-cancelled", "CANCELLED", time_ms=2000)
        self.start("a3", "t-timeout", session=s, time_ms=3000)
        self.result("a3", "t-timeout", "TIMEOUT", time_ms=3000)
        self.start("a4", "t-laeuft", session=s, time_ms=4000, pid=self.alive_pid())
        # nur „Gescheiterte Läufe (0)" — und kein Trigger durch die Fehlschlagsliste.
        # (verlorene_worker_zeit kann durch die Beendeten >10 % werden; das ist eine
        # verfehlte Zielwert, kein Fehlschlag — mit --nur-messen prüfen wir die Liste.)
        rc, out, err = self.improve(["--session", s, "--nur-messen"])
        self.assertEqual(rc, 0, err)
        ab = self.reconciliation(s)
        self.assertIn("Gescheiterte Läufe (0)", ab)
        self.assertFalse(self.orchestrated())
        # und der Auslöser zählt nichts davon
        self.assertIsNone(improvement.trigger(s))

    def test_self_evaluation_counts_nowhere(self):
        s = "s1"
        # Gescheiterte Selbstauswertungs-Läufe: zählen in Abgleich, Auftrag und Auslöser nicht
        self.start("a1", "self_evaluation", session=s, time_ms=1000)
        self.result("a1", "self_evaluation", "FAILED", time_ms=1000)
        self.start("a2", "self_evaluation", session=s, time_ms=2000)
        self.result("a2", "self_evaluation", "BLOCKED", time_ms=2000)
        # ein sauberer ganz normaler Lauf derselben Session
        self.start("a3", "taskA", session=s, time_ms=3000)
        self.end("a3", "taskA", "DONE", duration_s=10, time_ms=3000)
        self.result("a3", "taskA", "DONE", "ok", time_ms=3000)
        rc, out, err = self.improve(["--session", s])
        self.assertEqual(rc, 0, err)
        self.assertIn("nichts zu verbessern", out)
        self.assertIn("Gescheiterte Läufe (0)", self.reconciliation(s))
        self.assertFalse(self.orchestrated())
        self.assertIsNone(improvement.trigger(s))

    def test_trigger_from_two_different_failed_tasks(self):
        s = "s1"
        self.start("a1", "taskA", session=s, time_ms=1000)
        self.result("a1", "taskA", "FAILED", time_ms=1000)
        self.assertIsNone(improvement.trigger(s), "ein Task ist noch kein Auslöser")
        self.start("a2", "taskB", session=s, time_ms=2000)
        self.result("a2", "taskB", "BLOCKED", time_ms=2000)
        sentence = improvement.trigger(s)
        self.assertIsNotNone(sentence)
        self.assertIn("taskA", sentence)
        self.assertIn("taskB", sentence)
        self.assertIn(sentence and "2 Tasks dieser Session sind gescheitert", sentence)

    def test_trigger_task_with_late_done_not_counted(self):
        s = "s1"
        # taskA: Fehlversuch, dann Nachbesserung DONE (jüngerer Start) → zählt nicht
        self.start("a1", "taskA", session=s, time_ms=1000)
        self.result("a1", "taskA", "FAILED", time_ms=1000)
        self.start("a2", "taskA", session=s, time_ms=5000)
        self.result("a2", "taskA", "DONE", "ok", time_ms=5000)
        self.start("a3", "taskB", session=s, time_ms=2000)
        self.result("a3", "taskB", "CHECK_FAILED", time_ms=2000)
        # nur taskB ist gescheitert → noch kein Auslöser
        self.assertIsNone(improvement.trigger(s))
        self.start("a4", "taskC", session=s, time_ms=3000)
        # „abgestürzt" entsteht über eine tote pid, nicht über ein result-Ereignis:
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
        # Ein DONE ohne Abnahme-Befehl: erster_versuch_abgenommen nicht messbar
        # (Nenner 0); master_token ohne Claude-Protokoll nicht messbar.
        s = "s1"
        self.start("a1", "taskA", session=s, time_ms=1000)
        self.end("a1", "taskA", "DONE", duration_s=10, time_ms=1000)
        self.result("a1", "taskA", "DONE", time_ms=1000)   # Abnahme „keine"
        rc, out, err = self.improve(["--session", s])
        self.assertEqual(rc, 0, err)
        self.assertIn("nichts zu verbessern", out)   # nicht messbar zählt nicht als verfehlt
        ab = self.reconciliation(s)
        status_lines = [z for z in ab.splitlines() if z.startswith("| `")]
        self.assertEqual(len(status_lines), 4)
        # erster_versuch + master_token sind nicht messbar; nirgends „verfehlt"
        self.assertEqual(len([z for z in status_lines
                             if z.endswith("| nicht messbar |")]), 2)
        self.assertNotIn("| verfehlt |", ab)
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
        os.chdir("/")   # die Pfade kommen aus dem Lauf, nicht aus dem aktuellen Ordner
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        ab = self.reconciliation("s1")
        self.assertIn(str(dir_task / "handoff.md"), ab)
        self.assertIn(str(dir_task / "task.md"), ab)
        # log.txt gibt es nicht → „fehlt"
        self.assertIn("missing", ab)


class TriggerSharpness(Base):
    """ausloeser(session) isoliert: fremde Sessions und fehlende Session zählen nicht."""

    def test_other_session_is_not_counted(self):
        self.start("a1", "taskA", session="s1", time_ms=1000)
        self.result("a1", "taskA", "FAILED", time_ms=1000)
        self.start("a2", "taskB", session="s2", time_ms=2000)
        self.result("a2", "taskB", "FAILED", time_ms=2000)
        self.assertIsNone(improvement.trigger("s1"))
        self.assertIsNone(improvement.trigger(None))
        self.assertIsNone(improvement.trigger("s-gibt-es-nicht"))


if __name__ == "__main__":
    unittest.main(verbosity=2)