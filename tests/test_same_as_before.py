"""Healthy logs count the same as they did at `BEFORE`: the build of then reads them into a database, today's code goes
on with that database, and also reads them into one of its own. Every row of `events` is compared, all of it but
whether it has been sent. Skipped where the history does not reach back to `BEFORE` (a shallow clone, an archive).

The logs hold nothing that is meant to count otherwise since: no cache inside Goose's input, no reasoning or paid amount
in Hermes, no archived OpenClaw session. Those have tests of their own in `test_counting_fixes`.
"""

import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BEFORE = "6a17f7b"  # 2.6.1
WHEN = "2026-12-01T01:00:%02dZ"
SID = "01900000-1111-7000-8000-000000004559"

# Run in a process of its own, with the code to read with first on the path.
READ = r"""
import sys
from pathlib import Path
code, logs, database = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, code)
from tally import db
from tally.ingest import amp, claude, codex, cursor_cache, devin, droid, dsbot, openclaw, sqlite_agents, vibe
db.init_db(database)
conn = db.open_db(database)
db.keep_rows(conn)
for read in (lambda: dsbot.ingest(conn, logs / "ds.db"), lambda: codex.ingest(conn, logs / "c"),
             lambda: claude.ingest(conn, logs / "claude"), lambda: devin.ingest(conn, logs / "devin.db"),
             lambda: amp.ingest(conn, [logs / "a/threads"]), lambda: droid.ingest(conn, [logs / "d"]),
             lambda: openclaw.ingest(conn, [logs / "o"]), lambda: vibe.ingest(conn, [logs / "v"]),
             lambda: sqlite_agents.ingest_goose(conn, logs / "g.db"),
             lambda: sqlite_agents.ingest_hermes(conn, [logs / "h.db"]),
             lambda: cursor_cache.ingest(conn, logs / "cursor.json")):
    result = read()
    assert not (result or {}).get("error"), result
    conn.commit()
"""


def lines(path, *records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x) + "\n" for x in records), encoding="utf-8")


def database(path, *statements):
    src = sqlite3.connect(str(path))
    for statement in statements:
        src.execute(*statement) if isinstance(statement, tuple) else src.execute(statement)
    src.commit()
    src.close()


def write_logs(logs):
    def claude(key, second, **more):
        usage = dict({"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 300,
                      "cache_creation_input_tokens": 40, "cache_creation": {"ephemeral_1h_input_tokens": 10}},
                     **more.pop("usage", {}))
        return dict({"type": "assistant", "sessionId": "s", "timestamp": WHEN % second, "requestId": "req_" + key,
                     "cwd": "/work", "message": {"id": key, "model": "claude-opus-5-6", "usage": usage}}, **more)

    extra = [{"type": "advisor_message", "model": "claude-fable-5-2", "input_tokens": 7, "output_tokens": 3}]
    lines(logs / "claude/p/s.jsonl", {"type": "custom-title", "sessionId": "s", "customTitle": "Name"},
          {"type": "api-request", "id": "r", "timestamp": WHEN % 1}, claude("a", 2, requestRef="r"), claude("a", 3),
          claude("b", 4, usage={"iterations": extra}))
    lines(logs / "claude/p/fork.jsonl", claude("a", 2, sessionId="fork", forkedFrom={"sessionId": "s"}),
          claude("c", 9, sessionId="fork"))

    def codex(second, kind, payload):
        return {"timestamp": WHEN % second, "ordinal": second, "type": kind, "payload": payload}

    def usage(n):
        return {"input_tokens": n, "cached_input_tokens": n // 2, "output_tokens": n // 10}

    def total(second, so_far, last):
        info = dict({"total_token_usage": usage(so_far)}, **({"last_token_usage": usage(last)} if last else {}))
        return codex(second, "event_msg", {"type": "token_count", "info": info})

    def record(second, response, n):
        return codex(second, "token_usage_record", {"thread_id": SID, "response_id": response, "usage": usage(n)})

    lines(logs / "c/sessions" / ("rollout-2026-12-01T01-00-00-%s.jsonl" % SID),
          codex(0, "session_meta", {"id": SID, "cwd": "/work", "originator": "codex_cli"}),
          codex(1, "turn_context", {"model": "gpt-6.2-sol", "effort": "high"}),
          codex(2, "event_msg", {"type": "thread_settings_applied", "thread_settings": {"service_tier": "priority"}}),
          codex(3, "event_msg", {"type": "task_started"}),
          record(4, "r1", 100), total(5, 100, 100), total(6, 100, 100), total(7, 250, None),
          record(8, "broken-off", 40), codex(9, "event_msg", {"type": "task_started"}),
          codex(10, "compacted", {"compaction_response_id": "c1", "latest_token_usage_record": {
              "response_id": "c1", "thread_id": SID, "usage": usage(60)}}),
          total(11, 310, 60), codex(12, "event_msg", {"type": "token_count", "info": None}))

    def claw(entry, second, **usage):
        return {"type": "message", "id": entry, "timestamp": WHEN % second,
                "message": {"role": "assistant", "model": "m", "usage": usage}}

    nameless = claw(None, 5, input=10, output=2)
    del nameless["id"]
    lines(logs / "o/agents/x/sessions/s.jsonl", {"type": "session", "id": "s", "cwd": "/work"},
          {"type": "session_info", "name": "Name"}, {"type": "model_change", "modelId": "m", "provider": "p"},
          claw("a", 1, input=100, output=20, cacheRead=30, cacheWrite=5, totalTokens=120, cost={"total": 0.5}),
          claw("b", 2, inputTokens=10, outputTokens=2), claw("c", 2, inputTokens=10, outputTokens=2), nameless,
          {"type": "compaction", "id": "z", "timestamp": WHEN % 6, "model": "m", "usage": {"input": 9, "output": 1}})
    lines(logs / "o/agents/x/sessions/f.jsonl", {"type": "session", "id": "f"},
          claw("a", 1, input=100, output=20, cacheRead=30, cacheWrite=5, totalTokens=120), claw("d", 7, input=5))

    (logs / "a/threads").mkdir(parents=True)
    (logs / "a/threads/t.json").write_text(json.dumps({
        "id": "t", "title": "Name", "created": 1796086800000, "env": {"initial": {"trees": [{"uri": "file:///work"}]}},
        "usageLedger": {"events": [{"id": "e", "model": "m", "inputTokens": 100, "outputTokens": 20,
                                    "cacheReadInputTokens": 30, "totalTokens": 120, "costUsd": 0.25,
                                    "toMessageId": 1}]},
        "messages": [{"id": 1, "role": "assistant", "usage": {"inputTokens": 100, "outputTokens": 20}},
                     {"id": 2, "role": "assistant", "usage": {"inputTokens": 7, "outputTokens": 1}}]}), encoding="utf-8")

    lines(logs / "d/sessions/s.jsonl", {"type": "session_start", "id": "s", "title": "Name", "cwd": "/work"},
          {"type": "message", "id": "m", "timestamp": WHEN % 1, "message": {
              "role": "assistant", "model": "m", "usage": {"inputTokens": 10, "outputTokens": 2, "thinking": 3}}},
          {"type": "message", "timestamp": WHEN % 2, "message": {"role": "assistant", "usage": {"inputTokens": 4}}})
    (logs / "d/sessions/s.settings.json").write_text(json.dumps(
        {"model": "m", "tokenUsage": {"inputTokens": 14, "outputTokens": 2, "thinking": 3}}), encoding="utf-8")

    (logs / "v/logs/session/s").mkdir(parents=True)
    (logs / "v/logs/session/s/meta.json").write_text(json.dumps(
        {"session_id": "s", "title": "Name", "start_time": WHEN % 0, "working_directory": "/work", "stats": {
            "session_prompt_tokens": 30, "session_completion_tokens": 5, "session_cost": 0.5}}), encoding="utf-8")
    lines(logs / "v/logs/session/s/messages.jsonl",
          {"timestamp": WHEN % 1, "model": "devstral", "usage": {"prompt_tokens": 10, "completion_tokens": 2}},
          {"timestamp": WHEN % 2, "usage": {"prompt_tokens": 20, "completion_tokens": 3, "cached_tokens": 4}})

    said = "INSERT INTO message_nodes VALUES (?, 's', 1796000000, ?)"
    database(logs / "devin.db", "CREATE TABLE sessions(id TEXT, title, model, working_directory, last_activity_at)",
             "CREATE TABLE message_nodes(row_id INTEGER PRIMARY KEY, session_id TEXT, created_at, chat_message)",
             "INSERT INTO sessions VALUES ('s', 'Name', 'swe-2', '/work', 100)",
             (said, (1, json.dumps({"role": "assistant", "metadata": {
                 "request_id": "q", "generation_model": "swe-2-1", "metrics": {
                     "input_tokens": 10, "output_tokens": 2, "cache_read_tokens": 3, "total_time_ms": 900}}}))),
             (said, (2, json.dumps({"role": "assistant", "metadata": {
                 "metrics": {"input_tokens": 4}, "response_dimensions": [
                     {"uid": "model", "kind": {"Metric": {"value": "swe-2-flash"}}}]}}))))

    database(logs / "ds.db", "CREATE TABLE calls(key, session, time, provider, model, kind, input, cache_read, "
             "cache_write, output)", "CREATE TABLE owners(session, owner, name)",
             "INSERT INTO owners VALUES ('s', 'o', 'Name')",
             "INSERT INTO calls VALUES ('a', 's', 1796000000000, 'cf', 'm', 'turn', 10, 3, 2, 1)",
             "INSERT INTO calls VALUES (2, NULL, 1796000000000, NULL, NULL, NULL, 10, 0, 0, 0)")

    database(logs / "g.db", "CREATE TABLE sessions(id, name, updated_at, provider_name, model_config_json, working_dir, "
             "accumulated_input_tokens, accumulated_output_tokens, accumulated_cost)",
             "INSERT INTO sessions VALUES ('s', 'Name', '2026-12-01 01:00:00', 'anthropic', "
             "'{\"model_name\":\"claude-opus-5-6\"}', '/work', 100, 20, 0.5)")
    database(logs / "h.db", "CREATE TABLE sessions(id, title, cwd, model, started_at, input_tokens, output_tokens, "
             "cache_read_tokens, cache_write_tokens, estimated_cost_usd)",
             "INSERT INTO sessions VALUES ('s', 'Name', '/work', 'm', 1796000000, 10, 8, 5, 1, 0.25)")

    (logs / "cursor.json").write_text(json.dumps({"strings": ["grok-bot-cua", "s", "composer"], "accounts": {"x": {
        "records": [[1796086800000, 0, 1, 10, 3, 2, 1, 0.5, "id"], [1796086800000, 2, 1, 10, 3, 2, 1, None],
                    [1796086800000, 2, 1, 10, 3, 2, 1, None]]}}}), encoding="utf-8")


def rows(path):
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    found = conn.execute("SELECT * FROM events ORDER BY id").fetchall()
    conn.close()
    return [{key: row[key] for key in row.keys() if key != "dirty"} for row in found]


class SameAsBefore(unittest.TestCase):
    def test_healthy_logs_count_as_they_did(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        try:
            kept = subprocess.run(["git", "-C", str(ROOT), "archive", BEFORE, "tally", "prices.json"],
                                  capture_output=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("the history does not reach %s here" % BEFORE)
        then = root / "then"
        with tarfile.open(fileobj=io.BytesIO(kept)) as archive:
            archive.extractall(then, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
        logs = root / "logs"
        logs.mkdir()
        write_logs(logs)

        def read(code, name):
            # A home of its own: nothing of this machine's is found.
            home = root / "home"
            home.mkdir(exist_ok=True)
            env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
            done = subprocess.run([sys.executable, "-B", "-c", READ, str(code), str(logs), str(root / name)],
                                  cwd=str(root), env=env, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertNotIn("Traceback", done.stderr)
            return rows(root / name)

        before = read(then, "kept.db")
        self.assertEqual({row["source"] for row in before},
                         {"dsbot", "codex", "claude", "devin", "amp", "droid", "openclaw", "vibe", "goose", "hermes",
                          "cursor", "grokbot"})
        shutil.copy(root / "kept.db", root / "then.db")
        self.assertEqual(read(ROOT, "kept.db"), before, "going on with the database of then")
        self.assertEqual(read(ROOT, "new.db"), before, "a database of today's own")


if __name__ == "__main__":
    unittest.main()
