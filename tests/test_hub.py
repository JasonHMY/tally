"""Receiver integration tests with isolated data and real Unix sockets."""

import datetime as dt
import gzip
import http.client
import io
import itertools
import json
import os
import random
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import parse_qs

from tally import config, db


class TestSetup(unittest.TestCase):
    def read(self, found):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hub.json"
            path.write_text(found if isinstance(found, str) else json.dumps(found), encoding="utf-8")
            return config.read_hub(path)

    def test_what_is_left_out_has_a_default(self):
        hub = self.read({"devices": [{"id": "a", "label": "A"}, {"id": "b"}], "own": "b"})
        self.assertEqual([(d["label"], d["label_en"], d["stale_hours"]) for d in hub["devices"]], [("A", "A", 24), ("b", "b", 24)])
        self.assertEqual(hub["timezone"], config.HUB["timezone"])
        self.assertEqual(self.read({"origin": "https://h.example"})["own"], "server")

    def test_a_mistake_stops_the_program(self):
        one = [{"id": "a"}]
        for wrong in ("{", "[]", {"devices": None, "own": "a"}, {"devices": [{"label": "A"}], "own": "a"}, {"devices": one},
                      {"devices": one * 2, "own": "a"}, {"devices": [*one, {"id": "account"}], "own": "a"},
                      {"devices": [{"id": "A b"}], "own": "A b"}, {"devices": one, "own": ["a"]}, {"daily": []}, {"origin": None}):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(SystemExit, "^Mistake in hub.json: "):
                self.read(wrong)


class TestHistory(unittest.TestCase):
    def test_adds_calls_without_replacing_existing_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.db"
            with closing(sqlite3.connect(path)) as conn:
                conn.executescript(db.SCHEMA.replace("    calls INTEGER NOT NULL DEFAULT 1,\n", ""))
                conn.execute("PRAGMA user_version=10")
                conn.execute(db.INSERT_SQL.split(" ON CONFLICT")[0], event())
                conn.commit()
            db.init_db(path, keep=True)
            with closing(db.open_db(path)) as conn:
                self.assertEqual(tuple(conn.execute("SELECT id, calls FROM events").fetchone()), ("e1", 1))
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 10)

    def test_keep_refuses_unversioned_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.db"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("CREATE TABLE events (id TEXT)")
                conn.execute("INSERT INTO events VALUES ('original')")
                conn.commit()
            with self.assertRaises(RuntimeError):
                db.init_db(path, keep=True)
            with closing(sqlite3.connect(path)) as conn:
                self.assertEqual(conn.execute("SELECT id FROM events").fetchone(), ("original",))


if os.name == "posix":
    from tally import collect, hub

OWNER = "test-owner@example.invalid"
HOST = "tally.example.invalid:8443"
PUSH = {"X-Tally-Push": "1", "Content-Encoding": "gzip", "Content-Type": "application/json"}
PAGE = {"Origin": "https://" + HOST, "Content-Type": "application/json; charset=utf-8"}


def event(key="e1", source="codex", tokens=42):
    return [key, source, "s1", "Codex", "openai", "gpt-6.2-sol", "", "", "turn",
            1735689600000, tokens, 7, 4, 1, 5, None, 1200, 100]


def batch(*events, device="laptop", sessions=()):
    return {"v": 1, "device": device, "events": events, "sessions": sessions}


def packed(body):
    return gzip.compress(json.dumps(body).encode())


def request(path, target="/api/health", method="GET", headers=None, body=None, logins=(OWNER,)):
    with closing(http.client.HTTPConnection("localhost", timeout=5)) as client:
        client.sock = socket.socket(socket.AF_UNIX)
        client.sock.settimeout(5)
        client.sock.connect(str(path))
        client.putrequest(method, target, skip_host=True, skip_accept_encoding=True)
        client.putheader("Host", HOST)
        for login in logins:
            client.putheader("Tailscale-User-Login", login)
        for key, value in (headers or {}).items():
            client.putheader(key, value)
        if body is not None and "Content-Length" not in (headers or {}):
            client.putheader("Content-Length", str(len(body)))
        try:
            client.endheaders(body)
        except BrokenPipeError:
            # The server may already have rejected the headers before the body was sent.
            pass
        with client.getresponse() as response:
            return response.status, response.headers, response.read()


@unittest.skipUnless(os.name == "posix", "Unix socket required")
class HubCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sock = self.root / "hub.sock"
        self.inbox = self.root / "out"
        self.exports = self.root / "exports"
        env = mock.patch.dict(os.environ, TALLY_SOCKET=str(self.sock), TALLY_DATA_DIR=tmp.name,
                              TALLY_IMPORT_DIR=str(self.inbox), TALLY_OWNER_LOGIN=OWNER,
                              TALLY_ORIGIN=PAGE["Origin"], TALLY_EXPORT_DIR=str(self.exports))
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(config.set_data_dir, config.DATA)
        self.server = hub.make_server()
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def fetch(self, target, *args, **kwargs):
        status, headers, body = request(self.sock, target, *args, **kwargs)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
        if headers["Content-Encoding"] == "gzip":
            body = gzip.decompress(body)
        return status, json.loads(body)

    def push(self, data, **headers):
        return self.fetch("/api/push", "POST", {**PUSH, **headers}, packed(data))

    def rows(self, sql):
        with closing(db.open_db()) as conn:
            return [tuple(row) for row in conn.execute(sql)]

    def test_known_tools(self):
        self.assertEqual([x for x in self.fetch("/api/tools")[1]["read"] if x["used"]], [])
        self.assertEqual(self.push(batch())[0], 200)
        status, tools = self.fetch("/api/tools")
        sources = {row[0] for row in self.rows("SELECT DISTINCT source FROM events")}
        self.assertEqual((status, {x["id"] for x in tools["read"] if x["used"]}), (200, sources))
        self.assertFalse({x["id"] for x in tools["read"]} & set(config.HUB["daily"]))  # names of the owner's own


class TestHub(HubCase):
    def test_limits(self):
        now, week = time.time_ns() // 10**6, 7 * 86_400_000
        window = {"scope": "", "minutes": 10080, "used": 57.2, "resets": now + week // 2}
        plan = {"provider": "anthropic", "name": "Claude", "plan": "Max", "at": now - 1000, "windows": [window]}
        shown = lambda: self.fetch("/api/overview?range=all")[1]["limits"]
        self.assertEqual(shown(), [])
        self.assertEqual(self.push({**batch(), "limits": [plan]}), (200, {"ok": True, "events": 0, "sessions": 0}))
        self.assertEqual(shown(), [plan])
        later = {**plan, "plan": "", "at": now, "windows": [{**window, "used": 58}]}
        self.assertEqual(self.push({**batch(device="desktop"), "limits": [later]})[0], 200)
        self.assertEqual(shown(), [{**later, "plan": "Max"}])
        glance = self.fetch("/api/glance")[1]
        self.assertEqual((glance["limits"], len(glance["days"])), (shown(), hub.analytics.GLANCE_DAYS))
        for wrong in (None, {}, [plan] * 41, [[]], [{**plan, "email": "x"}], [{**plan, "plan": 5}],
                      [{**plan, "at": now + 10**9}], [{**plan, "windows": []}], [{**plan, "windows": [window] * 13}],
                      *([{**plan, "windows": [{**window, **bad}]}] for bad in (
                          {"used": 101}, {"used": True}, {"used": "5"}, {"used": None}, {"minutes": 0}, {"resets": 5}, {"more": 1}, {"scope": None}))):
            with self.subTest(wrong=wrong):
                self.assertEqual(self.push({**batch(event("bad")), "limits": wrong})[0], 400)
        self.assertEqual(self.push(batch(event()))[0], 200)  # without them, what is known stays
        self.assertEqual(shown(), [{**later, "plan": "Max"}])
        self.assertEqual(self.push({**batch(device="desktop"), "limits": []})[0], 200)
        self.assertEqual(shown(), [plan])
        # Words that no plan, tool or model is called by are not shown, and do not stop the rest.
        odd = [{**plan, "plan": "Alice", "windows": [window, {**window, "scope": "a@example.invalid"}]}, {**plan, "name": "Alice"}, {**plan, "windows": [{**window, "scope": "\ud800"}]}]
        self.assertEqual(self.push({**batch(), "limits": odd})[0], 200)
        self.assertEqual(shown(), [{**plan, "plan": ""}])
        self.assertEqual(self.rows("SELECT id FROM events"), [("e1",)])

    def test_identity_and_health(self):
        health = {"ok": True, "version": config.VERSION}
        self.assertEqual(self.fetch("/healthz", logins=()), (200, health))
        self.assertEqual(self.fetch("/api/health"), (200, health))
        for logins in ((), ("other",), (OWNER, OWNER), ("other", OWNER)):
            for target, method in (("/", "GET"), ("/api/health", "GET"), ("/api/push", "POST"),
                                   ("/healthz", "POST"), ("/api/config", "DELETE")):
                self.assertEqual(self.fetch(target, method, logins=logins)[0], 403)
        self.assertEqual(stat.S_IMODE(self.sock.stat().st_mode), 0o660)
        self.assertEqual(self.fetch("/api/config")[1]["timezone"], "Australia/Brisbane")
        with mock.patch.dict(os.environ, TALLY_OWNER_LOGIN=""):
            with self.assertRaises(ValueError):
                hub.make_server()

    def test_a_page_asking_for_everything_at_once_is_not_turned_away(self):
        with mock.patch.dict(os.environ, TALLY_SOCKET=str(self.root / "busy.sock")):
            busy = hub.make_server()  # does not answer yet
        self.addCleanup(busy.server_close)
        for _ in range(100):
            client = socket.socket(socket.AF_UNIX)
            self.addCleanup(client.close)
            client.setblocking(False)  # as Tailscale does: a full queue is an error, not a wait
            client.connect(str(self.root / "busy.sock"))

    def test_static_policy_and_compression(self):
        for path in ("/", "/js/main.js", "/css/app.css"):
            plain = request(self.sock, path, headers={"Accept-Encoding": "gzip;q=0, *;q=1"})
            status, headers, data = request(self.sock, path, headers={"Accept-Encoding": "br, gzip"})
            self.assertEqual(status, 200)
            packed = len(plain[2]) > 2048  # smaller is not worth it
            self.assertEqual(headers["Content-Encoding"], "gzip" if packed else None)
            self.assertEqual(gzip.decompress(data) if packed else data, plain[2])
            if path == "/":
                self.assertIn("script-src 'self';", headers["Content-Security-Policy"])
                self.assertIn("style-src 'self' 'unsafe-inline'", headers["Content-Security-Policy"])

    def test_manifest_icons_and_small_json(self):
        for path, mime in (("/manifest.webmanifest", "application/manifest+json"),
                           ("/icon-512.png", "image/png"), ("/healthz", "application/json")):
            status, headers, _ = request(self.sock, path, headers={"Accept-Encoding": "gzip"})
            self.assertEqual(status, 200)
            self.assertEqual(headers.get_content_type(), mime)
            self.assertIsNone(headers["Content-Encoding"])

    def test_sync_state_expires_even_without_a_push(self):
        self.push(batch())
        seen = self.rows("SELECT seen FROM devices")[0][0] / 1000
        expiry = seen + 48 * 3600
        with mock.patch.object(hub.time, "time", return_value=expiry - 10), \
                mock.patch.object(hub.time, "monotonic", return_value=90):
            self.assertEqual(self.fetch("/api/overview")[1]["by_device"][0]["state"], "ok")
        with mock.patch.object(hub.time, "time", return_value=expiry + 60), \
                mock.patch.object(hub.time, "monotonic", return_value=160):
            self.assertEqual(self.fetch("/api/overview")[1]["by_device"][0]["state"], "stale")

    def test_browser_settings(self):
        for target, data in (("/api/config", {"timezone": "UTC"}),
                             ("/api/prices", {"model": "example", "input": 1, "output": 2})):
            body = json.dumps(data).encode()
            for headers in ({"Content-Type": "application/json"}, {**PAGE, "Origin": "null"},
                            {**PAGE, "Origin": "https://other:8443"}, {**PAGE, "Origin": "https://tally.example.invalid"},
                            {**PAGE, "Sec-Fetch-Site": "cross-site"}, {**PAGE, "Sec-Fetch-Site": "none"}):
                self.assertEqual(self.fetch(target, "POST", headers, body)[0], 403)
            self.assertEqual(self.fetch(target, "POST", {**PAGE, "Content-Type": "text/plain"}, body)[0], 415)
            self.assertEqual(self.fetch(target, "POST", {**PAGE, "Sec-Fetch-Site": "same-origin"}, body)[0], 200)
        self.assertEqual(self.fetch("/api/config")[1]["timezone"], "UTC")
        self.assertEqual((config.price_for("example") or {}).get("input"), 1)
        self.assertFalse(config.USER_CONFIG_PATH.exists())
        self.assertFalse(config.USER_PRICES_PATH.exists())
        config.set_data_dir(self.root)
        hub.init_storage()
        self.assertEqual(config.zone_id(), "UTC")
        self.assertEqual((config.price_for("example") or {}).get("input"), 1)
        with mock.patch.object(self.server, "origin", "https://fixed.invalid"):
            self.assertEqual(self.fetch("/api/config", "POST", PAGE, b'{"timezone":"UTC"}')[0], 403)

    def test_push_headers_and_limits(self):
        body = packed(batch())
        for key in ("Origin", "Sec-Fetch-Site"):
            self.assertEqual(self.push(batch(), **{key: ""})[0], 403)
        for key, status in (("X-Tally-Push", 403), ("Content-Type", 415), ("Content-Encoding", 415)):
            headers = {k: v for k, v in PUSH.items() if k != key}
            self.assertEqual(self.fetch("/api/push", "POST", headers, body)[0], status)
            self.assertEqual(self.push(batch(), **{key: "wrong"})[0], status)
        self.assertEqual(self.fetch("/api/push", "POST", PUSH)[0], 411)
        for length, status in (("-1", 400), ("4194305", 413)):
            self.assertEqual(self.fetch("/api/push", "POST", {**PUSH, "Content-Length": length})[0], status)
        bomb = gzip.compress(b" " * (32 * 1024 * 1024 + 1), compresslevel=1)
        self.assertEqual(self.fetch("/api/push", "POST", PUSH, bomb)[0], 413)
        for data in (b"invalid", body[:-1], body + b"trailing"):
            self.assertEqual(self.fetch("/api/push", "POST", PUSH, data)[0], 400)
        self.assertEqual(self.rows("SELECT * FROM devices"), [])

    def test_retries_and_account_totals(self):
        sessions = [["codex", "s1", "Title", "/project"]]
        data = batch(event(), event("e2", "cursor"), event("e3", "grokbot"), sessions=sessions)
        for _ in range(2):
            self.assertEqual(self.push(data), (200, {"ok": True, "events": 3, "sessions": 1}))
        self.assertEqual(self.push(batch(event(tokens=99), device="desktop"))[0], 200)
        self.assertEqual(self.rows("SELECT id, device, input, dirty FROM events ORDER BY id"),
                         [("e1", "desktop", 99, 0), ("e2", "account", 42, 0), ("e3", "account", 42, 0)])
        self.assertEqual(self.rows("SELECT title, dirty FROM sessions"), [("Title", 0)])
        self.assertEqual(self.fetch("/api/session?source=codex&id=s1")[1]["label"], "Title")
        self.assertEqual(self.push(batch())[1], {"ok": True, "events": 0, "sessions": 0})
        self.assertEqual(self.rows("SELECT count(*) FROM devices WHERE seen>0"), [(2,)])

    def test_a_call_that_one_machine_takes_back_counts_for_another_that_has_it(self):
        """The laptop has 5 fresh tokens of a call and the desktop all 10, in another hour. 16 more are in every `event`."""
        other = event("a", tokens=10)
        other[9] += 5 * 3_600_000
        gone = event("a")
        gone[10:] = [0, 0, 0, 0, 0, None, None, None]
        part = event("a", tokens=5)
        everywhere = lambda: (self.rows("SELECT device, input, calls FROM events"),
                              self.rows("SELECT device, i, n FROM hourly"), self.fetch("/api/overview?range=all")[1]["totals"]["tokens"])
        for device, row, owner, tokens in (
                ("laptop", part, "laptop", 5), ("desktop", other, "desktop", 10), ("laptop", gone, "desktop", 10),
                ("desktop", other, "desktop", 10), ("laptop", part, "desktop", 10), ("desktop", gone, "laptop", 5)):
            self.assertEqual(self.push(batch(row, device=device))[1]["events"], 1)
            self.assertEqual(everywhere(), ([(owner, tokens, 1)], [(owner, tokens, 1)], tokens + 16))
        self.push(batch(gone))
        self.assertEqual(everywhere(), ([("laptop", 0, 0)], [], 0))  # nobody has it any more
        self.push(batch(other, device="desktop"))  # and one that only now sends it
        self.assertEqual(everywhere(), ([("desktop", 10, 1)], [("desktop", 10, 1)], 26))

    def test_of_a_whole_account_the_fullest_copy_counts(self):
        """The desktop's cache is older: it says 5 of a call, the laptop's says 10. One call of each source, 16 more in every
        `event`. The hub from before did not keep who said it."""
        gone = [0, 0, 0, 0, 0, None, None, None]
        say = lambda device, tokens: self.push(batch(*(
            event(s, s, tokens)[:10] + (event(s, s, tokens)[10:] if tokens else gone) for s in config.ACCOUNT_SOURCES), device=device))
        for order in (("laptop", 10), ("desktop", 5)), (("desktop", 5), ("laptop", 10)):
            say("laptop", 10)
            with closing(db.open_db()) as conn, conn:
                conn.execute("DELETE FROM held")
            for (device, tokens), each in zip((*order, ("laptop", 3), ("laptop", 12), ("laptop", 0), ("desktop", 0)), (10, 10, 5, 12, 5, 0)):
                say(device, tokens)
                calls = int(each > 0)
                self.assertEqual(self.rows("SELECT device, input, calls FROM events"), [("account", each, calls)] * 2, (order, device, tokens))
                self.assertEqual(self.rows("SELECT device, i, n FROM hourly"), [("account", each, 1)] * 2 * calls)
        say("laptop", 10)
        with closing(db.open_db()) as conn, conn:
            conn.execute("DELETE FROM held")
        say("desktop", 0)  # it has them under other ids now
        self.assertEqual(self.rows("SELECT SUM(calls) FROM events"), [(0,)])
        self.assertEqual(self.rows("SELECT * FROM held"), [])

    def test_a_corrected_time_does_not_move_a_call_to_another_machine(self):
        """Both have the call. A new version finds that it was two hours earlier: the laptop, whose it is, says so last."""
        for source, shown in (("claude", "laptop"), ("cursor", "account")):
            late, early = event(source, source), event(source, source)
            late[9] += 9 * 3_600_000
            early[9] += 7 * 3_600_000
            for device, row, hour in (("laptop", late, 9), ("desktop", late, 9), ("desktop", early, 9 if source == "claude" else 7),
                                      ("laptop", early, 7), ("desktop", early, 7)):
                self.push(batch(row, device=device))
                self.assertEqual(self.rows("SELECT device, (time - 1735689600000) / 3600000, calls FROM events WHERE id='%s'" % source), [(shown, hour, 1)])
                self.assertEqual(self.rows("SELECT device, (time - 1735689600000) / 3600000, n FROM hourly WHERE source='%s'" % source), [(shown, hour, 1)])
        # The desktop says more: now it is its call, also when the laptop says as much.
        more = event("claude", "claude", 43)
        self.push(batch(more, device="desktop"))
        self.push(batch(more))
        self.assertEqual(self.rows("SELECT device FROM events WHERE id='claude'"), [("desktop",)])

    def test_a_machine_that_took_its_copy_back_is_not_asked_for_it(self):
        gone = event("a")
        gone[10:] = [0, 0, 0, 0, 0, None, None, None]
        for device, row in (("laptop", event("a")), ("desktop", event("a")), ("desktop", gone), ("laptop", gone)):
            self.push(batch(row, device=device))
        self.assertEqual(self.rows("SELECT calls FROM events"), [(0,)])

    def test_the_fullest_of_what_each_machine_says_last_counts(self):
        """Every order of four sendings: either machine, with some tokens or none. A call has 16 more than its number."""
        gone = event("a")
        gone[10:] = [0, 0, 0, 0, 0, None, None, None]
        with closing(db.open_db()) as conn:
            for order in itertools.product((("laptop", 0), ("laptop", 1), ("desktop", 0), ("desktop", 2)), repeat=4):
                conn.execute("SAVEPOINT once")
                said, owner = {}, None
                for step, (device, times) in enumerate(order):
                    row = event("a", tokens=times * (step % 3)) if times else gone
                    row = [*row[:9], row[9] + step % 2 * 3_600_000, *row[10:]]
                    said.pop(device, None)
                    if times:
                        said[device] = (sum(row[10:13]) + row[14], -row[9])
                    owner = max(said, key=lambda x: (said[x][0], x == owner, said[x][1]), default=owner or device)
                    for name in ("added", "changed"):
                        conn.execute("DROP TRIGGER IF EXISTS temp." + name)
                    hub.store_push(conn, {**batch(device=device), "events": [row], "sessions": []})
                    self.assertEqual(tuple(conn.execute("SELECT device, calls FROM events").fetchone()), (owner, int(bool(said))))
                    expected = [(owner, -said[owner][1] // 3_600_000 * 3_600_000, said[owner][0])] if said else []
                    self.assertEqual([tuple(r) for r in conn.execute("SELECT device, time, i+cr+cw+o FROM hourly")], expected)
                    self.assertEqual({r[0] for r in conn.execute("SELECT device FROM held")}, set(said) - {owner})
                conn.execute("ROLLBACK TO once")

    def test_a_late_retry_does_not_undo_a_correction(self):
        """4 tokens are sent, corrected to 9, and then the first request arrives once more."""
        old, new = batch(event(tokens=4)), batch(event(tokens=9))
        tokens = lambda: self.rows("SELECT input FROM events")[0][0]
        far = 10**15  # whatever clock it came from
        for data, sent, status, after, left in (
                (old, 5, 200, 0, 4), (old, 5, 200, 0, 4), (new, 5, 409, 5, 4), (new, 6, 200, 5, 9), (old, 5, 409, 6, 9),
                ({**batch(), "limits": []}, 5, 409, 6, 9), (batch(event(tokens=11)), far, 200, 6, 11), (old, far - 1, 409, far, 11)):
            code, answer = self.push(data, **{"X-Tally-Sent": str(sent)})
            self.assertEqual((code, answer["after"], tokens()), (status, after, left))
        self.assertEqual(self.push(batch(event("e2"), device="desktop"), **{"X-Tally-Sent": "1"})[0], 200)  # each machine by itself
        for wrong in ("", "-1", "x", "1" * 17):
            self.assertEqual(self.push(batch(event(tokens=15)), **{"X-Tally-Sent": wrong})[0], 400)

    def test_a_collector_from_before_the_numbers(self):
        """It is heard, but not over what a numbered request said. The machine is asked for everything when it has numbers again."""
        self.assertEqual([self.push(batch(event(tokens=n)))[0] for n in (4, 5)], [200, 200])
        first = self.push(batch(event(tokens=9)), **{"X-Tally-Sent": "1"})[1]
        self.assertEqual(self.push(batch(event(tokens=30), event("new", tokens=3)))[1], {"ok": True, "events": 2, "sessions": 0})
        self.assertEqual(self.rows("SELECT id, input FROM events ORDER BY id"), [("e1", 9), ("new", 3)])
        again = self.push(batch(), **{"X-Tally-Sent": "2"})[1]
        self.assertNotEqual(first["copies"], again["copies"])
        self.assertEqual(self.push(batch(), **{"X-Tally-Sent": "3"})[1]["copies"], again["copies"])

    def test_lost_reply(self):
        data = batch(event())
        with mock.patch.object(hub.HubHandler, "send_json", side_effect=BrokenPipeError):
            with self.assertRaises(http.client.RemoteDisconnected):
                self.push(data)
        self.assertEqual(self.rows("SELECT count(*) FROM events"), [(1,)])
        self.assertEqual(self.push(data)[0], 200)
        self.assertEqual(self.rows("SELECT count(*) FROM events"), [(1,)])

    def test_whole_batch_validation(self):
        bad = [batch(event(), event()[:-1]), batch(event(), event() + ["extra"]), batch(event(), None),
               batch(event(), sessions=[["a", "b", "c", "d" * 501]]),
               batch(event(), sessions=[["a", "b", 2, ""]]), batch(event(), sessions=[["a", "b"]]),
               batch(device="server"), batch(device="account"), batch(device="unknown"), {**batch(), "v": True},
               {**batch(), "v": 2}, {**batch(), "extra": "text"}, {**batch(), "events": {}},
               batch(*([event()] * 5001)), batch(sessions=[["a", "b", "", ""]] * 5001)]
        for i, value in ((0, ""), (1, "Bad-id"), (2, 1), (3, ""), (4, "a" * 41), (5, ""), (6, None),
                         (7, "a" * 201), (8, ""), (9, 1234), (9, int(time.time() * 1000) + 90_000_000),
                         (10, True), (11, -1), (12, 10**12 + 1), (13, 5), (14, 2.0), (15, True),
                         (15, float("nan")), (15, float("inf")), (15, -1), (15, 10**6 + 1),
                         (16, 0), (16, 86_400_001), (17, False), (0, "\ud800")):
            row = event("invalid")
            row[i] = value
            bad.append(batch(event(), row))
        for i, data in enumerate(bad):
            with self.subTest(case=i):
                self.assertEqual(self.push(data)[0], 400)
        for table in ("events", "sessions", "devices"):
            self.assertEqual(self.rows("SELECT count(*) FROM " + table), [(0,)])

    def test_server_files(self):
        self.server.import_files()
        self.inbox.mkdir()
        other = self.root / "other"
        other.write_bytes(gzip.compress(json.dumps(event("not-imported")).encode()))
        (self.inbox / "2025-02.jsonl.gz").symlink_to(other)
        os.mkfifo(self.inbox / "2025-03.jsonl.gz")
        heartbeat = self.inbox / "heartbeat"
        heartbeat.touch()
        month = self.inbox / "2025-01.jsonl.gz"
        lines = [json.dumps(event()), "{", "a" * 9000, "[]", json.dumps(event("e2", "cursor"))]
        month.write_bytes(gzip.compress("\n".join(lines).encode()))
        self.server.import_files()
        self.assertEqual(self.rows("SELECT id, device FROM events ORDER BY id"), [("e1", "server"), ("e2", "server")])
        self.assertEqual(self.rows("SELECT id, seen FROM devices"), [("server", heartbeat.stat().st_mtime_ns // 10**6)])
        meta = json.loads(self.rows("SELECT v FROM meta WHERE k LIKE '%2025-01.jsonl.gz'")[0][0])
        self.assertEqual(meta["bad"], 3)
        self.push(batch(event(tokens=41)))
        self.server.import_files()
        self.assertEqual(self.rows("SELECT input, device FROM events WHERE id='e1'"), [(42, "server")])
        month.write_bytes(gzip.compress(json.dumps(event(tokens=90)).encode()))
        self.server.import_files()
        self.assertEqual(self.rows("SELECT input, device FROM events WHERE id='e1'"), [(90, "server")])

    def test_server_files_cannot_change_an_account(self):
        self.push(batch(event("c", "cursor")))
        self.inbox.mkdir()
        (self.inbox / "2025-01.jsonl.gz").write_bytes(gzip.compress(json.dumps(event("c", "cursor", tokens=0)).encode()))
        self.server.import_files()
        self.assertEqual(self.rows("SELECT input, device, calls FROM events"), [(42, "account", 1)])

    def test_cache_and_sources(self):
        overview = "/api/overview?range=all"
        calls = "/api/calls?range=all"
        self.assertEqual(self.fetch(calls)[1]["total"], 0)
        with mock.patch.object(hub.analytics, "build_overview", wraps=hub.analytics.build_overview) as build:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(self.fetch, [overview] * 4))
            self.assertTrue(all(item[1]["by_agent"] == [] for item in results))
            self.assertEqual(build.call_count, 1)
            self.push(batch(event()))
            data = self.fetch(overview)[1]
            self.assertEqual(data["totals"]["input"], 42)
            self.assertEqual([a["source"] for a in data["by_agent"]], ["codex"])
            self.assertEqual(self.fetch(calls)[1]["total"], 1)
            status, headers, body = request(self.sock, overview, headers={"Accept-Encoding": "gzip"})
            self.assertEqual((status, headers["Content-Encoding"]), (200, "gzip"))
            self.assertEqual(json.loads(gzip.decompress(body)), data)
            self.assertEqual(build.call_count, 2)
            self.assertEqual(self.fetch("/api/config", "POST", PAGE, b'{"timezone":"UTC"}')[0], 200)
            self.assertEqual(self.fetch(overview)[1]["timezone"]["id"], "UTC")
            config.USER_SUBSCRIPTIONS_PATH.write_text('{"subscriptions":[]}')
            self.fetch(overview)
            self.assertEqual(build.call_count, 4)

    def test_redacted_error_and_rollback(self):
        title = "sensitive test title"
        error = RuntimeError(OWNER + title + str(self.root))
        data = batch(event(), sessions=[["codex", "s1", title, "/project"]])
        buf = io.StringIO()
        with redirect_stderr(buf), redirect_stdout(buf), mock.patch.object(hub, "mark_seen", side_effect=error):
            status, payload = self.push(data)
        self.assertEqual((status, payload), (500, {"error": "internal error"}))
        self.assertIn("RuntimeError", buf.getvalue())
        for private in (OWNER, title, str(self.root), "Traceback", "/"):
            self.assertNotIn(private, buf.getvalue())
        self.assertEqual(self.rows("SELECT * FROM events"), [])
        self.assertEqual(self.rows("SELECT * FROM sessions"), [])

    def test_isolated_entry_replaces_stale_socket_and_stops(self):
        sock = self.root / "stale.sock"
        with socket.socket(socket.AF_UNIX) as stale:
            stale.bind(str(sock))
        self.inbox.mkdir()
        (self.inbox / "heartbeat").touch()
        entry = Path(__file__).resolve().parents[1] / "hub.py"
        command = [sys.executable, "-I", "-B", str(entry)]
        env = dict(os.environ, TALLY_SOCKET=str(sock), TALLY_DATA_DIR=str(self.root / "isolated"),
                   TALLY_COLLECT_DIR=str(self.inbox), TALLY_IMPORT_DIR=str(self.root / "absent"))
        with subprocess.Popen(command, env=env, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                until = time.monotonic() + 5
                while time.monotonic() < until and proc.poll() is None:
                    try:
                        status, _, body = request(sock, "/api/overview?range=all")
                        if status == 200 and any(d["id"] == "server" and d["last_sync"] for d in json.loads(body)["by_device"]):
                            break
                    except (ConnectionRefusedError, FileNotFoundError):
                        pass
                    time.sleep(0.01)
                else:
                    self.fail("hub did not serve imported heartbeat")
            finally:
                proc.terminate()
                output = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(output, (b"", b""))
        self.assertFalse(sock.exists())

    def test_hourly_matches_raw_events(self):
        rng = random.Random(42)
        now = dt.datetime(2026, 9, 15, 13, 27)
        end = config.zone_ms(now)
        sessions = [[tool, "s%d" % i, "Title", "/project" if i % 2 else ""]
                    for i in range(5) for tool in ("claude", "codex")]
        for device in ("laptop", "desktop"):
            rows = []
            for i in range(600):
                row = event("%s-%d" % (device, i), rng.choice(("claude", "codex")))
                row[2] = "s%d" % (i % 5)
                row[3] = row[1].title()
                row[5] = rng.choice(("claude-opus-4-8", "gpt-6.2-sol"))
                row[6:9] = [row[5], rng.choice(("variant", row[5])), rng.choice(("turn", "compaction"))]
                row[9] = end - rng.randrange(15 * 86_400_000 if i < 150 else 3_600_000)
                row[10:15] = [rng.choice((50, 100_000, 272_000, 650_000)), 12, 5, 2, i % 7]
                row[15:] = [rng.choice((None, 0.00375)), rng.choice((None, 1800)), rng.choice((None, 200))]
                rows.append(row)
            self.assertEqual(self.push(batch(*rows, device=device, sessions=sessions))[0], 200)
        moved = event("laptop-1")
        moved[9] = end - 5 * 86_400_000
        self.assertEqual(self.push(batch(moved))[0], 200)
        queries = ["range=" + r for r in ("7d", "30d", "24h", "today", "all")]
        queries += ["range=custom&from=2026-09-10&to=2026-09-14", "source=claude", "kind=other",
                    "agent=Codex", "model=gpt-6.2-sol", "fingerprint=variant", "project=-",
                    "subscription=" + config.subscription_of("codex")["id"], "session=s2&session_source=claude",
                    "device=desktop", "project=/project&source=claude&kind=turn&device=laptop"]
        with closing(db.open_db()) as conn, mock.patch.object(hub.analytics, "zone_now", return_value=now), \
                mock.patch("time.time", return_value=end / 1000):
            self.assertLess(conn.execute("SELECT count(*) FROM hourly").fetchone()[0], 1200)
            for query in queries:
                with self.subTest(query=query):
                    raw = hub.analytics.build_overview(conn, parse_qs(query))
                    status, actual = self.fetch("/api/overview?" + query)
                    self.assertEqual(status, 200)
                    for name, value in raw.items():
                        self.assertEqual(actual[name], value, name)
                    calls = query + "&limit=5&q=" + ("s1" if "kind" in query else "")
                    raw = hub.analytics.build_calls(conn, parse_qs(calls))
                    with mock.patch.object(hub.analytics, "group_sql", wraps=hub.analytics.group_sql) as asked:
                        self.assertEqual(self.fetch("/api/calls?" + calls), (200, raw))
                    self.assertTrue(asked.call_args.kwargs["hourly"])  # every call of a month is too much to add up each time

    def test_sums_by_hour_in_every_zone_of_whole_hours(self):
        """Also with summer time, and since 1970 in Singapore. Half hours and quarters are added up call by call."""
        at = lambda *utc: int(dt.datetime(2026, *utc, tzinfo=dt.timezone.utc).timestamp() * 1000)
        changes = {"America/New_York": [at(3, 8, 7), at(11, 1, 6)], "Europe/Berlin": [at(3, 29, 1), at(10, 25, 1)],
                   "Australia/Sydney": [at(4, 4, 16), at(10, 3, 16)], "Asia/Singapore": [at(5, 1, 12)],
                   "Asia/Kolkata": [at(5, 1, 12)], "Australia/Lord_Howe": [at(4, 4, 15), at(10, 3, 15, 30)],
                   "America/St_Johns": [at(3, 8, 5, 30), at(11, 1, 4, 30)]}
        rows = [event("%s-%d" % (change, n), tokens=1 + n % 7) for change in sorted({c for found in changes.values() for c in found})
                for n in range(150)]
        for row in rows:
            change, n = (int(part) for part in row[0].split("-"))
            row[9] = change + (n - 75) * 1_700_000
        self.assertEqual(self.push(batch(*rows, sessions=[["codex", "s1", "Title", "/project"]]))[0], 200)

        def answers(hourly, queries):
            found = [hub.analytics.build_overview(conn, query, hourly=hourly) for query in queries]
            found += [hub.analytics.build_calls(conn, query, hourly=hourly) for query in queries]
            found += [hub.analytics.build_names(conn, query, hourly=hourly) for query in queries]
            hub.analytics._glance.clear()
            found.append(hub.analytics.build_glance(conn, hourly=hourly))
            return [{key: value for key, value in answer.items() if key != "generated_at"} for answer in found]

        with closing(db.open_db()) as conn:
            for zone, instants in changes.items():
                fits = zone not in ("Asia/Kolkata", "Australia/Lord_Howe", "America/St_Johns")
                with self.subTest(zone=zone), mock.patch.dict(config.CONFIG, timezone=zone):
                    self.assertTrue(all(hub.analytics.hours_fit(start) is fits for start in (0, instants[0])))
                    for change in instants:
                        after = config.zone_clock_dt(change + 26 * 3_600_000)
                        day = lambda n: [(after.date() + dt.timedelta(days=n)).isoformat()]
                        queries = [{"range": [value]} for value in ("24h", "today", "30d", "all")]
                        queries += [{"range": ["custom"], "from": day(first), "to": day(0)} for first in (-1, -2, -6)]
                        with mock.patch.object(hub.analytics, "zone_now", return_value=after):
                            self.assertEqual(answers(True, queries), answers(False, queries))

    def test_an_answer_that_is_ready_waits_for_no_other(self):
        ready = self.fetch("/api/overview")
        started, resume, build = threading.Event(), threading.Event(), hub.analytics.build_calls

        def slow(*args, **kwargs):
            started.set()
            resume.wait(5)
            return build(*args, **kwargs)

        with mock.patch.object(hub.analytics, "build_calls", slow), ThreadPoolExecutor(max_workers=2) as pool:
            pool.submit(self.fetch, "/api/calls")
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(pool.submit(self.fetch, "/api/overview").result(2), ready)
            finally:
                resume.set()

    def test_only_what_an_answer_shows_throws_it_away(self):
        now = time.time_ns() // 10**6
        window = {"scope": "", "minutes": 10080, "used": 57.0, "resets": now + 86_400_000}
        plans = [{"provider": "anthropic", "name": "Claude", "plan": "Max", "at": now, "windows": [window]}]
        same = {**batch(event(), sessions=[["codex", "s1", "Title", "/p"]]), "limits": plans}
        self.push(same)
        self.inbox.mkdir()
        (self.inbox / "heartbeat").touch()
        asked = ["/api/overview", "/api/glance", "/api/calls", "/api/names"]
        for target in asked:
            self.fetch(target)
        with mock.patch.object(hub.analytics, "build_overview", wraps=hub.analytics.build_overview) as overview, \
                mock.patch.object(hub.analytics, "build_glance", wraps=hub.analytics.build_glance) as glance, \
                mock.patch.object(hub.analytics, "build_calls", wraps=hub.analytics.build_calls) as calls:
            def built(body):
                if body:
                    self.assertEqual(self.push(body, **{"X-Tally-Sent": str(time.time_ns())[:16]})[0], 200)
                for target in asked:
                    self.fetch(target)
                found = (overview.call_count, glance.call_count, calls.call_count)
                for one in (overview, glance, calls):
                    one.reset_mock()
                return found

            self.assertEqual(built(same), (1, 0, 0))  # it says when a machine was last heard of
            self.server.import_files()
            self.assertEqual(built(None), (1, 0, 0))
            self.assertEqual(built({**same, "limits": [{**plans[0], "windows": [{**window, "used": 58.0}]}]}), (1, 1, 1))
            self.assertEqual(built({**same, "sessions": [["codex", "s1", "Another", ""]]}), (1, 1, 1))
            self.assertEqual(built(batch(event(tokens=43))), (1, 1, 1))

    def test_old_days_that_arrive_late_are_on_the_widget_at_once(self):
        old, new = event("old"), event("new")
        new[9] = time.time_ns() // 10**6
        old[9] = new[9] - 10 * 86_400_000
        tokens = lambda: sum(n for day in self.fetch("/api/glance")[1]["days"] for n in day["tokens"].values())
        self.push(batch(new))
        self.assertEqual(tokens(), 58)
        self.push(batch(old, device="desktop"))
        self.assertEqual(tokens(), 116)

    def test_etags(self):
        for target in ("/js/main.js", "/api/overview?range=all", "/api/config"):
            with self.subTest(target=target), mock.patch.object(config, "zone_now", return_value=dt.datetime(2026, 12, 28)):
                _, headers, body = request(self.sock, target, headers={"Accept-Encoding": "gzip"})
                self.assertEqual(headers["Cache-Control"], "private, no-cache")
                status, again, nothing = request(self.sock, target, headers={"Accept-Encoding": "gzip", "If-None-Match": headers["ETag"]})
                self.assertEqual((status, again["ETag"], nothing), (304, headers["ETag"], b""))
                self.assertEqual(request(self.sock, target, headers={"If-None-Match": 'W/"other"'})[0], 200)
        self.assertNotIn(b", ", request(self.sock, "/api/health")[2])
        tag = request(self.sock, "/api/overview?range=all")[1]["ETag"]
        self.push(batch(event()))
        self.assertEqual(request(self.sock, "/api/overview?range=all", headers={"If-None-Match": tag})[0], 200)
        self.assertIsNone(request(self.sock, "/nothing")[1]["ETag"])

    def test_an_origin_as_it_may_be_written(self):
        for written in (PAGE["Origin"] + "/", "HTTPS://Tally.Example.invalid:8443"):
            with mock.patch.dict(os.environ, TALLY_ORIGIN=written, TALLY_SOCKET=str(self.root / "o.sock")):
                other = hub.make_server()
            other.server_close()
            self.assertEqual(other.origin, PAGE["Origin"])

    def test_a_day_of_a_hub_that_is_not_set_to_a_city(self):
        row = dict.fromkeys(hub.DAILY_FIELDS, 1) | {"day": "2026-12-20", "provider": "openai", "model": "gpt-5", "kind": "own"}
        noon = dt.datetime(2026, 12, 20, 12)
        for zone, expected in (("UTC+08:00", noon.replace(tzinfo=dt.timezone(dt.timedelta(hours=8)))), ("system", noon), ("UTC", noon.replace(tzinfo=dt.timezone.utc))):
            with self.subTest(zone=zone), mock.patch.object(hub, "HOME_ZONE", zone):
                self.assertEqual(hub.daily_event("coach", row, time.time_ns() // 10**6)[0][9], int(expected.timestamp() * 1000))

    def test_daily_totals(self):
        self.exports.mkdir()
        day = {"day": "2025-01-02", "provider": "openai", "model": "gpt-6-luna", "kind": "own", "calls": 2,
               "input_tokens": 60, "output_tokens": 90, "cache_read_tokens": 80000, "cache_write_tokens": 100,
               "cost_micros": 123}
        data = {"schema": 1, "source": "coach", "tz": "Australia/Brisbane", "generated_at": "2025-01-02T10:00:00Z",
                "rows": [day, {**day, "calls": True}, {**day, "calls": 0}, {**day, "input_tokens": -1},
                         {**day, "cost_micros": 1.1}, {**day, "day": "2025-02-30"}]}
        file = self.exports / "coach.json"
        file.write_text(json.dumps(data))
        (self.exports / "unknown.json").write_text(json.dumps(data))
        (self.exports / "notes.json").symlink_to(file)
        self.server.import_files()
        self.assertEqual(self.rows("SELECT id, agent, device, kind, session, calls, time, reported_cost FROM events"),
                         [("coach:2025-01-02:openai:gpt-6-luna:own", "Coach", "server", "day", "own", 2,
                           1735783200000, 0.000123)])
        self.assertEqual(json.loads(self.rows("SELECT v FROM meta WHERE k LIKE '%coach.json'")[0][0])["bad"], 5)
        overview = self.fetch("/api/overview?range=all")[1]
        self.assertEqual(overview["totals"]["calls"], 2)
        self.assertEqual([(a["source"], a["calls"]) for a in overview["by_agent"]], [("coach", 2)])
        calls = self.fetch("/api/calls?range=all&sort=context")[1]
        self.assertEqual((calls["total"], calls["totals"]["calls"], calls["rows"][0]["context"]), (1, 2, 40080))
        session = self.fetch("/api/session?source=coach&id=own")[1]
        self.assertEqual(session["totals"]["calls"], 2)
        self.assertEqual(session["turns"][0]["context"], 40080)
        file.write_text(json.dumps({**data, "rows": [{**day, "calls": 5}]}))
        self.server.import_files()
        self.assertEqual(self.fetch("/api/overview?range=all")[1]["totals"]["calls"], 5)
        file.write_text(json.dumps({**data, "rows": []}))
        (self.exports / "notes.json").unlink()
        (self.exports / "notes.json").write_text(json.dumps({**data, "source": "notes", "rows": [day]}))
        self.server.import_files()
        self.assertEqual(self.rows("SELECT agent, calls FROM events ORDER BY source"), [("Coach", 5), ("Notes", 2)])

    def test_a_day_that_is_taken_back_and_one_that_is_still_to_come(self):
        """20 tokens on 12-27, then none: the row says so with zeros. A file without the day says nothing of it."""
        self.exports.mkdir()
        noon = 1798423200  # 2026-12-28 12:00 in Brisbane
        day = dict.fromkeys(hub.DAILY_FIELDS, 0) | {"day": "2026-12-27", "provider": "openai", "model": "gpt-5", "kind": "own"}
        full = {**day, "calls": 2, "input_tokens": 20, "cost_micros": 10}
        file = self.exports / "coach.json"
        with mock.patch.object(hub.time, "time_ns", return_value=noon * 10**9):
            for number, (rows, tokens, bad) in enumerate((
                    ([full], 20, 0), ([], 20, 0), ([day], 0, 0), ([full], 20, 0), ([{**day, "input_tokens": 5}], 20, 1),
                    ([{**full, "day": "2026-12-29"}, {**full, "day": "2026-12-28", "input_tokens": 3}], 23, 1))):
                file.write_text(json.dumps({"schema": 1, "source": "coach", "tz": "Australia/Brisbane", "generated_at": "", "rows": rows}))
                os.utime(file, (number, number))
                self.server.import_files()
                self.assertEqual(self.rows("SELECT SUM(input) FROM events"), [(tokens,)])
                self.assertEqual(json.loads(self.rows("SELECT v FROM meta WHERE k LIKE '%coach.json'")[0][0])["bad"], bad)
        self.assertEqual(self.rows("SELECT time FROM events WHERE input=3"), [(noon * 1000,)])

    def test_an_older_file_does_not_bring_back_what_a_newer_one_took_away(self):
        self.exports.mkdir()
        zero = dict.fromkeys(hub.DAILY_FIELDS, 0) | {"day": "2026-12-01", "provider": "openai", "model": "gpt-5", "kind": "own"}
        full = {**zero, "calls": 2, "input_tokens": 20}
        other = {**full, "day": "2026-12-02", "input_tokens": 7}
        for number, (made, rows, tokens) in enumerate((
                ("2026-12-03T09:00:00+10:00", [full], 20), ("2026-12-03T10:00:00+10:00", [zero], 0),
                ("2026-12-03T09:00:00+10:00", [full, other], 7),  # nothing newer is known of the other day
                ("", [full], 7), ("2026-12-03T00:00:00Z", [{**full, "input_tokens": 1}], 8))):  # the last one is of 10:00 as well
            (self.exports / "coach.json").write_text(json.dumps(
                {"schema": 1, "source": "coach", "tz": "Australia/Brisbane", "generated_at": made, "rows": rows}))
            os.utime(self.exports / "coach.json", (number, number))
            self.server.import_files()
            self.assertEqual(self.rows("SELECT SUM(input) FROM events"), [(tokens,)], number)

    def test_the_first_file_after_an_update_is_not_taken_if_it_may_be_older(self):
        """What is stored came from a file of 10:00, which the version before did not write down."""
        self.exports.mkdir()
        def file(made, tokens, more=()):
            full = dict.fromkeys(hub.DAILY_FIELDS, 0) | {"day": "2026-12-01", "provider": "openai", "model": "gpt-5", "kind": "own"}
            rows = [{**full, "calls": int(tokens > 0), "input_tokens": tokens}, *({**full, "calls": 1, **x} for x in more)]
            (self.exports / "coach.json").write_text(json.dumps(
                {"schema": 1, "source": "coach", "tz": "Australia/Brisbane", "generated_at": made, "rows": rows}))
            self.server.import_files()
            return self.rows("SELECT SUM(input) FROM events")[0][0]

        def update(hour):
            with closing(db.open_db()) as conn, conn:
                conn.execute("DELETE FROM meta WHERE k GLOB 'made:*'")
                conn.execute("UPDATE meta SET v='another' WHERE k='hourly_sql'")
            with mock.patch.object(hub.time, "time_ns", return_value=int(dt.datetime(2026, 12, 3, hour, tzinfo=dt.timezone.utc).timestamp()) * 10**9):
                hub.init_storage()
        day = "2026-12-03T%02d:00:00Z"
        self.assertEqual(file(day % 10, 20), 20)
        update(12)
        self.assertEqual(file(day % 9, 7), 20)
        self.assertEqual(file(day % 9, 7, [{"model": "gpt-6", "input_tokens": 3}]), 23)  # one more model is only added
        self.assertEqual(file(day % 8, 21), 24)
        self.assertEqual(file(day % 13, 6), 9)  # made after the update: newer than all there is
        self.assertEqual(file(day % 14, 0), 3)
        update(15)
        self.assertEqual(file(day % 11, 6), 3)  # what was taken away is not known to be older either
        self.assertEqual(file(day % 16, 20), 23)
        update(18)
        self.server.import_files()  # the file that lies there is read again, and says of when it is
        self.assertEqual(file(day % 15, 30), 23)
        self.assertEqual(file(day % 17, 2), 5)

    def test_file_limits_apply_before_first_chunk_is_saved(self):
        self.inbox.mkdir()
        self.exports.mkdir()
        first = json.dumps(event()).encode() + b"\n"
        month = self.inbox / "2025-01.jsonl.gz"
        month.write_bytes(gzip.compress(first + json.dumps(event("b")).encode()))
        with mock.patch.object(hub, "MONTH_UNPACKED", len(first)), mock.patch.object(hub, "CHUNK_SIZE", 1):
            self.server.import_files()
        self.assertEqual(self.rows("SELECT id FROM events"), [])
        month.write_bytes(gzip.compress(first))
        with mock.patch.object(hub, "MONTH_LIMIT", month.stat().st_size - 1):
            self.server.import_files()
        self.assertEqual(self.rows("SELECT id FROM events"), [])
        (self.exports / "notes.json").write_bytes(b" " * (4 * 1024 * 1024 + 1))
        with mock.patch.object(hub, "daily_rows", side_effect=AssertionError):
            self.server.import_files()
        self.assertEqual(self.rows("SELECT id FROM events"), [("e1",)])

    def test_cache_age_and_capacity(self):
        with mock.patch.object(hub.analytics, "build_calls", wraps=hub.analytics.build_calls) as build:
            with mock.patch.object(hub.time, "monotonic", return_value=20):
                self.fetch("/api/calls")
            with mock.patch.object(hub.time, "monotonic", return_value=320):
                self.fetch("/api/calls")
            self.assertEqual(build.call_count, 2)
            for i in range(25):
                self.fetch("/api/calls?offset=%d" % i)
            self.assertEqual(len(self.server.cache), 24)
            with mock.patch.object(hub, "MB", 64):
                self.fetch("/api/calls?offset=26")
                self.assertLessEqual(sum(len(v[1]) for v in self.server.cache.values()), 32 * 64)

    def test_request_without_headers_gets_nothing(self):
        with closing(socket.socket(socket.AF_UNIX)) as client, mock.patch.object(hub, "log_failure") as log:
            client.settimeout(5)
            client.connect(str(self.server.socket_path))
            client.sendall(b"GET /api/overview\r\n\r\n")
            self.assertEqual(client.recv(100), b"")
            log.assert_not_called()

    def test_whole_day_total_is_never_in_the_future(self):
        row = dict.fromkeys(hub.DAILY_FIELDS, 1) | {"day": "2026-12-28", "provider": "openai", "model": "gpt-5", "kind": "own"}
        noon = 1798423200000  # 12:00 in Brisbane
        for now, expected in ((noon - 13_800_000, noon - 13_800_000), (noon + 1, noon)):
            self.assertEqual(hub.daily_event("coach", row, now)[0][9], expected)

    def test_answer_is_not_kept_past_the_hour(self):
        for seconds, longest in ((3590, 10), (60, 300)):
            self.server.cache.clear()
            with mock.patch.object(hub.time, "time", return_value=1798380000 + seconds):
                self.server.answer("/api/overview", "range=today")
            (until, _), = self.server.cache.values()
            self.assertLessEqual(until - time.monotonic(), longest)

    def test_import_and_push_share_one_history(self):
        self.inbox.mkdir()
        month = self.inbox / "2025-01.jsonl.gz"
        for i, order in enumerate((("laptop", "server"), ("server", "desktop"), ("desktop", "laptop"))):
            key = "order-%d" % i
            for number, device in enumerate(order + order[::-1]):
                row = event(key, tokens=number)
                if device == "server":
                    month.write_bytes(gzip.compress(json.dumps(row).encode()))
                    stamp = 100 + i * 10 + number
                    os.utime(month, (stamp, stamp))
                    self.server.import_files()
                else:
                    self.assertEqual(self.push(batch(row, device=device))[0], 200)
                self.assertEqual(self.rows("SELECT device, input FROM events WHERE id='%s'" % key), [(device, number)])  # the fullest
                self.assertEqual(self.fetch("/api/overview?range=all")[1]["totals"]["calls"], i + 1)

    def test_health_while_import_is_writing(self):
        self.inbox.mkdir()
        (self.inbox / "2025-01.jsonl.gz").write_bytes(gzip.compress(json.dumps(event()).encode()))
        started = threading.Event()
        resume = threading.Event()
        store = hub.store_events

        def paused(*args):
            store(*args)
            started.set()
            if not resume.wait(5):
                raise TimeoutError

        with mock.patch.object(hub, "store_events", paused), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.server.import_files)
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(self.fetch("/healthz", logins=())[0], 200)
                self.assertEqual(self.fetch("/api/overview?range=all")[1]["totals"]["calls"], 0)
            finally:
                resume.set()
            future.result()
            self.assertEqual(self.fetch("/api/overview?range=all")[1]["totals"]["calls"], 1)


@unittest.skipUnless(os.name == "posix", "Unix socket required")
class TestMachinesAndHub(HubCase):
    """The real collector against the real hub, for two machines."""

    def setUp(self):
        super().setUp()
        self.lose = self.requests = 0
        self.dbs = {}
        for device in ("laptop", "desktop"):
            path = self.root / (device + ".db")
            db.init_db(path)
            conn = db.open_db(path)
            self.addCleanup(conn.close)
            db.keep_rows(conn)
            self.dbs[device] = conn
        for patch in (mock.patch.object(collect, "build_opener", return_value=self), mock.patch.object(collect.plans, "look", return_value=([], False)),
                      mock.patch.object(collect.time, "sleep")):
            patch.start()
            self.addCleanup(patch.stop)

    def open(self, asked, timeout):
        self.requests += 1
        status, _, body = request(self.sock, "/api/push", "POST", dict(asked.header_items()), asked.data)
        if self.lose:
            self.lose -= 1
            raise OSError
        if status != 200:
            raise HTTPError(asked.full_url, status, "", {}, io.BytesIO(body))
        answer = io.BytesIO(body)
        answer.status, answer.length = 200, None
        return answer

    def say(self, device, tokens=None, key="a", ms=0):
        """The machine reads a call of so many tokens, or takes it back with 0, and pushes. What the hub counts then."""
        conn, stats = self.dbs[device], collect.Stats()
        with conn:
            if tokens:
                db.insert_events(conn, [db.make_event(key, "tool", "s", "Tool", "openai", "gpt-5", "turn", ms or 1735689600000, tokens, 0, 0, 0)])
            elif tokens == 0:
                conn.execute("DELETE FROM events WHERE id=?", (key,))
        try:
            collect.push(conn, "http://hub.invalid/api/push", device, stats)
        except collect.TransferError as exc:
            return str(exc)
        return self.rows("SELECT COALESCE(SUM(input), 0) FROM events WHERE calls>0")[0][0]

    def older_hub(self, *changes):
        """A hub from before second copies runs for a while: it knows neither `held` nor the numbers, and sums hours its own way."""
        with closing(db.open_db()) as conn, conn:
            for change in ("UPDATE meta SET v='another' WHERE k='hourly_sql'", *changes):
                conn.execute(change)

    def names(self, at=None):
        sql = "SELECT source, id, title, project FROM sessions"
        return {tuple(r[:2]): tuple(r[2:]) for r in (at.execute(sql) if at else self.rows(sql))}

    def old_names(self, conn, mine):
        """As a collector up to 2.4.2 leaves its database, or as such collectors left the hub's."""
        with conn:
            conn.executemany("INSERT INTO sessions (source, id, title, project, dirty) VALUES (?,?,?,?,0)", mine)
            conn.execute("DELETE FROM meta WHERE k='released_names'")

    def test_names_that_may_hold_typed_words_are_gone_after_the_update_and_stay_gone(self):
        mine = [("kimi", "k", "typed words", "/real"), ("copilot", "p", "typed words", ""),
                ("cline", "l", "", "/typed/words"), ("kilo_code", "o", "", "/typed/words"),
                ("codex", "c", "Kept", "/kept"), ("claude", "a", "Kept", "")]
        theirs = [("qwen_code", "q", "typed words", ""), ("roo_code", "r", "", "/typed/words")]
        laptop = self.dbs["laptop"]
        self.old_names(laptop, mine)
        with closing(db.open_db()) as at_hub:
            self.old_names(at_hub, mine + theirs)
        hub.init_storage()
        blank = {("kimi", "k"): ("", "/real"), ("copilot", "p"): ("", ""), ("cline", "l"): ("", ""),
                 ("kilo_code", "o"): ("", ""), ("codex", "c"): ("Kept", "/kept"), ("claude", "a"): ("Kept", ""),
                 ("qwen_code", "q"): ("", ""), ("roo_code", "r"): ("", "")}
        self.assertEqual(self.names(), blank)
        # A machine that has not been updated goes on sending what it holds.
        old = [["kimi", "k", "typed words", "/real"], ["cline", "l", "", "/typed/words"], ["codex", "n", "New", "/n"]]
        self.assertEqual(self.push(batch(device="desktop", sessions=old))[0], 200)
        self.assertEqual(self.names(), {**blank, ("codex", "n"): ("New", "/n")})

        db.init_db(self.root / "laptop.db")  # the first run of the new version
        forgotten = {key: value for key, value in blank.items() if key[0] not in ("qwen_code", "roo_code")}
        self.assertEqual(self.names(laptop), forgotten)
        self.say("laptop")
        with laptop:  # what the readers trust comes back
            db.upsert_sessions(laptop, [("kimi", "k", "Typed by me", ""), ("cline", "l", "", "/from/history")])
        self.say("laptop")
        self.assertEqual(self.names()[("kimi", "k")], ("Typed by me", "/real"))
        self.assertEqual(self.names()[("cline", "l")], ("", "/from/history"))
        db.init_db(self.root / "laptop.db")  # once only
        self.assertEqual(self.names(laptop)[("kimi", "k")], ("Typed by me", "/real"))

    def test_a_name_that_is_taken_back_reaches_the_hub(self):
        laptop = self.dbs["laptop"]
        with laptop:
            db.upsert_sessions(laptop, [("qoder", "q", "From the other tool", "/w"), ("cline", "l", "", "/typed")])
        self.say("laptop")
        with laptop:
            db.take_back(laptop, "title", "source=? AND id=?", ("qoder", "q"))
            db.take_back(laptop, "project", "source=? AND id=?", ("cline", "l"))
            db.upsert_sessions(laptop, [("qoder", "q", "", "/w2")])  # something else of it changes before the push
        self.say("laptop")
        self.assertEqual(self.names(), {("qoder", "q"): ("", "/w2"), ("cline", "l"): ("", "")})
        self.assertEqual([r[0] for r in laptop.execute("SELECT dirty FROM sessions")], [0, 0])

    def test_what_two_machines_sent_before_the_update_is_sent_again(self):
        self.assertEqual([self.say("laptop", 10), self.say("desktop", 10)], [10, 10])
        self.older_hub("DELETE FROM held", "DELETE FROM meta WHERE k GLOB 'sent:*' OR k GLOB 'copies:*'")
        for conn in self.dbs.values():  # as a collector from before leaves its database
            with conn:
                conn.execute("DELETE FROM meta")
        hub.init_storage()
        self.assertEqual([self.say("laptop", 0), self.say("desktop"), self.say("desktop"), self.say("desktop", 0)], [0, 10, 10, 0])

    def test_a_copy_taken_back_while_an_older_hub_ran_does_not_return(self):
        self.assertEqual([self.say("laptop", 5), self.say("desktop", 10), self.say("laptop", 12)], [5, 10, 12])
        self.older_hub()  # and the desktop takes its 10 back there, which that hub forgets
        with self.dbs["desktop"] as conn:
            conn.execute("DELETE FROM events")
            conn.execute("UPDATE events SET dirty=0")
        hub.init_storage()
        self.assertEqual([self.say("laptop", 0), self.say("desktop"), self.say("laptop", 3)], [0, 0, 3])

    def test_everything_again_goes_in_parts_after_what_is_new_and_goes_on_where_it_stopped(self):
        conn = self.dbs["laptop"]
        with mock.patch.object(collect, "BATCH", 2):
            for n in range(6):
                self.say("laptop", 1, "old%d" % n)
            self.older_hub("DELETE FROM events", "DELETE FROM hourly")
            hub.init_storage()
            sent, real = [], self.open

            def opened(asked, timeout):
                sent.append([row[0] for row in json.loads(gzip.decompress(asked.data))["events"]])
                if len(sent) in (3, 4, 5):
                    raise OSError
                return real(asked, timeout)
            with mock.patch.object(self, "open", opened):
                self.assertEqual(self.say("laptop", 1, "new"), "network")
                self.assertEqual(sent, [["new"], ["old0", "old1"]] + [["old2", "old3"]] * 3)
                self.assertEqual(self.say("laptop"), 7)
                self.assertEqual(sent[5:], [[], ["old2", "old3"], ["old4", "old5"], ["new"]])
                del sent[:]
                self.assertEqual((self.say("laptop"), sent), (7, [[]]))
            with mock.patch.object(collect, "AGAIN_SECONDS", 0):  # not longer than the time a run has for it
                self.older_hub()
                hub.init_storage()
                self.requests = 0
                self.say("laptop")
                self.assertEqual(self.requests, 1)
        self.assertEqual(conn.execute("SELECT SUM(dirty) FROM events").fetchone()[0], 0)

    def test_a_new_collector_sends_nothing_twice(self):
        with self.dbs["laptop"] as conn, mock.patch.object(collect, "BATCH", 2):
            db.insert_events(conn, [db.make_event(str(n), "tool", "s", "Tool", "openai", "gpt-5", "turn", 1735689600000, 1, 0, 0, 0) for n in range(4)])
            stats = collect.Stats()
            collect.push(conn, "http://hub.invalid/api/push", "laptop", stats)
        self.assertEqual((stats.events, self.say("laptop")), (4, 4))

    def test_a_backup_put_back_on_either_side_is_made_good_in_the_next_run(self):
        self.say("laptop", 5)
        copy = lambda source, target: source.backup(target)
        with closing(db.open_db()) as hub_db, closing(sqlite3.connect(":memory:")) as old_hub, closing(sqlite3.connect(":memory:")) as old_laptop:
            copy(hub_db, old_hub)
            copy(self.dbs["laptop"], old_laptop)
            self.assertEqual([self.say("laptop", 8), self.say("laptop", 3, "b"), self.say("laptop", 2, "c")], [8, 11, 13])
            copy(old_laptop, self.dbs["laptop"])
            self.assertEqual(self.say("laptop", 9), 14)  # refused once, and at once sent with the next number
            for n in range(3):
                self.say("laptop", 9 + n)
            copy(old_hub, hub_db)
        self.say("laptop")
        self.assertEqual(self.rows("SELECT id, input FROM events"), [("a", 11)])  # b and c are only in the lost database

    def test_a_backup_put_back_is_noticed_even_if_the_first_answer_after_it_is_lost(self):
        self.say("laptop", 10)
        with closing(db.open_db()) as hub_db, closing(sqlite3.connect(":memory:")) as backup:
            hub_db.backup(backup)
            self.assertEqual([self.say("laptop", 20, "b"), self.say("laptop", 30, "c")], [30, 60])
            backup.backup(hub_db)
        self.lose = 3
        self.assertEqual(self.say("laptop"), "network")
        self.assertEqual(self.say("laptop", 7, "d"), 67)
        self.requests = 0
        self.assertEqual((self.say("laptop"), self.requests), (67, 1))

    def test_a_lost_answer(self):
        self.lose = 3
        self.assertEqual(self.say("laptop", 4), "network")
        self.assertEqual((self.requests, self.rows("SELECT input FROM events")), (3, [(4,)]))
        self.assertEqual((self.say("laptop", 9), self.requests), (9, 5))  # the number was taken: the next one is
        self.assertEqual((self.say("laptop"), self.requests), (9, 6))

    def test_a_call_of_a_clock_that_is_ahead_is_sent_when_its_time_has_come(self):
        """The machine's clock is 26 hours fast. The hub takes a call up to a day ahead."""
        now = time.time_ns() // 10**6
        self.assertEqual(self.say("laptop", 7, ms=now + 26 * 3_600_000), 0)
        self.assertEqual(self.say("laptop", 1, "b"), 1)
        self.requests = 0
        self.assertEqual((self.say("laptop"), self.requests), (1, 1))  # not tried again before
        with self.dbs["laptop"] as conn:
            conn.execute("INSERT INTO events (%s, dirty) VALUES (%s, 1)" % (db.EVENT_COLUMNS, ",".join("?" * 18)),
                         db.make_event("bad", "Not a tool", "s", "Tool", "openai", "gpt-5", "turn", now, 1, 0, 0, 0))
        self.assertEqual(self.say("laptop"), 1)
        self.assertEqual([tuple(r) for r in self.dbs["laptop"].execute("SELECT id, dirty FROM events ORDER BY id")], [("a", 3), ("b", 0), ("bad", 2)])
        with mock.patch.object(hub.time, "time_ns", return_value=(now + 3 * 3_600_000) * 10**6):
            self.assertEqual((self.say("laptop"), self.say("laptop")), (1, 8))  # the first answer says that it has come
        self.assertEqual([r[0] for r in self.dbs["laptop"].execute("SELECT dirty FROM events ORDER BY id")], [0, 0, 2])
