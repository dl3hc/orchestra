"""Tests für tools/einrichten.py (Einrichtung der Nutzer-Konfiguration, Auftrag t6a-init).

Nur unittest, temporäre Dateien und lokale HTTP-Stubs; es wird nichts installiert und nichts
ins echte ~/.config geschrieben. Jeder main()-Aufruf bekommt ein isoliertes env-Dict (jede
ORCHESTRA-*-Umgebungsgröße zeigt auf Testpfade bzw. geschlossene Ports); ist_tty, lies_eingabe,
herdr_im_pfad und grafikspeicher_mib werden ausgetauscht, damit die Tests nie vom echten
Terminal oder echten Diensten abhängen.
"""
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import einrichten  # noqa: E402
import konfig  # noqa: E402


def geschlossener_port():
    """Ein Port auf localhost, auf dem nichts lauscht (zum Prüfen von Unerreichbarkeit)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def starte_ollama_stub():
    """Lokaler HTTP-Server wie Ollama: GET /api/tags, POST /api/show. Rückgabe (modelle, server, base)."""
    modelle = {}  # name -> num_ctx oder None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _sende(self, obj):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.rstrip("/") == "/api/tags":
                self._sende({"models": [{"name": n} for n in modelle]})
            else:
                self.send_error(404)

        def do_POST(self):
            laenge = int(self.headers.get("Content-Length", 0))
            anfrage = json.loads(self.rfile.read(laenge) or b"{}")
            if self.path.rstrip("/") == "/api/show":
                name = anfrage.get("name")
                if name in modelle:
                    ctx = modelle[name]
                    # Wie das echte Ollama: num_ctx steht als Zeile im Textfeld `parameters`.
                    parameter = "temperature 1" + ("" if ctx is None else f"\nnum_ctx                        {ctx}")
                    self._sende({"parameters": parameter})
                else:
                    self.send_error(404)
            else:
                self.send_error(404)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    return modelle, server, base


def starte_dienst_stub():
    """Lokaler HTTP-Server, der jede Anfrage mit 200 beantwortet (für Memory/Suche-Erreichbarkeit)."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _antworte(self):
            body = b"{}"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = _antworte
        do_POST = _antworte

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class EingabeStub:
    """Ersetzt einrichten.lies_eingabe und liefert festgelegte Antworten der Reihe nach.

    Ein Eintrag kann eine Ausnahme sein (z.B. KeyboardInterrupt), die dann raised wird.
    """

    def __init__(self, antworten):
        self.antworten = list(antworten)
        self.gefragt = []

    def __call__(self, text):
        self.gefragt.append(text)
        if not self.antworten:
            raise AssertionError(f"Unerwartete Frage: {text!r}")
        antwort = self.antworten.pop(0)
        if isinstance(antwort, BaseException):
            raise antwort
        return antwort


class EinrichtenTestCase(unittest.TestCase):
    """Gemeinsame Basis: isoliertes env, geschlossene Ports als Standard, kein echtes Terminal."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Alle Dienste-Adressen zeigen auf geschlossene Ports: nie echte Dienste antasten.
        self.env = {
            "ORCHESTRA_ENV": os.path.join(self.tmp.name, "gibt-es-nicht.env"),
            "ORCHESTRA_CONFIG": os.path.join(self.tmp.name, "config.toml"),
            "ORCHESTRA_OLLAMA_URL": f"http://127.0.0.1:{geschlossener_port()}",
            "ORCHESTRA_MEMORY_URL": f"http://127.0.0.1:{geschlossener_port()}/mcp/",
            "SEARXNG_URL": f"http://127.0.0.1:{geschlossener_port()}",
        }
        self.setze_ist_tty(False)
        self.setze_herdr(False)
        self.setze_grafikspeicher(24576)

    # --- Austauschbare Bausteine (deterministisch, unabhängig vom echten Terminal/Rechner) ---

    def setze_ist_tty(self, wert):
        original = einrichten.ist_tty
        self.addCleanup(lambda: setattr(einrichten, "ist_tty", original))
        einrichten.ist_tty = lambda: wert

    def setze_eingabe(self, antworten):
        original = einrichten.lies_eingabe
        self.addCleanup(lambda: setattr(einrichten, "lies_eingabe", original))
        stub = EingabeStub(antworten)
        einrichten.lies_eingabe = stub
        return stub

    def setze_herdr(self, vorhanden):
        original = einrichten.herdr_im_pfad
        self.addCleanup(lambda: setattr(einrichten, "herdr_im_pfad", original))
        einrichten.herdr_im_pfad = lambda: vorhanden

    def setze_grafikspeicher(self, mib):
        original = einrichten.grafikspeicher_mib
        self.addCleanup(lambda: setattr(einrichten, "grafikspeicher_mib", original))
        einrichten.grafikspeicher_mib = lambda: mib

    # --- Hilfsfunktionen ---

    def ausgefuehrt(self, argv, env=None):
        """main() aufrufen, Ausgabe einfangen; Rückgabe (Exit-Code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = einrichten.main(argv, env=self.env if env is None else env)
        return rc, out.getvalue(), err.getvalue()

    def geladene_werte(self):
        """Die geschriebene Datei über konfig.lade() wieder lesen (Herkunft und Prüfung)."""
        return konfig.lade(projekt=None, env=self.env)

    def datei_werte(self):
        """Die geschriebene Datei direkt per tomllib lesen (ohne Umgebungs-Override von lade()).

        Achtung: tomllib legt `workers.model = …` als verschachtelte Tabelle an; der Aufrufer
        greift also über geladen["gruppe"]["schlüssel"] zu, nicht über den flachen Namen.
        """
        with open(self.env["ORCHESTRA_CONFIG"], "rb") as f:
            return tomllib.load(f)


class TestKommandozeile(unittest.TestCase):
    def test_parse_default_ist_mittel_ohne_yes(self):
        self.assertEqual(einrichten._parse([]), (False, "mittel"))
        self.assertEqual(einrichten._parse(["--yes"]), (True, "mittel"))

    def test_parse_profil_namen_inkl_alias(self):
        self.assertEqual(einrichten._parse(["--profil", "klein"])[1], "klein")
        self.assertEqual(einrichten._parse(["--profil", "mittel"])[1], "mittel")
        self.assertEqual(einrichten._parse(["--profil", "groß"])[1], "groß")
        self.assertEqual(einrichten._parse(["--profil", "gross"])[1], "groß")  # ASCII-Schreibweise
        self.assertEqual(einrichten._parse(["--profil=klein"])[1], "klein")

    def test_parse_unbekanntes_argument_oder_profil(self):
        with self.assertRaises(ValueError):
            einrichten._parse(["--quatsch"])
        with self.assertRaises(ValueError):
            einrichten._parse(["--profil", "riesig"])
        with self.assertRaises(ValueError):
            einrichten._parse(["--profil"])  # Wert fehlt

    def test_unbekanntes_argument_liefert_exit_1_und_usage(self):
        # main() scheitert beim Parsen, bevor irgendwo gelesen oder geschrieben wird; env ist egal.
        rc, out, err = _main_einfangen(["--quatsch"], env={})
        self.assertEqual(rc, 1)
        self.assertIn("unbekanntes Argument", err)
        self.assertIn("orchestra init [--yes] [--profil klein|mittel|groß]", err)

    def test_hilfe_nennt_profile_mit_gemessenangabe(self):
        rc, out, err = _main_einfangen(["--help"], env={})
        self.assertEqual(rc, 0)
        usage = out + err
        self.assertIn("32768 — nicht gemessen", usage)
        self.assertIn("131072 — nicht gemessen", usage)
        self.assertIn("65536 — gemessen", usage)
        self.assertIn("--yes", usage)


def _main_einfangen(argv, env):
    """main() mit gegebenem env aufrufen (für reine Kommandozeilen-Tests ohne Dateien)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = einrichten.main(argv, env=env)
    return rc, out.getvalue(), err.getvalue()


class TestOhneTerminal(EinrichtenTestCase):
    """--yes oder kein TTY: nie fragen, Vorschläge übernehmen, vorhandene Datei nur mit --yes."""

    def test_ollama_nicht_erreichbar_behaelt_adresse_und_modell(self):
        rc, out, err = self.ausgefuehrt(["--yes"])
        self.assertEqual(rc, 0)
        # Datei-Inhalt direkt prüfen: lade() lässt die Umgebungsvariablen gewinnen, also nicht dortgegenprüfen.
        datei = self.datei_werte()
        # Bisherige Adresse bleibt, wie gemeldet.
        self.assertEqual(datei["services"]["ollama"], self.env["ORCHESTRA_OLLAMA_URL"])
        self.assertIn("werden behalten", out)
        # workers.model/context stehen auf dem Standardwert -> in der Datei auskommentiert,
        # der wirksame Wert kommt aus dem Standard (ohne Umgebungs-Override nachlesbar).
        with open(self.env["ORCHESTRA_CONFIG"], encoding="utf-8") as fh:
            roh = fh.read()
        aktiv = [zeile for zeile in roh.splitlines() if zeile.startswith("workers.")]
        self.assertEqual(aktiv, [])
        self.assertEqual(self.geladene_werte().werte["workers.model"], "ollama/qwen4_64k:latest")
        # Nicht erreichbare Dienste werden als "none" vorgeschlagen.
        self.assertEqual(datei["services"]["memory"], "none")
        self.assertEqual(datei["services"]["search"], "none")
        # orchestra.env wird niemals angelegt oder geändert.
        self.assertFalse(os.path.exists(self.env["ORCHESTRA_ENV"]))
        # Die erzeugte Datei ist ohne Fehler lesbar.
        self.assertEqual(self.geladene_werte().fehler, [])

    def test_vorhandene_datei_wird_nur_mit_yes_ersetzt_und_gesichert(self):
        pfad = self.env["ORCHESTRA_CONFIG"]
        with open(pfad, "w", encoding="utf-8") as f:
            f.write("workers.max_parallel = 4\n")
        # Ohne Terminal und ohne --yes: abbrechen, nichts ändern.
        rc, out, err = self.ausgefuehrt([])
        self.assertEqual(rc, 1)
        self.assertIn("--yes", err)
        with open(pfad, encoding="utf-8") as f:
            self.assertEqual(f.read(), "workers.max_parallel = 4\n")
        # Mit --yes: ersetzen, alte Fassung als .bak-1.
        rc, _, _ = self.ausgefuehrt(["--yes"])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(pfad + ".bak-1"))
        with open(pfad + ".bak-1", encoding="utf-8") as f:
            self.assertEqual(f.read(), "workers.max_parallel = 4\n")
        # Erneut mit gleichem Profil: Inhalt identisch, keine zweite Sicherung.
        rc, _, _ = self.ausgefuehrt(["--yes"])
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(pfad + ".bak-2"))
        # Anderes Profil ändert den Inhalt -> .bak-2.
        rc, _, _ = self.ausgefuehrt(["--yes", "--profil", "klein"])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(pfad + ".bak-2"))

    def test_nicht_lokaler_ollama_zitiert_lokalen_grafikspeicher_nicht(self):
        self.env["ORCHESTRA_OLLAMA_URL"] = "http://ollama.example.invalid:11434"
        rc, out, err = self.ausgefuehrt(["--yes"])
        self.assertEqual(rc, 0)
        # Keine Aussage über den lokalen Grafikspeicher, dazu ein Hinweis.
        self.assertNotIn("Grafikspeicher (dieser Rechner)", out)
        joined = out + err
        self.assertIn("nicht auf diesen Rechner", joined)

    def test_ausgabe_nennt_pfad_und_naechste_schritte(self):
        rc, out, err = self.ausgefuehrt(["--yes"])
        self.assertEqual(rc, 0)
        self.assertIn(self.env["ORCHESTRA_CONFIG"], out)
        self.assertIn("orchestra config check", out)
        self.assertIn("orchestra config apply", out)


class TestMitOllamaStub(EinrichtenTestCase):
    """Erkennung gegen einen lokalen Ollama-Stub: Modellwahl, Profil-Kontext, Abbruch."""

    def setUp(self):
        super().setUp()
        self.modelle, self.server, self.base = starte_ollama_stub()
        self.addCleanup(self.server.server_close)
        self.env["ORCHESTRA_OLLAMA_URL"] = self.base

    def test_mittel_profilWaehltPassendesModell_und_datei_ist_lesbar(self):
        self.modelle["qwen4:latest"] = 65536
        rc, out, err = self.ausgefuehrt(["--yes"])
        self.assertEqual(rc, 0)
        k = self.geladene_werte()
        self.assertEqual(k.fehler, [])
        self.assertEqual(k.werte["workers.model"], "ollama/qwen4:latest")
        self.assertEqual(k.werte["workers.context"], 65536)
        self.assertEqual(k.werte["services.ollama"], self.base)
        self.assertIn("Ollama erreichbar", out)

    def test_klein_profil_schreibt_nicht_gemessen(self):
        self.modelle["qwen4:latest"] = 32768
        rc, out, err = self.ausgefuehrt(["--yes", "--profil", "klein"])
        self.assertEqual(rc, 0)
        k = self.geladene_werte()
        self.assertEqual(k.werte["workers.context"], 32768)
        self.assertIn("nicht gemessen", out)

    def test_ohne_passende_variante_bricht_ab_und_nennt_befehl(self):
        self.modelle["qwen4:latest"] = 8192
        rc, out, err = self.ausgefuehrt(["--yes", "--profil", "klein"])
        self.assertEqual(rc, 1)
        # Nichts geschrieben.
        self.assertFalse(os.path.exists(self.env["ORCHESTRA_CONFIG"]))
        # Der Befehl zum Anlegen der Variante wird genannt.
        self.assertIn("num_ctx=32768", err)
        self.assertIn("PARAMETER num_ctx 32768", err)
        self.assertIn("ollama create", err)
        self.assertIn("Modelfile", err)

    def test_eingegebenes_modell_mit_anderm_num_ctx_passt_kontext_an(self):
        self.modelle["qwen4:latest"] = 65536
        self.modelle["flach:latest"] = 8192
        self.setze_ist_tty(True)
        # Fünf Fragen, alle mit Enter (Vorschlag) bis auf das Modell: flach:latest eintippen.
        stub = self.setze_eingabe([None, "ollama/flach:latest", None, None, None])
        rc, out, err = self.ausgefuehrt([])
        self.assertEqual(rc, 0)
        self.assertEqual(len(stub.gefragt), 5)
        k = self.geladene_werte()
        self.assertEqual(k.werte["workers.model"], "ollama/flach:latest")
        self.assertEqual(k.werte["workers.context"], 8192)  # an num_ctx der Variante angepasst
        self.assertIn("num_ctx=8192", out)


class TestFragenImTerminal(EinrichtenTestCase):
    """TTY-Verhalten: höchstens fünf Fragen mit Vorschlag, Ersetzen-Frage vor den Fragen."""

    def test_fuenf_fragen_enter_uebernimmt_alle_vorschlaege(self):
        server, base = starte_dienst_stub()
        self.addCleanup(server.server_close)
        self.env["ORCHESTRA_MEMORY_URL"] = base + "/mcp/"
        self.env["SEARXNG_URL"] = base
        self.modelle, ollama_server, ollama_base = starte_ollama_stub()
        self.addCleanup(ollama_server.server_close)
        self.env["ORCHESTRA_OLLAMA_URL"] = ollama_base
        self.modelle["qwen4:latest"] = 65536
        self.setze_ist_tty(True)
        stub = self.setze_eingabe([None, None, None, None, None])  # alles per Enter
        rc, out, err = self.ausgefuehrt([])
        self.assertEqual(rc, 0)
        self.assertEqual(len(stub.gefragt), 5)
        for frage in stub.gefragt:
            self.assertIn("Vorschlag", frage)
        k = self.geladene_werte()
        self.assertEqual(k.fehler, [])
        self.assertEqual(k.werte["workers.model"], "ollama/qwen4:latest")
        self.assertEqual(k.werte["services.memory"], base + "/mcp/")
        self.assertEqual(k.werte["services.search"], base)

    def test_neue_adresse_bestimmt_modelle_und_kontext(self):
        neue, server, base = starte_ollama_stub()
        self.addCleanup(server.server_close)
        neue["nur-dort:latest"] = 65536
        self.setze_ist_tty(True)   # die bisherige Adresse ist nicht erreichbar
        stub = self.setze_eingabe([base, None, None, None, None])
        rc, _, err = self.ausgefuehrt([])
        self.assertEqual((rc, len(stub.gefragt)), (0, 5), err)
        d = self.datei_werte()
        self.assertEqual((d["services"]["ollama"], d["workers"]["model"]), (base, "ollama/nur-dort:latest"))

    def test_ersetzen_behaelt_eigene_werte_und_passendes_modell(self):
        modelle, server, base = starte_ollama_stub()
        self.addCleanup(server.server_close)
        modelle.update({"a:latest": 65536, "meins:latest": 65536})
        self.env["ORCHESTRA_OLLAMA_URL"] = base
        Path(self.env["ORCHESTRA_CONFIG"]).write_text(
            '[master]\nbudget_tokens = 50000\n[workers]\nmodel = "ollama/meins:latest"\nmax_compactions = 4\n'
            '[workers.roles.researcher]\nmodel = "ollama/a:latest"\n', encoding="utf-8")
        self.assertEqual(self.ausgefuehrt(["--yes"])[0], 0)
        d = self.datei_werte()
        self.assertEqual(d["workers"]["model"], "ollama/meins:latest")
        self.assertEqual(d["workers"]["max_compactions"], 4)
        self.assertEqual(d["workers"]["roles"]["researcher"]["model"], "ollama/a:latest")
        self.assertEqual(d["master"]["budget_tokens"], 50000)

    def test_ui_herdr_ist_none_als_abweichung_wenn_herdr_fehlt(self):
        self.setze_ist_tty(False)
        self.setze_herdr(False)
        rc, _, _ = self.ausgefuehrt(["--yes"])
        self.assertEqual(rc, 0)
        with open(self.env["ORCHESTRA_CONFIG"], encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn('\nherdr = "none"', text)  # aktive Abweichung
        self.setze_herdr(True)
        rc, _, _ = self.ausgefuehrt(["--yes", "--profil", "klein"])
        self.assertEqual(rc, 0)
        k = self.geladene_werte()
        self.assertEqual(k.werte["ui.herdr"], "auto")  # Standard, auskommentiert

    def test_ersetzen_verneint_lass_nichts_unveraendert_und_frägt_nicht_weiter(self):  # noqa: N802
        pfad = self.env["ORCHESTRA_CONFIG"]
        with open(pfad, "w", encoding="utf-8") as f:
            f.write("workers.max_parallel = 4\n")
        self.setze_ist_tty(True)
        stub = self.setze_eingabe([None])  # Ersetzen-Frage mit Enter beantwortet = Nein
        rc, out, err = self.ausgefuehrt([])
        self.assertEqual(rc, 0)
        self.assertIn("Unverändert gelassen", out)
        with open(pfad, encoding="utf-8") as f:
            self.assertEqual(f.read(), "workers.max_parallel = 4\n")
        self.assertEqual(len(stub.gefragt), 1)  # keine fünf Folgefragen

    def test_ja_ersetzt_vorhandene_datei(self):
        pfad = self.env["ORCHESTRA_CONFIG"]
        with open(pfad, "w", encoding="utf-8") as f:
            f.write("workers.max_parallel = 4\n")
        self.setze_ist_tty(True)
        stub = self.setze_eingabe(["ja", None, None, None, None, None])
        rc, out, err = self.ausgefuehrt([])
        self.assertEqual(rc, 0)
        self.assertNotIn("Unverändert gelassen", out)
        self.assertTrue(os.path.exists(pfad + ".bak-1"))

    def test_strg_c_bricht_ab_und_lass_nichts_unveraendert(self):
        pfad = self.env["ORCHESTRA_CONFIG"]
        with open(pfad, "w", encoding="utf-8") as f:
            f.write("workers.max_parallel = 4\n")
        self.setze_ist_tty(True)
        self.setze_eingabe([KeyboardInterrupt()])
        rc, out, err = self.ausgefuehrt([])
        self.assertEqual(rc, 130)
        with open(pfad, encoding="utf-8") as f:
            self.assertEqual(f.read(), "workers.max_parallel = 4\n")

    def test_eingabe_eine_ungueltige_adresse_faellt_auf_den_vorschlag_zurueck(self):
        self.setze_ist_tty(True)
        stub = self.setze_eingabe(["kein-http", None, None, None, None])
        rc, out, err = self.ausgefuehrt([])
        self.assertEqual(rc, 0)
        self.assertIn("keine gültige Adresse", err)
        k = self.geladene_werte()
        self.assertEqual(k.werte["services.ollama"], self.env["ORCHESTRA_OLLAMA_URL"])


class TestTomlEscaping(EinrichtenTestCase):
    def test_werte_mit_sonderzeichen_sind_toml_lesbar(self):
        # Ein Modellname mit Anführungszeichen und Umgekehrtslashplus darf die Datei nicht brechen.
        bosartiges = 'ollama/"schl"\\umpf:latest'
        werte = {name: sch.standard for name, sch in einrichten.SCHEMA.items()}
        werte["workers.model"] = bosartiges
        werte["services.memory"] = 'http://ex"el\\"\\ample/mcp/'
        text = einrichten.erzeuge_toml(werte, "mittel", 65536)
        geladen = tomllib.loads(text)
        # tomllib legt `workers.model = …` als Tabelle workers -> model ab.
        self.assertEqual(geladen["workers"]["model"], bosartiges)
        self.assertEqual(geladen["services"]["memory"], 'http://ex"el\\"\\ample/mcp/')
        # Und die über konfig.lade() gelesene Datei enthält die Werte wieder.
        pfad = self.env["ORCHESTRA_CONFIG"]
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(text)
        k = konfig.lade(projekt=None, env=self.env)
        self.assertEqual(k.werte["workers.model"], bosartiges)


class TestGrafikspeicher(unittest.TestCase):
    """grafikspeicher_mib verdrahtet nvidia-smi-Ausfälle, ohne zu crashen."""

    def test_fehlender_befehl_liefert_none(self):
        with mock.patch("subprocess.run", side_effect=FileNotFoundError):
            self.assertIsNone(einrichten.grafikspeicher_mib())

    def test_timeout_liefert_none(self):
        with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("nvidia-smi", 3)):
            self.assertIsNone(einrichten.grafikspeicher_mib())

    def test_fehlercode_liefert_none(self):
        result = mock.Mock(returncode=1, stdout="")
        with mock.patch("subprocess.run", return_value=result):
            self.assertIsNone(einrichten.grafikspeicher_mib())

    def test_unsinn_ausgabe_liefert_none(self):
        result = mock.Mock(returncode=0, stdout="N/A\n[bin\ncount]")
        with mock.patch("subprocess.run", return_value=result):
            self.assertIsNone(einrichten.grafikspeicher_mib())

    def test_zwei_gpus_werden_summiert(self):
        result = mock.Mock(returncode=0, stdout="24576\n24576\n")
        with mock.patch("subprocess.run", return_value=result):
            self.assertEqual(einrichten.grafikspeicher_mib(), 49152)


if __name__ == "__main__":
    unittest.main()