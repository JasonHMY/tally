"""The first reading of many logs: the numbers can be seen from the start, and an end on the way changes nothing in what comes out."""

import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from tally import config, db, ingest
from tally.ingest import claude, codex, utils

NAMES = ["01900000-1111-7000-8000-%012d" % n for n in range(9)]


def line(**one):
    return json.dumps(one) + "\n"


def at(hour, second):
    return "2026-12-%02dT%02d:00:%02dZ" % (1 + hour // 24, hour % 24, second)


def count(hour, second, total, last, **more):
    usage = lambda n: {"input_tokens": n, "cached_input_tokens": n // 2, "output_tokens": 3}
    return line(timestamp=at(hour, second), ordinal=second, type="event_msg", payload={
        "type": "token_count", "info": {"total_token_usage": usage(total), "last_token_usage": usage(last)}, **more})


def codex_logs(home):
    """Two sessions, a fork of each that begins with a copy, a session of DS Bot in two files, and what the plan had left."""
    left = {"rate_limits": {"limit_id": "codex", "primary": {"used_percent": 40, "window_minutes": 300, "resets_at": 1796100000}}}
    own = lambda n, hour, **more: count(hour, 1, 100 + n, 100 + n, **more) + count(hour, 2, 300 + n, 200)
    meta = lambda n, hour, **more: line(timestamp=at(hour, 0), type="session_meta", payload={"id": NAMES[n], "cwd": "/work/p%d" % n, **more})
    files = [
        (0, meta(0, 0) + own(0, 0, **left)),
        (1, meta(1, 1) + own(1, 1)),
        (2, meta(2, 2, forked_from_id=NAMES[0]) + own(0, 0) + count(2, 3, 350, 50)),
        (3, meta(3, 3, originator="ds-bot") + own(3, 3)),
        (3, own(3, 4)),
        (4, meta(4, 5, forked_from_id=NAMES[1]) + own(1, 1) + count(5, 4, 999, 60)),
        (5, meta(5, 6) + own(5, 6)),
    ]
    for hour, (n, text) in enumerate(files):
        path = home / "sessions" / ("rollout-2026-12-01T%02d-00-00-%s.jsonl" % (hour, NAMES[n]))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def claude_logs(home):
    """Sessions that go on from another one and are named after it, whichever is read first."""
    def answer(key, session, second, output, **more):
        return line(type="assistant", sessionId=session, timestamp=at(0, second), cwd="/work", message={
            "id": key, "model": "claude-opus-5-6", "usage": {"input_tokens": 5, "output_tokens": output}}, **more)
    files = {
        "a": answer("m", "a", 9, 20, forkedFrom={"sessionId": "p"}) + answer("one", "a", 20, 4),
        "b": answer("two", "b", 21, 5),
        "k": answer("m", "k", 9, 30, forkedFrom={"sessionId": "a"}) + answer("three", "k", 22, 6),
        "p": line(type="custom-title", sessionId="p", customTitle="The first") + answer("m", "p", 5, 10) + answer("m", "p", 9, 20),
        "z": answer("four", "z", 23, 7),
    }
    (home / "p").mkdir(parents=True)
    for name, text in files.items():
        (home / "p" / (name + ".jsonl")).write_text(text)


class FirstNumbers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        codex_logs(self.root / "codex")
        claude_logs(self.root / "claude")
        self.readers = {
            "codex": (codex, lambda conn: codex.ingest(conn, codex_root=self.root / "codex"), 7),
            "claude": (claude, lambda conn: claude.ingest(conn, self.root / "claude"), 5),
        }

    def read(self, name, path):
        with mock.patch.object(ingest, "INGESTORS", ((name, self.readers[name][1]),)), \
                mock.patch.multiple(config, DATA=self.root, DB_PATH=path):
            self.assertEqual(ingest.ensure_fresh(force=True, db_path=path), [])

    def base(self, name):
        path = self.root / name
        db.init_db(path)
        return path

    def rows(self, path):
        with closing(db.open_db(path)) as conn:
            return {table: [tuple(row) for row in conn.execute("SELECT * FROM %s ORDER BY 1, 2" % table)] for table in ("events", "sessions", "meta")}

    def seen(self, name, step):
        """How many calls the page can show each time a file is opened, by a clock that goes on so much between two looks at it."""
        module, _, _ = self.readers[name]
        path, found, now = self.base("%s-%s.db" % (name, step)), [], [0.0]

        class Looking(module.LineScan):
            def __init__(scan, *args):
                with closing(db.open_db(path)) as conn:
                    found.append(conn.execute("SELECT count(*) FROM events WHERE calls>0").fetchone()[0])
                super().__init__(*args)

        def clock():
            now[0] += step
            return now[0]
        with mock.patch.object(utils.Pace, "clock", staticmethod(clock)), mock.patch.object(module, "_rewritten", lambda *_: False, create=True), \
                mock.patch.object(module, "LineScan", Looking):
            self.read(name, path)
        return found

    def test_the_first_file_can_be_seen_at_once(self):
        for name in self.readers:
            with self.subTest(name):
                found = self.seen(name, 0.0)
                self.assertEqual(found[0], 0)
                self.assertGreater(found[1], 0)
                self.assertEqual(len(set(found[1:])), 1, "not each file on its own: that takes long where there are many")

    def test_and_then_what_a_second_brings(self):
        for name in self.readers:
            with self.subTest(name):
                found = self.seen(name, 1.0)
                self.assertGreater(len(set(found)), 3, found)
                self.assertEqual(found, sorted(found))

    def test_an_end_on_the_way_changes_no_row(self):
        for name, (module, _, files) in self.readers.items():
            whole = self.base(name + "-whole.db")
            self.read(name, whole)
            self.read(name, whole)  # what is left out for good is taken out the next time
            whole = self.rows(whole)
            for end in range(1, files):
                with self.subTest(name, end=end):
                    path, opened = self.base("%s-%d.db" % (name, end)), [0]

                    class Ending(module.LineScan):
                        def __iter__(scan):
                            opened[0] += 1
                            if opened[0] > end:
                                raise KeyboardInterrupt
                            return super().__iter__()
                    with mock.patch.object(utils.Pace, "EVERY", 0), mock.patch.object(module, "LineScan", Ending), self.assertRaises(KeyboardInterrupt):
                        self.read(name, path)
                    self.assertTrue(self.rows(path)["events"], "something was kept")
                    self.read(name, path)
                    self.read(name, path)
                    self.assertEqual(self.rows(path), whole)

    def test_what_is_read_now_has_a_name(self):
        now, heard = [0.0], []

        def slow(conn):
            heard.append(ingest.reading())  # it may still be looking
            now[0] += 0.6
            heard.append(ingest.reading())
        with mock.patch.object(ingest, "clock", lambda: now[0]), mock.patch.object(ingest, "INGESTORS", (("codex", slow), ("ledger", slow))):
            self.assertEqual(ingest.reading(), "")
            ingest.ensure_fresh(force=True, db_path=self.base("named.db"))
            self.assertEqual(ingest.reading(), "")
        self.assertEqual(heard, ["", "Codex", "", ""])  # the ledger is no tool


if __name__ == "__main__":
    unittest.main()
