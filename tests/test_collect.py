"""One-shot collection against a temporary cache and a loopback hub."""

import contextlib
import gzip
import http.client
import io
import json
import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from tally import config, db, ingest

if os.name != "posix":
    raise unittest.SkipTest("The collector uses flock on macOS and Linux")

import fcntl
from tally import collect

ROOT = Path(__file__).resolve().parents[1]
FEB = 1706745600000  # 2024-02-01 00:00 UTC


def event(n, tokens=10, ms=FEB):
    return db.make_event(str(n), "codex", "s", "Codex", "openai", "gpt-5", "turn", ms, tokens, 0, 0, 1)


class TestCollect(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = mock.patch.multiple(config, DATA=self.root, DB_PATH=self.root / "tally.db")
        cfg.start()
        self.addCleanup(cfg.stop)
        db.init_db()
        self.conn = db.open_db()
        self.addCleanup(self.conn.close)
        self.limits, self.unread = [], False
        known = mock.patch.object(collect.plans, "look", lambda conn: (self.limits, self.unread))  # never those of whoever runs this
        known.start()
        self.addCleanup(known.stop)

    def test_ingest_reports_both_exceptions_and_errors(self):
        def broken(conn):
            db.insert_events(conn, [event(1)])
            raise ValueError("private text")

        tools = (("broken", broken), ("error", lambda conn: {"error": True}),
                 ("good", lambda conn: db.insert_events(conn, [event(2)])))
        with mock.patch.object(ingest, "INGESTORS", tools), \
                contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ingest.ensure_fresh(force=True, db_path=config.DB_PATH), ["broken", "error"])
        self.assertEqual([r[0] for r in self.conn.execute("SELECT id FROM events")], ["2"])

    def hub(self):
        self.batches = []
        self.saved = {}
        self.sessions = {}
        self.interrupt = False
        self.dropped = 0
        self.redirects = 0
        self.numbers = []
        self.status = lambda body: 200

        case = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                case.redirects += 1
                self.send_error(404)

            def do_POST(self):
                case.assertEqual(self.path, "/api/push")
                for key, value in (("X-Tally-Push", "1"), ("Content-Type", "application/json"),
                                   ("Content-Encoding", "gzip")):
                    case.assertEqual(self.headers[key], value)
                case.numbers.append(int(self.headers["X-Tally-Sent"]))
                length = int(self.headers["Content-Length"])
                if case.interrupt and len(case.batches) == 2:
                    self.rfile.read(length // 2)
                    case.dropped += 1
                    return
                data = self.rfile.read(length)
                case.assertLessEqual(len(data), 4 * 1024**2)
                body = json.loads(gzip.decompress(data))
                case.assertEqual((body["v"], body["device"]), (1, "laptop"))
                events, sessions = body["events"], body["sessions"]
                case.assertLessEqual(max(len(events), len(sessions)), 5000)
                case.batches.append(([e[0] for e in events], [s[1] for s in sessions]))
                status = case.status(body)
                if status in (200, "lost"):
                    case.saved.update((e[0], e) for e in events)
                    case.sessions.update((s[1], s) for s in sessions)
                if status == "lost":
                    return
                if status == "truncated":
                    self.send_response(200)
                    self.send_header("Content-Length", "100")
                    self.end_headers()
                    self.wfile.write(b'{"ok":true,"events":1,"sessions":0}')
                    return
                ack = {"ok": True, "events": len(events), "sessions": len(sessions)}
                if isinstance(status, dict):
                    ack.update(status)
                    status = 200
                assert isinstance(status, int)
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "/redirect")
                self.end_headers()
                self.wfile.write(json.dumps(ack).encode())

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.url = "http://127.0.0.1:%d/" % server.server_port

    def collect(self, *, ingest_logs=False, out=False, fail=False):
        self.conn.commit()
        args = ["--out", str(self.root / "out")] if out else ["--push", self.url, "--device", "laptop"]
        if not ingest_logs:
            args.append("--no-ingest")
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output), mock.patch("time.sleep"):
            code = collect.main(args)
        self.assertEqual(code, int(fail), output.getvalue())
        self.assertNotIn("private", output.getvalue())
        return output.getvalue().strip().splitlines()[-1]

    def test_changed_rows_only_and_heartbeat(self):
        self.hub()
        db.insert_events(self.conn, [event(1), event(2)])
        db.upsert_sessions(self.conn, [("codex", "a", "title", "/p"), ("codex", "b", "", "")])
        self.collect()
        self.assertEqual(self.saved["1"], list(event(1)))
        db.insert_events(self.conn, [event(1), event(2, 90)])
        db.upsert_sessions(self.conn, [("codex", "a", "changed", "/p"), ("codex", "b", "", "")])
        self.collect()
        self.collect()
        self.assertEqual(self.batches, [(["1", "2"], ["a", "b"]), (["2"], ["a"]), ([], [])])
        self.assertEqual(self.saved["2"][10], 90)
        self.assertEqual(self.sessions["a"][2:], ["changed", "/p"])

    def test_a_later_request_has_a_greater_number_and_a_retry_the_same(self):
        self.hub()
        db.insert_events(self.conn, [event(1)])
        self.status = lambda body: 503 if len(self.batches) == 1 else 200
        self.collect()
        self.limits = [{"provider": "openai"}]
        self.collect()
        self.assertEqual(self.numbers, [1, 1, 2, 3])

    def test_limits_go_last_and_alone(self):
        self.hub()
        bodies = []
        self.status = lambda body: bodies.append(body) or (400 if "limits" in body else 200)
        self.limits = [{"provider": "openai"}]
        db.insert_events(self.conn, [event(1)])
        self.assertIn("push-limits-HTTP-400", self.collect(fail=True))  # a hub that does not know them yet
        self.assertEqual([body.get("limits") for body in bodies], [None, self.limits])
        self.assertEqual(self.batches, [(["1"], []), ([], [])])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM events WHERE dirty=1").fetchone()[0], 0)

    def test_no_limits_any_more_is_said_once(self):
        self.hub()
        bodies = []
        self.status = lambda body: bodies.append(body.get("limits")) or 200
        for self.limits, self.unread, said in (([], False, []), ([{"provider": "openai"}], False, [[{"provider": "openai"}]]), ([], True, []), ([], False, [[]]), ([], False, [])):
            bodies.clear()
            self.collect()
            self.assertEqual([x for x in bodies if x is not None], said)

    def test_lost_ack_and_server_errors(self):
        self.hub()
        db.insert_events(self.conn, [event(1)])
        self.status = lambda body: "lost"
        self.collect(fail=True)
        self.assertEqual(len(self.saved), 1)
        self.status = lambda body: 503 if len(self.batches) == 4 else 200
        self.collect()
        self.assertEqual(self.batches, [(["1"], [])] * 5)
        self.assertEqual(len(self.saved), 1)
        self.assertEqual(self.conn.execute("SELECT dirty FROM events").fetchone()[0], 0)

    def test_incomplete_response_and_server_outage(self):
        self.hub()
        db.insert_events(self.conn, [event(1)])
        for status in ("truncated", 503):
            self.status = lambda body: status
            self.collect(fail=True)
            self.assertEqual(self.conn.execute("SELECT dirty FROM events").fetchone()[0], 1)
        self.assertEqual(self.batches, [(["1"], [])] * 6)

    def test_mixed_batch_and_payload_limits(self):
        self.hub()
        db.insert_events(self.conn, [event(1)])
        db.upsert_sessions(self.conn, [("codex", "bad", "title", "p" * 501)])
        self.status = lambda body: 400 if body["sessions"] else 200
        self.collect(fail=True)
        self.assertEqual(self.batches, [(["1"], ["bad"]), (["1"], []), ([], ["bad"])])
        self.assertEqual(self.conn.execute("SELECT dirty FROM sessions").fetchone()[0], 2)
        self.status = lambda body: 200
        with mock.patch.object(collect, "UNPACKED", 250):
            db.insert_events(self.conn, [event(2), event(3), event(4)])
            self.collect()
        self.assertEqual(set(self.saved), {"1", "2", "3", "4"})
        self.assertTrue(all(len(e) == 1 for e, s in self.batches[3:]))

    def test_resume_third_of_five_batches(self):
        self.hub()
        db.insert_events(self.conn, (event(i) for i in range(25000)))
        db.upsert_sessions(self.conn, (("codex", str(i), "name", "") for i in range(5001)))
        self.interrupt = True
        self.collect(fail=True)
        self.assertEqual(self.dropped, 3)
        self.assertEqual([len(s) for e, s in self.batches], [5000, 1])
        self.assertEqual(len(self.saved), 10000)
        self.interrupt = False
        self.collect()
        self.assertEqual([len(e) for e, s in self.batches], [5000] * 5)
        self.assertEqual([e[0] for e, s in self.batches[2:]], ["10000", "15000", "20000"])
        self.assertEqual((len(self.saved), len(self.sessions)), (25000, 5001))

    def test_bad_record_quarantined_and_reconsidered_when_fixed(self):
        self.hub()
        db.insert_events(self.conn, (event(i) for i in range(5000)))
        self.conn.execute("UPDATE events SET input=-1 WHERE id='2123'")
        self.status = lambda body: 400 if any(e[10] < 0 for e in body["events"]) else 200
        self.assertIn("400", self.collect(fail=True))
        self.assertEqual(len(self.saved), 4999)
        self.assertEqual([tuple(r) for r in self.conn.execute("SELECT id, dirty FROM events WHERE dirty")],
                         [("2123", 2)])
        self.collect()
        self.assertEqual(self.batches[-1], ([], []))
        db.insert_events(self.conn, [event(2123)])
        self.collect()
        self.assertEqual(self.batches[-1], (["2123"], []))

    def test_changed_during_ack_is_still_dirty(self):
        self.hub()
        db.insert_events(self.conn, [event(1)])
        db.upsert_sessions(self.conn, [("codex", "a", "old", "")])

        def edit(body):
            with contextlib.closing(db.open_db()) as conn, conn:
                db.insert_events(conn, [event(1, 99)])
                db.upsert_sessions(conn, [("codex", "a", "new", "")])
            return 200

        self.status = edit
        self.collect()
        self.assertEqual(self.saved["1"][10], 10)
        self.assertEqual(self.sessions["a"][2], "old")
        self.collect()
        self.assertEqual(self.saved["1"][10], 99)
        self.assertEqual(self.sessions["a"][2], "new")

    def test_no_redirect_no_retry_on_refusal_or_bad_ack(self):
        self.hub()
        db.insert_events(self.conn, [event(1), event(2)])
        for i, response in enumerate((302, 403, 429, 201, {"ok": 1}, {"events": 1}, {"sessions": False}), 1):
            with self.subTest(response=response):
                self.status = lambda body: response
                self.collect(fail=True)
                self.assertEqual(len(self.batches), i)
                self.assertEqual(self.redirects, 0)
                self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE dirty=1").fetchone()[0], 2)

    def test_no_proxy(self):
        self.hub()
        self.url = self.url.replace("http:", "https:")
        with mock.patch.dict(os.environ, {"https_proxy": "http://127.0.0.1:1", "no_proxy": ""}), \
                mock.patch("urllib.request.getproxies", side_effect=AssertionError), \
                mock.patch.object(http.client.HTTPSConnection, "connect", http.client.HTTPConnection.connect):
            self.collect()
        self.assertEqual(self.batches, [([], [])])

    def test_tool_failure_still_sends_without_leaks(self):
        self.hub()

        def broken(conn):
            print("/private/path", file=sys.stderr)
            raise OSError("private title")

        tools = (("broken", broken), ("good", lambda conn: db.insert_events(conn, [event(1)])))
        with mock.patch.object(ingest, "INGESTORS", tools):
            line = self.collect(ingest_logs=True, fail=True)
        self.assertIn("broken", line)
        self.assertIn("1", self.saved)

    def test_titles(self):
        self.hub()
        titles = ["sk-test", "ghp_example", "AKIA1234567890ABCDEF", "PASSWORD = anything",
                  "-----BEGIN OPENSSH PRIVATE KEY-----", "abcDEF123ghiJKL456mnoPQR789stuVWX012"]
        self.conn.executemany("INSERT INTO sessions(source, id, title) VALUES ('codex', ?, ?)",
                              [(str(i), "look " + title) for i, title in enumerate(titles)]
                              + [("ok", "文" * 100), ("plain", "a" * 100)])
        self.collect()
        self.assertEqual(self.sessions["ok"][2], "文" * 80)
        self.assertEqual(self.sessions["plain"][2], "a" * 80)
        self.assertTrue(all(self.sessions[str(i)][2] == "" for i in range(len(titles))))
        self.assertEqual(self.conn.execute("SELECT sum(dirty) FROM sessions").fetchone()[0], 0)

    def test_locked_and_isolated_entry(self):
        out = self.root / "out"
        cmd = [sys.executable, "-I", "-B", str(ROOT / "collect.py"), "--out", str(out), "--no-ingest"]
        env = {"HOME": str(self.root), "TALLY_DATA_DIR": str(self.root)}
        with (self.root / "collect.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            subprocess.run(cmd, env=env, cwd=self.root, capture_output=True, check=True, timeout=4)
            self.assertFalse(out.exists())
        subprocess.run(cmd, env=env, cwd=self.root, capture_output=True, check=True, timeout=4)
        self.assertTrue((out / "heartbeat").exists())

    def test_unreadable_optional_wal_does_not_block_usage(self):
        (self.root / "state_1.sqlite").touch()
        logs = self.root / "sessions"
        logs.mkdir()
        info = {"total_token_usage": {"input_tokens": 123}}
        record = {"type": "event_msg", "payload": {"type": "token_count", "info": info}, "timestamp": FEB}
        (logs / "rollout-sample.jsonl").write_text(json.dumps(record) + "\n")
        tools = (("codex", lambda conn: ingest.codex.ingest(conn, codex_root=self.root)),)
        with mock.patch.object(ingest, "INGESTORS", tools), \
                mock.patch.object(ingest.codex, "readonly_sqlite", side_effect=sqlite3.OperationalError) as read:
            self.collect(out=True, ingest_logs=True)
        read.assert_called_once()
        data = (self.root / "out/2024-02.jsonl.gz").read_bytes()
        self.assertEqual(json.loads(gzip.decompress(data))[10], 123)

    def test_output_uses_service_umask(self):
        db.insert_events(self.conn, [event(1)])
        previous = os.umask(0o002)
        try:
            self.collect(out=True)
        finally:
            os.umask(previous)
        for path in (self.root / "out").iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o664)

    def test_months_and_crash_after_rename(self):
        out = self.root / "out"
        jan, feb = [out / ("2024-0%d.jsonl.gz" % i) for i in (1, 2)]
        beat = out / "heartbeat"
        db.insert_events(self.conn, [event(1, ms=FEB - 1), event(2), event(3)])
        db.upsert_sessions(self.conn, [("codex", "s", "never export", "/path")])
        self.collect(out=True)
        self.assertEqual({jan, feb, beat}, set(out.iterdir()))
        self.assertEqual(json.loads(gzip.decompress(jan.read_bytes())), list(event(1, ms=FEB - 1)))
        for file in (jan, feb, beat):
            os.utime(file, (1, 1))
        saved = feb.read_bytes()
        self.collect(out=True)
        self.assertEqual(feb.read_bytes(), saved)
        self.assertEqual(feb.stat().st_mtime, 1)
        self.assertGreater(beat.stat().st_mtime, 1)

        db.insert_events(self.conn, [event(2, 123)])
        os.utime(beat, (1, 1))
        replace = os.replace

        def crash(src, dst):
            replace(src, dst)
            raise OSError("power failure")

        with mock.patch("os.replace", crash):
            self.collect(out=True, fail=True)
        self.assertEqual(self.conn.execute("SELECT sum(dirty) FROM events").fetchone()[0], 1)
        self.assertEqual(beat.stat().st_mtime, 1)
        rewritten = feb.read_bytes()
        self.assertNotEqual(rewritten, saved)
        self.collect(out=True)
        self.assertEqual(self.conn.execute("SELECT sum(dirty) FROM events").fetchone()[0], 0)
        self.assertEqual(jan.stat().st_mtime, 1)
        self.assertEqual(feb.read_bytes(), rewritten)
        self.assertEqual(list(map(json.loads, gzip.decompress(rewritten).splitlines())),
                         [list(event(2, 123)), list(event(3))])

    def test_a_line_too_long_is_left_out_and_nothing_else(self):
        out = self.root / "out"
        long = db.make_event("long", "codex", "s", "Codex", "openai", "m" * 4096, "turn", FEB - 2, 1, 0, 0, 1)
        db.insert_events(self.conn, [long, event(1, ms=FEB - 1), event(2)])
        line = self.collect(out=True, fail=True)
        self.assertIn("rejected=1", line)
        self.assertIn("out-invalid", line)
        self.assertEqual({p.name for p in out.iterdir()}, {"2024-01.jsonl.gz", "2024-02.jsonl.gz", "heartbeat"})
        january = gzip.decompress((out / "2024-01.jsonl.gz").read_bytes())
        self.assertEqual(json.loads(january), list(event(1, ms=FEB - 1)))
        dirty = self.conn.execute("SELECT id, dirty FROM events WHERE dirty")
        self.assertEqual([tuple(r) for r in dirty], [("long", 2)])
        self.collect(out=True)

    def test_log_trimming(self):
        logs = self.root / "logs"
        logs.mkdir()
        big, small = logs / "collect.log", logs / "collect.err.log"
        big.write_bytes(b"x" * (1024**2 + 1))
        small.write_bytes(b"keep")
        self.collect(out=True)
        self.assertEqual(big.stat().st_size, 0)
        self.assertEqual(small.read_bytes(), b"keep")


class TestInstall(unittest.TestCase):
    def test_install_switch_rollback_uninstall(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "temp & home"
            home.mkdir()
            fake = root / "launchctl"
            fake.write_text('#!/bin/sh\necho "$1 $2" >> "$HOME/calls"\n')
            fake.chmod(0o755)
            env = {"HOME": str(home), "PATH": tmp + os.pathsep + os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1"}
            self.assertEqual(shutil.which("launchctl", path=env["PATH"]), str(fake))
            shutil.copytree(ROOT / "contrib", root / "contrib")

            def run(*args):
                return subprocess.check_output(args, cwd=root, env=env, text=True).strip()

            def commit(version):
                (root / "collect.py").write_text(version)
                run("git", "add", "collect.py", "contrib")
                run("git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", version)
                return run("git", "rev-parse", "HEAD")

            script = "contrib/install-mac.sh"
            url = "https://example.invalid:1234/"
            base = home / ".local/share/tally"
            plist = home / "Library/LaunchAgents/com.hmy.tally-collect.plist"
            run("git", "init", "-q")
            first = commit("# first")
            (root / "collect.py").write_text("uncommitted")
            cloud = "~/Library/com~apple~CloudDocs/codex"  # only a leading ~ is the home folder
            (root / "hub.json").write_text(json.dumps({"folders": {"TALLY_CODEX_DIR": "~/.codex,%s:~" % cloud}}))
            run(script, "laptop", url)
            self.assertEqual((base / "current").resolve(), (base / "releases" / first).resolve())
            self.assertEqual((base / "current/collect.py").read_text(), "# first")
            self.assertFalse((base / "current/contrib/compare").exists())
            job = plistlib.loads(plist.read_bytes())
            self.assertTrue(Path(job["ProgramArguments"][0]).is_absolute())
            self.assertEqual(job["ProgramArguments"][1:], ["-B", str(base / "current/collect.py"),
                                                           "--push", url, "--device", "laptop"])
            self.assertEqual(job["EnvironmentVariables"]["TALLY_DATA_DIR"], str(base))
            self.assertEqual(job["EnvironmentVariables"]["TALLY_CODEX_DIR"],
                             "%s/.codex,%s:%s" % (home, cloud.replace("~", str(home), 1), home))
            self.assertNotIn("TALLY_CLAUDE_DIR", job["EnvironmentVariables"])
            self.assertEqual((job["StartInterval"], job["RunAtLoad"], job["ProcessType"], job["Nice"], job["LowPriorityIO"]),
                             (600, True, "Background", 10, True))
            self.assertEqual(Path(job["StandardOutPath"]).parent, base / "logs")
            self.assertEqual(Path(job["StandardErrorPath"]).parent, base / "logs")
            for wrong in (("--rollback", url), ("--uninstall", url), ("", url), ("a b", url)):
                with self.assertRaises(subprocess.CalledProcessError) as refused:
                    run(script, *wrong)
                self.assertEqual(refused.exception.returncode, 2, wrong)
            (base / "tally.db").write_text("keep")
            second = commit("# second")
            for _ in range(2):
                run(script, "desktop", url)
                self.assertEqual((base / "current").resolve(), (base / "releases" / second).resolve())
            run(script, "--rollback")
            self.assertEqual((base / "current/collect.py").read_text(), "# first")
            self.assertEqual(plistlib.loads(plist.read_bytes()), job)
            run(script, "--uninstall")
            self.assertFalse(plist.exists())
            self.assertEqual(len(list((home / ".Trash").glob("*.plist"))), 1)
            self.assertEqual((base / "tally.db").read_text(), "keep")
            self.assertEqual((home / "calls").read_text().splitlines(),
                             ["%s gui/%d" % (action, os.getuid()) for action in ("bootstrap", "bootout") * 4])
