"""Tests für tools/setup_config.py (Einrichtung der Nutzer-Konfiguration, Auftrag t6a-init).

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
import setup_config  # noqa: E402
import orch_config  # noqa: E402


def closed_port():
    """Ein Port auf localhost, auf dem nichts lauscht (zum Prüfen von Unerreichbarkeit)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def start_ollama_stub():
    """Lokaler HTTP-Server wie Ollama: GET /api/tags, POST /api/show. Rückgabe (modelle, server, base)."""
    models = {}  # name -> num_ctx oder None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, obj):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.rstrip("/") == "/api/tags":
                self._send({"models": [{"name": n} for n in models]})
            else:
                self.send_error(404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            query = json.loads(self.rfile.read(length) or b"{}")
            if self.path.rstrip("/") == "/api/show":
                name = query.get("name")
                if name in models:
                    ctx = models[name]
                    # Wie das echte Ollama: num_ctx steht als Zeile im Textfeld `parameters`.
                    parameter = "temperature 1" + ("" if ctx is None else f"\nnum_ctx                        {ctx}")
                    self._send({"parameters": parameter})
                else:
                    self.send_error(404)
            else:
                self.send_error(404)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    return models, server, base


def start_service_stub():
    """Lokaler HTTP-Server, der jede Anfrage mit 200 beantwortet (für Memory/Suche-Erreichbarkeit)."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _answer(self):
            body = b"{}"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = _answer
        do_POST = _answer

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class InputStub:
    """Ersetzt einrichten.lies_eingabe und liefert festgelegte Antworten der Reihe nach.

    Ein Eintrag kann eine Ausnahme sein (z.B. KeyboardInterrupt), die dann raised wird.
    """

    def __init__(self, replies):
        self.replies = list(replies)
        self.questions = []

    def __call__(self, text):
        self.questions.append(text)
        if not self.replies:
            raise AssertionError(f"Unerwartete Frage: {text!r}")
        answer = self.replies.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class SetupTestCase(unittest.TestCase):
    """Gemeinsame Basis: isoliertes env, geschlossene Ports als Standard, kein echtes Terminal."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Alle Dienste-Adressen zeigen auf geschlossene Ports: nie echte Dienste antasten.
        self.env = {
            "ORCHESTRA_ENV": os.path.join(self.tmp.name, "gibt-es-nicht.env"),
            "ORCHESTRA_CONFIG": os.path.join(self.tmp.name, "config.toml"),
            "ORCHESTRA_OLLAMA_URL": f"http://127.0.0.1:{closed_port()}",
            "ORCHESTRA_MEMORY_URL": f"http://127.0.0.1:{closed_port()}/mcp/",
            "SEARXNG_URL": f"http://127.0.0.1:{closed_port()}",
        }
        self.set_is_tty(False)
        self.set_herdr(False)
        self.set_graphics_memory(24576)

    # --- Austauschbare Bausteine (deterministisch, unabhängig vom echten Terminal/Rechner) ---

    def set_is_tty(self, value):
        original = setup_config.is_tty
        self.addCleanup(lambda: setattr(setup_config, "is_tty", original))
        setup_config.is_tty = lambda: value

    def set_input(self, replies):
        original = setup_config.read_input
        self.addCleanup(lambda: setattr(setup_config, "read_input", original))
        stub = InputStub(replies)
        setup_config.read_input = stub
        return stub

    def set_herdr(self, present):
        original = setup_config.herdr_on_path
        self.addCleanup(lambda: setattr(setup_config, "herdr_on_path", original))
        setup_config.herdr_on_path = lambda: present

    def set_graphics_memory(self, mib):
        original = setup_config.graphics_memory_mib
        self.addCleanup(lambda: setattr(setup_config, "graphics_memory_mib", original))
        setup_config.graphics_memory_mib = lambda: mib

    # --- Hilfsfunktionen ---

    def executed(self, argv, env=None):
        """main() aufrufen, Ausgabe einfangen; Rückgabe (Exit-Code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = setup_config.main(argv, env=self.env if env is None else env)
        return rc, out.getvalue(), err.getvalue()

    def loaded_values(self):
        """Die geschriebene Datei über konfig.lade() wieder lesen (Herkunft und Prüfung)."""
        return orch_config.load_config(project=None, env=self.env)

    def file_values(self):
        """Die geschriebene Datei direkt per tomllib lesen (ohne Umgebungs-Override von lade()).

        Achtung: tomllib legt `workers.model = …` als verschachtelte Tabelle an; der Aufrufer
        greift also über geladen["gruppe"]["schlüssel"] zu, nicht über den flachen Namen.
        """
        with open(self.env["ORCHESTRA_CONFIG"], "rb") as f:
            return tomllib.load(f)


class TestCommandLine(unittest.TestCase):
    def test_parse_default_is_medium_without_yes(self):
        self.assertEqual(setup_config._parse([]), (False, "mittel"))
        self.assertEqual(setup_config._parse(["--yes"]), (True, "mittel"))

    def test_parse_profile_names_including_alias(self):
        self.assertEqual(setup_config._parse(["--profil", "klein"])[1], "klein")
        self.assertEqual(setup_config._parse(["--profil", "mittel"])[1], "mittel")
        self.assertEqual(setup_config._parse(["--profil", "groß"])[1], "groß")
        self.assertEqual(setup_config._parse(["--profil", "gross"])[1], "groß")  # ASCII-Schreibweise
        self.assertEqual(setup_config._parse(["--profil=klein"])[1], "klein")

    def test_parse_unknown_argument_or_profile(self):
        with self.assertRaises(ValueError):
            setup_config._parse(["--quatsch"])
        with self.assertRaises(ValueError):
            setup_config._parse(["--profil", "riesig"])
        with self.assertRaises(ValueError):
            setup_config._parse(["--profil"])  # Wert fehlt

    def test_unknown_argument_returns_exit_1_and_usage(self):
        # main() scheitert beim Parsen, bevor irgendwo gelesen oder geschrieben wird; env ist egal.
        rc, out, err = _capture_main(["--quatsch"], env={})
        self.assertEqual(rc, 1)
        self.assertIn("unbekanntes Argument", err)
        self.assertIn("orchestra init [--yes] [--profil klein|mittel|groß]", err)

    def test_help_lists_profiles_with_measurement_info(self):
        rc, out, err = _capture_main(["--help"], env={})
        self.assertEqual(rc, 0)
        usage = out + err
        self.assertIn("32768 — nicht gemessen", usage)
        self.assertIn("131072 — nicht gemessen", usage)
        self.assertIn("65536 — gemessen", usage)
        self.assertIn("--yes", usage)


def _capture_main(argv, env):
    """main() mit gegebenem env aufrufen (für reine Kommandozeilen-Tests ohne Dateien)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = setup_config.main(argv, env=env)
    return rc, out.getvalue(), err.getvalue()


class TestWithoutTerminal(SetupTestCase):
    """--yes oder kein TTY: nie fragen, Vorschläge übernehmen, vorhandene Datei nur mit --yes."""

    def test_ollama_unreachable_keeps_address_and_model(self):
        rc, out, err = self.executed(["--yes"])
        self.assertEqual(rc, 0)
        # Datei-Inhalt direkt prüfen: lade() lässt die Umgebungsvariablen gewinnen, also nicht dortgegenprüfen.
        file = self.file_values()
        # Bisherige Adresse bleibt, wie gemeldet.
        self.assertEqual(file["services"]["ollama"], self.env["ORCHESTRA_OLLAMA_URL"])
        self.assertIn("werden behalten", out)
        # workers.model/context stehen auf dem Standardwert -> in der Datei auskommentiert,
        # der wirksame Wert kommt aus dem Standard (ohne Umgebungs-Override nachlesbar).
        with open(self.env["ORCHESTRA_CONFIG"], encoding="utf-8") as fh:
            raw_text = fh.read()
        active = [line for line in raw_text.splitlines() if line.startswith("workers.")]
        self.assertEqual(active, [])
        self.assertEqual(self.loaded_values().values["workers.model"], "ollama/qwen4_64k:latest")
        # Nicht erreichbare Dienste werden als "none" vorgeschlagen.
        self.assertEqual(file["services"]["memory"], "none")
        self.assertEqual(file["services"]["search"], "none")
        # orchestra.env wird niemals angelegt oder geändert.
        self.assertFalse(os.path.exists(self.env["ORCHESTRA_ENV"]))
        # Die erzeugte Datei ist ohne Fehler lesbar.
        self.assertEqual(self.loaded_values().errors, [])

    def test_existing_file_replaced_only_with_yes_and_backed_up(self):
        path = self.env["ORCHESTRA_CONFIG"]
        with open(path, "w", encoding="utf-8") as f:
            f.write("workers.max_parallel = 4\n")
        # Ohne Terminal und ohne --yes: abbrechen, nichts ändern.
        rc, out, err = self.executed([])
        self.assertEqual(rc, 1)
        self.assertIn("--yes", err)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "workers.max_parallel = 4\n")
        # Mit --yes: ersetzen, alte Fassung als .bak-1.
        rc, _, _ = self.executed(["--yes"])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(path + ".bak-1"))
        with open(path + ".bak-1", encoding="utf-8") as f:
            self.assertEqual(f.read(), "workers.max_parallel = 4\n")
        # Erneut mit gleichem Profil: Inhalt identisch, keine zweite Sicherung.
        rc, _, _ = self.executed(["--yes"])
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(path + ".bak-2"))
        # Anderes Profil ändert den Inhalt -> .bak-2.
        rc, _, _ = self.executed(["--yes", "--profil", "klein"])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(path + ".bak-2"))

    def test_non_local_ollama_does_not_report_local_gpu_memory(self):
        self.env["ORCHESTRA_OLLAMA_URL"] = "http://ollama.example.invalid:11434"
        rc, out, err = self.executed(["--yes"])
        self.assertEqual(rc, 0)
        # Keine Aussage über den lokalen Grafikspeicher, dazu ein Hinweis.
        self.assertNotIn("Grafikspeicher (dieser Rechner)", out)
        joined = out + err
        self.assertIn("nicht auf diesen Rechner", joined)

    def test_output_names_path_and_next_steps(self):
        rc, out, err = self.executed(["--yes"])
        self.assertEqual(rc, 0)
        self.assertIn(self.env["ORCHESTRA_CONFIG"], out)
        self.assertIn("orchestra config check", out)
        self.assertIn("orchestra config apply", out)


class TestWithOllamaStub(SetupTestCase):
    """Erkennung gegen einen lokalen Ollama-Stub: Modellwahl, Profil-Kontext, Abbruch."""

    def setUp(self):
        super().setUp()
        self.models, self.server, self.base = start_ollama_stub()
        self.addCleanup(self.server.server_close)
        self.env["ORCHESTRA_OLLAMA_URL"] = self.base

    def test_medium_profile_selects_matching_model_and_file_readable(self):
        self.models["qwen4:latest"] = 65536
        rc, out, err = self.executed(["--yes"])
        self.assertEqual(rc, 0)
        k = self.loaded_values()
        self.assertEqual(k.errors, [])
        self.assertEqual(k.values["workers.model"], "ollama/qwen4:latest")
        self.assertEqual(k.values["workers.context"], 65536)
        self.assertEqual(k.values["services.ollama"], self.base)
        self.assertIn("Ollama erreichbar", out)

    def test_small_profile_is_marked_as_not_measured(self):
        self.models["qwen4:latest"] = 32768
        rc, out, err = self.executed(["--yes", "--profil", "klein"])
        self.assertEqual(rc, 0)
        k = self.loaded_values()
        self.assertEqual(k.values["workers.context"], 32768)
        self.assertIn("nicht gemessen", out)

    def test_without_matching_variant_aborts_and_names_command(self):
        self.models["qwen4:latest"] = 8192
        rc, out, err = self.executed(["--yes", "--profil", "klein"])
        self.assertEqual(rc, 1)
        # Nichts geschrieben.
        self.assertFalse(os.path.exists(self.env["ORCHESTRA_CONFIG"]))
        # Der Befehl zum Anlegen der Variante wird genannt.
        self.assertIn("num_ctx=32768", err)
        self.assertIn("PARAMETER num_ctx 32768", err)
        self.assertIn("ollama create", err)
        self.assertIn("Modelfile", err)

    def test_entered_model_with_different_num_ctx_adjusts_context(self):
        self.models["qwen4:latest"] = 65536
        self.models["flach:latest"] = 8192
        self.set_is_tty(True)
        # Fünf Fragen, alle mit Enter (Vorschlag) bis auf das Modell: flach:latest eintippen.
        stub = self.set_input([None, "ollama/flach:latest", None, None, None])
        rc, out, err = self.executed([])
        self.assertEqual(rc, 0)
        self.assertEqual(len(stub.questions), 5)
        k = self.loaded_values()
        self.assertEqual(k.values["workers.model"], "ollama/flach:latest")
        self.assertEqual(k.values["workers.context"], 8192)  # an num_ctx der Variante angepasst
        self.assertIn("num_ctx=8192", out)


class TestQuestionsInTerminal(SetupTestCase):
    """TTY-Verhalten: höchstens fünf Fragen mit Vorschlag, Ersetzen-Frage vor den Fragen."""

    def test_five_questions_enter_accepts_all_suggestions(self):
        server, base = start_service_stub()
        self.addCleanup(server.server_close)
        self.env["ORCHESTRA_MEMORY_URL"] = base + "/mcp/"
        self.env["SEARXNG_URL"] = base
        self.models, ollama_server, ollama_base = start_ollama_stub()
        self.addCleanup(ollama_server.server_close)
        self.env["ORCHESTRA_OLLAMA_URL"] = ollama_base
        self.models["qwen4:latest"] = 65536
        self.set_is_tty(True)
        stub = self.set_input([None, None, None, None, None])  # alles per Enter
        rc, out, err = self.executed([])
        self.assertEqual(rc, 0)
        self.assertEqual(len(stub.questions), 5)
        for question in stub.questions:
            self.assertIn("Vorschlag", question)
        k = self.loaded_values()
        self.assertEqual(k.errors, [])
        self.assertEqual(k.values["workers.model"], "ollama/qwen4:latest")
        self.assertEqual(k.values["services.memory"], base + "/mcp/")
        self.assertEqual(k.values["services.search"], base)

    def test_new_address_determines_models_and_context(self):
        new_entry, server, base = start_ollama_stub()
        self.addCleanup(server.server_close)
        new_entry["nur-dort:latest"] = 65536
        self.set_is_tty(True)   # die bisherige Adresse ist nicht erreichbar
        stub = self.set_input([base, None, None, None, None])
        rc, _, err = self.executed([])
        self.assertEqual((rc, len(stub.questions)), (0, 5), err)
        d = self.file_values()
        self.assertEqual((d["services"]["ollama"], d["workers"]["model"]), (base, "ollama/nur-dort:latest"))

    def test_replace_keeps_own_values_and_matching_model(self):
        models, server, base = start_ollama_stub()
        self.addCleanup(server.server_close)
        models.update({"a:latest": 65536, "meins:latest": 65536})
        self.env["ORCHESTRA_OLLAMA_URL"] = base
        Path(self.env["ORCHESTRA_CONFIG"]).write_text(
            '[master]\nbudget_tokens = 50000\n[workers]\nmodel = "ollama/meins:latest"\nmax_compactions = 4\n'
            '[workers.roles.researcher]\nmodel = "ollama/a:latest"\n', encoding="utf-8")
        self.assertEqual(self.executed(["--yes"])[0], 0)
        d = self.file_values()
        self.assertEqual(d["workers"]["model"], "ollama/meins:latest")
        self.assertEqual(d["workers"]["max_compactions"], 4)
        self.assertEqual(d["workers"]["roles"]["researcher"]["model"], "ollama/a:latest")
        self.assertEqual(d["master"]["budget_tokens"], 50000)

    def test_ui_herdr_is_none_as_deviation_when_herdr_missing(self):
        self.set_is_tty(False)
        self.set_herdr(False)
        rc, _, _ = self.executed(["--yes"])
        self.assertEqual(rc, 0)
        with open(self.env["ORCHESTRA_CONFIG"], encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn('\nherdr = "none"', text)  # aktive Abweichung
        self.set_herdr(True)
        rc, _, _ = self.executed(["--yes", "--profil", "klein"])
        self.assertEqual(rc, 0)
        k = self.loaded_values()
        self.assertEqual(k.values["ui.herdr"], "auto")  # Standard, auskommentiert

    def test_declined_replace_changes_nothing_and_stops_asking(self):  # noqa: N802
        path = self.env["ORCHESTRA_CONFIG"]
        with open(path, "w", encoding="utf-8") as f:
            f.write("workers.max_parallel = 4\n")
        self.set_is_tty(True)
        stub = self.set_input([None])  # Ersetzen-Frage mit Enter beantwortet = Nein
        rc, out, err = self.executed([])
        self.assertEqual(rc, 0)
        self.assertIn("Unverändert gelassen", out)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "workers.max_parallel = 4\n")
        self.assertEqual(len(stub.questions), 1)  # keine fünf Folgefragen

    def test_yes_replaces_existing_file(self):
        path = self.env["ORCHESTRA_CONFIG"]
        with open(path, "w", encoding="utf-8") as f:
            f.write("workers.max_parallel = 4\n")
        self.set_is_tty(True)
        stub = self.set_input(["ja", None, None, None, None, None])
        rc, out, err = self.executed([])
        self.assertEqual(rc, 0)
        self.assertNotIn("Unverändert gelassen", out)
        self.assertTrue(os.path.exists(path + ".bak-1"))

    def test_ctrl_c_aborts_and_changes_nothing(self):
        path = self.env["ORCHESTRA_CONFIG"]
        with open(path, "w", encoding="utf-8") as f:
            f.write("workers.max_parallel = 4\n")
        self.set_is_tty(True)
        self.set_input([KeyboardInterrupt()])
        rc, out, err = self.executed([])
        self.assertEqual(rc, 130)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "workers.max_parallel = 4\n")

    def test_invalid_address_input_falls_back_to_suggestion(self):
        self.set_is_tty(True)
        stub = self.set_input(["kein-http", None, None, None, None])
        rc, out, err = self.executed([])
        self.assertEqual(rc, 0)
        self.assertIn("keine gültige Adresse", err)
        k = self.loaded_values()
        self.assertEqual(k.values["services.ollama"], self.env["ORCHESTRA_OLLAMA_URL"])


class TestTomlEscaping(SetupTestCase):
    def test_values_with_special_characters_readable_in_toml(self):
        # Ein Modellname mit Anführungszeichen und Umgekehrtslashplus darf die Datei nicht brechen.
        malicious = 'ollama/"schl"\\umpf:latest'
        values = {name: sch.standard for name, sch in setup_config.SCHEMA.items()}
        values["workers.model"] = malicious
        values["services.memory"] = 'http://ex"el\\"\\ample/mcp/'
        text = setup_config.render_toml(values, "mittel", 65536)
        loaded = tomllib.loads(text)
        # tomllib legt `workers.model = …` als Tabelle workers -> model ab.
        self.assertEqual(loaded["workers"]["model"], malicious)
        self.assertEqual(loaded["services"]["memory"], 'http://ex"el\\"\\ample/mcp/')
        # Und die über konfig.lade() gelesene Datei enthält die Werte wieder.
        path = self.env["ORCHESTRA_CONFIG"]
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        k = orch_config.load_config(project=None, env=self.env)
        self.assertEqual(k.values["workers.model"], malicious)


class TestGraphicMemory(unittest.TestCase):
    """grafikspeicher_mib verdrahtet nvidia-smi-Ausfälle, ohne zu crashen."""

    def test_missing_command_returns_none(self):
        with mock.patch("subprocess.run", side_effect=FileNotFoundError):
            self.assertIsNone(setup_config.graphics_memory_mib())

    def test_timeout_returns_none(self):
        with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("nvidia-smi", 3)):
            self.assertIsNone(setup_config.graphics_memory_mib())

    def test_error_code_returns_none(self):
        result = mock.Mock(returncode=1, stdout="")
        with mock.patch("subprocess.run", return_value=result):
            self.assertIsNone(setup_config.graphics_memory_mib())

    def test_nonsense_output_returns_none(self):
        result = mock.Mock(returncode=0, stdout="N/A\n[bin\ncount]")
        with mock.patch("subprocess.run", return_value=result):
            self.assertIsNone(setup_config.graphics_memory_mib())

    def test_two_gpus_are_summed(self):
        result = mock.Mock(returncode=0, stdout="24576\n24576\n")
        with mock.patch("subprocess.run", return_value=result):
            self.assertEqual(setup_config.graphics_memory_mib(), 49152)


if __name__ == "__main__":
    unittest.main()