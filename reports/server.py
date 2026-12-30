#!/usr/bin/env python3
"""Takes in the usage data of the apps (docs/privacy.md). It only takes: one address to POST to, nothing to read.

A report is taken as a whole or not at all: every field and every value has to be on the list (report-list.json,
the same the apps send by; the models are those of prices.json). It is not kept: as it arrives, each value in it is
added to a count of its day, kind of report, kind of device and version of the app, and that is all that is written.
No log is written and no address of a sender is looked at.

    python3 server.py --db /var/lib/tally-reports/reports.db
"""

import argparse
import contextlib
import json
import re
import socket
import socketserver
import sqlite3
import sys
import threading
import time
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAX_BODY = 4096
PER_MINUTE = 120  # from everybody together
PER_DAY = 20_000
MAX_BYTES = 200 * 1024 * 1024  # of the database: so that nobody can fill the disk
AT_ONCE = 8
DEADLINE = 4  # seconds for a whole request, however slowly it is fed: less than an app waits (app/Reports.swift)
LATE_DAYS = 8  # an app keeps what it could not send for a week


def _once(pairs):
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a key twice")
    return found


class Lists:
    """What may be said."""

    def __init__(self, listed=None, prices=None):
        self.list = json.loads(Path(listed or HERE / "report-list.json").read_text())
        prices = prices or next(p for p in (HERE / "prices.json", HERE.parent / "prices.json") if p.exists())
        self.models = frozenset(json.loads(Path(prices).read_text())["models"])
        self.versions = frozenset(self.list["versions"])

    def fits(self, spec, value):
        if spec == "bool":
            return type(value) is bool
        if isinstance(spec, list):
            return type(value) is str and value in spec
        allowed = self.models if spec["some"] == "prices" else spec["some"]
        return type(value) is list and all(type(x) is str and x in allowed for x in value) and len(set(value)) == len(value)

    def check(self, body, today):
        """The report, or None when anything at all is wrong with it."""
        if len(body) > MAX_BODY:
            return None
        try:
            said = json.loads(body.decode("utf-8"), object_pairs_hook=_once)
            if type(said) is not dict or type(said.get("v")) is not int or said["v"] != self.list["v"]:
                return None
            fields = self.list["events"][said["event"]]
            always = self.list["always"]
            if not {"v", "event", "day", *always, *self.list["formats"]} <= set(said):
                return None
            if said["event"] != "day" and set(fields) - set(said):
                return None
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", said["day"], re.ASCII):
                return None
            if not -1 <= (today - date.fromisoformat(said["day"])).days <= LATE_DAYS:
                return None
            for key, value in said.items():
                if key in ("v", "event", "day"):
                    continue
                if key in self.list["formats"]:
                    if type(value) is not str or not re.fullmatch(self.list["formats"][key], value, re.ASCII):
                        return None
                elif not self.fits(always[key] if key in always else fields[key], value):
                    return None
        except (ValueError, KeyError, TypeError, RecursionError):
            return None
        return said


def _open(db, wait=5):
    conn = sqlite3.connect(str(db), timeout=wait)
    conn.execute("PRAGMA max_page_count=%d" % (MAX_BYTES // conn.execute("PRAGMA page_size").fetchone()[0]))
    conn.execute("CREATE TABLE IF NOT EXISTS taken (day TEXT PRIMARY KEY, n INTEGER NOT NULL)")  # how many today
    conn.execute("CREATE TABLE IF NOT EXISTS counts (day TEXT, event TEXT, device TEXT, version TEXT, field TEXT, value TEXT, "
                 "n INTEGER NOT NULL, PRIMARY KEY (day, event, device, version, field, value))")
    return conn


def trim(conn):
    """Nearly full: the oldest days go, so that it never stops taking reports for good."""
    pages = lambda name: conn.execute("PRAGMA " + name).fetchone()[0]
    while (pages("page_count") - pages("freelist_count")) * pages("page_size") > MAX_BYTES * 0.8:
        if not conn.execute("DELETE FROM counts WHERE day=(SELECT min(day) FROM counts) AND day<(SELECT max(day) FROM counts)").rowcount:
            return  # one day alone: it is refused where it no longer fits


def add(conn, said, versions):
    """Count what a report says. The empty field is the number of reports. A version that was never released is "other":
    whoever makes one up gets no row of their own."""
    key = (said["day"], said["event"], said["device"], said["version"] if said["version"] in versions else "other")
    values = [("", "")]
    for field, value in said.items():
        if field not in ("v", "event", "day", "device", "version"):
            values += [(field, str(one).lower() if type(one) is bool else one) for one in (value if type(value) is list else [value])]
    conn.executemany("INSERT INTO counts VALUES (?,?,?,?,?,?,1) ON CONFLICT (day, event, device, version, field, value) DO UPDATE SET n=n+1",
                     [(*key, *x) for x in values])


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, db, lists, today, deadline):
        self.db, self.lists, self.today, self.deadline = db, lists, today, deadline
        self.minute, self.taken = 0, 0
        self.lock, self.free = threading.Lock(), threading.BoundedSemaphore(AT_ONCE)
        with contextlib.closing(_open(db)):
            pass
        super().__init__(address, Handler)

    def server_bind(self):
        # Not HTTPServer's: between bind and listen it looks up the name of this machine, which nothing here uses. On some
        # Macs that takes half a minute, and until then the port is taken and answers nobody.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def may_take(self):
        with self.lock:
            minute = int(time.monotonic() // 60)
            if minute != self.minute:
                self.minute, self.taken = minute, 0
            self.taken += 1
            return self.taken <= PER_MINUTE

    def keep(self, said, end):
        """Whether it was counted: not beyond what a day takes, nor what no longer fits, nor what is not written by `end`.
        Whoever sent that one has given up by then and sends it again, and it would be counted twice."""
        left = lambda: max(0, end - time.monotonic())
        if not self.lock.acquire(timeout=left()):
            return False
        try:
            today = self.today().isoformat()
            try:
                with contextlib.closing(_open(self.db, left())) as conn, conn:
                    # Whoever else reads or writes is waited for here, so that the last step waits for nobody: a wait can end
                    # long after its time (SQLite counts the pauses it meant to make), and what is written then stays.
                    conn.execute("BEGIN EXCLUSIVE")
                    conn.execute("DELETE FROM taken WHERE day<>?", (today,))
                    conn.execute("INSERT INTO taken VALUES (?, 1) ON CONFLICT (day) DO UPDATE SET n=n+1", (today,))
                    if conn.execute("SELECT n FROM taken").fetchone()[0] > PER_DAY:
                        return False
                    trim(conn)
                    add(conn, said, self.lists.versions)
                    if not left():
                        raise sqlite3.OperationalError("too late")
            except sqlite3.OperationalError as error:  # "database or disk is full", "database is locked"
                print("tally-reports: %s" % error, file=sys.stderr, flush=True)
                return False
        finally:
            self.lock.release()
        return True

    def process_request(self, request, client_address):
        if not self.free.acquire(blocking=False):
            return self.shutdown_request(request)
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.free.release()

    def handle_error(self, request, client_address):  # the usual one writes down where it came from
        if not isinstance(sys.exc_info()[1], OSError):  # one who hung up, or was hung up on, is nothing to note
            print("tally-reports: %s" % type(sys.exc_info()[1]).__name__, file=sys.stderr, flush=True)


class Handler(BaseHTTPRequestHandler):
    timeout = 5  # of silence

    def setup(self):
        super().setup()
        self.until = time.monotonic() + self.server.deadline * 0.9  # to be written by then: the answer needs a moment too
        # And of all of it, the headers too: one who sends a byte now and then is never silent for long.
        self.end = threading.Timer(self.server.deadline, self.cut)
        self.end.daemon = True
        self.end.start()

    def cut(self):
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_RDWR)

    def finish(self):
        self.end.cancel()
        super().finish()

    def do_POST(self):
        if self.path != "/report":
            return self.answer(404)
        length = self.headers.get("Content-Length", "")
        if not length.isascii() or not length.isdigit() or len(length) > 9:
            return self.answer(411)
        length = int(length)
        may = self.server.may_take()
        body = self.rfile.read(min(length, 65536))  # also what is refused: hung up on, it would not hear why
        if not may:
            return self.answer(429)
        if length > MAX_BODY:
            return self.answer(413)
        said = self.server.lists.check(body, self.server.today()) if len(body) == length else None
        if said is None:
            return self.answer(400)
        self.answer(204 if self.server.keep(said, self.until) else 429)

    def answer(self, status):
        self.send_response_only(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.answer(code)

    def log_message(self, *_):
        pass


def make_server(port, db, listed=None, prices=None, today=lambda: datetime.now(timezone.utc).date(), host="127.0.0.1", deadline=DEADLINE):
    return Server((host, port), db, Lists(listed, prices), today, deadline)


def main():
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--db", required=True)
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args()
    make_server(args.port, args.db).serve_forever()


if __name__ == "__main__":
    main()
