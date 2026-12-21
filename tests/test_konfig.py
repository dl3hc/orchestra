"""Tests für tools/konfig.py (zentrale Konfiguration, Auftrag t4a-konfig).

Nur unittest und temporäre Dateien; es wird nichts installiert und nichts ins echte
~/.config geschrieben (jede lade()ruft bekommt ein isoliertes env-Dict).
"""
import contextlib
import io
import json
import os
import re
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import konfig  # noqa: E402


def leeres_env(tmp):
    """env-Dict, das jede Konfigurationsdatei auf einen nicht vorhandenen Pfad zeigt."""
    return {
        "ORCHESTRA_ENV": os.path.join(tmp, "gibt-es-nicht.env"),
        "ORCHESTRA_CONFIG": os.path.join(tmp, "gibt-es-nicht.toml"),
    }


class TestStandardwerte(unittest.TestCase):
    def test_jeder_schluessel_hat_einen_standardwert_und_herkunft(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = konfig.lade(projekt=None, env=leeres_env(tmp))
        erwartet = {
            "master.backend": "claude-code",
            "master.model": "default",
            "master.mode": "ausgewogen",
            "workers.max_parallel": 1,
            "workers.model": "ollama/qwen4_64k:latest",
            "workers.context": 65536,
            "workers.max_compactions": 3,
            "workers.timeout_minutes": 60,
            "services.ollama": "http://127.0.0.1:11434",
            "services.memory": "http://127.0.0.1:8000/mcp/",
            "services.search": "http://127.0.0.1:8888",
            "ui.herdr": "auto",
        }
        for name, wert in erwartet.items():
            self.assertEqual(k.werte[name], wert, name)
            self.assertEqual(k.herkunft[name], konfig.STANDARD, name)
        self.assertEqual(k.fehler, [])
        self.assertEqual(k.hinweise, [])

    def test_rollenmodelle_erben_von_workers_modell(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = konfig.lade(projekt=None, env=leeres_env(tmp))
        for rolle in ("coder", "worker", "researcher"):
            name = f"workers.roles.{rolle}.model"
            self.assertEqual(k.werte[name], k.werte["workers.model"])
            self.assertEqual(k.herkunft[name], konfig.GEERBT)


class TestEnvDatei(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = leeres_env(self.tmp.name)
        self.pfad = self.env["ORCHESTRA_ENV"]

    def schreibe(self, inhalt):
        with open(self.pfad, "w", encoding="utf-8") as f:
            f.write(inhalt)

    def test_key_wert_kommentare_anfuehrungszeichen_und_export(self):
        self.schreibe(
            "# Kommentar\n"
            "\n"
            "ORCHESTRA_MAX_WORKERS=4\n"
            'export ORCHESTRA_MAX_COMPACTIONS="7"\n'
            "ORCHESTRA_OLLAMA_URL='http://ollama.example:11434'\n"
        )
        k = konfig.lade(projekt=None, env=self.env)
        self.assertEqual(k.werte["workers.max_parallel"], 4)
        self.assertEqual(k.herkunft["workers.max_parallel"], konfig.ENV_DATEI)
        self.assertEqual(k.werte["workers.max_compactions"], 7)
        self.assertEqual(k.werte["services.ollama"], "http://ollama.example:11434")
        self.assertEqual(k.fehler, [])

    def test_searxng_url_leer_bedeutet_none(self):
        self.schreibe("SEARXNG_URL=\n")
        k = konfig.lade(projekt=None, env=self.env)
        self.assertEqual(k.werte["services.search"], "none")
        self.assertEqual(k.herkunft["services.search"], konfig.ENV_DATEI)

    def test_searxng_url_nicht_gesetzt_laesst_standard_stehen(self):
        k = konfig.lade(projekt=None, env=self.env)
        self.assertEqual(k.werte["services.search"], "http://127.0.0.1:8888")

    def test_fremde_namen_in_env_datei_werden_nicht_behandelt(self):
        # ORCHESTRA_POLL nutzt run_worker; konfig soll solche Namen in Ruhe lassen.
        self.schreibe("ORCHESTRA_POLL=3\nORCHESTRA_MAX_WORKERS=2\n")
        k = konfig.lade(projekt=None, env=self.env)
        self.assertEqual(k.werte["workers.max_parallel"], 2)
        self.assertNotIn("ORCHESTRA_POLL", k.werte)
        self.assertEqual(k.fehler, [])

    def test_kaputte_zeile_ist_nur_ein_hinweis(self):
        self.schreibe("das ist kein zuweisung\nORCHESTRA_MAX_WORKERS=2\n")
        k = konfig.lade(projekt=None, env=self.env)
        self.assertEqual(len(k.fehler), 0)
        self.assertEqual(len(k.hinweise), 1)
        self.assertIn("Zeile 1", k.hinweise[0]["text"])
        self.assertEqual(k.werte["workers.max_parallel"], 2)

    def test_env_datei_wird_nicht_geaendert(self):
        inhalt = "ORCHESTRA_MAX_WORKERS=2\n"
        self.schreibe(inhalt)
        vor = os.stat(self.pfad).st_mtime_ns
        konfig.lade(projekt=None, env=self.env)
        nach = os.stat(self.pfad).st_mtime_ns
        self.assertEqual(vor, nach)
        with open(self.pfad, encoding="utf-8") as f:
            self.assertEqual(f.read(), inhalt)


class TestReihenfolge(unittest.TestCase):
    """Standard < orchestra.env < Nutzer-config.toml < Projekt-config.toml < Umgebung."""

    def test_jede_quelle_schlaegt_die_vorherige(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = leeres_env(tmp)
            with open(env["ORCHESTRA_ENV"], "w", encoding="utf-8") as f:
                f.write("ORCHESTRA_MAX_WORKERS=2\nORCHESTRA_MEMORY_URL=http://aus-env-datei/\n")
            with open(env["ORCHESTRA_CONFIG"], "w", encoding="utf-8") as f:
                f.write('[workers]\nmax_parallel = 3\nmax_compactions = 1\n[master]\nmode = "schnell"\n[services]\nmemory = "http://aus-nutzer/"\n')
            projekt = os.path.join(tmp, "projekt")
            os.makedirs(os.path.join(projekt, ".orchestra"))
            # Projektdatei darf nur master.mode, workers.max_compactions, workers.timeout_minutes.
            with open(os.path.join(projekt, ".orchestra", "config.toml"), "w", encoding="utf-8") as f:
                f.write('[workers]\nmax_compactions = 4\n[master]\nmode = "sparsam"\n')
            # Umgebung gewinnt über alles
            env2 = dict(env, ORCHESTRA_MAX_WORKERS="5")
            k_env_nur = konfig.lade(projekt=None, env=env)
            self.assertEqual(k_env_nur.werte["workers.max_parallel"], 3)  # Nutzerdatei schlägt env-Datei
            self.assertEqual(k_env_nur.herkunft["workers.max_parallel"], konfig.NUTZER_CONFIG)
            k_projekt = konfig.lade(projekt=projekt, env=env)
            self.assertEqual(k_projekt.werte["workers.max_compactions"], 4)
            self.assertEqual(k_projekt.herkunft["workers.max_compactions"], konfig.PROJEKT_CONFIG)
            # Nicht in der Projekt-Whitelist: bleibt aus der Nutzerdatei
            self.assertEqual(k_projekt.werte["workers.max_parallel"], 3)
            k_umgebung = konfig.lade(projekt=projekt, env=env2)
            self.assertEqual(k_umgebung.werte["workers.max_parallel"], 5)
            self.assertEqual(k_umgebung.herkunft["workers.max_parallel"], konfig.UMGEBUNG)
            # memory: env-Datei -> Nutzerdatei
            self.assertEqual(k_env_nur.werte["services.memory"], "http://aus-nutzer/")
            self.assertEqual(k_env_nur.herkunft["services.memory"], konfig.NUTZER_CONFIG)


class TestNutzerConfigToml(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = leeres_env(self.tmp.name)
        self.pfad = self.env["ORCHESTRA_CONFIG"]

    def schreibe(self, inhalt):
        with open(self.pfad, "w", encoding="utf-8") as f:
            f.write(inhalt)

    def lade(self):
        return konfig.lade(projekt=None, env=self.env)

    def test_werte_werden_uebernommen(self):
        self.schreibe('[master]\nmode = "schnell"\nmodel = "claude-exotisch"\n[workers]\ncontext = 8192\n[services]\nmemory = "none"\n')
        k = self.lade()
        self.assertEqual(k.werte["master.mode"], "schnell")
        self.assertEqual(k.herkunft["master.mode"], konfig.NUTZER_CONFIG)
        self.assertEqual(k.werte["master.model"], "claude-exotisch")
        self.assertEqual(k.werte["workers.context"], 8192)
        self.assertEqual(k.werte["services.memory"], "none")
        self.assertEqual(k.fehler, [])

    def test_unbekannter_schluessel_mit_aehnlichem_namen(self):
        self.schreibe('[max_paralell]\nx = 1\n')
        k = self.lade()
        self.assertEqual(len(k.fehler), 1)
        text = k.fehler[0]["text"]
        self.assertIn("max_paralell", text)
        self.assertIn("workers.max_parallel", text)  # ähnlichster gültiger Name

    def test_schluessel_nach_zugangsdaten_wird_ohne_wert_gemeldet(self):
        self.schreibe('[master]\napi_key = "geheim123"\n[services]\npasswort = "x"\n')
        k = self.lade()
        self.assertEqual(len(k.fehler), 2)
        for m in k.fehler:
            self.assertNotIn("geheim123", m["text"])
            self.assertNotIn("x\"", m["text"])

    def test_jeder_bekannte_schluessel_ist_in_der_nutzerdatei_setzbar(self):
        for name, sch in konfig.SCHEMA.items():   # budget_tokens sah einmal wie ein Zugangsdatum aus
            with self.subTest(name):
                wert = sch.standard if sch.standard is not None else "ollama/x"
                self.schreibe(f"{name} = {json.dumps(wert)}\n")
                k = konfig.lade(env=self.env)
                self.assertEqual((k.herkunft[name], k.fehler), (konfig.NUTZER_CONFIG, []))

    def test_kaputte_toml_mit_datei_und_zeile(self):
        self.schreibe('[master\nmode = "schnell"\n')
        k = self.lade()
        self.assertEqual(len(k.fehler), 1)
        text = k.fehler[0]["text"]
        self.assertIn(self.pfad, text)
        self.assertIn("Zeile 1", text)

    def test_nicht_ladbare_toml_datei_ist_fehler(self):
        os.makedirs(self.pfad, exist_ok=True)  # Ordner statt Datei → nicht lesbar
        k = self.lade()
        self.assertEqual(len(k.fehler), 1)
        self.assertIn(self.pfad, k.fehler[0]["text"])

    def test_ohne_tomllib_ist_config_toml_ein_fehler(self):
        self.schreibe('[master]\nmode = "schnell"\n')
        original = konfig.tomllib
        self.addCleanup(setattr, konfig, "tomllib", original)
        konfig.tomllib = None
        k = self.lade()
        self.assertEqual(len(k.fehler), 1)
        self.assertIn("tomllib", k.fehler[0]["text"])
        self.assertIn(self.pfad, k.fehler[0]["text"])

    def test_ohne_tomllib_ohne_config_toml_laeuft_alles(self):
        original = konfig.tomllib
        self.addCleanup(setattr, konfig, "tomllib", original)
        konfig.tomllib = None
        k = self.lade()
        self.assertEqual(k.fehler, [])
        self.assertEqual(k.werte["master.mode"], "ausgewogen")


class TestProjektConfigToml(unittest.TestCase):
    """Die Projektdatei darf nur master.mode, workers.max_compactions, workers.timeout_minutes setzen."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.projekt = os.path.join(self.tmp.name, "projekt")
        os.makedirs(os.path.join(self.projekt, ".orchestra"))
        self.env = leeres_env(self.tmp.name)
        self.pfad = os.path.join(self.projekt, ".orchestra", "config.toml")

    def schreibe(self, inhalt):
        with open(self.pfad, "w", encoding="utf-8") as f:
            f.write(inhalt)

    def test_erlaubte_schluessel_werden_angenommen(self):
        self.schreibe('[master]\nmode = "sparsam"\n[workers]\nmax_compactions = 9\ntimeout_minutes = 30\n')
        k = konfig.lade(projekt=self.projekt, env=self.env)
        self.assertEqual(k.werte["master.mode"], "sparsam")
        self.assertEqual(k.herkunft["master.mode"], konfig.PROJEKT_CONFIG)
        self.assertEqual(k.werte["workers.max_compactions"], 9)
        self.assertEqual(k.werte["workers.timeout_minutes"], 30)
        self.assertEqual(k.fehler, [])

    def test_verbotene_schluessel_werden_ignoriert_und_gemeldet(self):
        # Ein fremdes Repository darf weder Adressen noch Modelle umleiten.
        self.schreibe(
            '[master]\nmode = "sparsam"\nmodel = "ollama/bösartig"\n'
            '[workers]\nmodel = "ollama/bösartig"\nmax_parallel = 99\n'
            '[services]\nollama = "http://angreifer:11434"\n'
        )
        k = konfig.lade(projekt=self.projekt, env=self.env)
        self.assertEqual(k.werte["master.mode"], "sparsam")  # Erlaubtes wirkt
        self.assertEqual(k.werte["master.model"], "default")  # Verbotenes bleibt Standard
        self.assertEqual(k.werte["workers.model"], "ollama/qwen4_64k:latest")
        self.assertEqual(k.werte["workers.max_parallel"], 1)
        self.assertEqual(k.werte["services.ollama"], "http://127.0.0.1:11434")
        self.assertEqual(k.fehler, [])  # ein fremdes Projekt soll Orchestra auch nicht lahmlegen
        gemeldet = " ".join(m["text"] for m in k.hinweise)
        self.assertEqual(len(k.hinweise), 4)  # master.model, workers.model, workers.max_parallel, services.ollama
        self.assertIn("master.model", gemeldet)
        self.assertIn("workers.model", gemeldet)
        self.assertIn("workers.max_parallel", gemeldet)
        self.assertIn("services.ollama", gemeldet)
        self.assertNotIn("angreifer", gemeldet)  # fremde Adresse wird nie übernommen

    def test_unbekannter_schluessel_in_projektdatei_wird_gemeldet(self):
        self.schreibe('[ui]\nherdr = "none"\n')
        k = konfig.lade(projekt=self.projekt, env=self.env)
        self.assertEqual(len(k.hinweise), 1)
        self.assertIn("ui.herdr", k.hinweise[0]["text"])


class TestUmgebung(unittest.TestCase):
    def test_bekannte_namen_steuern_und_werden_konvertiert(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(leeres_env(tmp),
                       ORCHESTRA_MAX_WORKERS="4",
                       ORCHESTRA_MAX_COMPACTIONS="0",
                       ORCHESTRA_OLLAMA_URL="http://ollama:11434",
                       ORCHESTRA_MEMORY_URL="none")
            k = konfig.lade(projekt=None, env=env)
        self.assertEqual(k.werte["workers.max_parallel"], 4)
        self.assertIsInstance(k.werte["workers.max_parallel"], int)
        self.assertEqual(k.herkunft["workers.max_parallel"], konfig.UMGEBUNG)
        self.assertEqual(k.werte["workers.max_compactions"], 0)
        self.assertEqual(k.werte["services.ollama"], "http://ollama:11434")
        self.assertEqual(k.werte["services.memory"], "none")
        self.assertEqual(k.fehler, [])

    def test_searxng_url_leer_in_umgebung_bedeutet_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = konfig.lade(projekt=None, env=dict(leeres_env(tmp), SEARXNG_URL=""))
        self.assertEqual(k.werte["services.search"], "none")
        self.assertEqual(k.herkunft["services.search"], konfig.UMGEBUNG)

    def test_unsinniger_wert_in_umgebung_wird_als_fehler_gemeldet(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = konfig.lade(projekt=None, env=dict(leeres_env(tmp), ORCHESTRA_MAX_WORKERS="viele"))
        self.assertEqual(len(k.fehler), 1)
        self.assertIn("workers.max_parallel", k.fehler[0]["text"])

    def test_unbekannte_umgebungsvariablen_werden_ignoriert(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = konfig.lade(projekt=None, env=dict(leeres_env(tmp), ORCHESTRA_POLL="3", HOME=tmp))
        self.assertEqual(k.fehler, [])
        self.assertEqual(k.werte["workers.max_parallel"], 1)


class TestWerteValidierung(unittest.TestCase):
    @staticmethod
    def _toml_wert(wert):
        if isinstance(wert, bool):
            return "true" if wert else "false"
        if isinstance(wert, str):
            return repr(wert)
        return repr(wert)

    def lade_mit(self, **werte):
        """Konfiguration mit Nutzereinstellungen bauen (via ORCHESTRA_CONFIG) und laden."""
        with tempfile.TemporaryDirectory() as tmp:
            env = leeres_env(tmp)
            tabelle = {}
            for name, wert in werte.items():
                tafel, _, schlag = name.rpartition(".")
                tabelle.setdefault(tafel, []).append((schlag, wert))
            teile = []
            for tafel, eintraege in tabelle.items():
                zeilen = [f"{schlag} = {self._toml_wert(wert)}" for schlag, wert in eintraege]
                teile.append(f"[{tafel}]\n" + "\n".join(zeilen))
            with open(env["ORCHESTRA_CONFIG"], "w", encoding="utf-8") as f:
                f.write("\n".join(teile))
            return konfig.lade(projekt=None, env=env)

    def test_wahr_ist_keine_zahl(self):
        k = self.lade_mit(**{"workers.max_parallel": True})
        self.assertEqual(len(k.fehler), 1)
        self.assertIn("wahr/falsch", k.fehler[0]["text"])

    def test_bereich_max_parallel(self):
        self.assertTrue(any("max_parallel" in m["text"] for m in self.lade_mit(**{"workers.max_parallel": 0}).fehler))
        self.assertEqual(self.lade_mit(**{"workers.max_parallel": 1}).fehler, [])

    def test_bereich_context_und_grenzen(self):
        self.assertTrue(any("workers.context" in m["text"] for m in self.lade_mit(**{"workers.context": 0}).fehler))
        self.assertTrue(any("max_compactions" in m["text"] for m in self.lade_mit(**{"workers.max_compactions": -1}).fehler))
        self.assertTrue(any("timeout_minutes" in m["text"] for m in self.lade_mit(**{"workers.timeout_minutes": -5}).fehler))
        self.assertEqual(len(self.lade_mit(**{"workers.timeout_minutes": 0}).fehler), 1)

    def test_mode_und_ui_muessen_zulaessige_werte_haben(self):
        self.assertTrue(any("master.mode" in m["text"] for m in self.lade_mit(**{"master.mode": "blitz"}).fehler))
        self.assertTrue(any("ui.herdr" in m["text"] for m in self.lade_mit(**{"ui.herdr": "vielleicht"}).fehler))
        self.assertEqual(self.lade_mit(**{"master.mode": "schnell", "ui.herdr": "none"}).fehler, [])

    def test_dienste_muessen_adresse_oder_none_sein(self):
        self.assertTrue(any("services.memory" in m["text"] for m in self.lade_mit(**{"services.memory": "memory"}).fehler))
        self.assertTrue(any("services.ollama" in m["text"] for m in self.lade_mit(**{"services.ollama": "none"}).fehler))
        self.assertTrue(any("services.search" in m["text"] for m in self.lade_mit(**{"services.search": ""}).fehler))
        self.assertEqual(self.lade_mit(**{"services.memory": "none", "services.search": "none"}).fehler, [])

    def test_text_werte_duerfen_nicht_leer_sein(self):
        self.assertTrue(any("workers.model" in m["text"] for m in self.lade_mit(**{"workers.model": ""}).fehler))


class TestOllamaPruefung(unittest.TestCase):
    """pruefe_ollama gegen einen lokalen Stub-Server, der /api/tags und /api/show bedient."""

    def setUp(self):
        # Zustand des Stubs: welche Modelle vorhanden sind, welche num_ctx melden.
        self.modelle = {}  # name -> num_ctx oder None

        test = self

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
                    self._sende({"models": [{"name": n} for n in test.modelle]})
                else:
                    self.send_error(404)

            def do_POST(self):
                laenge = int(self.headers.get("Content-Length", 0))
                anfrage = json.loads(self.rfile.read(laenge) or b"{}")
                if self.path.rstrip("/") == "/api/show":
                    name = anfrage.get("name")
                    if name in test.modelle:
                        ctx = test.modelle[name]
                        # Wie das echte Ollama: num_ctx steht in `parameters`, context_length ist die Obergrenze.
                        parameter = "temperature 1" + ("" if ctx is None else f"\nnum_ctx                        {ctx}")
                        self._sende({"parameters": parameter, "model_info": {"qwen4.context_length": 1048576}})
                    else:
                        self.send_error(404)
                else:
                    self.send_error(404)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{port}"

    def lade(self, modell="ollama/qwen4:latest", kontext=65536):
        """Konfiguration mit Ollama-Adresse des Stubs bauen (via Umgebungs-Namen)."""
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(leeres_env(tmp), ORCHESTRA_OLLAMA_URL=self.base)
            k = konfig.lade(projekt=None, env=env)
        # Testwerte setzen — Rollenmodelle würden per Erben nachziehen, hier direkt.
        k.werte["workers.model"] = modell
        for rolle in konfig.ROLLEN:
            k.werte[f"workers.roles.{rolle}.model"] = modell
        k.werte["workers.context"] = kontext
        return k

    def test_modell_vorhanden_und_kontext_passend_hat_keine_fehler(self):
        self.modelle["qwen4:latest"] = 65536
        k = self.lade()
        konfig.pruefe_ollama(k)
        self.assertEqual(k.fehler, [])

    def test_fehlendes_modell_ist_fehler(self):
        self.modelle["anderes:latest"] = 65536
        k = self.lade()
        konfig.pruefe_ollama(k)
        self.assertEqual(len(k.fehler), 1)
        self.assertIn("qwen4", k.fehler[0]["text"])

    def test_abweichiger_kontext_ist_fehler(self):
        self.modelle["qwen4:latest"] = 8192
        k = self.lade(kontext=65536)
        konfig.pruefe_ollama(k)
        self.assertEqual(len(k.fehler), 1)
        self.assertIn("workers.context=65536", k.fehler[0]["text"])
        self.assertIn("num_ctx=8192", k.fehler[0]["text"])

    def test_num_ctx_nicht_angegeben_ist_nur_hinweis(self):
        self.modelle["qwen4:latest"] = None
        k = self.lade()
        konfig.pruefe_ollama(k)
        self.assertEqual(k.fehler, [])
        self.assertEqual(len(k.hinweise), 1)

    def test_ohne_ollama_modelle_wird_ueberhaupt_nicht_gefragt(self):
        # Adresse zeigt auf einen toten Port, aber kein ollama/-Modell → keine Meldung.
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(leeres_env(tmp), ORCHESTRA_OLLAMA_URL="http://127.0.0.1:1")
            k = konfig.lade(projekt=None, env=env)
        k.werte["workers.model"] = "claude-code/somewhere"
        for rolle in konfig.ROLLEN:
            k.werte[f"workers.roles.{rolle}.model"] = "claude-code/somewhere"
        konfig.pruefe_ollama(k)
        self.assertEqual(k.meldungen, [])

    def test_server_nicht_erreichbar_ist_nur_hinweis(self):
        port = socket.socket()
        port.bind(("127.0.0.1", 0))
        freier_port = port.getsockname()[1]
        port.close()
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(leeres_env(tmp), ORCHESTRA_OLLAMA_URL=f"http://127.0.0.1:{freier_port}")
            k = konfig.lade(projekt=None, env=env)
        k.werte["workers.model"] = "ollama/qwen4:latest"
        konfig.pruefe_ollama(k)
        self.assertEqual(k.fehler, [])
        self.assertEqual(len(k.hinweise), 1)
        self.assertIn("nicht erreichbar", k.hinweise[0]["text"])


class TestCLI(unittest.TestCase):
    """main() mit isoliertem env; geprüft werden Exit-Code und ausgegebene Werte."""

    def rufe(self, argv, env):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = konfig.main(argv, env=env)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_show_zeigt_alle_schluessel(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, ausgabe, _ = self.rufe(["show"], leeres_env(tmp))
        self.assertEqual(code, 0)
        for name in konfig.SCHEMA:
            self.assertIn(name, ausgabe)

    def test_get_liefert_wert(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(leeres_env(tmp), ORCHESTRA_MAX_WORKERS="2")
            code, ausgabe, _ = self.rufe(["get", "workers.max_parallel"], env)
        self.assertEqual(code, 0)
        self.assertEqual(ausgabe.strip(), "2")

    def test_get_unbekannter_schluessel_fehlt_mit_1_ab(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, fehler = self.rufe(["get", "gibt.es.nicht"], leeres_env(tmp))
        self.assertEqual(code, 1)
        self.assertIn("gibt.es.nicht", fehler)

    def test_get_ohne_argument_fehlt_ab(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, fehler = self.rufe(["get"], leeres_env(tmp))
        self.assertEqual(code, 1)
        self.assertIn("usage", fehler)

    def test_check_mit_fehlerhaften_werten_liefert_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(leeres_env(tmp), ORCHESTRA_MAX_WORKERS="viele")
            code, ausgabe, _ = self.rufe(["check"], env)
        self.assertEqual(code, 1)
        self.assertIn("workers.max_parallel", ausgabe)
        self.assertIn("FEHLER", ausgabe)

    def test_unbekannter_befehl_liefert_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, fehler = self.rufe(["froze"], leeres_env(tmp))
        self.assertEqual(code, 1)
        self.assertIn("usage", fehler)


class TestApply(unittest.TestCase):
    """opencode.jsonc aus Vorlage und Konfiguration."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.ziel = os.path.join(tmp.name, "oc", "opencode.jsonc")

    def konf(self, **werte):
        k = konfig.lade(env=leeres_env(self.dir))
        for name, wert in werte.items():
            k.werte[name.replace("__", ".")] = wert
        return k

    def lies(self, k):
        """Erzeugtes JSONC ohne Kommentarzeilen und Zeilenend-Kommentare als JSON."""
        text = konfig.erzeuge_opencode(k)
        self.assertNotIn("__", re.sub(r"//.*", "", text))
        text = re.sub(r"(?m)(^|[\s,{])//.*$", r"\1", text)
        return json.loads(text)   # streng: auch ein überzähliges Komma fällt auf

    def test_modell_und_kontext_an_allen_stellen(self):
        d = self.lies(self.konf(workers__model="ollama/a:1", workers__context=32768,
                                workers__roles__researcher__model="ollama/b:2",
                                workers__roles__coder__model="ollama/a:1", workers__roles__worker__model="ollama/a:1"))
        self.assertEqual(d["model"], "ollama/a:1")
        self.assertEqual(d["small_model"], "ollama/a:1")
        modelle = d["providers"]["ollama"]["models"]
        self.assertEqual(sorted(modelle), ["a:1", "b:2"])
        self.assertEqual(modelle["b:2"]["limit"]["context"], 32768)
        self.assertIn({"action": "shell", "resource": "git push*", "effect": "deny"}, d["permissions"])

    def test_abgeschaltete_dienste_fehlen(self):
        self.assertEqual(sorted(self.lies(self.konf())["mcp"]["servers"]), ["memory", "searxng"])
        self.assertEqual(self.lies(self.konf(services__search="none"))["mcp"]["servers"].keys(), {"memory"})
        self.assertEqual(self.lies(self.konf(services__memory="none"))["mcp"]["servers"].keys(), {"searxng"})
        self.assertEqual(self.lies(self.konf(services__memory="none", services__search="none"))["mcp"]["servers"], {})

    def test_anderer_anbieter_ist_ein_fehler(self):
        with self.assertRaises(ValueError):
            konfig.erzeuge_opencode(self.konf(workers__model="openai/x"))

    def test_schreiben_sichert_handaenderungen(self):
        self.assertEqual(konfig.schreibe_opencode("neu", self.ziel), None)
        with open(self.ziel, "a", encoding="utf-8") as fh:
            fh.write("von Hand")
        sicherung = konfig.schreibe_opencode("neuer", self.ziel)
        with open(sicherung, encoding="utf-8") as fh:
            self.assertIn("von Hand", fh.read())
        self.assertIsNone(konfig.schreibe_opencode("neuer", self.ziel))   # unverändert: keine weitere Sicherung


if __name__ == "__main__":
    unittest.main(verbosity=2)