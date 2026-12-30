#!/bin/bash
# Run on the Mac mini, from a copy of this repository. Installs the chart chat backend as a service that starts
# at login and restarts if it stops. It listens on this computer only until "tunnel" is run.
#   install.sh show FOLDER   print the service file, change nothing (show-tunnel: the tunnel's)
#   install.sh install       set up FOLDER (default ~/curie-chat) and start the service
#   install.sh tunnel        PUBLIC: put the backend on the internet through ngrok, and keep it there
#   install.sh close-tunnel  take it off the internet
#   install.sh remove        stop both services; records and settings stay
set -euo pipefail

LABEL=local.curie.chat
TUNNEL=local.curie.tunnel
AGENTS="$HOME/Library/LaunchAgents"
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
FOLDER="${2:-$HOME/curie-chat}"
PORT=8096

# service_file LABEL LOG PROGRAM ARGUMENT...  (paths are relative to FOLDER)
service_file() {
  local folder label="$1" log="$2" program="$3" argument
  shift 3
  folder="$(printf '%s' "$FOLDER" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g')"
  cat <<PLIST_END
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key>
  <array>
    <string>$folder/$program</string>
$(for argument in "$@"; do printf '    <string>%s</string>\n' "$argument"; done)
  </array>
  <key>WorkingDirectory</key><string>$folder</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$folder/$log</string>
  <key>StandardErrorPath</key><string>$folder/$log</string>
</dict>
</plist>
PLIST_END
}
chat_file() { service_file "$LABEL" chat.log venv/bin/curie-audit-plane serve-chat --port "$PORT"; }
# No local inspection page: it would keep visitors' questions.
tunnel_file() { service_file "$TUNNEL" tunnel.log bin/ngrok http "127.0.0.1:$PORT" --inspect=false --log stdout; }

stop() {
  launchctl bootout "gui/$(id -u)/$1" 2>/dev/null || true
}

case "${1:-}" in
  show)
    chat_file
    ;;
  show-tunnel)
    tunnel_file
    ;;
  install)
    python="$(command -v python3.12 || command -v python3.11 || true)"
    [ -n "$python" ] || { echo "Python 3.11 or 3.12 is needed." >&2; exit 1; }
    umask 077
    mkdir -p "$FOLDER" "$AGENTS"
    [ -f "$FOLDER/.env" ] || {
      sed "s/^CAP_CHAT_TOKEN=.*/CAP_CHAT_TOKEN=$("$python" -c 'import secrets; print(secrets.token_hex(32))')/" \
        "$REPO/deploy/mac-mini/chat.env.example" > "$FOLDER/.env"
      echo "Created $FOLDER/.env with a new chat token. Check the model settings in it."
    }
    chmod 600 "$FOLDER/.env"
    [ -d "$FOLDER/venv" ] || "$python" -m venv "$FOLDER/venv"
    # Editable, because the app reads its fixtures and contracts from the repository. Keep this copy in place.
    "$FOLDER/venv/bin/pip" install --quiet -e "$REPO"
    chat_file > "$AGENTS/$LABEL.plist"
    stop "$LABEL"
    for _ in 1 2 3 4 5 6 7 8 9 10; do lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null || break; sleep 1; done
    if lsof -nP -iTCP:$PORT -sTCP:LISTEN; then
      echo "Port $PORT is used by the program above. Nothing was started." >&2
      exit 1
    fi
    launchctl bootstrap "gui/$(id -u)" "$AGENTS/$LABEL.plist"
    echo "Started on http://127.0.0.1:$PORT. Log: $FOLDER/chat.log"
    ;;
  tunnel)
    [ -x "$FOLDER/bin/ngrok" ] || { echo "Put the ngrok program at $FOLDER/bin/ngrok first." >&2; exit 1; }
    "$FOLDER/bin/ngrok" config check >/dev/null 2>&1 || {
      echo "Sign ngrok in first: $FOLDER/bin/ngrok config add-authtoken YOUR_TOKEN" >&2
      exit 1
    }
    umask 077
    tunnel_file > "$AGENTS/$TUNNEL.plist"
    stop "$TUNNEL"
    sleep 1
    launchctl bootstrap "gui/$(id -u)" "$AGENTS/$TUNNEL.plist"
    echo "Tunnel started. The address is in $FOLDER/tunnel.log"
    ;;
  close-tunnel)
    stop "$TUNNEL"
    rm -f "$AGENTS/$TUNNEL.plist"
    echo "The backend is no longer on the internet."
    ;;
  remove)
    stop "$TUNNEL"
    stop "$LABEL"
    rm -f "$AGENTS/$TUNNEL.plist" "$AGENTS/$LABEL.plist"
    echo "Stopped. Records and settings are still in $FOLDER."
    ;;
  *)
    sed -n '2,9p' "$0"
    exit 2
    ;;
esac
