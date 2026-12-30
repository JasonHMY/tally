"""HTTP integration tests & real-data reconciliation checks against local agent logs."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path
from unittest import mock

from tally import analytics, config, db, http_server
from tally.http_server import make_server
from tally.ingest import ensure_fresh


class TestHTTPServer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "http_test.db"
        db.init_db(self.db_path)
        conn = db.open_db(self.db_path)
        db.insert_events(conn, [
            db.make_event("e1", "claude", "s1", "Claude Code", "anthropic", "claude-opus-5-5", "turn", 1795500000000, 1000, 9000, 500, 200, cache_write_1h=500),
            db.make_event("e2", "antigravity", "s2", "Antigravity", "google", "gemini-4-neon-xhigh", "compaction", 1795500100000, 2000, 8000, 0, 300),
        ])
        db.upsert_sessions(conn, [
            ("claude", "s1", "Claude Session", "/Users/demo/projects/Tally"),
            ("antigravity", "s2", "AG Session", "/Users/demo/projects/Tally"),
        ])
        conn.commit()
        conn.close()

        self.server = make_server("127.0.0.1", 0, db_path=self.db_path, allow_ingest=False)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_starts_without_asking_for_the_name_of_the_machine(self):
        # HTTPServer asks between bind and listen. On some Macs that takes half a minute, and until then the app's window
        # has no page to show.
        with mock.patch("socket.getfqdn", side_effect=AssertionError("asked for the name")):
            make_server("127.0.0.1", 0, db_path=self.db_path, allow_ingest=False).server_close()

    def _get(self, path, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=headers or {})
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()

    def test_the_page_of_one_machine_knows_no_holidays(self):
        """Only a hub can have them (tests/test_hub.py), also where the setting is in the environment."""
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, TALLY_HOLIDAY=folder):
            Path(folder, "head.html").write_text("<script src=/holiday/holiday.js></script>")
            Path(folder, "holiday.js").write_text("")
            self.assertEqual(self._get("/")[1], (Path(__file__).parent.parent / "web" / "index.html").read_bytes())
            with self.assertRaises(urllib.error.HTTPError) as gone:
                self._get("/holiday/holiday.js")
            self.assertEqual(gone.exception.code, 404)
            gone.exception.close()

    def test_tied_server_ends_with_its_parent(self):
        """The Mac app starts one. When the app is gone, however it went, so is the server."""
        with tempfile.TemporaryDirectory() as home, subprocess.Popen(
            [sys.executable, str(Path(__file__).parent.parent / "server.py"), "--port", "0", "--no-ingest", "--data-dir", home, "--tied"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=dict(os.environ, HOME=home, PYTHONUNBUFFERED="1"),
        ) as server:
            self.assertIn(b"listening on", server.stdout.readline())
            self.assertIsNone(server.poll())
            server.stdin.close()
            server.wait(5)

    @unittest.skipUnless(os.name == "posix", "the Mac app's")
    def test_example_data_is_cleared_away(self):
        for end in (lambda server: server.stdin.close(), lambda server: server.terminate()):
            with tempfile.TemporaryDirectory() as home, subprocess.Popen(
                [sys.executable, str(Path(__file__).parent.parent / "server.py"), "--port", "0", "--tied", "--demo"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=dict(os.environ, HOME=home, TMPDIR=home, PYTHONUNBUFFERED="1"),
            ) as server:
                self.assertTrue(any(b"listening on" in line for line in iter(server.stdout.readline, b"")))
                self.assertTrue(list(Path(home).glob("tally_demo_*")))
                end(server)
                server.wait(5)
                self.assertEqual(list(Path(home).glob("tally_demo_*")), [])

    def test_endpoints_and_dns_rebinding_guard(self):
        st, body = self._get("/api/health")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["version"], config.VERSION)

        st, body = self._get("/api/overview?range=all")
        self.assertEqual(st, 200)
        ov = json.loads(body)
        self.assertEqual(ov["totals"]["calls"], 2)
        self.assertEqual(len(ov["by_session"]), 2)
        self.assertIn("id", ov["timezone"])

        st, body = self._get("/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(body)
        self.assertIn("label_en", cfg)
        self.assertIn("all_zones", cfg)
        self.assertEqual(ov["refresh"], cfg["refresh"])  # a page that stays open hears of another choice with its numbers
        self.assertIn("offset", cfg)
        self.assertTrue(all("label_en" in z for z in cfg["zones"]))

        tools = json.loads(self._get("/api/tools")[1])
        used = [x["used"] for x in tools["read"]]
        self.assertTrue(any(used) and used == sorted(used, reverse=True))  # the ones in use first
        self.assertEqual({x["id"] for x in tools["read"] if x["checked"]}, {"antigravity", "claude", "codex", "cursor", "grok"})
        self.assertEqual({x["name"] for x in tools["read"]} & {x["name"] for x in tools["unread"]}, set())

        # Custom date range HTTP endpoint + 400 validation on reversed dates
        st, body = self._get("/api/overview?range=custom&from=2026-11-20&to=2026-11-25")
        self.assertEqual(st, 200)
        ov_custom = json.loads(body)
        self.assertEqual([b["key"] for b in ov_custom["buckets"]][::5], ["2026-11-20", "2026-11-25"])
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/api/overview?range=custom&from=2026-11-25&to=2026-11-20")
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

        st, body = self._get("/api/calls?range=all&kind=compaction")
        self.assertEqual(st, 200)
        calls = json.loads(body)
        self.assertEqual(calls["total"], 1)
        self.assertEqual(calls["rows"][0]["kind"], "compaction")

        st, body = self._get("/api/session?source=antigravity&id=s2")
        self.assertEqual(st, 200)
        sess = json.loads(body)
        self.assertEqual(sess["id"], "s2")
        self.assertEqual(len(sess["turns"]), 1)

        # Nested static asset served cleanly
        st, body = self._get("/js/api.js")
        self.assertEqual(st, 200)
        self.assertIn(b"fetchOverview", body)

        # Path traversal rejected
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/../server.py")
        self.assertEqual(ctx.exception.code, 404)
        ctx.exception.close()

        # Foreign Host & malformed IPv6 Host rejected (DNS rebinding guard)
        for bad_host in ("evil.example.com", "[::1"):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._get("/api/health", headers={"Host": bad_host})
            self.assertEqual(ctx.exception.code, 403)
            ctx.exception.close()

        # Cross-origin browser POSTs rejected (CSRF protection on local writes)
        for bad_headers in (
            {"Origin": "https://evil.example.com"},
            {"Origin": f"http://127.0.0.1:{self.port + 1}"},
            {"Origin": "http://127.0.0.1"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            headers = {"Content-Type": "application/json", **bad_headers}
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/api/config",
                data=b'{"timezone":"UTC"}',
                headers=headers,
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
            ctx.exception.close()

        # Same-origin browser POST succeeds and persists to USER_CONFIG_PATH only
        tmp_user_cfg = Path(self.tmp.name) / "user_config.json"
        with mock.patch.object(config, "USER_CONFIG_PATH", tmp_user_cfg), \
             mock.patch.dict(config.CONFIG, dict(config.CONFIG), clear=True):
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/api/config",
                data=b'{"timezone":"UTC"}',
                headers={
                    "Content-Type": "application/json",
                    "Origin": f"http://127.0.0.1:{self.port}",
                    "Sec-Fetch-Site": "same-origin",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(json.loads(resp.read())["timezone"], "UTC")
            self.assertEqual(json.loads(tmp_user_cfg.read_text(encoding="utf-8"))["timezone"], "UTC")

        # Non-dict JSON body on POST /api/config rejected cleanly with 400 (not 500)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/config",
            data=b"[]",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()


class TestLocalServerGuards(TestHTTPServer):
    test_tied_server_ends_with_its_parent = test_example_data_is_cleared_away = test_endpoints_and_dns_rebinding_guard = None

    def test_headers_files_and_dates(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/js/api.js", timeout=5) as resp:
            tag = resp.headers["ETag"]
            self.assertEqual((resp.headers["X-Content-Type-Options"], resp.headers["X-Frame-Options"]), ("nosniff", "SAMEORIGIN"))
        for path, headers, status in (("/js/api.js", {"If-None-Match": tag}, 304),
                                      ("/api/overview?range=custom&from=9999-12-31", {}, 400),
                                      ("/api/overview?range=custom&from=0001-01-01&to=0001-01-05", {}, 400),
                                      ("/api/calls?range=custom&from=1969-01-01", {}, 400)):
            with self.subTest(path=path), self.assertRaises(urllib.error.HTTPError) as ctx:
                self._get(path, headers)
            self.assertEqual(ctx.exception.code, status)
            ctx.exception.close()
        self.assertNotIn(b", ", self._get("/api/health")[1])

    def test_only_the_own_page_can_have_the_logs_read_at_once(self):
        self.server.allow_ingest = True
        with mock.patch.object(http_server, "ensure_fresh") as read, mock.patch.object(http_server.plans, "read", return_value=[]):
            for headers, forced in (({"Sec-Fetch-Site": "cross-site"}, False), ({"Sec-Fetch-Site": "same-site"}, False),
                                    ({"Sec-Fetch-Site": "same-origin"}, True), ({}, True)):
                self._get("/api/overview?force=1", headers)
                self.assertEqual(read.call_args.kwargs["force"], forced, headers)

    def test_a_start_with_a_database_listens_before_the_logs_are_read(self):
        read, release, made, real = threading.Event(), threading.Event(), [], http_server.make_server

        def slow(**kwargs):
            read.set()
            release.wait(5)

        def make(**kwargs):
            made.append(real(**kwargs))
            return made[-1]

        with mock.patch.object(http_server, "ensure_fresh", side_effect=slow) as ingest, mock.patch.object(http_server, "make_server", make), \
                mock.patch.object(http_server.plans, "read", return_value=[]), mock.patch("builtins.print"):
            thread = threading.Thread(target=http_server.main, args=(["--port", "0", "--db", str(self.db_path)],), daemon=True)
            thread.start()
            try:
                self.assertTrue(read.wait(3))
                for _ in range(100):
                    if made:
                        break
                    time.sleep(0.02)
                self.assertTrue(made, "the port is closed while the logs are read")
                url = "http://127.0.0.1:%d/api/overview?range=all&force=1" % made[0].server_address[1]
                with urllib.request.urlopen(url, timeout=2) as resp:
                    self.assertEqual(json.loads(resp.read())["totals"]["calls"], 2)
                self.assertEqual(ingest.call_count, 1)  # a request does not wait for the reading
            finally:
                release.set()
                if made:
                    made[0].shutdown()
                thread.join(5)


    def test_progress_is_the_apps_alone_and_the_same_as_the_overview(self):
        def refused():
            with self.assertRaises(urllib.error.HTTPError) as found:
                self._get("/api/progress")
            found.exception.close()
            return found.exception.code

        self.assertEqual(refused(), 404)
        self.server.tied = True
        with self.subTest("and only on this machine, whatever the app was started with"):
            self.server.local_only = False
            self.assertEqual(refused(), 404)
            self.server.local_only = True
        with closing(db.open_db(self.db_path)) as conn:
            db.meta_set(conn, "first_read", "begun")
            ahead = int(time.time() * 1000) + 86_400_000  # by a clock that is ahead: the pages do not count it yet
            db.insert_events(conn, [db.make_event("ahead", "codex", "s9", "Codex", "openai", "gpt-5", "turn", ahead, 1, 0, 0, 1)])
            conn.commit()
        said = json.loads(self._get("/api/progress")[1])
        self.assertEqual(said, {"reading": False, "first": True, "calls": 2, "tools": [
            {"id": "antigravity", "name": "Antigravity", "provider": "google", "calls": 1},
            {"id": "claude", "name": "Claude Code", "provider": "anthropic", "calls": 1}]})
        whole = json.loads(self._get("/api/overview?range=all")[1])
        self.assertEqual(said["calls"], whole["totals"]["calls"])
        self.assertEqual({x["name"]: x["calls"] for x in said["tools"]}, {x["label"]: x["calls"] for x in whole["by_agent"]})

    def test_without_a_number_it_says_what_is_read(self):
        """The app shows that instead of a 0: "" is that the logs are still looked for."""
        self.server.tied = True
        self.server.reading = mock.Mock(is_alive=lambda: True)
        with closing(db.open_db(self.db_path)) as conn:
            db.meta_set(conn, "first_read", "begun")
            conn.commit()
        self.assertNotIn("tool", json.loads(self._get("/api/progress")[1]))
        with closing(db.open_db(self.db_path)) as conn:
            conn.execute("DELETE FROM events")
            conn.commit()
        for name in ("", "Codex"):
            with mock.patch.object(http_server, "reading_now", lambda: name):
                self.assertEqual(json.loads(self._get("/api/progress")[1])["tool"], name)

    def test_progress_counts_only_what_is_new_and_only_the_first_time(self):
        self.server.tied = True
        with mock.patch.object(http_server, "build_progress") as count:
            said = json.loads(self._get("/api/progress")[1])
        self.assertEqual((said["reading"], said["first"], count.called), (False, False, False))  # there is a page to be shown at once
        asked = []
        with closing(db.open_db(self.db_path)) as conn:
            conn.set_trace_callback(lambda sql: asked.append(sql) if "sum(calls)" in sql else None)
            first = analytics.build_progress(conn)
            self.assertEqual(analytics.build_progress(conn), first)
            self.assertEqual(len(asked), 1, "the same table is not added up twice")
            with closing(db.open_db(self.db_path)) as other:
                db.insert_events(other, [db.make_event("more", "claude", "s1", "Claude Code", "anthropic", "claude-opus-5-5", "turn", 1795500000000, 1, 0, 0, 1)])
                other.commit()
            self.assertEqual(analytics.build_progress(conn)["calls"], first["calls"] + 1)
            self.assertEqual(len(asked), 2)

    def test_the_first_reading_is_followed_and_goes_on_after_an_end(self):
        """The app shows the numbers while they are counted. Ended on the way, the next start goes on and is still the first."""
        first = Path(self.tmp.name) / "first.db"
        event = lambda i: db.make_event("n%d" % i, "claude", "s", "Claude Code", "anthropic", "claude-opus-5-5", "turn", 1795500000000, 1, 0, 0, 1)
        real, before = http_server.make_server, []
        for turn, ends in ((1, False), (2, True)):
            step, made = threading.Event(), []

            def slow(db_path=None, **_):
                with db.open_db(db_path) as conn:
                    db.insert_events(conn, [event(turn)])
                step.wait(5)
                if not ends:
                    raise SystemExit  # as when somebody quits

            def make(**kwargs):
                made.append(real(**kwargs))
                return made[-1]

            with mock.patch.object(http_server, "ensure_fresh", side_effect=slow), mock.patch.object(http_server, "make_server", make), \
                    mock.patch.object(http_server, "stop_with_parent"), mock.patch.object(http_server.os, "_exit") as gone, \
                    mock.patch.object(http_server.traceback, "print_exc"), mock.patch("builtins.print"):
                thread = threading.Thread(target=http_server.main, args=(["--port", "0", "--db", str(first), "--tied"],), daemon=True)
                thread.start()

                def ask(until):
                    for _ in range(150):
                        if made and made[0].reading:
                            with urllib.request.urlopen("http://127.0.0.1:%d/api/progress" % made[0].server_address[1], timeout=2) as resp:
                                said = json.loads(resp.read())
                            if until(said):
                                return said
                        time.sleep(0.02)
                    self.fail("it does not say so")

                try:
                    said = ask(lambda x: x["calls"] == turn)
                    self.assertEqual((said["reading"], said["first"]), (True, True))
                    step.set()
                    said = ask(lambda x: not x["reading"])
                    self.assertEqual((said["first"], said["calls"]), (not ends, turn if not ends else 0))  # read to the end: the pages have the numbers
                    self.assertEqual(gone.called, not ends)  # the app hears of it
                finally:
                    step.set()
                    if made:
                        made[0].shutdown()
                    thread.join(5)


class TestRealLocalDataReconciliation(unittest.TestCase):
    """Opt-in end-to-end reconciliation against local agent logs (set TALLY_RECONCILE=1)."""

    def test_full_local_reconcile(self):
        if os.environ.get("TALLY_RECONCILE") != "1":
            self.skipTest("Set TALLY_RECONCILE=1 to run local-log reconciliation checks")

        with tempfile.TemporaryDirectory() as td:
            tmp_db = Path(td) / "reconcile.db"
            db.init_db(tmp_db)
            ensure_fresh(force=True, db_path=tmp_db)

            conn = db.open_db(tmp_db)
            try:
                # 1. Exact Codex reconciliation against latest state_*.sqlite (excluding originator='ds-bot')
                from tally.ingest import codex as codex_mod, dsbot as dsbot_mod

                codex_state = codex_mod._latest_state_db(config.HOME / ".codex")
                if codex_state and codex_state.exists():
                    sc = sqlite3.connect(f"file:{codex_state}?mode=ro", uri=True)
                    expected_codex = sc.execute(
                        "SELECT COALESCE(SUM(tokens_used), 0) FROM threads WHERE COALESCE(originator, '') <> 'ds-bot'"
                    ).fetchone()[0]
                    sc.close()
                    actual_codex = conn.execute(
                        "SELECT COALESCE(SUM(input + cache_read + cache_write + output), 0) FROM events WHERE source='codex'"
                    ).fetchone()[0]
                    self.assertEqual(
                        actual_codex,
                        expected_codex,
                        f"Codex mismatch: actual={actual_codex:,} expected={expected_codex:,}",
                    )

                # 2. Antigravity: zero garbage regex models
                bad_ag = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE source='antigravity' AND model LIKE '%*?%'"
                ).fetchone()[0]
                self.assertEqual(bad_ag, 0)

                # 3. OpenCode: model is NOT 'unknown'
                oc_unknown = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE source='opencode' AND model='unknown'"
                ).fetchone()[0]
                self.assertEqual(oc_unknown, 0)

                # 4. DS Bot exact reconciliation when local usage.sqlite exists
                dsb_db = dsbot_mod._resolve_db()
                if dsb_db and dsb_db.exists():
                    sc = sqlite3.connect(f"file:{dsb_db}?mode=ro", uri=True)
                    expected_dsb = sc.execute(
                        "SELECT COALESCE(SUM(input + cache_read + cache_write + output), 0) FROM calls"
                    ).fetchone()[0]
                    sc.close()
                    actual_dsb = conn.execute(
                        "SELECT COALESCE(SUM(input + cache_read + cache_write + output), 0) FROM events WHERE source='dsbot'"
                    ).fetchone()[0]
                    self.assertEqual(
                        actual_dsb,
                        expected_dsb,
                        f"DS Bot mismatch: actual={actual_dsb:,} expected={expected_dsb:,}",
                    )

                # 5. Pi exact reconciliation against ~/.pi/agent/sessions/**/*.jsonl
                pi_root = config.HOME / ".pi/agent/sessions"
                if pi_root.exists():
                    from tally.ingest.utils import is_dsbot_temp_dir

                    expected_pi = 0
                    for p in pi_root.rglob("*.jsonl"):
                        try:
                            rel = str(p.relative_to(pi_root))
                        except ValueError:
                            rel = str(p)
                        if is_dsbot_temp_dir(rel):
                            continue
                        excl = False
                        file_tot = 0
                        for raw in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                            if not raw.strip():
                                continue
                            obj = json.loads(raw)
                            t = obj.get("type")
                            if t == "session" and is_dsbot_temp_dir(obj.get("cwd") or ""):
                                excl = True
                                break
                            u = None
                            if t == "message":
                                m = obj.get("message") or {}
                                if m.get("role") in ("assistant", "toolResult"):
                                    u = m.get("usage")
                            elif t in ("compaction", "branch_summary", "usage"):
                                u = obj.get("usage")
                            if isinstance(u, dict):
                                file_tot += (
                                    int(u.get("input") or 0)
                                    + int(u.get("cacheRead") or 0)
                                    + int(u.get("cacheWrite") or 0)
                                    + int(u.get("output") or 0)
                                )
                        if not excl:
                            expected_pi += file_tot
                    actual_pi = conn.execute(
                        "SELECT COALESCE(SUM(input + cache_read + cache_write + output), 0) FROM events WHERE source='pi'"
                    ).fetchone()[0]
                    self.assertEqual(
                        actual_pi,
                        expected_pi,
                        f"Pi mismatch: actual={actual_pi:,} expected={expected_pi:,}",
                    )

                # 6. The buckets match total calls
                from tally import analytics
                ov = analytics.build_overview(conn, {"range": ["all"]})
                self.assertEqual(sum(parts[0] for b in ov["buckets"] for parts in b["parts_by_model"].values()), ov["totals"]["calls"])
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
