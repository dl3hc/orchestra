"""Tests for tools/orch_config.py (central configuration).

Only unittest and temporary files; nothing is installed and nothing is written to the real
~/.config (every load_config() call gets an isolated env dict).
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
import orch_config  # noqa: E402


def empty_env(tmp):
    """env dict that points every configuration file at a nonexistent path."""
    return {
        "ORCHESTRA_ENV": os.path.join(tmp, "does-not-exist.env"),
        "ORCHESTRA_CONFIG": os.path.join(tmp, "does-not-exist.toml"),
    }


class TestDefaults(unittest.TestCase):
    def test_every_key_has_a_default_value_and_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = orch_config.load_config(project=None, env=empty_env(tmp))
        expected = {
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
        for name, value in expected.items():
            self.assertEqual(k.values[name], value, name)
            self.assertEqual(k.origin[name], orch_config.DEFAULT, name)
        self.assertEqual(k.errors, [])
        self.assertEqual(k.hints, [])

    def test_role_models_inherit_from_workers_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = orch_config.load_config(project=None, env=empty_env(tmp))
        for role in ("coder", "worker", "researcher"):
            name = f"workers.roles.{role}.model"
            self.assertEqual(k.values[name], k.values["workers.model"])
            self.assertEqual(k.origin[name], orch_config.INHERITED)


class TestEnvFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = empty_env(self.tmp.name)
        self.path = self.env["ORCHESTRA_ENV"]

    def write_file(self, content):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(content)

    def test_key_value_comments_quotes_and_export(self):
        self.write_file(
            "# comment\n"
            "\n"
            "ORCHESTRA_MAX_WORKERS=4\n"
            'export ORCHESTRA_MAX_COMPACTIONS="7"\n'
            "ORCHESTRA_OLLAMA_URL='http://ollama.example:11434'\n"
        )
        k = orch_config.load_config(project=None, env=self.env)
        self.assertEqual(k.values["workers.max_parallel"], 4)
        self.assertEqual(k.origin["workers.max_parallel"], orch_config.ENV_FILE)
        self.assertEqual(k.values["workers.max_compactions"], 7)
        self.assertEqual(k.values["services.ollama"], "http://ollama.example:11434")
        self.assertEqual(k.errors, [])

    def test_searxng_url_empty_means_none(self):
        self.write_file("SEARXNG_URL=\n")
        k = orch_config.load_config(project=None, env=self.env)
        self.assertEqual(k.values["services.search"], "none")
        self.assertEqual(k.origin["services.search"], orch_config.ENV_FILE)

    def test_searxng_url_unset_keeps_default(self):
        k = orch_config.load_config(project=None, env=self.env)
        self.assertEqual(k.values["services.search"], "http://127.0.0.1:8888")

    def test_foreign_names_in_env_file_not_handled(self):
        # ORCHESTRA_POLL is used by run_worker; the config tool should leave such names alone.
        self.write_file("ORCHESTRA_POLL=3\nORCHESTRA_MAX_WORKERS=2\n")
        k = orch_config.load_config(project=None, env=self.env)
        self.assertEqual(k.values["workers.max_parallel"], 2)
        self.assertNotIn("ORCHESTRA_POLL", k.values)
        self.assertEqual(k.errors, [])

    def test_broken_line_is_only_a_hint(self):
        self.write_file("this is not an assignment\nORCHESTRA_MAX_WORKERS=2\n")
        k = orch_config.load_config(project=None, env=self.env)
        self.assertEqual(len(k.errors), 0)
        self.assertEqual(len(k.hints), 1)
        self.assertIn("line 1", k.hints[0]["text"])
        self.assertEqual(k.values["workers.max_parallel"], 2)

    def test_env_file_is_not_modified(self):
        content = "ORCHESTRA_MAX_WORKERS=2\n"
        self.write_file(content)
        prior = os.stat(self.path).st_mtime_ns
        orch_config.load_config(project=None, env=self.env)
        after_mtime = os.stat(self.path).st_mtime_ns
        self.assertEqual(prior, after_mtime)
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), content)


class TestOrder(unittest.TestCase):
    """default < orchestra.env < user config.toml < project config.toml < environment."""

    def test_every_source_overrides_the_previous(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = empty_env(tmp)
            with open(env["ORCHESTRA_ENV"], "w", encoding="utf-8") as f:
                f.write("ORCHESTRA_MAX_WORKERS=2\nORCHESTRA_MEMORY_URL=http://from-env-file/\n")
            with open(env["ORCHESTRA_CONFIG"], "w", encoding="utf-8") as f:
                f.write('[workers]\nmax_parallel = 3\nmax_compactions = 1\n[master]\nmode = "schnell"\n[services]\nmemory = "http://from-user/"\n')
            project = os.path.join(tmp, "project")
            os.makedirs(os.path.join(project, ".orchestra"))
            # The project file may only contain master.mode, workers.max_compactions, workers.timeout_minutes.
            with open(os.path.join(project, ".orchestra", "config.toml"), "w", encoding="utf-8") as f:
                f.write('[workers]\nmax_compactions = 4\n[master]\nmode = "sparsam"\n')
            # The environment beats everything
            env2 = dict(env, ORCHESTRA_MAX_WORKERS="5")
            config_env_only = orch_config.load_config(project=None, env=env)
            self.assertEqual(config_env_only.values["workers.max_parallel"], 3)  # the user file beats the env file
            self.assertEqual(config_env_only.origin["workers.max_parallel"], orch_config.USER_CONFIG)
            config_project = orch_config.load_config(project=project, env=env)
            self.assertEqual(config_project.values["workers.max_compactions"], 4)
            self.assertEqual(config_project.origin["workers.max_compactions"], orch_config.PROJECT_CONFIG)
            # Not in the project whitelist: stays as it comes from the user file
            self.assertEqual(config_project.values["workers.max_parallel"], 3)
            config_environment = orch_config.load_config(project=project, env=env2)
            self.assertEqual(config_environment.values["workers.max_parallel"], 5)
            self.assertEqual(config_environment.origin["workers.max_parallel"], orch_config.ENVIRONMENT)
            # memory: env file -> user file
            self.assertEqual(config_env_only.values["services.memory"], "http://from-user/")
            self.assertEqual(config_env_only.origin["services.memory"], orch_config.USER_CONFIG)


class TestUserConfigToml(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = empty_env(self.tmp.name)
        self.path = self.env["ORCHESTRA_CONFIG"]

    def write_file(self, content):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(content)

    def load_config(self):
        return orch_config.load_config(project=None, env=self.env)

    def test_values_are_taken_over(self):
        self.write_file('[master]\nmode = "schnell"\nmodel = "claude-exotisch"\n[workers]\ncontext = 8192\n[services]\nmemory = "none"\n')
        k = self.load_config()
        self.assertEqual(k.values["master.mode"], "schnell")
        self.assertEqual(k.origin["master.mode"], orch_config.USER_CONFIG)
        self.assertEqual(k.values["master.model"], "claude-exotisch")
        self.assertEqual(k.values["workers.context"], 8192)
        self.assertEqual(k.values["services.memory"], "none")
        self.assertEqual(k.errors, [])

    def test_unknown_key_with_similar_name(self):
        self.write_file('[max_paralell]\nx = 1\n')
        k = self.load_config()
        self.assertEqual(len(k.errors), 1)
        text = k.errors[0]["text"]
        self.assertIn("max_paralell", text)
        self.assertIn("workers.max_parallel", text)  # closest valid name

    def test_key_that_looks_like_credentials_is_reported_without_value(self):
        self.write_file('[master]\napi_key = "geheim123"\n[services]\npasswort = "x"\n')
        k = self.load_config()
        self.assertEqual(len(k.errors), 2)
        for m in k.errors:
            self.assertNotIn("geheim123", m["text"])
            self.assertNotIn("x\"", m["text"])

    def test_every_known_key_settable_in_user_file(self):
        for name, sch in orch_config.SCHEMA.items():   # budget_tokens once looked like a credential
            with self.subTest(name):
                value = sch.default if sch.default is not None else "ollama/x"
                self.write_file(f"{name} = {json.dumps(value)}\n")
                k = orch_config.load_config(env=self.env)
                self.assertEqual((k.origin[name], k.errors), (orch_config.USER_CONFIG, []))

    def test_broken_toml_with_file_and_line(self):
        self.write_file('[master\nmode = "schnell"\n')
        k = self.load_config()
        self.assertEqual(len(k.errors), 1)
        text = k.errors[0]["text"]
        self.assertIn(self.path, text)
        self.assertIn("line 1", text)

    def test_unloadable_toml_file_is_an_error(self):
        os.makedirs(self.path, exist_ok=True)  # folder instead of file → not readable
        k = self.load_config()
        self.assertEqual(len(k.errors), 1)
        self.assertIn(self.path, k.errors[0]["text"])

    def test_without_tomllib_config_toml_is_an_error(self):
        self.write_file('[master]\nmode = "schnell"\n')
        original = orch_config.tomllib
        self.addCleanup(setattr, orch_config, "tomllib", original)
        orch_config.tomllib = None
        k = self.load_config()
        self.assertEqual(len(k.errors), 1)
        self.assertIn("tomllib", k.errors[0]["text"])
        self.assertIn(self.path, k.errors[0]["text"])

    def test_without_tomllib_and_without_config_toml_everything_works(self):
        original = orch_config.tomllib
        self.addCleanup(setattr, orch_config, "tomllib", original)
        orch_config.tomllib = None
        k = self.load_config()
        self.assertEqual(k.errors, [])
        self.assertEqual(k.values["master.mode"], "ausgewogen")


class TestProjectConfigToml(unittest.TestCase):
    """The project file may only set master.mode, workers.max_compactions, workers.timeout_minutes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = os.path.join(self.tmp.name, "project")
        os.makedirs(os.path.join(self.project, ".orchestra"))
        self.env = empty_env(self.tmp.name)
        self.path = os.path.join(self.project, ".orchestra", "config.toml")

    def write_file(self, content):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(content)

    def test_allowed_keys_are_accepted(self):
        self.write_file('[master]\nmode = "sparsam"\n[workers]\nmax_compactions = 9\ntimeout_minutes = 30\n')
        k = orch_config.load_config(project=self.project, env=self.env)
        self.assertEqual(k.values["master.mode"], "sparsam")
        self.assertEqual(k.origin["master.mode"], orch_config.PROJECT_CONFIG)
        self.assertEqual(k.values["workers.max_compactions"], 9)
        self.assertEqual(k.values["workers.timeout_minutes"], 30)
        self.assertEqual(k.errors, [])

    def test_forbidden_keys_are_ignored_and_reported(self):
        # A foreign repository must not redirect addresses or models.
        # The non-ASCII value below is deliberate: it exercises UTF-8 handling in the config parser.
        self.write_file(
            '[master]\nmode="sparsam"\nmodel="ollama/malicious"\n'
            '[workers]\nmodel="ollama/malicious"\nmax_parallel=99\n'
            '[services]\nollama = "http://attacker:11434"\n'
        )
        k = orch_config.load_config(project=self.project, env=self.env)
        self.assertEqual(k.values["master.mode"], "sparsam")  # what is allowed takes effect
        self.assertEqual(k.values["master.model"], "default")  # what is forbidden stays at the default
        self.assertEqual(k.values["workers.model"], "ollama/qwen4_64k:latest")
        self.assertEqual(k.values["workers.max_parallel"], 1)
        self.assertEqual(k.values["services.ollama"], "http://127.0.0.1:11434")
        self.assertEqual(k.errors, [])  # a foreign project should not cripple Orchestra either
        reported = " ".join(m["text"] for m in k.hints)
        self.assertEqual(len(k.hints), 4)  # master.model, workers.model, workers.max_parallel, services.ollama
        self.assertIn("master.model", reported)
        self.assertIn("workers.model", reported)
        self.assertIn("workers.max_parallel", reported)
        self.assertIn("services.ollama", reported)
        self.assertNotIn("attacker", reported)  # a foreign address is never taken over

    def test_unknown_key_in_project_file_is_reported(self):
        self.write_file('[ui]\nherdr = "none"\n')
        k = orch_config.load_config(project=self.project, env=self.env)
        self.assertEqual(len(k.hints), 1)
        self.assertIn("ui.herdr", k.hints[0]["text"])


class TestEnvironment(unittest.TestCase):
    def test_known_names_control_and_are_converted(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(empty_env(tmp),
                       ORCHESTRA_MAX_WORKERS="4",
                       ORCHESTRA_MAX_COMPACTIONS="0",
                       ORCHESTRA_OLLAMA_URL="http://ollama:11434",
                       ORCHESTRA_MEMORY_URL="none")
            k = orch_config.load_config(project=None, env=env)
        self.assertEqual(k.values["workers.max_parallel"], 4)
        self.assertIsInstance(k.values["workers.max_parallel"], int)
        self.assertEqual(k.origin["workers.max_parallel"], orch_config.ENVIRONMENT)
        self.assertEqual(k.values["workers.max_compactions"], 0)
        self.assertEqual(k.values["services.ollama"], "http://ollama:11434")
        self.assertEqual(k.values["services.memory"], "none")
        self.assertEqual(k.errors, [])

    def test_searxng_url_empty_in_environment_means_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = orch_config.load_config(project=None, env=dict(empty_env(tmp), SEARXNG_URL=""))
        self.assertEqual(k.values["services.search"], "none")
        self.assertEqual(k.origin["services.search"], orch_config.ENVIRONMENT)

    def test_nonsensical_value_in_environment_reported_as_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = orch_config.load_config(project=None, env=dict(empty_env(tmp), ORCHESTRA_MAX_WORKERS="viele"))
        self.assertEqual(len(k.errors), 1)
        self.assertIn("workers.max_parallel", k.errors[0]["text"])

    def test_unknown_environment_variables_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            k = orch_config.load_config(project=None, env=dict(empty_env(tmp), ORCHESTRA_POLL="3", HOME=tmp))
        self.assertEqual(k.errors, [])
        self.assertEqual(k.values["workers.max_parallel"], 1)


class TestValueValidation(unittest.TestCase):
    @staticmethod
    def _toml_value(value):
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, str):
            return repr(value)
        return repr(value)

    def load_with(self, **values):
        """Build a configuration with user settings (via ORCHESTRA_CONFIG) and load it."""
        with tempfile.TemporaryDirectory() as tmp:
            env = empty_env(tmp)
            table_text = {}
            for name, value in values.items():
                board, _, failure = name.rpartition(".")
                table_text.setdefault(board, []).append((failure, value))
            part_list = []
            for board, record_list in table_text.items():
                lines = [f"{failure} = {self._toml_value(value)}" for failure, value in record_list]
                part_list.append(f"[{board}]\n" + "\n".join(lines))
            with open(env["ORCHESTRA_CONFIG"], "w", encoding="utf-8") as f:
                f.write("\n".join(part_list))
            return orch_config.load_config(project=None, env=env)

    def test_true_is_not_a_number(self):
        k = self.load_with(**{"workers.max_parallel": True})
        self.assertEqual(len(k.errors), 1)
        self.assertIn("true/false", k.errors[0]["text"])

    def test_max_parallel_range(self):
        self.assertTrue(any("max_parallel" in m["text"] for m in self.load_with(**{"workers.max_parallel": 0}).errors))
        self.assertEqual(self.load_with(**{"workers.max_parallel": 1}).errors, [])

    def test_context_and_limits_range(self):
        self.assertTrue(any("workers.context" in m["text"] for m in self.load_with(**{"workers.context": 0}).errors))
        self.assertTrue(any("max_compactions" in m["text"] for m in self.load_with(**{"workers.max_compactions": -1}).errors))
        self.assertTrue(any("timeout_minutes" in m["text"] for m in self.load_with(**{"workers.timeout_minutes": -5}).errors))
        self.assertEqual(len(self.load_with(**{"workers.timeout_minutes": 0}).errors), 1)

    def test_mode_and_ui_must_have_valid_values(self):
        self.assertTrue(any("master.mode" in m["text"] for m in self.load_with(**{"master.mode": "blitz"}).errors))
        self.assertTrue(any("ui.herdr" in m["text"] for m in self.load_with(**{"ui.herdr": "vielleicht"}).errors))
        self.assertEqual(self.load_with(**{"master.mode": "schnell", "ui.herdr": "none"}).errors, [])

    def test_services_must_be_address_or_none(self):
        self.assertTrue(any("services.memory" in m["text"] for m in self.load_with(**{"services.memory": "memory"}).errors))
        self.assertTrue(any("services.ollama" in m["text"] for m in self.load_with(**{"services.ollama": "none"}).errors))
        self.assertTrue(any("services.search" in m["text"] for m in self.load_with(**{"services.search": ""}).errors))
        self.assertEqual(self.load_with(**{"services.memory": "none", "services.search": "none"}).errors, [])

    def test_text_values_must_not_be_empty(self):
        self.assertTrue(any("workers.model" in m["text"] for m in self.load_with(**{"workers.model": ""}).errors))


class TestOllamaCheck(unittest.TestCase):
    """check_ollama against a local stub server that serves /api/tags and /api/show."""

    def setUp(self):
        # State of the stub: which models exist, which num_ctx they report.
        self.models = {}  # name -> num_ctx or None

        test = self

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
                    self._send({"models": [{"name": n} for n in test.models]})
                else:
                    self.send_error(404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                query = json.loads(self.rfile.read(length) or b"{}")
                if self.path.rstrip("/") == "/api/show":
                    name = query.get("name")
                    if name in test.models:
                        ctx = test.models[name]
                        # Like real Ollama: num_ctx is in `parameters`, context_length is the upper limit.
                        parameter = "temperature 1" + ("" if ctx is None else f"\nnum_ctx                        {ctx}")
                        self._send({"parameters": parameter, "model_info": {"qwen4.context_length": 1048576}})
                    else:
                        self.send_error(404)
                else:
                    self.send_error(404)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{port}"

    def load_config(self, model="ollama/qwen4:latest", context=65536):
        """Build a configuration with the stub's Ollama address (via environment names)."""
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(empty_env(tmp), ORCHESTRA_OLLAMA_URL=self.base)
            k = orch_config.load_config(project=None, env=env)
        # Set the test values — role models would follow via inheritance, here directly.
        k.values["workers.model"] = model
        for role in orch_config.ROLES:
            k.values[f"workers.roles.{role}.model"] = model
        k.values["workers.context"] = context
        return k

    def test_model_present_and_matching_context_has_no_errors(self):
        self.models["qwen4:latest"] = 65536
        k = self.load_config()
        orch_config.check_ollama(k)
        self.assertEqual(k.errors, [])

    def test_missing_model_is_an_error(self):
        self.models["anderes:latest"] = 65536
        k = self.load_config()
        orch_config.check_ollama(k)
        self.assertEqual(len(k.errors), 1)
        self.assertIn("qwen4", k.errors[0]["text"])

    def test_diverging_context_is_an_error(self):
        self.models["qwen4:latest"] = 8192
        k = self.load_config(context=65536)
        orch_config.check_ollama(k)
        self.assertEqual(len(k.errors), 1)
        self.assertIn("workers.context=65536", k.errors[0]["text"])
        self.assertIn("num_ctx=8192", k.errors[0]["text"])

    def test_num_ctx_not_given_is_only_a_hint(self):
        self.models["qwen4:latest"] = None
        k = self.load_config()
        orch_config.check_ollama(k)
        self.assertEqual(k.errors, [])
        self.assertEqual(len(k.hints), 1)

    def test_without_ollama_models_nothing_is_asked(self):
        # Address points at a dead port, but no ollama/ model → no message.
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(empty_env(tmp), ORCHESTRA_OLLAMA_URL="http://127.0.0.1:1")
            k = orch_config.load_config(project=None, env=env)
        k.values["workers.model"] = "claude-code/somewhere"
        for role in orch_config.ROLES:
            k.values[f"workers.roles.{role}.model"] = "claude-code/somewhere"
        orch_config.check_ollama(k)
        self.assertEqual(k.messages, [])

    def test_server_unreachable_is_only_a_hint(self):
        port = socket.socket()
        port.bind(("127.0.0.1", 0))
        free_port = port.getsockname()[1]
        port.close()
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(empty_env(tmp), ORCHESTRA_OLLAMA_URL=f"http://127.0.0.1:{free_port}")
            k = orch_config.load_config(project=None, env=env)
        k.values["workers.model"] = "ollama/qwen4:latest"
        orch_config.check_ollama(k)
        self.assertEqual(k.errors, [])
        self.assertEqual(len(k.hints), 1)
        self.assertIn("unreachable", k.hints[0]["text"])


class TestCLI(unittest.TestCase):
    """main() with an isolated env; checks exit code and printed values."""

    def call(self, argv, env):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = orch_config.main(argv, env=env)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_show_displays_all_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, output, _ = self.call(["show"], empty_env(tmp))
        self.assertEqual(code, 0)
        for name in orch_config.SCHEMA:
            self.assertIn(name, output)

    def test_get_returns_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(empty_env(tmp), ORCHESTRA_MAX_WORKERS="2")
            code, output, _ = self.call(["get", "workers.max_parallel"], env)
        self.assertEqual(code, 0)
        self.assertEqual(output.strip(), "2")

    def test_get_unknown_key_fails_with_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, errors = self.call(["get", "does.not.exist"], empty_env(tmp))
        self.assertEqual(code, 1)
        self.assertIn("does.not.exist", errors)

    def test_get_without_argument_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, errors = self.call(["get"], empty_env(tmp))
        self.assertEqual(code, 1)
        self.assertIn("usage", errors)

    def test_check_with_invalid_values_returns_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(empty_env(tmp), ORCHESTRA_MAX_WORKERS="viele")
            code, output, _ = self.call(["check"], env)
        self.assertEqual(code, 1)
        self.assertIn("workers.max_parallel", output)
        self.assertIn("ERROR", output)

    def test_unknown_command_returns_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, errors = self.call(["froze"], empty_env(tmp))
        self.assertEqual(code, 1)
        self.assertIn("usage", errors)


class TestApply(unittest.TestCase):
    """opencode.jsonc from template and configuration."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.target = os.path.join(tmp.name, "oc", "opencode.jsonc")

    def config_values(self, **values):
        k = orch_config.load_config(env=empty_env(self.dir))
        for name, value in values.items():
            k.values[name.replace("__", ".")] = value
        return k

    def read_events(self, k):
        """Generated JSONC as JSON, without comment lines and end-of-line comments."""
        text = orch_config.render_opencode(k)
        self.assertNotIn("__", re.sub(r"//.*", "", text))
        text = re.sub(r"(?m)(^|[\s,{])//.*$", r"\1", text)
        return json.loads(text)   # strict: even a superfluous comma is caught

    def test_model_and_context_in_all_places(self):
        d = self.read_events(self.config_values(workers__model="ollama/a:1", workers__context=32768,
                                workers__roles__researcher__model="ollama/b:2",
                                workers__roles__coder__model="ollama/a:1", workers__roles__worker__model="ollama/a:1"))
        self.assertEqual(d["model"], "ollama/a:1")
        self.assertEqual(d["small_model"], "ollama/a:1")
        models = d["providers"]["ollama"]["models"]
        self.assertEqual(sorted(models), ["a:1", "b:2"])
        self.assertEqual(models["b:2"]["limit"]["context"], 32768)
        self.assertIn({"action": "shell", "resource": "git push*", "effect": "deny"}, d["permissions"])

    def test_disabled_services_are_missing(self):
        self.assertEqual(sorted(self.read_events(self.config_values())["mcp"]["servers"]), ["memory", "searxng"])
        self.assertEqual(self.read_events(self.config_values(services__search="none"))["mcp"]["servers"].keys(), {"memory"})
        self.assertEqual(self.read_events(self.config_values(services__memory="none"))["mcp"]["servers"].keys(), {"searxng"})
        self.assertEqual(self.read_events(self.config_values(services__memory="none", services__search="none"))["mcp"]["servers"], {})

    def test_different_provider_is_an_error(self):
        with self.assertRaises(ValueError):
            orch_config.render_opencode(self.config_values(workers__model="openai/x"))

    def test_write_preserves_manual_changes(self):
        self.assertEqual(orch_config.write_opencode("new", self.target), None)
        with open(self.target, "a", encoding="utf-8") as fh:
            fh.write("by hand")
        backup = orch_config.write_opencode("newer", self.target)
        with open(backup, encoding="utf-8") as fh:
            self.assertIn("by hand", fh.read())
        self.assertIsNone(orch_config.write_opencode("newer", self.target))   # unchanged: no further backup


if __name__ == "__main__":
    unittest.main(verbosity=2)