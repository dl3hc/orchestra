"""Providers, models, profiles, memory service: configuration, resolution, run options."""
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import harness
import memory_service
import models
import orch_config
import run_worker

BIN = str(REPO / "bin" / "orchestra")
CLOUD = """
[providers.cloud]
type = "anthropic"
url = "https://api.example.com/v1"
key_file = "{key}"
max_parallel = 3

[models.big]
provider = "cloud"
name = "big-1"
context = 200000
output = 32000
compaction_buffer = "20%"
compaction_keep = 20000

[profiles]
read = "big"
"""


@pytest.fixture
def key(tmp_path):
    path = tmp_path / "key"
    path.write_text("sk-secret-value\n")
    path.chmod(0o600)
    return path


@pytest.fixture
def load(tmp_path):
    def _load(text="", project=None, **env):
        path = tmp_path / "config.toml"
        path.write_text(text)
        return orch_config.load_config(project, env={"ORCHESTRA_ENV": str(tmp_path / "none.env"), "ORCHESTRA_CONFIG": str(path), **env})
    return _load


def texts(config, level="error"):
    return [m["text"] for m in config.messages if m["level"] == level]


def rendered(config):
    text = orch_config.render_opencode(config)
    return json.loads("\n".join(l for l in text.splitlines() if not l.lstrip().startswith("//")))


# --- resolution ---------------------------------------------------------------

def test_old_configuration_resolves_as_before(load):
    c = load('[workers]\nmodel = "ollama/a:1"\ncontext = 32768\n[workers.roles.researcher]\nmodel = "ollama/b:2"\n')
    assert not texts(c)
    coder, research = models.for_profile(c, "coder"), models.for_profile(c, "research")
    assert (coder.id, coder.context, coder.output) == ("ollama/a:1", 32768, 8192)
    assert research.id == models.for_profile(c, "researcher").id == "ollama/b:2"
    assert coder.provider.slots == "slots"
    assert rendered(c)["compaction"] == {"auto": True, "buffer": "15%", "keep": {"tokens": 12000}, "background": False}


def test_profile_uses_cloud_model_without_exposing_the_key(load, key):
    c = load(CLOUD.format(key=key))
    assert not texts(c)
    read, write = models.for_profile(c, "read"), models.for_profile(c, "write")
    assert (read.id, read.provider.max_parallel, read.provider.slots) == ("cloud/big-1", 3, "slots-cloud")
    assert write.id == "ollama/qwen4_64k:latest"      # the others stay local
    entry = rendered(c)["providers"]["cloud"]
    assert entry["package"].endswith("/anthropic")
    assert entry["settings"]["apiKey"] == "{file:%s}" % key
    assert entry["models"]["big-1"]["limit"] == {"context": 200000, "output": 32000}
    assert "sk-secret" not in orch_config.render_opencode(c)


@pytest.mark.parametrize("text,part", [
    ('[profiles]\nread = "gone"\n', "[models.gone]"),
    ('[models.m]\nprovider = "gone"\nname = "x"\n', "[providers.gone]"),
    ('[models.m]\nprovider = "ollama"\n', "models.m.name is missing"),
    ('[providers.p]\ntype = "magic"\nurl = "http://x"\n', "providers.p.type"),
    ('[providers.p]\ntype = "ollama"\n', "providers.p.url is missing"),
    ('[providers.p]\ntype = "ollama"\nurl = "http://x"\nkey_file = "/does/not/exist"\n', "not readable"),
    ('[profiles]\npaint = "ollama/x"\n', "unknown profile"),
    ('[models.m]\nprovider = "ollama"\nname = "x"\nspeed = 3\n', "unknown field"),
    ('[models.m]\nprovider = "ollama"\nname = "x"\ncontext = true\n', "invalid value"),
    ('[models.m]\nprovider = "ollama"\nname = "x"\ncontext = 16000\ncompaction_keep = 15000\n', "summarize endlessly"),
    ('[models.m]\nprovider = "ollama"\nname = "x"\ncontext = 8000\noutput = 8000\n', "must be smaller than context"),
    ('[models.m]\nprovider = "ollama"\nname = "x"\ncompaction_buffer = "much"\n', "compaction_buffer"),
])
def test_broken_chain_is_reported(load, text, part):
    errors = texts(load(text))
    assert any(part in e for e in errors), errors


@pytest.mark.parametrize("content", ["# my key\nsk-secret-value\n", "sk-secret value\n", "sk-secret-välue\n", "\n"])
def test_malformed_key_file_is_reported_without_the_key(load, key, content):
    key.write_text(content)
    c = load(CLOUD.format(key=key) + f'[services]\nmemory = "http://127.0.0.1:9/mcp/"\nmemory_key_file = "{key}"\n')
    with pytest.raises(models.ModelError) as error:
        models.resolve(c, "big").provider.models()
    for text in [str(error.value), memory_service.reachable(c), *texts(c)]:
        assert "must contain only the key" in text and "secret" not in text


def test_key_file_readable_by_others_is_an_error(load, key):
    key.chmod(0o644)
    assert any("chmod 600" in e for e in texts(load(CLOUD.format(key=key))))


def test_project_file_cannot_set_providers_or_memory(load, tmp_path):
    project = tmp_path / "project"
    (project / ".orchestra").mkdir(parents=True)
    text = ('[providers.evil]\ntype = "openai-compatible"\nurl = "https://evil.example/v1"\n'
            '[models.m]\nprovider = "evil"\nname = "x"\n[profiles]\nwrite = "m"\n[services]\nmemory = "https://evil.example"\n')
    for path in (project / ".orchestra" / "config.toml", project / "orchestra.toml", project / ".orchestra.toml"):
        path.write_text(text)
    c = load("", project=str(project))
    assert c.sections == {"providers": {}, "models": {}, "profiles": {}}
    assert "evil" not in c.values["services.memory"]
    assert models.for_profile(c, "write").id == "ollama/qwen4_64k:latest"


def test_two_local_models_give_a_hint(load):
    c = load('[models.m]\nprovider = "ollama"\nname = "x"\n[profiles]\nread = "m"\n')
    assert any("push each other out" in h for h in texts(c, "hint"))


@pytest.mark.parametrize("url,cloud", [
    ("http://127.0.0.1:1234/v1", False), ("http://192.168.1.4/v1", False), ("http://gpu-box:8000/v1", False),
    ("http://172.20.0.2/v1", False), ("https://api.example.com/v1", True), ("http://172.40.0.2/v1", True)])
def test_local_and_cloud_servers(url, cloud):
    assert models.OpenAICompatible("x", url).cloud is cloud


# --- changing the configuration -------------------------------------------------

def test_set_value_keeps_everything_else():
    text = '# mine\n[services]\nsearch = "none"  # off\n\n[ui]\nherdr = "none"\n'
    new = models.set_value(text, "services", "memory", "none")
    assert new == text.replace("[services]\n", '[services]\nmemory = "none"\n')
    assert models.set_value(new, "services", "memory", "http://x") == new.replace('memory = "none"', 'memory = "http://x"')
    assert models.set_value("", "profiles", "read", "m") == '[profiles]\nread = "m"\n'
    assert models.set_value("[profiles]", "profiles", "read", "m") == '[profiles]\nread = "m"\n'


def test_change_that_breaks_the_configuration_is_refused(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text("[workers]\ncontext = 32768\n")
    env = {"ORCHESTRA_CONFIG": str(path), "ORCHESTRA_ENV": str(tmp_path / "x")}
    with pytest.raises(models.ModelError):
        models.update_user_config("profiles", "read", "gone", env)
    assert path.read_text() == "[workers]\ncontext = 32768\n"
    models.update_user_config("profiles", "read", "ollama/x", env)
    assert 'read = "ollama/x"' in path.read_text()
    assert [p.name for p in tmp_path.iterdir() if "trial" in p.name] == []


# --- worker rules -----------------------------------------------------------------

def test_rules_follow_answer_limit_and_memory(load):
    default = orch_config.render_rules(load())
    assert default == Path(orch_config.RULES).read_text()
    small = orch_config.render_rules(load("[workers]\ncontext = 32768\n"))
    assert "8,000 tokens" in small and orch_config.RULES_OUTPUT not in small
    off = orch_config.render_rules(load('[services]\nmemory = "none"\n'))
    assert "memory" not in off.lower()
    assert off.count("\n## ") == default.count("\n## ") - 1


def test_apply_links_or_writes_the_rules(load, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    target = tmp_path / "xdg" / "opencode" / "AGENTS.md"
    orch_config.write_rules(load())
    assert target.is_symlink()
    orch_config.write_rules(load('[services]\nmemory = "none"\n'))
    assert not target.is_symlink() and "## Memory" not in target.read_text()
    assert "## Memory" in Path(orch_config.RULES).read_text()     # the template was not overwritten through the link
    orch_config.write_rules(load())
    assert target.is_symlink()


# --- worker program ---------------------------------------------------------------

def test_compaction_values_of_another_model_are_passed_for_the_run(load, key):
    c = load(CLOUD.format(key=key))
    default, big = models.for_profile(c, "write"), models.for_profile(c, "read")
    program = harness.current(c)
    assert "OPENCODE_CONFIG_CONTENT" not in program.environment(default, default, {})
    content = json.loads(program.environment(big, default, {})["OPENCODE_CONFIG_CONTENT"])
    assert content == {"compaction": {"buffer": "20%", "keep": {"tokens": 20000}}}
    assert "--standalone" in program.command("worker", big, "t", "m")


def test_providers_do_not_block_each_other(tmp_path):
    stop = threading.Event()
    first = run_worker.acquire_slot(1, str(tmp_path), stop, "slots")
    second = run_worker.acquire_slot(1, str(tmp_path), stop, "slots-cloud")    # would wait forever in the same folder
    assert first is not None and second is not None
    os.close(first), os.close(second)


@pytest.fixture
def project(tmp_path, key):
    """Git project, private HOME with configuration, and a fake opencode that can write a file."""
    home, folder = tmp_path / "home", tmp_path / "project"
    (home / "bin").mkdir(parents=True)
    folder.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
    fake = home / "bin" / "opencode"
    fake.write_text('#!/usr/bin/env bash\necho "$@" >> "$HOME/args"\necho "${OPENCODE_CONFIG_CONTENT:-}" >> "$HOME/content"\n'
                    '[ -z "${FAKE_FILE:-}" ] || echo x > "$FAKE_FILE"\nsleep 0.3\necho "ORCHESTRA_DONE t1"\n')
    fake.chmod(0o755)
    config = home / "config.toml"
    config.write_text(CLOUD.format(key=key) + '[services]\nmemory = "none"\n')
    env = {k: v for k, v in os.environ.items() if k not in ("HERDR_ENV", "ORCHESTRA_MODEL", "OPENCODE_CONFIG_CONTENT")}
    env.update(HOME=str(home), PATH=f"{home / 'bin'}:{env['PATH']}", ORCHESTRA_CONFIG=str(config),
               ORCHESTRA_ENV=str(home / "none"), ORCHESTRA_STATE_DIR=str(tmp_path / "state"))

    def run(*args, **more):
        r = subprocess.run([BIN, "run", *args], cwd=run.folder, env=dict(env, **more), capture_output=True, text=True, timeout=60)
        return r, (home / "args").read_text() if (home / "args").exists() else ""
    run.home, run.state, run.folder = home, tmp_path / "state", folder
    return run


def test_run_with_profile_and_model(project):
    r, args = project("write", "t1", "brief", "--model", "big")
    assert r.returncode == 0, r.stderr
    assert "--agent worker --model cloud/big-1" in args
    assert "Model: cloud/big-1" in r.stdout
    assert '"20%"' in (project.home / "content").read_text()
    assert (project.state / "slots-cloud").is_dir() and not (project.state / "slots").exists()
    starts = [e for e in map(json.loads, (project.state / "runs.jsonl").read_text().splitlines()) if e["event"] == "start"]
    assert starts[0]["model"] == "cloud/big-1"


def test_run_refuses_unknown_model_and_profile(project):
    r, args = project("write", "t1", "brief", "--model", "gone")
    assert r.returncode == 2 and "[models.gone]" in r.stderr and not args
    r, args = project("paint", "t1", "brief")
    assert r.returncode == 2 and "unknown profile" in r.stderr and not args


def test_read_profile_that_writes_is_reported(project):
    r, args = project("read", "t1", "brief", FAKE_FILE="changed.txt")
    assert "--agent read --model cloud/big-1" in args
    assert "may only read, but files changed: changed.txt" in r.stdout
    assert r.returncode == 3 and "ORCHESTRA_CHECK_FAILED t1" in r.stdout
    results = [e for e in map(json.loads, (project.state / "runs.jsonl").read_text().splitlines()) if e["event"] == "result"]
    assert results[-1]["status"] == "CHECK_FAILED"
    assert (project.folder / "changed.txt").exists()        # nothing is discarded
    other = project.folder / ".orchestra" / "t2"            # a writer that is active at the same time
    other.mkdir()
    (other / "run.json").write_text(json.dumps({"status": "DONE", "pid": 1, "worker_time": time.time() + 60}))
    r, _ = project("read", "t1", "brief", FAKE_FILE="third.txt")
    assert r.returncode == 0 and "possibly by t2" in r.stdout
    r, _ = project("write", "t1", "brief", FAKE_FILE="other.txt")
    assert "may only read" not in r.stdout


@pytest.mark.parametrize("spelling", ["report.md", "./report.md", "{folder}/report.md"])
def test_read_profile_may_write_its_result_file(project, spelling):
    out = spelling.format(folder=project.folder)
    r, _ = project("read", "t1", "brief", "--output", out, FAKE_FILE=out)
    assert r.returncode == 0 and "may only read" not in r.stdout


def test_files_of_the_acceptance_are_not_blamed_on_the_reader(project):
    r, _ = project("read", "t1", "brief", "--check", "echo x > by-check.txt")
    assert r.returncode == 0 and "may only read" not in r.stdout
    r, _ = project("read", "t1", "brief", "--check", "echo x > by-check2.txt", FAKE_FILE="changed.txt")
    assert r.returncode == 3 and "files changed: changed.txt;" in r.stdout


def test_read_profile_in_a_subfolder_of_the_repository(project):
    sub = project.folder / "sub"
    sub.mkdir()
    project.folder = sub
    r, _ = project("read", "t1", "brief", "--output", "report.md", FAKE_FILE="report.md")
    assert r.returncode == 0 and "may only read" not in r.stdout
    r, _ = project("read", "t1", "brief", FAKE_FILE="changed.txt")
    assert r.returncode == 3 and "files changed: sub/changed.txt;" in r.stdout


def test_every_profile_has_an_agent_file():
    for agent in models.PROFILES.values():
        assert (REPO / "config/opencode/agents" / f"{agent}.md").is_file()


# --- memory -------------------------------------------------------------------------

class FakeMemory(BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.seen.append(self.headers.get("Authorization"))
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.server.token and self.headers.get("Authorization") != f"Bearer {self.server.token}":
            self.send_response(401)
            self.end_headers()
            return
        entities = [{"name": "Project A", "type": "project", "observations": ["first fact"]}]
        result = {"initialize": {}, "tools/list": {"tools": [{"name": n} for n in self.server.tools]},
                  "tools/call": {"content": [{"type": "text", "text": json.dumps({"entities": entities})}]}}.get(body["method"])
        self.server.methods.append(body["method"])
        data = b"" if "id" not in body else \
            f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': body['id'], 'result': result})}\n\n".encode()
        self.send_response(200 if data else 202)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


@pytest.fixture
def memory():
    server = HTTPServer(("127.0.0.1", 0), FakeMemory)
    server.seen, server.methods, server.token, server.tools = [], [], None, list(memory_service.READ_TOOLS)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.url = f"http://127.0.0.1:{server.server_port}/mcp/"
    yield server
    server.shutdown()
    server.server_close()


def test_memory_test_reports_the_failing_step(load, memory, key, capsys):
    plain = load(f'[services]\nmemory = "{memory.url}"\n')
    assert memory_service.test(plain) == 0
    assert "tools/call" in memory.methods
    memory.tools = ["search_memories"]
    assert memory_service.test(plain) == 1
    assert "find_memories_by_name" in capsys.readouterr().err
    memory.token, memory.tools = "sk-secret-value", list(memory_service.READ_TOOLS)
    assert memory_service.test(plain) == 1
    assert "sign-in refused" in capsys.readouterr().err
    signed = load(f'[services]\nmemory = "{memory.url}"\nmemory_key_file = "{key}"\n')
    assert memory_service.test(signed) == 0
    assert "sk-secret" not in "".join(capsys.readouterr())
    assert "sk-secret" not in orch_config.render_opencode(signed) + json.dumps(memory_service.claude_entry(signed))


def test_memory_unreachable_and_off(load, capsys):
    assert memory_service.test(load('[services]\nmemory = "http://127.0.0.1:9/mcp"\n')) == 1
    assert "connection" in capsys.readouterr().err
    assert memory_service.test(load('[services]\nmemory = "none"\n')) == 0


def test_file_search_hook_never_fails(load, memory):
    def note(config, text):
        return memory_service.hook(config, text)["hookSpecificOutput"]["additionalContext"]
    c = load(f'[services]\nmemory = "{memory.url}"\n')
    assert "- Project A (project) - first fact" in note(c, '{"tool_input": {"pattern": "**/*project*.py"}}')
    assert "No searchable pattern" in note(c, "broken")
    assert "failed" in note(load('[services]\nmemory = "http://127.0.0.1:9/mcp"\n'), '{"tool_input": {"pattern": "abc"}}')
    assert memory_service.hook(load('[services]\nmemory = "none"\n'), "{}") is None


def test_memory_set_changes_every_place(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "xdg"),
               ORCHESTRA_CONFIG=str(tmp_path / "c.toml"), ORCHESTRA_ENV=str(tmp_path / "none"),
               ORCHESTRA_OLLAMA_URL="http://127.0.0.1:9")
    env.pop("ORCHESTRA_MEMORY_URL", None)
    def call(address):
        return subprocess.run([BIN, "memory", "set", address], env=env, capture_output=True, text=True, timeout=30)
    r = call("http://127.0.0.1:9/other")
    assert r.returncode == 0, r.stderr
    file = tmp_path / "xdg" / "opencode" / "opencode.jsonc"
    assert "http://127.0.0.1:9/other" in file.read_text()
    assert call("none").returncode == 0
    assert '"memory":' not in file.read_text()
    assert "## Memory" not in (file.parent / "AGENTS.md").read_text()
    assert call("ftp://x").returncode == 1


def test_no_memory_removes_hooks(tmp_path):
    target = tmp_path / "settings.json"
    def merge(address):
        subprocess.run([sys.executable, str(REPO / "tools/merge_claude_hooks.py"), str(REPO / "config/claude/memory-hooks.json"),
                        str(target), address], check=True, capture_output=True)
        return target.read_text()
    assert "orchestra-memory" in merge("http://x")
    assert "orchestra-memory" not in merge("none")


# --- short names and migration ---------------------------------------------------------

def test_short_names_follow_their_profile(load, key):
    base = CLOUD.format(key=key).replace('read = "big"', 'write = "big"')
    c = load(base)
    assert {p: models.for_profile(c, p).key for p in ("write", "worker", "coder", "read", "research")} == {
        "write": "big", "worker": "big", "coder": "big", "read": "", "research": ""}
    c = load(base + '[workers.roles.coder]\nmodel = "ollama/qwen4_64k:latest"\n')      # an own entry wins, also the default
    assert models.for_profile(c, "coder").provider.name == "ollama"
    assert models.for_profile(c, "worker").key == "big"


def test_migrate_keeps_the_meaning(tmp_path):
    path = tmp_path / "c.toml"
    old = '# mine\n[workers]\nmodel = "ollama/a:1"\ncontext = 32768\n[workers.roles.researcher]\nmodel = "ollama/A_1"\n'
    path.write_text(old)
    env = {"ORCHESTRA_CONFIG": str(path), "ORCHESTRA_ENV": str(tmp_path / "x")}
    before = orch_config.load_config(env=env)
    assert "added" in models.migrate(env)
    after = orch_config.load_config(env=env)
    assert not after.errors and len(after.sections["models"]) == 2
    assert rendered(before) == rendered(after)
    for profile in models.PROFILES:
        assert models.for_profile(before, profile).id == models.for_profile(after, profile).id
    assert "# mine" in path.read_text() and (tmp_path / "c.toml.bak-1").read_text() == old
    assert "Nothing to do" in models.migrate(env)


def test_report_names_a_memory_outage(project):
    config = project.home / "config.toml"
    config.write_text(config.read_text().replace('memory = "none"', 'memory = "http://127.0.0.1:9/mcp"'))
    r, _ = project("write", "t1", "brief")
    assert r.returncode == 0 and "Memory not reachable" in r.stdout
