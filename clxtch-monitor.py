#!/usr/bin/env python3
# Copyright (c) 2026 Jordan Edwards (clxtch.dev). All rights reserved. See LICENSE.txt.
"""
clxtch Server Monitor for a Chromebook (Linux development environment) or any Linux laptop.

Nothing is installed on the server. The monitor reads status over Windows Remote Management (WinRM), which
Windows Server runs by default, using one fixed read-only PowerShell query. The dashboard is served on this
laptop only (127.0.0.1:8788); the server sign-in stays in ~/.config/clxtch-monitor/config.json (mode 600) and
is never sent to the browser.

  clxtch-monitor.py --pair SERVER USER     save and test the server sign-in (asks for the password)
  clxtch-monitor.py --serve                run the dashboard on http://localhost:8788
  clxtch-monitor.py --check [--json]       print one status summary
Requires Python 3.8+ and pywinrm (install.sh sets this up).
"""
import argparse
import datetime as dt
import getpass
import http.server
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse

VERSION = "1.1.0"
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get("CLXTCH_MONITOR_CONFIG") or os.path.join(os.path.expanduser("~"), ".config", "clxtch-monitor", "config.json")
DEFAULT_PORT = 8788
CACHE_SECONDS = 25  # at most one WinRM query every 25 s, however many screens are open

# The only thing ever run on the server. It reads; it changes nothing. Windows PowerShell 5.1 compatible.
REMOTE_SCRIPT = r"""
$ProgressPreference='SilentlyContinue';$ErrorActionPreference='Stop'
$o=[ordered]@{server=$env:COMPUTERNAME};$e=@()
function D($d){if($d -and $d.Year -gt 2000){$d.ToUniversalTime().ToString('o')}}
try{$os=Get-CimInstance Win32_OperatingSystem;$o.os="$($os.Caption) (build $($os.BuildNumber))";$o.boot=D $os.LastBootUpTime;$o.memTotal=[double]$os.TotalVisibleMemorySize*1024;$o.memFree=[double]$os.FreePhysicalMemory*1024}catch{$e+='system'}
try{$o.cpu=[double](Get-CimInstance Win32_Processor|Measure-Object LoadPercentage -Average).Average}catch{$e+='CPU'}
try{$o.volumes=@(Get-Volume|Where-Object{$_.DriveLetter -and $_.Size -gt 0 -and "$($_.DriveType)" -in 'Fixed','Removable'}|Sort-Object DriveLetter|ForEach-Object{[ordered]@{root="$($_.DriveLetter):\";label=$_.FileSystemLabel;size=[double]$_.Size;free=[double]$_.SizeRemaining;health="$($_.HealthStatus)";type="$($_.DriveType)"}})}catch{$e+='drives'}
try{$o.shares=@(Get-SmbShare|Where-Object{!$_.Special}|ForEach-Object{[ordered]@{name=$_.Name;encrypted=[bool]$_.EncryptData}})}catch{$e+='shares'}
try{$o.clients=@(Get-SmbSession|ForEach-Object{$_.ClientComputerName}|Sort-Object -Unique)}catch{$e+='connected PCs'}
$k='HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\'
$o.pendingReboot=[bool]((Test-Path "${k}Component Based Servicing\RebootPending") -or (Test-Path "${k}WindowsUpdate\Auto Update\RebootRequired"))
$o.backup=@{installed=$false}
if(Get-Command Get-WBSummary -ErrorAction SilentlyContinue){try{$s=Get-WBSummary;$o.backup=@{installed=$true;lastSuccess=(D $s.LastSuccessfulBackupTime);lastResult=[int64]$s.LastBackupResultHR;next=(D $s.NextBackupTime)}}catch{$o.backup=@{installed=$true};$e+='backup'}}
try{$o.address=@(Get-NetIPAddress -AddressFamily IPv4|Where-Object{$_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*'}|ForEach-Object{$_.IPAddress})[0]}catch{}
$o.limited=@($e)
$o|ConvertTo-Json -Depth 4 -Compress
"""


class MonitorError(Exception):
    pass


# ---------------------------------------------------------------- configuration

def normalize_server(server):
    """'nas', '192.168.1.20', 'nas:5985' or a full http(s)://…/wsman URL → WinRM endpoint URL."""
    s = (server or "").strip()
    if not s:
        raise MonitorError("Enter the server's name or address, for example 192.168.1.20")
    if "://" not in s:
        s = "http://" + s
    p = urllib.parse.urlsplit(s)
    if p.scheme not in ("http", "https") or not p.hostname or p.query or p.fragment or p.path not in ("", "/", "/wsman"):
        raise MonitorError("Enter only the server's name or address, for example 192.168.1.20")
    port = p.port or (5986 if p.scheme == "https" else 5985)
    host = p.hostname if ":" not in p.hostname else "[" + p.hostname + "]"
    return "%s://%s:%d/wsman" % (p.scheme, host, port)


def load_config(path=None):
    path = path or CONFIG_PATH
    try:
        with open(path, "r", encoding="utf-8") as f:
            c = json.load(f)
    except FileNotFoundError:
        raise MonitorError("Not set up yet. Run:  bash ~/clxtch-monitor/install.sh --pair")
    if not c.get("server") or not c.get("user") or "password" not in c:
        raise MonitorError("The saved sign-in is incomplete. Run:  bash ~/clxtch-monitor/install.sh --pair")
    return c


def save_config(config, path=None):
    path = path or CONFIG_PATH
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(config, f)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


# ---------------------------------------------------------------- reading the server

def explain(exc, server):
    """Turn a WinRM / network exception into one plain sentence."""
    name, text = type(exc).__name__, str(exc)
    if name == "InvalidCredentialsError" or "401" in text or "credentials were rejected" in text:
        return ("The server refused the sign-in. Check the user name and password. On a server that isn't in a domain, "
                "use the built-in Administrator account (other local admin accounts are blocked from remote sign-in by default).")
    if "Access is denied" in text or "AccessDenied" in text or "0x80070005" in text:
        return ("Signed in, but the account isn't allowed to use remote management. Use the built-in Administrator account "
                "or a domain administrator.")
    if name in ("ConnectTimeout", "ReadTimeout", "Timeout") or "timed out" in text.lower():
        return ("%s didn't answer in time. Check the server is on and this laptop is on the same network." % server)
    if name in ("ConnectionError", "NewConnectionError", "MaxRetryError") or "Connection refused" in text or "Name or service not known" in text:
        return ("Cannot reach %s. Check the server is on, its network is set to Private, and this laptop is on the same "
                "network (not guest Wi-Fi)." % server)
    return "Could not read status from %s: %s" % (server, text.splitlines()[0][:200] if text else name)


def run_remote(config, script=REMOTE_SCRIPT, timeout=40):
    try:
        import winrm  # pywinrm
    except ImportError:
        raise MonitorError("pywinrm is missing. Run:  bash ~/clxtch-monitor/install.sh")
    url = config["server"]
    try:
        session = winrm.Session(url, auth=(config["user"], config["password"]), transport="ntlm",
                                server_cert_validation="ignore" if config.get("insecure_tls") else "validate",
                                read_timeout_sec=timeout, operation_timeout_sec=timeout - 10)
        r = session.run_ps(script)
    except Exception as e:  # network, auth and protocol errors from requests / pywinrm
        raise MonitorError(explain(e, urllib.parse.urlsplit(url).hostname))
    out = r.std_out.decode("utf-8", "replace").strip()
    if r.status_code != 0 or not out:
        err = r.std_err.decode("utf-8", "replace")
        raise MonitorError(explain(Exception(err or "no output"), urllib.parse.urlsplit(url).hostname))
    return out


def read_raw(config):
    out = run_remote(config)
    try:
        return json.loads(out[out.index("{"):])
    except ValueError:
        raise MonitorError("The server sent something that isn't status data.")


_ISO = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?$")


def parse_iso(s):
    if not s:
        return None
    m = _ISO.match(str(s))
    if not m:
        return None
    frac, tz = m.group(2) or "", m.group(3) or "Z"
    base = m.group(1) + (("." + frac[1:7].ljust(6, "0")) if frac else "")
    return dt.datetime.fromisoformat(base + ("+00:00" if tz == "Z" else tz))


def gib(n):
    v = (n or 0) / 2 ** 30
    return round(v) if v >= 100 else round(v, 1)


def shape(raw, now=None):
    """Raw server facts → the dashboard's status (same fields the dashboard reads) with a verdict and attention list."""
    now = now or dt.datetime.now(dt.timezone.utc)
    attention = []

    def add(sev, text):
        attention.append({"severity": sev, "text": text})

    boot = parse_iso(raw.get("boot"))
    mem = None
    if raw.get("memTotal"):
        total, free = raw["memTotal"], raw.get("memFree") or 0
        mem = {"totalGiB": gib(total), "usedGiB": gib(total - free), "usedPercent": round(100 * (total - free) / total)}
        if mem["usedPercent"] >= 95:
            add("Warning", "Memory is %d%% used." % mem["usedPercent"])
    cpu = raw.get("cpu")
    if cpu is not None and cpu >= 90:
        add("Warning", "CPU is busy (%d%%)." % round(cpu))

    volumes = []
    for v in raw.get("volumes") or []:
        size, free = v.get("size") or 0, v.get("free") or 0
        used = round(100 * (size - free) / size) if size else 0
        label = (v.get("label") or "").strip()
        name = v.get("root", "?") + (" (%s)" % label if label else "")
        health = v.get("health") or "Unknown"
        if health not in ("Healthy", "Unknown"):
            add("Critical", "%s reports health: %s." % (name, health))
        if used >= 97:
            add("Critical", "%s is %d%% full." % (name, used))
        elif used >= 90:
            add("Warning", "%s is %d%% full." % (name, used))
        volumes.append({"root": v.get("root"), "label": label, "connection": v.get("type"), "health": health,
                        "sizeGiB": gib(size), "freeGiB": gib(free), "usedPercent": used})

    shares = raw.get("shares") or []
    plain = [s.get("name") for s in shares if not s.get("encrypted")]
    if plain:
        add("Warning", "%d share%s not encrypted: %s." % (len(plain), " is" if len(plain) == 1 else "s are", ", ".join(plain[:4])))
    clients = list(dict.fromkeys(c for c in (raw.get("clients") or []) if c))

    b = raw.get("backup") or {}
    backup = {"installed": bool(b.get("installed")), "lastSuccess": b.get("lastSuccess"), "lastResult": None, "next": b.get("next")}
    if backup["installed"]:
        if b.get("lastResult") is not None:
            backup["lastResult"] = "Succeeded" if b["lastResult"] == 0 else "Failed (0x%08X)" % (b["lastResult"] & 0xFFFFFFFF)
            if b["lastResult"] != 0:
                add("Warning", "The last backup failed.")
        last = parse_iso(b.get("lastSuccess"))
        if last is None and "backup" not in (raw.get("limited") or []):
            add("Warning", "No successful backup yet.")
        elif last is not None and (now - last).days >= 8:
            add("Warning", "Last successful backup was %d days ago." % (now - last).days)
    if raw.get("pendingReboot"):
        add("Info", "A restart is pending to finish updates.")
    limited = raw.get("limited") or []
    if limited:
        add("Info", "Limited view (%s): the account can't read everything. Use an administrator account." % ", ".join(limited))

    rank = {"Critical": 0, "Warning": 1, "Info": 2}
    attention.sort(key=lambda a: rank[a["severity"]])
    serious = [a for a in attention if a["severity"] != "Info"]
    if any(a["severity"] == "Critical" for a in serious):
        level = "Critical"
    elif serious:
        level = "Warning"
    else:
        level = "Healthy"
    text = "Everything looks good." if not serious else ("1 thing needs attention" if len(serious) == 1 else "%d things need attention" % len(serious))
    return {
        "schema": 1, "server": raw.get("server"), "generated": now.isoformat(), "verdict": {"level": level, "text": text},
        "attention": attention[:8], "os": raw.get("os"),
        "uptimeSeconds": int((now - boot).total_seconds()) if boot else None,
        "cpuPercent": cpu, "memory": mem or {}, "volumes": volumes,
        "shares": {"count": len(shares), "encrypted": len(shares) - len(plain)},
        "clients": {"count": len(clients), "names": clients[:12]},
        "guard": None, "backup": backup, "pendingReboot": bool(raw.get("pendingReboot")), "address": raw.get("address"),
    }


# ---------------------------------------------------------------- local dashboard server

class StatusCache:
    def __init__(self, reader, server_name):
        self.reader, self.server_name = reader, server_name
        self.lock = threading.Lock()
        self.value, self.time = None, 0.0

    def get(self):
        with self.lock:
            if self.value is not None and time.time() - self.time < CACHE_SECONDS:
                return self.value
            try:
                self.value = (200, {"ok": True, "status": shape(self.reader())})
            except MonitorError as e:
                self.value = (502, {"ok": False, "error": str(e)})
            except Exception as e:  # never take the dashboard down
                self.value = (502, {"ok": False, "error": "Unexpected error: %s" % type(e).__name__})
            self.time = time.time()
            return self.value


def make_handler(cache, dashboard_path, allowed_hosts):
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "clxtch-monitor/" + VERSION
        sys_version = ""

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body, ctype):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self' 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            # Only answer to this laptop's own names (blocks DNS-rebinding tricks from web pages).
            if (self.headers.get("Host") or "").lower() not in allowed_hosts:
                return self._send(403, json.dumps({"error": "Forbidden host."}), "application/json")
            path = urllib.parse.urlsplit(self.path).path
            if path in ("/", "/index.html"):
                with open(dashboard_path, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if path == "/api/status":
                code, body = cache.get()
                return self._send(code, json.dumps(body), "application/json")
            if path == "/api/info":
                return self._send(200, json.dumps({"version": VERSION, "server": cache.server_name}), "application/json")
            return self._send(404, json.dumps({"error": "Not found."}), "application/json")

        def do_POST(self):
            self._send(405, json.dumps({"error": "Read-only."}), "application/json")

        do_PUT = do_DELETE = do_PATCH = do_POST

    return Handler


class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def allowed_hosts(port):
    return {"localhost:%d" % port, "127.0.0.1:%d" % port, "penguin.linux.test:%d" % port, "[::1]:%d" % port}


def make_server(config, listen="127.0.0.1", port=DEFAULT_PORT, dashboard_path=None, reader=None):
    dashboard_path = dashboard_path or os.path.join(HERE, "dashboard.html")
    cache = StatusCache(reader or (lambda: read_raw(config)), urllib.parse.urlsplit(config["server"]).hostname)
    srv = ThreadingServer((listen, port), None)
    srv.RequestHandlerClass = make_handler(cache, dashboard_path, allowed_hosts(srv.server_address[1]))
    return srv


# ---------------------------------------------------------------- command line

def main(argv=None):
    ap = argparse.ArgumentParser(description="clxtch Server Monitor (reads a Windows server over WinRM; installs nothing on it)")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--pair", nargs=2, metavar=("SERVER", "USER"), help="save and test the server sign-in")
    g.add_argument("--serve", action="store_true", help="serve the dashboard on this laptop")
    g.add_argument("--check", action="store_true", help="print one status summary")
    ap.add_argument("--json", action="store_true", help="with --check: print the full status as JSON")
    ap.add_argument("--insecure-tls", action="store_true", help="with --pair and an https:// server: accept a self-signed certificate")
    ap.add_argument("--listen", default="127.0.0.1", help="address to listen on (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="dashboard port (default %d)" % DEFAULT_PORT)
    a = ap.parse_args(argv)
    try:
        if a.pair:
            server = normalize_server(a.pair[0])
            pw = os.environ.get("CLXTCH_MONITOR_PASSWORD")
            if pw is None:
                pw = getpass.getpass("Password for %s on %s: " % (a.pair[1], urllib.parse.urlsplit(server).hostname))
            config = {"server": server, "user": a.pair[1], "password": pw}
            if a.insecure_tls:
                config["insecure_tls"] = True
            status = shape(read_raw(config))
            save_config(config)
            print("Connected to %s: %s" % (status["server"], status["verdict"]["text"]))
            if any(x["text"].startswith("Limited view") for x in status["attention"]):
                print("Note: this account can't read everything; an administrator account shows the full picture.")
            unit = os.path.expanduser("~/.config/systemd/user/clxtch-monitor.service")
            if shutil.which("systemctl") and os.path.exists(unit):
                subprocess.run(["systemctl", "--user", "restart", "clxtch-monitor.service"], check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return 0
        config = load_config()
        if a.check:
            s = shape(read_raw(config))
            if a.json:
                print(json.dumps(s, indent=2))
            else:
                print("%s: %s" % (s["server"], s["verdict"]["text"]))
                for item in s["attention"]:
                    print("  [%s] %s" % (item["severity"], item["text"]))
            return 0
        srv = make_server(config, a.listen, a.port)
        print("Server Monitor running on http://localhost:%d (reading %s)" % (a.port, config["server"]), flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    except MonitorError as e:
        print("clxtch-monitor: " + str(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
