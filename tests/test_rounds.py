"""What a round does not do again: it may run every half minute."""

import gzip
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from tally import config, db, relay
from tally.ingest import antigravity, claude
from tally.ingest.utils import is_dsbot_temp_dir


class TestNamesOfModels(unittest.TestCase):
    """init_db brings old names of models up to date. That goes through the whole table: only when the rules changed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = mock.patch.multiple(config, DB_PATH=self.root / "tally.db", USER_PRICES_PATH=self.root / "prices.local.json")
        cfg.start()
        self.addCleanup(cfg.stop)
        self.addCleanup(setattr, config, "_PRICES_SIG", None)
        db.init_db()

    def add(self, key, model="Claude Opus 5.6 (High)"):
        with closing(db.open_db()) as conn, conn:
            row = list(db.make_event(key, "claude", "s", "Claude Code", "anthropic", "x", "turn", 1735689600000, 1, 0, 0, 1))
            row[5] = model  # as an older version wrote it
            conn.execute(db.INSERT_SQL, row)

    def models(self):
        with closing(db.open_db()) as conn:
            return dict(conn.execute("SELECT id, model FROM events").fetchall())

    def test_the_table_is_gone_through_once_until_something_changes(self):
        self.add("a")
        db.init_db()
        self.assertEqual(self.models()["a"], "claude-opus-5-6")
        self.add("b")
        db.init_db()
        self.assertEqual(self.models()["b"], "Claude Opus 5.6 (High)")
        config.USER_PRICES_PATH.write_text('{"models": {}}', encoding="utf-8")  # a price was changed
        db.init_db()
        self.assertEqual(self.models()["b"], "claude-opus-5-6")
        self.add("c")
        with mock.patch.object(config, "VERSION", "999"):  # another version of the program
            db.init_db()
        self.assertEqual(self.models()["c"], "claude-opus-5-6")

    def test_after_an_older_version_has_sent_the_names_are_gone_through_once(self):
        def meta(**values):
            with closing(db.open_db()) as conn, conn:
                for key, value in values.items():
                    db.meta_set(conn, key, value)

        meta(sent=5, sent_here=5)
        db.init_db()
        self.add("b")
        db.init_db()
        self.assertEqual(self.models()["b"], "Claude Opus 5.6 (High)")
        meta(sent=6)  # an older version ran in between: what it wrote may carry the names it knew
        db.init_db()
        self.assertEqual(self.models()["b"], "claude-opus-5-6")
        self.add("c")
        db.init_db()
        self.assertEqual(self.models()["c"], "Claude Opus 5.6 (High)")

    def test_what_is_fetched_from_another_machine_is_gone_through_again(self):
        db.init_db()
        row = list(db.make_event("f", "claude", "s", "Claude Code", "anthropic", "x", "turn", 1735689600000, 1, 0, 0, 1))
        row[5] = "Claude Opus 5.6 (High)"
        lines = [{"v": 1, "schema": db.SCHEMA_VERSION, "cursor": "0" * 32, "failed": []}, ["e", *row], ["end"]]
        answer = io.BytesIO(gzip.compress("".join(json.dumps(x) + "\n" for x in lines).encode()))
        with closing(db.open_db()) as conn:
            relay._store(conn, answer)
        db.init_db()
        self.assertEqual(self.models()["f"], "claude-opus-5-6")


@unittest.skipUnless(os.name == "posix", "symbolic links")
class TestClaudeFiles(unittest.TestCase):
    def test_the_same_files_under_the_same_names_as_rglob_and_resolve(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root, outside = base / "projects", base / "outside"
            for name in ("a/x.jsonl", "a-1/y.jsonl", "a/sub/deep/.hidden.jsonl", "a/.cache/z.jsonl", "a/UPPER.JSONL",
                         "a/old.jsonl.gz", "a/old.jsonl.zst", "a/.jsonl", "a/dir.jsonl/inner.jsonl", "b/x.jsonl",
                         "dsb-cc-1/q.jsonl", "-private-tmp-dsb-2/q.jsonl", "a b/ü.jsonl"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text("{}\n")
            outside.mkdir()
            (outside / "far.jsonl").write_text("{}\n")
            (root / "a/link.jsonl").symlink_to(root / "a-1/y.jsonl")  # another name of a file that is there
            (root / "a/far.jsonl").symlink_to(outside / "far.jsonl")
            (root / "a/broken.jsonl").symlink_to(base / "nowhere")
            (root / "linked").symlink_to(outside)  # a folder behind a link is not looked into
            (root / "loop").symlink_to(root)
            (base / "again").symlink_to(root)  # the same folder, listed once more
            (base / "through").symlink_to(base)

            def before(roots):
                found, excluded = {}, 0
                for one in roots:
                    excluded += sum(entry.is_dir() and is_dsbot_temp_dir(entry.name) for entry in one.iterdir())
                    for path in sorted(one.rglob("*.jsonl")):
                        if not is_dsbot_temp_dir(str(path.relative_to(one))):
                            found.setdefault(str(path.resolve()), str(path))
                return list(found.items()), excluded

            def after(roots):
                found, excluded = {}, 0
                for one in roots:
                    files, more = claude._discover_claude_files(one)
                    excluded += more
                    for path, real in files:
                        found.setdefault(real, path)
                return list(found.items()), excluded

            for roots in ([root], [base / "again", root], [base / "through/projects"], [root / "a", root]):
                with self.subTest(roots):
                    self.assertEqual(after(roots), before(roots))
            self.assertIn("a/link.jsonl", str(before([root])[0]))  # the case is there at all
            here = os.getcwd()
            os.chdir(root)
            try:
                for relative in (Path("."), Path("a")):
                    self.assertEqual(after([relative]), before([relative]))
            finally:
                os.chdir(here)
            self.assertEqual(claude._discover_claude_files(base / "nowhere"), ([], 0))


class TestAntigravitySummaries(unittest.TestCase):
    """One database of some 70 MB, changed by every answer. It is read where it is, not copied out each time."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        db.init_db(self.root / "tally.db")
        self.conn = db.open_db(self.root / "tally.db")
        self.addCleanup(self.conn.close)
        self.tool = sqlite3.connect(self.root / "conversation_summaries.db")
        self.addCleanup(self.tool.close)

    def say(self, *ids):
        self.tool.executemany("INSERT INTO conversation_summaries VALUES (?, ?)",
                              [(i, json.dumps(["file:///work/" + i])) for i in ids])

    def read(self):
        antigravity._sync_root_summaries(self.conn, self.root, "t")
        return dict(self.conn.execute("SELECT id, project FROM sessions").fetchall())

    def test_while_the_tool_runs_nothing_is_copied_and_nothing_half_written_is_read(self):
        self.tool.execute("PRAGMA journal_mode=WAL")
        self.tool.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, workspace_uris TEXT)")
        self.say("a")
        self.tool.commit()
        self.say("b")  # not committed
        with mock.patch.object(db, "_copy_file", side_effect=AssertionError("copied")):
            self.assertEqual(self.read(), {"a": "/work/a"})
            self.tool.commit()
            self.assertEqual(self.read(), {"a": "/work/a", "b": "/work/b"})

    def test_after_the_tool_has_quit_one_copy_that_costs_no_writing_is_read(self):
        self.tool.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, workspace_uris TEXT)")
        self.say("a")
        self.tool.commit()
        with mock.patch.object(db, "_copy_file", wraps=db._copy_file) as copied:
            self.assertEqual(self.read(), {"a": "/work/a"})
            self.assertEqual(self.read(), {"a": "/work/a"})  # unchanged: not opened at all
        self.assertEqual(copied.call_count, 1)

    def test_one_that_cannot_be_read_now_is_read_the_next_time(self):
        self.tool.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, workspace_uris TEXT)")
        self.say("a")
        self.tool.commit()
        with mock.patch.object(antigravity, "readonly_sqlite", side_effect=sqlite3.OperationalError("busy")):
            self.assertEqual(self.read(), {})
        self.assertEqual(self.read(), {"a": "/work/a"})


if __name__ == "__main__":
    unittest.main()
