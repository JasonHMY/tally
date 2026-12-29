"""A machine that may not send, fetched from over `ssh` by one that does, against the real hub.

`ssh` here is a script that runs the command in another home folder of this computer, so both sides are the real program.
"""

import contextlib
import gzip
import io
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from tally import config, db

if os.name != "posix":
    raise unittest.SkipTest("The collector uses flock on macOS and Linux")

import fcntl

from tally import collect, hub, relay
from tests import test_hub

ROOT = Path(__file__).resolve().parents[1]
T0 = 1735689600000  # 2025-01-01 UTC
SLEEP = time.sleep  # the collector's is patched away in these tests

SSH = """#!/bin/sh
echo "$*" > "$SPARE/asked"
while [ "$1" != user@spare ]; do
    [ $# -gt 1 ] || exit 99
    shift
done
shift
unset TALLY_DATA_DIR  # ssh passes no environment on
[ ! -f "$SPARE/off" ] || exit 255
[ ! -f "$SPARE/slow" ] || exec sleep 10
[ ! -f "$SPARE/endless" ] || exec cat /dev/zero
cd "$SPARE" && HOME="$SPARE" sh -c "$*" > "$SPARE/answer"
code=$?
if [ -f "$SPARE/cut" ]; then head -c 40 "$SPARE/answer"; else cat "$SPARE/answer"; fi
[ ! -f "$SPARE/dropped" ] || exit 255
exit $code
"""


def line(n, tokens, title=""):
    said = [{"type": "assistant", "sessionId": "s", "cwd": "/work/spare", "timestamp": "2025-01-01T00:00:0%dZ" % n,
             "message": {"id": "msg_%d" % n, "model": "claude-opus-5-6", "usage": {"input_tokens": tokens, "output_tokens": 1}}}]
    if title:
        said.append({"type": "custom-title", "sessionId": "s", "customTitle": title})
    return "".join(json.dumps(x) + "\n" for x in said)


class TestRelay(test_hub.HubCase):
    """`laptop` sends its own usage and also that of `desktop`, which is the one that may not send."""

    open = test_hub.TestMachinesAndHub.open  # the collector's requests, over the hub's socket

    def setUp(self):
        super().setUp()
        self.lose = self.requests = 0
        self.spare = self.root / "spare"
        (self.spare / ".local/share/tally").mkdir(parents=True)
        (self.spare / ".local/share/tally/current").symlink_to(ROOT)
        self.log = self.spare / ".claude/projects/p/s.jsonl"
        self.log.parent.mkdir(parents=True)
        self.log.write_text(line(1, 10, "First name") + line(2, 20))
        self.theirs = self.spare / ".local/share/tally/tally.db"
        self.mine = self.root / "mine"
        self.mirror = self.mine / "relay/desktop/tally.db"
        (self.root / "bin").mkdir()
        (self.root / "bin/ssh").write_text(SSH)
        (self.root / "bin/ssh").chmod(0o755)
        self.sent = []
        real = self.open

        def opened(asked, timeout):
            self.sent.append(json.loads(gzip.decompress(asked.data)))
            return real(asked, timeout)

        path = os.pathsep.join([str(self.root / "bin"), os.path.dirname(sys.executable), os.environ["PATH"]])
        for patch in (mock.patch.dict(os.environ, PATH=path, SPARE=str(self.spare)),
                      mock.patch.object(collect, "build_opener", return_value=self), mock.patch.object(self, "open", opened),
                      mock.patch.object(collect.plans, "look", return_value=([{"provider": "openai"}], False)),
                      mock.patch.object(collect.time, "sleep")):
            patch.start()
            self.addCleanup(patch.stop)

    def relay(self, fail="", waits="", more=()):
        """One run of the job on the machine that sends. What it sent."""
        del self.sent[:]
        output = io.StringIO()
        # The hub of this test is in the same process: only the collector's folder moves.
        with mock.patch.object(config, "DATA", self.mine), contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = collect.main(["--push", "https://hub.invalid", "--device", "desktop", "--from", "user@spare", *more])
        said = fail or (waits and "waiting=" + waits) or "ok"
        self.assertEqual((code, said in output.getvalue()), (int(bool(fail)), True), output.getvalue())
        return self.sent

    def rows_sent(self):
        return [sorted(row[0] for body in self.sent for row in body["events"]),
                sorted(row[1] for body in self.sent for row in body["sessions"])]

    def answered(self):
        """The rows in the last answer of the other machine."""
        lines = gzip.decompress((self.spare / "answer").read_bytes()).splitlines()
        return sorted(json.loads(x)[1] for x in lines[1:-1] if json.loads(x)[0] == "e")

    @contextlib.contextmanager
    def there(self):
        """The database of the other machine, as a reader changes it."""
        with closing(db.open_db(self.theirs)) as conn, conn:
            db.keep_rows(conn)
            yield conn

    def counted(self):
        return self.rows("SELECT id, device, input, calls FROM events ORDER BY id")

    def test_counted_there_and_sent_from_here(self):
        # A log that both machines have, as after a move: this one has sent it already.
        copied = list(db.make_event("claude:msg_1", "claude", "s", "Claude Code", "anthropic", "claude-opus-5-6",
                                    "turn", T0 + 1000, 10, 0, 0, 1))
        self.assertEqual(self.push(test_hub.batch(copied, device="laptop"))[0], 200)
        self.relay()
        self.assertEqual(self.rows_sent(), [["claude:msg_1", "claude:msg_2"], ["s"]])
        self.assertEqual(self.counted(), [("claude:msg_1", "laptop", 10, 1), ("claude:msg_2", "desktop", 20, 1)])
        self.assertEqual(self.rows("SELECT title, project FROM sessions"), [("First name", "/work/spare")])
        self.assertEqual({body["device"] for body in self.sent}, {"desktop"})
        self.assertNotIn("limits", json.dumps(self.sent))  # the plans read here are this machine's own
        self.assertEqual([r[0] for r in self.rows("SELECT id FROM devices ORDER BY id")], ["desktop", "laptop"])
        self.assertFalse((self.mine / "tally.db").exists())  # nothing goes into what this machine reads itself

        self.relay()  # nothing new: a heartbeat alone, and nothing is fetched twice
        self.assertEqual((self.rows_sent(), len(self.sent), self.answered()), ([[], []], 1, []))
        self.log.write_text(self.log.read_text() + line(3, 30))
        self.relay()
        self.assertEqual((self.rows_sent()[0], self.answered()), (["claude:msg_3"], ["claude:msg_3"]))

    def test_what_is_taken_back_or_corrected_there_arrives(self):
        self.relay()
        with self.there() as conn:
            conn.execute("DELETE FROM events WHERE id='claude:msg_1'")  # leaves it behind, all zero
            conn.execute("UPDATE events SET time=?, dirty=1 WHERE id='claude:msg_2'", (T0 + 3_600_000,))
            db.upsert_sessions(conn, [("claude", "s", "Second name", "")])
        self.relay()
        self.assertEqual(self.rows_sent(), [["claude:msg_1", "claude:msg_2"], ["s"]])
        self.assertEqual(self.counted(), [("claude:msg_1", "desktop", 0, 0), ("claude:msg_2", "desktop", 20, 1)])
        self.assertEqual(self.rows("SELECT time FROM events WHERE id='claude:msg_2'"), [(T0 + 3_600_000,)])
        self.assertEqual(self.rows("SELECT title, project FROM sessions"), [("Second name", "/work/spare")])
        with self.there() as conn:
            db.take_back(conn, "title", "source=?", ("claude",))
        self.relay()
        self.assertEqual(self.rows("SELECT title, project FROM sessions"), [("", "/work/spare")])
        self.relay()  # its mark stays there for good: said once
        self.assertEqual(self.rows_sent(), [[], []])
        with self.there() as conn:
            db.take_back(conn, "project", "source=?", ("claude",))
        self.relay()
        self.assertEqual(self.rows("SELECT title, project FROM sessions"), [("", "")])

    def test_nothing_is_sent_when_nothing_can_be_fetched(self):
        def nothing(**said):
            self.assertEqual(self.relay(**said), [])
            self.assertEqual(self.rows("SELECT COUNT(*) FROM devices"), [(0,)])  # it is not taken for alive

        # No fault: it is off or asleep now and then, and the next run makes up for it.
        (self.spare / "off").touch()
        nothing(waits="cannot-reach-the-other-machine")
        (self.spare / "off").unlink()
        (self.spare / "cut").touch()
        (self.spare / "dropped").touch()  # the connection, halfway through the answer
        nothing(waits="cannot-reach-the-other-machine")
        (self.spare / "dropped").unlink()
        nothing(fail="failed=fetch-bad-answer-from-the-other-machine")  # cut short, and nothing said of it
        (self.spare / "cut").unlink()
        (self.spare / "slow").touch()
        with mock.patch.object(relay, "WAIT", 1):
            nothing(waits="the-other-machine-takes-long")
        (self.spare / "slow").unlink()
        with (self.spare / ".local/share/tally/collect.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            nothing(waits="the-other-machine-is-still-counting")
        (self.spare / ".local/share/tally/current").unlink()
        nothing(fail="failed=fetch-the-other-machine-could-not-count")
        (self.spare / ".local/share/tally/current").symlink_to(ROOT)
        with mock.patch.object(db, "SCHEMA_VERSION", db.SCHEMA_VERSION + 1):  # here, not there
            nothing(fail="failed=fetch-the-other-machine-runs-another-version")
        self.relay()  # nothing of all that was lost
        self.assertEqual(self.rows("SELECT SUM(input) FROM events"), [(30,)])

    def test_the_command_is_the_one_that_was_tried(self):
        self.relay()
        self.assertTrue((self.spare / "asked").read_text().startswith(
            "-T -o BatchMode=yes user@spare nice -n 10 python3 -I -B .local/share/tally/current/collect.py --hand-over="))
        self.relay(more=["--ssh-config", "/a folder/ssh_config"])
        self.assertTrue((self.spare / "asked").read_text().startswith(
            "-T -o BatchMode=yes -F /a folder/ssh_config user@spare nice "))

    def test_an_interrupted_push_goes_on(self):
        self.lose = 3
        self.relay(fail="push-network")
        self.assertEqual(self.rows("SELECT SUM(input) FROM events"), [(30,)])  # it arrived, the answer did not
        self.lose = 0
        self.relay()
        self.assertEqual((self.rows_sent()[0], self.answered()), (["claude:msg_1", "claude:msg_2"], []))
        self.relay()
        self.assertEqual(self.rows_sent(), [[], []])
        numbers = json.loads(self.rows("SELECT v FROM meta WHERE k='sent:desktop'")[0][0])
        self.assertEqual(numbers[0], 2)  # the same one for the same again, then the next, as from the machine itself

    def test_a_database_built_anew_on_either_side_loses_nothing(self):
        copied = list(db.make_event("claude:msg_1", "claude", "s", "Claude Code", "anthropic", "claude-opus-5-6",
                                    "turn", T0 + 1000, 10, 0, 0, 1))
        self.assertEqual(self.push(test_hub.batch(copied, device="laptop"))[0], 200)
        self.relay()
        before = self.counted()

        def lose():  # the whole data folder of the other machine, the program with it, and the program put back
            shutil.rmtree(self.spare / ".local/share/tally")
            (self.spare / ".local/share/tally").mkdir()
            (self.spare / ".local/share/tally/current").symlink_to(ROOT)

        lose()
        self.relay()  # counted again from the same logs
        self.assertEqual((self.rows_sent(), self.answered()), ([[], []], ["claude:msg_1", "claude:msg_2"]))
        self.assertEqual(self.counted(), before)
        lose()
        self.log.write_text(line(3, 30))  # what was counted before is in no log any more
        self.relay()
        self.assertEqual((self.rows_sent()[0], self.answered()), (["claude:msg_3"], ["claude:msg_3"]))
        self.assertEqual(self.counted(), before + [("claude:msg_3", "desktop", 30, 1)])  # nothing is taken back for that
        self.assertEqual(self.rows("SELECT title FROM sessions"), [("First name",)])
        self.mirror.unlink()  # and this side's
        self.relay()
        self.assertEqual(self.answered(), ["claude:msg_3"])  # all there is there
        self.assertEqual(self.counted(), before + [("claude:msg_3", "desktop", 30, 1)])

    def test_a_folder_listed_again_through_a_link_is_counted_once(self):
        # As on the machine this is for: a second configuration folder whose projects are the first one's.
        for link in (".claude-2/projects", ".config/claude/projects"):
            (self.spare / link).parent.mkdir(parents=True)
            (self.spare / link).symlink_to(self.spare / ".claude/projects")
        with mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.spare / ".claude-2")):
            self.relay()
        self.assertEqual(self.rows_sent()[0], ["claude:msg_1", "claude:msg_2"])
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls) FROM events"), [(30, 2)])

    def test_the_count_goes_on_when_the_connection_is_gone(self):
        code = ("import sys, time\n"
                "from tally import collect, db, ingest\n"
                "def slow(conn):\n"
                "    print(flush=True)\n"
                "    open(sys.argv[1], 'w').close()\n"
                "    time.sleep(1)\n"
                "    db.insert_events(conn, [db.make_event('late', 'codex', 's', 'Codex', 'openai', 'gpt-5', 'turn',\n"
                "                                          %d, 5, 0, 0, 0)])\n"
                "ingest.INGESTORS = (('slow', slow),)\n"
                "collect.main(['--hand-over'])\n" % T0)
        started = self.root / "started"
        env = {key: value for key, value in os.environ.items() if key != "TALLY_DATA_DIR"}
        process = subprocess.Popen([sys.executable, "-c", code, str(started)], cwd=ROOT, env={**env, "HOME": str(self.spare)},
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(process.wait)
        for _ in range(200):
            if started.exists():
                break
            SLEEP(0.05)
        self.assertTrue(started.exists())
        os.killpg(process.pid, signal.SIGKILL)  # what a server does to a session whose connection is gone
        process.wait()
        with (self.spare / ".local/share/tally/collect.lock").open("a") as lock:
            with self.assertRaises(BlockingIOError):  # it is still counting, and says so to the next run
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lock, fcntl.LOCK_EX)
        with closing(db.open_db(self.theirs)) as conn:
            self.assertEqual(conn.execute("SELECT input FROM events WHERE id='late'").fetchone()[0], 5)

    def backup(self, path):
        """A copy of a database as `sqlite3 .backup` makes it."""
        copy = self.root / ("backup-%d" % len(list(self.root.glob("backup-*"))))
        with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(copy)) as target:
            source.backup(target)
        return copy

    def put_back(self, copy, path):
        with closing(sqlite3.connect(copy)) as source, closing(sqlite3.connect(path)) as target:
            source.backup(target)

    def set_input(self, tokens, key="claude:msg_1"):
        with self.there() as conn:
            conn.execute("UPDATE events SET input=?, dirty=1 WHERE id=?", (tokens, key))

    def agree(self, expected):
        """What the other machine has, after some runs, and what the hub has."""
        self.relay()
        self.relay()
        with closing(db.open_db(self.theirs)) as conn:
            there = conn.execute("SELECT input FROM events WHERE id='claude:msg_1'").fetchone()[0]
        hub_has = self.rows("SELECT input FROM events WHERE id='claude:msg_1'")[0][0]
        self.assertEqual((there, hub_has), (expected, expected), "there, at the hub")
        self.relay()
        self.assertEqual(self.rows_sent(), [[], []])  # and then it is quiet

    def test_a_backup_put_back_there_and_as_many_changes_as_before(self):
        self.relay()
        old = self.backup(self.theirs)
        self.set_input(99)
        self.relay()
        self.put_back(old, self.theirs)
        self.set_input(5)
        self.agree(5)

    def test_a_backup_put_back_there_with_nothing_new_after_it(self):
        self.relay()
        old = self.backup(self.theirs)
        self.set_input(99)
        self.relay()
        self.put_back(old, self.theirs)
        self.agree(10)

    def test_a_backup_put_back_there_and_then_the_number_the_hub_has(self):
        self.relay()
        old = self.backup(self.theirs)
        self.set_input(99)
        self.relay()
        self.put_back(old, self.theirs)
        self.set_input(99)
        self.agree(99)
        self.set_input(7)
        self.agree(7)

    def test_a_backup_from_before_an_answer_that_was_lost(self):
        self.relay()
        self.set_input(50)
        (self.spare / "cut").touch()
        (self.spare / "dropped").touch()
        old = self.backup(self.theirs)
        self.relay(waits="cannot-reach-the-other-machine")
        (self.spare / "cut").unlink()
        (self.spare / "dropped").unlink()
        self.put_back(old, self.theirs)  # it knows the last answer that arrived, and has a change since
        self.set_input(5)
        self.agree(5)
        self.assertEqual(self.answered(), [])

    def test_a_backup_put_back_here(self):
        for between in (99, 10):  # what was there when this side's copy was made, and what is there again after it
            with self.subTest(between=between):
                self.set_input(10) if self.theirs.exists() else None
                self.relay()
                old = self.backup(self.mirror)
                self.set_input(99)
                self.relay()
                self.set_input(between)
                self.put_back(old, self.mirror)
                self.agree(between)

    def test_put_back_here_and_the_first_try_does_not_get_through(self):
        for failures in (1, 2):
            with self.subTest(failures=failures):
                if self.theirs.exists():
                    self.set_input(10)
                self.relay()
                old = self.backup(self.mirror)
                self.set_input(99)
                self.relay()
                self.set_input(10)
                self.put_back(old, self.mirror)
                real, left = self.open, [failures]

                def opened(asked, timeout):
                    if left[0]:
                        left[0] -= 1
                        raise OSError  # it does not even get there
                    return real(asked, timeout)

                with mock.patch.object(self, "open", opened):
                    # With two, the third and last try hears that the hub is ahead, and the run ends there.
                    self.relay(fail="" if failures == 1 else "push-HTTP-409")
                self.agree(10)

    def test_a_run_whose_answers_are_all_lost_sends_everything_once_more_and_then_stops(self):
        self.relay()
        self.set_input(99)
        self.lose = 3  # the hub takes it, and nothing comes back
        self.relay(fail="push-network")
        self.set_input(7)
        everything = [["claude:msg_1", "claude:msg_2"], ["s"]]
        sent = []
        for _ in range(4):
            self.relay()
            sent.append(self.rows_sent())
        self.assertEqual(sorted({x for run in sent[:2] for x in run[0]}), everything[0])
        self.assertEqual(sent[2:], [[[], []], [[], []]])
        self.assertEqual(self.rows("SELECT input FROM events WHERE id='claude:msg_1'"), [(7,)])

    def test_both_sides_put_back(self):
        self.relay()
        mine, theirs = self.backup(self.mirror), self.backup(self.theirs)
        self.set_input(99)
        self.relay()
        self.put_back(theirs, self.theirs)
        self.put_back(mine, self.mirror)
        self.agree(10)

    def test_a_backup_of_the_hub_is_made_good_from_here(self):
        self.relay()
        old = self.backup(config.DB_PATH)
        self.set_input(99)
        self.relay()
        self.put_back(old, config.DB_PATH)
        self.agree(99)

    def test_more_lost_answers_than_cursors_are_kept(self):
        self.relay()
        self.set_input(99)
        (self.spare / "dropped").touch()
        for _ in range(12):
            self.relay(waits="cannot-reach-the-other-machine")
        (self.spare / "dropped").unlink()
        self.relay()
        self.assertEqual(self.answered(), ["claude:msg_1"])  # the one it came with is still known: not everything again
        self.agree(99)

    def test_a_title_taken_back_twice_and_this_side_put_back_in_between(self):
        self.named()
        old = self.backup(self.mirror)
        self.gone("title")
        self.relay()
        with self.there() as conn:
            db.upsert_sessions(conn, [("claude", "s", "Back", "")])
        self.relay()
        self.gone("title")
        self.put_back(old, self.mirror)
        for _ in range(3):
            self.relay()
        self.assertEqual(self.names(), ("", "/work/spare"))

    def named(self):
        """A session with a title and a folder, there and at the hub."""
        self.relay()
        self.assertEqual(self.names(), ("First name", "/work/spare"))

    def names(self):
        return self.rows("SELECT title, project FROM sessions")[0]

    def gone(self, *columns):
        with self.there() as conn:
            for column in columns:
                db.take_back(conn, column, "source=?", ("claude",))

    def test_a_title_and_a_folder_taken_back_together_arrive(self):
        self.named()
        self.gone("title", "project")
        self.relay()
        self.assertEqual(self.names(), ("", ""))
        self.relay()
        self.assertEqual(self.rows_sent(), [[], []])

    def test_one_taken_back_after_the_other_could_not_be_sent(self):
        self.named()
        self.gone("title")
        with mock.patch.object(hub, "store_push", side_effect=OSError):
            self.relay(fail="push-HTTP-500")
        self.gone("project")
        self.relay()
        self.assertEqual(self.names(), ("", ""))

    def test_what_waits_to_be_taken_back_outlives_a_database_built_anew_there(self):
        self.named()
        self.gone("title", "project")
        with mock.patch.object(hub, "store_push", side_effect=OSError):
            self.relay(fail="push-HTTP-500")
        for suffix in ("", "-wal", "-shm"):
            Path(str(self.theirs) + suffix).unlink(missing_ok=True)
        self.log.write_text(line(1, 10) + line(2, 20))  # read again, with no title this time
        with self.subTest("the title"):
            self.relay()
            self.assertEqual(self.names()[0], "")

    def test_a_title_that_is_there_again(self):
        self.named()
        self.gone("title", "project")
        self.relay()
        with self.there() as conn:
            db.upsert_sessions(conn, [("claude", "s", "Back", "")])
        self.relay()
        self.assertEqual(self.names(), ("Back", ""))
        self.relay()
        self.assertEqual(self.rows_sent(), [[], []])

    def test_an_answer_that_is_too_large_is_not_taken(self):
        def nothing():
            self.assertEqual(self.relay(fail="failed=fetch-the-answer-from-the-other-machine-is-too-large"), [])
            self.assertEqual(self.rows("SELECT COUNT(*) FROM devices"), [(0,)])

        for limit, value in (("PACKED", 100), ("UNPACKED", 300), ("LINES", 3)):
            with self.subTest(limit), mock.patch.object(relay, limit, value, create=True):
                nothing()
        with mock.patch.object(relay, "PACKED", 10**6, create=True):
            (self.spare / "endless").touch()  # it is stopped as soon as it is too much, not when the time is up
            start = time.monotonic()
            nothing()
            self.assertLess(time.monotonic() - start, 30)
            (self.spare / "endless").unlink()
        self.relay()
        self.assertEqual(self.rows("SELECT SUM(input) FROM events"), [(30,)])

    def test_a_host_is_no_option_of_ssh(self):
        for wrong in ("-oProxyCommand=true", "a b", "a;b", ""):
            with self.subTest(wrong), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                collect.main(["--push", "https://hub.invalid", "--device", "desktop", "--from=" + wrong])


if __name__ == "__main__":
    unittest.main()
