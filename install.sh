#!/usr/bin/env bash
# Install Orchestra: Linux or macOS (Windows: run it in WSL). Idempotent, can be run any number of times.
#
#   ./install.sh                                  # everything local: Ollama, memory, SearXNG on this machine
#   ./install.sh --ollama http://localhost:11434 --memory http://localhost:8000/mcp/ --searxng http://localhost:8888
#   ./install.sh --searxng local                  # set up SearXNG here (default): with Docker, otherwise as a user service
#   ./install.sh --searxng none                   # without web search (the researcher only uses webfetch)
#
# Result: ~/.config/orchestra/orchestra.env (the ONLY machine-specific file) + linked configuration.
# Existing configuration files are backed up as *.bak-<date>. Neo4j/memory data is not touched.
set -euo pipefail

REPO_URL="${ORCHESTRA_REPO_URL:-https://github.com/dl3hc/orchestra.git}"            # for the installation with curl | bash (repo URL)
OLLAMA="http://127.0.0.1:11434"; MEMORY="http://127.0.0.1:8000/mcp/"; SEARX="auto"
while [ $# -gt 0 ]; do
  case "$1" in
    --ollama)  OLLAMA="$2"; shift 2 ;;
    --memory)  MEMORY="$2"; shift 2 ;;
    --searxng) SEARX="$2"; shift 2 ;;
    -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

CONF="$HOME/.config/orchestra"; TS="$(date +%Y%m%d-%H%M%S)"
say()  { printf '\n\033[1m== %s\033[0m\n' "$*"; }
warn() { printf '\033[33m!! %s\033[0m\n' "$*"; }
link() { mkdir -p "$(dirname "$2")"
         if [ -e "$2" ] && [ ! -L "$2" ]; then mv "$2" "$2.bak-$TS"; echo "  backed up: $2.bak-$TS"; fi
         ln -sfn "$1" "$2"; echo "  $2"; }

# ── Find the repo (local checkout or clone to ~/.local/share/orchestra) ─────────
if [ -f "$(dirname "$0")/bin/orchestra" ]; then
  REPO="$(cd "$(dirname "$0")" && pwd)"
else
  [ -n "$REPO_URL" ] || { echo "Set ORCHESTRA_REPO_URL or start install.sh from the repo." >&2; exit 1; }
  REPO="$HOME/.local/share/orchestra"
  if [ -d "$REPO/.git" ]; then git -C "$REPO" pull --ff-only; else git clone "$REPO_URL" "$REPO"; fi
fi
export PATH="$HOME/.local/bin:$HOME/.opencode/bin:$PATH"
# WSL appends the Windows PATH. An opencode/claude/npx found there is the Windows program and reads
# the configuration under C:\Users\… instead of the one created here ("Agent not found: worker"). So only
# Linux programs count for the installation.
if [ -n "${WSL_DISTRO_NAME:-}" ] || grep -qi microsoft /proc/version 2>/dev/null; then
  PATH="$(printf '%s' "$PATH" | tr ':' '\n' | grep -Ev "^${ORCHESTRA_WIN_ROOT:-/mnt}/[a-zA-Z](/|\$)" | paste -sd: -)"
fi

say "Programs"
command -v claude   >/dev/null || { echo "Installing Claude Code …"; curl -fsSL https://claude.ai/install.sh | bash; }
command -v opencode >/dev/null || { echo "Installing OpenCode …";    curl -fsSL https://opencode.ai/v2/install | bash; }
command -v herdr    >/dev/null || { echo "Installing Herdr …";       curl -fsSL https://herdr.dev/install.sh | sh; }
command -v npx >/dev/null && [ "$(node -p 'process.versions.node.split(".")[0]')" -ge 22 ] \
  || warn "Node.js >= 22 is missing: needed for the web search (mcp-searxng)."
python3 -c "" 2>/dev/null || warn "python3 is missing: needed for worker panes and the memory hooks."
command -v node >/dev/null || warn "node is missing: needed by the memory hooks."

say "Ollama: $OLLAMA"
if curl -fsS -m 5 "$OLLAMA/api/version" >/dev/null; then
  if ! curl -fsS "$OLLAMA/api/tags" | grep -q '"qwen4_64k:latest"'; then
    curl -fsS "$OLLAMA/api/tags" | grep -q '"qwen4:latest"' || curl -fsS "$OLLAMA/api/pull" -d '{"model":"qwen4:latest","stream":false}'
    # num_ctx 65536 fits completely into VRAM (~22.4 GB, measured ~108 tok/s); num_batch stays unset.
    curl -fsS "$OLLAMA/api/create" -d '{"model":"qwen4_64k:latest","from":"qwen4:latest","parameters":{"num_ctx":65536},"stream":false}'
    echo "  qwen4_64k created"
  else echo "  qwen4_64k exists"; fi
else warn "Ollama is not reachable — run again later with --ollama URL."; fi

say "SearXNG (web search)"
searx_docker=0; searx_native=0
# A user service that is already set up stays one, even if Docker is added later (same port).
systemctl --user is-enabled -q orchestra-searxng 2>/dev/null && searx_native=1
if [ "$searx_native" = 0 ]; then
  if docker compose version >/dev/null 2>&1 && docker info >/dev/null 2>&1; then searx_docker=1
  elif systemctl --user show-environment >/dev/null 2>&1; then searx_native=1; fi
fi
case "$SEARX" in
  auto) [ "$searx_docker$searx_native" = 00 ] && SEARX="none" || SEARX="local" ;;
  # address of this machine, but nothing runs there: set it up here
  http://127.0.0.1:8888|http://127.0.0.1:8888/|http://localhost:8888|http://localhost:8888/)
    curl -fsS -m 5 "${SEARX%/}/healthz" >/dev/null 2>&1 || SEARX="local" ;;
esac
[ "$SEARX" = local ] && [ "$searx_native" = 1 ] && SEARX="native"
case "$SEARX" in
  native)
    SEARX_URL="http://127.0.0.1:8888"
    bash "$REPO/services/searxng/install-native.sh" </dev/null || warn "SearXNG could not be set up" ;;
  local)
    mkdir -p "$CONF/searxng"
    cp "$REPO/services/searxng/compose.yml" "$CONF/searxng/compose.yml"
    if [ ! -f "$CONF/searxng/settings.yml" ]; then
      sed "s/__SECRET__/$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')/" \
        "$REPO/services/searxng/settings.yml" > "$CONF/searxng/settings.yml"
    fi
    docker compose -f "$CONF/searxng/compose.yml" up -d && SEARX_URL="http://127.0.0.1:8888" \
      || { warn "SearXNG failed to start (Docker installed and running? User in the group 'docker'?)"; SEARX_URL="http://127.0.0.1:8888"; } ;;
  none) SEARX_URL="" ; echo "  without web search" ;;
  *)    SEARX_URL="$SEARX" ;;
esac

say "Settings: $CONF/orchestra.env"
mkdir -p "$CONF"
cat > "$CONF/orchestra.env" <<EOF
# Orchestra — machine-specific settings (created by install.sh; edit freely)
ORCHESTRA_OLLAMA_URL=$OLLAMA
ORCHESTRA_MEMORY_URL=$MEMORY
SEARXNG_URL=$SEARX_URL
# Maximum number of workers running at the same time (machine-wide; run_worker blocks until a slot is free)
ORCHESTRA_MAX_WORKERS=1
EOF
cat "$CONF/orchestra.env"

say "Link the configuration"
# OpenCode configuration: created from template and settings (no symlink, fixed addresses); backs up a differing
# file first. Old values from the current session must not override the settings that were just written.
env -u ORCHESTRA_OLLAMA_URL -u ORCHESTRA_MEMORY_URL -u SEARXNG_URL python3 "$REPO/tools/orch_config.py" apply \
  || warn "OpenCode configuration not created: orchestra config check"
link "$REPO/config/opencode/agents"         "$HOME/.config/opencode/agents"
link "$REPO/config/herdr/config.toml"       "$HOME/.config/herdr/config.toml"
link "$REPO/config/claude/skills/orchestra" "$HOME/.claude/skills/orchestra"
link "$REPO/config/claude/skills/self-improvement" "$HOME/.claude/skills/self-improvement"
link "$REPO/bin/orchestra"                  "$HOME/.local/bin/orchestra"

say "Integrations"
herdr integration install claude   || warn "herdr integration install claude failed"
herdr integration install opencode || warn "herdr integration install opencode failed"
mkdir -p "$HOME/.claude/skills/herdr" && herdr --skill > "$HOME/.claude/skills/herdr/SKILL.md" || true
if [ "$MEMORY" = none ]; then
  # Remove the user-scope entry only if one named exactly neo4j-memory exists (the list
  # line starts with the name; similarly named servers such as my-neo4j-memory stay).
  # No grep -q: it stops reading early, and with pipefail the broken pipe would look like "no entry".
  if claude mcp list 2>/dev/null | grep -E '^[[:space:]]*neo4j-memory:' >/dev/null; then
    if claude mcp remove --scope user neo4j-memory; then
      echo "  removed MCP entry: neo4j-memory"
    else
      warn "could not remove MCP entry neo4j-memory — remove it manually: claude mcp remove --scope user neo4j-memory"
    fi
  else
    echo "  no MCP entry neo4j-memory to remove"
  fi
elif ! claude mcp list 2>/dev/null | grep -qF "$MEMORY"; then
  claude mcp add --scope user --transport http neo4j-memory "$MEMORY" || warn "Memory MCP not registered for Claude"
fi

say "Memory rules and hooks for Claude (apply to all projects)"
# Copy instead of symlink: Claude Code loads symlinks to targets outside the project only after approval
if [ "$MEMORY" = none ]; then
  # Remove only the rules this repo ships (config/claude/rules/memory/*.md); user files
  # stay. A shipped file the user changed is backed up as *.bak-<date> instead of deleted.
  removed_rules=0
  for src in "$REPO"/config/claude/rules/memory/*.md; do
    [ -e "$src" ] || continue
    name="$(basename "$src")"
    dst="$HOME/.claude/rules/memory/$name"
    if [ -f "$dst" ]; then
      if cmp -s "$src" "$dst"; then
        if rm "$dst"; then echo "  removed rule: $name"; removed_rules=1
        else warn "could not remove $dst"; fi
      elif mv "$dst" "$dst.bak-$TS"; then
        echo "  changed rule backed up: $dst.bak-$TS"; removed_rules=1
      else
        warn "could not back up $dst"
      fi
    fi
  done
  if [ "$removed_rules" = 1 ] && rmdir "$HOME/.claude/rules/memory" 2>/dev/null; then
    echo "  removed empty rules directory"
  fi
  [ "$removed_rules" = 1 ] || echo "  no memory rules to remove"
else
  mkdir -p "$HOME/.claude/rules/memory" && cp "$REPO"/config/claude/rules/memory/*.md "$HOME/.claude/rules/memory/" \
    && echo "  $HOME/.claude/rules/memory/"
fi
python3 "$REPO/tools/merge_claude_hooks.py" "$REPO/config/claude/memory-hooks.json" \
  "$HOME/.claude/settings.json" "$MEMORY" || warn "Memory hooks not registered"

say "Check"
"$REPO/bin/orchestra" doctor || true
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) warn "add ~/.local/bin to the PATH (e.g. in ~/.bashrc)";; esac
printf '\nDone. Start with:  orchestra   → in the pane: orchestra master   → type your request\n'
