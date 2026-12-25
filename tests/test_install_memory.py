"""Tests for `install.sh --memory none` cleanup.

`--memory none` after an earlier install with memory must remove
  (a) the user-scope MCP entry `neo4j-memory` (only if an entry named exactly that
      exists; similarly named servers such as `my-neo4j-memory` stay), and
  (b) the rules this repo ships in ~/.claude/rules/memory/ (user files stay; a changed
      shipped file is backed up as <name>.bak-<date>; the directory goes only if empty).

Safety: every test runs the real install.sh in a from-scratch environment — HOME and
XDG_CONFIG_HOME inside tmp_path, a PATH built only from the stub dir plus /usr/bin:/bin
(no HERDR_*/ORCHESTRA_* inherited), stub programs for claude, opencode, herdr, npx,
node, curl, docker, systemctl in $HOME/.local/bin (install.sh puts that dir first in
PATH). `--searxng none` and an unreachable Ollama address keep the run offline; the
claude stub keeps the MCP entries in a file under tmp_path and logs every call.
"""
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
INSTALL = REPO / "install.sh"
SHIPPED_RULES = sorted(p.name for p in (REPO / "config" / "claude" / "rules" / "memory").glob("*.md"))
MEMORY_URL = "http://127.0.0.1:9/mcp/"              # never reached: port 9 (discard) has no listener
UNREACHABLE = "http://127.0.0.1:9"                  # connection refused, fails fast

# ---------------------------------------------------------------------------
# Stub programs (installed into $HOME/.local/bin, which install.sh puts first in PATH)
# ---------------------------------------------------------------------------

# Fake claude: MCP entries live in $CLAUDE_STUB_MCP_FILE, one "<name> <url>" per line
# (the state the real `claude mcp add --scope user` maintains); every call is logged
# to $CLAUDE_STUB_LOG. `mcp list` prints the real format so the anchored grep in
# install.sh sees exactly what it sees in production. CLAUDE_STUB_REMOVE_FAIL=1 makes
# `mcp remove` fail (tests the warn-and-continue path).
CLAUDE_STUB = r"""#!/usr/bin/env bash
log() { printf '%s\n' "$*" >>"${CLAUDE_STUB_LOG:?}"; }
state="${CLAUDE_STUB_MCP_FILE:?}"
case "${1:-}" in
  --version) echo "2.0.0-stub (Claude Code)"; exit 0 ;;
  mcp)
    shift
    case "${1:-}" in
      list)
        log "mcp list"
        echo "Checking MCP server health…"
        echo
        if [ -f "$state" ]; then
          while read -r name url; do
            [ -n "$name" ] && echo "$name: $url - ✔ Connected"
          done <"$state"
        fi
        exit 0 ;;
      add)
        log "mcp $*"
        name="${@: -2:1}"; url="${@: -1}"
        echo "$name $url" >>"$state"
        exit 0 ;;
      remove)
        log "mcp $*"
        if [ "${CLAUDE_STUB_REMOVE_FAIL:-0}" = 1 ]; then
          echo "Error: failed to remove (stub)" >&2; exit 1
        fi
        name="${@: -1}"
        if [ -f "$state" ]; then
          awk -v n="$name" '$1 != n' "$state" >"$state.tmp" && mv "$state.tmp" "$state"
        fi
        exit 0 ;;
      *) echo "stub claude: unsupported 'mcp $*'" >&2; exit 1 ;;
    esac ;;
  *) echo "stub claude: unsupported command: $*" >&2; exit 1 ;;
esac
"""

# Fake opencode: harness.py doctor calls `opencode run --standalone …`; answer instantly.
OPENCODE_STUB = """#!/usr/bin/env bash
printf 'opencode %s\\n' "$*" >>"${LOG_OPENCODE:?}"
echo "stub-opencode-ok"
exit 0
"""

HERDR_STUB = """#!/usr/bin/env bash
printf 'herdr %s\\n' "$*" >>"${LOG_HERDR:?}"
echo "stub-herdr: $*"
exit 0
"""

# `node -p '…'` must answer >= 22 (install.sh checks the major version); npx only needs to exist.
NODE_STUB = """#!/usr/bin/env bash
printf 'node %s\\n' "$*" >>"${LOG_NODE:?}"
if [ "${1:-}" = -p ]; then echo 22; else echo "stub-node"; fi
exit 0
"""

NPX_STUB = """#!/usr/bin/env bash
printf 'npx %s\\n' "$*" >>"${LOG_NPX:?}"
exit 0
"""

# curl/docker/systemctl always fail: Ollama stays "not reachable", SearXNG stays none.
FAIL_STUB = """#!/usr/bin/env bash
printf '%%s %%s\\n' "$(basename "$0")" "$*" >>"${LOG_%s:?}"
exit 1
"""


def _fail_stub(name):
    return FAIL_STUB % name


STUBS = {
    "claude": CLAUDE_STUB,
    "opencode": OPENCODE_STUB,
    "herdr": HERDR_STUB,
    "npx": NPX_STUB,
    "node": NODE_STUB,
    "curl": _fail_stub("curl"),
    "docker": _fail_stub("docker"),
    "systemctl": _fail_stub("systemctl"),
}


@pytest.fixture
def env(tmp_path):
    """Environment built from scratch: no variable is inherited from the outside."""
    home = tmp_path / "home"
    bindir = home / ".local" / "bin"
    bindir.mkdir(parents=True)
    for name, body in STUBS.items():
        stub = bindir / name
        stub.write_text(body, encoding="utf-8")
        stub.chmod(0o755)
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    return {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "TMPDIR": str(tmp),
        "LANG": "C.UTF-8",
        "CLAUDE_STUB_MCP_FILE": str(tmp_path / "mcp-state"),
        "CLAUDE_STUB_LOG": str(tmp_path / "claude.log"),
        "LOG_OPENCODE": str(tmp_path / "opencode.log"),
        "LOG_HERDR": str(tmp_path / "herdr.log"),
        "LOG_NPX": str(tmp_path / "npx.log"),
        "LOG_NODE": str(tmp_path / "node.log"),
        "LOG_CURL": str(tmp_path / "curl.log"),
        "LOG_DOCKER": str(tmp_path / "docker.log"),
        "LOG_SYSTEMCTL": str(tmp_path / "systemctl.log"),
    }


def run_install(env, tmp_path, *args):
    """Run the real install.sh; (stdout+stderr, returncode)."""
    r = subprocess.run(["bash", str(INSTALL), *args], env=env, cwd=str(tmp_path),
                       capture_output=True, text=True, encoding="utf-8", timeout=300)
    return r.stdout + r.stderr, r.returncode


def seed_mcp(env, entries):
    """Pre-seed the claude stub state: entries is a list of (name, url)."""
    Path(env["CLAUDE_STUB_MCP_FILE"]).write_text(
        "".join(f"{name} {url}\n" for name, url in entries), encoding="utf-8")


def mcp_entries(env):
    """Names currently in the claude stub state (empty list if no file)."""
    p = Path(env["CLAUDE_STUB_MCP_FILE"])
    if not p.exists():
        return []
    return [line.split(" ", 1)[0] for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def claude_calls(env):
    p = Path(env["CLAUDE_STUB_LOG"])
    return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


def rules_dir(env):
    return Path(env["HOME"]) / ".claude" / "rules" / "memory"


# ---------------------------------------------------------------------------
# --memory none removes what an earlier install put in place
# ---------------------------------------------------------------------------

def test_memory_installed_then_none_removes_entry_and_rules(env, tmp_path):
    """Install with memory (entry + rules + hooks), then --memory none: the MCP entry
    is removed via `claude mcp remove --scope user neo4j-memory`, the shipped rules go,
    the empty rules directory is removed, and the hooks are taken out of settings.json."""
    out, rc = run_install(env, tmp_path, "--memory", MEMORY_URL, "--searxng", "none",
                          "--ollama", UNREACHABLE)
    assert rc == 0, out
    assert mcp_entries(env) == ["neo4j-memory"]
    assert sorted(p.name for p in rules_dir(env).iterdir()) == SHIPPED_RULES
    # Installing twice with the same address does not add a second entry.
    out, rc = run_install(env, tmp_path, "--memory", MEMORY_URL, "--searxng", "none",
                          "--ollama", UNREACHABLE)
    assert rc == 0, out
    assert mcp_entries(env) == ["neo4j-memory"]

    out, rc = run_install(env, tmp_path, "--memory", "none", "--searxng", "none",
                          "--ollama", UNREACHABLE)
    assert rc == 0, out
    assert "removed MCP entry: neo4j-memory" in out
    assert claude_calls(env).count("mcp remove --scope user neo4j-memory") == 1
    assert mcp_entries(env) == []
    for name in SHIPPED_RULES:
        assert "removed rule: " + name in out
    assert out.count("removed rule: ") == len(SHIPPED_RULES)
    assert not rules_dir(env).exists(), "empty rules directory must be removed"
    settings = Path(env["HOME"]) / ".claude" / "settings.json"
    assert settings.exists()
    assert "orchestra-memory" not in settings.read_text(encoding="utf-8")


def test_none_on_fresh_home_says_nothing_to_remove(env, tmp_path):
    """--memory none on a home that never had memory: no error, one 'nothing to remove'
    line per area, and nothing is created that was not there before."""
    out, rc = run_install(env, tmp_path, "--memory", "none", "--searxng", "none",
                          "--ollama", UNREACHABLE)
    assert rc == 0, out
    assert "no MCP entry neo4j-memory to remove" in out
    assert "no memory rules to remove" in out
    assert not any("mcp remove" in c for c in claude_calls(env)), claude_calls(env)
    assert mcp_entries(env) == []
    assert not rules_dir(env).exists()


def test_none_twice_is_stable(env, tmp_path):
    """Two --memory none runs in a row: both succeed, the second one has nothing left
    to remove, and no backup files appear anywhere under HOME."""
    for _ in range(2):
        out, rc = run_install(env, tmp_path, "--memory", "none", "--searxng", "none",
                              "--ollama", UNREACHABLE)
        assert rc == 0, out
        assert "no MCP entry neo4j-memory to remove" in out
        assert "no memory rules to remove" in out
    # merge_claude_hooks.py backs up settings.json on every run that finds it (existing
    # behaviour, out of scope here); what must NOT appear are backups of the rules.
    bak_files = [p for p in Path(env["HOME"]).rglob("*.bak-*")
                 if not p.name.startswith("settings.json.bak-")]
    assert bak_files == []


def test_only_shipped_rules_are_removed_user_files_and_changed_files_survive(env, tmp_path):
    """A shipped rule identical to the repo copy is removed; a shipped rule the user
    changed is backed up as <name>.bak-<date> with its content; a user file stays, so
    the rules directory must not be removed."""
    rules = rules_dir(env)
    rules.mkdir(parents=True)
    (rules / "memory.md").write_bytes((REPO / "config" / "claude" / "rules" / "memory" / "memory.md").read_bytes())
    (rules / "principles.md").write_text("user edit\n", encoding="utf-8")   # changed shipped file
    (rules / "my-own-note.md").write_text("user file\n", encoding="utf-8")  # not shipped
    seed_mcp(env, [("neo4j-memory", MEMORY_URL)])

    out, rc = run_install(env, tmp_path, "--memory", "none", "--searxng", "none",
                          "--ollama", UNREACHABLE)
    assert rc == 0, out
    assert mcp_entries(env) == []
    assert not (rules / "memory.md").exists(), "identical shipped rule must be removed"
    backups = list(rules.glob("principles.md.bak-*"))
    assert len(backups) == 1, backups
    assert backups[0].read_text(encoding="utf-8") == "user edit\n"
    assert (rules / "my-own-note.md").read_text(encoding="utf-8") == "user file\n"
    assert rules.exists(), "directory with a user file must stay"


def test_similarly_named_mcp_servers_are_untouched(env, tmp_path):
    """`my-neo4j-memory` and `neo4j-memory-2` must not be removed and must not count
    as the entry: only the exactly named `neo4j-memory` goes."""
    seed_mcp(env, [("neo4j-memory", MEMORY_URL),
                   ("my-neo4j-memory", "http://127.0.0.1:8001/mcp/"),
                   ("neo4j-memory-2", "http://127.0.0.1:8002/mcp/")])
    out, rc = run_install(env, tmp_path, "--memory", "none", "--searxng", "none",
                          "--ollama", UNREACHABLE)
    assert rc == 0, out
    assert sorted(mcp_entries(env)) == ["my-neo4j-memory", "neo4j-memory-2"]
    assert claude_calls(env).count("mcp remove --scope user neo4j-memory") == 1


def test_failing_removal_warns_and_continue(env, tmp_path):
    """If `claude mcp remove` fails, install.sh warns and continues: the entry stays,
    the rest of the run (rules cleanup, exit code 0) still happens."""
    seed_mcp(env, [("neo4j-memory", MEMORY_URL)])
    rules = rules_dir(env)
    rules.mkdir(parents=True)
    (rules / "memory.md").write_bytes((REPO / "config" / "claude" / "rules" / "memory" / "memory.md").read_bytes())
    env["CLAUDE_STUB_REMOVE_FAIL"] = "1"

    out, rc = run_install(env, tmp_path, "--memory", "none", "--searxng", "none",
                          "--ollama", UNREACHABLE)
    assert rc == 0, out
    assert "could not remove MCP entry neo4j-memory" in out
    assert mcp_entries(env) == ["neo4j-memory"], "failed removal must leave the entry"
    assert not rules_dir(env).exists(), "rules cleanup still runs"


# ---------------------------------------------------------------------------
# The memory-address path is unchanged
# ---------------------------------------------------------------------------

def test_memory_address_still_installs_entry_rules_hooks(env, tmp_path):
    """--memory <url> registers the MCP entry, copies the rules and writes the hooks
    (the behaviour install.sh had before the fix)."""
    out, rc = run_install(env, tmp_path, "--memory", MEMORY_URL, "--searxng", "none",
                          "--ollama", UNREACHABLE)
    assert rc == 0, out
    assert mcp_entries(env) == ["neo4j-memory"]
    assert sorted(p.name for p in rules_dir(env).iterdir()) == SHIPPED_RULES
    settings = Path(env["HOME"]) / ".claude" / "settings.json"
    assert settings.exists()
    assert "orchestra-memory" in settings.read_text(encoding="utf-8")


def test_bash_syntax():
    r = subprocess.run(["bash", "-n", str(INSTALL)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr