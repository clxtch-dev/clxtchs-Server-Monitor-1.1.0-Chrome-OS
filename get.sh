#!/usr/bin/env bash
# Copyright (c) 2026 Jordan Edwards (clxtch.dev). All rights reserved. See LICENSE.txt.
# One-line install from GitHub:  curl -fsSL https://raw.githubusercontent.com/clxtch-dev/clxtchs-Server-Monitor-1.1.0-Chrome-OS/main/get.sh | bash
set -euo pipefail
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
echo "Downloading clxtch Server Monitor…"
curl -fsSL "https://github.com/clxtch-dev/clxtchs-Server-Monitor-1.1.0-Chrome-OS/archive/refs/heads/main.tar.gz" | tar -xz -C "$tmp"
bash "$tmp/clxtchs-Server-Monitor-1.1.0-Chrome-OS-main/install.sh" "$@"
