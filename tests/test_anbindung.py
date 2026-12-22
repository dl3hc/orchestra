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
import konfig
import modus
import run_master
import run_report

NAMEN = ("ORCHESTRA_MAX_WORKERS", "ORCHESTRA_MAX_COMPACTIONS", "ORCHESTRA_OLLAMA_URL", "ORCHESTRA_MEMORY_URL", "SEARXNG_URL")


class Basis(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        self.p = self.t / "proj"
        self.p.mkdir()
        self.bin = self.t / "home" / ".local" / "bin"
        self.bin.mkdir(parents=True)
        self.toml, self.envdatei = self.t / "config.toml", self.t / "orchestra.env"
        env = {k: v for k, v in os.environ.items() if k not in NAMEN}
        self.env = dict(env, HOME=str(self.t / "home"), ORCHESTRA_CONFIG=str(self.toml), ORCHESTRA_ENV=str(self.envdatei),
                        ORCHESTRA_STATE_DIR=str(self.t / "state"), HERDR_ENV="0", ORCHESTRA_POLL="1")
        p = mock.patch.dict(os.environ, self.env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def programm(self, name, text):
        (self.bin / name).write_text("#!/bin/bash\n" + text)
        (self.bin / name).chmod(0o755)

    def cli(self, *args, **env):
        return subprocess.run([str(REPO / "bin" / "orchestra"), *args], cwd=self.p, env=dict(self.env, **env),
                              capture_output=True, text=True, timeout=40)


class Umgebung(Basis):
    def test_werte_aus_orchestra_env_werden_nicht_vererbt(self):
        self.envdatei.write_text("ORCHESTRA_MAX_WORKERS=7\nORCHESTRA_POLL=9\nSEARXNG_URL=\n")
        self.programm("claude", 'env > "$HOME/umgebung"\n')
        r = self.cli("master", ORCHESTRA_MAX_COMPACTIONS="4")
        umgebung = (self.t / "home" / "umgebung").read_text().splitlines()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse([z for z in umgebung if z.startswith(("ORCHESTRA_MAX_WORKERS=", "SEARXNG_URL="))])
        self.assertIn("ORCHESTRA_MAX_COMPACTIONS=4", umgebung)   # vom Aufrufer gesetzt: bleibt
        self.assertIn("ORCHESTRA_POLL=9", umgebung)              # steht nicht in config.toml: bleibt wie bisher
        self.assertIn("BASH_MAX_OUTPUT_LENGTH=12000", umgebung)
        self.assertIn("workers.max_parallel = 7  [orchestra.env]", self.cli("config", "show").stdout)

    def test_kaputte_config_haelt_den_worker_an(self):
        self.toml.write_text("[workers\n")
        r = self.cli("worker", "coder", "t", "x")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Konfiguration fehlerhaft", r.stderr)


class Worker(Basis):
    def test_modell_der_rolle_und_uebersicht(self):
        self.toml.write_text('[workers]\nmodel = "ollama/a:1"\n[workers.roles.researcher]\nmodel = "ollama/b:2"\n')
        self.programm("opencode", 'printf "%s\\n" "$@" > "$HOME/args"; echo ORCHESTRA_DONE t\n')
        self.cli("worker", "coder", "t", "x")
        args = (self.t / "home" / "args").read_text()
        self.assertIn("--model\nollama/a:1\n", args)
        self.assertNotIn("uebersicht.md", args)
        (self.p / ".orchestra" / "uebersicht.md").write_text("x")
        self.cli("worker", "researcher", "t", "x")
        args = (self.t / "home" / "args").read_text()
        self.assertIn("--model\nollama/b:2\n", args)
        self.assertIn(".orchestra/uebersicht.md", args)


class Betriebsart(Basis):
    def datei(self):
        return (self.p / ".orchestra" / "config.toml").read_text()

    def test_wechsel_laesst_den_rest_der_datei_stehen(self):
        for vorher in ("", "[workers]\nmax_compactions = 4\n", '[master]\n# x\nmode = "schnell"  # y\n\n[workers]\nmax_compactions = 4\n',
                       "[master]\n[workers]\nmax_compactions = 4", "[master]"):
            with self.subTest(vorher):
                (self.p / ".orchestra").mkdir(exist_ok=True)
                (self.p / ".orchestra" / "config.toml").write_text(vorher)
                r = self.cli("mode", "sparsam")
                self.assertIn("Betriebsart sparsam", r.stdout)
                k = konfig.lade(str(self.p))
                self.assertEqual((k["master.mode"], k.fehler), ("sparsam", []))
                self.assertEqual(k["workers.max_compactions"], 4 if "max_comp" in vorher else 3)

    def test_unbekannt_und_kaputte_datei(self):
        self.assertEqual(self.cli("mode", "turbo").returncode, 2)
        (self.p / ".orchestra").mkdir()
        (self.p / ".orchestra" / "config.toml").write_text("[kaputt\n")
        self.assertEqual(self.cli("mode", "schnell").returncode, 1)
        self.assertEqual(self.datei(), "[kaputt\n")

    def test_bericht_nennt_betriebsart_und_budget(self):
        k = konfig.lade(str(self.p))
        self.assertEqual(run_report.master_zeile(k, 0), "Betriebsart: ausgewogen")
        log = Path(self.env["HOME"]) / ".claude" / "projects" / "x" / "s1.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"type": "assistant", "timestamp": "2026-01-01T00:00:00Z", "message": {
            "id": "m", "usage": {"input_tokens": 40000, "cache_read_input_tokens": 900000}}}) + "\n")
        with mock.patch.dict(os.environ, CLAUDE_CODE_SESSION_ID="s1"):
            self.assertIn("40000 Token neu gelesen (Budget 30000): überschritten", run_report.master_zeile(k, 0))
            self.assertIn(" 0 Token", run_report.master_zeile(k, 1893456000000))   # nur seit Beginn des Laufs


class Master(Basis):
    def bau(self):
        args = run_master.build([], home=self.t, cwd=self.p)
        return args, args[args.index("--system-prompt") + 1]

    def test_prompt_enthaelt_betriebsart_ohne_platzhalter(self):
        args, prompt = self.bau()
        self.assertIn("Betriebsart ausgewogen", prompt)
        self.assertIn("30.000 neu gelesene Token", prompt)
        self.assertNotIn("{{", prompt)
        self.assertNotIn("--model", args)
        self.assertIn("mcp__neo4j", " ".join(args))

    def test_ohne_memory_und_mit_modell(self):
        self.toml.write_text('[master]\nmodel = "opus"\n[services]\nmemory = "none"\n')
        args, prompt = self.bau()
        self.assertEqual(json.loads(args[args.index("--mcp-config") + 1]), {"mcpServers": {}})
        self.assertEqual(json.loads(args[args.index("--settings") + 1])["hooks"], {})
        self.assertNotIn("search_memories", prompt)
        self.assertIn("# Grenzen", prompt)
        self.assertEqual(args[args.index("--model") + 1], "opus")

    def test_anderes_backend_wird_abgelehnt(self):
        self.toml.write_text('[master]\nbackend = "opencode"\n')
        self.programm("claude", "echo gestartet\n")
        r = self.cli("master")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("gibt es noch nicht", r.stderr)


if __name__ == "__main__":
    unittest.main()
