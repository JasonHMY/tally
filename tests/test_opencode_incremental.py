"""Incremental OpenCode ingestion tests (time_updated cursors on modern schema)."""

import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tally import db
from tally.ingest import opencode


def _assistant_data(output=10, created=1797000000000):
    return json.dumps({
        "role": "assistant",
        "model": {"id": "big-pickle", "providerID": "opencode"},
        "time": {"created": created, "firstToken": created + 100, "completed": created + 500},
        "tokens": {"input": 100, "output": output, "reasoning": 0, "cache": {"read": 1000, "write": 0}},
    })


class TestOpenCodeIncremental(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "tv.db"
        db.init_db(self.db_path)
        self.oc_db = self.root / "opencode.db"
        sc = sqlite3.connect(str(self.oc_db))
        sc.execute(
            "CREATE TABLE session_v2 (id TEXT PRIMARY KEY, title TEXT, directory TEXT, model TEXT, "
            "tokens_input INT, tokens_output INT, tokens_reasoning INT, tokens_cache_read INT, "
            "tokens_cache_write INT, time_created INT, time_updated INT)"
        )
        sc.execute(
            "CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, "
            "time_created INT, time_updated INT, data TEXT)"
        )
        sc.execute(
            "INSERT INTO session_v2 VALUES ('s1', 'Active', '/workspace/app', '{}', 0, 0, 0, 0, 0, 1797000000000, 1797000000000)"
        )
        sc.execute(
            "INSERT INTO session_message VALUES ('m1', 's1', 'assistant', 1797000000000, 1797000000000, ?)",
            (_assistant_data(10),),
        )
        sc.commit()
        sc.close()
        self.conn = db.open_db(self.db_path)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _events(self):
        return {r["id"]: dict(r) for r in self.conn.execute("SELECT * FROM events WHERE source='opencode'")}

    def test_incremental_updates_messages_sessions_and_fallbacks(self):
        res = opencode.ingest(self.conn, db_path=self.oc_db)
        self.conn.commit()
        self.assertEqual(res["events"], 1)
        self.assertEqual(self._events()["opencode:msg:m1"]["output"], 10)

        sc = sqlite3.connect(str(self.oc_db))
        # Finish m1 (output grows) and add a session that only has summary totals.
        sc.execute(
            "UPDATE session_message SET data=?, time_updated=? WHERE id='m1'",
            (_assistant_data(40), 1797000001000),
        )
        sc.execute(
            "INSERT INTO session_v2 VALUES ('s2', 'Fallback', '/workspace/app', '{\"id\":\"beam\",\"providerID\":\"opencode\"}', "
            "100, 50, 0, 200, 0, 1797000002000, 1797000002000)"
        )
        sc.execute(
            "INSERT INTO session_message VALUES ('m2', 's2', 'assistant', 1797000002000, 1797000002000, ?)",
            (_assistant_data(15, 1797000002000),),
        )
        # Make s2 fallback-only so we can verify fallback lifecycle: drop message row m2,
        # then add a real message later.
        sc.execute("DELETE FROM session_message WHERE id='m2'")
        sc.execute(
            "UPDATE session_v2 SET tokens_cache_write=0, time_updated=? WHERE id='s2'",
            (1797000003000,),
        )
        sc.commit()
        sc.close()

        before = self.conn.total_changes
        opencode.ingest(self.conn, db_path=self.oc_db)
        self.conn.commit()
        self.assertLess(self.conn.total_changes - before, 20)
        rows = self._events()
        self.assertEqual(rows["opencode:msg:m1"]["output"], 40)
        self.assertEqual(rows["opencode:s2"]["kind"], "session")
        self.assertEqual(rows["opencode:s2"]["output"], 50)

        sc = sqlite3.connect(str(self.oc_db))
        # s2 gains a real message -> stale fallback event must be removed.
        sc.execute(
            "INSERT INTO session_message VALUES ('m2', 's2', 'assistant', 1797000004000, 1797000004000, ?)",
            (_assistant_data(15, 1797000004000),),
        )
        sc.execute("UPDATE session_v2 SET time_updated=? WHERE id='s2'", (1797000004000,))
        sc.commit()
        sc.close()

        opencode.ingest(self.conn, db_path=self.oc_db)
        self.conn.commit()
        rows = self._events()
        self.assertNotIn("opencode:s2", rows)
        self.assertEqual(rows["opencode:msg:m2"]["output"], 15)

        # A session moving into a DS Bot temp dir must drop its events.
        sc = sqlite3.connect(str(self.oc_db))
        sc.execute(
            "UPDATE session_v2 SET directory='/private/tmp/dsb-test-x', time_updated=? WHERE id='s1'",
            (1797000005000,),
        )
        sc.commit()
        sc.close()

        opencode.ingest(self.conn, db_path=self.oc_db)
        self.conn.commit()
        self.assertNotIn("opencode:msg:m1", self._events())

        # Source row deletion lowers counts -> full reconcile removes stale event.
        sc = sqlite3.connect(str(self.oc_db))
        sc.execute("DELETE FROM session_message WHERE id='m2'")
        sc.commit()
        sc.close()

        opencode.ingest(self.conn, db_path=self.oc_db)
        self.conn.commit()
        self.assertEqual(set(self._events()), {"opencode:s2"})

    def test_unchanged_signature_is_noop(self):
        opencode.ingest(self.conn, db_path=self.oc_db)
        self.conn.commit()
        before = self.conn.total_changes
        res = opencode.ingest(self.conn, db_path=self.oc_db)
        self.conn.commit()
        self.assertEqual(res["events"], 0)
        self.assertEqual(self.conn.total_changes - before, 0)

    def test_switching_source_db_does_not_reuse_stale_cursor(self):
        opencode.ingest(self.conn, db_path=self.oc_db)
        self.conn.commit()
        other = self.root / "other.db"
        sc = sqlite3.connect(str(other))
        sc.execute(
            "CREATE TABLE session_v2 (id TEXT PRIMARY KEY, title TEXT, directory TEXT, model TEXT, "
            "tokens_input INT, tokens_output INT, tokens_reasoning INT, tokens_cache_read INT, "
            "tokens_cache_write INT, time_created INT, time_updated INT)"
        )
        sc.execute(
            "CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, "
            "time_created INT, time_updated INT, data TEXT)"
        )
        sc.execute(
            "INSERT INTO session_v2 VALUES ('o1', 'Other', '/workspace/other', '{}', 0, 0, 0, 0, 0, 1797000000000, 1797000000000)"
        )
        sc.execute(
            "INSERT INTO session_message VALUES ('om1', 'o1', 'assistant', 1797000000000, 1797000000000, ?)",
            (_assistant_data(5),),
        )
        sc.commit()
        sc.close()

        opencode.ingest(self.conn, db_path=other)
        self.conn.commit()
        rows = self._events()
        self.assertEqual(set(rows), {"opencode:msg:om1"})

    @unittest.skipUnless(os.name == "posix" and os.geteuid(), "root and Windows may write there all the same")
    def test_a_folder_that_may_only_be_read(self):
        """As in the App Store's sandbox: SQLite cannot put its two files next to a database that was left closed."""
        folder = self.root / "opencode"
        folder.mkdir()
        self.oc_db = Path(shutil.copy(self.oc_db, folder))
        sc = sqlite3.connect(str(self.oc_db))
        sc.execute("PRAGMA journal_mode=WAL")
        sc.close()
        folder.chmod(0o555)
        try:
            opencode.ingest(self.conn, db_path=self.oc_db)
        finally:
            folder.chmod(0o755)
        self.assertEqual(self._events()["opencode:msg:m1"]["output"], 10)


if __name__ == "__main__":
    unittest.main()
