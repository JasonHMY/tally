"""Readers for Zed, Copilot (VS Code and CLI), Junie, Auggie, Command Code, Mux and Open WebUI.

Every fixture is the format as each module's docstring names its source; the numbers are made up.
"""

import json
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from tally import db


def lines(*objs):
    return "".join(json.dumps(o) + "\n" for o in objs)


class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "tv.db"
        db.init_db(self.db_path)
        self.conn = db.open_db(self.db_path)
        db.keep_rows(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def put(self, rel, text, mode="w"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, mode, encoding="utf-8") as handle:
            handle.write(text)
        return path

    def run_twice(self, ingest, **kwargs):
        """Ingest, then again: the second run must change nothing. Returns the counted rows by id."""
        ingest(self.conn, **kwargs)
        self.conn.execute("UPDATE events SET dirty=0")
        self.conn.execute("UPDATE sessions SET dirty=0")
        ingest(self.conn, **kwargs)
        for table in ("events", "sessions"):
            self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM %s WHERE dirty=1" % table).fetchone()[0], 0)
        return self.rows()

    def rows(self):
        return {r["id"]: dict(r) for r in self.conn.execute("SELECT * FROM events WHERE calls>0")}

    def session(self, source, sid):
        return tuple(self.conn.execute(
            "SELECT title, project FROM sessions WHERE source=? AND id=?", (source, sid)).fetchone())

    @staticmethod
    def numbers(row):
        return row["input"], row["cache_read"], row["cache_write"], row["output"]

    def test_zed_threads(self):
        from tally.ingest import zed

        root = self.root / "zed"
        (root / "threads").mkdir(parents=True)

        def thread(total, **extra):
            return json.dumps({
                "title": "Fix the parser", "version": "0.3.0",
                "model": {"provider": "anthropic", "model": "claude-sonnet-4-5"},
                "cumulative_token_usage": total,
                "request_token_usage": {"u1": {"input_tokens": 1}}, **extra,
            }).encode()

        usage = {"input_tokens": 100, "output_tokens": 40, "cache_read_input_tokens": 900,
                 "cache_creation_input_tokens": 50}
        with closing(sqlite3.connect(root / "threads/threads.db")) as zdb:
            zdb.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, summary TEXT, updated_at TEXT, data_type TEXT,"
                        " data BLOB, parent_id TEXT, folder_paths TEXT, folder_paths_order TEXT, created_at TEXT)")
            zdb.execute("INSERT INTO threads VALUES ('t1','Fix the parser','2026-10-03T00:00:00+00:00','json',?,NULL,"
                        "?, '1,0', '2026-10-01T00:00:00+00:00')", (thread(usage), "/w/a\n/w/b"))
            zdb.execute("INSERT INTO threads VALUES ('t2','empty','2026-10-03T00:00:00+00:00','json',?,NULL,"
                        "'', '', '2026-10-01T00:00:00+00:00')", (thread({}),))
            zdb.commit()
            got = self.run_twice(zed.ingest, roots=[root])
            self.assertEqual(list(got), ["zed:t1"])
            self.assertEqual(self.numbers(got["zed:t1"]), (100, 900, 50, 40))
            self.assertEqual(got["zed:t1"]["time"], 1790812800000)
            self.assertEqual(self.session("zed", "t1"), ("Fix the parser", "/w/b"))

            # the thread goes on: the same row grows, on the day it began
            usage["output_tokens"] = 70
            zdb.execute("UPDATE threads SET data=?, updated_at='2026-10-04T00:00:00+00:00' WHERE id='t1'",
                        (thread(usage),))
            zdb.commit()
            got = self.run_twice(zed.ingest, roots=[root])
        self.assertEqual(self.numbers(got["zed:t1"]), (100, 900, 50, 70))
        self.assertEqual(got["zed:t1"]["time"], 1790812800000)

    @unittest.skipUnless(shutil.which("zstd"), "needs zstd to make the sample")
    def test_zed_compressed_thread(self):
        import subprocess

        from tally.ingest import zed

        root = self.root / "zed"
        (root / "threads").mkdir(parents=True)
        body = json.dumps({"model": {"provider": "zed.dev", "model": "gpt-5"},
                           "cumulative_token_usage": {"input_tokens": 10, "output_tokens": 2}}).encode()
        blob = subprocess.run(["zstd", "-c"], input=body, capture_output=True, check=True).stdout
        with closing(sqlite3.connect(root / "threads/threads.db")) as zdb:
            zdb.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, summary TEXT, updated_at TEXT, data_type TEXT,"
                        " data BLOB)")
            zdb.execute("INSERT INTO threads VALUES ('z','', '2026-10-01T00:00:00+00:00','zstd',?)", (blob,))
            zdb.commit()
        got = self.run_twice(zed.ingest, roots=[root])
        self.assertEqual(self.numbers(got["zed:z"]), (10, 0, 0, 2))

    def test_copilot_vscode_patch_log(self):
        from tally.ingest import copilot_vscode

        user = self.root / "Code/User"
        self.put("Code/User/workspaceStorage/h1/workspace.json", json.dumps({"folder": "file:///w/my%20app"}))
        request = {"requestId": "r1", "timestamp": 1790812800000, "modelId": "copilot/claude-sonnet-4.5",
                   "modelState": {"value": 0}, "message": {"text": "secret question"}, "response": []}
        log = self.put("Code/User/workspaceStorage/h1/chatSessions/s1.jsonl", lines(
            {"kind": 0, "v": {"version": 3, "sessionId": "s1", "requests": []}},
            {"kind": 2, "k": ["requests"], "v": [request]},
            {"kind": 1, "k": ["requests", 0, "completionTokens"], "v": 300},
            {"kind": 1, "k": ["requests", 0, "result"],
             "v": {"metadata": {"promptTokens": 4000, "outputTokens": 100, "resolvedModel": "claude-sonnet-4-5"}}},
            {"kind": 1, "k": ["customTitle"], "v": "Named by the model"},
            # a turn that was taken back was still billed
            {"kind": 2, "k": ["requests"], "v": [], "i": 0},
            {"kind": 2, "k": ["requests"], "v": [{
                "requestId": "r2", "timestamp": 1790812900000, "modelId": "copilot/gpt-5",
                "modelTotals": [{"model": "gpt-5", "inputTokens": 5000, "cachedTokens": 3000, "outputTokens": 200}],
                "promptTokens": 9, "completionTokens": 9}]},
        ) + '{"kind":2,"k":["requests"],"v":[{"requestId":"half"')
        # the same request, copied from the window without a folder
        self.put("Code/User/globalStorage/emptyWindowChatSessions/s1.json", json.dumps(
            {"version": 3, "sessionId": "s1", "requests": [dict(
                request, completionTokens=300,
                result={"metadata": {"promptTokens": 4000, "resolvedModel": "claude-sonnet-4-5"}})]}))

        got = self.run_twice(copilot_vscode.ingest, roots=[user])
        self.assertEqual(sorted(got), ["copilot_vscode:r1", "copilot_vscode:r2:gpt-5"])
        self.assertEqual(self.numbers(got["copilot_vscode:r1"]), (4000, 0, 0, 300))
        self.assertEqual(self.numbers(got["copilot_vscode:r2:gpt-5"]), (2000, 3000, 0, 200))
        self.assertEqual(got["copilot_vscode:r1"]["provider"], "anthropic")
        self.assertEqual(self.session("copilot_vscode", "s1"), ("Named by the model", "/w/my app"))

        # the half line is finished by the next write
        log.write_text(log.read_text().rsplit("\n", 1)[0] + "\n" + lines(
            {"kind": 2, "k": ["requests"], "v": [{"requestId": "r3", "timestamp": 1790813000000,
                                                  "modelId": "copilot/gpt-5", "promptTokens": 10,
                                                  "completionTokens": 5}]}), encoding="utf-8")
        got = self.run_twice(copilot_vscode.ingest, roots=[user])
        self.assertEqual(self.numbers(got["copilot_vscode:r3"]), (10, 0, 0, 5))

    def copilot_log(self, sid, *events):
        return self.put("copilot/session-state/%s/events.jsonl" % sid, lines(*events), "a")

    def test_copilot_cli_usage_records(self):
        from tally.ingest import copilot

        def record(seq, ts, **extra):
            return {"type": "session.usage_record", "id": "e%s%s" % (seq, ts), "timestamp": ts, **extra,
                    "data": {"usage": {
                        "model": "claude-sonnet-4.5", "inputTokens": 1000, "cacheReadTokens": 700,
                        "cacheWriteTokens": 200, "outputTokens": 50, "reasoningTokens": 20, "cost": 1,
                        "duration": 900, "accounting": {"sourceSessionId": "a", "sequence": seq,
                                                        "usageId": "call-%s" % seq}}}}

        start = {"type": "session.start", "id": "s", "timestamp": "2026-10-01T00:00:00Z",
                 "data": {"context": {"cwd": "/w/cli"}}}
        self.put("copilot/session-state/a/workspace.yaml",
                 "cwd: /w/cli\nsummary: the first message\nname: the first message\n")
        total = {"type": "session.shutdown", "id": "d", "timestamp": "2026-10-01T02:00:00Z", "data": {
            "modelMetrics": {"claude-sonnet-4.5": {"usage": {"inputTokens": 2000, "outputTokens": 100}}}}}
        self.copilot_log("a", start, record(1, "2026-10-01T01:00:00Z"), record(2, "2026-10-01T01:01:00Z"), total)
        # a fork carries the same records, one of them copied later
        self.copilot_log("b", start, record(1, "2026-10-01T03:00:00Z", occurredAt="2026-10-01T01:00:00Z"))

        got = self.run_twice(copilot.ingest, roots=[self.root / "copilot"])
        self.assertEqual(len(got), 2)
        for row in got.values():
            self.assertEqual(self.numbers(row), (100, 700, 200, 50))
            self.assertIsNone(row["reported_cost"])  # "cost" is a premium request multiplier, not money
            self.assertEqual(row["kind"], "turn")
        self.assertEqual(sorted(r["time"] for r in got.values()), [1790816400000, 1790816460000])
        self.assertEqual(self.session("copilot", "a"), ("", "/w/cli"))

        self.put("copilot/session-state/a/workspace.yaml", "cwd: /w/cli\nname: Mine\nuser_named: true\n")
        self.run_twice(copilot.ingest, roots=[self.root / "copilot"])
        self.assertEqual(self.session("copilot", "a"), ("Mine", "/w/cli"))

    def test_copilot_cli_shutdown_totals_restart_with_each_run(self):
        from tally.ingest import copilot

        def shutdown(n, ts, inp, out):
            return {"type": "session.shutdown", "id": n, "timestamp": ts, "data": {"modelMetrics": {"gpt-5": {
                "usage": {"inputTokens": inp, "cacheReadTokens": 0, "cacheWriteTokens": 0, "outputTokens": out}}}}}

        # what an earlier version of Tally wrote for this session, now replaced
        db.insert_events(self.conn, [db.make_event(
            "copilot:c:shutdown:gpt-5", "copilot", "c", "Copilot CLI", "openai", "gpt-5", "session", 1, 9, 0, 0, 9)])
        self.copilot_log("c", shutdown("d1", "2026-10-01T01:00:00Z", 1000, 10))
        got = self.run_twice(copilot.ingest, roots=[self.root / "copilot"])
        self.assertEqual([self.numbers(r) for r in got.values()], [(1000, 0, 0, 10)])

        self.copilot_log("c", {"type": "session.resume", "id": "r", "timestamp": "2026-10-02T00:00:00Z", "data": {}},
                         shutdown("d2", "2026-10-02T01:00:00Z", 3000, 30))
        got = self.run_twice(copilot.ingest, roots=[self.root / "copilot"])
        self.assertEqual(sorted(r["input"] for r in got.values()), [1000, 3000])

    def copilot_put(self, home, *events):
        """One session's log, written anew under `home`, then read."""
        from tally.ingest import copilot

        self.put("%s/session-state/s/events.jsonl" % home, lines(*events))
        copilot.ingest(self.conn, roots=[self.root / home])
        return sum(r["input"] + r["output"] for r in self.rows().values())

    @staticmethod
    def copilot_record(seq, inp):
        return {"type": "session.usage_record", "id": "rec%s" % seq, "timestamp": "2026-10-01T01:00:00Z", "data": {
            "usage": {"model": "gpt-5", "inputTokens": inp,
                      "accounting": {"sourceSessionId": "s", "sequence": seq, "usageId": "u%s" % seq}}}}

    @staticmethod
    def copilot_call(n, usage):
        return {"type": "assistant.usage", "id": "call%s" % n, "timestamp": "2026-10-01T01:00:00Z",
                "data": {"model": "gpt-5", "usage": usage}}

    @staticmethod
    def copilot_end(n, metrics):
        return {"type": "session.shutdown", "id": "end%s" % n, "timestamp": "2026-10-01T02:00:00Z",
                "data": {"modelMetrics": {"gpt-5": metrics}}}

    def test_copilot_a_copied_or_moved_session_keeps_its_calls(self):
        records = [self.copilot_record(1, 100), self.copilot_record(2, 20)]
        self.assertEqual(self.copilot_put("a", *records), 120)
        self.assertEqual(self.copilot_put("b", *records), 120)

    def test_copilot_first_read_takes_back_only_what_it_replaces(self):
        def old_row(ev_id, inp):
            db.insert_events(self.conn, [db.make_event(
                ev_id, "copilot", "s", "Copilot CLI", "openai", "gpt-5", "turn", 1, inp, 0, 0, 0)])

        # 2.4.2 read these two forms; the second run finds them under the ids it used
        old_row("copilot:s:call1", 10)
        self.assertEqual(self.copilot_put("a", self.copilot_call(1, {"input_tokens": 10})), 10)
        self.conn.execute("UPDATE events SET input=0, calls=0")
        old_row("copilot:s:shutdown:gpt-5", 25)
        self.assertEqual(self.copilot_put("b", self.copilot_end(1, {"inputTokens": 25})), 25)
        # the log was cut down before the new version first saw it
        self.assertEqual(self.copilot_put("c", {"type": "session.start", "data": {}}), 25)

    def test_copilot_a_total_covered_by_its_calls_leaves_no_difference(self):
        ten, fifteen = self.copilot_call(1, {"inputTokens": 10}), self.copilot_call(2, {"inputTokens": 15})
        end = self.copilot_end(1, {"usage": {"inputTokens": 25}})
        self.assertEqual(self.copilot_put("a", ten, end), 25)
        self.assertEqual(self.copilot_put("a", ten, fifteen, end), 25)

    def test_copilot_keeps_the_total_id_of_2_4_2(self):
        def end(n, inp):
            return self.copilot_end(n, {"usage": {"inputTokens": inp}})

        resume = {"type": "session.resume", "id": "r", "data": {}}
        self.assertEqual(self.copilot_put("a", end(1, 25)), 25)
        self.assertEqual(list(self.rows()), ["copilot:s:shutdown:gpt-5"])
        self.assertEqual(self.copilot_put("a", end(1, 25), resume, end(2, 30)), 55)
        self.assertEqual(sorted(self.rows()), ["copilot:s:shutdown:end2:gpt-5", "copilot:s:shutdown:gpt-5"])

    def test_copilot_an_older_form_after_a_run_with_records_counts(self):
        newer = [self.copilot_record(1, 11), self.copilot_end(1, {"usage": {"inputTokens": 11}})]
        resume = {"type": "session.resume", "id": "r", "data": {}}
        older = [self.copilot_call(2, {"inputTokens": 25}), self.copilot_end(2, {"usage": {"inputTokens": 25}})]
        self.assertEqual(self.copilot_put("a", *newer, resume, *older), 36)

    def test_copilot_a_call_without_an_id_keeps_the_one_2_4_2_gave(self):
        def call(usage_in, **data):
            return {"type": "assistant.usage", "timestamp": "2026-10-01T01:00:00Z",
                    "data": dict(data, model="gpt-5", usage={"inputTokens": usage_in})}

        start = {"type": "session.start", "data": {"note": "a\u2028b"}}  # 2.4.2 saw two lines in this one
        text = json.dumps(start, ensure_ascii=False) + "\n\n" + lines(call(10, interactionId="ix"), call(3, apiCallId="p"))
        self.put("a/session-state/s/events.jsonl", text)
        db.insert_events(self.conn, [db.make_event(
            "copilot:s:ix", "copilot", "s", "Copilot CLI", "openai", "gpt-5", "turn", 1, 10, 0, 0, 0)])
        from tally.ingest import copilot

        copilot.ingest(self.conn, roots=[self.root / "a"])
        self.put("a/session-state/s/events.jsonl", lines(call(2)), "a")
        copilot.ingest(self.conn, roots=[self.root / "a"])
        self.assertEqual({r["id"]: r["input"] for r in self.rows().values()},
                         {"copilot:s:ix": 10, "copilot:s:4": 3, "copilot:s:5": 2})

    def test_copilot_two_calls_under_one_interaction_still_add_up_to_the_total(self):
        calls = [{"type": "assistant.usage", "data": {"interactionId": "ix", "usage": {"inputTokens": n}}}
                 for n in (10, 15)]
        self.assertEqual(self.copilot_put("a", *calls, self.copilot_end(1, {"usage": {"inputTokens": 25}})), 25)

    def test_copilot_vscode_requests_without_an_id(self):
        from tally.ingest import copilot_vscode

        def asked(ms):
            return {"timestamp": ms, "modelId": "copilot/claude-sonnet-4.5"}

        def result(place, prompt, out):
            return {"kind": 1, "k": ["requests", place, "result", "metadata"],
                    "v": {"promptTokens": prompt, "outputTokens": out, "resolvedModel": "claude-sonnet-4.5"}}

        def read(*entries):
            self.put("u/workspaceStorage/h/chatSessions/c.jsonl", lines(*entries))
            copilot_vscode.ingest(self.conn, roots=[self.root / "u"])
            return sum(r["input"] + r["output"] for r in self.rows().values())

        start = {"kind": 0, "v": {"requests": []}}
        self.assertEqual(read(start, {"kind": 2, "k": ["requests"], "v": [asked(1786600000000)]},
                              result(0, 3400, 420)), 3820)
        self.assertEqual(read(start, {"kind": 2, "k": ["requests"], "v": [asked(1786600000000), asked(1786600000001)]},
                              result(0, 3400, 420), result(1, 10, 1)), 3831)
        # the first is taken out and the log written anew: the second has another place now, and is the same request
        self.assertEqual(read({"kind": 0, "v": {"requests": [dict(asked(1786600000001), result={"metadata": {
            "promptTokens": 10, "outputTokens": 1, "resolvedModel": "claude-sonnet-4.5"}})]}}), 3831)

    def vscode_put(self, home, *requests):
        from tally.ingest import copilot_vscode

        self.put("%s/workspaceStorage/h/chatSessions/s.json" % home,
                 json.dumps({"version": 3, "sessionId": "s", "requests": list(requests)}))
        copilot_vscode.ingest(self.conn, roots=[self.root / home])
        return sum(r["input"] + r["output"] for r in self.rows().values())

    def test_copilot_vscode_model_totals_in_any_order(self):
        a, b = {"model": "a", "inputTokens": 100}, {"model": "b", "inputTokens": 200}
        request = {"requestId": "r", "timestamp": 1790812800000, "modelId": "copilot/a", "promptTokens": 70,
                   "completionTokens": 1}
        self.assertEqual(self.vscode_put("u", request), 71)
        self.assertEqual(self.vscode_put("u", dict(request, modelTotals=[a, b])), 300)
        self.assertEqual(self.vscode_put("u", dict(request, modelTotals=[b, a])), 300)
        # an older copy elsewhere, from before the totals or with fewer of them, adds and takes nothing
        self.assertEqual(self.vscode_put("copy", request), 300)
        done = dict(request, modelTotals=[dict(a, outputTokens=5), b])
        self.assertEqual(self.vscode_put("u", done), 305)
        self.assertEqual(self.vscode_put("older", dict(request, modelTotals=[a, b])), 305)

    def test_copilot_vscode_a_title_that_is_the_first_message_is_not_one(self):
        from tally.ingest import copilot_vscode

        request = {"requestId": "r", "timestamp": 1790812800000, "modelId": "copilot/a", "promptTokens": 1,
                   "message": {"text": "my private question about x\nand more"}}
        # a chat saved by an older VS Code, saved again by a newer one
        self.put("u/workspaceStorage/h/chatSessions/s.json", json.dumps(
            {"version": 3, "sessionId": "s", "customTitle": "my private question about x", "requests": [request]}))
        copilot_vscode.ingest(self.conn, roots=[self.root / "u"])
        self.assertEqual(self.session("copilot_vscode", "s")[0], "")

    def test_a_whole_json_file_above_the_limit_is_left_alone(self):
        from tally.ingest import auggie, copilot_vscode

        request = {"requestId": "r", "timestamp": 1790812800000, "modelId": "copilot/a", "promptTokens": 70}
        exchange = {"exchange": {"request_id": "q", "response_nodes": [
            {"token_usage": {"input_tokens": 3}}]}, "finishedAt": "2026-10-01T00:00:00Z"}
        self.put("augment/sessions/a.json", json.dumps({"sessionId": "a", "chatHistory": [exchange]}))
        self.vscode_put("u", request)
        auggie.ingest(self.conn, roots=[self.root / "augment"])
        self.assertEqual(len(self.rows()), 2)
        with mock.patch.object(copilot_vscode, "MAX_BYTES", 10), mock.patch.object(auggie, "MAX_BYTES", 10):
            self.put("augment/sessions/a.json", json.dumps({"sessionId": "a", "chatHistory": []}) + " " * 20)
            self.vscode_put("u", dict(request, promptTokens=1))
            auggie.ingest(self.conn, roots=[self.root / "augment"])
            self.assertEqual(sorted(r["input"] for r in self.rows().values()), [3, 70])

    def test_a_token_field_that_is_no_number_skips_its_row_only(self):
        from tally.ingest import auggie, commandcode, copilot_vscode, junie, mux, openwebui, zed

        bad = "12"
        self.copilot_put("copilot", self.copilot_call(1, {"inputTokens": bad, "outputTokens": 9}),
                         self.copilot_call(2, {"inputTokens": 1}))

        base = {"timestamp": 1790812800000, "modelId": "copilot/a"}
        self.vscode_put("u", dict(base, requestId="v1", promptTokens=bad, completionTokens=9),
                        dict(base, requestId="v2", modelTotals=[{"model": "a", "inputTokens": bad, "outputTokens": 9}]),
                        dict(base, requestId="v3", modelTotals=5, promptTokens=1))

        def answer(ts, inp):
            return {"kind": "SessionA2uxEvent", "timestampMs": ts, "event": {"agentEvent": {
                "kind": "LlmResponseMetadataEvent", "modelUsage": [{"model": "m", "inputTokens": inp,
                                                                    "outputTokens": 9, "time": bad}]}}}

        self.put("junie/sessions/s/events.jsonl", lines(answer(1790812800000, bad), answer(1790812900000, 1)))

        def exchange(rid, inp):
            return {"exchange": {"request_id": rid, "response_nodes": [
                {"token_usage": {"input_tokens": inp, "output_tokens": 9}}]}, "finishedAt": "2026-10-01T00:00:00Z"}

        self.put("augment/sessions/a.json", json.dumps({"chatHistory": [exchange("g1", bad), exchange("g2", 1)]}))

        def reply(eid, inp):
            return {"type": "message", "id": eid, "timestamp": "2026-10-01T00:00:00Z", "model": "m",
                    "message": {"role": "assistant"}, "usage": {"inputTokens": inp, "outputTokens": 9}}

        self.put("cc/p/s.jsonl", lines(reply("c1", bad), reply("c2", 1)))

        def said(mid, inp):
            return {"id": mid, "role": "assistant", "metadata": {
                "model": "openai:gpt-5", "timestamp": 1790812800000, "usage": {"inputTokens": inp, "outputTokens": 9}}}

        self.put("mux/sessions/w/chat.jsonl", lines(said("x1", bad), said("x2", 1)))

        (self.root / "owui").mkdir()
        with closing(sqlite3.connect(self.root / "owui/webui.db")) as wdb:
            wdb.execute("CREATE TABLE chat_message (id TEXT PRIMARY KEY, chat_id TEXT, role TEXT, model_id TEXT,"
                        " usage JSON, created_at BIGINT)")
            for mid, inp in (("o1", bad), ("o2", 1)):
                wdb.execute("INSERT INTO chat_message VALUES (?,'c','assistant','m',?,1790812800)",
                            (mid, json.dumps({"input_tokens": inp, "output_tokens": 9})))
            wdb.commit()

        (self.root / "zed/threads").mkdir(parents=True)
        with closing(sqlite3.connect(self.root / "zed/threads/threads.db")) as zdb:
            zdb.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, updated_at TEXT, data_type TEXT, data BLOB)")
            for tid, inp in (("z1", bad), ("z2", 1)):
                zdb.execute("INSERT INTO threads VALUES (?, '2026-10-01T00:00:00Z', 'json', ?)", (tid, json.dumps(
                    {"model": {"model": "m"}, "cumulative_token_usage": {"input_tokens": inp, "output_tokens": 9}})))
            zdb.commit()

        for reader, home in ((junie, "junie"), (auggie, "augment"), (commandcode, "cc"), (mux, "mux"),
                             (openwebui, "owui"), (zed, "zed")):
            reader.ingest(self.conn, roots=[self.root / home])
        self.assertEqual(sorted(self.rows()), [
            "auggie:g2", "commandcode:c2:1790812800000", "copilot:s:call2", "copilot_vscode:v3",
            "junie:1790812900000:m:1:0:0:9:0", "mux:x2", "openwebui:o2", "zed:z2"])

    def test_zed_an_older_copy_of_a_thread_does_not_lower_it(self):
        from tally.ingest import zed

        for home, out in (("new", 50), ("old", 20)):
            (self.root / home / "threads").mkdir(parents=True)
            with closing(sqlite3.connect(self.root / home / "threads/threads.db")) as zdb:
                zdb.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, updated_at TEXT, data_type TEXT, data BLOB)")
                zdb.execute("INSERT INTO threads VALUES ('t', '2026-10-01T00:00:00Z', 'json', ?)", (json.dumps(
                    {"model": {"model": "m"}, "cumulative_token_usage": {"output_tokens": out}}),))
                zdb.commit()
            zed.ingest(self.conn, roots=[self.root / home])
        self.assertEqual([r["output"] for r in self.rows().values()], [50])

    def test_openwebui_openai_names(self):
        from tally.ingest import openwebui

        (self.root / "owui").mkdir()
        with closing(sqlite3.connect(self.root / "owui/webui.db")) as wdb:
            wdb.execute("CREATE TABLE chat_message (id TEXT PRIMARY KEY, chat_id TEXT, role TEXT, model_id TEXT,"
                        " usage JSON, created_at BIGINT)")
            wdb.execute("INSERT INTO chat_message VALUES ('m','c','assistant','gpt-5',?,1790812800)", (json.dumps(
                {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 60}}),))
            # as a proxy sends it, after Open WebUI added its own names: the cache counts are inside the input
            wdb.execute("INSERT INTO chat_message VALUES ('p','c','assistant','claude',?,1790812800)", (json.dumps(
                {"prompt_tokens": 100, "input_tokens": 100, "completion_tokens": 20, "output_tokens": 20,
                 "cache_read_input_tokens": 60, "cache_creation_input_tokens": 10}),))
            wdb.commit()
        got = self.run_twice(openwebui.ingest, roots=[self.root / "owui"])
        self.assertEqual(self.numbers(got["openwebui:m"]), (40, 60, 0, 20))
        self.assertEqual(self.numbers(got["openwebui:p"]), (30, 60, 10, 20))

    def test_junie_events(self):
        from tally.ingest import junie

        def response(ts, inp):
            return {"kind": "SessionA2uxEvent", "timestampMs": ts, "event": {"state": "IN_PROGRESS", "agentEvent": {
                "kind": "LlmResponseMetadataEvent", "modelUsage": [{
                    "model": "claude-sonnet-4-5", "cost": 0.02, "inputTokens": inp, "cacheInputTokens": 800,
                    "cacheCreateTokens": 40, "outputTokens": 60, "time": 1200}]}}}

        home = self.root / "junie"
        self.put("junie/sessions/index.jsonl", lines(
            {"sessionId": "s1", "projectDir": "/w/j", "taskName": "what was asked", "createdAt": 1}))
        self.put("junie/sessions/s1/events.jsonl",
                 lines({"kind": "UserPromptEvent", "prompt": "x"}, response(1790812800000, 100))
                 + '{"kind":"SessionA2uxEvent"')
        self.put("junie/sessions/s2/events.jsonl", lines(response(1790812800000, 100), response(1790812900000, 7)))

        got = self.run_twice(junie.ingest, roots=[home])
        self.assertEqual(sorted(self.numbers(r) for r in got.values()), [(7, 800, 40, 60), (100, 800, 40, 60)])
        self.assertEqual({r["reported_cost"] for r in got.values()}, {0.02})
        self.assertEqual({r["duration_ms"] for r in got.values()}, {1200})
        self.assertEqual(self.session("junie", "s1"), ("", "/w/j"))

    def test_auggie_old_json_sessions(self):
        from tally.ingest import auggie

        def exchange(rid, source="local", tokens=100):
            node = {"type": 10, "token_usage": {"input_tokens": tokens, "output_tokens": 20,
                                                "cache_read_input_tokens": 300, "cache_creation_input_tokens": 10}}
            return {"exchange": {"request_id": rid, "model_id": "claude-sonnet-4-5", "response_nodes": [
                {"type": 10, "token_usage": {"input_tokens": 1, "output_tokens": 1}}, node, {"type": 1}]},
                "finishedAt": "2026-10-01T00:00:00Z", "source": source}

        root = self.root / "augment"
        session = {"sessionId": "a1", "customTitle": "Mine", "title": "the first message",
                   "chatHistory": [exchange("q1"), exchange("q2", source="remote")]}
        self.put("augment/sessions/a1.json", json.dumps(session))
        self.put("augment/sessions/a2.json", json.dumps({"sessionId": "a2", "chatHistory": [exchange("q1")]}))
        got = self.run_twice(auggie.ingest, roots=[root])
        self.assertEqual(list(got), ["auggie:q1"])
        self.assertEqual(self.numbers(got["auggie:q1"]), (100, 300, 10, 20))
        self.assertEqual(self.session("auggie", "a1"), ("", ""))  # either name may be the first message

    def test_auggie_tree_sessions_and_their_forks(self):
        from tally.ingest import auggie

        entry = {"type": "message", "id": "aa11", "timestamp": "2026-10-01T00:00:00Z", "message": {
            "role": "assistant", "provider": "augment", "model": "claude-sonnet-4-5",
            "usage": {"input": 5, "output": 6, "cacheRead": 7, "cacheWrite": 8}}}
        for name in ("one", "two"):
            self.put("augment/sessions-v2/--w--/%s.jsonl" % name,
                     lines({"type": "session", "id": name, "cwd": "/w"}, entry,
                           {"type": "session_info", "id": "n", "name": "the first message"}) + '{"type":"message"')
        got = self.run_twice(auggie.ingest, roots=[self.root / "augment"])
        self.assertEqual([self.numbers(r) for r in got.values()], [(5, 7, 8, 6)])
        self.assertEqual([r["agent"] for r in got.values()], ["Auggie"])
        self.assertEqual({tuple(r) for r in self.conn.execute("SELECT title, project FROM sessions")}, {("", "/w")})

    def test_auggie_tree_line_with_a_count_that_is_no_number_is_the_only_one_skipped(self):
        from tally.ingest import auggie

        def reply(eid, inp):
            return {"type": "message", "id": eid, "timestamp": "2026-10-01T00:00:00Z", "message": {
                "role": "assistant", "model": "m", "usage": {"input": inp, "output": 6}}}

        self.put("augment/sessions-v2/--w--/s.jsonl",
                 lines({"type": "session", "id": "s", "cwd": "/w"}, reply("a", "many"), reply("b", [1]), reply("c", 5)))
        got = self.run_twice(auggie.ingest, roots=[self.root / "augment"])
        self.assertEqual([r["input"] for r in got.values()], [5])

    def test_auggie_a_log_written_anew_keeps_what_was_counted(self):
        from tally.ingest import auggie

        def reply(eid, inp):
            return {"type": "message", "id": eid, "timestamp": "2026-10-01T00:00:00Z", "message": {
                "role": "assistant", "model": "m", "usage": {"input": inp}}}

        def read(*replies):
            self.put("augment/sessions-v2/--w--/s.jsonl",
                     lines({"type": "session", "id": "s", "cwd": "/w"}, *replies))
            auggie.ingest(self.conn, roots=[self.root / "augment"])
            return sum(r["input"] for r in self.rows().values())

        self.assertEqual(read(reply("a", 7)), 7)
        self.assertEqual(read(reply("a", 7)), 7)
        self.assertEqual(read(reply("a", 7), reply("b", 5)), 12)
        self.assertEqual(read(reply("b", 5)), 12)
        self.assertEqual(read(reply("a", 8)), 13)  # a call that is known is brought up to date

    def test_auggie_an_interrupted_answer_that_reports_usage_counts(self):
        from tally.ingest import auggie

        def exchange(rid, done, **usage):
            return {"completed": done, "finishedAt": "2026-10-14T11:00:05.000Z", "exchange": {
                "request_id": rid, "model_id": "claude-sonnet-4-5", "response_nodes": [{"token_usage": usage}]}}

        self.put("augment/sessions/a.json", json.dumps({"sessionId": "a", "chatHistory": [
            exchange("q1", True, input_tokens=2200, output_tokens=310, cache_read_input_tokens=1500,
                     cache_creation_input_tokens=400),
            exchange("q2", False, input_tokens=999, output_tokens=50)]}))
        got = self.run_twice(auggie.ingest, roots=[self.root / "augment"])
        self.assertEqual(sum(sum(self.numbers(r)) for r in got.values()), 5459)

    def test_commandcode_sessions_and_forks(self):
        from tally.ingest import commandcode

        def reply(eid, inp):
            return {"type": "message", "id": eid, "parentId": None, "timestamp": "2026-10-01T00:00:00.000Z",
                    "message": {"role": "assistant", "content": []}, "model": "deepseek/deepseek-v3",
                    "usage": {"inputTokens": inp, "outputTokens": 30, "cacheReadTokens": 600,
                              "cacheWriteTokens": 100, "costUsd": 0.5}}

        head = {"type": "session", "version": 3, "id": "s1", "timestamp": "2026-10-01T00:00:00Z", "cwd": "/w/cc"}
        root = self.root / "cc/projects"
        self.put("cc/projects/w-cc/s1.jsonl", lines(head, reply("e1", 1000), reply("e2", 900),
                                                    {"type": "session_info", "id": "n", "name": "Named"})
                 + '{"type":"message","id":"half"')
        self.put("cc/projects/w-cc/s2.jsonl", lines(dict(head, id="s2"), reply("e1", 1000)))
        self.put("cc/projects/w-cc/s1.checkpoints.jsonl", lines(head, reply("e9", 1000)))
        got = self.run_twice(commandcode.ingest, roots=[root])
        self.assertEqual(sorted(self.numbers(r) for r in got.values()), [(200, 600, 100, 30), (300, 600, 100, 30)])
        self.assertEqual({r["reported_cost"] for r in got.values()}, {None})  # their own guess from a price list
        self.assertEqual(self.session("commandcode", "s1"), ("Named", "/w/cc"))

    def test_mux_history_archive_forks_and_headless(self):
        from tally.ingest import mux

        def reply(mid, **meta):
            return {"id": mid, "role": "assistant", "parts": [], "metadata": {
                "model": "anthropic:claude-opus-4-6", "timestamp": 1790812800000, "duration": 1500,
                "usage": {"inputTokens": 1000, "outputTokens": 80, "cachedInputTokens": 700, "reasoningTokens": 30},
                "providerMetadata": {"anthropic": {"cacheCreationInputTokens": 200}}, **meta}}

        root = self.root / "xum"
        self.put("xum/config.json", json.dumps({"projects": [["/w/mux", {"workspaces": [
            {"id": "w1", "name": "branch-a", "title": "Named"}]}]]}))
        self.put("xum/sessions/w1/chat-archive.jsonl", lines(reply("assistant-1")))
        self.put("xum/sessions/w1/chat.jsonl", lines(
            {"id": "u", "role": "user", "metadata": {}},
            reply("assistant-2", toolModelUsages=[{"toolName": "advisor", "model": "openai:gpt-5",
                                                   "usage": {"inputTokens": 4, "outputTokens": 2}}]))
            + '{"id":"assistant-3"')
        self.put("xum/sessions/w2/chat.jsonl", lines(reply("assistant-1")))  # a fork
        self.put("xum/sessions/w1/headless-usage.jsonl", lines(
            {"timestamp": 1790812800500, "source": "status", "model": "openai:gpt-5-mini",
             "usage": {"inputTokens": 11, "outputTokens": 3}}))
        got = self.run_twice(mux.ingest, roots=[root])
        self.assertEqual(len(got), 4)
        self.assertEqual(self.numbers(got["mux:assistant-1"]), (100, 700, 200, 80))
        self.assertEqual(self.numbers(got["mux:assistant-2:tool:0"]), (4, 0, 0, 2))
        self.assertEqual((got["mux:assistant-2"]["provider"], got["mux:assistant-2"]["model"]),
                         ("anthropic", "claude-opus-4-6"))
        self.assertEqual(self.session("mux", "w1"), ("Named", "/w/mux"))

    def test_mux_side_calls_of_a_finished_subagent_moved_to_its_parent(self):
        from tally.ingest import mux

        def call(ms):
            return {"timestamp": ms, "model": "openai:gpt-5-mini", "usage": {"inputTokens": 11, "outputTokens": 3}}

        root = self.root / "xum"
        log = self.put("xum/sessions/child/headless-usage.jsonl", lines(call(1790812800000)))
        mux.ingest(self.conn, roots=[root])
        # tidying up: the child's folder goes, its side calls (one of them never seen) move under the parent
        self.put("xum/sessions/parent/subagent-transcripts/child/headless-usage.jsonl",
                 lines(call(1790812800000), call(1790812900000)))
        log.unlink()
        got = self.run_twice(mux.ingest, roots=[root])
        self.assertEqual(sorted(r["session"] for r in got.values()), ["child", "parent"])

    def test_openwebui_messages(self):
        from tally.ingest import openwebui

        root = self.root / "owui"
        root.mkdir()

        def add(wdb, chat, mid, usage, ts=1790812800, role="assistant"):
            wdb.execute("INSERT INTO chat_message VALUES (?,?,?,?,?,?,?)", (
                "%s-%s" % (chat, mid), chat, role, "gpt-5", json.dumps(usage) if usage else None, ts, ts))
            wdb.commit()

        with closing(sqlite3.connect(root / "webui.db")) as wdb:
            wdb.execute("PRAGMA journal_mode=WAL")
            wdb.execute("CREATE TABLE chat_message (id TEXT PRIMARY KEY, chat_id TEXT, role TEXT, model_id TEXT,"
                        " usage JSON, created_at BIGINT, updated_at BIGINT)")
            add(wdb, "c1", "m1", {"input_tokens": 1000, "output_tokens": 50,
                                  "prompt_tokens_details": {"cached_tokens": 600}})
            add(wdb, "c2", "m1", {"input_tokens": 1000, "output_tokens": 50,
                                  "prompt_tokens_details": {"cached_tokens": 600}})  # a cloned chat
            add(wdb, "c1", "m2", {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 90,
                                  "cache_creation_input_tokens": 4})
            add(wdb, "c1", "m3", None)
            got = self.run_twice(openwebui.ingest, roots=[root])
            self.assertEqual(sorted(got), ["openwebui:m1", "openwebui:m2"])
            self.assertEqual(self.numbers(got["openwebui:m1"]), (400, 600, 0, 50))
            self.assertEqual(self.numbers(got["openwebui:m2"]), (10, 90, 4, 5))
            self.assertEqual(got["openwebui:m1"]["time"], 1790812800000)

            add(wdb, "c1", "m4", {"input_tokens": 1, "output_tokens": 1}, ts=1790812900)
            got = self.run_twice(openwebui.ingest, roots=[root])
        self.assertIn("openwebui:m4", got)


class PrivacyTest(ReaderTest.__base__):
    """What is planted in first messages, tool results and account fields is in no request to the hub."""

    setUp, tearDown, put = ReaderTest.setUp, ReaderTest.tearDown, ReaderTest.put

    def test_no_planted_word_is_in_the_packed_request(self):
        import gzip

        from tally import collect
        from tally.ingest import auggie, commandcode, copilot, copilot_vscode, junie, mux, openwebui, zed

        ask, got, who = "PLANTED-ASK", "PLANTED-RESULT", "planted@account.example"
        ms, iso = 1790812800000, "2026-10-01T00:00:00Z"

        self.put("copilot/session-state/s/workspace.yaml", "cwd: /w/p\nname: %s\nsummary: %s\nuser: %s\n"
                 % (ask, ask, who))
        self.put("copilot/session-state/s/events.jsonl", lines(
            {"type": "session.start", "timestamp": iso, "data": {"context": {"cwd": "/w/p"}, "account": who}},
            {"type": "user.message", "data": {"content": ask}},
            {"type": "tool.execution_complete", "data": {"result": got}},
            {"type": "assistant.usage", "id": "c", "timestamp": iso,
             "data": {"model": "gpt-5", "usage": {"inputTokens": 1}, "user": who, "prompt": ask}}))

        request = {"requestId": "r", "timestamp": ms, "modelId": "copilot/gpt-5", "promptTokens": 1,
                   "message": {"text": ask}, "response": [{"kind": "toolInvocationSerialized", "resultDetails": got}],
                   "result": {"metadata": {"toolCallRounds": [{"response": got}], "user": who}}}
        self.put("vs/workspaceStorage/h/chatSessions/s.json", json.dumps(
            {"version": 3, "customTitle": ask, "requesterUsername": who, "requests": [request]}))

        self.put("junie/sessions/index.jsonl", lines({"sessionId": "s", "projectDir": "/w/p", "taskName": ask,
                                                      "user": who}))
        self.put("junie/sessions/s/events.jsonl", lines(
            {"kind": "UserPromptEvent", "prompt": ask}, {"kind": "ToolResultEvent", "result": got},
            {"kind": "SessionA2uxEvent", "timestampMs": ms, "event": {"agentEvent": {
                "kind": "LlmResponseMetadataEvent", "account": who,
                "modelUsage": [{"model": "m", "inputTokens": 1}]}}}))

        self.put("augment/sessions/a.json", json.dumps({
            "sessionId": "a", "title": ask, "customTitle": ask, "agentState": {"userEmail": who},
            "chatHistory": [{"finishedAt": iso, "exchange": {
                "request_id": "q", "request_message": ask, "response_text": got,
                "request_nodes": [{"tool_result_node": {"content": got}}],
                "response_nodes": [{"token_usage": {"input_tokens": 1}}]}}]}))
        self.put("augment/sessions-v2/--w--/t.jsonl", lines(
            {"type": "session", "id": "t", "cwd": "/w/p", "user": who},
            {"type": "message", "id": "u", "message": {"role": "user", "content": ask}},
            {"type": "message", "id": "o", "message": {"role": "toolResult", "content": got}},
            {"type": "message", "id": "a", "timestamp": iso,
             "message": {"role": "assistant", "model": "m", "content": got, "usage": {"input": 1}}},
            {"type": "session_info", "id": "n", "name": ask}))

        self.put("cc/p/s.jsonl", lines(
            {"type": "session", "id": "s", "cwd": "/w/p", "userEmail": who},
            {"type": "message", "id": "u", "message": {"role": "user", "content": ask}},
            {"type": "message", "id": "t", "message": {"role": "tool", "content": got}},
            {"type": "message", "id": "a", "timestamp": iso, "model": "m", "account": who,
             "message": {"role": "assistant", "content": got}, "usage": {"inputTokens": 1}}))

        self.put("mux/config.json", json.dumps({"account": who, "projects": [["/w/p", {"workspaces": [
            {"id": "w", "name": ask}]}]]}))
        self.put("mux/sessions/w/chat.jsonl", lines(
            {"id": "u", "role": "user", "parts": [{"text": ask}]},
            {"id": "a", "role": "assistant", "parts": [{"type": "dynamic-tool", "output": got}], "metadata": {
                "model": "openai:gpt-5", "timestamp": ms, "usage": {"inputTokens": 1}, "user": who}}))

        (self.root / "owui").mkdir()
        with closing(sqlite3.connect(self.root / "owui/webui.db")) as wdb:
            wdb.execute("CREATE TABLE user (id TEXT, email TEXT)")
            wdb.execute("CREATE TABLE chat (id TEXT, title TEXT)")
            wdb.execute("CREATE TABLE chat_message (id TEXT PRIMARY KEY, chat_id TEXT, user_id TEXT, role TEXT,"
                        " content TEXT, output TEXT, model_id TEXT, usage JSON, created_at BIGINT)")
            wdb.execute("INSERT INTO user VALUES ('1', ?)", (who,))
            wdb.execute("INSERT INTO chat VALUES ('c', ?)", (ask,))
            wdb.execute("INSERT INTO chat_message VALUES ('m','c',?,'assistant',?,?,'m',?,1790812800)",
                        (who, ask, got, json.dumps({"input_tokens": 1, "user": who})))
            wdb.commit()

        (self.root / "zed/threads").mkdir(parents=True)
        with closing(sqlite3.connect(self.root / "zed/threads/threads.db")) as zdb:
            zdb.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, updated_at TEXT, data_type TEXT, data BLOB)")
            zdb.execute("INSERT INTO threads VALUES ('t', ?, 'json', ?)", (iso, json.dumps({
                "model": {"model": "m"}, "cumulative_token_usage": {"input_tokens": 1}, "account": who,
                "messages": [{"User": {"content": [ask]}}, {"Agent": {"tool_results": got}}]})))
            zdb.commit()

        for reader, home in ((copilot, "copilot"), (copilot_vscode, "vs"), (junie, "junie"), (auggie, "augment"),
                             (commandcode, "cc"), (mux, "mux"), (openwebui, "owui"), (zed, "zed")):
            reader.ingest(self.conn, roots=[self.root / home])
        events = collect._pending(self.conn, "events", db.EVENT_COLUMNS, 0)
        sessions = collect._pending(self.conn, "sessions", collect.SESSION_COLUMNS, 0)
        sent = gzip.decompress(collect._pack("d", events, sessions)).decode()
        self.assertEqual({row[2] for row in events}, {"copilot", "copilot_vscode", "junie", "auggie", "commandcode",
                                                      "mux", "openwebui", "zed"})
        self.assertEqual(len(events), 9)  # every sample was read, Auggie's in both forms
        self.assertNotIn("PLANTED", sent.upper())


class RegistryTest(unittest.TestCase):
    def test_every_new_source_is_registered_labelled_and_on_a_plan(self):
        from tally import config
        from tally.ingest import INGESTORS, SOURCE_INFO

        meta = {s["id"]: s for s in SOURCE_INFO}
        for source in ("zed", "copilot_vscode", "junie", "auggie", "commandcode", "mux", "openwebui", "copilot"):
            self.assertIn(source, [name for name, _ in INGESTORS])
            self.assertIn(meta[source]["checked"], ("real", "code", "third"), source)
            self.assertNotEqual(config.subscription_of(source)["label"], source)

    def test_tools_known_only_through_third_parties_are_listed_as_unread(self):
        from tally.ingest import INGESTORS, UNREADABLE

        self.assertEqual(UNREADABLE["sample"], ("CodeBuddy IDE extension", "Kiro", "Muse Code"))
        self.assertFalse({"kiro", "muse"} & {name for name, _ in INGESTORS})


if __name__ == "__main__":
    unittest.main()
