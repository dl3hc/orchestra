#!/usr/bin/env bash
# Orchestra installieren: Linux oder macOS (Windows: in WSL ausführen). Idempotent, beliebig oft ausführbar.
#
#   ./install.sh                                  # alles lokal: Ollama, Memory, SearXNG auf dieser Maschine
#   ./install.sh --ollama http://localhost:11434 --memory http://localhost:8000/mcp/ --searxng http://localhost:8888
#   ./install.sh --searxng local                  # SearXNG hier einrichten (Standard): per Docker, sonst als Benutzerdienst
#   ./install.sh --searxng none                   # ohne Websuche (Researcher nutzt nur webfetch)
#
# Ergebnis: ~/.config/orchestra/orchestra.env (die EINZIGE maschinenspezifische Datei) + verlinkte Konfiguration.
# Bestehende Konfigurationsdateien werden als *.bak-<datum> gesichert. Neo4j/Memory-Daten werden nicht angefasst.
set -euo pipefail

REPO_URL="${ORCHESTRA_REPO_URL:-https://github.com/dl3hc/orchestra.git}"            # für Installation per curl | bash (Repo-URL)
OLLAMA="http://127.0.0.1:11434"; MEMORY="http://127.0.0.1:8000/mcp/"; SEARX="auto"
while [ $# -gt 0 ]; do
  case "$1" in
    --ollama)  OLLAMA="$2"; shift 2 ;;
    --memory)  MEMORY="$2"; shift 2 ;;
    --searxng) SEARX="$2"; shift 2 ;;
    -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
    *) echo "Unbekannte Option: $1" >&2; exit 1 ;;
  esac
done

CONF="$HOME/.config/orchestra"; TS="$(date +%Y%m%d-%H%M%S)"
say()  { printf '\n\033[1m== %s\033[0m\n' "$*"; }
warn() { printf '\033[33m!! %s\033[0m\n' "$*"; }
link() { mkdir -p "$(dirname "$2")"
         if [ -e "$2" ] && [ ! -L "$2" ]; then mv "$2" "$2.bak-$TS"; echo "  gesichert: $2.bak-$TS"; fi
         ln -sfn "$1" "$2"; echo "  $2"; }

# ── Repo bestimmen (lokaler Checkout oder Klon nach ~/.local/share/orchestra) ─────────
if [ -f "$(dirname "$0")/bin/orchestra" ]; then
  REPO="$(cd "$(dirname "$0")" && pwd)"
else
  [ -n "$REPO_URL" ] || { echo "ORCHESTRA_REPO_URL setzen oder install.sh aus dem Repo starten." >&2; exit 1; }
  REPO="$HOME/.local/share/orchestra"
  if [ -d "$REPO/.git" ]; then git -C "$REPO" pull --ff-only; else git clone "$REPO_URL" "$REPO"; fi
fi
export PATH="$HOME/.local/bin:$HOME/.opencode/bin:$PATH"
# WSL hängt den Windows-PATH an. Ein dort gefundenes opencode/claude/npx ist das Windows-Programm und liest
# die Konfiguration unter C:\Users\… statt der hier angelegten ("Agent not found: worker"). Deshalb für die
# Installation nur Linux-Programme gelten lassen.
if [ -n "${WSL_DISTRO_NAME:-}" ] || grep -qi microsoft /proc/version 2>/dev/null; then
  PATH="$(printf '%s' "$PATH" | tr ':' '\n' | grep -Ev "^${ORCHESTRA_WIN_ROOT:-/mnt}/[a-zA-Z](/|\$)" | paste -sd: -)"
fi

say "Programme"
command -v claude   >/dev/null || { echo "Claude Code installieren …"; curl -fsSL https://claude.ai/install.sh | bash; }
command -v opencode >/dev/null || { echo "OpenCode installieren …";    curl -fsSL https://opencode.ai/v2/install | bash; }
command -v herdr    >/dev/null || { echo "Herdr installieren …";       curl -fsSL https://herdr.dev/install.sh | sh; }
command -v npx >/dev/null && [ "$(node -p 'process.versions.node.split(".")[0]')" -ge 22 ] \
  || warn "Node.js >= 22 fehlt: wird für die Websuche (mcp-searxng) gebraucht."
python3 -c "" 2>/dev/null || warn "python3 fehlt: wird für Worker-Panes und die Memory-Hooks gebraucht."
command -v node >/dev/null || warn "node fehlt: wird von den Memory-Hooks gebraucht."

say "Ollama: $OLLAMA"
if curl -fsS -m 5 "$OLLAMA/api/version" >/dev/null; then
  if ! curl -fsS "$OLLAMA/api/tags" | grep -q '"qwen4_64k:latest"'; then
    curl -fsS "$OLLAMA/api/tags" | grep -q '"qwen4:latest"' || curl -fsS "$OLLAMA/api/pull" -d '{"model":"qwen4:latest","stream":false}'
    # num_ctx 65536 passt komplett ins VRAM (~22,4 GB, gemessen ~108 tok/s); num_batch bleibt ungesetzt.
    curl -fsS "$OLLAMA/api/create" -d '{"model":"qwen4_64k:latest","from":"qwen4:latest","parameters":{"num_ctx":65536},"stream":false}'
    echo "  qwen4_64k angelegt"
  else echo "  qwen4_64k vorhanden"; fi
else warn "Ollama nicht erreichbar — später mit --ollama URL erneut ausführen."; fi

say "SearXNG (Websuche)"
searx_docker=0; searx_native=0
# Ein schon eingerichteter Benutzerdienst bleibt es, auch wenn später Docker dazukommt (gleicher Port).
systemctl --user is-enabled -q orchestra-searxng 2>/dev/null && searx_native=1
if [ "$searx_native" = 0 ]; then
  if docker compose version >/dev/null 2>&1 && docker info >/dev/null 2>&1; then searx_docker=1
  elif systemctl --user show-environment >/dev/null 2>&1; then searx_native=1; fi
fi
case "$SEARX" in
  auto) [ "$searx_docker$searx_native" = 00 ] && SEARX="none" || SEARX="local" ;;
  # Adresse dieser Maschine, aber dort läuft nichts: hier einrichten
  http://127.0.0.1:8888|http://127.0.0.1:8888/|http://localhost:8888|http://localhost:8888/)
    curl -fsS -m 5 "${SEARX%/}/healthz" >/dev/null 2>&1 || SEARX="local" ;;
esac
[ "$SEARX" = local ] && [ "$searx_native" = 1 ] && SEARX="native"
case "$SEARX" in
  native)
    SEARX_URL="http://127.0.0.1:8888"
    bash "$REPO/services/searxng/install-native.sh" </dev/null || warn "SearXNG konnte nicht eingerichtet werden" ;;
  local)
    mkdir -p "$CONF/searxng"
    cp "$REPO/services/searxng/compose.yml" "$CONF/searxng/compose.yml"
    if [ ! -f "$CONF/searxng/settings.yml" ]; then
      sed "s/__SECRET__/$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')/" \
        "$REPO/services/searxng/settings.yml" > "$CONF/searxng/settings.yml"
    fi
    docker compose -f "$CONF/searxng/compose.yml" up -d && SEARX_URL="http://127.0.0.1:8888" \
      || { warn "SearXNG-Start fehlgeschlagen (Docker installiert und gestartet? Benutzer in Gruppe 'docker'?)"; SEARX_URL="http://127.0.0.1:8888"; } ;;
  none) SEARX_URL="" ; echo "  ohne Websuche" ;;
  *)    SEARX_URL="$SEARX" ;;
esac

say "Einstellungen: $CONF/orchestra.env"
mkdir -p "$CONF"
cat > "$CONF/orchestra.env" <<EOF
# Orchestra — maschinenspezifische Einstellungen (von install.sh erzeugt; frei editierbar)
ORCHESTRA_OLLAMA_URL=$OLLAMA
ORCHESTRA_MEMORY_URL=$MEMORY
SEARXNG_URL=$SEARX_URL
# Maximale Anzahl gleichzeitig laufender Worker (maschinenweit; run_worker blockiert bis Platz frei ist)
ORCHESTRA_MAX_WORKERS=1
EOF
cat "$CONF/orchestra.env"

say "Konfiguration verlinken"
# OpenCode-Konfiguration: Kopie der Vorlage mit festen Adressen (kein Symlink, keine Umgebungsvariablen)
oc="$HOME/.config/opencode/opencode.jsonc"; mkdir -p "$(dirname "$oc")"
sed -e "s#__OLLAMA_URL__#$OLLAMA#g" -e "s#__MEMORY_URL__#$MEMORY#g" -e "s#__SEARXNG_URL__#$SEARX_URL#g" \
    "$REPO/config/opencode/opencode.jsonc" > "$oc.new"
if [ -z "$SEARX_URL" ]; then   # ohne Websuche: searxng-Server weglassen, Komma beim memory-Eintrag entfernen
  sed -i.tmp -e '/"searxng": {/d' -e 's#\("memory": *{[^}]*}\),#\1#' "$oc.new" && rm -f "$oc.new.tmp"
fi
# eine bestehende, abweichende Datei (kein Symlink) vorher sichern
[ -f "$oc" ] && [ ! -L "$oc" ] && ! cmp -s "$oc" "$oc.new" && cp "$oc" "$oc.bak-$(date +%Y%m%d%H%M%S)"
rm -f "$oc" && mv "$oc.new" "$oc"
echo "  $oc (Kopie, Adressen fest eingetragen)"
link "$REPO/config/opencode/agents"         "$HOME/.config/opencode/agents"
link "$REPO/config/opencode/AGENTS.md"      "$HOME/.config/opencode/AGENTS.md"
link "$REPO/config/herdr/config.toml"       "$HOME/.config/herdr/config.toml"
link "$REPO/config/claude/skills/orchestra" "$HOME/.claude/skills/orchestra"
link "$REPO/bin/orchestra"                  "$HOME/.local/bin/orchestra"

say "Integrationen"
herdr integration install claude   || warn "herdr integration install claude fehlgeschlagen"
herdr integration install opencode || warn "herdr integration install opencode fehlgeschlagen"
mkdir -p "$HOME/.claude/skills/herdr" && herdr --skill > "$HOME/.claude/skills/herdr/SKILL.md" || true
if ! claude mcp list 2>/dev/null | grep -qF "$MEMORY"; then
  claude mcp add --scope user --transport http neo4j-memory "$MEMORY" || warn "Memory-MCP für Claude nicht eingetragen"
fi

say "Memory-Regeln und -Hooks für Claude (gelten in allen Projekten)"
# Kopie statt Symlink: Claude Code lädt Symlinks auf Ziele außerhalb des Projekts erst nach Freigabe
mkdir -p "$HOME/.claude/rules/memory" && cp "$REPO"/config/claude/rules/memory/*.md "$HOME/.claude/rules/memory/" \
  && echo "  $HOME/.claude/rules/memory/"
python3 "$REPO/tools/merge_claude_hooks.py" "$REPO/config/claude/memory-hooks.json" \
  "$HOME/.claude/settings.json" "$MEMORY" || warn "Memory-Hooks nicht eingetragen"

say "Prüfung"
"$REPO/bin/orchestra" doctor || true
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) warn "~/.local/bin zum PATH hinzufügen (z. B. in ~/.bashrc)";; esac
printf '\nFertig. Starten mit:  orchestra   → im Pane: orchestra master   → Auftrag eintippen\n'
