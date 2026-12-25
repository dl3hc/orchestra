"""Tests for tools/setup_config.py (setup of the user configuration, brief t6a-init).

Only unittest, temporary files and local HTTP stubs; nothing is installed and nothing is written to
the real ~/.config. Every main() call gets an isolated env dict (every ORCHESTRA_* environment
variable points to test paths or closed ports); is_tty, read_input, herdr_on_path and
graphics_memory_mib are replaced so the tests never depend on a real terminal or real services.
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
    """A port on localhost where nothing listens (for testing unreachability)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def start_ollama_stub():
    """Local HTTP server like Ollama: GET /api/tags, POST /api/show. Returns (models, server, base)."""
    models = {}  # name -> num_ctx or None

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
                    # Like the real Ollama: num_ctx is a line in the `parameters` text field.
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
    """Local HTTP server that answers every request with 200 (for memory/search reachability)."""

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
    """Replaces read_input and provides fixed answers in order.

    An entry can be an exception (e.g. KeyboardInterrupt), which is then raised.
    """

    def __init__(self, replies):
        self.replies = list(replies)
        self.questions = []

    def __call__(self, text):
        self.questions.append(text)
        if not self.replies:
            raise AssertionError(f"Unexpected question: {text!r}")
        answer = self.replies.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class SetupTestCase(unittest.TestCase):
    """Common base: isolated env, closed ports as default, no real terminal."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # All service addresses point to closed ports: never touch real services.
        self.env = {
            "ORCHESTRA_ENV": os.path.join(self.tmp.name, "does-not-exist.env"),
            "ORCHESTRA_CONFIG": os.path.join(self.tmp.name, "config.toml"),
            "ORCHESTRA_OLLAMA_URL": f"http://127.0.0.1:{closed_port()}",
            "ORCHESTRA_MEMORY_URL": f"http://127.0.0.1:{closed_port()}/mcp/",
            "SEARXNG_URL": f"http://127.0.0.1:{closed_port()}",
        }
        self.set_is_tty(False)
        self.set_herdr(False)
        self.set_graphics_memory(24576)

    # --- Swappable building blocks (deterministic, independent of the real terminal/machine) ---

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

    # --- Helper functions ---

    def executed(self, argv, env=None):
        """Call main(), capture output; returns (exit code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = setup_config.main(argv, env=self.env if env is None else env)
        return rc, out.getvalue(), err.getvalue()

    def loaded_values(self):
        """Read the written file back via load_config() (origin and check)."""
        return orch_config.load_config(project=None, env=self.env)

    def file_values(self):
        """Read the written file directly with tomllib (without the env override of load_config()).

        Note: tomllib stores `workers.model = …` as a nested table; the caller therefore accesses
        it as loaded["group"]["key"], not by the flat name.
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
        self.assertEqual(setup_config._parse(["--profil", "gross"])[1], "groß")  # ASCII spelling
        self.assertEqual(setup_config._parse(["--profil=klein"])[1], "klein")

    def test_parse_unknown_argument_or_profile(self):
        with self.assertRaises(ValueError):
            setup_config._parse(["--nonsense"])
        with self.assertRaises(ValueError):
            setup_config._parse(["--profil", "riesig"])
        with self.assertRaises(ValueError):
            setup_config._parse(["--profil"])  # value missing

    def test_unknown_argument_returns_exit_1_and_usage(self):
        # main() fails while parsing, before anything is read or written; env does not matter.
        rc, out, err = _capture_main(["--nonsense"], env={})
        self.assertEqual(rc, 1)
        self.assertIn("unknown argument", err)
        self.assertIn("orchestra init [--yes] [--profil klein|mittel|groß]", err)

    def test_help_lists_profiles_with_measurement_info(self):
        rc, out, err = _capture_main(["--help"], env={})
        self.assertEqual(rc, 0)
        usage = out + err
        self.assertIn("32768 — not measured", usage)
        self.assertIn("131072 — not measured", usage)
        self.assertIn("65536 — measured", usage)
        self.assertIn("--yes", usage)


def _capture_main(argv, env):
    """Call main() with the given env (for pure command-line tests without files)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = setup_config.main(argv, env=env)
    return rc, out.getvalue(), err.getvalue()


class TestWithoutTerminal(SetupTestCase):
    """--yes or no TTY: never ask, accept suggestions, existing file only replaced with --yes."""

    def test_ollama_unreachable_keeps_address_and_model(self):
        rc, out, err = self.executed(["--yes"])
        self.assertEqual(rc, 0)
        # Check the file content directly: load_config() lets the environment win, so do not check there.
        file = self.file_values()
        # Previous address remains, as reported.
        self.assertEqual(file["services"]["ollama"], self.env["ORCHESTRA_OLLAMA_URL"])
        self.assertIn("keeping the previous address", out)
        # workers.model/context are at the default value -> commented out in the file,
        # the effective value comes from the default (readable back without the env override).
        with open(self.env["ORCHESTRA_CONFIG"], encoding="utf-8") as fh:
            raw_text = fh.read()
        active = [line for line in raw_text.splitlines() if line.startswith("workers.")]
        self.assertEqual(active, [])
        self.assertEqual(self.loaded_values().values["workers.model"], "ollama/qwen4_64k:latest")
        # Unreachable services are suggested as "none".
        self.assertEqual(file["services"]["memory"], "none")
        self.assertEqual(file["services"]["search"], "none")
        # orchestra.env is never created or changed.
        self.assertFalse(os.path.exists(self.env["ORCHESTRA_ENV"]))
        # The generated file is readable without errors.
        self.assertEqual(self.loaded_values().errors, [])

    def test_existing_file_replaced_only_with_yes_and_backed_up(self):
        path = self.env["ORCHESTRA_CONFIG"]
        with open(path, "w", encoding="utf-8") as f:
            f.write("workers.max_parallel = 4\n")
        # Without terminal and without --yes: abort, change nothing.
        rc, out, err = self.executed([])
        self.assertEqual(rc, 1)
        self.assertIn("--yes", err)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "workers.max_parallel = 4\n")
        # With --yes: replace, previous version as .bak-1.
        rc, _, _ = self.executed(["--yes"])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(path + ".bak-1"))
        with open(path + ".bak-1", encoding="utf-8") as f:
            self.assertEqual(f.read(), "workers.max_parallel = 4\n")
        # Again with the same profile: content identical, no second backup.
        rc, _, _ = self.executed(["--yes"])
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(path + ".bak-2"))
        # A different profile changes the content -> .bak-2.
        rc, _, _ = self.executed(["--yes", "--profil", "klein"])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(path + ".bak-2"))

    def test_non_local_ollama_does_not_report_local_gpu_memory(self):
        self.env["ORCHESTRA_OLLAMA_URL"] = "http://ollama.example.invalid:11434"
        rc, out, err = self.executed(["--yes"])
        self.assertEqual(rc, 0)
        # No statement about the local graphics memory, plus a note.
        self.assertNotIn("Graphics memory (this machine)", out)
        joined = out + err
        self.assertIn("does not point to this machine", joined)

    def test_output_names_path_and_next_steps(self):
        rc, out, err = self.executed(["--yes"])
        self.assertEqual(rc, 0)
        self.assertIn(self.env["ORCHESTRA_CONFIG"], out)
        self.assertIn("orchestra config check", out)
        self.assertIn("orchestra config apply", out)


class TestWithOllamaStub(SetupTestCase):
    """Detection against a local Ollama stub: model choice, profile context, abort."""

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
        self.assertIn("Ollama reachable", out)

    def test_small_profile_is_marked_as_not_measured(self):
        self.models["qwen4:latest"] = 32768
        rc, out, err = self.executed(["--yes", "--profil", "klein"])
        self.assertEqual(rc, 0)
        k = self.loaded_values()
        self.assertEqual(k.values["workers.context"], 32768)
        self.assertIn("not measured", out)

    def test_without_matching_variant_aborts_and_names_command(self):
        self.models["qwen4:latest"] = 8192
        rc, out, err = self.executed(["--yes", "--profil", "klein"])
        self.assertEqual(rc, 1)
        # Nothing written.
        self.assertFalse(os.path.exists(self.env["ORCHESTRA_CONFIG"]))
        # The command to create the variant is named.
        self.assertIn("num_ctx=32768", err)
        self.assertIn("PARAMETER num_ctx 32768", err)
        self.assertIn("ollama create", err)
        self.assertIn("Modelfile", err)

    def test_entered_model_with_different_num_ctx_adjusts_context(self):
        self.models["qwen4:latest"] = 65536
        self.models["flach:latest"] = 8192
        self.set_is_tty(True)
        # Five questions, all with Enter (suggestion) except the model: type flach:latest.
        stub = self.set_input([None, "ollama/flach:latest", None, None, None])
        rc, out, err = self.executed([])
        self.assertEqual(rc, 0)
        self.assertEqual(len(stub.questions), 5)
        k = self.loaded_values()
        self.assertEqual(k.values["workers.model"], "ollama/flach:latest")
        self.assertEqual(k.values["workers.context"], 8192)  # adjusted to num_ctx of the variant
        self.assertIn("num_ctx=8192", out)


class TestQuestionsInTerminal(SetupTestCase):
    """TTY behaviour: at most five questions with suggestion, replace question before the questions."""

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
        stub = self.set_input([None, None, None, None, None])  # everything via Enter
        rc, out, err = self.executed([])
        self.assertEqual(rc, 0)
        self.assertEqual(len(stub.questions), 5)
        for question in stub.questions:
            self.assertIn("suggestion", question)
        k = self.loaded_values()
        self.assertEqual(k.errors, [])
        self.assertEqual(k.values["workers.model"], "ollama/qwen4:latest")
        self.assertEqual(k.values["services.memory"], base + "/mcp/")
        self.assertEqual(k.values["services.search"], base)

    def test_new_address_determines_models_and_context(self):
        new_entry, server, base = start_ollama_stub()
        self.addCleanup(server.server_close)
        new_entry["only-there:latest"] = 65536
        self.set_is_tty(True)   # the previous address is not reachable
        stub = self.set_input([base, None, None, None, None])
        rc, _, err = self.executed([])
        self.assertEqual((rc, len(stub.questions)), (0, 5), err)
        d = self.file_values()
        self.assertEqual((d["services"]["ollama"], d["workers"]["model"]), (base, "ollama/only-there:latest"))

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
        self.assertIn('\nherdr = "none"', text)  # active deviation
        self.set_herdr(True)
        rc, _, _ = self.executed(["--yes", "--profil", "klein"])
        self.assertEqual(rc, 0)
        k = self.loaded_values()
        self.assertEqual(k.values["ui.herdr"], "auto")  # default, commented out

    def test_declined_replace_changes_nothing_and_stops_asking(self):  # noqa: N802
        path = self.env["ORCHESTRA_CONFIG"]
        with open(path, "w", encoding="utf-8") as f:
            f.write("workers.max_parallel = 4\n")
        self.set_is_tty(True)
        stub = self.set_input([None])  # replace question answered with Enter = no
        rc, out, err = self.executed([])
        self.assertEqual(rc, 0)
        self.assertIn("Left unchanged", out)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "workers.max_parallel = 4\n")
        self.assertEqual(len(stub.questions), 1)  # no five follow-up questions

    def test_yes_replaces_existing_file(self):
        path = self.env["ORCHESTRA_CONFIG"]
        with open(path, "w", encoding="utf-8") as f:
            f.write("workers.max_parallel = 4\n")
        self.set_is_tty(True)
        stub = self.set_input(["yes", None, None, None, None, None])
        rc, out, err = self.executed([])
        self.assertEqual(rc, 0)
        self.assertNotIn("Left unchanged", out)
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
        # The answer below is deliberately German (non-ASCII) invalid input, kept on purpose.
        stub = self.set_input(["not-http", None, None, None, None])
        rc, out, err = self.executed([])
        self.assertEqual(rc, 0)
        self.assertIn("is not a valid address", err)
        k = self.loaded_values()
        self.assertEqual(k.values["services.ollama"], self.env["ORCHESTRA_OLLAMA_URL"])


class TestTomlEscaping(SetupTestCase):
    def test_values_with_special_characters_readable_in_toml(self):
        # A model name with quotes and backslash-plus must not break the file.
        malicious = 'ollama/"schl"\\umpf:latest'
        values = {name: sch.default for name, sch in setup_config.SCHEMA.items()}
        values["workers.model"] = malicious
        values["services.memory"] = 'http://ex"el\\"\\ample/mcp/'
        text = setup_config.render_toml(values, "mittel", 65536)
        loaded = tomllib.loads(text)
        # tomllib stores `workers.model = …` as table workers -> model.
        self.assertEqual(loaded["workers"]["model"], malicious)
        self.assertEqual(loaded["services"]["memory"], 'http://ex"el\\"\\ample/mcp/')
        # And the file read back via load_config() contains the values again.
        path = self.env["ORCHESTRA_CONFIG"]
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        k = orch_config.load_config(project=None, env=self.env)
        self.assertEqual(k.values["workers.model"], malicious)


class TestGraphicMemory(unittest.TestCase):
    """graphics_memory_mib handles nvidia-smi failures without crashing."""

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