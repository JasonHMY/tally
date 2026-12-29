"""How often the collector runs (tally/due.py) and what a frequent run sends. No test waits: the clock is turned."""

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tally import config, db

if os.name != "posix":
    raise unittest.SkipTest("The collector uses flock on macOS and Linux")

import fcntl
from tally import collect, due
from tests import test_collect

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000.0


class Clock:
    """In place of the `time` module: sleeping only turns it on."""

    def __init__(self):
        self.now, self.up, self.slept = NOW, 1000.0, []
        self.then = None  # what happens at the next sleep

    def time(self):
        return self.now

    def monotonic(self):
        return self.up

    def pass_(self, seconds):
        self.now += seconds
        self.up += seconds

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.pass_(seconds)
        if self.then:
            then, self.then = self.then, None
            then()


class TestWhenDue(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.clock = Clock()
        self.rounds = []  # when each began
        self.every, self.takes = 600, 1
        for patch in (mock.patch.object(config, "DATA", self.root), mock.patch.object(due, "time", self.clock),
                      mock.patch.object(collect, "main", self.round)):
            patch.start()
            self.addCleanup(patch.stop)

    def round(self, argv):
        self.rounds.append(self.clock.now - NOW)
        self.clock.pass_(self.takes)
        due.note(self.root, self.clock.now, self.clock.now + self.every - self.takes)
        return 0

    def due_in(self, seconds):
        due.note(self.root, self.clock.now, self.clock.now + seconds)

    def start(self):
        return due.main(["--push", "https://example.invalid", "--device", "laptop", "--when-due"])

    def test_what_the_file_says(self):
        self.assertEqual(due.left(self.root), 0)  # there is none
        self.due_in(100)
        self.assertEqual(due.left(self.root), 100)
        for wrong in ("", "{", "[]", "null", '{"at": 1}', '{"at": "x", "next": "y"}', '{"at": NaN, "next": NaN}',
                      '{"at": %f, "next": Infinity}' % NOW, '{"at": %f, "next": %f}' % (NOW, NOW - 1),
                      '{"at": %f, "next": %f}' % (NOW, NOW + 10**6)):
            (self.root / due.NAME).write_text(wrong)
            self.assertEqual(due.left(self.root), 0, wrong)
        (self.root / due.NAME).write_bytes(b"\xff\xfe\x00")
        self.assertEqual(due.left(self.root), 0)

    def test_a_clock_that_is_set_or_has_slept_does_not_make_it_wait(self):
        self.due_in(600)
        self.clock.now -= 3600  # set back
        self.assertEqual(due.left(self.root), 0)
        self.clock.now += 3600 + 100_000  # woken the next day
        self.assertEqual(due.left(self.root), 0)

    def test_a_run_that_is_far_off_ends_at_once(self):
        self.due_in(600)
        self.assertEqual(self.start(), 0)
        self.assertEqual((self.rounds, self.clock.slept), ([], []))

    def test_one_that_is_near_is_waited_for_to_the_second(self):
        self.due_in(41)
        self.assertEqual(self.start(), 0)
        self.assertEqual(self.rounds, [41])
        self.assertEqual(sum(self.clock.slept), 41)
        self.assertLessEqual(max(self.clock.slept), due.STEP)

    def test_a_short_interval_goes_on_in_one_process_for_an_hour_at_most(self):
        self.every = 37
        self.assertEqual(self.start(), 0)
        self.assertEqual(self.rounds[:4], [0, 37, 74, 111])
        self.assertTrue(3600 <= self.rounds[-1] + self.takes < 3600 + 37 + 1, self.rounds[-1])

    def test_one_that_wakes_or_has_its_clock_set_while_it_waits_runs_at_once(self):
        for jump in (50_000, -50_000):
            self.rounds.clear()
            self.clock.slept.clear()
            self.due_in(60)
            began = self.clock.now
            self.clock.then = lambda: setattr(self.clock, "now", self.clock.now + jump)
            self.assertEqual(self.start(), 0)
            self.assertEqual((len(self.rounds), len(self.clock.slept)), (1, 1), jump)
            self.clock.now = began + 1000

    def test_a_round_that_noted_nothing_is_not_run_again_at_once(self):
        # Another run has the data folder, so this one did nothing: the next start of the job tries again.
        with mock.patch.object(collect, "main", lambda argv: self.rounds.append(0) or 0):
            self.assertEqual(self.start(), 0)
        self.assertEqual(self.rounds, [0])

    def test_one_waits_and_no_second(self):
        with (self.root / "next-run.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.start(), 0)
        self.assertEqual(self.rounds, [])

    def test_the_job_that_sends_for_another_machine_has_a_time_of_its_own(self):
        self.due_in(600)  # this machine's own is not due
        due.main(["--push", "https://example.invalid", "--device", "spare", "--from", "user@host", "--when-due"])
        self.assertEqual(self.rounds, [0])

    def test_what_is_not_due_loads_none_of_the_large_parts(self):
        (self.root / due.NAME).write_text(json.dumps({"at": 0, "next": 1}))
        ask = ("import atexit, runpy, sys\n"
               "atexit.register(lambda: print(sorted(m for m in sys.modules if m.startswith(('tally', 'sqlite3')))))\n"
               "sys.argv = [%r, '--push', 'https://example.invalid', '--device', 'laptop', '--when-due']\n"
               "sys.path.insert(0, %r)\n"
               "import time\nfrom tally import due\ndue.note(__import__('pathlib').Path(%r), time.time(), time.time() + 600)\n"
               "runpy.run_path(sys.argv[0], run_name='__main__')\n") % (str(ROOT / "collect.py"), str(ROOT), str(self.root))
        done = subprocess.run([sys.executable, "-I", "-B", "-c", ask], env={"HOME": str(self.root), "TALLY_DATA_DIR": str(self.root)},
                              capture_output=True, text=True, timeout=30, check=True)
        self.assertEqual(done.stdout.strip(), "['tally', 'tally.config', 'tally.due']", done.stderr)


class TestPace(unittest.TestCase):
    """The collector against a hub that only notes what it is sent."""

    setUp_collect = test_collect.TestCollect.setUp
    hub = test_collect.TestCollect.hub

    def setUp(self):
        self.setUp_collect()
        self.clock = Clock()
        self.takes = 1  # how long reading the logs takes

        def read():
            self.clock.pass_(self.takes)
            return []

        for patch in (mock.patch.object(collect, "time", self.clock), mock.patch.object(collect, "_ingest", read)):
            patch.start()
            self.addCleanup(patch.stop)
        self.hub()
        self.bodies, self.said = [], {}
        self.status = lambda body: self.bodies.append(body) or (dict(self.said) if self.said else 200)

    def run_(self, *more, fail=False):
        self.conn.commit()
        output = __import__("io").StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = collect.main(["--push", self.url, "--device", "laptop", *more])
        self.assertEqual(code, int(fail), output.getvalue())

    def paced(self, after=0, **kwargs):
        """A round of the job, `after` seconds from the last one. What it sent."""
        self.clock.pass_(after)
        self.bodies.clear()
        self.run_("--when-due", **kwargs)
        return ["limits" if "limits" in body else "calls" if body["events"] else "alive" for body in self.bodies]

    def left(self):
        with mock.patch.object(due, "time", self.clock):
            return round(due.left(self.root))

    def test_the_hub_says_how_often(self):
        self.run_()
        self.assertEqual(self.left(), 600 - 1)  # from when the round began
        for said, every in ((180, 180), (30, 30), (3600, 3600), (None, 600), (90, 90), (5, 600), ("90", 600)):
            self.said = {} if said is None else {"refresh": said}
            self.run_()
            self.assertEqual(self.left(), every - 1, said)
        self.said = {"refresh": 90}
        self.run_()
        self.status = lambda body: 503  # no answer: what was heard last stays
        self.run_(fail=True)
        self.assertEqual(self.left(), 90 - 1 - 3)  # three tries, one and two seconds apart

    def test_a_round_is_followed_by_three_times_its_length_of_rest(self):
        self.said, self.takes = {"refresh": 30}, 25
        self.run_()
        self.assertEqual(self.left(), 75)  # 100 from start to start
        self.status = lambda body: 400  # also when it fails
        db.insert_events(self.conn, [test_collect.event(1)])
        self.run_(fail=True)
        self.assertEqual(self.left(), 75)

    def test_a_round_that_is_cut_off_is_not_started_again_at_once(self):
        self.said = {"refresh": 120}
        self.run_()

        def killed():
            raise KeyboardInterrupt

        with mock.patch.object(collect, "_ingest", killed):
            for said, rest in ((120, 600), (30, 600), (3600, 3600)):
                self.said = {"refresh": said}
                self.status = lambda body: dict(self.said)
                with mock.patch.object(collect, "_ingest", lambda: []):
                    self.run_()
                for _ in range(3):  # killed again and again, a while apart
                    self.clock.pass_(59)
                    with self.assertRaises(KeyboardInterrupt):
                        self.run_()
                    self.assertEqual(self.left(), rest, said)

    def test_with_nothing_new_it_says_it_is_there_every_ten_minutes(self):
        self.said, self.takes = {"refresh": 30}, 0
        self.assertEqual(self.paced(), ["alive"])
        sent = [self.paced(30) for _ in range(60)]  # half an hour
        self.assertEqual([n for n, what in enumerate(sent, 1) if what], [20, 40, 60])
        db.insert_events(self.conn, [test_collect.event(1)])
        self.assertEqual(self.paced(30), ["calls"])  # what is new goes at once
        self.assertEqual(self.paced(30), [])
        self.clock.now -= 100_000  # set back
        self.assertEqual(self.paced(), ["alive"])

    def test_every_ten_minutes_is_as_it_was(self):
        for _ in range(3):
            self.assertEqual(self.paced(599), ["alive"])

    def test_a_run_by_hand_always_asks_the_hub(self):
        self.said = {"refresh": 30}
        self.paced()
        self.bodies.clear()
        self.run_()
        self.assertEqual(len(self.bodies), 1)

    def test_limits_go_when_they_have_changed(self):
        window = {"scope": "", "minutes": 300, "used": 10.0, "resets": None}
        plan = lambda used=10.0, at=1000: [{"provider": "openai", "name": "Codex", "plan": "Pro", "at": at,
                                            "windows": [dict(window, used=used)]}]
        self.said = {"refresh": 30}
        self.limits = plan()
        self.assertEqual(self.paced(), ["alive", "limits"])
        self.assertEqual(self.paced(30), [])
        self.limits = plan(at=1000 + 60_000)  # read again a minute later, the same numbers
        self.assertEqual(self.paced(30), [])
        self.limits = plan(at=1000 + 600_000)  # the page says when it was read, and drops what is an hour old
        self.assertEqual(self.paced(30), ["limits"])
        self.limits = plan(11.0, 1000 + 600_000)
        self.assertEqual(self.paced(30), ["limits"])
        self.assertEqual(self.paced(30), [])
        # A hub that keeps this machine's calls under another name has lost some: it is told again.
        self.said = {"refresh": 30, "copies": "another", "after": 0}
        db.insert_events(self.conn, [test_collect.event(1)])
        self.assertIn("limits", self.paced(30))
        self.limits = []
        self.said = {"refresh": 30}
        self.assertEqual(self.paced(30), ["limits"])
        self.assertEqual(self.paced(30), [])

    def plan(self):
        window = {"scope": "", "minutes": 300, "used": 10.0, "resets": None}
        return [{"provider": "openai", "name": "Codex", "plan": "Pro", "at": 1000, "windows": [window]}]

    def told(self):
        return [body["limits"] for body in self.bodies if "limits" in body]

    def test_limits_whose_answer_is_lost_are_sent_again(self):
        self.said, self.limits = {"refresh": 30}, self.plan()
        self.assertEqual(self.paced(), ["alive", "limits"])
        self.limits = []  # the files are gone for a moment, the hub takes that, and no answer arrives
        heard, self.status = self.status, lambda body: self.bodies.append(body) or "lost"
        self.paced(30, fail=True)
        self.status, self.limits = heard, self.plan()  # they are back, as they were
        self.assertEqual(self.paced(30), ["limits"])
        self.assertEqual(self.told(), [self.plan()])
        self.assertEqual(self.paced(30), [])

    def test_after_an_older_version_has_sent_the_limits_are_sent_again(self):
        self.said, self.limits = {"refresh": 30}, self.plan()
        self.paced()
        with self.conn:  # it counts its requests and notes whether it told of limits, and knows nothing else
            db.meta_set(self.conn, "sent", int(db.meta_get(self.conn, "sent")) + 1)
            db.meta_set(self.conn, "limits_sent", 0)
        self.assertEqual(self.paced(30), ["limits"])
        self.assertEqual(self.paced(30), [])

    def test_limits_taken_back_are_taken_back_again_from_a_hub_that_was_put_back(self):
        self.said, self.limits = {"refresh": 30}, self.plan()
        self.paced()
        self.limits = []
        self.assertEqual(self.paced(30), ["limits"])
        self.assertEqual(self.paced(30), [])
        self.said, self.unread = {"refresh": 30, "copies": "another", "after": 0}, True  # a file cannot be read just now
        db.insert_events(self.conn, [test_collect.event(1)])
        self.assertNotIn("limits", self.paced(30))
        self.said, self.unread = {"refresh": 30}, False
        self.assertEqual(self.paced(30), ["limits"])
        self.assertEqual(self.told(), [[]])
        self.assertEqual(self.paced(30), [])

    def test_a_machine_that_never_had_limits_says_nothing_of_them(self):
        self.said = {"refresh": 30}
        self.assertEqual(self.paced(), ["alive"])  # a hub from before the key would refuse it
        self.bodies.clear()
        self.run_()
        self.assertEqual(self.told(), [])


if __name__ == "__main__":
    unittest.main()
