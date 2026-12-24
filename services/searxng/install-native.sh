#!/usr/bin/env bash
# Set up or update SearXNG as a systemd user service without Docker and without root (Linux, WSL2).
# Called by install.sh if there is no usable Docker; can also be run on its own, any number of times.
#   Program: ~/.local/share/searxng   Settings: ~/.config/orchestra/searxng/settings.yml
#   Service: systemctl --user status|stop|restart orchestra-searxng
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HOME/.local/share/searxng"; CONF="$HOME/.config/orchestra/searxng"
UNIT="orchestra-searxng.service"; URL="http://127.0.0.1:8888"
SRC_URL="https://github.com/searxng/searxng"
healthy() { curl -fsS -m 3 "$URL/healthz" >/dev/null 2>&1; }

systemctl --user show-environment >/dev/null 2>&1 \
  || { echo "SearXNG without Docker needs systemd (WSL: in /etc/wsl.conf [boot] systemd=true)." >&2; exit 1; }
if healthy && ! systemctl --user is-active -q "$UNIT"; then
  echo "  $URL already answers (another service or tunnel) — nothing to do"; exit 0
fi

mkdir -p "$APP" "$CONF" "$HOME/.config/systemd/user"
if [ ! -f "$CONF/settings.yml" ]; then
  sed "s/__SECRET__/$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')/" "$HERE/settings.yml" > "$CONF/settings.yml"
fi

if [ -d "$APP/src/.git" ]; then
  git -C "$APP/src" fetch -q --depth 1 origin HEAD && git -C "$APP/src" reset -q --hard FETCH_HEAD
else
  git clone -q --depth 1 "$SRC_URL" "$APP/src"
fi
# uv only for SearXNG (own folder, changes no shell files): also brings Python if needed
[ -x "$APP/bin/uv" ] || curl -fsSL https://astral.sh/uv/install.sh | UV_UNMANAGED_INSTALL="$APP/bin" sh
[ -x "$APP/venv/bin/python" ] || "$APP/bin/uv" venv -q --python 3.13 "$APP/venv"
"$APP/bin/uv" pip install -q --python "$APP/venv/bin/python" \
  -r "$APP/src/requirements.txt" -r "$APP/src/requirements-server.txt"

cat > "$HOME/.config/systemd/user/$UNIT" <<UNIT_EOF
[Unit]
Description=SearXNG (web search for Orchestra)

[Service]
WorkingDirectory=$APP/src
Environment=SEARXNG_SETTINGS_PATH=$CONF/settings.yml
Environment=SEARXNG_BASE_URL=$URL/
ExecStart=$APP/venv/bin/granian --interface wsgi --host 127.0.0.1 --port 8888 searx.webapp:app
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
UNIT_EOF
systemctl --user daemon-reload
systemctl --user enable -q "$UNIT"
systemctl --user restart "$UNIT"

for _ in $(seq 60); do
  if healthy; then echo "  SearXNG is running: $URL (service $UNIT)"; exit 0; fi
  sleep 1
done
echo "SearXNG does not answer. Log: journalctl --user -u $UNIT" >&2
exit 1
