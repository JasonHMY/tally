"""One-shot collection against a temporary cache and a loopback hub."""

import contextlib
import gzip
import http.client
import io
import json
import os
import plistlib
import re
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
        # Before it is set aside, an empty request asks whether the hub takes anything from here, and it is sent once more.
        self.assertEqual(self.batches, [(["1"], ["bad"]), (["1"], []), ([], ["bad"]), ([], []), ([], ["bad"])])
        self.assertEqual(self.conn.execute("SELECT dirty FROM sessions").fetchone()[0], 2)
        self.status = lambda body: 200
        with mock.patch.object(collect, "UNPACKED", 250):
            db.insert_events(self.conn, [event(2), event(3), event(4)])
            self.collect()
        self.assertEqual(set(self.saved), {"1", "2", "3", "4"})
        self.assertTrue(all(len(e) == 1 for e, s in self.batches[5:]))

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
            commit_of = lambda link: link.resolve().name.split("-")[0]
            self.assertEqual(commit_of(base / "current"), first)
            self.assertEqual((base / "current/collect.py").read_text(), "# first")
            self.assertFalse((base / "current/contrib/compare").exists())
            job = plistlib.loads(plist.read_bytes())
            self.assertTrue(Path(job["ProgramArguments"][0]).is_absolute())
            self.assertEqual(job["ProgramArguments"][1:], ["-B", str(base / "current/collect.py"),
                                                           "--push", url, "--device", "laptop", "--when-due"])
            self.assertEqual(job["EnvironmentVariables"]["TALLY_DATA_DIR"], str(base))
            self.assertEqual(job["EnvironmentVariables"]["TALLY_CODEX_DIR"],
                             "%s/.codex,%s:%s" % (home, cloud.replace("~", str(home), 1), home))
            self.assertNotIn("TALLY_CLAUDE_DIR", job["EnvironmentVariables"])
            # Started every minute, and it sees for itself whether a round is due (tally/due.py). Not as a background
            # job: on a busy Mac such a round took 25 seconds instead of 4.
            self.assertEqual((job["StartInterval"], job["RunAtLoad"], job["Nice"], "ProcessType" in job, "LowPriorityIO" in job),
                             (60, True, 10, False, False))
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
                self.assertEqual(commit_of(base / "current"), second)
            run(script, "--rollback")
            self.assertEqual((base / "current/collect.py").read_text(), "# first")
            self.assertEqual(plistlib.loads(plist.read_bytes()), job)
            run(script, "--uninstall")
            self.assertFalse(plist.exists())
            self.assertEqual(len(list((home / ".Trash").glob("*.plist"))), 1)
            self.assertEqual((base / "tally.db").read_text(), "keep")
            self.assertEqual((home / "calls").read_text().splitlines(),
                             ["%s gui/%d" % (action, os.getuid()) for action in ("bootstrap", "bootout") * 4])

    def test_the_job_that_sends_for_another_machine_leaves_the_own_one_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            fake = root / "launchctl"
            fake.write_text('#!/bin/sh\necho "$1 $3" >> "$HOME/calls"\n')
            fake.chmod(0o755)
            env = {"HOME": str(home), "PATH": tmp + os.pathsep + os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1"}
            shutil.copytree(ROOT / "contrib", root / "contrib")
            # The script asks the program whether hub.json names the machine.
            program = 'import sys\nif "nobody" in sys.argv: sys.exit(2)\n# %s\n'

            def run(*args):
                return subprocess.check_output(args, cwd=root, env=env, text=True, stderr=subprocess.DEVNULL).strip()

            def commit(version):
                (root / "collect.py").write_text(program % version)
                run("git", "add", "collect.py", "contrib")
                run("git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", version)
                return run("git", "rev-parse", "HEAD")

            script, url = "contrib/install-mac.sh", "https://example.invalid:1234"
            base = home / ".local/share/tally"
            own = home / "Library/LaunchAgents/com.hmy.tally-collect.plist"
            its = home / "Library/LaunchAgents/com.hmy.tally-relay.spare.plist"
            run("git", "init", "-q")
            first = commit("first")
            run(script, "laptop", url)
            before = own.read_bytes()
            second = commit("second")
            config_file = str(root / "a folder für" / "ssh_config")  # the path may be anything
            Path(config_file).parent.mkdir()
            Path(config_file).write_text("")
            run(script, "spare", url, "--from", "user@host", "--ssh-config", config_file)
            job = plistlib.loads(its.read_bytes())
            self.assertEqual(job["Label"], "com.hmy.tally-relay.spare")
            self.assertEqual((job["Nice"], "ProcessType" in job, "LowPriorityIO" in job), (10, False, False))  # ssh has to get through on a busy Mac
            self.assertEqual(job["ProgramArguments"][1:], ["-B", str(base / "relay/spare/current/collect.py"), "--push", url,
                                                           "--device", "spare", "--when-due", "--from", "user@host",
                                                           "--ssh-config", config_file])
            self.assertEqual(job["StartInterval"], 60)
            self.assertEqual(job["EnvironmentVariables"]["PATH"], "/usr/bin:/bin")  # the system's ssh, as tried by hand
            self.assertEqual(job["EnvironmentVariables"]["TALLY_DATA_DIR"], str(base))
            self.assertEqual(Path(job["StandardOutPath"]), base / "relay/spare/logs/collect.log")
            third = commit("third")
            run(script, "spare", url, "--from", "user@host", "--ssh-config", config_file)
            self.assertEqual((base / "relay/spare/current").resolve().name.split("-")[0], third)
            run(script, "--rollback", "spare")
            self.assertEqual((base / "relay/spare/current").resolve().name.split("-")[0], second)
            self.assertEqual(plistlib.loads(its.read_bytes()), job)
            for wrong in (("nobody", url, "--from", "user@host"), ("spare", url, "--from", "-oProxyCommand=true"),
                          ("spare", url, "--from", "a b"), ("spare", url, "--from"), ("--rollback", "a b"),
                          ("spare", url, "--from", "user@host", "--ssh-config", "relative"),
                          ("spare", url, "--from", "user@host", "--ssh-config", str(root / "not-there")),
                          ("spare", url, "--ssh-config", config_file)):
                with self.subTest(wrong), self.assertRaises(subprocess.CalledProcessError):
                    run(script, *wrong)
            (base / "relay/spare/tally.db").write_text("keep")
            run(script, "--uninstall", "spare")
            self.assertFalse(its.exists())
            self.assertEqual((base / "relay/spare/tally.db").read_text(), "keep")
            # The other job is as it was, version and all, and was never stopped.
            self.assertEqual((own.read_bytes(), (base / "current").resolve().name.split("-")[0]), (before, first))
            self.assertEqual([x for x in (home / "calls").read_text().splitlines() if "tally-collect" in x],
                             ["bootstrap %s" % own])

    def installing(self, tmp):
        """A checkout to install from, with a program that fails as its hub.json says."""
        root = Path(tmp)
        home = root / "home"
        home.mkdir()
        # `launchctl` here keeps which job is loaded. A file in the home folder makes something go wrong. Once: `break`
        # names a file of the script's staging folder that is gone after the job was stopped, `no-load` a failed load.
        # While they are there: `stuck`, no job loads; `listed`, one is listed all the same, as one that is just ending is;
        # `stays`, the job cannot be stopped.
        fake = root / "launchctl"
        fake.write_text("""#!/bin/sh
echo "$1 $3" >> "$HOME/calls"
case $1 in
bootstrap)
    [ ! -f "$HOME/stuck" ] || exit 5
    if [ -f "$HOME/no-load" ]; then rm "$HOME/no-load"; exit 5; fi
    name=${3##*/}; touch "$HOME/loaded-${name%.plist}" ;;
bootout)
    [ ! -f "$HOME/stays" ] || exit 5
    name=${3##*/}; [ -f "$HOME/loaded-${name%.plist}" ] || exit 3; rm "$HOME/loaded-${name%.plist}"
    if [ -f "$HOME/break" ]; then rm "$HOME"/.local/share/tally/.install.*/"$(cat "$HOME/break")"; rm "$HOME/break"; fi ;;
print) [ -f "$HOME/listed" ] || [ -f "$HOME/stays" ] || [ -f "$HOME/loaded-${2##*/}" ] ;;
esac
""")
        fake.chmod(0o755)
        # `mv` that kills the script, as a power cut would, when the job file is about to be put in place.
        (root / "mv").write_text("""#!/bin/sh
for last; do :; done
case $last in
*/LaunchAgents/*) if [ -f "$HOME/kill" ]; then rm "$HOME/kill"; kill -9 $PPID; exit 1; fi ;;
esac
exec /bin/mv "$@"
""")
        (root / "mv").chmod(0o755)
        env = {"HOME": str(home), "PATH": os.pathsep.join([tmp, os.path.dirname(sys.executable), os.environ["PATH"]]),
               "GIT_CONFIG_NOSYSTEM": "1"}
        shutil.copytree(ROOT / "contrib", root / "contrib")
        program = ('import json, os, sys\nfrom pathlib import Path\nbeside = Path(__file__).with_name("hub.json")\n'
                   'said = json.loads(beside.read_text()) if beside.exists() else {}\n'
                   'if "nobody" in sys.argv and "--help" in sys.argv: sys.exit(2)\n'
                   'if said.get("counting") == "fails" and "--hand-over" in sys.argv: sys.exit(1)\n# %s\n')

        def run(*args):
            return subprocess.check_output(args, cwd=root, env=env, text=True, stderr=subprocess.DEVNULL).strip()

        run.env = env

        def commit(version):
            (root / "collect.py").write_text(program % version)
            run("git", "add", "collect.py", "contrib")
            run("git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", version)
            return run("git", "rev-parse", "HEAD")

        def installed():
            """Every file, link and job there is."""
            found = {}
            for path in sorted([*(home / ".local/share/tally").rglob("*"), *(home / "Library").rglob("*")]):
                found[str(path)] = os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None
            return found

        run("git", "init", "-q")
        return root, home, run, commit, installed

    def test_a_setup_that_does_not_pass_changes_nothing_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, home, run, commit, installed = self.installing(tmp)
            script, url = "contrib/install-mac.sh", "https://example.invalid:1234"
            commit("first")
            (root / "hub.json").write_text('{"good": 1}')
            run(script, "laptop", url)
            run(script, "spare", url, "--from", "user@host")
            before, calls = installed(), (home / "calls").read_text()
            for wrong, args in (("{", ("laptop", url)), ("{", ("spare", url, "--from", "user@host")),
                                ('{"good": 2}', ("nobody", url)), ('{"good": 2}', ("nobody", url, "--from", "user@host")),
                                ('{"good": 2}', ("laptop", "http://example.invalid"))):
                with self.subTest((wrong, args)):
                    (root / "hub.json").write_text(wrong)
                    with self.assertRaises(subprocess.CalledProcessError):
                        run(script, *args)
                    self.assertEqual((installed(), (home / "calls").read_text()), (before, calls))
            # A new commit that does not pass leaves no half of itself to be taken for installed the next time.
            second = commit("second")
            (root / "hub.json").write_text("{")
            with self.assertRaises(subprocess.CalledProcessError):
                run(script, "spare", url, "--from", "user@host")
            self.assertEqual(installed(), before)
            (root / "hub.json").write_text('{"good": 3}')
            run(script, "spare", url, "--from", "user@host")
            current = home / ".local/share/tally/relay/spare/current"
            self.assertEqual((current.resolve().name.split("-")[0], (current / "hub.json").read_text()), (second, '{"good": 3}'))

    def test_no_install_changes_what_is_installed_already(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, home, run, commit, installed = self.installing(tmp)
            url, base = "https://example.invalid:1234", home / ".local/share/tally"
            releases = lambda: {k: v for k, v in installed().items() if "/releases/" in k}
            first = commit("first")
            (root / "hub.json").write_text('{"list": 1}')
            run("contrib/install-mac.sh", "laptop", url)
            own, before = (base / "current").resolve(), releases()
            # The same commit with another list: the other job gets its own folder, and this one's stays as it is.
            (root / "hub.json").write_text('{"list": 2}')
            run("contrib/install-mac.sh", "spare", url, "--from", "user@host")
            run("sh", "contrib/install-handover.sh")
            its = (base / "relay/spare/current").resolve()
            self.assertEqual({k: v for k, v in releases().items() if k in before}, before)
            self.assertNotEqual(own, its)
            self.assertEqual((own.name.split("-")[0], its.name.split("-")[0]), (first, first))
            self.assertEqual((base / "current").resolve(), its)  # install-handover's, by the same rule
            # The same commit and list again: the very folder, and nothing in it is written.
            stamps = lambda: {str(p): p.lstat().st_mtime_ns for p in (base / "releases").rglob("*")}
            then = stamps()
            run("contrib/install-mac.sh", "spare", url, "--from", "user@host")
            run("sh", "contrib/install-handover.sh")
            self.assertEqual(stamps(), then)

    def test_a_folder_from_before_the_lists_had_their_own_stays_usable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, home, run, commit, installed = self.installing(tmp)
            script, url, base = "contrib/install-mac.sh", "https://example.invalid:1234", home / ".local/share/tally"
            first = commit("first")
            (root / "hub.json").write_text('{"list": 1}')
            run(script, "laptop", url)
            old = base / "releases" / first  # as installed before: named by the commit alone
            (base / "current").resolve().rename(old)
            (base / "current").unlink()
            (base / "current").symlink_to(old)
            run(script, "laptop", url)
            self.assertNotEqual((base / "current").resolve(), old.resolve())
            run(script, "--rollback")
            self.assertEqual(((base / "current").resolve(), (old / "hub.json").read_text()), (old.resolve(), '{"list": 1}'))

    def test_an_upgrade_from_the_ten_minute_job_and_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, home, run, commit, installed = self.installing(tmp)
            script, url, base = "contrib/install-mac.sh", self.PORTS["A"], home / ".local/share/tally"
            plist = home / "Library/LaunchAgents/com.hmy.tally-collect.plist"
            template = root / "contrib/launchd/com.hmy.tally-collect.plist.example"
            new = template.read_text()
            old = plistlib.loads(new.encode())  # as up to 2.7.x
            old["ProgramArguments"].remove("--when-due")
            old.update(StartInterval=600, ProcessType="Background", LowPriorityIO=True)
            template.write_bytes(plistlib.dumps(old))
            commit("old")
            run(script, "laptop", url)
            before = plist.read_bytes()
            template.write_text(new)
            commit("new")
            (base / "next-run").write_text('{"at": 1, "next": 2}')
            run(script, "laptop", url)
            self.assertIn("--when-due", plistlib.loads(plist.read_bytes())["ProgramArguments"])
            self.assertFalse((base / "next-run").exists())  # the new job runs at once
            run(script, "--rollback")
            self.assertEqual(plist.read_bytes(), before)
            self.assertEqual((base / "current/collect.py").read_text().rpartition("# ")[2].strip(), "old")
            self.assertTrue((home / "loaded-com.hmy.tally-collect").exists())

    def test_the_program_is_compiled_where_it_is_installed_and_only_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, home, run, commit, installed = self.installing(tmp)
            base = home / ".local/share/tally"
            (root / "tally").mkdir()
            (root / "tally/__init__.py").write_text("")
            (root / "tally/part.py").write_text("ANSWER = 42\n")
            run("git", "add", "tally")
            commit("first")
            for args, current in ((("contrib/install-mac.sh", "laptop", self.PORTS["A"]), base / "current"),
                                  (("sh", "contrib/install-handover.sh"), base / "current")):
                with self.subTest(args):
                    shutil.rmtree(base, ignore_errors=True)
                    run(*args)
                    folder = current.resolve()
                    self.assertEqual(sorted(p.name.split(".")[0] for p in (folder / "tally/__pycache__").glob("*.pyc")),
                                     ["__init__", "part"])
                    stamps = lambda: {str(p): p.lstat().st_mtime_ns for p in folder.rglob("*")}
                    then = stamps()
                    run(*args)  # the folder is written once
                    self.assertEqual(stamps(), then)

    def job(self, home):
        """What the job is made of, and whether it is loaded."""
        base, agents = home / ".local/share/tally", home / "Library/LaunchAgents"
        link = lambda name: os.readlink(base / name) if (base / name).is_symlink() else None
        data = lambda path: path.read_bytes() if path.exists() else None
        return (link("current"), link("previous"), data(agents / "com.hmy.tally-collect.plist"),
                data(base / "previous.plist"), (home / "loaded-com.hmy.tally-collect").exists())

    def test_whatever_fails_once_the_job_is_stopped_the_old_one_is_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, home, run, commit, installed = self.installing(tmp)
            script, url = "contrib/install-mac.sh", "https://example.invalid:1234"

            def failing(what, *args):
                (home / what[0]).write_text(what[1])
                done = subprocess.run([script, *args], cwd=root, env=dict(run.env), capture_output=True, text=True)
                self.assertNotEqual(done.returncode, 0, what)
                self.assertIn("put back", done.stderr, what)

            commit("first")
            run(script, "laptop", url)
            commit("second")
            run(script, "laptop", url + "/")
            commit("third")  # so there is a previous one as well, which is to stay
            for what in (("break", "previous.plist"), ("break", "new.previous"), ("break", "new.current"),
                         ("break", "job.plist"), ("no-load", "")):
                for args in (("laptop", url), ("--rollback",)):
                    with self.subTest((what, args)):
                        before = self.job(home)
                        failing(what, *args)
                        self.assertEqual(self.job(home), before)
                        self.assertTrue(before[-1])
            run(script, "laptop", url)  # and nothing is in the way of the next one
            run(script, "--uninstall")
            (home / "no-load").write_text("")  # with no job before, none is left behind
            with self.assertRaises(subprocess.CalledProcessError):
                run(script, "laptop", url)
            self.assertEqual(self.job(home)[2:], (None, self.job(home)[3], False))

    PORTS = {"A": "https://example.invalid:1111", "B": "https://example.invalid:2222", "C": "https://example.invalid:3333"}

    def test_killed_after_any_step_the_next_run_makes_it_good(self):
        """A copy of the script counts its own steps and is killed after the one asked for, for each there is."""
        with tempfile.TemporaryDirectory() as tmp:
            root, home, run, commit, installed = self.installing(tmp)
            script, base = "contrib/install-mac.sh", home / ".local/share/tally"
            (root / "hub.json").write_text("{}")
            for version in ("A", "B"):
                commit(version)
                run(script, "laptop", self.PORTS[version])
            commit("C")
            # A step is a line that changes a file or the job: in the functions and in what runs before anything is put
            # together, and from where what was there is put aside to the end.
            text = (root / script).read_text().split("\n")
            first = next(n for n, line in enumerate(text) if line.startswith("unload() {"))
            body = next(n for n, line in enumerate(text) if line.startswith('if [ "$action" = --rollback ]; then') and n > first)
            last = next(n for n, line in enumerate(text) if 'mv "$stage/undo" "$job/undo"' in line)
            changes = re.compile(r"(?<![-\w])(mv|cp|ln|rm|rename|launchctl|forget|put_back|unload)(?![-\w=(])")
            step = 'steps=$((steps + 1)); echo >>"$HOME/steps"; [ "${KILL_AT:-0}" != "$steps" ] || kill -9 $$'
            lines = []
            for n, line in enumerate(text):
                lines.append(line)
                if ((first <= n < body or n >= last) and changes.search(line.partition("#")[0])
                        and not line.rstrip().endswith(("\\", "||", "&&", "|", "{", ";;"))):
                    lines.append(step)
                if line.startswith("set -eu"):
                    lines.append("steps=0")
            (root / "contrib/killed.sh").write_text("\n".join(lines))
            (root / "contrib/killed.sh").chmod(0o755)
            subprocess.check_call(["sh", "-n", str(root / "contrib/killed.sh")])

            def keep(name):
                shutil.copytree(home, Path(tmp) / name, symlinks=True)

            def put(name):
                shutil.rmtree(home)
                shutil.copytree(Path(tmp) / name, home, symlinks=True)

            def killed(args, at):
                (home / "steps").unlink(missing_ok=True)
                return subprocess.run(["contrib/killed.sh", *args], cwd=root, env=dict(run.env, KILL_AT=str(at)),
                                      capture_output=True).returncode

            def consistent(when):
                """The job is loaded, and each job file has the address that belongs to the version of its link."""
                self.assertTrue((home / "loaded-com.hmy.tally-collect").exists(), when)
                for link, job in (("current", home / "Library/LaunchAgents/com.hmy.tally-collect.plist"),
                                  ("previous", base / "previous.plist")):
                    version = (base / link / "collect.py").read_text().rpartition("# ")[2].strip()
                    self.assertIn(self.PORTS[version], plistlib.loads(job.read_bytes())["ProgramArguments"], (when, link))

            def made_good(args, when):
                run(script, *args)
                self.assertFalse((base / "undo").exists(), when)
                if args == ("--uninstall",):
                    self.assertFalse((home / "Library/LaunchAgents/com.hmy.tally-collect.plist").exists(), when)
                    self.assertFalse((home / "loaded-com.hmy.tally-collect").exists(), when)
                    return
                consistent(when)
                run(script, "--rollback")
                consistent((when, "and back"))

            keep("two")
            for args in (("laptop", self.PORTS["C"]), ("--rollback",), ("--uninstall",)):
                put("two")
                self.assertEqual(killed(args, 0), 0)
                steps = len((home / "steps").read_text().splitlines())
                self.assertGreater(steps, 2, args)
                for at in range(1, steps + 1):
                    with self.subTest(args=args, killed_after=at):
                        put("two")
                        self.assertEqual(killed(args, at), -9)
                        made_good(args, at)
                if args == ("--uninstall",):
                    continue
                # And killed once more while the next run is still putting back.
                put("two")
                killed(args, steps - 2)
                keep("half-" + args[0])
                self.assertEqual(killed(args, 0), 0)
                for at in range(1, len((home / "steps").read_text().splitlines()) + 1):
                    with self.subTest(args=args, killed_again_after=at):
                        put("half-" + args[0])
                        self.assertEqual(killed(args, at), -9)
                        made_good(args, at)

    def test_it_is_not_said_to_be_put_back_unless_it_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, home, run, commit, installed = self.installing(tmp)
            script, url, base = "contrib/install-mac.sh", self.PORTS["A"], home / ".local/share/tally"

            def fails(*args):
                done = subprocess.run([script, *args], cwd=root, env=run.env, capture_output=True, text=True)
                self.assertNotEqual(done.returncode, 0, args)
                return done.stderr

            commit("A")
            run(script, "laptop", url)
            commit("B")
            before = self.job(home)
            (home / "stays").write_text("")  # the job cannot be stopped, so it never was
            said = fails("laptop", self.PORTS["B"])
            self.assertIn("never stopped", said)
            self.assertEqual((self.job(home), (base / "undo").exists()), (before, False))
            (home / "stays").unlink()
            (home / "stuck").write_text("")  # it was stopped and nothing loads it, though one is still listed
            (home / "listed").write_text("")
            said = fails("laptop", self.PORTS["B"])
            self.assertIn("could not be confirmed", said)
            self.assertNotIn("has been put back", said)
            self.assertEqual((self.job(home)[:4], (base / "undo").is_dir()), (before[:4], True))
            said = fails("laptop", self.PORTS["B"])  # as often as it is run
            self.assertIn("could not be confirmed", said)
            self.assertEqual((self.job(home)[:4], (base / "undo").is_dir()), (before[:4], True))
            (home / "stuck").unlink()
            (home / "listed").unlink()
            run(script, "laptop", self.PORTS["B"])
            now = self.job(home)
            self.assertEqual((now[1], now[-1], (base / "undo").exists()), (before[0], True, False))
            # It can be taken away while it does not load.
            commit("C")
            (home / "stuck").write_text("")
            fails("laptop", self.PORTS["C"])
            run(script, "--uninstall")
            self.assertEqual(((base / "undo").exists(), (home / "Library/LaunchAgents/com.hmy.tally-collect.plist").exists()),
                             (False, False))

    def test_a_switch_that_fails_leaves_the_version_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, home, run, commit, installed = self.installing(tmp)
            script, base = "contrib/install-handover.sh", home / ".local/share/tally"
            # `python3` here fails when it is to put `current` in place while the file is there.
            (root / "python3").write_text("""#!/bin/sh
case "$*" in *"/.local/share/tally/current") [ ! -f "$HOME/no-switch" ] || exit 1 ;; esac
exec "%s" "$@"
""" % sys.executable)
            (root / "python3").chmod(0o755)
            links = lambda: tuple(os.readlink(base / name) if (base / name).is_symlink() else None
                                  for name in ("current", "previous"))

            def fails(*args):
                before = links()
                (home / "no-switch").write_text("")
                with self.assertRaises(subprocess.CalledProcessError):
                    run("sh", script, *args)
                (home / "no-switch").unlink()
                self.assertEqual(links(), before, args)

            commit("A")
            run("sh", script)
            commit("B")
            fails()  # with none before, none is left behind
            run("sh", script)
            commit("C")
            fails()
            fails("--rollback")

    def test_the_list_that_names_the_folder_is_the_one_in_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, home, run, commit, installed = self.installing(tmp)
            base = home / ".local/share/tally"
            # `git` here writes another hub.json while the program is being unpacked, as someone editing it might.
            (root / "git").write_text("""#!/bin/sh
if [ "$1" = archive ] && [ -f "$HOME/edit" ]; then mv "$HOME/edit" hub.json; fi
exec "%s" "$@"
""" % shutil.which("git"))
            (root / "git").chmod(0o755)
            scripts = (("contrib/install-mac.sh", "laptop", self.PORTS["A"]), ("sh", "contrib/install-handover.sh"))
            for number, args in enumerate(scripts):
                with self.subTest(args[-1]):
                    first = commit("A%d" % number)
                    (root / "hub.json").write_text('{"list": 1}')
                    (home / "edit").write_text('{"list": 2}')
                    run(*args)
                    folder = (base / "current").resolve()
                    self.assertFalse((home / "edit").exists())
                    self.assertEqual((folder / "hub.json").read_text(), '{"list": 1}')
                    self.assertEqual(folder.name, "%s-%s" % (first, run("git", "hash-object", str(folder / "hub.json"))[:12]))
                    run(*args)
                    self.assertEqual(((base / "current/hub.json").read_text()), '{"list": 2}')
            for number, args in enumerate(scripts):
                with self.subTest("no list", script=args[-1]):
                    first = commit("B%d" % number)
                    old = base / "releases" / first  # as installed by commit alone, with the list of then
                    old.mkdir()
                    (old / "collect.py").write_text("# old")
                    (old / "hub.json").write_text('{"list": "old"}')
                    (root / "hub.json").unlink(missing_ok=True)
                    run(*args)
                    folder = (base / "current").resolve()
                    self.assertNotEqual(folder.name, first)
                    self.assertTrue(folder.name.startswith(first + "-"))
                    self.assertFalse((folder / "hub.json").exists())

    def test_a_tool_that_cannot_be_read_is_named_and_holds_nothing_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "checkout"
            home = Path(tmp) / "home"
            (home / ".local/share/opencode").mkdir(parents=True)
            (home / ".local/share/opencode/opencode.db").write_bytes(b"not a database, however long" * 200)
            shutil.copytree(ROOT, root, ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules", "build", "docs", "mac", "web"))
            env = {"HOME": str(home), "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"],
                   "GIT_CONFIG_NOSYSTEM": "1"}
            for args in (("init", "-q"), ("add", "-A"), ("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                                         "commit", "-qm", "as it is")):
                subprocess.check_call(["git", *args], cwd=root, env=env)
            done = subprocess.run(["sh", "contrib/install-handover.sh"], cwd=root, env=env, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertRegex(done.stderr, r"(?m)^events=0 sessions=0 .*failed=.*opencode")
            self.assertTrue((home / ".local/share/tally/current").is_symlink())

    def test_where_the_other_machine_starts_the_program_is_switched_and_put_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            env = {"HOME": str(home), "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"],
                   "GIT_CONFIG_NOSYSTEM": "1"}
            shutil.copytree(ROOT / "contrib", root / "contrib")

            def run(*args):
                return subprocess.check_output(args, cwd=root, env=env, text=True, stderr=subprocess.DEVNULL).strip()

            def commit(version):
                # The script counts once after it has installed: said here by a line in a file.
                (root / "collect.py").write_text('import os, sys\nif "--hand-over" in sys.argv:\n'
                                                 '    open(os.environ["HOME"] + "/counted", "a").write("x")\n# ' + version)
                run("git", "add", "collect.py", "contrib")
                run("git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", version)
                return run("git", "rev-parse", "HEAD")

            script, current = "contrib/install-handover.sh", home / ".local/share/tally/current"
            run("git", "init", "-q")
            commit("first")
            (root / "collect.py").write_text("uncommitted")
            run("sh", script)
            version = lambda: (current / "collect.py").read_text().rpartition("# ")[2]
            self.assertEqual(version(), "first")  # not from the folder worked in
            commit("second")
            for _ in range(2):
                run("sh", script)
                self.assertEqual(version(), "second")
            self.assertEqual((home / "counted").read_text(), "xxx")  # every time it is installed
            run("sh", script, "--rollback")
            self.assertEqual(version(), "first")
            run("sh", script, "--uninstall")
            self.assertFalse(current.is_symlink())
            run("sh", script, "--rollback")
            self.assertEqual(version(), "first")
            with self.assertRaises(subprocess.CalledProcessError):
                run("sh", script, "--anything")
