#!/usr/bin/env bash
# Copyright (c) 2026 Jordan Edwards (clxtch.dev). All rights reserved. See LICENSE.txt.
# Installs the clxtch Server Monitor on THIS laptop only (ChromeOS Linux development environment or any
# systemd Linux). Nothing is installed on the server: status is read over Windows Remote Management (WinRM).
#   bash install.sh             install (or update), then set up the server sign-in
#   bash install.sh --pair      change the server or sign-in
#   bash install.sh --uninstall remove it (add --forget to also delete the saved sign-in)
set -euo pipefail
DEST="$HOME/clxtch-monitor"
UNIT_DIR="$HOME/.config/systemd/user"
APPS_DIR="$HOME/.local/share/applications"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT=8788
PY="$DEST/venv/bin/python"

pair() {
  echo
  echo "Server sign-in (read over WinRM; nothing is installed on the server)."
  read -r -p "Server name or IP address (for example 192.168.1.20): " server </dev/tty
  read -r -p "User name [Administrator]: " user </dev/tty; user="${user:-Administrator}"
  "$PY" "$DEST/clxtch-monitor.py" --pair "$server" "$user"
}

case "${1:-}" in
  --uninstall)
    systemctl --user disable --now clxtch-monitor.service 2>/dev/null || true
    rm -f "$UNIT_DIR/clxtch-monitor.service" "$APPS_DIR/clxtch-server-monitor.desktop"
    systemctl --user daemon-reload 2>/dev/null || true
    rm -rf "$DEST"
    if [[ "${2:-}" == "--forget" ]]; then rm -rf "$HOME/.config/clxtch-monitor"; echo "Removed the Server Monitor and the saved sign-in.";
    else echo "Removed the Server Monitor. The saved sign-in is in ~/.config/clxtch-monitor (delete it with --uninstall --forget)."; fi
    exit 0 ;;
  --pair)
    [[ -x "$PY" ]] || { echo "Install first: bash install.sh" >&2; exit 1; }
    until pair; do read -r -p "Try again? [Y/n] " a </dev/tty; [[ "${a,,}" == n* ]] && exit 1; done
    exit 0 ;;
esac

command -v python3 >/dev/null || { echo "Installing Python…"; sudo apt-get update -q && sudo apt-get install -y -q python3; }
if ! python3 -m venv --help >/dev/null 2>&1 || ! python3 -c 'import ensurepip' 2>/dev/null; then
  echo "Installing Python virtual-environment support…"
  sudo apt-get update -q && sudo apt-get install -y -q python3-venv
fi

mkdir -p "$DEST" "$UNIT_DIR" "$APPS_DIR"
install -m 755 "$SRC/clxtch-monitor.py" "$DEST/clxtch-monitor.py"
install -m 644 "$SRC/dashboard.html" "$DEST/dashboard.html"
install -m 644 "$SRC/icon.svg" "$DEST/icon.svg"
install -m 755 "$SRC/install.sh" "$DEST/install.sh"
[[ -f "$SRC/README.md" ]] && install -m 644 "$SRC/README.md" "$DEST/README.md"
[[ -x "$PY" ]] || python3 -m venv "$DEST/venv"
echo "Installing the WinRM client (pywinrm)…"
"$PY" -m pip install -q --disable-pip-version-check --upgrade "pywinrm>=0.4.3,<1"

cat > "$UNIT_DIR/clxtch-monitor.service" <<UNIT
[Unit]
Description=clxtch Server Monitor (read-only dashboard on localhost:$PORT)
After=network-online.target

[Service]
ExecStart=$PY $DEST/clxtch-monitor.py --serve --port $PORT
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
UNIT

cat > "$APPS_DIR/clxtch-server-monitor.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Server Monitor
Comment=Live, read-only status of your home server
Exec=sh -c 'systemctl --user start clxtch-monitor.service; sleep 1; xdg-open http://localhost:$PORT'
Icon=$DEST/icon.svg
Terminal=false
Categories=System;Monitor;
DESK

systemctl --user daemon-reload
systemctl --user enable clxtch-monitor.service >/dev/null
echo "Installed to $DEST."
if [[ -f "$HOME/.config/clxtch-monitor/config.json" ]]; then
  systemctl --user restart clxtch-monitor.service
  echo "Already set up. Open 'Server Monitor' from the launcher."
else
  until pair; do read -r -p "Try again? [Y/n] " a </dev/tty; [[ "${a,,}" == n* ]] && { echo "Run 'bash ~/clxtch-monitor/install.sh --pair' when ready."; exit 0; }; done
  systemctl --user restart clxtch-monitor.service
  echo "Done. Open 'Server Monitor' from the launcher (Linux apps) and press F for full screen."
fi
