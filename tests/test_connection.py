"""Konfiguration und Betriebsart in bin/orchestra, Master-Start und Worker-Aufruf."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import orch_config
import master_mode
import run_master
import run_report

ENV_VAR_NAMES = ("ORCHESTRA_MAX_WORKERS", "ORCHESTRA_MAX_COMPACTIONS", "ORCHESTRA_OLLAMA_URL", "ORCHESTRA_MEMORY_URL", "SEARXNG_URL")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        self.p = self.t / "proj"
        self.p.mkdir()
        self.bin = self.t / "home" / ".local" / "bin"
        self.bin.mkdir(parents=True)
        self.toml, self.env_file = self.t / "config.toml", self.t / "orchestra.env"
        env = {k: v for k, v in os.environ.items() if k not in ENV_VAR_NAMES}
        self.env = dict(env, HOME=str(self.t / "home"), ORCHESTRA_CONFIG=str(self.toml), ORCHESTRA_ENV=str(self.env_file),
                        ORCHESTRA_STATE_DIR=str(self.t / "state"), HERDR_ENV="0", ORCHESTRA_POLL="1")
        p = mock.patch.dict(os.environ, self.env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def program(self, name, text):
        (self.bin / name).write_text("#!/bin/bash\n" + text)
        (self.bin / name).chmod(0o755)

    def cli(self, *args, **env):
        return subprocess.run([str(REPO / "bin" / "orchestra"), *args], cwd=self.p, env=dict(self.env, **env),
                              capture_output=True, text=True, timeout=40)


class Environment(Base):
    def test_values_from_orchestra_env_not_inherited(self):
        self.env_file.write_text("ORCHESTRA_MAX_WORKERS=7\nORCHESTRA_POLL=9\nSEARXNG_URL=\n")
        self.program("claude", 'env > "$HOME/environment"\n')
        r = self.cli("master", ORCHESTRA_MAX_COMPACTIONS="4")
        proc_env = (self.t / "home" / "environment").read_text().splitlines()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse([z for z in proc_env if z.startswith(("ORCHESTRA_MAX_WORKERS=", "SEARXNG_URL="))])
        self.assertIn("ORCHESTRA_MAX_COMPACTIONS=4", proc_env)   # vom Aufrufer gesetzt: bleibt
        self.assertIn("ORCHESTRA_POLL=9", proc_env)              # steht nicht in config.toml: bleibt wie bisher
        self.assertIn("BASH_MAX_OUTPUT_LENGTH=12000", proc_env)
        self.assertIn("workers.max_parallel = 7  [orchestra.env]", self.cli("config", "show").stdout)

    def test_broken_config_holds_worker_back(self):
        self.toml.write_text("[workers\n")
        r = self.cli("worker", "coder", "t", "x")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Konfiguration fehlerhaft", r.stderr)


class Worker(Base):
    def test_role_model_and_overview(self):
        self.toml.write_text('[workers]\nmodel = "ollama/a:1"\n[workers.roles.researcher]\nmodel = "ollama/b:2"\n')
        self.program("opencode", 'printf "%s\\n" "$@" > "$HOME/args"; echo ORCHESTRA_DONE t\n')
        self.cli("worker", "coder", "t", "x")
        args = (self.t / "home" / "args").read_text()
        self.assertIn("--model\nollama/a:1\n", args)
        self.assertNotIn("overview.md", args)
        (self.p / ".orchestra" / "overview.md").write_text("x")
        self.cli("worker", "researcher", "t", "x")
        args = (self.t / "home" / "args").read_text()
        self.assertIn("--model\nollama/b:2\n", args)
        self.assertIn(".orchestra/overview.md", args)


class Mode(Base):
    def file(self):
        return (self.p / ".orchestra" / "config.toml").read_text()

    def test_switch_leaves_rest_of_file_unchanged(self):
        for previous in ("", "[workers]\nmax_compactions = 4\n", '[master]\n# x\nmode = "schnell"  # y\n\n[workers]\nmax_compactions = 4\n',
                       "[master]\n[workers]\nmax_compactions = 4", "[master]"):
            with self.subTest(previous):
                (self.p / ".orchestra").mkdir(exist_ok=True)
                (self.p / ".orchestra" / "config.toml").write_text(previous)
                r = self.cli("mode", "sparsam")
                self.assertIn("Betriebsart sparsam", r.stdout)
                k = orch_config.load_config(str(self.p))
                self.assertEqual((k["master.mode"], k.errors), ("sparsam", []))
                self.assertEqual(k["workers.max_compactions"], 4 if "max_comp" in previous else 3)

    def test_unknown_and_broken_file(self):
        self.assertEqual(self.cli("mode", "turbo").returncode, 2)
        (self.p / ".orchestra").mkdir()
        (self.p / ".orchestra" / "config.toml").write_text("[kaputt\n")
        self.assertEqual(self.cli("mode", "schnell").returncode, 1)
        self.assertEqual(self.file(), "[kaputt\n")

    def test_report_names_mode_and_budget(self):
        k = orch_config.load_config(str(self.p))
        self.assertEqual(run_report.master_line(k, 0), "Betriebsart: ausgewogen")
        log = Path(self.env["HOME"]) / ".claude" / "projects" / "x" / "s1.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"type": "assistant", "timestamp": "2026-01-01T00:00:00Z", "message": {
            "id": "m", "usage": {"input_tokens": 40000, "cache_read_input_tokens": 900000}}}) + "\n")
        with mock.patch.dict(os.environ, CLAUDE_CODE_SESSION_ID="s1"):
            self.assertIn("40000 Token neu gelesen (Budget 30000): überschritten", run_report.master_line(k, 0))
            self.assertIn(" 0 Token", run_report.master_line(k, 1893456000000))   # nur seit Beginn des Laufs


class Master(Base):
    def construct(self):
        args = run_master.build([], home=self.t, cwd=self.p)
        return args, args[args.index("--system-prompt") + 1]

    def test_prompt_contains_mode_without_placeholder(self):
        args, prompt = self.construct()
        self.assertIn("Betriebsart ausgewogen", prompt)
        self.assertIn("30.000 neu gelesene Token", prompt)
        self.assertNotIn("{{", prompt)
        self.assertNotIn("--model", args)
        self.assertIn("mcp__neo4j", " ".join(args))

    def test_without_memory_and_with_model(self):
        self.toml.write_text('[master]\nmodel = "opus"\n[services]\nmemory = "none"\n')
        args, prompt = self.construct()
        self.assertEqual(json.loads(args[args.index("--mcp-config") + 1]), {"mcpServers": {}})
        self.assertEqual(json.loads(args[args.index("--settings") + 1])["hooks"], {})
        self.assertNotIn("search_memories", prompt)
        self.assertIn("# Boundaries", prompt)
        self.assertEqual(args[args.index("--model") + 1], "opus")

    def test_different_backend_is_rejected(self):
        self.toml.write_text('[master]\nbackend = "opencode"\n')
        self.program("claude", "echo gestartet\n")
        r = self.cli("master")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("gibt es noch nicht", r.stderr)


if __name__ == "__main__":
    unittest.main()
