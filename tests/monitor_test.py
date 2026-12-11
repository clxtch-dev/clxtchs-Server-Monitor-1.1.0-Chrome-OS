# Copyright (c) 2026 Jordan Edwards (clxtch.dev). All rights reserved. See LICENSE.txt.
"""Tests for the laptop-only Server Monitor. Run: python3 -m unittest -v tests/monitor_test.py"""
import base64
import datetime as dt
import http.client
import importlib.util
import json
import os
import re
import stat
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("clxmon", os.path.join(ROOT, "clxtch-monitor.py"))
mon = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mon)

NOW = dt.datetime(2026, 12, 11, 12, 0, tzinfo=dt.timezone.utc)
PASSWORD = "S3cret-Pa55word!"
RAW = {
    "server": "NAS", "os": "Windows Server 2025 Standard (build 26100)", "boot": "2026-12-06T09:00:00.1234567Z",
    "memTotal": 32 * 2 ** 30, "memFree": 20 * 2 ** 30, "cpu": 12.0,
    "volumes": [{"root": "C:\\", "label": "", "size": 200 * 2 ** 30, "free": 120 * 2 ** 30, "health": "Healthy", "type": "Fixed"},
                {"root": "D:\\", "label": "Media", "size": 4000 * 2 ** 30, "free": 300 * 2 ** 30, "health": "Healthy", "type": "Fixed"}],
    "shares": [{"name": "Media", "encrypted": True}, {"name": "Old", "encrypted": False}],
    "clients": ["10.0.0.5", "10.0.0.5", "10.0.0.7"], "pendingReboot": True,
    "backup": {"installed": True, "lastSuccess": "2026-12-11T02:00:00.0000000Z", "lastResult": 0, "next": "2026-12-12T02:00:00.0000000Z"},
    "address": "192.168.1.20", "limited": [],
}


class ShapeTests(unittest.TestCase):
    def test_normalize_server(self):
        self.assertEqual(mon.normalize_server("192.168.1.20"), "http://192.168.1.20:5985/wsman")
        self.assertEqual(mon.normalize_server("nas:5999"), "http://nas:5999/wsman")
        self.assertEqual(mon.normalize_server("https://nas"), "https://nas:5986/wsman")
        self.assertEqual(mon.normalize_server("http://nas:5985/wsman"), "http://nas:5985/wsman")
        for bad in ("", "ftp://nas", "http://nas/other", "nas?x=1"):
            with self.assertRaises(mon.MonitorError):
                mon.normalize_server(bad)

    def test_parse_iso_handles_powershell_round_trip_format(self):
        self.assertEqual(mon.parse_iso("2026-12-06T09:00:00.1234567Z"), dt.datetime(2026, 12, 6, 9, 0, 0, 123456, tzinfo=dt.timezone.utc))
        self.assertEqual(mon.parse_iso("2026-12-06T09:00:00Z").hour, 9)
        self.assertIsNone(mon.parse_iso(None)); self.assertIsNone(mon.parse_iso("/Date(123)/"))

    def test_shape_summary_and_attention(self):
        s = mon.shape(RAW, NOW)
        self.assertEqual(s["verdict"]["level"], "Warning")
        self.assertEqual(s["uptimeSeconds"], 5 * 86400 + 3 * 3600 - 1)
        self.assertEqual(s["memory"]["usedPercent"], 38)
        self.assertEqual([v["usedPercent"] for v in s["volumes"]], [40, 92])
        self.assertEqual(s["shares"], {"count": 2, "encrypted": 1})
        self.assertEqual(s["clients"]["count"], 2)
        self.assertEqual(s["backup"]["lastResult"], "Succeeded")
        texts = [a["text"] for a in s["attention"]]
        self.assertIn("D:\\ (Media) is 92% full.", texts)
        self.assertTrue(any("not encrypted: Old" in t for t in texts))
        self.assertEqual(s["attention"][-1]["severity"], "Info")  # restart pending is info, sorted last
        self.assertEqual(s["verdict"]["text"], "2 things need attention")

    def test_shape_healthy_critical_and_limited(self):
        ok = dict(RAW, shares=[], pendingReboot=False, volumes=RAW["volumes"][:1])
        self.assertEqual(mon.shape(ok, NOW)["verdict"], {"level": "Healthy", "text": "Everything looks good."})
        bad = dict(ok, volumes=[dict(RAW["volumes"][1], health="Unhealthy")])
        self.assertEqual(mon.shape(bad, NOW)["verdict"]["level"], "Critical")
        old = dict(ok, backup={"installed": True, "lastSuccess": "2026-11-01T00:00:00Z", "lastResult": 2147942402})
        t = [a["text"] for a in mon.shape(old, NOW)["attention"]]
        self.assertIn("The last backup failed.", t); self.assertTrue(any("40 days ago" in x for x in t))
        lim = mon.shape({"server": "NAS", "limited": ["drives", "shares"]}, NOW)
        self.assertEqual(lim["verdict"]["level"], "Healthy")
        self.assertIn("Limited view (drives, shares)", lim["attention"][0]["text"])
        self.assertIsNone(lim["uptimeSeconds"])

    def test_remote_script_is_read_only_and_fits_a_command_line(self):
        script = mon.REMOTE_SCRIPT
        verbs = set(re.findall(r"\b([A-Z][a-z]+)-[A-Z][A-Za-z]+", script))
        self.assertLessEqual(verbs, {"Get", "Where", "Sort", "ForEach", "Measure", "Test", "ConvertTo"}, verbs)
        for forbidden in ("Invoke-", "iex", "Start-Process", "Remove-", "Set-", "New-", "Out-File", "Add-Content", "> "):
            self.assertNotIn(forbidden, script)
        encoded = base64.b64encode(script.encode("utf-16-le"))
        self.assertLess(len(encoded) + 60, 8000, "powershell -EncodedCommand would exceed the cmd.exe line limit")

    def test_error_messages_are_plain(self):
        class InvalidCredentialsError(Exception):
            pass
        class ConnectionError(Exception):
            pass
        self.assertIn("built-in Administrator", mon.explain(InvalidCredentialsError("401"), "nas"))
        self.assertIn("Cannot reach nas", mon.explain(ConnectionError("Max retries"), "nas"))
        self.assertIn("isn't allowed", mon.explain(Exception("Access is denied."), "nas"))


class ConfigTests(unittest.TestCase):
    def test_config_is_private_and_validated(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "sub", "config.json")
            mon.save_config({"server": "http://nas:5985/wsman", "user": "Administrator", "password": PASSWORD}, p)
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(p)).st_mode), 0o700)
            self.assertEqual(mon.load_config(p)["password"], PASSWORD)
            with self.assertRaisesRegex(mon.MonitorError, "Not set up"):
                mon.load_config(os.path.join(d, "missing.json"))
            mon.save_config({"server": "x"}, p)
            with self.assertRaisesRegex(mon.MonitorError, "incomplete"):
                mon.load_config(p)


class ProxyTests(unittest.TestCase):
    def start(self, reader):
        srv = mon.make_server({"server": "http://nas:5985/wsman", "user": "Administrator", "password": PASSWORD}, port=0, reader=reader)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def get(self, port, path, host=None, method="GET"):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request(method, path, headers={"Host": host or "localhost:%d" % port})
        r = c.getresponse(); body = r.read(); c.close()
        return r, body

    def test_serves_dashboard_and_status_without_exposing_sign_in(self):
        calls = []
        port = self.start(lambda: calls.append(1) or RAW)
        r, body = self.get(port, "/")
        self.assertEqual(r.status, 200); self.assertIn(b"Server Monitor", body)
        self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
        for _ in range(3):
            r, body = self.get(port, "/api/status")
        data = json.loads(body)
        self.assertEqual(r.status, 200); self.assertEqual(data["status"]["server"], "NAS")
        self.assertEqual(len(calls), 1, "status must be cached so the server is not queried on every refresh")
        for path in ("/", "/api/status", "/api/info"):
            text = self.get(port, path)[1].decode()
            self.assertNotIn(PASSWORD, text); self.assertNotIn("Administrator", text)

    def test_read_only_host_checked_and_errors_reported(self):
        def fail():
            raise mon.MonitorError("The server refused the sign-in.")
        port = self.start(fail)
        self.assertEqual(self.get(port, "/", method="POST")[0].status, 405)
        self.assertEqual(self.get(port, "/", host="evil.example:%d" % port)[0].status, 403)
        self.assertEqual(self.get(port, "/../monitor/clxtch-monitor.py")[0].status, 404)
        r, body = self.get(port, "/api/status")
        self.assertEqual(r.status, 502); self.assertIn("refused the sign-in", json.loads(body)["error"])

    def test_listens_on_loopback_only_by_default(self):
        srv = mon.make_server({"server": "http://nas:5985/wsman", "user": "u", "password": "p"}, port=0, reader=lambda: RAW)
        try:
            self.assertEqual(srv.server_address[0], "127.0.0.1")
        finally:
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
