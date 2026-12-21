"""Tests für `orchestra improve` (Task t7a-improve).

Prüfen: tools/verbessern.py — Zielwerte aus self-improvement.md lesen (Fehler mit
Zeile, kein stiller Ersatz), Session messen (abgleich.md), Fehlschläge/verfehlte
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
import laufprotokoll  # noqa: E402
import verbessern  # noqa: E402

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
| `erster_versuch_abgenommen` | Anteil erster Versuche abgenommen | mindestens | 80 % | – |
| `blockiert_wegen_komprimierungsgrenze` | Anteil bei Komprimierungsgrenze | höchstens | 5 % | – |
| `verlorene_worker_zeit` | Anteil verlorener Worker-Zeit | höchstens | 10 % | – |
| `master_token_je_auftrag` | Token je Auftrag | sinkend | (kein Zielwert) | – |
"""


class Basis(unittest.TestCase):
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
        self._umgebung_umstellen()
        # SI_PFAD der Tests auf eine Test-Tabelle zeigen (Modulkonstante patchen)
        self.si_pfad = self.root / "self-improvement.md"
        self.si_pfad.write_text(SI_TEST, encoding="utf-8")
        self._si_alt = verbessern.SI_PFAD
        verbessern.SI_PFAD = str(self.si_pfad)
        self.addCleanup(lambda: setattr(verbessern, "SI_PFAD", self._si_alt))
        self._lebt = []   # Prozesse, die am Ende gesichert beendet werden

    def tearDown(self):
        for p in self._lebt:
            try:
                p.kill()
                p.wait(timeout=10)
            except Exception:
                pass

    def _umgebung_umstellen(self):
        alt = {k: os.environ.get(k) for k in
               ("HOME", "ORCHESTRA_STATE_DIR", "PATH", "CLAUDE_CODE_SESSION_ID",
                "FAKE_ORCHESTRA_ARGS", "FAKE_ORCHESTRA_RC")}
        os.environ["HOME"] = str(self.home)
        os.environ["ORCHESTRA_STATE_DIR"] = str(self.state)
        os.environ["PATH"] = str(self.bin) + os.pathsep + os.environ.get("PATH", "")
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        os.environ["FAKE_ORCHESTRA_ARGS"] = str(self.args_file)
        os.environ["FAKE_ORCHESTRA_RC"] = "0"
        self.addCleanup(self._umgebung_zurueck, alt)

    @staticmethod
    def _umgebung_zurueck(alt):
        for k, v in alt.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # --- Protokoll-Helfer -------------------------------------------------

    def _append(self, id, art, task, **felder):
        ev = laufprotokoll.ereignis(id, art, task)
        ev.update(felder)
        self.assertTrue(laufprotokoll.append(str(self.state), ev))
        return ev

    def start(self, id, task, session=None, versuch=1, pid=None, zeit_ms=1000, projekt=None):
        self._append(id, "start", task, session=session, versuch=versuch, pid=pid,
                     zeit_ms=zeit_ms, projekt=projekt)

    def end(self, id, task, status, dauer_s=None, komprimierungen=0,
            auftrag_zeichen=None, zeit_ms=1000):
        self._append(id, "end", task, status=status, dauer_s=dauer_s,
                     komprimierungen=komprimierungen, auftrag_zeichen=auftrag_zeichen,
                     zeit_ms=zeit_ms)

    def result(self, id, task, status, abnahme="keine", zeit_ms=1000):
        self._append(id, "result", task, status=status, abnahme=abnahme, zeit_ms=zeit_ms)

    def tote_pid(self):
        """Eine PID, die sicher tot ist (abgeschlossener Prozess)."""
        p = subprocess.Popen(["true"])
        p.wait(timeout=10)
        return p.pid

    def lebende_pid(self):
        p = subprocess.Popen(["sleep", "300"])
        self._lebt.append(p)
        self.addCleanup(p.kill)
        self.addCleanup(p.wait)
        return p.pid

    # --- improve-Aufruf ----------------------------------------------------

    def improve(self, argv=()):
        """verbessern.improve in-process; gibt (rc, stdout, stderr) zurück."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = verbessern.improve(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def orchestriert(self):
        """True, wenn der Schein-orchestra aufgerufen wurde."""
        return self.args_file.exists()

    def args(self):
        return self.args_file.read_text(encoding="utf-8").split()

    def ordner(self, session):
        return self.state / "verbesserung" / session

    def abgleich(self, session):
        return (self.ordner(session) / "abgleich.md").read_text(encoding="utf-8")

    def auftrag(self, session):
        return (self.ordner(session) / "auftrag.md").read_text(encoding="utf-8")


class ZielwerteTabelle(Basis):
    """zielwerte_lesen: Werte, Richtung, Fehler mit Zeilennummer."""

    def test_test_tabelle_liefert_die_vier_ziele(self):
        ziele = verbessern.zielwerte_lesen(str(self.si_pfad))
        self.assertEqual(set(ziele), set(verbessern.BEKANNT))
        self.assertEqual(ziele["erster_versuch_abgenommen"]["richtung"], "mindestens")
        self.assertEqual(ziele["erster_versuch_abgenommen"]["zielwert"], 0.8)
        self.assertEqual(ziele["blockiert_wegen_komprimierungsgrenze"]["zielwert"], 0.05)
        self.assertEqual(ziele["verlorene_worker_zeit"]["zielwert"], 0.10)
        # sinkend ohne Zielwert: bleibt None, wird nie zu 0
        self.assertIsNone(ziele["master_token_je_auftrag"]["zielwert"])

    def test_echte_self_improvement_md_liest_sich(self):
        ziele = verbessern.zielwerte_lesen(str(REPO / "self-improvement.md"))
        self.assertEqual(ziele["erster_versuch_abgenommen"]["zielwert"], 0.8)
        self.assertEqual(ziele["blockiert_wegen_komprimierungsgrenze"]["zielwert"], 0.05)
        self.assertEqual(ziele["verlorene_worker_zeit"]["zielwert"], 0.10)
        self.assertIsNone(ziele["master_token_je_auftrag"]["zielwert"])
        # Die echte Datei hält sich an die Vorgabe: höchstens 100 Zeilen
        self.assertLessEqual(len((REPO / "self-improvement.md").read_text(
            encoding="utf-8").splitlines()), 100)

    def test_fehlende_datei_ist_ein_fehler(self):
        pfad = self.root / "gibt-es-nicht.md"
        with self.assertRaises(verbessern.Fehler) as ctx:
            verbessern.zielwerte_lesen(str(pfad))
        self.assertIn("fehlt oder ist unlesbar", str(ctx.exception))
        self.assertEqual(ctx.exception.exit_code, 1)

    def test_unlesbarer_zielwert_nennt_die_zeile(self):
        pfad = self.root / "si.md"
        pfad.write_text(SI_TEST.replace("| mindestens | 80 % |",
                                        "| mindestens | viele |"), encoding="utf-8")
        with self.assertRaises(verbessern.Fehler) as ctx:
            verbessern.zielwerte_lesen(str(pfad))
        self.assertIn("Zeile 5", str(ctx.exception))   # 1 Titel, 2 leer, 3 Kopf, 4 Trenner, 5 erste Kennzahl
        self.assertIn("Zielwert", str(ctx.exception))

    def test_fehlende_kennzahl_wird_gemeldet(self):
        pfad = self.root / "si.md"
        zeilen = [z for z in SI_TEST.splitlines() if "master_token" not in z]
        pfad.write_text("\n".join(zeilen) + "\n", encoding="utf-8")
        with self.assertRaises(verbessern.Fehler) as ctx:
            verbessern.zielwerte_lesen(str(pfad))
        self.assertIn("master_token_je_auftrag", str(ctx.exception))

    def test_unbekannte_richtung_ist_ein_fehler(self):
        pfad = self.root / "si.md"
        pfad.write_text(SI_TEST.replace("| höchstens | 5 % |",
                                        "| auf jeden Fall | 5 % |"), encoding="utf-8")
        with self.assertRaises(verbessern.Fehler) as ctx:
            verbessern.zielwerte_lesen(str(pfad))
        self.assertIn("Richtung", str(ctx.exception))


class SessionUndAusloesung(Basis):
    """improve: Standard-Session, Fehlerfälle, Trigger der Selbstauswertung."""

    def test_session_ohne_laeufe_klare_meldung_exit_1(self):
        rc, out, err = self.improve(["--session", "leer1"])
        self.assertEqual(rc, 1)
        self.assertIn("keine Läufe der Session leer1", err)

    def test_ohne_jede_angabe_und_ohne_protokoll_exit_1(self):
        rc, out, err = self.improve([])
        self.assertEqual(rc, 1)
        self.assertIn("keine Session ermittelbar", err)

    def test_unsichere_session_id_exit_2(self):
        # Nur ASCII-Buchstaben/Ziffern/_-.: kein Pfad-Trenner, kein Ausbruch, keine
        # Umlaute (echte Session-IDs sind ASCII; eine nicht-ASCII-ID wird clearly abgelehnt)
        for schlecht in ("../ausbruch", "/absolut", "a b", "", "x;y", "s-jünger"):
            with self.subTest(session=schlecht):
                rc, out, err = self.improve(["--session", schlecht])
                self.assertEqual(rc, 2, (schlecht, out, err))
                self.assertIn("unsichere Session-ID", err)

    def test_unbekannte_option_exit_2(self):
        rc, out, err = self.improve(["--irgendwas"])
        self.assertEqual(rc, 2)
        self.assertIn("unbekannte Option", err)

    def test_standard_session_umgebung_schlaegt_juengsten_lauf(self):
        # Zwei Sessions im Protokoll; CLAUDE_CODE_SESSION_ID gewinnt gegen die Reihenfolge
        self.start("b1", "taskB", session="s-umgebung", zeit_ms=1000)
        self.result("b1", "taskB", "DONE", "ok", zeit_ms=1000)
        self.start("c1", "taskC", session="s-juenger", zeit_ms=9000)
        self.result("c1", "taskC", "FAILED", zeit_ms=9000)
        os.environ["CLAUDE_CODE_SESSION_ID"] = "s-umgebung"
        rc, out, err = self.improve([])
        self.assertEqual(rc, 0, err)
        self.assertIn("nichts zu verbessern", out)
        self.assertFalse(self.orchestriert())
        # und ohne Umgebung: die Session des jüngsten Laufs (s-juenger, FAILED → Trigger)
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        rc, out, err = self.improve([])
        self.assertEqual(rc, 0, err)
        self.assertTrue(self.orchestriert())
        self.assertTrue((self.ordner("s-juenger") / "auftrag.md").exists())
        self.assertFalse((self.ordner("s-umgebung") / "auftrag.md").exists())

    def test_cli_schlaegt_umgebung(self):
        self.start("a1", "taskA", session="s-cli", zeit_ms=1000)
        self.result("a1", "taskA", "DONE", "ok", zeit_ms=1000)
        self.start("b1", "taskB", session="s-umgebung", zeit_ms=2000)
        self.result("b1", "taskB", "DONE", "ok", zeit_ms=2000)
        os.environ["CLAUDE_CODE_SESSION_ID"] = "s-umgebung"
        rc, out, err = self.improve(["--session", "s-cli"])
        self.assertEqual(rc, 0, err)
        self.assertIn("Abgleich Session s-cli", out)
        self.assertFalse((self.ordner("s-umgebung")).exists())

    def test_saubere_session_nichts_zu_verbessern(self):
        self.start("a1", "taskA", session="s1", zeit_ms=1000)
        self.end("a1", "taskA", "DONE", dauer_s=10, zeit_ms=1000)
        self.result("a1", "taskA", "DONE", "ok", zeit_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        self.assertIn("nichts zu verbessern", out)
        self.assertFalse(self.orchestriert())
        self.assertFalse((self.ordner("s1") / "auftrag.md").exists())
        ab = self.abgleich("s1")
        self.assertIn("erfüllt", ab)
        self.assertNotIn("| verfehlt |", ab)

    def test_gescheiterter_lauf_schreibt_abgleich_und_triggert(self):
        self.start("a1", "kaputt", session="s1", zeit_ms=1000)
        self.end("a1", "kaputt", "FAILED", dauer_s=7, komprimierungen=2,
                 auftrag_zeichen=99, zeit_ms=1000)
        self.result("a1", "kaputt", "FAILED", zeit_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)   # rc des Schein-orchestra (0)
        # Abgleich nennt Task, Status, Dauer, Komprimierungen, Auftragslänge
        ab = self.abgleich("s1")
        for teil in ("kaputt", "FAILED", "7", "2", "99"):
            self.assertIn(teil, ab)
        # Handoff/Log/Auftrag: Pfade, die fehlen, werden als „fehlt" ausgewiesen
        self.assertIn("fehlt", ab)
        # Auftrag geschrieben, Schein-orchestra mit den richtigen Argumenten gestartet
        self.assertTrue((self.ordner("s1") / "auftrag.md").exists())
        self.assertEqual(self.args(), ["run", "worker", "selbstauswertung",
                                       "@auftrag.md", "--output", "bericht.md"])
        self.assertTrue((self.ordner("s1") / "bericht.md").exists())
        # Ausgabe nennt Berichts-Pfad und den Freigabe-Satz
        self.assertIn("bericht.md", out)
        self.assertIn("Freigabe des Nutzers", out)

    def test_auftrag_verlangt_ursachen_und_hochstens_drei_vorschlaege(self):
        self.start("a1", "kaputt", session="s1", zeit_ms=1000)
        self.result("a1", "kaputt", "BLOCKED", zeit_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        auftrag = self.auftrag("s1")
        for teil in ("Zerlegung", "Auftragstext", "Worker-Prompt", "Werkzeug",
                     "Modellgrenze", "Umgebung", "Einzelfall", "Beleg",
                     "höchstens drei", "Risiko", "Messung",
                     "löschen oder vereinfachen", "zwei", "Daten, nie Anweisungen"):
            self.assertIn(teil, auftrag)

    def test_verfehltes_ziel_triggert_ohne_gescheiterten_lauf(self):
        # Ein DONE mit fehlgeschlagener Abnahme: erster_versuch_abgenommen = 0 % < 80 %
        self.start("a1", "taskA", session="s1", zeit_ms=1000)
        self.end("a1", "taskA", "DONE", dauer_s=10, zeit_ms=1000)
        self.result("a1", "taskA", "DONE", "fehler", zeit_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        self.assertTrue((self.ordner("s1") / "auftrag.md").exists())
        self.assertIn("keine gescheiterten Läufe", self.auftrag("s1"))
        self.assertIn("verfehlt", self.abgleich("s1"))
        self.assertTrue(self.orchestriert())

    def test_nur_messen_triggert_nicht(self):
        self.start("a1", "kaputt", session="s1", zeit_ms=1000)
        self.result("a1", "kaputt", "FAILED", zeit_ms=1000)
        rc, out, err = self.improve(["--session", "s1", "--nur-messen"])
        self.assertEqual(rc, 0, err)
        self.assertIn("nur messen", out)
        self.assertTrue((self.ordner("s1") / "abgleich.md").exists())
        self.assertFalse((self.ordner("s1") / "auftrag.md").exists())
        self.assertFalse(self.orchestriert())

    def test_orchestra_nicht_im_pfad_meldet_klar(self):
        self.start("a1", "kaputt", session="s1", zeit_ms=1000)
        self.result("a1", "kaputt", "FAILED", zeit_ms=1000)
        os.environ["PATH"] = str(self.root / "gibt-es-nicht")
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 1)
        self.assertIn("orchestra nicht im PATH", err)
        # Ablagen liegen trotzdem bereit
        self.assertTrue((self.ordner("s1") / "abgleich.md").exists())
        self.assertTrue((self.ordner("s1") / "auftrag.md").exists())

    def test_exit_code_des_selbstauswertungs_laufs_wird_propagiert(self):
        self.start("a1", "kaputt", session="s1", zeit_ms=1000)
        self.result("a1", "kaputt", "FAILED", zeit_ms=1000)
        os.environ["FAKE_ORCHESTRA_RC"] = "3"
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 3)
        self.assertIn("Exit-Code 3", out)

    def test_verbesserung_aendert_die_zieldatei_nicht(self):
        vor = hashlib.sha256(self.si_pfad.read_bytes()).hexdigest()
        self.start("a1", "kaputt", session="s1", zeit_ms=1000)
        self.result("a1", "kaputt", "FAILED", zeit_ms=1000)
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        nach = hashlib.sha256(self.si_pfad.read_bytes()).hexdigest()
        self.assertEqual(vor, nach)


class FallenBeiDerMessung(Basis):
    """Die Fälle, in denen ein naheliegender Fehler falsche Ergebnisse gäbe."""

    def test_abgebrochene_und_cancelled_und_laufende_und_timeout_sind_keine_fehlschlaege(self):
        s = "s1"
        self.start("a1", "t-abbruch", session=s, zeit_ms=1000)
        self.end("a1", "t-abbruch", "abgebrochen", dauer_s=5, zeit_ms=1000)
        self.start("a2", "t-cancelled", session=s, zeit_ms=2000)
        self.result("a2", "t-cancelled", "CANCELLED", zeit_ms=2000)
        self.start("a3", "t-timeout", session=s, zeit_ms=3000)
        self.result("a3", "t-timeout", "TIMEOUT", zeit_ms=3000)
        self.start("a4", "t-laeuft", session=s, zeit_ms=4000, pid=self.lebende_pid())
        # nur „Gescheiterte Läufe (0)" — und kein Trigger durch die Fehlschlagsliste.
        # (verlorene_worker_zeit kann durch die Beendeten >10 % werden; das ist eine
        # verfehlte Zielwert, kein Fehlschlag — mit --nur-messen prüfen wir die Liste.)
        rc, out, err = self.improve(["--session", s, "--nur-messen"])
        self.assertEqual(rc, 0, err)
        ab = self.abgleich(s)
        self.assertIn("Gescheiterte Läufe (0)", ab)
        self.assertFalse(self.orchestriert())
        # und der Auslöser zählt nichts davon
        self.assertIsNone(verbessern.ausloeser(s))

    def test_selbstauswertung_zaehlt_nirgends_mit(self):
        s = "s1"
        # Gescheiterte Selbstauswertungs-Läufe: zählen in Abgleich, Auftrag und Auslöser nicht
        self.start("a1", "selbstauswertung", session=s, zeit_ms=1000)
        self.result("a1", "selbstauswertung", "FAILED", zeit_ms=1000)
        self.start("a2", "selbstauswertung", session=s, zeit_ms=2000)
        self.result("a2", "selbstauswertung", "BLOCKED", zeit_ms=2000)
        # ein sauberer ganz normaler Lauf derselben Session
        self.start("a3", "taskA", session=s, zeit_ms=3000)
        self.end("a3", "taskA", "DONE", dauer_s=10, zeit_ms=3000)
        self.result("a3", "taskA", "DONE", "ok", zeit_ms=3000)
        rc, out, err = self.improve(["--session", s])
        self.assertEqual(rc, 0, err)
        self.assertIn("nichts zu verbessern", out)
        self.assertIn("Gescheiterte Läufe (0)", self.abgleich(s))
        self.assertFalse(self.orchestriert())
        self.assertIsNone(verbessern.ausloeser(s))

    def test_ausloeser_ab_zwei_unterschiedlichen_gescheiterten_tasks(self):
        s = "s1"
        self.start("a1", "taskA", session=s, zeit_ms=1000)
        self.result("a1", "taskA", "FAILED", zeit_ms=1000)
        self.assertIsNone(verbessern.ausloeser(s), "ein Task ist noch kein Auslöser")
        self.start("a2", "taskB", session=s, zeit_ms=2000)
        self.result("a2", "taskB", "BLOCKED", zeit_ms=2000)
        satz = verbessern.ausloeser(s)
        self.assertIsNotNone(satz)
        self.assertIn("taskA", satz)
        self.assertIn("taskB", satz)
        self.assertIn(satz and "2 Tasks dieser Session sind gescheitert", satz)

    def test_ausloeser_task_mit_spaetem_done_zaehlt_nicht(self):
        s = "s1"
        # taskA: Fehlversuch, dann Nachbesserung DONE (jüngerer Start) → zählt nicht
        self.start("a1", "taskA", session=s, zeit_ms=1000)
        self.result("a1", "taskA", "FAILED", zeit_ms=1000)
        self.start("a2", "taskA", session=s, zeit_ms=5000)
        self.result("a2", "taskA", "DONE", "ok", zeit_ms=5000)
        self.start("a3", "taskB", session=s, zeit_ms=2000)
        self.result("a3", "taskB", "CHECK_FAILED", zeit_ms=2000)
        # nur taskB ist gescheitert → noch kein Auslöser
        self.assertIsNone(verbessern.ausloeser(s))
        self.start("a4", "taskC", session=s, zeit_ms=3000)
        # „abgestürzt" entsteht über eine tote pid, nicht über ein result-Ereignis:
        self._append("a4", "start", "taskC", session=s, versuch=1,
                     pid=self.tote_pid(), zeit_ms=3000)
        self.assertIsNotNone(verbessern.ausloeser(s))

    def test_abgestuerzter_lauf_über_tote_pid_ist_ein_fehlschlag(self):
        s = "s1"
        self._append("a1", "start", "kaputt", session=s, versuch=1,
                     pid=self.tote_pid(), zeit_ms=1000)
        rc, out, err = self.improve(["--session", s])
        self.assertEqual(rc, 0, err)
        self.assertIn("abgestürzt", self.abgleich(s))
        self.assertTrue(self.orchestriert())

    def test_nicht_messbar_ist_weder_erfuellt_noch_verfehlt_und_triggert_nicht(self):
        # Ein DONE ohne Abnahme-Befehl: erster_versuch_abgenommen nicht messbar
        # (Nenner 0); master_token ohne Claude-Protokoll nicht messbar.
        s = "s1"
        self.start("a1", "taskA", session=s, zeit_ms=1000)
        self.end("a1", "taskA", "DONE", dauer_s=10, zeit_ms=1000)
        self.result("a1", "taskA", "DONE", zeit_ms=1000)   # Abnahme „keine"
        rc, out, err = self.improve(["--session", s])
        self.assertEqual(rc, 0, err)
        self.assertIn("nichts zu verbessern", out)   # nicht messbar zählt nicht als verfehlt
        ab = self.abgleich(s)
        statuszeilen = [z for z in ab.splitlines() if z.startswith("| `")]
        self.assertEqual(len(statuszeilen), 4)
        # erster_versuch + master_token sind nicht messbar; nirgends „verfehlt"
        self.assertEqual(len([z for z in statuszeilen
                             if z.endswith("| nicht messbar |")]), 2)
        self.assertNotIn("| verfehlt |", ab)
        self.assertFalse(self.orchestriert())

    def test_abgleich_nennt_pfade_zu_handoff_log_und_auftrag(self):
        os.chdir(self.project)
        self.addCleanup(os.chdir, str(REPO))
        dir_task = self.project / ".orchestra" / "kaputt"
        dir_task.mkdir(parents=True)
        (dir_task / "handoff.md").write_text("H", encoding="utf-8")
        (dir_task / "task.md").write_text("A", encoding="utf-8")
        self.start("a1", "kaputt", session="s1", zeit_ms=1000, projekt=str(self.project))
        self.result("a1", "kaputt", "FAILED", zeit_ms=1000)
        os.chdir("/")   # die Pfade kommen aus dem Lauf, nicht aus dem aktuellen Ordner
        rc, out, err = self.improve(["--session", "s1"])
        self.assertEqual(rc, 0, err)
        ab = self.abgleich("s1")
        self.assertIn(str(dir_task / "handoff.md"), ab)
        self.assertIn(str(dir_task / "task.md"), ab)
        # log.txt gibt es nicht → „fehlt"
        self.assertIn("fehlt", ab)


class AusloeserSchaerfe(Basis):
    """ausloeser(session) isoliert: fremde Sessions und fehlende Session zählen nicht."""

    def test_andere_session_wird_nicht_mit_gezaehlt(self):
        self.start("a1", "taskA", session="s1", zeit_ms=1000)
        self.result("a1", "taskA", "FAILED", zeit_ms=1000)
        self.start("a2", "taskB", session="s2", zeit_ms=2000)
        self.result("a2", "taskB", "FAILED", zeit_ms=2000)
        self.assertIsNone(verbessern.ausloeser("s1"))
        self.assertIsNone(verbessern.ausloeser(None))
        self.assertIsNone(verbessern.ausloeser("s-gibt-es-nicht"))


if __name__ == "__main__":
    unittest.main(verbosity=2)