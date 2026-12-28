"""A number no counter can have costs its own row: not the run, and not what is counted beside it."""

import datetime as dt
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tally import db
from tally.ingest import (amp, auggie, commandcode, copilot, copilot_vscode, dsh, iflow, junie, mux, openwebui, pi,
                          vibe, zed)

T = 1_790_000_000_000  # ms
# Above SQLite, above the hub's limit, below zero, not whole.
BAD = (2**64, 10**12 + 1, -5, 1.5)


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

    def lines(self, rel, rows):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return path

    def sqlite(self, rel, script, table, rows):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path)
        con.executescript(script)
        for row in rows:
            con.execute("INSERT INTO %s (%s) VALUES (%s)" % (table, ", ".join(row), ",".join("?" * len(row))),
                        tuple(row.values()))
        con.commit()
        con.close()

    def inputs(self):
        return [r[0] for r in self.conn.execute("SELECT input FROM events WHERE calls>0 ORDER BY input")]


class TestOnePlace(Case):
    def event(self, key, tokens=1, ms=T, **extra):
        return db.make_event(key, "tool", "s", "Tool", "openai", "gpt-5", "turn", ms, tokens, 0, 0, 0, **extra)

    def test_a_row_with_such_a_number_or_no_time_is_left_out_alone(self):
        rows = [self.event("n%d" % i, bad) for i, bad in enumerate(BAD + ("many", float("nan"), float("inf")))]
        rows += [self.event("t%d" % i, ms=bad) for i, bad in enumerate((None, 0, -1, 2**64, "soon", float("inf")))]
        db.insert_events(self.conn, rows + [self.event("good", 7)])
        db.insert_new_events(self.conn, rows)
        self.assertEqual([r[0] for r in self.conn.execute("SELECT id FROM events")], ["good"])

    def test_a_cost_that_is_no_amount_is_no_cost_and_the_row_stays(self):
        costs = ("many", -1, float("inf"), float("nan"), 10**400, 10**7)
        db.insert_events(self.conn, [self.event("c%d" % i, reported_cost=c, duration_ms=float("inf"))
                                     for i, c in enumerate(costs)] + [self.event("paid", reported_cost=0.5)])
        rows = dict(self.conn.execute("SELECT id, reported_cost FROM events").fetchall())
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows, {**{"c%d" % i: None for i in range(6)}, "paid": 0.5})


class TestReaders(Case):
    """One good row (input 7) and one for each bad number, in the form each tool writes."""

    def check(self, run):
        run()
        self.assertEqual(self.inputs(), [7])

    def rows(self, make):
        return [make(i, n) for i, n in enumerate((7,) + BAD)]

    def test_iflow(self):
        self.lines("f/projects/p/s1.jsonl", self.rows(lambda i, n: {
            "type": "assistant", "sessionId": "s1", "uuid": "u%d" % i, "timestamp": iso(T + i),
            "message": {"model": "m", "usage": {"input_tokens": n, "output_tokens": 1}}}))
        self.check(lambda: iflow.ingest(self.conn, roots=[self.root / "f"]))

    def test_step_code(self):
        def call(i, n, stamp=None):
            return {"type": "message", "id": "e%d" % i, "timestamp": stamp or iso(T + i * 1000), "message": {
                "role": "assistant", "model": "m", "provider": "p", "usage": {"input": n, "output": 1}}}
        self.lines("sc/--w--/a.jsonl", [{"type": "session", "id": "s1", "cwd": "/w", "timestamp": iso(T)}]
                   + self.rows(call) + [call(99, 3, 2**70)])
        self.check(lambda: pi.ingest_step(self.conn, sessions_root=self.root / "sc"))

    def test_dsh(self):
        self.lines("d/p/s1/session.jsonl", [{"type": "session", "id": "s1", "cwd": "/w"}] + self.rows(lambda i, n: {
            "type": "assistant/message", "seq": i + 1, "time": T + i, "data": {
                "turn": i, "step": 0, "message": {"source": {"model": "m"}},
                "usage": {"inputTokens": n, "outputTokens": 1}}}))
        self.check(lambda: dsh.ingest(self.conn, roots=[self.root / "d"]))

    def test_junie(self):
        self.lines("j/sessions/s1/events.jsonl", self.rows(lambda i, n: {"timestampMs": T + i, "event": {"agentEvent": {
            "kind": "LlmResponseMetadataEvent", "modelUsage": [{"model": "m", "inputTokens": n, "outputTokens": 1}]}}}))
        self.check(lambda: junie.ingest(self.conn, roots=[self.root / "j"]))

    def test_mux(self):
        self.lines("x/sessions/s1/chat.jsonl", self.rows(lambda i, n: {"id": "m%d" % i, "role": "assistant", "metadata": {
            "model": "a:b", "timestamp": T + i, "usage": {"inputTokens": n, "outputTokens": 1}}}))
        self.check(lambda: mux.ingest(self.conn, roots=[self.root / "x"]))

    def test_command_code(self):
        self.lines("cc/p/s1.jsonl", self.rows(lambda i, n: {
            "type": "message", "id": "e%d" % i, "timestamp": iso(T + i * 1000), "model": "m",
            "usage": {"inputTokens": n, "outputTokens": 1}, "message": {"role": "assistant"}}))
        self.check(lambda: commandcode.ingest(self.conn, roots=[self.root / "cc"]))

    def test_copilot_cli(self):
        self.lines("co/session-state/s1/events.jsonl", self.rows(lambda i, n: {
            "type": "assistant.usage", "id": "e%d" % i, "timestamp": iso(T + i * 1000),
            "data": {"model": "m", "inputTokens": n, "outputTokens": 1}}))
        self.check(lambda: copilot.ingest(self.conn, roots=[self.root / "co/session-state"]))

    def test_copilot_in_vs_code(self):
        requests = self.rows(lambda i, n: {"requestId": "r%d" % i, "timestamp": T + i, "modelId": "copilot/m",
                                           "promptTokens": n, "completionTokens": 1})
        self.lines("vs/globalStorage/emptyWindowChatSessions/s1.json", [{"requests": requests}])
        self.check(lambda: copilot_vscode.ingest(self.conn, roots=[self.root / "vs"]))

    def test_auggie(self):
        items = self.rows(lambda i, n: {"finishedAt": iso(T + i), "exchange": {"request_id": "r%d" % i, "response_nodes": [
            {"token_usage": {"input_tokens": n, "output_tokens": 1}}]}})
        self.lines("au/sessions/s1.json", [{"sessionId": "s1", "chatHistory": items}])
        self.check(lambda: auggie.ingest(self.conn, roots=[self.root / "au"]))

    def test_zed(self):
        self.sqlite("z/threads/threads.db", "CREATE TABLE threads (id TEXT, updated_at TEXT, data_type TEXT, data TEXT)",
                    "threads", self.rows(lambda i, n: {
                        "id": "t%d" % i, "updated_at": iso(T), "data_type": "json", "data": json.dumps(
                            {"model": {"model": "m"}, "cumulative_token_usage": {"input_tokens": n, "output_tokens": 1}})}))
        self.check(lambda: zed.ingest(self.conn, roots=[self.root / "z"]))

    def test_open_webui(self):
        self.sqlite("ow/webui.db", "CREATE TABLE chat_message (id TEXT, chat_id TEXT, model_id TEXT, role TEXT, "
                    "usage TEXT, created_at INTEGER)", "chat_message", self.rows(lambda i, n: {
                        "id": "m%d" % i, "chat_id": "c", "model_id": "m", "role": "assistant", "created_at": T // 1000 + i,
                        "usage": json.dumps({"prompt_tokens": n, "completion_tokens": 1})}))
        self.check(lambda: openwebui.ingest(self.conn, roots=[self.root / "ow"]))

    def test_a_ledger_entry_that_is_no_row_takes_no_message_with_it(self):
        (self.root / "am").mkdir()
        (self.root / "am/T-1.json").write_text(json.dumps({"id": "T-1", "created": T, "usageLedger": {"events": [
            {"id": "e1", "toMessageId": 2, "model": "m", "inputTokens": 2**64, "outputTokens": 1}]}, "messages": [
            {"messageId": 2, "role": "assistant", "usage": {"inputTokens": 7, "outputTokens": 1, "model": "m"}}]}))
        amp.ingest(self.conn, roots=[self.root / "am"])
        self.assertEqual(self.inputs(), [7])

    def test_a_total_that_is_no_number_leaves_the_single_calls(self):
        self.lines("v/session/s1/messages.jsonl", [{"role": "assistant", "timestamp": iso(T), "model": "m",
                                            "usage": {"prompt_tokens": 7, "completion_tokens": 1}}])
        (self.root / "v/session/s1/meta.json").write_text(json.dumps(
            {"session_id": "s1", "stats": {"session_prompt_tokens": 2**64, "session_completion_tokens": 1}}))
        vibe.ingest(self.conn, roots=[self.root / "v/session"])
        self.assertEqual(self.inputs(), [7])


if __name__ == "__main__":
    unittest.main()
