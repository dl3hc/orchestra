"""Tests für das Laufprotokoll (Task t1b-tests).

Prüfen: tools/laufprotokoll.py (Anhängen, Zusammenführen zu Versuchen, Kennzahlen,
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
import laufprotokoll  # noqa: E402  (In-Process-Tests für reine Funktionen)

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


class Basis(unittest.TestCase):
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
        self._gestartet = []   # Popen-Objekte, die am Ende sichert getötet werden

    def tearDown(self):
        # Alle gestarteten Aufsichtsprozesse beendet machen (pid-Dateien), dann aufräumen.
        for pid in self._pid_dateien():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        for proc in self._gestartet:
            try:
                proc.kill()
                proc.wait(timeout=10)
            except Exception:
                pass
        # State-Ordner ggf. zurück machbar machen (Fall 7 chmod-tet ihn)
        for pfad in (self.state, self.state / "slots"):
            try:
                os.chmod(pfad, 0o755)
            except OSError:
                pass

    def env(self, **ueber) -> dict:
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
        e.pop("ORCHESTRA_VERSUCH", None)
        e.update(ueber)
        return e

    def orchestra(self, *args, env=None, timeout=180) -> subprocess.CompletedProcess:
        return subprocess.run([ORCHESTRA, *args], cwd=self.project, env=env or self.env(),
                              capture_output=True, text=True, timeout=timeout)

    def _pid_dateien(self):
        pids = []
        for pfad in self.project.glob(".orchestra/*/pid"):
            try:
                pids.append(int(pfad.read_text().strip()))
            except (OSError, ValueError):
                pass
        return pids

    def warte_auf_pid_datei(self, task, timeout=30):
        """Auf die pid-Datei eines Arbeiters warten; Rückgabe: pid."""
        ende = time.monotonic() + timeout
        pfad = self.project / ".orchestra" / task / "pid"
        while time.monotonic() < ende:
            try:
                return int(pfad.read_text().strip())
            except (OSError, ValueError):
                time.sleep(0.05)
        self.fail(f"keine pid-Datei für {task} nach {timeout} s")

    def events(self):
        """(Ereignisse, korrupte Zeilen) aus dem echten Protokoll (In-Process)."""
        return laufprotokoll.lies(str(self.state))

    def versuche(self):
        return laufprotokoll.vereinige(self.events()[0])

    def stats_json(self, session=None, env=None):
        args = ["stats", "--json"]
        if session:
            args += ["--session", session]
        r = self.orchestra(*args, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)


class Fall1und2OrchestrierterLauf(Basis):

    def test_fall1_run_mit_nachbesserung(self):
        """Zwei Versuche: erst DONE mit fehlgeschlagener Abnahme, dann DONE/ok."""
        env = self.env(FAKE_MODE="checkfail-once")
        r = self.orchestra("run", "coder", "t1", "Auftrag t1",
                           "--check", 'test ! -f "$CHECK_FAIL_FILE"', env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("ORCHESTRA_DONE t1"), r.stdout[:200])

        versuche = self.versuche()
        self.assertEqual(len(versuche), 2)
        je_versuch = {v["versuch"]: v for v in versuche}
        self.assertEqual(sorted(je_versuch), [1, 2])
        for v in je_versuch.values():
            self.assertEqual(v["worker_status"], "DONE")
            self.assertEqual(v["result_status"], "DONE")
        self.assertEqual(je_versuch[1]["abnahme"], "fehler")
        self.assertEqual(je_versuch[2]["abnahme"], "ok")
        # je genau ein start/end/result pro Versuch
        for v in je_versuch.values():
            self.assertTrue(v.get("hat_end") and v.get("hat_result"))
        self.assertEqual(self.ereignis_anzahl("result"), 2)

    def test_fall2_run_mit_absturz_und_retries_eins(self):
        """Zwei Versuche FAILED (crash + --retries 1), je genau einmal aufgeführt."""
        env = self.env(FAKE_MODE="crash")
        r = self.orchestra("run", "coder", "t2", "Auftrag t2",
                           "--retries", "1", env=env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("ORCHESTRA_FAILED t2"), r.stdout[:200])

        versuche = self.versuche()
        self.assertEqual(len(versuche), 2)
        je_versuch = {v["versuch"]: v for v in versuche}
        self.assertEqual(sorted(je_versuch), [1, 2])
        for v in je_versuch.values():
            self.assertEqual(v["worker_status"], "FAILED")
            self.assertEqual(v["result_status"], "FAILED")
            self.assertEqual(v["abnahme"], "keine")
        # je genau einmal: pro Versuch genau ein start, end und result
        self.assertEqual(self.ereignis_anzahl("start"), 2)
        self.assertEqual(self.ereignis_anzahl("end"), 2)
        self.assertEqual(self.ereignis_anzahl("result"), 2)

    def ereignis_anzahl(self, art):
        return sum(1 for ev in self.events()[0] if ev.get("event") == art)


class Fall3WorkerDirekt(Basis):

    def test_fall3_worker_direkt(self):
        """`orchestra worker` ohne Bericht: Status DONE, Abnahme keine, nicht als verloren."""
        env = self.env(FAKE_MODE="done")
        r = self.orchestra("worker", "coder", "t3", "Auftrag t3", env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        versuche = self.versuche()
        self.assertEqual(len(versuche), 1)
        v = versuche[0]
        self.assertEqual(v["worker_status"], "DONE")
        self.assertIsNone(v.get("result_status"))      # kein `result`-Ereignis (kein run_report)
        self.assertNotIn("abnahme", v)
        self.assertEqual(v["versuch"], 1)

        # Kennzahlen: DONE → zählt nicht als verlorene Worker-Zeit; Abnahme „keine“.
        data = self.stats_json()
        vwz = data["kennzahlen"]["verlorene_worker_zeit"]
        self.assertEqual(vwz["laeufe"], 0)
        self.assertEqual(vwz["wert"], 0)
        r_text = self.orchestra("stats", env=env, timeout=60)
        self.assertEqual(r_text.returncode, 0, r_text.stderr)
        self.assertIn("Abnahme keine", r_text.stdout)
        self.assertIn("0 Läufe ohne DONE", r_text.stdout)


class Fall4Sigterm(Basis):

    def warte_auf_beendigung(self, pid, timeout=30):
        ende = time.monotonic() + timeout
        while time.monotonic() < ende:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            time.sleep(0.05)
        return False

    def test_fall4a_sigterm_waehrend_des_laufs(self):
        """SIGTERM an den Aufsicht while er opencode beaufsichtigt: genau ein Versuch, abgebrochen."""
        env = self.env(FAKE_MODE="hang")
        p = subprocess.Popen([ORCHESTRA, "worker", "coder", "t4a", "Auftrag t4a"],
                             cwd=self.project, env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._gestartet.append(p)
        pid = self.warte_auf_pid_datei("t4a")
        time.sleep(1.0)   # Signal-Handler in run_worker ist registriert (pid-Datei vorher!)
        os.kill(pid, signal.SIGTERM)
        self.assertTrue(self.warte_auf_beendigung(pid), "run_worker lief nach SIGTERM weiter")
        p.wait(timeout=30)

        versuche = self.versuche()
        self.assertEqual(len(versuche), 1)
        v = versuche[0]
        self.assertEqual(v["worker_status"], "abgebrochen")
        self.assertEqual(v["versuch"], 1)
        self.assertEqual(self.ereignis_anzahl_versuch(v["id"], "end"), 1)

    def test_fall4b_sigterm_beim_warten_auf_platz(self):
        """SIGTERM an einen Worker, der auf einen freien Platz wartet: abgebrochen, ein Versuch."""
        env = self.env(FAKE_MODE="hang")
        p_a = subprocess.Popen([ORCHESTRA, "worker", "coder", "t4a", "Auftrag a"],
                               cwd=self.project, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._gestartet.append(p_a)
        pid_a = self.warte_auf_pid_datei("t4a")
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
        self._gestartet.append(p_b)
        pid_b = self.warte_auf_pid_datei("t4b")
        time.sleep(1.0)   # B wartet jetzt auf den Slot von A
        os.kill(pid_b, signal.SIGTERM)
        self.assertTrue(self.warte_auf_beendigung(pid_b), "B lief nach SIGTERM weiter")
        p_b.wait(timeout=30)

        versuche_b = [v for v in self.versuche() if v.get("task") == "t4b"]
        self.assertEqual(len(versuche_b), 1)
        self.assertEqual(versuche_b[0]["worker_status"], "abgebrochen")
        self.assertEqual(versuche_b[0]["versuch"], 1)

        # A läuft noch (hält den Slot) und wird ebenfalls beendet: auch das ist ein abgebrochener Versuch.
        os.kill(pid_a, signal.SIGTERM)
        self.assertTrue(self.warte_auf_beendigung(pid_a), "A lief nach SIGTERM weiter")
        p_a.wait(timeout=30)
        versuche_a = [v for v in self.versuche() if v.get("task") == "t4a"]
        self.assertEqual(len(versuche_a), 1)
        self.assertEqual(versuche_a[0]["worker_status"], "abgebrochen")

    def ereignis_anzahl_versuch(self, lauf_id, art):
        return sum(1 for ev in self.events()[0]
                   if ev.get("id") == lauf_id and ev.get("event") == art)


class Fall5StartOhneEnd(Basis):
    """`start`-Ereignis ohne `end`: Status folgt dem Lebenszeichen der pid."""

    def test_fall5_lebende_pid_ist_laeuft(self):
        p = subprocess.Popen(["sleep", "30"])
        self.addCleanup(p.kill)
        self.addCleanup(p.wait)
        ev = dict(laufprotokoll.ereignis("lauf-lebt", "start", "t5"),
                  pid=p.pid, session=None, versuch=1)
        self.assertTrue(laufprotokoll.append(str(self.state), ev))
        v = {x["id"]: x for x in laufprotokoll.vereinige(self.events()[0])}
        self.assertEqual(v["lauf-lebt"]["status"], "läuft")
        self.assertNotIn("worker_status", v["lauf-lebt"])
        p.kill()
        p.wait(timeout=10)
        v = {x["id"]: x for x in laufprotokoll.vereinige(self.events()[0])}
        self.assertEqual(v["lauf-lebt"]["status"], "abgestürzt")

    def test_fall5_tote_pid_ist_abgestuerzt(self):
        p = subprocess.Popen(["true"])
        p.wait(timeout=10)
        ev = dict(laufprotokoll.ereignis("lauf-tot", "start", "t5"),
                  pid=p.pid, session=None, versuch=1)
        self.assertTrue(laufprotokoll.append(str(self.state), ev))
        v = {x["id"]: x for x in laufprotokoll.vereinige(self.events()[0])}
        self.assertEqual(v["lauf-tot"]["status"], "abgestürzt")


class Fall6KaputteZeilenUndLeeresProtokoll(Basis):

    def test_fall6_kaputte_zeile_gezaehlt_und_uebersprungen(self):
        """Eine kaputte Zeile wird gezählt und übersprungen, gültige Zeilen bleiben."""
        pfad = self.state / laufprotokoll.LOG_NAME
        gut = json.dumps(laufprotokoll.ereignis("id-1", "start", "t6"))
        pfad.write_text(gut + "\n"          # gültig
                       + "kein json\n"       # kaputt → zählt
                       + "[1, 2, 3]\n"      # gültiges JSON, aber kein Objekt → zählt als kaputt
                       + "\n",               # leer → wird übersprungen, nicht gezählt
                       encoding="utf-8")
        ereignisse, korrupt = laufprotokoll.lies(str(self.state))
        self.assertEqual(korrupt, 2)
        self.assertEqual(len(ereignisse), 1)
        self.assertEqual(ereignisse[0]["id"], "id-1")
        # CLI zeigt die Zählung, bricht aber nicht ab
        r = self.orchestra("stats", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2 beschädigte Zeilen übersprungen", r.stdout)
        self.assertIn("id-1", r.stdout + json.dumps(self.stats_json()))

    def test_fall6_leeres_protokoll_ist_nicht_messbar(self):
        """Leeres/fehlendes Protokoll: keine Läufe, alle Kennzahlen nicht messbar/null."""
        # erst ohne Datei, dann mit leerer Datei — beide Male dasselbe Bild
        for inhalt in (None, ""):
            with self.subTest(inhalt=inhalt):
                pfad = self.state / laufprotokoll.LOG_NAME
                if inhalt is None:
                    pfad.unlink(missing_ok=True)
                else:
                    pfad.write_text("", encoding="utf-8")
                r = self.orchestra("stats", timeout=60)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("(keine Läufe aufgezeichnet)", r.stdout)
                # alle vier Kennzahlenzeilen sagen „nicht messbar“
                self.assertEqual(sum("nicht messbar" in z for z in r.stdout.splitlines()), 4)
                data = self.stats_json()
                self.assertEqual(data["versuche"], [])
                self.assertEqual(data["korrupte_zeilen"], 0)
                kennz = data["kennzahlen"]
                self.assertEqual(kennz["versuche"], 0)
                self.assertIsNone(kennz["erster_versuch_abgenommen"]["wert"])
                self.assertIsNone(kennz["verlorene_worker_zeit"]["wert"])
                self.assertIsNone(kennz["master_token_je_auftrag"]["wert"])


class Fall7OrdnerNichtBeschreibbar(Basis):

    def test_fall7_protokollordner_nicht_schreibbar(self):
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
        self.assertFalse((self.state / laufprotokoll.LOG_NAME).exists())
        self.assertFalse((self.state / laufprotokoll.LOCK_NAME).exists())
        # stats liest unverändert: 0 Versuche, nicht messbar
        data = self.stats_json(env=env)
        self.assertEqual(data["versuche"], [])
        self.assertIsNone(data["kennzahlen"]["erster_versuch_abgenommen"]["wert"])


class Fall8Aufraeumen(Basis):

    def test_fall8_90_tage_weg_juengere_und_kaputte_bleiben_paralleler_appender(self):
        """`aufraeumen`: Einträge über 90 Tage weg, jüngere + kaputte Zeilen bleiben;
        gleichzeitig anhängende Prozesse verlieren keine Zeile."""
        jetzt = int(time.time() * 1000)
        alt_ms = jetzt - 91 * 86400 * 1000          # 91 Tage her → muss weg
        pfad = self.state / laufprotokoll.LOG_NAME
        alt = dict(laufprotokoll.ereignis("alt-id", "start", "t8"), zeit_ms=alt_ms, zeit=None)
        pfad.write_text(json.dumps(alt) + "\n"
                       + "kaputte zeile\n"           # ohne Datum → bleibt immer liegen
                       + json.dumps(laufprotokoll.ereignis("neu-id", "start", "t8")) + "\n",
                       encoding="utf-8")

        # Paralleler Appender: 30 neue Ereignisse (alle „jetzt“ → dürfen nie verloren gehen)
        skript = (f"import sys, time; sys.path.insert(0, {str(REPO / 'tools')!r});"
                  " import laufprotokoll\n"
                  f"for i in range(30):\n"
                  f"    assert laufprotokoll.append({str(self.state)!r},"
                  " laufprotokoll.ereignis(f'app-{i}', 'start', 't8'))\n"
                  "    time.sleep(0.02)\n")
        p = subprocess.Popen([sys.executable, "-c", skript],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self._gestartet.append(p)
        entfernt = 0
        while p.poll() is None:
            entfernt += laufprotokoll.aufraeumen(str(self.state))
            time.sleep(0.02)
        stdout, stderr = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, stderr)
        entfernt += laufprotokoll.aufraeumen(str(self.state))

        # Genau der alte Eintrag ist removed; alle 30 ángfügten + der junge sind drin
        self.assertEqual(entfernt, 1)
        ereignisse, korrupt = laufprotokoll.lies(str(self.state))
        ids = {ev.get("id") for ev in ereignisse}
        self.assertEqual(len(ids), 31)
        self.assertNotIn("alt-id", ids)
        self.assertIn("neu-id", ids)
        for i in range(30):
            self.assertIn(f"app-{i}", ids)
        self.assertEqual(korrupt, 1)                 # kaputte Zeile hat den Cleanup überlebt


class Fall9MasterToken(Basis):

    SESSEL = "sess-xyz-123"

    def test_fall9_master_token_ueber_projektordner_grenzen_weg(self):
        """Session-Log eines anderen Projektordners wird gefunden; Summe / abgeschlossene
        Aufträge; zwei überlappende Aufträge zählen die Token nicht doppelt."""
        # Schein-Claude-Protokoll unter einem Projektordner, der nichts mit dem Task zu tun hat
        ordner = self.home / ".claude" / "projects" / "ander-proj"
        ordner.mkdir(parents=True)

        def zeile(mid, inp, cache_create, cache_read):
            return json.dumps({"type": "assistant",
                              "message": {"id": mid,
                                          "usage": {"input_tokens": inp,
                                                  "cache_creation_input_tokens": cache_create,
                                                  "cache_read_input_tokens": cache_read,
                                                  "output_tokens": 7}},
                              "timestamp": "2026-01-01T00:00:00Z"})
        zeilen = [zeile("m1", 100, 50, 1000),
                  zeile("m1", 100, 50, 1000),       # gleiche message.id → zählt nur einmal
                  zeile("m2", 200, 0, 300),
                  json.dumps({"type": "user", "message": {"id": "m3",
                                                          "usage": {"input_tokens": 9999}}}),
                  "kaputte zeile\n"]
        (ordner / f"{self.SESSEL}.jsonl").write_text("\n".join(zeilen) + "\n", encoding="utf-8")
        # gesamt = (100+50) + 1000 (m1) + (200+0) + 300 (m2) = 1650; output zählt nicht mit

        # Zwei zeitlich überlappende Aufträge mit derselben Session
        env = self.env(FAKE_MODE="done", CLAUDE_CODE_SESSION_ID=self.SESSEL,
                       ORCHESTRA_MAX_WORKERS="2")
        p_a = subprocess.Popen([ORCHESTRA, "run", "coder", "t9a", "Auftrag t9a"],
                               cwd=self.project, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        p_b = subprocess.Popen([ORCHESTRA, "run", "coder", "t9b", "Auftrag t9b"],
                               cwd=self.project, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._gestartet += [p_a, p_b]
        self.assertEqual(p_a.wait(timeout=120), 0)
        self.assertEqual(p_b.wait(timeout=120), 0)

        data = self.stats_json(session=self.SESSEL, env=env)
        # Beide Aufträge sind der Session zugeordnet und abgeschlossen
        self.assertEqual({v["task"] for v in data["versuche"]}, {"t9a", "t9b"})
        mt = data["kennzahlen"]["master_token_je_auftrag"]
        self.assertIsNone(mt["grund"])
        self.assertEqual(mt["abgeschlossene_auftraege"], 2)
        self.assertEqual(mt["token_gesamt"], 1650)   # nicht 2×1650 → keine Doppelzählung
        self.assertEqual(mt["wert"], 825.0)          # Summe geteilt durch abgeschlossene Aufträge

        # Ohne --session: kein Master-Log → nicht messbar (null, nicht 0)
        data_ohne = self.stats_json(env=env)
        self.assertIsNone(data_ohne["kennzahlen"]["master_token_je_auftrag"]["wert"])


class Fall10QuoteErsterVersuch(Basis):

    def test_fall10_blocked_zaehlt_im_nenner_done_ohne_abnahme_nicht(self):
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
        q = data["kennzahlen"]["erster_versuch_abgenommen"]
        self.assertEqual(q["nenner"], 2)            # BLOCKED + DONE/ok — aber nicht DONE/„keine“
        self.assertEqual(q["zaehler"], 1)           # nur das DONE mit ok
        self.assertAlmostEqual(q["wert"], 0.5)
        rt = self.orchestra("stats", timeout=60)
        self.assertIn("Anteil beim ersten Versuch abgenommen: 1 von 2 (50 %)", rt.stdout)


class Fall11TaskFilter(Basis):
    """`orchestra stats --task <name>`: exakter Namensvergleich nach dem Zusammenführen,
    UND mit --session, ohne Projektfilter; mit --task nie master_token_je_auftrag."""

    SESSEL = "sess-task-filter"

    def schreibe_versuch(self, task, session=None, versuch=1, status="DONE",
                          abnahme="ok", dauer=5.0, projekt="proj-a", lauf_id=None):
        """Ein vollständiges Ereignis-Set (start/end/result) direkt ins Protokoll schreiben."""
        vid = lauf_id or f"lauf-{task}-{versuch}-{session or 'ohne'}"
        felder = {"session": session, "versuch": versuch, "projekt": projekt}
        evs = [dict(laufprotokoll.ereignis(vid, "start", task), **felder),
               dict(laufprotokoll.ereignis(vid, "end", task), **felder,
                    status=status, dauer_s=dauer),
               dict(laufprotokoll.ereignis(vid, "result", task), **felder,
                    status=status, abnahme=abnahme)]
        for ev in evs:
            self.assertTrue(laufprotokoll.append(str(self.state), ev))

    def test_task_filter_exakter_name_ohne_teiltreffer(self):
        """`--task t1` zeigt nur den Task t1, nicht t1-api; ohne Filter bleibt alles sichtbar."""
        self.schreibe_versuch("t1", session="s1")
        self.schreibe_versuch("t1-api", session="s2")
        self.schreibe_versuch("t2", session="s1")

        data = self.stats_json()  # ohne --task: unverändert alle drei
        self.assertEqual({v["task"] for v in data["versuche"]}, {"t1", "t1-api", "t2"})

        for args, erwartet in [(["--task", "t1"], {"t1"}),
                               (["--task", "t1-api"], {"t1-api"}),
                               (["--task", "t2"], {"t2"})]:
            with self.subTest(args=args):
                r = self.orchestra("stats", *args, "--json", timeout=60)
                self.assertEqual(r.returncode, 0, r.stderr)
                payload = json.loads(r.stdout)  # stdout bleibt gültiges JSON
                self.assertEqual({v["task"] for v in payload["versuche"]}, erwartet)

        # Textausgabe listet nur den gefilterten Task
        r = self.orchestra("stats", "--task", "t1", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("t1", r.stdout)
        self.assertNotIn("t1-api", r.stdout)

    def test_task_und_session_als_und_in_beliebiger_reihenfolge(self):
        """--task und --session zusammen: UND, in beliebiger Reihenfolge identisch."""
        self.schreibe_versuch("t1", session="s1")
        self.schreibe_versuch("t1", session="s2")
        self.schreibe_versuch("t2", session="s1")

        def filtere(*args):
            r = self.orchestra("stats", *args, "--json", timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)["versuche"]

        je = lambda v: [(x["task"], x.get("session")) for x in v]
        self.assertEqual(je(filtere("--task", "t1", "--session", "s1")), [("t1", "s1")])
        self.assertEqual(je(filtere("--session", "s1", "--task", "t1")), [("t1", "s1")])
        self.assertEqual(je(filtere("--task", "t1", "--session", "s2")), [("t1", "s2")])
        # keine Überschneidung → leer, aber kein Fehler
        self.assertEqual(je(filtere("--task", "t2", "--session", "s2")), [])

    def test_task_filter_ohne_projektfilter_zeigt_alle_projekte(self):
        """Derselbe Task-Name in mehreren Projekten: alle Treffer, kein Projektfilter."""
        self.schreibe_versuch("tx", session="s1", projekt="proj-a", lauf_id="id-a")
        self.schreibe_versuch("tx", session="s2", projekt="proj-b", lauf_id="id-b")

        payload = json.loads(self.orchestra("stats", "--task", "tx", "--json",
                                            timeout=60).stdout)
        self.assertEqual(len(payload["versuche"]), 2)
        self.assertEqual({v["projekt"] for v in payload["versuche"]}, {"proj-a", "proj-b"})

    def test_master_token_mit_task_filter_nicht_messbar(self):
        """Mit --task ist master_token_je_auftrag immer null — auch bei --session und
        vorhandenem Claude-Protokoll (die Session-Token sind keinem Task zuzuordnen)."""
        # Vorlage: DONE/ok-Auftrag der Session, damit die Kennzahl ohne Filter messbar wäre
        self.schreibe_versuch("t1", session=self.SESSEL)
        # Schein-Claude-Protokoll wie in Fall9
        ordner = self.home / ".claude" / "projects" / "ander-proj"
        ordner.mkdir(parents=True)
        zeile = json.dumps({"type": "assistant",
                            "message": {"id": "m1",
                                        "usage": {"input_tokens": 100,
                                                 "cache_creation_input_tokens": 50,
                                                 "cache_read_input_tokens": 1000,
                                                 "output_tokens": 7}},
                            "timestamp": "2026-01-01T00:00:00Z"})
        (ordner / f"{self.SESSEL}.jsonl").write_text(zeile + "\n", encoding="utf-8")

        # Ohne --task: messbar (Beweis, dass das Protokoll gefunden wird)
        ohne = self.stats_json(session=self.SESSEL)
        mt = ohne["kennzahlen"]["master_token_je_auftrag"]
        self.assertIsNotNone(mt["wert"])
        self.assertIsNone(mt["grund"])

        # Mit --task: nie messbar, mit verständlichem Grund — in beiden Filter-Reihenfolgen
        for args in (["--task", "t1", "--session", self.SESSEL],
                     ["--session", self.SESSEL, "--task", "t1"],
                     ["--task", "t1"]):
            with self.subTest(args=args):
                payload = json.loads(self.orchestra("stats", *args, "--json",
                                                    timeout=60).stdout)
                mt = payload["kennzahlen"]["master_token_je_auftrag"]
                self.assertIsNone(mt["wert"])
                self.assertIsNotNone(mt["grund"])
                self.assertIn("Task", mt["grund"])

    def test_kein_treffer_leere_liste_quoten_nicht_messbar_exit_0(self):
        """--task ohne Treffer: leere Liste, Quoten nicht messbar (nie 0 %), Hinweis auf
        stderr mit dem Task-Namen, Exit 0; JSON gültig, Hinweis nicht auf stdout."""
        self.schreibe_versuch("t1", session="s1")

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
        kennz = payload["kennzahlen"]
        self.assertEqual(payload["versuche"], [])
        self.assertEqual(kennz["versuche"], 0)
        self.assertIsNone(kennz["erster_versuch_abgenommen"]["wert"])
        self.assertEqual(kennz["erster_versuch_abgenommen"]["nenner"], 0)
        self.assertIsNone(kennz["blockiert_wegen_komprimierungsgrenze"]["wert"])
        self.assertIsNone(kennz["verlorene_worker_zeit"]["wert"])
        self.assertIsNone(kennz["master_token_je_auftrag"]["wert"])

    def test_task_ohne_wert_exit_2_mit_usage(self):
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


class AbgebrochenZaehltNicht(unittest.TestCase):
    def test_bewusste_abbrueche_in_keiner_quote(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
        import laufprotokoll
        gut = {"id": "1", "task": "a", "versuch": 1, "status": "DONE", "result_status": "DONE", "abnahme": "ok", "dauer_s": 5.0}
        weg = {"id": "2", "task": "b", "versuch": 1, "status": "CANCELLED", "result_status": "CANCELLED", "abnahme": "keine", "dauer_s": 9.0}
        k = laufprotokoll.kennzahlen([gut, weg])
        self.assertEqual(k["erster_versuch_abgenommen"]["wert"], 1.0)
        self.assertEqual(k["blockiert_wegen_komprimierungsgrenze"]["nenner"], 1)
        self.assertEqual(k["verlorene_worker_zeit"]["wert"], 0)
        self.assertIsNone(laufprotokoll.kennzahlen([weg])["verlorene_worker_zeit"]["wert"])


if __name__ == "__main__":
    unittest.main(verbosity=2)