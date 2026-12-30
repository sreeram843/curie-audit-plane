#!/bin/bash
# Run on the Mac mini, from a copy of this repository. Installs the chart chat backend as a service that starts
# at login and restarts if it stops. It listens on this computer only; it does not open the public tunnel.
#   install.sh show FOLDER   print the service file, change nothing
#   install.sh install       set up FOLDER (default ~/curie-chat) and start the service
#   install.sh remove        stop the service; records and settings stay
set -euo pipefail

LABEL=local.curie.chat
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
FOLDER="${2:-$HOME/curie-chat}"
PORT=8096

service_file() {
  local folder
  folder="$(printf '%s' "$FOLDER" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g')"
  cat <<PLIST_END
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$folder/venv/bin/curie-audit-plane</string>
    <string>serve-chat</string>
    <string>--port</string>
    <string>$PORT</string>
  </array>
  <key>WorkingDirectory</key><string>$folder</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$folder/chat.log</string>
  <key>StandardErrorPath</key><string>$folder/chat.log</string>
</dict>
</plist>
PLIST_END
}

case "${1:-}" in
  show)
    service_file
    ;;
  install)
    python="$(command -v python3.12 || command -v python3.11 || true)"
    [ -n "$python" ] || { echo "Python 3.11 or 3.12 is needed." >&2; exit 1; }
    umask 077
    mkdir -p "$FOLDER" "$HOME/Library/LaunchAgents"
    [ -f "$FOLDER/.env" ] || {
      sed "s/^CAP_CHAT_TOKEN=.*/CAP_CHAT_TOKEN=$("$python" -c 'import secrets; print(secrets.token_hex(32))')/" \
        "$REPO/deploy/mac-mini/chat.env.example" > "$FOLDER/.env"
      echo "Created $FOLDER/.env with a new chat token. Check the model settings in it."
    }
    chmod 600 "$FOLDER/.env"
    [ -d "$FOLDER/venv" ] || "$python" -m venv "$FOLDER/venv"
    # Editable, because the app reads its fixtures and contracts from the repository. Keep this copy in place.
    "$FOLDER/venv/bin/pip" install --quiet -e "$REPO"
    service_file > "$PLIST"
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    for _ in 1 2 3 4 5 6 7 8 9 10; do lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null || break; sleep 1; done
    if lsof -nP -iTCP:$PORT -sTCP:LISTEN; then
      echo "Port $PORT is used by the program above. Nothing was started." >&2
      exit 1
    fi
    launchctl bootstrap "gui/$(id -u)" "$PLIST"
    echo "Started on http://127.0.0.1:$PORT. Log: $FOLDER/chat.log"
    ;;
  remove)
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Stopped. Records and settings are still in $FOLDER."
    ;;
  *)
    sed -n '2,7p' "$0"
    exit 2
    ;;
esac
