"""mac/check.sh with made-up apps: it passes only on the answer of the app it started, and never waits without end."""

import os
import plistlib
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.own_ports import own_ports

CHECK = Path(__file__).resolve().parents[1] / "mac" / "check.sh"
PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict><key>CFBundleShortVersionString</key><string>9.8.7</string></dict></plist>"""
# A server as the app's: -port N, and what /api/health says it is. It goes away by itself, so that none is left behind.
SERVER = """
import json, os, socket, socketserver, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

socket.getfqdn = lambda name="": time.sleep(60)  # as on a slow Mac, only longer: whoever asks for the machine's name waits

port, version = int(sys.argv[sys.argv.index("-port") + 1]), os.environ.get("SAYS", "9.8.7")
time.sleep(float(os.environ.get("SLOW", "0")))


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        body = {"/": "<title>Tally</title>", "/api/health": json.dumps({"ok": True, "version": version})}.get(self.path, "{}")
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    def server_bind(self):  # as the app's (tally/http_server.py): the machine's name is not asked for
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


server = Server(("127.0.0.1", port), Page)
with open(os.environ["PIDS"], "a") as f:
    print(os.getpid(), file=f)
threading.Timer(30, lambda: os._exit(0)).start()
server.serve_forever()
"""


class Answering(BaseHTTPRequestHandler):
    """Somebody else's page, which looks just like the app's."""

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"<title>Tally</title>" if self.path == "/" else b'{"ok":true,"version":"9.8.7"}')

    def log_message(self, format, *args):
        pass


@unittest.skipUnless(sys.platform == "darwin" and os.path.exists("/usr/sbin/lsof"), "the check is for a Mac")
class MacCheck(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.app = self.tmp / "Tally.app"
        (self.app / "Contents/MacOS").mkdir(parents=True)
        (self.app / "Contents/Info.plist").write_text(PLIST)
        (self.app / "Contents/Resources").mkdir()
        for file in ("PrivacyInfo.xcprivacy", "report-list.json"):
            (self.app / "Contents/Resources" / file).write_text("there")
        (self.tmp / "server.py").write_text(SERVER)
        self.addCleanup(self.stop_servers)
        self.ports = own_ports(3)

    def stop_servers(self):
        for pid in (self.tmp / "pids").read_text().split() if (self.tmp / "pids").exists() else ():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass

    def check(self, app_does, wait=40, around=(), **for_app):
        program = self.app / "Contents/MacOS/Tally"
        server = '"%s" -I -B "%s" "$@"' % (sys.executable, self.tmp / "server.py")
        # The check passes nothing of its environment on to the app, so what the made-up app is to know is written into it.
        told = "".join("export %s=%s\n" % (k, shlex.quote(v)) for k, v in {"PIDS": str(self.tmp / "pids"), **for_app}.items())
        program.write_text("#!/bin/sh\n" + told + app_does.replace("SERVER", server) + "\n")
        program.chmod(0o700)
        env = {"HOME": str(self.tmp), "TMPDIR": str(self.tmp), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
               "TALLY_CHECK_WAIT": str(wait), "TALLY_CHECK_PORTS": " ".join(map(str, self.ports)), **dict(around)}
        # `-I` above keeps the server from the variables of Python, not from these.
        return subprocess.run(["/bin/sh", str(CHECK), str(self.app)], env=env, capture_output=True, text=True, timeout=90)

    def assertFails(self, result, why):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(why, result.stderr)
        kept = result.stderr.rsplit("Kept in ", 1)[-1].partition("\n")[0]  # after it the shell may say that it ended the app
        self.assertIn(why, Path(kept).read_text())  # the log stays

    def test_the_app_that_serves_itself_passes(self):
        result = self.check("exec SERVER")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_what_it_starts_reads_no_real_records_and_keeps_nothing_under_the_name_of_the_app(self):
        """Run at a desk, it once read the real logs (the shell said where they are) and wrote into the installed app's settings."""
        info = {"CFBundleShortVersionString": "9.8.7", "CFBundleIdentifier": "com.jasonhmy.tally", "TallyGroup": "TEAM.com.jasonhmy.tally",
                "CFBundleURLTypes": [{"CFBundleURLSchemes": ["tally"]}]}
        (self.app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
        widgets = self.app / "Contents/PlugIns/TallyWidgets.appex/Contents/Resources"
        widgets.mkdir(parents=True)
        (widgets / "PrivacyInfo.xcprivacy").write_text("there")
        real = {name: "/Users/somebody/records" for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "T3_USERDATA_DIR", "TALLY_CLAUDE_DIR", "HERMES_HOME")}
        seen, started = self.tmp / "seen", self.tmp / "started"
        result = self.check('env > "%s"\ncp -R "$(dirname "$0")/.." "%s"\nexec SERVER' % (seen, started), around=real)
        self.assertEqual(result.returncode, 0, result.stderr)
        env = dict(line.split("=", 1) for line in seen.read_text().splitlines() if "=" in line)
        self.assertEqual(sorted(set(env) & set(real)), [])
        self.assertEqual(env["HOME"], env["CFFIXED_USER_HOME"])
        self.assertNotEqual(env["HOME"], str(self.tmp))
        ran = plistlib.loads((started / "Info.plist").read_bytes())
        self.assertEqual(ran["CFBundleIdentifier"], "com.jasonhmy.tally.check")
        self.assertEqual([k for k in ("TallyGroup", "CFBundleURLTypes") if k in ran], [])  # no shared folder, no tally:// address
        self.assertFalse((started / "PlugIns").exists())  # no widgets to be told of
        self.assertEqual(plistlib.loads((self.app / "Contents/Info.plist").read_bytes()), info)  # the app itself is as it was
        self.assertFalse(Path(env["HOME"]).exists())  # and nothing is left

    def test_an_app_without_its_privacy_manifest_fails(self):
        for file in ("PrivacyInfo.xcprivacy", "report-list.json"):
            (self.app / "Contents/Resources" / file).rename(self.tmp / file)
            result = self.check("exec SERVER")
            self.assertEqual(result.returncode, 1)
            self.assertIn("No %s in" % file, result.stderr)
            (self.tmp / file).rename(self.app / "Contents/Resources" / file)

    def test_widgets_without_their_privacy_manifest_fail(self):
        (self.app / "Contents/PlugIns/TallyWidgets.appex/Contents/Resources").mkdir(parents=True)
        result = self.check("exec SERVER")
        self.assertEqual(result.returncode, 1)
        self.assertIn("No PrivacyInfo.xcprivacy in", result.stderr)

    def test_the_app_whose_server_is_its_child_passes_and_leaves_none(self):
        result = self.check("SERVER & wait")
        self.assertEqual(result.returncode, 0, result.stderr)
        pid = int((self.tmp / "pids").read_text())
        for _ in range(50):
            if subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode:
                return
            time.sleep(0.1)
        self.fail("the server is still there")

    def test_a_slow_start_passes(self):
        result = self.check("exec SERVER", SLOW="6")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_another_on_the_usual_port_does_not_count_for_an_app_that_does_nothing(self):
        other = ThreadingHTTPServer(("127.0.0.1", self.ports[0]), Answering)
        thread = threading.Thread(target=other.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        self.assertFails(self.check("exec /bin/sleep 3"), "The app ended")

    def test_without_a_test_it_takes_the_ports_of_the_app(self):
        """And no test takes one of those: another one, or the app that is installed, may be there at the same time."""
        first, last = map(int, re.search(r"usual = Array\((\d+)\.\.\.(\d+)\)", (CHECK.parent / "Source.swift").read_text()).groups())
        script = CHECK.read_text()
        self.assertIn("$(seq %d %d)" % (first, last), script)
        self.assertTrue(first <= int(re.search(r"TALLY_CHECK_PORTS:-(\d+)", script)[1]) <= last)
        for file in Path(__file__).parent.glob("*.py"):
            self.assertEqual([n for n in re.findall(r"\b\d{5}\b", file.read_text()) if first <= int(n) <= last], [], file.name)

    def test_a_server_that_is_not_of_this_app_does_not_count(self):
        # It takes the port after the check has looked, and it is nobody's child.
        self.assertFails(self.check("(SERVER > /dev/null 2>&1 &)\nexec /bin/sleep 30"), "is not this app")

    def test_another_version_fails(self):
        self.assertFails(self.check("exec SERVER", SAYS="9.8.6"), "version '9.8.6', the app is 9.8.7")

    def test_an_app_that_ends_fails_at_once_and_says_what_it_said(self):
        started = time.monotonic()
        result = self.check("echo cannot start >&2; exit 3")
        self.assertFails(result, "The app ended")
        self.assertIn("cannot start", result.stderr)
        self.assertLess(time.monotonic() - started, 30)

    def test_a_server_that_never_answers_ends_in_time(self):
        mute = ('exec "%s" -I -c \'import socket,sys,time; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", int(sys.argv[-1]))); '
                's.listen(64); time.sleep(60)\' "$@"' % sys.executable)
        started = time.monotonic()
        self.assertFails(self.check(mute, wait=6), "No page from the app in 6 seconds")
        self.assertLess(time.monotonic() - started, 40)


if __name__ == "__main__":
    unittest.main()
