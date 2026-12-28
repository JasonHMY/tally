"""DeepSeek Harness, CodeBuddy, WorkBuddy, Qoder, ZCode, MiniMax Code and Cherry Studio."""

import contextlib
import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tally import db, hub
from tally.ingest import INGESTORS, SOURCE_INFO, buddy, cherrystudio, dsh, mcode, qoder, zcode

T = 1_790_000_000_000  # ms
NAMES = ("dsh", "codebuddy", "workbuddy", "qoder", "qodercn", "zcode", "mcode", "cherrystudio")


def iso(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        db.init_db(self.root / "tally.db")
        self.conn = db.open_db(db_path=self.root / "tally.db")
        self.addCleanup(self.conn.close)
        db.keep_rows(self.conn)

    def write(self, rel, rows, tail=""):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows) + tail, encoding="utf-8")
        return path

    def append(self, path, text):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)

    def sqlite(self, rel, script, tables):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path)
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(script)
        for table, rows in tables.items():
            for row in rows:
                con.execute("INSERT INTO %s (%s) VALUES (%s)" % (table, ", ".join(row), ",".join("?" * len(row))),
                            tuple(row.values()))
        con.commit()
        self.addCleanup(con.close)  # stays open: a running tool
        return con

    def quiet(self, run):
        """Read again, and once more with the reader's memory gone: nothing is new and nothing moves."""
        for forget in (False, True):
            self.conn.execute("UPDATE events SET dirty=0")
            self.conn.execute("UPDATE sessions SET dirty=0")
            if forget:
                self.conn.execute("DELETE FROM meta WHERE k GLOB '*_file_v1:*' OR k GLOB '*_db_v1:*'")
            run()
            for table in ("events", "sessions"):
                self.assertEqual(self.conn.execute("SELECT * FROM %s WHERE dirty=1" % table).fetchall(), [], forget)

    def calls(self, source):
        rows = self.conn.execute("SELECT * FROM events WHERE source=? AND calls>0 ORDER BY time, id", (source,))
        return [dict(r) for r in rows]

    def tokens(self, source):
        return [(r["input"], r["cache_read"], r["cache_write"], r["output"]) for r in self.calls(source)]

    def session(self, source, sid):
        row = self.conn.execute("SELECT title, project FROM sessions WHERE source=? AND id=?", (source, sid)).fetchone()
        return tuple(row) if row else None

class TestRegistered(unittest.TestCase):
    def test_every_new_tool_is_listed_and_says_how_it_was_checked(self):
        info = {s["id"]: s for s in SOURCE_INFO}
        for name in NAMES:
            self.assertIn(info[name]["checked"], ("real", "code", "third"), name)
            self.assertTrue(info[name]["missing"] and info[name]["missing_en"] and info[name]["paths_fn"], name)
        order = [name for name, _ in INGESTORS]
        self.assertLessEqual(set(NAMES), set(order))
        self.assertLess(order.index("claude"), order.index("cherrystudio"))


def usage(inp, out, read=0, write=0, reasoning=0):
    return {"inputTokens": inp, "outputTokens": out, "cacheReadTokens": read, "cacheWriteTokens": write,
            "reasoningTokens": reasoning, "totalTokens": inp + out + read + write}


class TestDsh(Case):
    def event(self, kind, seq, **data):
        return {"type": kind, "seq": seq, "time": T + seq * 1000, "data": data}

    def message(self, seq, step, counts, turn=1):
        source = {"kind": "model", "provider": "deepseek", "model": "deepseek-chat",
                  "replayState": {"response": {"responseModel": "deepseek-v4.1"}}}
        return self.event("assistant/message", seq, turn=turn, step=step, message={"source": source}, usage=counts,
                          stream=[{"type": "text-chunks", "time0": T + seq * 1000 - 500, "dt": [1], "text": "x"}])

    def attempt(self, seq, step, counts, finished=False):
        stream = [{"type": "chunk", "time": T, "chunk": {"type": "usage", "usage": counts}}]
        if finished:
            stream.append({"type": "chunk", "time": T, "chunk": {"type": "finish"}})
        return self.event("assistant/attempt", seq, turn=1, step=step, stream=stream)

    def log(self, sid, rows, name="session.v4.jsonl", **head):
        header = {"type": "session", "version": 4, "id": sid, "createdAt": T, "cwd": "/work/proj", **head}
        return self.write("dsh/sessions/--work-proj--/%s/%s" % (sid, name), [header, *rows])

    def run_dsh(self):
        return dsh.ingest(self.conn, roots=[self.root / "dsh/sessions"])

    def rows(self):
        return [
            self.event("request/header", 1, header={"config": {"provider": "deepseek", "model": "deepseek-chat"}}),
            self.event("step/start", 2, turn=1, step=1),
            self.message(4, 1, usage(100, 50, read=900, write=10, reasoning=20)),
            # replaced: an attempt that never finished, then the message of the same step
            self.attempt(5, 2, usage(7, 1)),
            self.message(6, 2, usage(8, 2)),
            # two calls: the first try was billed, then retried
            self.attempt(7, 3, usage(30, 3)),
            self.event("llm/retry-started", 8, turn=1, step=3),
            self.message(9, 3, usage(31, 4)),
            self.event("compaction/summary", 10, compactionId="c1", provider="deepseek", model="deepseek-chat",
                       usage=usage(500, 40)),
            self.event("session/title", 11, title="first words", source={"kind": "fallback"}),
            self.event("session/title", 12, title="Named by the model", source={"kind": "provider"}),
        ]

    def test_counts_every_billed_call_once(self):
        old = self.log("s1", [self.message(4, 1, usage(999, 999))], name="session.v3.jsonl")
        path = self.log("s1", self.rows())
        self.run_dsh()
        self.assertEqual(self.tokens("dsh"), [
            (100, 900, 10, 50), (8, 0, 0, 2), (30, 0, 0, 3), (31, 0, 0, 4), (500, 0, 0, 40)])
        first = self.calls("dsh")[0]
        self.assertEqual((first["model"], first["raw_model"], first["provider"]),
                         ("deepseek-v4.1", "deepseek-chat", "deepseek"))
        self.assertEqual((first["duration_ms"], first["ttft_ms"]), (2000, 1500))
        self.assertEqual(self.calls("dsh")[-1]["kind"], "compaction")
        self.assertEqual(self.session("dsh", "s1"), ("Named by the model", "/work/proj"))
        self.assertTrue(old.exists())
        self.append(path, '{"type": "assistant/message", "seq": 13')  # still being written
        self.run_dsh()
        self.assertEqual(len(self.calls("dsh")), 5)
        self.quiet(self.run_dsh)

    def test_of_two_folders_with_one_session_the_newest_is_read(self):
        full = self.log("s1", [self.attempt(5, 2, usage(700, 1)), self.message(6, 2, usage(8, 2))])
        other = self.write("dsh2/sessions/p/s1/session.v4.jsonl",
                           [{"type": "session", "id": "s1", "cwd": "/work/proj"}, self.attempt(5, 2, usage(700, 1))])
        os.utime(other, ns=(1, 1))
        dsh.ingest(self.conn, roots=[self.root / "dsh/sessions", self.root / "dsh2/sessions"])
        self.assertEqual(self.tokens("dsh"), [(8, 0, 0, 2)])
        self.assertTrue(full.exists())

    def test_a_line_that_is_not_understood_is_skipped_alone(self):
        odd = self.message(3, 1, usage(1, 1))
        odd["data"]["turn"] = {}
        self.log("s1", [odd, self.message(4, 2, usage(5, 6))])
        self.run_dsh()
        self.assertEqual(self.tokens("dsh"), [(5, 0, 0, 6)])

    def test_a_compaction_known_by_its_message_only(self):
        self.write("h/sessions/p/s1/session.jsonl", [
            {"type": "session", "id": "s1", "cwd": "/work/proj"},
            {"type": "compaction/summary", "seq": 4, "time": T, "data": {
                "message": {"id": "dsh-cmp-1", "source": {"model": "deepseek-chat"}},
                "usage": {"inputTokens": 5000, "cacheReadTokens": 0, "cacheWriteTokens": 0, "outputTokens": 300}}}])
        dsh.ingest(self.conn, roots=[self.root / "h/sessions"])
        self.assertEqual(self.tokens("dsh"), [(5000, 0, 0, 300)])
        self.assertEqual(self.calls("dsh")[0]["model"], "deepseek-chat")

    def test_a_fork_does_not_count_what_it_copied(self):
        self.log("s1", self.rows())
        own = self.message(20, 1, usage(11, 12), turn=2)
        self.log("s2", [*self.rows(), self.event("session/end-seed", 19, inherited=True), own],
                 isSeeded=True, parentSession="s1", origin="side")
        self.log("s3", self.rows(), isSeeded=True, parentSession="s1")  # the marker is not written yet
        self.run_dsh()
        self.assertEqual(len(self.calls("dsh")), 6)
        self.quiet(self.run_dsh)

    @unittest.skipUnless(shutil.which("zstd"), "no zstd to write the sample with")
    def test_compressed_and_unchanged_files_are_not_opened(self):
        plain = self.log("s1", self.rows())
        subprocess.run(["zstd", "-q", "--rm", str(plain), "-o", str(plain) + ".zstd"], check=True)
        self.assertEqual(self.run_dsh()["files"], 1)
        self.assertEqual(len(self.calls("dsh")), 5)
        self.assertEqual(self.run_dsh()["events"], 0)


class TestBuddy(Case):
    def item(self, n, message_id, raw=None, inside=None, kind="message", **extra):
        data = {"messageId": message_id, "model": "hunyuan-t1", "requestModelId": "auto"}
        if raw is not None:
            data["rawUsage"] = raw
        if inside is not None:
            data["usage"] = inside
        return {"id": "i%d" % n, "type": kind, "role": "assistant", "timestamp": T + n * 1000, "sessionId": "s1",
                "cwd": "/work/proj", "providerData": data, **extra}

    def run_buddy(self):
        buddy.ingest(self.conn, roots=[self.root / "cb"])
        buddy.ingest_workbuddy(self.conn, roots=[self.root / "wb"])

    def test_one_call_per_message_and_the_input_rule_of_the_tool(self):
        inside = {"inputTokens": 1000, "outputTokens": 100, "totalTokens": 1100}
        raw = {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 800},
               "prompt_cache_miss_tokens": 200, "completion_thinking_tokens": 30}
        anthropic = {"cache_read_input_tokens": 700, "cache_creation_input_tokens": 50}
        path = self.write("cb/projects/work-proj/s1.jsonl", [
            {"type": "custom-title", "customTitle": "Fix the build", "sessionId": "s1"},
            {"type": "ai-title", "aiTitle": "Other", "sessionId": "s1"},
            {"id": "u", "type": "message", "role": "user", "sessionId": "s1", "timestamp": T},
            self.item(1, "m1", raw, inside, kind="reasoning"),
            self.item(2, "m1", raw, inside, kind="function_call"),
            self.item(3, "m2", anthropic, {"inputTokens": 5, "outputTokens": 6}),
            self.item(4, "m3", {}, {"inputTokens": 40, "outputTokens": 2,
                                    "inputTokensDetails": [{"cached_tokens": 30}]}, kind="model-usage"),
            self.item(5, "m4", {"credit": 3}, kind="credit-usage"),
        ], tail='{"id": "i9"')
        self.write("cb/projects/work-proj/s2.jsonl", [self.item(1, "m1", raw, inside)])  # a resumed copy
        self.write("wb/projects/work-proj/s9.jsonl", [dict(self.item(6, "w1", raw, inside), sessionId="s9")])
        self.run_buddy()
        self.assertEqual(self.tokens("codebuddy"), [(200, 800, 0, 100), (5, 700, 50, 6), (10, 30, 0, 2)])
        self.assertEqual(self.tokens("workbuddy"), [(200, 800, 0, 100)])
        first = self.calls("codebuddy")[0]
        self.assertEqual((first["model"], first["raw_model"], first["session"]), ("hunyuan-t1", "auto", "s1"))
        self.assertEqual(self.session("codebuddy", "s1"), ("Fix the build", "/work/proj"))
        self.append(path, ', "type": "message"}\n')
        self.run_buddy()
        self.assertEqual(len(self.calls("codebuddy")), 3)
        self.quiet(self.run_buddy)

    def test_an_ide_log_is_not_read(self):
        line = ('[2026/7/1 16:56:01.100] [AgentReporter] [a1] Agent execution successful with usage: '
                '{"inputTokens": 9, "outputTokens": 5}')
        for rel in ("cb/logs/x.log", "home/Library/Application Support/CodeBuddyExtension/Logs/CodeBuddyIDE/x.log"):
            path = self.root / rel
            path.parent.mkdir(parents=True)
            path.write_text("[2026/7/1 16:56:00.100] [CraftInvokableAgent] [a1] Model prepared: H (h)\n" + line + "\n",
                            encoding="utf-8")
        with mock.patch.object(buddy, "HOME", self.root / "home"):
            buddy.ingest(self.conn, roots=[self.root / "cb"])
        self.assertEqual(self.calls("codebuddy"), [])

    def test_a_branch_title_can_be_the_first_message(self):
        row = self.item(1, "m1", {"prompt_tokens": 5, "completion_tokens": 1}, {"inputTokens": 5, "outputTokens": 1})
        self.write("cb/projects/p/s1.jsonl", [
            row, {"type": "custom-title", "customTitle": "FIRST-PROMPT (Branch)", "sessionId": "s1"},
            {"type": "custom-title", "customTitle": "FIRST-PROMPT (branch 2)", "sessionId": "s1"}])
        self.run_buddy()
        self.assertEqual(self.session("codebuddy", "s1"), ("", "/work/proj"))

    def test_a_token_that_is_no_number_skips_its_row_only(self):
        bad = self.item(1, "m1", {}, {"inputTokens": "12", "outputTokens": 1})
        good = self.item(2, "m2", {}, {"inputTokens": 5, "outputTokens": 1})
        self.write("cb/projects/p/s1.jsonl", [bad, good])
        self.run_buddy()
        self.assertEqual(self.tokens("codebuddy"), [(5, 0, 0, 1)])

    def test_the_same_weak_message_id_in_two_sessions_is_two_calls(self):
        def answer(n, session, out, ids):
            usage = {"inputTokens": 5, "outputTokens": out}
            return [dict(self.item(n + k, "chatcmpl-7", {}, usage), sessionId=session, id=ident)
                    for k, ident in enumerate(ids)]
        one = self.write("cb/projects/p/s1.jsonl", answer(1, "s1", 1, ("a", "b"))[:1])
        self.write("cb/projects/p/s2.jsonl", answer(30, "s2", 2, ("c",)))
        self.run_buddy()
        self.append(one, json.dumps(answer(1, "s1", 1, ("a", "b"))[1]) + "\n")  # the answer's next item, read later
        # A branch copies the items: new ids, the same times.
        self.write("cb/projects/p/s3.jsonl", [dict(r, sessionId="s3") for r in answer(1, "s1", 1, ("x", "y"))])
        self.run_buddy()
        self.assertEqual(sum(map(sum, self.tokens("codebuddy"))), 13)

    def test_the_names_with_underscores_are_read(self):
        usage = {"input_tokens": 12000, "output_tokens": 350, "total_tokens": 12350, "cache_read_input_tokens": 8000}
        row = self.item(1, "cb-msg-1", message={"usage": usage})
        self.write("cb/projects/p/s1.jsonl", [row])
        self.run_buddy()
        self.assertEqual(self.tokens("codebuddy"), [(4000, 8000, 0, 350)])


LEDGER = ("CREATE TABLE migration_ledger (source_product TEXT, target_session_id TEXT, target_jsonl_path TEXT, "
          "imported_at INTEGER)")


class TestQoder(Case):
    def row(self, n, message_id, counts, **extra):
        return {"type": "assistant", "uuid": "u%d" % n, "timestamp": iso(T + n * 1000), "sessionId": "q1",
                "cwd": "/work/proj", "message": {"id": message_id, "model": "qwen3-coder-plus", "usage": counts}, **extra}

    def test_input_holds_the_cache_and_scrubbed_rows_are_no_calls(self):
        full = {"input_tokens": 1000, "output_tokens": 90, "cache_read_input_tokens": 700,
                "cache_creation_input_tokens": 100, "cache_creation": {"ephemeral_1h_input_tokens": 40}}
        half = dict(full, output_tokens=10)
        scrubbed = {"input_tokens": 0, "output_tokens": 0, "credits": 1.5}
        path = self.write("qd/projects/-work-proj/q1.jsonl", [
            {"type": "custom-title", "customTitle": "Mine", "sessionId": "q1"},
            {"type": "last-prompt", "lastPrompt": "secret words", "sessionId": "q1"},
            self.row(1, "m1", half), self.row(2, "m1", full), self.row(3, "m2", scrubbed)], tail='{"type": "ass')
        self.write("qd/projects/-work-proj/q1/subagents/agent-1.jsonl", [self.row(4, "m3", full, isSidechain=True)])
        self.write("qd/projects/-work-proj/q1/subagents/journal.jsonl", [self.row(5, "m4", full)])

        def run():
            qoder.ingest(self.conn, roots=[self.root / "qd"], ledgers=[])
        run()
        self.assertEqual(self.tokens("qoder"), [(200, 700, 100, 90), (200, 700, 100, 90)])
        self.assertEqual(self.calls("qoder")[0]["cache_write_1h"], 40)
        self.assertEqual(self.session("qoder", "q1"), ("Mine", "/work/proj"))
        self.append(path, 'istant"}\n')
        run()
        self.assertEqual(len(self.calls("qoder")), 2)
        self.quiet(run)

    def test_imported_history_is_left_out_and_cn_is_its_own_source(self):
        counts = {"input_tokens": 10, "output_tokens": 2}
        self.write("cn/projects/-p/q1.jsonl", [self.row(1, "old", counts), self.row(9, "new", counts)])
        ledger = self.root / "app/sessionMigration.sqlite"
        self.sqlite("app/sessionMigration.sqlite", LEDGER, {"migration_ledger": [
            {"source_product": "codex", "target_session_id": "q1", "target_jsonl_path": "", "imported_at": T + 5000}]})
        qoder.ingest_cn(self.conn, roots=[self.root / "cn"], ledgers=[ledger])
        self.assertEqual([r["time"] - T for r in self.calls("qodercn")], [9000])
        self.assertEqual(self.calls("qoder"), [])

    def test_a_list_of_imports_that_comes_later_takes_the_calls_back_here_and_at_the_hub(self):
        counts = {"input_tokens": 100, "output_tokens": 20}
        self.write("qd/projects/-p/q1.jsonl", [self.row(1, "old", counts), self.row(9, "new", counts)])
        # A fork repeats what its parent imported, and is read first.
        self.write("qd/projects/-p/a-fork.jsonl", [dict(self.row(1, "old", counts), sessionId="a-fork")])
        db.init_db(self.root / "hub.db")
        with contextlib.closing(db.open_db(self.root / "hub.db")) as at_hub:
            at_hub.execute("CREATE TABLE held (id TEXT, device TEXT, row TEXT, PRIMARY KEY (id, device))")

            def push():
                sql = "SELECT %s FROM events WHERE dirty=1" % db.EVENT_COLUMNS
                for row in [list(r) for r in self.conn.execute(sql)]:
                    hub.store_event(at_hub, row, "laptop", hub.calls_in(row))
                self.conn.execute("UPDATE events SET dirty=0")
                return tuple(at_hub.execute("SELECT SUM(calls), SUM(input + output) FROM events").fetchone())

            ledgers = [self.root / "app/sessionMigration.sqlite"]
            qoder.ingest(self.conn, roots=[self.root / "qd"], ledgers=ledgers)
            self.assertEqual(push(), (2, 240))
            self.sqlite("app/sessionMigration.sqlite", LEDGER, {"migration_ledger": [
                {"source_product": "codex", "target_session_id": "q1", "imported_at": T + 5000}]})

            def run():
                qoder.ingest(self.conn, roots=[self.root / "qd"], ledgers=ledgers)
            run()
            self.assertEqual(push(), (1, 120))
            self.assertEqual([r["time"] - T for r in self.calls("qoder")], [9000])
            self.quiet(run)

    def test_the_same_weak_message_id_in_two_sessions_is_two_calls(self):
        def row(n, session, out, **extra):
            return dict(self.row(n, "chatcmpl-7", {"input_tokens": 5, "output_tokens": out}), sessionId=session, **extra)
        self.write("qd/projects/-p/q1.jsonl", [row(1, "q1", 1)])
        self.write("qd/projects/-p/q2.jsonl", [row(30, "q2", 2)])
        # A branch copies the lines and says where they are from; a branch of that branch names only the branch.
        for name, parent in (("q3", "q1"), ("a4", "q3")):
            self.write("qd/projects/-p/%s.jsonl" % name,
                       [row(1, name, 1, forkedFrom={"sessionId": parent, "messageUuid": "u1"})])
        qoder.ingest(self.conn, roots=[self.root / "qd"], ledgers=[])
        self.assertEqual(sum(map(sum, self.tokens("qoder"))), 13)

    def test_a_list_of_imports_that_comes_later_takes_the_title_back_too(self):
        self.write("qd/projects/-p/q1.jsonl", [
            self.row(1, "m", {"input_tokens": 4, "output_tokens": 1}),
            {"type": "ai-title", "aiTitle": "From the other tool", "sessionId": "q1"}])
        ledgers = [self.root / "app/sessionMigration.sqlite"]
        qoder.ingest(self.conn, roots=[self.root / "qd"], ledgers=ledgers)
        self.assertEqual(self.session("qoder", "q1"), ("From the other tool", "/work/proj"))
        self.sqlite("app/sessionMigration.sqlite", LEDGER, {"migration_ledger": [
            {"source_product": "codex", "target_session_id": "q1", "imported_at": T + 5000}]})

        def run():
            qoder.ingest(self.conn, roots=[self.root / "qd"], ledgers=ledgers)
        run()
        self.assertEqual(self.session("qoder", "q1"), ("", "/work/proj"))
        self.quiet(run)

    def test_a_branch_title_and_an_imported_session_name_nothing(self):
        counts = {"input_tokens": 1, "output_tokens": 1}
        self.write("qd/projects/-p/q1.jsonl", [
            self.row(1, "m", counts), {"type": "custom-title", "customTitle": "FIRST-PROMPT (Branch)", "sessionId": "q1"}])
        self.write("qd/projects/-p/q2.jsonl", [
            dict(self.row(9, "n", counts), sessionId="q2"),
            {"type": "ai-title", "aiTitle": "From the other tool", "sessionId": "q2"}])
        self.sqlite("app/sessionMigration.sqlite", LEDGER, {"migration_ledger": [
            {"source_product": "codex", "target_session_id": "q2", "imported_at": T + 5000}]})
        qoder.ingest(self.conn, roots=[self.root / "qd"], ledgers=[self.root / "app/sessionMigration.sqlite"])
        self.assertEqual(self.session("qoder", "q1"), ("", "/work/proj"))
        self.assertEqual(self.session("qoder", "q2"), ("", "/work/proj"))


ZCODE_SCHEMA = """
CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT, title TEXT, title_source TEXT, parent_id TEXT);
CREATE TABLE model_usage (id TEXT PRIMARY KEY, session_id TEXT, query_source TEXT, provider_id TEXT, model_id TEXT,
    status TEXT, started_at INTEGER, completed_at INTEGER, duration_ms INTEGER, time_to_first_token_ms INTEGER,
    input_tokens INTEGER, output_tokens INTEGER, reasoning_tokens INTEGER, cache_creation_input_tokens INTEGER,
    cache_read_input_tokens INTEGER, provider_total_tokens INTEGER, computed_total_tokens INTEGER);
"""


class TestZcode(Case):
    def use(self, ident, inp, out, read=0, write=0, total=None, status="completed", at=T):
        return {"id": ident, "session_id": "z1", "query_source": "main_turn", "provider_id": "builtin:zai",
                "model_id": "glm-5.2", "status": status, "started_at": at, "completed_at": at + 4000,
                "duration_ms": 4000, "time_to_first_token_ms": 500, "input_tokens": inp, "output_tokens": out,
                "reasoning_tokens": 5, "cache_creation_input_tokens": write, "cache_read_input_tokens": read,
                "provider_total_tokens": total, "computed_total_tokens": inp + out}

    def run_zcode(self):
        zcode.ingest(self.conn, roots=[self.root / "zc"])

    def test_only_the_database_is_read_so_nothing_counts_twice(self):
        def line(ms):
            return {"role": "assistant", "sessionId": "z1", "timestamp": iso(ms), "model": "glm-4.7",
                    "usage": {"input_tokens": 100, "output_tokens": 20}}
        self.write("zc/projects/p/old.jsonl", [line(T)])
        self.run_zcode()
        self.sqlite("zc/cli/db/db.sqlite", ZCODE_SCHEMA, {
            "session": [{"id": "z1", "directory": "/work/proj", "title": "t", "title_source": "first_input"}],
            "model_usage": [self.use("a", 100, 20)]})
        self.run_zcode()
        self.assertEqual(self.tokens("zcode"), [(100, 0, 0, 20)])

    def test_the_input_holds_the_cache(self):
        con = self.sqlite("zc/cli/db/db.sqlite", ZCODE_SCHEMA, {
            "session": [{"id": "z1", "directory": "/work/proj", "title": "hello there", "title_source": "first_input"}],
            "model_usage": [self.use("a", 10000, 500, read=6000, write=1000),
                            self.use("b", 100, 5, read=50, total=155, at=T + 1),  # this provider left the cache out
                            self.use("c", 0, 0, status="running", at=T + 2),
                            dict(self.use("d", 9, 9, at=T + 3), input_tokens="nine")]})
        self.run_zcode()
        self.assertEqual(self.tokens("zcode"), [(3000, 6000, 1000, 500), (100, 50, 0, 5)])
        self.assertEqual(self.session("zcode", "z1"), ("", "/work/proj"))
        self.assertEqual(self.calls("zcode")[0]["provider"], "zhipu")
        con.execute("UPDATE session SET title='Named', title_source='generated'")
        con.execute("UPDATE model_usage SET input_tokens=40, output_tokens=4, status='completed' WHERE id='c'")
        con.commit()
        self.run_zcode()
        self.assertEqual(len(self.calls("zcode")), 3)
        self.assertEqual(self.session("zcode", "z1"), ("Named", "/work/proj"))
        self.quiet(self.run_zcode)

    def test_a_title_that_can_go_back_to_a_first_message_is_not_taken(self):
        rows = [("kept", "/w", "Fix the login", "generated", None), ("named", "/w", "Mine (2)", "custom", "p"),
                # The parent was renamed or deleted: nothing but the form and the parent says where this came from.
                ("fork", "/w", "FIRST-PROMPT(2)", "generated", "p"), ("orphan", "/w", "FIRST-PROMPT (3)", "generated", None),
                ("child", "/w", "FIRST-PROMPT", "generated", "gone"), ("raw", "/w", "FIRST-PROMPT", "first_input", None)]
        columns = ("id", "directory", "title", "title_source", "parent_id")
        self.sqlite("zc/cli/db/db.sqlite", ZCODE_SCHEMA, {
            "session": [dict(zip(columns, row)) for row in rows],
            "model_usage": [dict(self.use(row[0], 1, 1), session_id=row[0]) for row in rows]})
        self.run_zcode()
        titles = {row[0]: self.session("zcode", row[0])[0] for row in rows}
        self.assertEqual(titles, {"kept": "Fix the login", "named": "Mine (2)", "fork": "", "orphan": "", "child": "",
                                  "raw": ""})


class TestMcode(Case):
    def line(self, ident, n, role="assistant", **counts):
        return {"message_id": ident, "turn_id": "t", "message": {
            "role": role, "provider": "minimax", "model": "MiniMax-M3", "timestamp": T + n * 1000, "usage": counts}}

    def test_snapshots_and_forks_count_once(self):
        base = "mm/v2/sessions/2026/09/21/00-00-00-000-"
        counts = {"input": 100, "output": 20, "cacheRead": 300, "cacheWrite": 5, "totalTokens": 425}
        for name, sid in (("aaa", "s1"), ("bbb", "s2")):
            self.write(base + name + "/manifest.json", [{"schemaVersion": 1, "sessionId": sid}])
        path = self.write(base + "aaa/messages.jsonl", [
            self.line("msg-1", 1, **counts), self.line("msg-2", 2, input=0, output=0),
            self.line("msg-3", 3, role="user")], tail='{"message_id": "msg-4"')
        self.write(base + "aaa/snapshots/g1.jsonl", [self.line("msg-1", 1, **counts)])
        self.write(base + "bbb/messages.jsonl", [self.line("msg-1", 1, **counts), self.line("msg-9", 9, **counts)])
        self.sqlite("mm/v2/sqlite/runtime-state.sqlite",
                    "CREATE TABLE local_runtime_sessions (session_id TEXT, record_json TEXT)",
                    {"local_runtime_sessions": [
                        {"session_id": "s1", "record_json": json.dumps(
                            {"title": "My name", "titleSource": "manual", "workspaceDir": "/work/proj"})},
                        {"session_id": "s2", "record_json": json.dumps(
                            {"title": "may be the first message", "titleSource": "auto", "workspaceDir": "/work/two"})}]})

        def run():
            mcode.ingest(self.conn, roots=[self.root / "mm"])
        run()
        self.assertEqual(self.tokens("mcode"), [(100, 300, 5, 20), (100, 300, 5, 20)])
        self.assertEqual([r["session"] for r in self.calls("mcode")], ["s1", "s2"])
        self.assertEqual(self.session("mcode", "s1"), ("My name", "/work/proj"))
        self.assertEqual(self.session("mcode", "s2"), ("", "/work/two"))
        self.append(path, ', "message": {}}\n')
        run()
        self.assertEqual(len(self.calls("mcode")), 2)
        self.quiet(run)

    def test_a_log_waits_for_its_manifest(self):
        base = "mm/v2/sessions/2026/09/21/00-00-00-000-aaa/"
        self.write(base + "messages.jsonl", [self.line("msg-1", 1, input=10, output=1)])
        mcode.ingest(self.conn, roots=[self.root / "mm"])
        self.assertEqual(self.calls("mcode"), [])
        self.write(base + "manifest.json", [{"schemaVersion": 1, "sessionId": "aaa"}])
        mcode.ingest(self.conn, roots=[self.root / "mm"])
        self.assertEqual(len(self.calls("mcode")), 1)

    def test_a_short_id_in_two_sessions_is_two_calls(self):
        base = "mm/v2/sessions/2026/09/21/00-00-00-000-"
        for name, at in (("aaa", 1), ("bbb", 2)):
            self.write(base + name + "/manifest.json", [{"schemaVersion": 1, "sessionId": name}])
            self.write(base + name + "/messages.jsonl", [self.line("7", at, input=10, output=1)])
        mcode.ingest(self.conn, roots=[self.root / "mm"])
        self.assertEqual(len(self.calls("mcode")), 2)


CHERRY_SCHEMA = """
CREATE TABLE ai_usage_record (id TEXT PRIMARY KEY, request_id TEXT, record_kind TEXT, message_kind TEXT,
    message_id TEXT, provider_id TEXT, model_id TEXT, source_type TEXT, source_id TEXT, input_tokens INTEGER,
    output_tokens INTEGER, no_cache_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, cost REAL,
    cost_currency TEXT, cost_source TEXT, time_first_token_ms INTEGER, time_completion_ms INTEGER, created_at INTEGER);
CREATE TABLE agent (id TEXT, type TEXT);
CREATE TABLE agent_session (id TEXT, agent_id TEXT, name TEXT, is_name_manually_edited INTEGER, workspace_id TEXT);
CREATE TABLE agent_session_message (id TEXT, session_id TEXT);
CREATE TABLE agent_workspace (id TEXT, path TEXT);
CREATE TABLE topic (id TEXT, name TEXT, is_name_manually_edited INTEGER);
CREATE TABLE message (id TEXT, topic_id TEXT);
"""


class TestCherryStudioCost(Case):
    def test_a_cost_that_is_no_number_stops_nothing(self):
        row = {"request_id": "ai-sdk:a", "record_kind": "invocation", "message_kind": "chat", "message_id": "m1",
               "source_type": "assistant", "output_tokens": 1, "cost_currency": "USD", "cost_source": "provider",
               "created_at": T}
        self.sqlite("cs/Data/cherrystudio.sqlite", CHERRY_SCHEMA, {
            "ai_usage_record": [dict(row, id="1", no_cache_tokens=3, cost="many"),
                                dict(row, id="2", no_cache_tokens=4, cost=0.5)]})
        cherrystudio.ingest(self.conn, roots=[self.root / "cs"])
        self.assertEqual([(r["input"], r["reported_cost"]) for r in self.calls("cherrystudio")], [(3, None), (4, 0.5)])


class TestCherryStudio(Case):
    def record(self, ident, request, message_kind="chat", source_type="assistant", **extra):
        return {"id": ident, "request_id": request, "record_kind": "invocation", "message_kind": message_kind,
                "message_id": "m1", "provider_id": "deepseek", "model_id": "deepseek::deepseek-chat",
                "source_type": source_type, "source_id": "x", "input_tokens": 1000, "output_tokens": 50,
                "no_cache_tokens": 200, "cache_read_tokens": 800, "cache_write_tokens": 0, "created_at": T, **extra}

    def test_database_and_agent_logs_without_counting_claude_twice(self):
        self.sqlite("cs/Data/cherrystudio.sqlite", CHERRY_SCHEMA, {
            "ai_usage_record": [
                self.record("1", "ai-sdk:a", cost=0.5, cost_currency="USD", cost_source="provider",
                            time_completion_ms=900, time_first_token_ms=100),
                self.record("2", "claude-agent:msg_1", "agent-session", "agent"),  # in the logs
                self.record("3", "ai-sdk:b", "agent-session", "agent", message_id="am1"),  # Claude through the gateway
                self.record("4", "ai-sdk:c", None, None),  # another tool through the gateway
                self.record("5", "legacy", record_kind="legacy-aggregate"),
                self.record("7", "ai-sdk:e", no_cache_tokens="many"),
                self.record("6", "ai-sdk:d", "agent-session", "agent", message_id="am2", no_cache_tokens=None,
                            created_at=T + 1),
            ],
            "agent": [{"id": "ag1", "type": "claude-code"}, {"id": "ag2", "type": "pi-durable"}],
            "agent_session": [
                {"id": "as1", "agent_id": "ag1", "name": "n", "is_name_manually_edited": 0, "workspace_id": "w"},
                {"id": "as2", "agent_id": "ag2", "name": "Mine", "is_name_manually_edited": 1, "workspace_id": "w"}],
            "agent_session_message": [{"id": "am1", "session_id": "as1"}, {"id": "am2", "session_id": "as2"}],
            "agent_workspace": [{"id": "w", "path": "/work/proj"}],
            "topic": [{"id": "t1", "name": "first words", "is_name_manually_edited": 0}],
            "message": [{"id": "m1", "topic_id": "t1"}],
        })
        claude = {"type": "assistant", "sessionId": "c1", "timestamp": iso(T + 2000), "cwd": "/work/proj",
                  "message": {"id": "msg_1", "model": "claude-sonnet-5-6", "usage": {
                      "input_tokens": 3, "output_tokens": 4, "cache_read_input_tokens": 5}}}
        seen = dict(claude, message=dict(claude["message"], id="msg_2"))
        self.write("cs/Data/Agents/.claude/projects/p/c1.jsonl", [claude, claude, claude, seen])
        db.insert_events(self.conn, [db.make_event("claude:msg_2", "claude", "c1", "Claude Code", "anthropic",
                                                   "claude-sonnet-5-6", "turn", T, 3, 5, 0, 4)])

        def run():
            cherrystudio.ingest(self.conn, roots=[self.root / "cs"])
        run()
        self.assertEqual(self.tokens("cherrystudio"), [(200, 800, 0, 50), (200, 800, 0, 50), (3, 5, 0, 4)])
        first = self.calls("cherrystudio")[0]
        self.assertEqual((first["model"], first["reported_cost"], first["duration_ms"], first["session"]),
                         ("deepseek-chat", 0.5, 900, "t1"))
        self.assertEqual(self.session("cherrystudio", "t1"), None)
        self.assertEqual(self.session("cherrystudio", "as2"), ("Mine", "/work/proj"))
        self.assertEqual(len(self.calls("claude")), 1)
        self.quiet(run)
        self.assertEqual(len(self.calls("cherrystudio")), 3)


if __name__ == "__main__":
    unittest.main()
