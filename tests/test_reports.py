"""Usage data: what the apps send, when they send nothing, and what the small server takes in (docs/privacy.md)."""

import contextlib
import importlib.util
import io
import json
import os
import plistlib
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests.own_prefs import own_name
from tests.test_isolation import NOTHING_OPENS, past_the_recorder

ROOT = Path(__file__).resolve().parents[1]
LIST = ROOT / "reports/report-list.json"
EEA = "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE IS LI NO".split()
ALWAYS = {"v": 1, "device": "mac", "lang": "en", "version": "2.9.0", "os": "15"}


def load(name):
    spec = importlib.util.spec_from_file_location("tally_" + name, ROOT / "reports" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def serve(test, server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return "http://127.0.0.1:%d" % server.server_port


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def listening(port, wait=10):
    until = time.monotonic() + wait
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            if time.monotonic() > until:
                raise
            time.sleep(0.05)


def counted(db):
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return {tuple(key): n for *key, n in conn.execute("SELECT day, event, device, version, field, value, n FROM counts")}


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.reports = load("server")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "reports.db"
        self.today = date(2026, 12, 29)
        self.url = self.start()

    def start(self, **more):
        self.server = self.reports.make_server(port=0, db=self.db, listed=LIST, prices=ROOT / "prices.json", today=lambda: self.today, **more)
        return serve(self, self.server) + "/report"

    def post(self, body, url=None, headers=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        request = urllib.request.Request(url or self.url, data=data, headers=headers or {}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=5) as answer:
                return answer.status
        except urllib.error.HTTPError as error:
            error.close()
            return error.code

    def day(self, **more):
        return {**ALWAYS, "event": "day", "day": self.today.isoformat(), **more}

    def reports_of(self, event="day"):
        return sum(n for key, n in counted(self.db).items() if key[1] == event and key[4] == "")

    def test_takes_what_is_on_the_list(self):
        model = next(iter(json.loads((ROOT / "prices.json").read_text())["models"]))
        self.assertEqual(self.post({**ALWAYS, "event": "setup", "day": "2026-12-29", "step": "first_screen"}), 204)
        self.assertEqual(self.post({**ALWAYS, "event": "problem", "day": "2026-12-29", "kind": "server_exit"}), 204)
        self.assertEqual(self.post(self.day(new_week=True, pages=["overview", "settings"], models=[model], tool_count="3-5")), 204)
        self.assertEqual([self.reports_of(x) for x in ("setup", "problem", "day")], [1, 1, 1])

    def test_refuses_all_of_what_has_one_thing_wrong(self):
        good = self.day(opens="1")
        for bad in (
            {**good, "title": "Fix the login"}, {**good, "path": "/Users/x"}, {**good, "install": "a1b2"},
            {**good, "chip": "arm64"}, {**good, "machines": "1"}, {**good, "os": "15.6"},
            {**good, "opens": "7"}, {**good, "opens": 1}, {**good, "pages": ["overview", "secret"]},
            {**good, "pages": "overview"}, {**good, "pages": ["overview", "overview"]}, {**good, "new_week": "yes"},
            {**good, "models": ["acme-secret-finetune"]}, {**good, "version": "2.8.0-my-fork"}, {**good, "os": "x" * 20},
            {**good, "version": "2.8.0\n"}, {**good, "day": "2026-12-29T10:00"}, {**good, "day": "2026-01-01"},
            {**good, "day": "2027-03-01"}, {**good, "v": 2}, {**good, "v": True}, {**good, "event": "other"}, {**good, "step": "example"},
            {k: v for k, v in good.items() if k != "lang"}, {**ALWAYS, "event": "setup", "day": "2026-12-29"},
            [good], "day", b"{", b"\xff\xfe", b"[" * 3000,
        ):
            self.assertEqual(self.post(bad), 400, bad)
        twice = json.dumps(good)[:-1] + ', "opens": "0"}'
        self.assertEqual(self.post(twice.encode()), 400)
        self.assertEqual(counted(self.db), {})

    def test_limits_size_and_how_many_in_a_minute(self):
        self.assertEqual(self.post(b"x" * 5000), 413)
        codes = [self.post(self.day()) for _ in range(self.reports.PER_MINUTE + 5)]
        self.assertEqual(codes.count(204), self.reports.PER_MINUTE - 1)  # the big one counts too
        self.assertEqual(codes[-1], 429)

    def test_limits_how_many_in_a_day_also_over_a_restart(self):
        self.reports.PER_DAY = 3
        self.assertEqual([self.post(self.day()) for _ in range(4)], [204, 204, 204, 429])
        self.url = self.start()
        self.assertEqual(self.post(self.day()), 429)
        self.today += timedelta(days=1)
        self.assertEqual(self.post(self.day()), 204)

    def test_a_version_that_was_never_released_is_counted_as_other(self):
        # And made-up ones that come first take nothing away from those that are out.
        for version in ("7.1.3", "9.9.9", "2.9.0", "0.1"):
            self.assertEqual(self.post(self.day(version=version)), 204)
        self.assertEqual({key[3]: n for key, n in counted(self.db).items() if key[4] == ""}, {"2.9.0": 1, "other": 3})

    def post_until_refused(self):
        """One day, filled with everything that is on the lists."""
        models = sorted(json.loads((ROOT / "prices.json").read_text())["models"])
        for device in ("mac", "iphone", "ipad"):
            for version in ("2.9.0", "0.1"):
                for i in range(0, len(models), 30):
                    code = self.post(self.day(device=device, version=version, models=models[i:i + 30]))
                    if code != 204:
                        return code
        return 204

    def test_a_database_that_is_nearly_full_lets_the_oldest_days_go(self):
        self.reports.MAX_BYTES, self.reports.PER_MINUTE = 64 * 1024, 100_000
        models = sorted(json.loads((ROOT / "prices.json").read_text())["models"])[:20]
        first = self.today
        for i in range(200):
            self.today = first + timedelta(days=i)
            self.assertEqual(self.post(self.day(models=models, pages=["overview", "cache"])), 204, i)
        self.assertLessEqual(self.db.stat().st_size, 64 * 1024)
        days = {key[0] for key in counted(self.db)}
        self.assertNotIn(first.isoformat(), days)
        self.assertIn(self.today.isoformat(), days)
        self.assertIn((self.today - timedelta(days=1)).isoformat(), days)

    def test_one_day_that_alone_would_fill_it_is_refused(self):
        self.reports.MAX_BYTES, self.reports.PER_MINUTE = 32 * 1024, 100_000
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(self.post_until_refused(), 429)
        self.assertLessEqual(self.db.stat().st_size, 32 * 1024)
        self.assertIn("full", said.getvalue())
        self.assertNotIn("127.0.0.1", said.getvalue())
        self.today += timedelta(days=1)  # and the next day it takes reports again
        self.assertEqual(self.post(self.day()), 204)

    def test_only_the_one_address_is_posted_to(self):
        self.assertEqual(self.post(self.day(), url=self.url + "/x"), 404)
        for path in ("/report", "/", "/reports.db"):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(self.url.replace("/report", path), timeout=5)
            self.assertIn(caught.exception.code, (404, 405, 501))
            caught.exception.close()

    def test_writes_no_log_and_keeps_no_address(self):
        said = io.StringIO()
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
            self.post(self.day(), headers={"X-Forwarded-For": "203.0.113.9", "Cf-Connecting-Ip": "203.0.113.9", "User-Agent": "spy"})
            self.post(b"nonsense", headers={"X-Forwarded-For": "203.0.113.9"})
            time.sleep(0.2)
        self.assertEqual(said.getvalue(), "")
        kept = json.dumps(list(counted(self.db)))
        for secret in ("203.0.113", "127.0.0.1", "spy"):
            self.assertNotIn(secret, kept)

    def test_no_report_is_kept_only_how_often_each_value_was_said(self):
        for more in ({"opens": "1", "pages": ["overview", "cache"], "new_week": True}, {"opens": "1", "theme": "teal"}):
            self.assertEqual(self.post(self.day(**more)), 204)
        key = (self.today.isoformat(), "day", "mac", "2.9.0")
        said = counted(self.db)
        self.assertEqual([said[(*key, *x)] for x in (("", ""), ("opens", "1"), ("pages", "cache"), ("new_week", "true"), ("theme", "teal"), ("os", "15"), ("lang", "en"))],
                         [2, 2, 1, 1, 1, 2, 2])
        with contextlib.closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(sorted(name for name, in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")), ["counts", "taken"])
            self.assertEqual(conn.execute("SELECT * FROM taken").fetchall(), [(self.today.isoformat(), 2)])  # how many came today
        # Nothing on the disk says which values came together.
        for file in self.db.parent.iterdir():
            self.assertNotIn(b'"opens"', file.read_bytes(), file.name)

    def test_the_summary_is_of_exactly_so_many_days(self):
        now = datetime.now(timezone.utc).date()
        with contextlib.closing(sqlite3.connect(self.db)) as conn, conn:
            for ago, opens in ((0, "1"), (29, "2-5"), (30, "6-20")):
                self.reports.add(conn, {**self.day(opens=opens), "day": (now - timedelta(days=ago)).isoformat()}, ["2.9.0"])
        run = lambda *args: subprocess.run([sys.executable, "-B", str(ROOT / "reports/summary.py"), "--db", str(self.db), *args], capture_output=True, text=True, check=True).stdout
        said = run("--days", "30")
        self.assertRegex(said, r"(?m)^day\s+opens\s+1\s+1$")
        self.assertRegex(said, r"(?m)^day\s+opens\s+2-5\s+1$")
        self.assertNotIn("6-20", said)
        self.assertRegex(said, r"(?m)^day\s+\(reports\)\s+-\s+2$")
        self.assertRegex(said, r"(?m)^day\s+version\s+2\.9\.0\s+2$")
        self.assertRegex(said, r"(?m)^day\s+device\s+mac\s+2$")
        self.assertRegex(run(), r"(?m)^day\s+opens\s+6-20\s+1$")

    def drip(self, first, then=b"x", every=0.2, longest=6):
        """A sender that is never silent for long and never done. Says after how many seconds it was hung up on."""
        started = time.monotonic()
        with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=every) as s:
            s.sendall(first)
            while time.monotonic() - started < longest:
                try:
                    if s.recv(100) == b"":
                        break
                except TimeoutError:
                    try:
                        s.sendall(then)
                    except OSError:
                        break
                except OSError:
                    break
        return time.monotonic() - started

    def test_a_request_has_an_end_however_slowly_it_is_fed(self):
        self.url = self.start(deadline=1)
        self.assertLess(self.drip(b"POST /report HTTP/1.1\r\nContent-Length: 1000\r\n\r\n"), 3)  # the body
        self.assertLess(self.drip(b"POST /report HTTP/1.1\r\nX: "), 3)  # the headers
        slow = [threading.Thread(target=self.drip, args=(b"POST /report HTTP/1.1\r\nX: ",)) for _ in range(self.reports.AT_ONCE)]
        for one in slow:
            one.start()
        time.sleep(2.5)  # they have all been let go again
        self.assertEqual(self.post(self.day()), 204)
        for one in slow:
            one.join()
        self.assertEqual(self.reports_of(), 1)

    def test_what_cannot_be_written_in_time_is_not_counted(self):
        # The app thinks it did not arrive and sends it again tomorrow: counted now, it would be counted twice. SQLite
        # counts a wait by the pauses it meant to make, and on a busy machine each is late, so a wait can end long after
        # its time. Here the clock is turned while the server waits, and nothing is waited for.
        turned = [0]
        self.reports.time = types.SimpleNamespace(monotonic=lambda: time.monotonic() + turned[0])
        self.url = self.start(deadline=30)
        opened = self.reports._open
        # What somebody else does with the database, and the statements of the server that cannot go on before they let go.
        writer = (["BEGIN IMMEDIATE"], ("BEGIN EXCLUSIVE", "DELETE"))
        reader = (["BEGIN", "SELECT * FROM counts"], ("BEGIN EXCLUSIVE", "COMMIT"))  # a reader holds up only the last step
        for late, status, then in ((60, 429, 0), (0, 204, 2)):
            for how, waits in (writer, reader):
                with contextlib.closing(sqlite3.connect(self.db, isolation_level=None, check_same_thread=False)) as other:
                    def let_go(statement):
                        if other.in_transaction and statement.startswith(waits):
                            turned[0] += late
                            other.execute("ROLLBACK")

                    def watched(*args):
                        conn = opened(*args)
                        conn.set_trace_callback(let_go)
                        return conn

                    for statement in how:
                        other.execute(statement).fetchall()
                    self.reports._open = watched
                    with contextlib.redirect_stderr(io.StringIO()):
                        self.assertEqual(self.post(self.day()), status, (late, how))
                    self.assertFalse(other.in_transaction, how)  # the server came to that step
                    self.reports._open = opened
            self.assertEqual(self.reports_of(), then, late)
        with contextlib.closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT n FROM taken").fetchall(), [(2,)])  # nor in how many came

    def test_starts_without_asking_for_the_name_of_the_machine(self):
        # HTTPServer asks between bind and listen. On some Macs that takes half a minute, and until then the port is taken
        # and answers nobody.
        with mock.patch("socket.getfqdn", side_effect=AssertionError("asked for the name")):
            self.url = self.start()
        self.assertEqual(self.post(self.day()), 204)

    def test_the_server_gives_up_before_the_app_does(self):
        app = (ROOT / "app/Reports.swift").read_text()
        silence = int(re.search(r"URLRequest\(url: address, timeoutInterval: (\d+)\)", app)[1])
        whole = int(re.search(r"timeoutIntervalForResource = (\d+)", app)[1])
        self.assertLess(self.reports.DEADLINE, min(silence, whole))


class DeployTests(unittest.TestCase):
    """The server as the deploy notes lay it out."""

    @unittest.skipUnless(os.environ.get("GITHUB_ACTIONS") and sys.platform == "linux", "installs a unit: only on a machine that is thrown away")
    def test_the_unit_starts_under_systemd(self):
        def sudo(*command, check=True):
            done = subprocess.run(["sudo", "-n", *command], capture_output=True, text=True)
            if check and done.returncode:
                self.fail("%s: %s%s\n%s" % (command, done.stdout, done.stderr, subprocess.run(["sudo", "-n", "journalctl", "-u", "tally-reports"], capture_output=True, text=True).stdout))
            return done.stdout

        def remove():
            sudo("systemctl", "stop", "tally-reports", check=False)
            sudo("rm", "-rf", "/opt/tally-reports", "/run/systemd/system/tally-reports.service", "/var/lib/private/tally-reports", "/var/lib/tally-reports")
            sudo("systemctl", "daemon-reload")

        self.addCleanup(remove)
        sudo("mkdir", "-p", "/opt/tally-reports")
        sudo("cp", *map(str, (*(ROOT / "reports").glob("*.py"), LIST, ROOT / "prices.json")), "/opt/tally-reports/")
        sudo("chmod", "-R", "a+rX,go-w", "/opt/tally-reports")
        sudo("cp", str(ROOT / "reports/tally-reports.service"), "/run/systemd/system/")
        sudo("systemctl", "daemon-reload")
        sudo("systemctl", "start", "tally-reports")
        try:
            listening(8790)
        except OSError:
            self.fail(sudo("journalctl", "-u", "tally-reports"))
        today = datetime.now(timezone.utc).date().isoformat()
        body = json.dumps({**ALWAYS, "event": "problem", "day": today, "kind": "server_exit"}).encode()
        with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8790/report", data=body), timeout=5) as answer:
            self.assertEqual(answer.status, 204)
        self.assertRegex(sudo("python3", "-B", "/opt/tally-reports/summary.py"), r"(?m)^problem\s+kind\s+server_exit\s+1$")
        self.assertEqual(sudo("systemctl", "is-active", "tally-reports").strip(), "active")
        self.assertNotIn("Traceback", sudo("journalctl", "-u", "tally-reports"))

    def test_it_runs_from_a_folder_of_its_own(self):
        with tempfile.TemporaryDirectory() as folder:
            for file in (*(ROOT / "reports").glob("*.py"), LIST, ROOT / "prices.json"):
                shutil.copy(file, folder)
            port = free_port()
            server = subprocess.Popen([sys.executable, "-I", "-B", folder + "/server.py", "--db", folder + "/reports.db", "--port", str(port)], stderr=subprocess.PIPE, cwd="/")
            try:
                listening(port)
                today = datetime.now(timezone.utc).date().isoformat()
                body = json.dumps({**ALWAYS, "event": "problem", "day": today, "kind": "server_exit"}).encode()
                with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/report" % port, data=body), timeout=5) as answer:
                    self.assertEqual(answer.status, 204)
                said = subprocess.run([sys.executable, "-B", folder + "/summary.py", "--db", folder + "/reports.db"], capture_output=True, text=True, check=True, cwd="/").stdout
                self.assertRegex(said, r"(?m)^problem\s+kind\s+server_exit\s+1$")
            finally:
                server.kill()
                server.communicate()

    def test_the_proxy_and_the_server_take_the_same_size(self):
        sizes = re.findall(r"(?:max_size|request_buffers) +(\S+)", (ROOT / "reports/Caddyfile").read_text())
        self.assertEqual(sizes, [str(load("server").MAX_BODY)] * 2)  # "4KB" would be 4000

    @unittest.skipUnless(shutil.which("caddy"), "needs Caddy")
    def test_the_proxy_passes_on_and_writes_down_nothing_of_the_sender(self):
        """reports/Caddyfile as it is, on this machine: all well, a server that breaks off, and no server at all."""
        got = []

        class Back(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                got.append(dict(self.headers))
                if body == b"cut":
                    self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nshort")
                elif body == b"rubbish":
                    self.wfile.write(b"rubbish\r\n\r\n")
                else:
                    self.send_response(int(body))
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                self.close_connection = True

            def log_message(self, *_):
                pass

        back = ThreadingHTTPServer(("127.0.0.1", 0), Back)
        threading.Thread(target=back.serve_forever, daemon=True).start()
        self.addCleanup(back.server_close)
        front = free_port()
        site = (ROOT / "reports/Caddyfile").read_text()
        for old, new in (("reports.example.org {", "http://127.0.0.1:%d {" % front), ("127.0.0.1:8790", "127.0.0.1:%d" % back.server_port)):
            self.assertIn(old, site)
            site = site.replace(old, new)
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "Caddyfile").write_text("{\n\tadmin off\n\tauto_https off\n}\n" + site)
            env = {"HOME": folder, "XDG_DATA_HOME": folder, "XDG_CONFIG_HOME": folder, "PATH": "/usr/bin:/bin"}
            log = Path(folder, "log")
            with log.open("wb") as out:
                caddy = subprocess.Popen([shutil.which("caddy"), "run", "--config", folder + "/Caddyfile", "--adapter", "caddyfile"], stdout=out, stderr=out, env=env)
            sender = {"Content-Type": "application/json", "Cf-Connecting-Ip": "203.0.113.9", "X-Forwarded-For": "203.0.113.9", "True-Client-Ip": "203.0.113.9",
                      "Cf-Ipcountry": "AU", "User-Agent": "spy", "Cookie": "who=me", "Accept-Language": "en-AU"}

            def post(body):
                try:
                    with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/report" % front, data=body, headers=sender), timeout=5) as answer:
                        return answer.status
                except urllib.error.HTTPError as error:
                    error.close()
                    return error.code

            try:
                listening(front)
                self.assertEqual([post(b"204"), post(b"400"), post(b"429")], [204, 400, 429])  # all well
                self.assertEqual(post(b"rubbish"), 502)  # it breaks off
                self.assertEqual(post(b"cut"), 200)  # half an answer: its status had already been said, and that is passed on
                self.assertEqual([post(b"204".ljust(4096)), post(b"204".ljust(4097)), post(b"9" * 9000)], [204, 413, 413])
                had = len(got)
                for method in ("GET", "HEAD", "PUT", "OPTIONS"):  # there is nothing to read, and the server is not bothered
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/report" % front, method=method, headers=sender), timeout=5)
                    caught.exception.close()
                    self.assertEqual(caught.exception.code, 404, method)
                for stays in (False, True):  # half a request: the sender hangs up, or says nothing more and listens
                    with socket.create_connection(("127.0.0.1", front), timeout=5) as s:
                        s.sendall(b"POST /report HTTP/1.1\r\nHost: 127.0.0.1\r\nCf-Connecting-Ip: 203.0.113.9\r\nContent-Length: 100\r\n\r\nhalf")
                        if stays:
                            s.shutdown(socket.SHUT_WR)
                            self.assertRegex(s.recv(100), rb"^HTTP/1.1 499 ")
                time.sleep(1)
                self.assertEqual(len(got), had)  # neither was passed on
                back.shutdown()
                back.server_close()
                self.assertEqual(post(b"204"), 502)  # it is not there
                time.sleep(0.5)
            finally:
                caddy.terminate()
                caddy.wait(10)
            said = log.read_text()
        for headers in got:
            self.assertLessEqual({k.lower() for k in headers}, {"host", "content-type", "content-length", "user-agent", "accept-encoding"}, headers)
            self.assertNotIn("spy", headers.get("User-Agent", ""))  # the proxy's own
        for word in ("203.0.113", "remote_ip", "client_ip", '"request"', "spy", "who=me"):
            self.assertNotIn(word, said)


class ListTests(unittest.TestCase):
    """What the apps say comes from the same list as what the server takes. These fail when one of them is changed alone."""

    def setUp(self):
        self.list = json.loads(LIST.read_text())
        self.events = self.list["events"]

    def cases(self, file, name):
        body = re.search(r"enum %s: String[^{]*\{(.*?)\n    \}" % name, (ROOT / file).read_text(), re.S)[1]
        found = []
        for line in re.findall(r"^\s*case (.+?)$", body, re.M):
            for part in line.split(";")[0].split(","):
                named = re.match(r'\s*(\w+)(?:\s*=\s*"([^"]*)")?', part)
                found.append(named[2] or named[1])
        return found

    def test_the_version_that_is_built_is_on_the_list(self):
        # Without it the server counts what the next one says as "other".
        version = re.search(r'(?m)^VERSION = "(.*)"', (ROOT / "tally/config.py").read_text())[1]
        self.assertIn(version, self.list["versions"])

    def test_steps_and_problems(self):
        self.assertEqual(self.cases("app/Reports.swift", "Step"), self.events["setup"]["step"])
        self.assertEqual(self.cases("app/Reports.swift", "Problem"), self.events["problem"]["kind"])

    def test_pages_spans_and_the_menu_bar(self):
        day = self.events["day"]
        pages = re.search(r"enum Page: .*?\n    case (.*?)\n", (ROOT / "app/Screen.swift").read_text(), re.S)[1].split(", ")
        self.assertEqual(set(day["pages"]["some"]), set(pages) | {"company", "model", "tool", "project", "session", "call", "name", "settings"})
        spans = re.search(r"enum Span: .*?\n?.*?case (today.*?)\n", (ROOT / "app/Desk.swift").read_text(), re.S)[1]
        spans = [x.split("=")[-1].strip(' "') for x in spans.split(";")[0].split(",")]
        self.assertEqual(day["spans"]["some"], spans)
        figures = re.search(r"enum Figure: String, CaseIterable \{ case (.*?) \}", (ROOT / "mac/Preferences.swift").read_text())[1].split(", ")
        self.assertEqual(day["menubar"]["some"], figures)

    def test_looks_widgets_and_languages(self):
        day, theme = self.events["day"], (ROOT / "app/Theme.swift").read_text()
        picks = re.search(r"static let picks = \[(.*?)\]", theme)[1].split(", ")
        self.assertEqual(len(day["theme"]), len(picks) + 1)  # and "custom"
        self.assertEqual(day["theme"][-1], "custom")
        self.assertEqual(day["shade"], re.search(r"enum Shade: String, Codable, CaseIterable \{ case (.*?)\n", theme)[1].split(", "))
        self.assertEqual(set(day["widgets"]["some"]), set(re.findall(r'AppIntentConfiguration\(kind: "(\w+)"', (ROOT / "widgets/Widgets.swift").read_text())))
        names = re.search(r'firstIndex\(of: desk\.look\.theme\)\.map \{ \[(.*?)\]', (ROOT / "app/ReportsSeen.swift").read_text())[1]
        self.assertEqual(day["theme"][:-1], re.findall(r'"(\w+)"', names))
        for value in day["source"]:
            self.assertIn('"%s"' % value, (ROOT / "mac/AppDelegate.swift").read_text())
        for value in self.list["always"]["device"]:
            self.assertIn('"%s"' % value, (ROOT / "app/Reports.swift").read_text())
        languages = {p.stem for p in (ROOT / "shared/words").glob("*.lproj")} | {"en", "other"}
        self.assertEqual(set(self.list["always"]["lang"]), languages)
        picks = re.search(r"static let picks = \[(.*?)\]", (ROOT / "app/Data.swift").read_text())[1].split(", ")
        self.assertEqual(day["refresh"], ["usual", *("%dm" % (int(x) // 60) for x in picks), "own"])

    def test_the_readers_are_not_named(self):
        # Which other apps are on a Mac is not collected (App Review 5.1.2(iv)): only how many.
        sys.path.insert(0, str(ROOT))
        from tally.ingest import SOURCE_INFO
        said = LIST.read_text().lower()
        for tool in SOURCE_INFO:
            self.assertNotIn('"%s"' % tool["id"].lower(), said)
        self.assertEqual(self.events["day"]["models"], {"some": "prices"})

    def test_off_by_itself_in_the_eu_and_the_eea(self):
        said = re.search(r"static let offByItself: Set<String> = \[(.*?)\]", (ROOT / "app/Reports.swift").read_text(), re.S)[1]
        self.assertLessEqual(set(EEA), set(re.findall(r'"(\w\w)"', said)))
        self.assertFalse({"GB", "CH", "US", "AU", "CN", "JP"} & set(re.findall(r'"(\w\w)"', said)))


class PackagingTests(unittest.TestCase):
    def test_no_address_in_the_repository(self):
        self.assertEqual(plistlib.loads((ROOT / "mac/Info.plist").read_bytes())["TallyReport"], "")
        project = (ROOT / "ios/project.yml").read_text()
        self.assertRegex(project, r'(?m)^\s*TALLY_REPORT: ""$')
        self.assertIn("TallyReport: $(TALLY_REPORT)", project)
        self.assertIn('plutil -replace TallyReport -string "${TALLY_REPORT:-}"', (ROOT / "mac/build.sh").read_text())

    def test_the_build_takes_the_lists_along(self):
        build, project = (ROOT / "mac/build.sh").read_text(), (ROOT / "ios/project.yml").read_text()
        for name in ("report-list.json", "PrivacyInfo.xcprivacy"):
            self.assertIn(name, build)
            self.assertIn(name, project)
        self.assertIn("../prices.json", project)

    @unittest.skipUnless(shutil.which("xcodegen"), "needs xcodegen")
    def test_the_iphone_project_puts_the_manifests_into_both_products(self):
        with tempfile.TemporaryDirectory() as folder:
            for part in ("ios", "app", "shared", "widgets", "reports", "contrib/icon"):
                shutil.copytree(ROOT / part, Path(folder, part), ignore=shutil.ignore_patterns("build", "*.xcodeproj", "__pycache__"))
            Path(folder, "web").mkdir()
            shutil.copy(ROOT / "web/icon-512.png", Path(folder, "web"))
            shutil.copy(ROOT / "prices.json", folder)
            subprocess.run(["xcodegen", "-q"], cwd=Path(folder, "ios"), check=True, capture_output=True)
            project = plistlib.loads(subprocess.run(["plutil", "-convert", "xml1", "-o", "-", Path(folder, "ios/Tally.xcodeproj/project.pbxproj")], check=True, capture_output=True).stdout)["objects"]
        for target in (x for x in project.values() if x["isa"] == "PBXNativeTarget"):
            files = [project[project[f]["fileRef"]] for phase in target["buildPhases"] if project[phase]["isa"] == "PBXResourcesBuildPhase" for f in project[phase]["files"]]
            self.assertEqual([x.get("name", x.get("path")) for x in files].count("PrivacyInfo.xcprivacy"), 1, target["name"])

    def test_the_policy_names_the_buttons_that_are_the_yes(self):
        starts = re.search(r"\*\*When it starts\.\*\*.*?(?=\n\n\*\*)", (ROOT / "docs/privacy.md").read_text(), re.S)[0]
        guide = (ROOT / "app/Guide.swift").read_text()
        for button in ("Start Counting", "Continue", "View Example Data", "Skip"):
            self.assertIn('t("%s")' % button, guide)
            self.assertIn("“%s”" % button, starts)

    def test_the_check_of_a_built_app_sends_nothing(self):
        self.assertIn("-report.on NO", (ROOT / "mac/check.sh").read_text())

    def test_privacy_manifests(self):
        for file, collects in (("mac/PrivacyInfo.xcprivacy", True), ("ios/PrivacyInfo.xcprivacy", True), ("widgets/PrivacyInfo.xcprivacy", False)):
            said = plistlib.loads((ROOT / file).read_bytes())
            self.assertIs(said["NSPrivacyTracking"], False)
            types = said["NSPrivacyCollectedDataTypes"]
            self.assertEqual(bool(types), collects, file)
            for one in types:
                self.assertIs(one["NSPrivacyCollectedDataTypeLinked"], False)
                self.assertIs(one["NSPrivacyCollectedDataTypeTracking"], False)
            if not file.startswith("mac/"):
                reasons = {x["NSPrivacyAccessedAPIType"].removeprefix("NSPrivacyAccessedAPICategory"): x["NSPrivacyAccessedAPITypeReasons"] for x in said["NSPrivacyAccessedAPITypes"]}
                self.assertEqual(reasons, {"UserDefaults": ["CA92.1", "1C8F.1"], "FileTimestamp": ["C617.1"]})

    def test_the_server_stays_apart(self):
        for file in (ROOT / "reports").glob("*.py"):
            self.assertNotRegex(file.read_text(), r"(?m)^\s*(from|import) +(tally|hub|collect)\b", file.name)
        unit = (ROOT / "reports/tally-reports.service").read_text()
        for line in ("DynamicUser=yes", "ProtectSystem=strict", "ProtectHome=yes", "NoNewPrivileges=yes", "MemoryMax=", "StateDirectory=tally-reports", "IPAddressDeny=any"):
            self.assertIn(line, unit)


# The reporter, the part of the app that looks at the numbers, and the line that asks, in a program of their own.
PROGRAM = r"""
import SwiftUI

let asked = CommandLine.arguments
let base = asked[1], list = try! Data(contentsOf: URL(filePath: asked[2])), prices = try! Data(contentsOf: URL(filePath: asked[3]))
let about = ["device": "mac", "lang": "en", "version": "2.9.0", "os": "15"]
let start = Date(timeIntervalSince1970: 1_798_538_400) // 2026-12-29 10:00 UTC
var clock = start
var domains: [String] = []
var out: [String: Any] = [:]

func fresh() -> UserDefaults {
    domains.append(asked[5] + "/defaults-\(UUID().uuidString)") // a path: the file is in the test's own folder
    return UserDefaults(suiteName: domains.last!)!
}
func make(_ name: String?, _ store: UserDefaults, region: String? = "AU", isFresh: Bool = true, installed: Date? = nil, isExample: @escaping () -> Bool = { false }) -> Reports {
    Reports(store: store, address: name.flatMap { URL(string: base + "/" + $0) }, region: region, list: list, prices: prices, about: about,
            fresh: isFresh, installed: installed, now: { clock }, isExample: isExample)
}
func later(_ days: Double) { clock += days * 86_400 }
func pause(_ seconds: Double) async { try? await Task.sleep(for: .seconds(seconds)) }
/// What it starts by itself has been done.
func settle(_ r: Reports) async { await pause(0.03); await r.flush() }
/// How many the server has had from this one.
func got(_ name: String) async -> Int {
    let (data, _) = try! await URLSession(configuration: .ephemeral).data(from: URL(string: base + "/count/" + name)!)
    return Int(String(decoding: data, as: UTF8.self))!
}
func today(_ r: Reports) -> [String: Any] { r.preview.last.flatMap { try? JSONSerialization.jsonObject(with: Data($0.utf8)) as? [String: Any] } ?? [:] }
/// What would have been opened. Every view here is shown with this in place of the system: a test opens nothing.
var opened: [String] = []
/// A view in a window that is nowhere to be seen, and a finger for it.
func show(_ view: some View, height: Double) async -> NSWindow {
    let window = NSWindow(contentRect: NSRect(x: -20_000, y: -20_000, width: 440, height: height), styleMask: [.borderless], backing: .buffered, defer: false)
    let shown = view.environment(\.openURL, OpenURLAction { opened.append($0.absoluteString); return .handled })
    window.contentView = NSHostingView(rootView: shown.environment(\.isOnShow, true).frame(width: 440, height: height))
    window.orderFrontRegardless()
    await pause(0.5)
    return window
}
/// What got as far as the system. Its way of opening is replaced in this program, before anything is shown: nothing is
/// opened on the Mac the tests run on, whatever the app hands it, and what arrives here fails the test.
var reached: [String] = []
do {
    let one: @convention(block) (AnyObject, NSURL) -> Bool = { _, url in reached.append(url.absoluteString ?? ""); return true }
    let two: @convention(block) (AnyObject, NSURL, AnyObject, AnyObject?) -> Void = { _, url, _, _ in reached.append(url.absoluteString ?? "") }
    for (name, block) in [("openURL:", one as Any), ("openURL:configuration:completionHandler:", two as Any)] {
        method_setImplementation(class_getInstanceMethod(NSWorkspace.self, NSSelectorFromString(name))!, imp_implementationWithBlock(block))
    }
}
/// Hands an address to the system as a view does by itself.
struct Probe: View {
    @Environment(\.openURL) private var openURL
    var body: some View { Color.clear.onAppear { openURL(URL(string: "https://nowhere.invalid/tally-probe")!) } }
}
if asked[4] == "guide" { // the first minutes as the app has them: its own reporter, told by its bundle where to send
    NSApplication.shared.setActivationPolicy(.prohibited)
    let desk = Desk(), guide = Guide(desk: desk, used: false, isPhone: true)
    let window = await show(GuideView(guide: guide).environment(desk), height: 700)
    var said: [String: Any] = ["first": guide.step.rawValue]
    if guide.step == .hello { for _ in 0..<250 where !guide.isReadable { await pause(0.02) } } // no press counts before the words under the button are there
    switch asked[5] {
    case "look": await pause(3) // longer than anything ever waited
    case "skip": guide.finish(.skipped)
    case "connect": // the button, and then two addresses that do not work
        guide.start()
        said["refused"] = [await guide.connect("http://example.com/my-private-page"), await guide.connect("https://127.0.0.1:1/my-private-page")].filter { !$0.isEmpty }.count
    default: break
    }
    await settle(Reports.shared)
    (said["told"], said["step"]) = (Reports.shared.isTold, guide.step.rawValue)
    window.orderOut(nil)
    print(String(decoding: try JSONSerialization.data(withJSONObject: said), as: UTF8.self))
    exit(0)
}
let known = (try! JSONSerialization.jsonObject(with: prices) as! [String: Any])["models"] as! [String: Any]
let model = known.keys.sorted()[0], other = known.keys.sorted()[1]

do { // on by itself, and nothing at all before a button of the first screen
    let r = make("default", fresh())
    out["default"] = [r.isAble, r.isOn, r.isTold, r.isNoticing]
    r.step(.firstScreen)
    r.problem(.serverExit)
    r.opened()
    r.saw(models: [model])
    await settle(r)
    later(1)
    r.opened()
    await settle(r)
    out["beforeButton"] = [await got("default"), r.preview.count]
    clock = start
    r.agree()
    r.step(.startTapped)
    r.step(.firstScreen)
    r.step(.startTapped)
    await settle(r)
}
do { // the switch is no yes where there is a line to say yes to
    let r = make("toggled", fresh())
    r.isOn = false
    r.isOn = true
    out["toggled"] = [r.isOn, r.isTold, r.isNoticing]
    r.problem(.serverExit)
    await settle(r)
}
do { // off by itself in the EU, nothing is noted while it is off, and there the switch is the yes
    let r = make("eu", fresh(), region: "DE")
    r.step(.firstScreen)
    r.problem(.serverExit)
    r.opened()
    r.agree()
    later(1)
    r.opened()
    await settle(r)
    out["eu"] = [r.isOn, r.preview.count, r.isNoticing] as [Any]
    r.isOn = true
    out["euOn"] = [r.isOn, r.isTold]
    r.problem(.serverExit)
    await settle(r)
    out["unknownRegion"] = make("nowhere", fresh(), region: nil).isOn
    clock = start
}
do { // turned off: nothing more, and what was not sent is gone, with what was done once
    let store = fresh(), r = make("fail-off", store)
    r.agree()
    r.step(.folderOK)
    r.problem(.readerError)
    await settle(r)
    r.opened()
    out["offBefore"] = r.preview.count
    r.isOn = false
    out["offAfter"] = [r.preview.count] + ["queue", "today", "steps", "problems"].map { store.object(forKey: "report." + $0) == nil ? 0 : 1 }
    r.problem(.serverExit)
    later(1)
    await settle(r)
    let again = make("fail-off", store)
    out["staysOff"] = again.isOn
    let asArgument = fresh()
    asArgument.set("NO", forKey: "report.on")
    out["argument"] = make("argument", asArgument).isOn
    clock = start
}
do { // turned off while one is on its way: the next one stays here
    let store = fresh(), r = make("slow-off", store)
    r.agree()
    r.problem(.serverExit)
    r.problem(.folderLost)
    await pause(0.5)
    r.isOn = false
    await pause(2.5)
    out["offWhileSending"] = [await got("slow-off"), r.preview.count, store.object(forKey: "report.queue") == nil ? 0 : 1, store.object(forKey: "report.failed") == nil ? 0 : 1, r.isSending ? 1 : 0]
}
do { // an answer that comes late counts only if nothing has changed: not the switch, not the day, not the source
    var found: [Int] = []
    for (i, change) in ["nothing", "switch", "day", "source"].enumerated() {
        clock = start
        let r = make("late", fresh())
        r.agree()
        var isStill = true
        let count = Task { await r.count(toolsAt: URL(string: base + "/slow\(i)/")!) { isStill } }
        await pause(0.3)
        switch change {
        case "switch": r.isOn = false; r.isOn = true
        case "day": later(1); r.opened()
        case "source": isStill = false
        default: break
        }
        await count.value
        found.append(today(r)["tool_count"] == nil ? 0 : 1)
        let moment = r.moment
        r.isOn = false
        r.isOn = true
        r.note(since: moment) { $0.widgets = ["usage"] }
        found.append(today(r)["widgets"] == nil ? 0 : 1)
    }
    out["late"] = found
    clock = start
}
do { // without an address nothing is even noted
    let store = fresh(), r = make(nil, store)
    r.step(.firstScreen)
    r.agree()
    r.opened()
    r.problem(.serverExit)
    later(1)
    await settle(r)
    out["noAddress"] = [r.isAble, r.isNoticing, r.preview.count, store.object(forKey: "report.queue") == nil] as [Any]
    out["otherSchemes"] = ["http://example.com/report", "file:///tmp/x", "report"].map { address in
        Reports(store: fresh(), address: URL(string: address), region: "AU", list: list, prices: prices, about: about, fresh: true, installed: nil, now: { clock }, isExample: { false }).isAble
    }
    clock = start
}
do { // while the example numbers are shown, only that they were looked at
    var isExample = false
    let r = make("example", fresh(), isExample: { isExample })
    r.agree()
    isExample = true
    for step in [Reports.Step.example, .panelOpened, .hubChosen, .firstNumbers] { r.step(step) }
    r.opened()
    r.saw(models: [model])
    r.problem(.pageLoad)
    later(1)
    r.opened()
    await settle(r)
    clock = start
}
do { // a day, sent the next day it is used
    let r = make("day", fresh(), installed: start - 10 * 86_400)
    r.agree()
    for _ in 1...3 { r.opened() }
    r.saw(page: "cache")
    r.saw(page: "/Users/me/secret")
    r.saw(span: "7d")
    r.saw(models: [model, "Acme Secret Finetune", "/Users/me/model"])
    r.note { $0.tools = 4; $0.source = "this_mac"; $0.theme = "custom"; $0.shade = "dark"; $0.refresh = "usual"; $0.start = 2.5
        $0.menubar = ["icon", "cost"]; $0.loginItem = true; $0.widgets = ["usage", "usage", "intruder"] }
    await settle(r)
    later(1)
    r.opened()
    await settle(r)
    later(1)
    r.opened()
    await settle(r)
    clock = start
}
/// An overview with one model, and two machines.
func overview(_ model: String) -> Overview {
    let sum: [String: Any] = ["cost": 1, "tokens": 10, "unpriced": 0, "calls": 1, "input": 4, "cache_read": 3, "cache_write": 2, "output": 1]
    let one = sum.merging(["id": model, "label": "A", "provider": "openai", "providers": ["OpenAI"], "agents": [String](), "priced": true, "reported_cost": false, "sessions": 1]) { $1 }
    let machines = ["laptop", "desktop"].map { id in sum.merging(["id": id, "label": id]) { $1 } }
    let all: [String: Any] = ["generated_at": 1, "unit": "hour", "totals": sum, "buckets": [Any](), "by_agent": [Any](), "by_model": [one], "by_device": machines]
    return try! JSONDecoder().decode(Overview.self, from: JSONSerialization.data(withJSONObject: all))
}
do { // another page's numbers are not counted, only that one was used; what this Mac's own say stays
    let r = make("hub", fresh())
    r.agree()
    let desk = Desk()
    r.saw(overview(other), of: desk, source: "other_page")
    let hubOnly = today(r)
    r.saw(overview(model), of: desk, source: "this_mac")
    r.saw(overview(other), of: desk, source: "other_page")
    r.saw(overview(model), of: desk, source: "this_mac")
    let both = today(r)
    out["hub"] = [hubOnly["source"] as? String ?? "", hubOnly["models"] == nil && hubOnly["unknown_models"] == nil && hubOnly["machines"] == nil ? "nothing" : "something",
                  both["source"] as? String ?? "", (both["models"] as? [String] ?? []).joined(separator: ","), both["unknown_models"] as? String ?? ""]
}
do { // the same by the way the app looks at its pages: nothing is even asked of the other page
    let r = make("hub-watch", fresh())
    r.agree()
    let desk = Desk()
    desk.page = URL(string: base + "/hub/")!
    r.watch(desk) { "other_page" }
    await desk.need(desk.overview(), as: Overview.self)
    await pause(1)
    let said = today(r)
    out["hubWatch"] = [await got("hub/api/tools"), said["source"] as? String ?? "", ["models", "unknown_models", "tool_count", "machines", "refresh"].filter { said[$0] != nil }.joined(separator: ",")] as [Any]
}
do { // steps once in a life, a kind of trouble once a day, and no steps of one who had the app before
    let r = make("once", fresh())
    r.agree()
    r.step(.folderOK)
    r.problem(.serverExit)
    r.problem(.serverExit)
    r.problem(.folderLost)
    later(1)
    r.step(.folderOK)
    r.problem(.serverExit)
    await settle(r)
    let old = make("old", fresh(), isFresh: false)
    out["notice"] = [old.isNoticing, old.isTold]
    old.step(.firstNumbers)
    old.opened()
    old.problem(.hubOld)
    await settle(old)
    out["noticeBeforeYes"] = [old.preview.count, await got("old")]
    old.agree()
    out["noticeAfterYes"] = [old.isNoticing, old.isTold]
    old.problem(.hubOld)
    await settle(old)
    let store = fresh()
    make("never", store, isFresh: false).agree()
    out["noticeAgain"] = make("never", store, isFresh: false).isNoticing
    clock = start
}
func click(_ point: NSPoint, in window: NSWindow) async {
    for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
        window.sendEvent(NSEvent.mouseEvent(with: type, location: point, modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil, eventNumber: 0, clickCount: 1, pressure: 1)!)
        await pause(0.01)
    }
    await pause(0.02)
}
/// Presses all over the words until a link of theirs opens something over the window.
func pressLink(in window: NSWindow, upTo right: Double) async -> Bool {
    for y in stride(from: 16.0, to: window.frame.height - 10, by: 8) {
        for x in stride(from: 12.0, to: right, by: 12) {
            await click(NSPoint(x: x, y: y), in: window)
            if let popover = window.childWindows?.first {
                await pause(0.3)
                popover.close()
                await pause(0.5)
                return true
            }
        }
    }
    return false
}
NSApplication.shared.setActivationPolicy(.prohibited)
do { // the system's own action ends up in the stand-in: without this an empty list at the end would say nothing
    let window = NSWindow(contentRect: NSRect(x: -20_000, y: -20_000, width: 100, height: 100), styleMask: [.borderless], backing: .buffered, defer: false)
    window.contentView = NSHostingView(rootView: Probe())
    window.orderFrontRegardless()
    await pause(0.5)
    (out["probe"], reached) = (reached, [])
    window.orderOut(nil)
}
do { // the line itself, on show for longer than anything ever waited, then its link, then its button
    let r = make("line", fresh(), isFresh: false)
    let window = await show(ReportNotice(reports: r), height: 80)
    r.problem(.serverExit)
    r.opened()
    await pause(4)
    await settle(r)
    out["lineWaits"] = [r.isTold ? 1 : 0, r.isNoticing ? 1 : 0, await got("line")]
    let isOpened = await pressLink(in: window, upTo: 340)
    await settle(r)
    out["lineLink"] = [isOpened ? 1 : 0, r.isTold ? 1 : 0, await got("line")]
    out["lineOpened"] = opened
    for x in stride(from: 434.0, to: 220, by: -8) where !r.isTold { await click(NSPoint(x: x, y: 40), in: window) } // the button is at the end
    await settle(r)
    r.problem(.folderLost)
    await settle(r)
    out["linePressed"] = [r.isTold ? 1 : 0, r.isNoticing ? 1 : 0, await got("line")]
    window.orderOut(nil)
}
do { // the line of the first screen: its link opens the settings' part there and then, and is no yes
    let r = make("first", fresh())
    let window = await show(ConsentLine(reports: r), height: 60)
    r.step(.firstScreen)
    opened = []
    let isOpened = await pressLink(in: window, upTo: 430)
    await settle(r)
    out["firstLink"] = [isOpened ? 1 : 0, r.isTold ? 1 : 0, await got("first")]
    out["firstOpened"] = Array(Set(opened))
    window.orderOut(nil)
}
do { // every step of every scale, read off what would be sent
    var seen: [String: Set<String>] = [:]
    for (days, n, seconds) in [(0.0, 0, 0.5), (1, 1, 2), (3, 2, 5), (10, 3, 30), (45, 6, 90), (100, 21, 0.1)] {
        let r = make("scales", fresh(), installed: clock - days * 86_400)
        r.agree()
        r.note { ($0.opens, $0.tools, $0.unknown, $0.start) = (n, n, n, seconds) }
        let day = today(r)
        for field in ["age", "opens", "unknown_models", "tool_count", "start"] { if let value = day[field] as? String { seen[field, default: []].insert(value) } }
    }
    out["scales"] = seen.mapValues { $0.sorted() }
}
do { // a server that fails is left alone until the next day, and what is a week old is neither sent nor shown
    let r = make("fail-500", fresh())
    r.agree()
    r.problem(.serverExit)
    await settle(r)
    r.problem(.folderLost)
    await settle(r)
    out["keptAfterFailure"] = r.preview.count
    later(1)
    await settle(r)
    later(8)
    out["oldIsNotShown"] = r.preview.count
    await settle(r)
    out["droppedAfterAWeek"] = r.preview.count
    let refused = make("fail-400", fresh())
    refused.agree()
    refused.problem(.serverExit)
    await settle(refused)
    out["refused"] = refused.preview.count
    clock = start
}
do { // a server that does not answer, or answers without end, holds nothing up
    for name in ["hang", "drip", "endless"] {
        let r = make(name, fresh())
        r.agree()
        let from = Date.now
        r.problem(.serverExit)
        out["callTook"] = Date.now.timeIntervalSince(from)
        await settle(r)
        for _ in 0..<150 where r.isSending { await pause(0.1) }
        out[name + "Took"] = Date.now.timeIntervalSince(from)
        out[name + "Left"] = r.preview.count
    }
}
do { // numbers as a real server has them, from a database full of things that must stay here
    let r = make("real", fresh())
    r.agree()
    let desk = Desk()
    desk.page = URL(string: asked[4])!
    var query = desk.overview(lists: true)
    query.items["range"] = "all" // picking it in Desk would be kept on this Mac
    await desk.need(query, as: Overview.self)
    let data: Overview = desk.kept(query)!
    r.saw(data, of: desk, source: "this_mac")
    await r.count(toolsAt: desk.page!)
    later(1)
    r.opened()
    await settle(r)
}
for domain in domains { UserDefaults().removePersistentDomain(forName: domain) }
out["reached"] = reached
print(String(decoding: try JSONSerialization.data(withJSONObject: out), as: UTF8.self))
"""


class Stub(BaseHTTPRequestHandler):
    """Where the program under test sends: everything is written down, and the path says how it is answered."""

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        name = self.path.strip("/")
        self.server.got.append((name, dict(self.headers), body))
        try:
            if name == "hang":
                time.sleep(12)
            if name == "slow-off":
                time.sleep(2)
            if name == "drip":  # never silent for long, and never at the end of its answer's head
                for letter in b"HTTP/1.1 204 No Content\r\nX-Slow: ................":
                    self.wfile.write(bytes([letter]))
                    self.wfile.flush()
                    time.sleep(0.5)
                return
            self.send_response({"fail-500": 500, "fail-off": 500, "fail-400": 400, "endless": 200}.get(name, 204))
            self.send_header("Set-Cookie", "who=me")
            self.end_headers()
            if name == "endless":
                for _ in range(2000):
                    self.wfile.write(b"x" * 100)
                    self.wfile.flush()
                    time.sleep(0.01)
        except OSError:
            pass  # the app has hung up

    def do_GET(self):
        path = self.path.partition("?")[0].strip("/")
        if path.startswith("count/"):
            return self.say(sum(name == path[6:] for name, _, _ in self.server.got))
        self.server.got.append((path, {}, b""))  # so that it can be seen whether it was asked at all
        if path.startswith("slow") and path.endswith("api/tools"):
            time.sleep(1)
            return self.say({"read": [{"used": True}]})
        if path == "hub/api/tools":
            return self.say({"read": [{"used": True}] * 3})
        if path == "hub/api/config":
            return self.say({"timezone": "UTC", "offset": "+00:00", "zones": [], "all_zones": [], "refresh": {"seconds": 60, "usual": 600, "least": 30, "most": 3600, "page": 60, "bar": 60}})
        if path == "hub/api/overview":
            one = {"cost": 1, "tokens": 10, "unpriced": 0, "calls": 1, "input": 4, "cache_read": 3, "cache_write": 2, "output": 1}
            model = sorted(json.loads((ROOT / "prices.json").read_text())["models"])[1]
            return self.say({"generated_at": 1, "unit": "hour", "totals": one, "buckets": [], "by_agent": [], "by_device": [{**one, "id": "laptop", "label": "L"}],
                             "by_model": [{**one, "id": model, "label": "A", "provider": "openai", "providers": ["OpenAI"], "agents": [], "priced": True, "reported_cost": False, "sessions": 1}]})
        self.say({})

    def say(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


SECRETS = ("Secret title of a session", "secretproject", "/Users/somebody", "acme-secret-finetune", "Acme Secret Finetune", "secret")


@unittest.skipUnless(shutil.which("xcrun"), "needs Xcode")
class AppReportTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        # Before anything is clicked: such a link would open in the browser of whoever runs this.
        if past_the_recorder():
            raise AssertionError("a link goes to the system past the test: %s" % past_the_recorder())
        sys.path.insert(0, str(ROOT))
        from tally import demo, http_server

        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        folder = Path(cls.folder.name)
        db = folder / "tally.db"
        demo.populate_demo_db(str(db))
        with contextlib.closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE sessions SET title='Secret title of a session', project='/Users/somebody/secretproject'")
            conn.execute("UPDATE events SET model='acme-secret-finetune', raw_model='Acme Secret Finetune' WHERE rowid % 7 = 0")
        cls.tally = http_server.make_server(port=0, db_path=str(db), allow_ingest=False)
        cls.stub = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        cls.stub.got, cls.stub.daemon_threads = [], True
        for server in (cls.tally, cls.stub):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            cls.addClassCleanup(server.server_close)
            cls.addClassCleanup(server.shutdown)
        say = own_name(cls.addClassCleanup)
        # The whole of the Mac app but its way in: the line that asks is pressed as it is, and the shell has to compile with it.
        app = [p for part in ("mac", "app", "shared") for p in sorted((ROOT / part).glob("*.swift")) if p.name != "main.swift"]
        (folder / "main.swift").write_text(PROGRAM)
        made = subprocess.run(["xcrun", "swiftc", "-swift-version", "6", "-default-isolation", "MainActor", folder / "main.swift", *app, "-o", folder / say], capture_output=True, text=True)
        if made.returncode:
            raise AssertionError(made.stderr)
        ran = subprocess.run([*NOTHING_OPENS, folder / say, "http://127.0.0.1:%d" % cls.stub.server_port, LIST, ROOT / "prices.json", "http://127.0.0.1:%d/" % cls.tally.server_port, folder],
                             capture_output=True, text=True, timeout=150)
        if ran.returncode:
            raise AssertionError(ran.stdout + ran.stderr)
        cls.said = json.loads(ran.stdout)
        cls.guided = {
            "continue": cls.guide(folder, say, "guide", "en_AU", ["look", "look", "connect", "look"]),
            "skip": cls.guide(folder, say, "guide-skip", "en_AU", ["skip"]),
            "eu": cls.guide(folder, say, "guide-eu", "de_DE", ["connect", "look"]),
        }

    @classmethod
    def guide(cls, folder, program, run, region, launches):
        """The program as a packaged app with preferences of its own, opened so many times. What each time saw, and how much the server had by then."""
        name = own_name(cls.addClassCleanup)
        contents = folder / (run + ".app") / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "Resources").mkdir()
        shutil.copy(folder / program, contents / "MacOS" / name)
        for file in (LIST, ROOT / "prices.json"):
            shutil.copy(file, contents / "Resources")
        address = "http://127.0.0.1:%d/%s" % (cls.stub.server_port, run)
        (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": name, "CFBundleExecutable": name, "CFBundleShortVersionString": "2.9.0", "TallyReport": address}))
        (folder / run / "Library/Preferences").mkdir(parents=True)  # a home of its own: none of this Mac's Tally is in it
        seen = []
        for launch in launches:
            ran = subprocess.run([*NOTHING_OPENS, contents / "MacOS" / name, address, LIST, ROOT / "prices.json", "guide", launch, "-AppleLocale", region, "-AppleLanguages", "(en)"],
                                 capture_output=True, text=True, timeout=60, env={**os.environ, "CFFIXED_USER_HOME": str(folder / run)})
            if ran.returncode:
                raise AssertionError(ran.stdout + ran.stderr)
            seen.append({**json.loads(ran.stdout), "had": sum(where == run for where, _, body in cls.stub.got if body)})
        return seen

    def posts(self):
        return [(where, headers, body) for where, headers, body in self.stub.got if body]

    def sent(self, name):
        return [json.loads(body) for where, _, body in self.posts() if where == name]

    def what(self, name):
        return [x.get("step") or x.get("kind") or x["event"] for x in self.sent(name)]

    def test_on_by_itself_and_the_server_has_nothing_before_the_button(self):
        self.assertEqual(self.said["default"], [True, True, False, True])
        self.assertEqual(self.said["beforeButton"], [0, 1])  # the first screen waits here
        self.assertEqual(sorted(self.what("default")), ["first_screen", "start_tapped"])

    def test_the_switch_is_no_yes_where_there_is_a_line_to_say_it_to(self):
        self.assertEqual(self.said["toggled"], [True, False, True])
        self.assertEqual(self.what("toggled"), [])

    def test_every_step_of_every_scale_is_on_the_list(self):
        day = json.loads(LIST.read_text())["events"]["day"]
        for field in ("age", "opens", "unknown_models", "tool_count", "start"):
            self.assertEqual(self.said["scales"].get(field), sorted(day[field]), field)

    def test_off_by_itself_in_the_eu(self):
        self.assertEqual(self.said["eu"], [False, 0, False])
        self.assertEqual(self.said["euOn"], [True, True])
        self.assertEqual(self.what("eu"), ["server_exit"])  # nothing of the time before
        self.assertFalse(self.said["unknownRegion"])

    def test_turned_off_sends_nothing_and_keeps_nothing(self):
        self.assertEqual(self.said["offBefore"], 3)
        self.assertEqual(self.said["offAfter"], [0, 0, 0, 0, 0])
        self.assertEqual(self.what("fail-off"), ["folder_ok"])  # the one try before
        self.assertFalse(self.said["staysOff"])
        self.assertFalse(self.said["argument"])

    def test_turned_off_while_one_is_on_its_way(self):
        self.assertEqual(self.said["offWhileSending"], [1, 0, 0, 0, 0])

    def test_a_late_answer_counts_only_if_nothing_has_changed(self):
        # tools, then widgets after the switch was turned: for nothing, the switch, the day, the source
        self.assertEqual(self.said["late"], [1, 0, 0, 0, 0, 0, 0, 0])

    def test_without_an_address_there_is_nothing(self):
        self.assertEqual(self.said["noAddress"], [False, False, 0, True])
        self.assertEqual(self.said["otherSchemes"], [False, False, False])

    def test_of_the_example_numbers_only_that_they_were_looked_at(self):
        self.assertEqual(self.what("example"), ["example"])

    def test_a_day_is_sent_the_next_day_and_holds_only_what_is_listed(self):
        model = sorted(json.loads((ROOT / "prices.json").read_text())["models"])[0]
        first, second = self.sent("day")
        self.assertEqual(first, {**ALWAYS, "event": "day", "day": "2026-12-29", "new_week": True, "new_month": True, "age": "7-29", "opens": "2-5",
                                 "pages": ["cache"], "spans": ["7d"], "models": [model], "unknown_models": "1-3", "tool_count": "3-5", "source": "this_mac",
                                 "theme": "custom", "shade": "dark", "refresh": "usual", "start": "1-3s", "menubar": ["icon", "cost"],
                                 "login_item": True, "widgets": ["usage"]})
        self.assertEqual((second["new_week"], second["new_month"], second["opens"]), (False, False, "1"))
        self.assertEqual(date.fromisoformat(second["day"]) - date.fromisoformat(first["day"]), timedelta(days=1))

    def test_of_another_page_only_that_one_was_used(self):
        model = sorted(json.loads((ROOT / "prices.json").read_text())["models"])[0]
        self.assertEqual(self.said["hub"], ["other_page", "nothing", "other_page", model, "0"])
        self.assertEqual(self.said["hubWatch"], [0, "other_page", ""])

    def test_once(self):
        self.assertEqual(sorted(self.what("once")), sorted(["folder_ok", "server_exit", "folder_lost", "server_exit"]))

    def test_one_who_had_the_app_before_says_yes_first(self):
        self.assertEqual(self.said["notice"], [True, False])
        self.assertEqual(self.said["noticeBeforeYes"], [0, 0])
        self.assertEqual(self.said["noticeAfterYes"], [False, True])
        self.assertFalse(self.said["noticeAgain"])
        self.assertEqual(self.what("old"), ["hub_old"])

    def test_the_line_waits_for_its_button(self):
        self.assertEqual(self.said["lineWaits"], [0, 1, 0])  # not told, still there, nothing on the server
        self.assertEqual(self.said["linePressed"], [1, 0, 1])

    def test_the_links_of_the_two_lines_open_right_there_and_are_no_yes(self):
        self.assertEqual(self.said["lineLink"], [1, 0, 0])
        self.assertEqual(self.said["firstLink"], [1, 0, 0])

    def test_nothing_gets_as_far_as_the_system(self):
        self.assertEqual(self.said["probe"], ["https://nowhere.invalid/tally-probe"])  # the stand-in is where its action comes to
        self.assertEqual(self.said["reached"], [])

    def test_the_policy_link_asks_for_the_policy_and_is_no_yes(self):
        # On the way to the other link it is pressed: it asks for that page and nothing else, and agrees to nothing.
        self.assertEqual(self.said["firstOpened"], ["https://github.com/JasonHMY/tally/blob/main/docs/privacy.md"])
        self.assertEqual(self.said["firstLink"][1:], [0, 0])
        self.assertEqual(self.said["lineOpened"], [])  # that line has no such link

    def test_a_server_that_fails_is_not_pestered(self):
        self.assertEqual(self.what("fail-500"), ["server_exit", "server_exit"])  # once a day
        self.assertEqual(self.said["keptAfterFailure"], 2)
        self.assertEqual(self.said["oldIsNotShown"], 0)
        self.assertEqual(self.said["droppedAfterAWeek"], 0)
        self.assertEqual((self.what("fail-400"), self.said["refused"]), (["server_exit"], 0))

    def test_a_server_that_hangs_holds_nothing_up(self):
        self.assertLess(self.said["callTook"], 0.1)
        self.assertLess(self.said["hangTook"], 8)
        self.assertLess(self.said["dripTook"], 10.5)  # a limit on the whole of it, not only on silence
        self.assertEqual(self.said["dripLeft"], 1)  # nothing was answered: it waits for tomorrow
        self.assertLess(self.said["endlessTook"], 3)  # the answer's body is not waited for
        self.assertEqual(self.said["endlessLeft"], 0)

    def test_the_first_minutes_send_nothing_until_a_button_also_after_opening_again(self):
        first, again, connect, later = self.guided["continue"]
        self.assertEqual([(x["first"], x["told"], x["had"]) for x in (first, again)], [("hello", False, 0)] * 2)
        self.assertEqual((connect["told"], connect["had"], later["had"]), (True, 4, 4))
        self.assertEqual(later["first"], "connect")  # it goes on where it was, and each step is said once

    def test_an_address_that_does_not_work_is_said_by_the_name_of_the_step_alone(self):
        connect = self.guided["continue"][2]
        self.assertEqual((connect["refused"], connect["step"]), (2, "connect"))
        self.assertEqual(sorted(self.what("guide")), ["address_fail", "address_shown", "first_screen", "start_tapped"])
        for body in (body.decode() for where, _, body in self.posts() if where == "guide"):
            self.assertEqual(sorted(json.loads(body)), ["day", "device", "event", "lang", "os", "step", "v", "version"])
            self.assertNotRegex(body, "private|example\\.com|127\\.0\\.0\\.1")

    def test_skip_is_a_button_of_the_first_screen_too(self):
        self.assertEqual([x["told"] for x in self.guided["skip"]], [True])
        self.assertEqual(sorted(self.what("guide-skip")), ["first_screen", "skipped"])

    def test_the_first_minutes_in_the_eu_send_nothing(self):
        self.assertEqual([(x["told"], x["had"]) for x in self.guided["eu"]], [(False, 0)] * 2)

    def test_nothing_of_the_logs_is_in_what_is_sent(self):
        everything = b"\n".join(body for _, _, body in self.posts()).decode()
        for secret in SECRETS:
            self.assertNotIn(secret, everything)
        day = next(x for x in self.sent("real") if x["event"] == "day")
        listed = set(json.loads((ROOT / "prices.json").read_text())["models"])
        self.assertTrue(day["models"])
        self.assertLessEqual(set(day["models"]), listed)
        self.assertNotEqual(day["unknown_models"], "0")
        self.assertRegex(day["tool_count"], r"^[1-9]|^3-5$|^6\+$")

    def test_what_is_sent_is_what_the_server_takes(self):
        reports = load("server")
        taken = reports.Lists(LIST, ROOT / "prices.json")
        for _, _, body in self.posts():
            day = date.fromisoformat(json.loads(body)["day"])
            self.assertIsNotNone(taken.check(body, day), body)

    def test_nothing_about_the_device_rides_along(self):
        for _, headers, body in self.posts():
            headers = {k.lower(): v for k, v in headers.items()}
            self.assertEqual(headers["user-agent"], "Tally")
            self.assertEqual(headers["accept-language"], "en")
            self.assertNotIn("cookie", headers)
            self.assertLess(len(body), 4096)


if __name__ == "__main__":
    unittest.main()
