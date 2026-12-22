"""Abhängigkeiten (--after), Abbruch (cancel), Status und Zeitlimit von `orchestra run`.

Die Klassen sind unabhängig und lassen sich gleichzeitig ausführen, z. B. `python3 -m unittest tests.test_ablauf.Kette`."""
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
from ablauf import gehoert_zu

# Verhalten je Task-Name: lang* hängt, kurz* braucht 3 s, krach* stürzt ab, alles andere ist sofort fertig.
OPENCODE = r'''#!/bin/bash
t=$(printf '%s\n' "$@" | grep task.md | head -1); t=$(basename "$(dirname "$t")")
case $t in lang*) sleep 47;; kurz*) sleep 3;; krach*) echo "Error: Compaction summary reached the output token limit"; exit 1;; esac
date +%s.%N > "$t.txt"; echo "ORCHESTRA_DONE $t"
'''


class Basis(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        opencode = self.t / "home" / ".local" / "bin" / "opencode"
        opencode.parent.mkdir(parents=True)
        opencode.write_text(OPENCODE)
        opencode.chmod(0o755)
        self.p = self.projekt("proj")
        self.env = dict(os.environ, HOME=str(self.t / "home"), ORCHESTRA_STATE_DIR=str(self.t / "state"),
                        ORCHESTRA_ENV="/dev/null", HERDR_ENV="0", ORCHESTRA_POLL="1", ORCHESTRA_MAX_WORKERS="1")

    def projekt(self, name):
        p = self.t / name
        p.mkdir()
        subprocess.run(["git", "init", "-q", str(p)], check=True)
        return p

    def run_(self, task, *args, cwd=None):
        p = subprocess.Popen([ORCHESTRA, "run", "coder", task, "x", *args], cwd=cwd or self.p, env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        return p

    def ende(self, p):
        return p.communicate(timeout=50)[0], p.returncode

    def cli(self, *args, cwd=None):
        r = subprocess.run([ORCHESTRA, *args], cwd=cwd or self.p, env=self.env, capture_output=True, text=True)
        return r.stdout + r.stderr, r.returncode

    def warte_status(self, task, text, sekunden=15):
        ende = time.monotonic() + sekunden
        while time.monotonic() < ende:
            zeile = next((z for z in self.cli("status")[0].splitlines() if z.split()[:1] == [task]), "")
            if text in zeile:
                return
            time.sleep(0.2)
        self.fail(f"{task}: {text!r} nicht erreicht, zuletzt {zeile!r}")


class Kette(Basis):
    def test_nachfolger_startet_erst_nach_der_abnahme(self):
        a = self.run_("kurz1", "--check", "sleep 2; date +%s.%N > ende1")
        self.warte_status("kurz1", "läuft")
        b = self.run_("ok", "--after", "kurz1")
        self.warte_status("ok", "auf kurz1")
        self.assertEqual(self.ende(a)[1], 0)
        self.assertEqual(self.ende(b)[1], 0)
        self.assertGreater(float((self.p / "ok.txt").read_text()), float((self.p / "ende1").read_text()))

    def test_gescheiterter_vorgaenger_ueberspringt_die_ganze_kette(self):
        self.assertEqual(self.ende(self.run_("krach", "--retries", "0"))[1], 1)
        text, rc = self.ende(self.run_("n1", "--after", "krach"))
        self.assertEqual((text.splitlines()[0], rc), ("ORCHESTRA_SKIPPED n1", 6))
        self.assertIn("krach endete mit FAILED", text)
        self.assertEqual(self.ende(self.run_("n2", "--after", "n1"))[1], 6)
        self.assertFalse((self.p / "n1.txt").exists())

    def test_unbekannter_vorgaenger_und_selbstbezug(self):
        self.assertEqual(self.ende(self.run_("a", "--after", "gibtsnicht"))[1], 2)
        self.assertEqual(self.ende(self.run_("b", "--after", "b"))[1], 2)


class Abbruch(Basis):
    def test_laufender_worker(self):
        a = self.run_("lang1")
        self.warte_status("lang1", "läuft")
        b = self.run_("n", "--after", "lang1")
        self.warte_status("n", "auf lang1")
        self.assertIn("läuft schon", self.ende(self.run_("lang1"))[0])
        time.sleep(1)
        self.assertEqual(self.cli("cancel", "lang1")[1], 0)
        self.assertEqual(self.ende(a), ("ORCHESTRA_CANCELLED lang1\n", 5))
        self.assertEqual(self.ende(b)[1], 6)
        time.sleep(0.5)
        rest = subprocess.run(["pgrep", "-f", str(self.t)], capture_output=True, text=True).stdout.split()
        self.assertEqual(rest, [], "Prozesse des abgebrochenen Laufs leben noch")
        self.assertIn("CANCELLED", self.cli("stats")[0])
        text, rc = self.cli("cancel", "lang1")
        self.assertEqual(rc, 1)
        self.assertIn("läuft nicht", text)
        self.assertEqual(self.cli("cancel", "gibtsnicht")[1], 1)

    def test_fremde_pid_wird_nicht_als_eigene_erkannt(self):
        self.assertFalse(gehoert_zu(os.getpid(), "run_worker.py", "t", str(self.p)))
        self.assertFalse(gehoert_zu(None, "run_worker.py", "t", str(self.p)))


class AbbruchAbnahme(Basis):
    def test_abnahme_endet_samt_kindprozess(self):
        a = self.run_("ok", "--check", "sleep 53")
        self.warte_status("ok", "Abnahme")
        self.assertEqual(self.cli("cancel", "ok")[1], 0)
        self.assertEqual(self.ende(a)[1], 5)
        time.sleep(0.3)
        self.assertNotEqual(subprocess.run(["pgrep", "-xf", "sleep 53"], capture_output=True).returncode, 0)


class Belege(Basis):
    def test_voriges_log_bleibt_und_ursache_steht_im_protokoll(self):
        self.ende(self.run_("krach", "--retries", "1"))   # Absturz, ein Neustart
        d = self.p / ".orchestra" / "krach"
        self.assertIn("Compaction summary", (d / "log-vorher.txt").read_text())
        self.assertEqual(self.cli("stats")[0].count("FAILED (zusammenfassung_zu_lang)"), 2)


class Ergebnisdatei(Basis):
    def test_fehlende_datei_ist_eine_gescheiterte_abnahme(self):
        text, rc = self.ende(self.run_("ok", "--output", "mein bericht.md", "--retries", "0"))
        self.assertEqual(rc, 3)
        self.assertIn("Ergebnisdatei fehlt oder ist leer: " + str(self.p / "mein bericht.md"), text)

    def test_vorhandene_datei_und_eigene_abnahme(self):
        self.assertEqual(self.ende(self.run_("ok", "--output", "ok.txt"))[1], 0)   # schreibt das Schein-opencode
        self.assertEqual(self.ende(self.run_("ok", "--output", "ok.txt", "--check", "false", "--retries", "0"))[1], 3)


class Platz(Basis):
    def test_warten_auf_den_platz_verbraucht_kein_zeitlimit_und_ist_abbrechbar(self):
        anderes = self.projekt("proj2")
        lang = self.run_("lang", cwd=anderes)
        time.sleep(1)
        warten = self.run_("ok", "--timeout", "4")
        self.warte_status("ok", "Worker-Platz")
        time.sleep(5)
        self.assertIsNone(warten.poll())
        weg = self.run_("weg")
        self.warte_status("weg", "Platz im Projekt")
        self.assertEqual(self.cli("cancel", "weg")[1], 0)
        self.assertEqual(self.ende(weg)[1], 5)
        self.assertEqual(self.cli("cancel", "lang", cwd=anderes)[1], 0)
        self.assertEqual(self.ende(lang)[1], 5)
        self.assertEqual(self.ende(warten)[1], 0)


class StatusOhneRunJson(Basis):
    """Läufe ohne run.json: direkt mit `orchestra worker` gestartet oder von vor dessen Einführung."""

    def lege_an(self, task, log=None, pid="999999999", handoff="in Arbeit"):
        d = self.p / ".orchestra" / task
        d.mkdir(parents=True)
        (d / "handoff.md").write_text(f"# {task} — Status: {handoff}\n")
        if pid is not None:
            (d / "pid").write_text(pid + "\n")
        if log is not None:
            (d / "log.txt").write_text(log)

    def zeile(self, task):
        aus, code = self.cli("status")
        self.assertEqual(code, 0, aus)
        return next(z.split(None, 1)[1] for z in aus.splitlines() if z.split()[:1] == [task])

    def test_abschlussmeldung_im_log_geht_vor_handoff(self):
        self.lege_an("grenze", "orchestra: 6 Komprimierungen\nORCHESTRA_BLOCKED grenze\n")
        self.lege_an("gut", "ORCHESTRA_DONE gut\n")
        self.lege_an("zuletzt", "ORCHESTRA_DONE zuletzt\nORCHESTRA_BLOCKED zuletzt\n")
        self.assertEqual(self.zeile("grenze"), "BLOCKED")
        self.assertEqual(self.zeile("gut"), "DONE")
        self.assertEqual(self.zeile("zuletzt"), "BLOCKED")

    def test_toter_prozess_ohne_meldung_ist_nicht_in_arbeit(self):
        self.lege_an("tot", "Error: abgestürzt\n")
        self.lege_an("ohnelog")
        self.lege_an("fremd", "", pid=str(os.getpid()))   # pid inzwischen von einem anderen Prozess benutzt
        for task in ("tot", "ohnelog", "fremd"):
            self.assertEqual(self.zeile(task), "beendet ohne Abschlussmeldung")

    def test_ohne_pid_bleibt_der_handoff(self):
        self.lege_an("nurhandoff", pid=None, handoff="fertig")
        self.assertEqual(self.zeile("nurhandoff"), "Status: fertig")

    def test_direkt_gestarteter_worker(self):
        aus, code = self.cli("worker", "coder", "direkt", "x")
        self.assertEqual(code, 0, aus)
        self.assertFalse((self.p / ".orchestra" / "direkt" / "run.json").exists())
        self.warte_status("direkt", "DONE")


class Hilfe(Basis):
    def test_hilfe_ist_erfolg_unbekannter_befehl_nicht(self):
        for option in ("--help", "-h"):
            aus, code = self.cli(option)
            self.assertEqual(code, 0)
            self.assertIn("orchestra stats", aus)
        aus, code = self.cli("gibtsnicht")
        self.assertEqual(code, 1)
        self.assertIn("orchestra stats", aus)


if __name__ == "__main__":
    unittest.main()
