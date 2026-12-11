# clxtch Server Monitor 1.1.0 for ChromeOS (laptop only)

A full-screen, **read-only** status screen for your Windows home server, running on a Chromebook (or any Linux laptop). Plug the laptop in and it shows live status, keeping the screen on. Unplug it and the monitor pauses to save battery, then resumes by itself when you plug back in.

**Nothing is installed on the server.** The monitor reads status over Windows Remote Management (WinRM). Windows Server has WinRM switched on by default; it's the same channel Server Manager uses. Every 25 seconds or so, the monitor sends one fixed query that only *reads*. It works whether or not clxtch Home Manager is installed.

The screen shows:
- the health verdict and anything that needs attention
- CPU, memory and uptime
- the space and health of each drive
- shares, and whether they're encrypted
- connected PCs
- the last and next Windows Server Backup
- whether a restart is pending

## What you need

- **The laptop:** a Chromebook with the **Linux development environment** turned on (Settings › About ChromeOS › Developers › Linux development environment › Turn on), or any Linux laptop with systemd.
- **The server:** Windows Server, on the same home network, with its network set to **Private**. Home Manager's *Network & access* page can do that.
- **A server account:** the built-in **Administrator** account, or a domain administrator if the server is in a domain. Windows blocks other *local* admin accounts from remote sign-in by default. A non-admin account works too, but shows a **Limited view**.

## Install (on the laptop, from GitHub)

Open the **Terminal** app on the Chromebook (Linux) and paste **one** of these.

**Option A, one line** (works while this repository is public):

```bash
curl -fsSL https://raw.githubusercontent.com/clxtch-dev/clxtchs-Server-Monitor-1.1.0-Chrome-OS/main/get.sh | bash
```

**Option B, with git** (also works if the repository is private: sign in with your GitHub user name and a personal access token when asked):

```bash
sudo apt-get install -y git
git clone https://github.com/clxtch-dev/clxtchs-Server-Monitor-1.1.0-Chrome-OS.git
bash clxtchs-Server-Monitor-1.1.0-Chrome-OS/install.sh
```

The installer then:
1. sets up Python and the WinRM client on the laptop;
2. asks for the server's name or IP address, the user name (press Enter for Administrator) and the password;
3. should say **Connected to …**.

Open **Server Monitor** from the launcher (under Linux apps), or go to `http://localhost:8788` in Chrome. Press **F** for full screen.

The background service starts whenever Linux starts. To change the server or password later, run `bash ~/clxtch-monitor/install.sh --pair`. To update, run the same install command again; your saved sign-in is kept.

## Keep the screen on while charging

- While the dashboard is open and the laptop is charging, the page asks ChromeOS to keep the screen awake. On battery it releases that request and pauses.
- For a dedicated always-on screen, also set Settings › Device › Power › **While charging** › *Keep display on*.

## Troubleshooting

- **"Cannot reach …"** Check each of these:
  - the server is on;
  - its network is **Private**;
  - the laptop isn't on guest Wi-Fi.
  
  If WinRM was switched off on the server at some point, running `Enable-PSRemoting` there switches it back on. That's a Windows setting, not an install.
- **"The server refused the sign-in"**: the user name or password is wrong, or it's a local account other than the built-in Administrator. Run `bash ~/clxtch-monitor/install.sh --pair` to fix it.
- **`localhost:8788` doesn't open in Chrome**: go to Settings › About ChromeOS › Developers › Linux development environment › **Port forwarding**, and add TCP 8788. As a fallback, `http://penguin.linux.test:8788` works, but there the page can't detect charging or keep the screen awake.
- **Check from the terminal**: `~/clxtch-monitor/venv/bin/python ~/clxtch-monitor/clxtch-monitor.py --check`
- **Service log**: `journalctl --user -u clxtch-monitor -n 50`

## Security

- The only command ever sent to the server is the fixed, read-only query at the top of `clxtch-monitor.py`, and the tests (`python3 -m unittest tests/monitor_test.py`) check it stays read-only. The account itself, though, is an administrator. Anyone who can read the saved sign-in could use it for anything, so treat this laptop like any device that holds the server's password.
- The sign-in is saved in `~/.config/clxtch-monitor/config.json`, which only you can read (mode 600). It lives inside the Linux environment of your ChromeOS profile and is never sent to the browser page.
- The dashboard is reachable from this laptop only (127.0.0.1).
- WinRM traffic is encrypted with NTLM message encryption, even over port 5985. Use it on your home network only, and never forward ports 5985 or 5986 on your router.
- **Uninstall:**
  - `bash ~/clxtch-monitor/install.sh --uninstall --forget` removes everything, including the saved sign-in.
  - There's nothing on the server to remove.

Copyright (c) 2026 Jordan Edwards (clxtch.dev). See LICENSE.txt.
