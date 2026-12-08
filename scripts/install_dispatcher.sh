#!/bin/sh
# Install or update the local dispatcher: copy it out of this checkout and run it every 5 minutes with launchd.
#   sh scripts/install_dispatcher.sh            # install / update (run from a checkout of main)
#   sh scripts/install_dispatcher.sh uninstall
# Tick log: ~/Library/Logs/ibkr-dispatcher/ticks.log   Run logs: ~/Library/Logs/ibkr-dispatcher/runs/
set -eu
LABEL=com.algosiliguri.ibkr-dispatcher
HOME_DIR="$HOME/Library/Application Support/ibkr-dispatcher"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGS="$HOME/Library/Logs/ibkr-dispatcher"
SRC="$(cd "$(dirname "$0")" && pwd)"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
PLUGINS="$HOME/Library/Application Support/SwiftBar/Plugins"
CONFIGURED="$(defaults read com.ameba.SwiftBar PluginDirectory 2>/dev/null || true)"
[ -n "$CONFIGURED" ] && PLUGINS="$CONFIGURED"  # keep the owner's existing plugin folder
if [ "${1:-}" = uninstall ]; then rm -f "$PLIST" "$PLUGINS/ibkr_status.30s.py"; echo "uninstalled"; exit 0; fi

# Click-to-open notifications need terminal-notifier (free); installed before the job can first run.
command -v terminal-notifier >/dev/null 2>&1 || [ -x /opt/homebrew/bin/terminal-notifier ] || brew install terminal-notifier
mkdir -p "$HOME_DIR" "$LOGS" "$HOME/Library/LaunchAgents"
cp "$SRC/dispatch.py" "$SRC/review_currency.py" "$SRC/hub.py" "$SRC/notify.py" "$SRC/gateway_health.py" "$SRC/door_check.py" "$SRC/run_allowlist.json" "$SRC/run_executor.py" "$SRC/dispatch_prompt.md" "$HOME_DIR/"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/python3</string><string>$HOME_DIR/dispatch.py</string>
  </array>
  <key>StartInterval</key><integer>300</integer>
  <key>RunAtLoad</key><true/>
  <key>AbandonProcessGroup</key><true/>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/opt/homebrew/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin</string>
    <key>IBKR_DATA_DIR</key><string>$HOME/Developer/ibkr-data</string>
  </dict>
  <key>StandardOutPath</key><string>$LOGS/launchd.out</string>
  <key>StandardErrorPath</key><string>$LOGS/launchd.err</string>
</dict></plist>
EOF
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "installed $LABEL from $SRC; tick log: $LOGS/ticks.log"

# Menu-bar status (SwiftBar, free). IBKR_SKIP_SWIFTBAR=1 skips this (automated tests never run brew).
if [ -z "${IBKR_SKIP_SWIFTBAR:-}" ]; then
  APPS_DIR="${IBKR_APPLICATIONS_DIR:-/Applications}"
  if [ ! -d "$APPS_DIR/SwiftBar.app" ] && [ ! -d "$HOME/Applications/SwiftBar.app" ]; then
    brew install --cask swiftbar
  fi
  mkdir -p "$PLUGINS"
  cp "$SRC/ibkr_status.30s.py" "$PLUGINS/"
  chmod +x "$PLUGINS/ibkr_status.30s.py"
  defaults write com.ameba.SwiftBar PluginDirectory -string "$PLUGINS"
  open -a SwiftBar 2>/dev/null || true
  echo "menu-bar plugin installed in $PLUGINS"
fi
