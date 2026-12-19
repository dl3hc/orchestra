#!/usr/bin/env bash
# Installation auf der Linux-Workstation. Idempotent; ändert NICHTS am bestehenden
# Neo4j / mcp-neo4j-memory / Ollama — es wird nur deren Erreichbarkeit geprüft.
#
#   ./deploy/install.sh            # Basis: Orchestrator + LiteLLM + Resume-Unit
#   WITH_OPENCODE=1 WITH_HERDR=1 ./deploy/install.sh
set -euo pipefail

APP="$HOME/agent-orchestrator"
CONF_DIR="$HOME/.config/agent-orchestrator"
SRC="$(cd "$(dirname "$0")/.." && pwd)"

say() { printf '\n== %s\n' "$*"; }

say "Bestandsaufnahme"
uname -a
command -v nvidia-smi >/dev/null && nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv || echo "keine NVIDIA-GPU-Tools"
free -h | head -2
curl -fsS -m 5 http://localhost:11434/api/version && echo " <- Ollama OK" || echo "WARNUNG: Ollama nicht erreichbar"
curl -s -m 5 -o /dev/null -w "%{http_code}" http://localhost:8000/mcp/ | grep -qE "200|307|406" && echo "Memory-MCP OK" || echo "WARNUNG: Memory-MCP (8000) nicht erreichbar"

say "uv"
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"

say "Code nach $APP"
if [ "$SRC" != "$APP" ]; then
  mkdir -p "$APP"
  rsync -a --exclude .venv --exclude state --exclude workspaces --exclude .git "$SRC/" "$APP/"
fi
cd "$APP"
uv sync --frozen 2>/dev/null || uv sync

say "LiteLLM"
uv tool install --python 3.12 "litellm[proxy]" --upgrade

say "Konfiguration"
mkdir -p "$CONF_DIR"
if [ ! -f "$CONF_DIR/env" ]; then
  key="sk-$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32)"
  sed -e "s/sk-bitte-ersetzen/$key/g" deploy/env.example > "$CONF_DIR/env"
  chmod 600 "$CONF_DIR/env"
  echo "Angelegt: $CONF_DIR/env — ANTHROPIC_API_KEY eintragen für Frontier-Review/Eskalation."
fi

if [ "${WITH_OPENCODE:-0}" = 1 ]; then
  say "OpenCode"
  command -v opencode >/dev/null || curl -fsSL https://opencode.ai/v2/install | bash
fi
if [ "${WITH_HERDR:-0}" = 1 ]; then
  say "Herdr"
  command -v herdr >/dev/null || curl -fsSL https://herdr.dev/install.sh | sh
fi

say "systemd (user)"
mkdir -p "$HOME/.config/systemd/user"
cp deploy/systemd/litellm.service deploy/systemd/orch-resume.service "$HOME/.config/systemd/user/"
[ "${WITH_OPENCODE:-0}" = 1 ] && cp deploy/systemd/opencode-serve.service "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now litellm.service
systemctl --user enable orch-resume.service
[ "${WITH_OPENCODE:-0}" = 1 ] && systemctl --user enable --now opencode-serve.service
loginctl show-user "$USER" -p Linger | grep -q yes || echo "HINWEIS: 'sudo loginctl enable-linger $USER' ausführen, damit Dienste ohne Login laufen."

say "Selbsttest"
sleep 8
set -a; . "$CONF_DIR/env"; set +a
curl -fsS -m 10 http://127.0.0.1:4000/health/liveliness && echo " <- LiteLLM OK"
uv run pytest -q
echo
echo "Fertig. Beispiel:  cd $APP && uv run orch run \"<Auftrag>\" --repo /pfad/zum/repo"
