"""Another tool's database is read without leaving a file in its folder, holding it, or waiting for it."""

import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tally import db, ingest


class TestForeignSqlite(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "theirs"
        self.folder.mkdir()
        self.path = self.folder / "x.db"

    def owner(self, mode="WAL", rows=(1,)):
        con = sqlite3.connect(self.path, timeout=0)
        con.execute("PRAGMA journal_mode=" + mode)
        con.execute("CREATE TABLE t (n)")
        con.executemany("INSERT INTO t VALUES (?)", [(n,) for n in rows])
        con.commit()
        self.addCleanup(con.close)
        return con

    def read(self, path=None):
        src = db.readonly_sqlite(path or self.path, timeout=5)
        try:
            return [r["n"] for r in src.execute("SELECT n FROM t ORDER BY n")]
        finally:
            src.close()

    def names(self):
        return sorted(os.listdir(self.folder))

    def test_a_tool_that_has_quit_gets_no_new_file(self):
        self.owner().close()
        self.assertEqual(self.names(), ["x.db"])
        self.assertEqual(self.read(), [1])
        self.assertEqual(self.names(), ["x.db"])

    def test_a_running_tool_is_read_to_its_last_commit_and_goes_on_writing(self):
        owner = self.owner()
        before = self.names()
        src = db.readonly_sqlite(self.path)
        self.assertEqual(src.execute("SELECT n FROM t").fetchone()["n"], 1)
        owner.execute("INSERT INTO t VALUES (2)")
        owner.commit()
        src.close()
        self.assertEqual(self.read(), [1, 2])
        self.assertEqual(self.names(), before)

    def test_a_log_left_without_its_index_is_read_from_a_copy(self):
        self.owner(rows=(1, 2))
        away = self.folder.parent / "away"
        away.mkdir()
        for name in ("x.db", "x.db-wal"):
            shutil.copy(self.folder / name, away / name)
        self.assertEqual(self.read(away / "x.db"), [1, 2])
        self.assertEqual(sorted(os.listdir(away)), ["x.db", "x.db-wal"])

    def test_a_writer_that_holds_the_database_keeps_nobody_waiting(self):
        owner = self.owner(mode="DELETE")
        owner.execute("BEGIN EXCLUSIVE")
        owner.execute("INSERT INTO t VALUES (2)")
        start = time.monotonic()
        self.assertEqual(self.read(), [1])
        self.assertLess(time.monotonic() - start, 1)
        owner.commit()  # nothing of ours is in the way
        self.assertEqual(self.read(), [1, 2])

    def test_one_that_keeps_changing_is_left_for_the_next_run(self):
        self.owner().close()
        turn = iter(range(10**6))
        start = time.monotonic()
        with mock.patch.object(db, "_signature", lambda path: next(turn)), self.assertRaises(sqlite3.OperationalError):
            self.read()
        self.assertLess(time.monotonic() - start, 1)

    def test_the_copy_is_thrown_away(self):
        self.owner().close()
        src = db.readonly_sqlite(self.path)
        copy = Path(src.execute("PRAGMA database_list").fetchone()["file"])
        self.assertNotEqual(copy.parent.resolve(), self.folder.resolve())
        src.close()
        self.assertFalse(copy.parent.exists())

    def test_a_copy_left_by_a_run_that_was_killed_is_removed_at_the_next(self):
        self.owner().close()
        tmp = self.folder.parent / "tmp"
        tmp.mkdir()
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        with mock.patch.object(tempfile, "tempdir", str(tmp)):
            src = db.readonly_sqlite(self.path)  # a copy this run is still reading
            mine = Path(src.execute("PRAGMA database_list").fetchone()["file"]).parent.name
            (tmp / ("tally_db_%d_left" % gone.pid)).mkdir()
            (tmp / ("tally_db_%d_left" % gone.pid) / "copy.db").write_bytes(b"theirs")
            (tmp / ("tally_db_%d_left" % gone.pid) / "copy.db.tmp-journal").write_bytes(b"theirs")
            (tmp / "another").mkdir()
            other = tmp / ("tally_db_%d_notes" % gone.pid)  # somebody else's folder with such a name
            other.mkdir()
            (other / "copy.db").write_bytes(b"x")
            (other / "notes.txt").write_text("mine")
            db.init_db(self.folder.parent / "tally.db")
            with mock.patch.object(ingest, "INGESTORS", ()):
                ingest.ensure_fresh(force=True, db_path=self.folder.parent / "tally.db")
            self.assertEqual(sorted(os.listdir(tmp)), sorted([mine, "another", other.name]))
            self.assertEqual(sorted(os.listdir(other)), ["copy.db", "notes.txt"])
            src.close()

    def test_every_reader_makes_its_copies_where_the_sweep_finds_them(self):
        for path in (Path(db.__file__).parent / "ingest").glob("*.py"):
            text = path.read_text(encoding="utf-8")
            made = re.findall(r"(?:mkdtemp|TemporaryDirectory|mkstemp|NamedTemporaryFile)\(([^\n]*)", text)
            self.assertEqual([x for x in made if not x.startswith("prefix=COPY_PREFIX % os.getpid())")], [], path.name)
            self.assertEqual(text.count('Path(td) / "copy.db"'), len(made), path.name)


if __name__ == "__main__":
    unittest.main()
