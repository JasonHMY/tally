"""Unit tests for all local agent ingestors using isolated synthetic fixtures."""

import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

try:
    from compression import zstd as _stdlib_zstd
except ImportError:
    _stdlib_zstd = None

from tally import analytics, db
from tally.ingest import (
    amp,
    antigravity,
    claude,
    cline_family,
    codex,
    copilot,
    cursor_cache,
    devin,
    droid,
    dsbot,
    gemini_cli,
    grok,
    kimi,
    openclaw,
    opencode,
    pi,
    sqlite_agents,
    vibe,
)
from tally.ingest.utils import is_dsbot_temp_dir, iso_ms, parse_file_uri


class TestUtils(unittest.TestCase):
    def test_dsbot_temp_dir_never_excludes_main_dev_repo(self):
        self.assertFalse(is_dsbot_temp_dir("/Users/demo/projects/DS Bot"))
        self.assertFalse(is_dsbot_temp_dir("/Users/demo/projects/DS Bot/DeepSeek-Bot"))
        self.assertTrue(is_dsbot_temp_dir("/private/var/folders/x/T/dsb-cc-sample1"))
        self.assertTrue(is_dsbot_temp_dir("/Users/demo/projects/worktrees/demo/.dsh-test-demo/bot/workspace"))
        self.assertTrue(is_dsbot_temp_dir("/private/var/folders/x/T/dsb-probe-sample2"))
        self.assertTrue(is_dsbot_temp_dir("/private/tmp/dsb-macframe.sample/home/bot/workspace"))

    def test_parse_file_uri(self):
        self.assertEqual(parse_file_uri("file:///Users/demo/projects/DS%20Bot"), "/Users/demo/projects/DS Bot")
        self.assertEqual(parse_file_uri("/Users/demo/projects/Foo/"), "/Users/demo/projects/Foo")
        self.assertEqual(parse_file_uri("file:///C:/Users/demo/My%20App/"), "C:/Users/demo/My App")
        self.assertTrue(is_dsbot_temp_dir(r"C:\Users\demo\AppData\Local\Temp\dsb-cc-xyz"))


    @unittest.skipUnless(hasattr(time, "tzset"), "the zone of a test cannot be chosen on Windows")
    def test_times_without_a_zone_are_utc_and_numbers_may_be_text(self):
        self.addCleanup(time.tzset)  # after the environment is back
        with mock.patch.dict(os.environ, {"TZ": "Asia/Tokyo"}):
            time.tzset()
            self.assertEqual(iso_ms("2026-11-26 05:00:00"), 1795669200000)  # how SQLite writes CURRENT_TIMESTAMP
        self.assertEqual([iso_ms(v) for v in ("1795669200000", "1795669200", "1795669200.5")],
                         [1795669200000, 1795669200000, 1795669200500])
        self.assertNotEqual(iso_ms("20261126"), 20261126000)  # a date, not seconds


class TestIngestorsSynthetic(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "tv.db"
        db.init_db(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_antigravity_model_priority_checkpoint_regex_safety_and_workspace_uris(self):
        ag_root = self.root / "ag_ide"
        cid = "11111111-2222-3333-4444-555555555555"
        tr_dir = ag_root / "brain" / cid / ".system_generated" / "logs"
        tr_dir.mkdir(parents=True)
        # Includes: (1) MODEL response containing server.py regex literal (MUST NOT hijack model!),
        # (2) explicit obj["model"], (3) SYSTEM/CHECKPOINT compaction call
        lines = [
            json.dumps({
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "content": "<USER_SETTINGS_CHANGE>\nThe user changed setting `Model Selection` from  to Gemini 3.8 Flash (High). No need to comment on this change if the user doesn't ask about it.\n</USER_SETTINGS_CHANGE>",
            }),
            json.dumps({
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-22T01:00:00Z", "model": "gemini-4-neon-xhigh",
                "input_tokens": 1000, "cache_read_tokens": 5000, "output_tokens": 200,
                "content": 'MODEL_SWITCH_RE = re.compile(r"Model Selection.*?from (.*?) to (.*?)\\. No need")',
            }),
            json.dumps({
                "step_index": 2, "source": "SYSTEM", "type": "CHECKPOINT",
                "created_at": "2026-11-22T01:05:00Z",
                "input_tokens": 500, "cache_read_tokens": 4000, "output_tokens": 300,
                "content": "# Resuming from a compaction",
            }),
            json.dumps({
                "step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-22T01:06:00Z", "model": "claude-sonnet-5-5-high",
                "input_tokens": 300, "cache_read_tokens": 1000, "output_tokens": 100,
            }),
            json.dumps({
                "step_index": 4, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                "content": "<USER_SETTINGS_CHANGE>\nThe user changed setting `Model Selection` from  to Gemini 3.8 Flash (High). No need to comment on this change if the user doesn't ask about it.\n</USER_SETTINGS_CHANGE>",
            }),
            json.dumps({
                "step_index": 5, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-22T01:07:00Z",
                "input_tokens": 400, "cache_read_tokens": 1000, "output_tokens": 80,
            }),
        ]
        (tr_dir / "transcript.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

        # Create conversation_summaries.db with workspace_uris
        sum_db = ag_root / "conversation_summaries.db"
        sc = sqlite3.connect(str(sum_db))
        sc.execute("CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT)")
        sc.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?)",
            (cid, "Refactor Tally", json.dumps(["file:///Users/demo/projects/Tally"])),
        )
        sc.commit()
        sc.close()

        # Pre-Nov-19 conv missing obj["model"], with protobuf gen_metadata
        cid2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        tr_dir2 = ag_root / "brain" / cid2 / ".system_generated" / "logs"
        tr_dir2.mkdir(parents=True)
        (tr_dir2 / "transcript.jsonl").write_text(
            json.dumps({
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "created_at": "2026-11-05T01:00:00Z",
                "input_tokens": 700, "cache_read_tokens": 0, "output_tokens": 50,
            }) + "\n",
            encoding="utf-8",
        )
        convs_dir = ag_root / "conversations"
        convs_dir.mkdir(parents=True)
        cc = sqlite3.connect(str(convs_dir / f"{cid2}.db"))
        cc.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)")
        cc.execute("INSERT INTO gen_metadata VALUES (0, ?)", (b"\x0a\x11gemini-4-hydrogen\x10\x01",))
        cc.commit()
        cc.close()

        conn = db.open_db(self.db_path)
        try:
            res = antigravity.ingest(conn, roots=[("ide", ag_root)])
            conn.commit()
            self.assertEqual(res["events"], 5)
            rows = conn.execute("SELECT id, session, model, provider, kind, input, cache_read, output FROM events ORDER BY id").fetchall()
            by_id = {r["id"]: dict(r) for r in rows}
            # No garbage regex model!
            for r in rows:
                self.assertNotIn("*?", r["model"])
            self.assertEqual(by_id[f"antigravity:{cid}:1"]["model"], "gemini-4-neon")
            self.assertEqual(by_id[f"antigravity:{cid}:2"]["kind"], "compaction")
            self.assertEqual(by_id[f"antigravity:{cid}:2"]["model"], "gemini-4-neon")
            self.assertEqual(by_id[f"antigravity:{cid}:3"]["model"], "claude-sonnet-5-5")
            self.assertEqual(by_id[f"antigravity:{cid}:3"]["provider"], "anthropic")
            # Empty `from  to Gemini 3.8 Flash (High). No need` preserves decimal dot & doesn't capture prose
            self.assertEqual(by_id[f"antigravity:{cid}:5"]["model"], "gemini-3.8-flash")
            # Pre-Nov-19 recovered from gen_metadata
            self.assertEqual(by_id[f"antigravity:{cid2}:1"]["model"], "gemini-4-hydrogen")
            # workspace_uris decoded into project
            srow = conn.execute("SELECT title, project FROM sessions WHERE source='antigravity' AND id=?", (cid,)).fetchone()
            self.assertEqual(srow["title"], "")  # it can be the start of an answer
            self.assertEqual(srow["project"], "/Users/demo/projects/Tally")
        finally:
            conn.close()

    def test_antigravity_takes_no_model_name_from_a_question(self):
        root = self.root / "ag_asked"
        said = "The user changed setting `Model Selection` from A to my secret plan. No need to say."
        tag = "<USER_SETTINGS_CHANGE>\n%s\n</USER_SETTINGS_CHANGE>"
        for cid, content in (("plain", "<USER_REQUEST>\n%s\n</USER_REQUEST>" % said),
                             ("quoted", "<USER_REQUEST>\n%s\n</USER_REQUEST>" % (tag % said)),
                             ("bare", said)):
            logs = root / "brain" / cid / ".system_generated/logs"
            logs.mkdir(parents=True)
            (logs / "transcript.jsonl").write_text("".join(json.dumps(line) + "\n" for line in (
                {"step_index": 0, "source": "USER_EXPLICIT", "content": content},
                {"step_index": 1, "source": "MODEL", "input_tokens": 1, "output_tokens": 1},
            )), encoding="utf-8")
        with closing(db.open_db(self.db_path)) as conn:
            antigravity.ingest(conn, roots=[("ide", root)])
            self.assertEqual({r[0] for r in conn.execute("SELECT raw_model FROM events")}, {"unknown"})

    def test_codex_zst_and_dsbot_exclusion(self):
        if _stdlib_zstd is None:
            self.skipTest("stdlib compression.zstd not available")
        cx_root = self.root / ".codex"
        (cx_root / "sessions").mkdir(parents=True)
        (cx_root / "archived_sessions").mkdir(parents=True)

        sid_ok = "11111111-0000-7000-8000-000000000001"
        sid_dsb = "11111111-0000-7000-8000-000000000002"

        # state_5.sqlite and state_10.sqlite (numeric sort must pick state_10!)
        for ver, title_ok in ((5, "Old Title"), (10, "Real Codex Thread")):
            sc = sqlite3.connect(str(cx_root / f"state_{ver}.sqlite"))
            sc.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, name TEXT, cwd TEXT, originator TEXT)")
            sc.execute("INSERT INTO threads (id, name, cwd, originator) VALUES (?, ?, ?, ?)", (sid_ok, title_ok, "/Users/demo/projects/Tally", "Codex Desktop"))
            sc.execute("INSERT INTO threads (id, name, cwd, originator) VALUES (?, ?, ?, ?)", (sid_dsb, "DS Bot auto", "/Users/demo/Agent/dsbot/work", "ds-bot"))
            sc.commit()
            sc.close()

        # Write compressed .jsonl.zst for sid_ok in archived_sessions
        zst_lines = "\n".join([
            json.dumps({"timestamp": "2026-11-01T10:00:00Z", "ordinal": 1, "type": "turn_context", "payload": {"model": "gpt-6.2-sol"}}),
            json.dumps({
                "timestamp": "2026-11-01T10:00:05Z", "ordinal": 2, "type": "event_msg",
                "payload": {"type": "token_count", "info": {"total_token_usage": {
                    "input_tokens": 10000, "cached_input_tokens": 6000, "cache_write_input_tokens": 0, "output_tokens": 500
                }}},
            }),
        ]) + "\n"
        (cx_root / "archived_sessions" / f"rollout-2026-11-01T10-00-00-{sid_ok}.jsonl.zst").write_bytes(
            _stdlib_zstd.compress(zst_lines.encode("utf-8"))
        )

        # Write plain .jsonl for excluded ds-bot session
        dsb_lines = "\n".join([
            json.dumps({"timestamp": "2026-11-02T10:00:00Z", "ordinal": 1, "type": "turn_context", "payload": {"model": "gpt-6.1-sol"}}),
            json.dumps({
                "timestamp": "2026-11-02T10:00:05Z", "ordinal": 2, "type": "event_msg",
                "payload": {"type": "token_count", "info": {"total_token_usage": {
                    "input_tokens": 99999, "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 100
                }}},
            }),
        ]) + "\n"
        (cx_root / "sessions" / f"rollout-2026-11-02T10-00-00-{sid_dsb}.jsonl").write_text(dsb_lines, encoding="utf-8")

        conn = db.open_db(self.db_path)
        try:
            res = codex.ingest(conn, codex_root=cx_root)
            conn.commit()
            self.assertEqual(res["excluded"], 1)
            rows = conn.execute("SELECT session, model, input, cache_read, output FROM events WHERE source='codex'").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["session"], sid_ok)
            self.assertEqual(rows[0]["model"], "gpt-6.2-sol")
            self.assertEqual(rows[0]["input"], 4000)
            self.assertEqual(rows[0]["cache_read"], 6000)
            self.assertEqual(rows[0]["output"], 500)
            srow = conn.execute("SELECT title FROM sessions WHERE source='codex' AND id=?", (sid_ok,)).fetchone()
            self.assertEqual(srow["title"], "Real Codex Thread")
        finally:
            conn.close()

    def test_codex_fork_counts_only_its_own_calls(self):
        root = self.root / ".codex"
        path = root / "sessions/2026/12/12/rollout-2026-12-12T05-10-00-01900000-1111-7000-8000-000000004559.jsonl"
        path.parent.mkdir(parents=True)

        def usage(inp, cached, out):
            return {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out}

        def line(n, total, last):
            info = {"total_token_usage": usage(*total), "last_token_usage": usage(*last)}
            return json.dumps({"timestamp": "2026-12-12T05:1%d:00Z" % n, "ordinal": n, "type": "event_msg", "payload": {"type": "token_count", "info": info}})

        # The parent had already used 300M tokens; a fork's running total starts from there.
        path.write_text(
            json.dumps({"timestamp": "2026-12-12T05:10:00Z", "type": "session_meta", "payload": {"forked_from_id": "p", "cwd": "/w"}}) + "\n"
            + line(1, (300_077_000, 290_070_000, 1_000_200), (77_000, 70_000, 200)) + "\n"
        )
        conn = db.open_db(self.db_path)
        try:
            codex.ingest(conn, codex_root=root)
            with open(path, "a") as handle:
                handle.write(line(2, (300_157_000, 290_145_000, 1_000_500), (80_000, 75_000, 300)) + "\n")
            codex.ingest(conn, codex_root=root)
            rows = [tuple(r) for r in conn.execute("SELECT input, cache_read, output FROM events ORDER BY time")]
            self.assertEqual(rows, [(7_000, 70_000, 200), (5_000, 75_000, 300)])
        finally:
            conn.close()

    def test_codex_calls_missing_from_the_log_come_from_t3_samples(self):
        sid = "01900000-2222-7000-8000-000000000032"
        samples = self.root / "userdata/usage/codex-samples/636f646578"
        samples.mkdir(parents=True)
        (samples / (sid + ".jsonl")).write_text("\n".join([
            json.dumps({"type": "turn_context", "payload": {"model": "gpt-6.3-astra"}}),
            json.dumps({"type": "token_usage_record", "timestamp": "2026-12-16T00:00:00.000Z", "payload": {
                "response_id": "resp_1", "usage": {"input_tokens": 250000, "cached_input_tokens": 240000, "output_tokens": 30}}}),
        ]) + "\n")
        conn = db.open_db(self.db_path)
        try:
            with mock.patch.dict(os.environ, {"T3_USERDATA_DIR": str(self.root / "userdata")}), \
                    mock.patch.object(codex, "HOME", self.root):
                codex.ingest(conn)
                codex.ingest(conn)
            rows = [tuple(r) for r in conn.execute("SELECT id, session, model, input, cache_read, output FROM events")]
            self.assertEqual(rows, [("codex:sample:resp_1", sid, "gpt-6.3-astra", 10000, 240000, 30)])
        finally:
            conn.close()

    def test_codex_damaged_archive_is_left_for_the_next_run(self):
        if _stdlib_zstd is None:
            self.skipTest("needs compression.zstd")
        root = self.root / ".codex"
        path = root / "sessions/2026/12/10/rollout-2026-12-10T01-00-00-01900000-1111-7000-8000-000000004559.jsonl.zst"
        path.parent.mkdir(parents=True)
        text = "".join(json.dumps({"timestamp": "2026-12-10T01:00:00Z", "ordinal": n, "type": "event_msg", "payload": {
            "type": "token_count", "pad": os.urandom(400).hex(),
            "info": {"total_token_usage": {"input_tokens": n * 10, "output_tokens": n}}}}) + "\n" for n in range(1, 900))
        whole = _stdlib_zstd.compress(text.encode())
        conn = db.open_db(self.db_path)
        try:
            for data, expected in ((whole[: len(whole) // 2], 0), (whole, 899)):
                path.write_bytes(data)
                codex.ingest(conn, codex_root=root)
                self.assertEqual(conn.execute("SELECT COUNT(*), COALESCE(SUM(output), 0) FROM events").fetchone()[:], (expected, expected))
        finally:
            conn.close()

    def test_logs_of_xcode_and_the_claude_desktop_app(self):
        """Read wherever the other logs are said to be, like OpenBot's account folders."""
        assistant = self.root / "Library/Developer/Xcode/CodingAssistant/codex"
        agents = self.root / "Library/Application Support/Claude/local-agent-mode-sessions/a/b"
        rollout = assistant / "sessions/2026/12/28/rollout-2026-12-28T01-00-00-01900000-1111-7000-8000-000000004559.jsonl"
        usage = {"input_tokens": 5, "output_tokens": 1}
        said = {rollout: {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": usage, "last_token_usage": usage}}}}
        for n, folder in enumerate(("local_c", "agent/local_ditto_b")):
            said[agents / folder / ".claude/projects/p/s.jsonl"] = {"type": "assistant", "message": {
                "id": "msg_%d" % n, "model": "claude-opus-5-6", "usage": usage}}
        for path, line in said.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(dict(line, timestamp="2026-12-28T01:00:00Z")) + "\n")
        # Beside them, the app's own record of the same calls.
        (agents / "local_c/audit.jsonl").write_text(json.dumps({"type": "assistant", "timestamp": "2026-12-28T01:00:00Z", "message": {
            "id": "msg_audit", "model": "claude-opus-5-6", "usage": usage}}) + "\n")
        env = {"TALLY_CODEX_DIR": str(self.root / "cx"), "TALLY_CLAUDE_DIR": str(self.root / "cl")}
        with mock.patch.dict(os.environ, env), mock.patch.object(codex, "HOME", self.root), \
                mock.patch.object(claude, "HOME", self.root), mock.patch.object(claude, "CLAUDE_PROJECTS", self.root / "none"), \
                closing(db.open_db(self.db_path)) as conn:
            codex.ingest(conn)
            claude.ingest(conn)
            rows = sorted(r[0] for r in conn.execute("SELECT id FROM events"))
        self.assertEqual(rows, ["claude:msg_0", "claude:msg_1", "codex:01900000-1111-7000-8000-000000004559:%s:line0" % rollout.stem])

    def test_openbot_account_folders(self):
        """OpenBot keeps one log folder per login account: ids come and go, and no tool may read another's files."""
        homes = (self.root / ".config/OpenBot/provider-accounts", self.root / "Library/Application Support/OpenBot/provider-accounts")
        for index, home in enumerate(homes):
            claude_file = home / ("a%d/projects/p/s.jsonl" % index)
            grok_file = home / ("b%d/sessions/cwd/g%d/updates.jsonl" % (index, index))
            codex_file = home / ("c%d/sessions/2026/12/28/rollout-2026-12-28T01-00-00-%032d.jsonl" % (index, index))
            for path in (claude_file, grok_file, codex_file):
                path.parent.mkdir(parents=True)
                path.write_text("")
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "", "TALLY_CODEX_DIR": "", "CODEX_HOME": ""}), \
                mock.patch.object(claude, "HOME", self.root), mock.patch.object(grok, "HOME", self.root), \
                mock.patch.object(codex, "HOME", self.root):
            claude_roots, grok_roots, codex_roots = claude.discover_roots(), grok._roots(), codex._resolve_roots()
        for index, home in enumerate(homes):
            self.assertIn(home / ("a%d/projects" % index), claude_roots)
            self.assertIn(home / ("b%d/sessions" % index), grok_roots)
        self.assertEqual(codex_roots, [self.root / ".codex"] + [home / ("c%d" % index) for index, home in enumerate(homes)])
        # Grok's own files below a folder also called `sessions` are not Codex logs.
        self.assertEqual(codex._discover_rollout_files([home / "b0/sessions" for home in homes]), [])

    def test_grok_cli_turns(self):
        root = self.root / ".grok/sessions"
        sess = root / "%2Fwork%2Fapp" / "sess-1"
        sess.mkdir(parents=True)
        (sess / "summary.json").write_text(json.dumps({"info": {"id": "sess-1", "cwd": "/work/app"}, "generated_title": "Fix build"}))

        def turn(prompt, usage):
            return json.dumps({
                "timestamp": 1797300000, "timestamp_us": 1797300000123456, "method": "_x.ai/session/update",
                "params": {"sessionId": "sess-1", "update": {"sessionUpdate": "turn_completed", "prompt_id": prompt, "usage": usage}},
            }) + "\n"

        one = {"inputTokens": 32000, "outputTokens": 400, "cachedReadTokens": 2000, "cacheCreationTokens": 0, "reasoningTokens": 380, "apiDurationMs": 6000, "costUsdTicks": 620000000}
        log = sess / "updates.jsonl"
        log.write_text(
            json.dumps({"method": "session/update", "params": {"update": {"content": "says \"usage\""}}}) + "\n"
            + turn("p1", dict(one, modelUsage={"grok-4.7-build": one}))
            + turn("p0", {"inputTokens": 0, "outputTokens": 0, "costUsdTicks": 0})
        )
        conn = db.open_db(self.db_path)
        try:
            grok.ingest(conn, sessions_root=root)
            grok.ingest(conn, sessions_root=root)
            with open(log, "a") as handle:
                handle.write(turn("p2", dict(one, costUsdTicks=0)))  # no price said: the table has one
            grok.ingest(conn, sessions_root=root)
            rows = [dict(r) for r in conn.execute("SELECT * FROM events ORDER BY id")]
            self.assertEqual([r["id"] for r in rows], ["grok:sess-1:p1:grok-4.7-build", "grok:sess-1:p2:unknown"])
            self.assertIsNone(rows[1]["reported_cost"])
            first = rows[0]
            self.assertEqual((first["input"], first["cache_read"], first["output"]), (30000, 2000, 400))
            self.assertAlmostEqual(first["reported_cost"], 0.062)
            self.assertEqual((first["duration_ms"], first["time"], first["model"]), (6000, 1797300000123, "grok-4.7"))
            self.assertEqual(tuple(conn.execute("SELECT title, project FROM sessions").fetchone()), ("Fix build", "/work/app"))
        finally:
            conn.close()

    def test_grok_turn_of_several_calls_is_a_total(self):
        def part(calls, prompt=300_000):
            said = {} if calls is None else {"modelCalls": calls}
            return dict(said, inputTokens=prompt, cachedReadTokens=0, outputTokens=10)

        root = self.root / "g"
        log = root / "cwd/s/updates.jsonl"
        log.parent.mkdir(parents=True)
        turns = [("several", part(3)), ("one", part(1)), ("untold", part(None)), ("odd", part("n/a"))]
        log.write_text("".join(json.dumps({
            "timestamp": 1797300000 + n, "method": "_x.ai/session/update",
            "params": {"update": {"prompt_id": key, "usage": {"modelUsage": {"grok-4.7": usage}}}},
        }) + "\n" for n, (key, usage) in enumerate(turns)), encoding="utf-8")

        def rows():
            return {r["id"].split(":")[2]: dict(r) for r in conn.execute("SELECT * FROM events")}

        with closing(db.open_db(self.db_path)) as conn:
            grok.ingest(conn, sessions_root=root)
            first = rows()
            self.assertEqual({k: r["kind"] for k, r in first.items()},
                             {"several": "session", "one": "turn", "untold": "turn", "odd": "turn"})
            self.assertEqual([(r["input"], r["output"], r["calls"]) for r in first.values()], [(300_000, 10, 1)] * 4)
            # No price of the provider's here: a total is not priced as one long prompt, a single call is.
            self.assertEqual({k: analytics.price_of(r)["input"] for k, r in first.items()},
                             {"several": 2.0, "one": 4.0, "untold": 4.0, "odd": 4.0})

            # As an older version left it: every turn a `turn`, sent, and the log read to its end.
            conn.execute("UPDATE events SET kind='turn', dirty=0")
            conn.execute("UPDATE meta SET k='grok_file_v1:' || ? WHERE k GLOB 'grok_file_*'", (str(log),))
            grok.ingest(conn, sessions_root=root)
            again = rows()
            self.assertEqual(again["several"], dict(first["several"], dirty=1))
            self.assertEqual({k: r for k, r in again.items() if k != "several"},
                             {k: dict(r, dirty=0) for k, r in first.items() if k != "several"})

    def test_grok_a_record_without_a_time_is_counted_once(self):
        root = self.root / "g"
        log = root / "cwd/s/updates.jsonl"
        log.parent.mkdir(parents=True)

        def record(inp, prompt=None, stamp=None, ms=1000):
            usage = {"modelUsage": {"grok-4.7": {"inputTokens": inp, "outputTokens": 10, "apiDurationMs": ms}}}
            update = dict({"usage": usage}, **({"prompt_id": prompt} if prompt else {}))
            said = {"timestamp": stamp} if stamp else {}
            return json.dumps(dict(said, method="_x.ai/session/update", params={"update": update})) + "\n"

        def write(text, at, mode="a"):
            with log.open(mode, encoding="utf-8") as f:
                f.write(text)
            os.utime(log, (at, at))

        def rows():
            return {r["id"]: (r["time"], r["input"]) for r in conn.execute("SELECT * FROM events")}

        first, other = 1_796_000_000, "x\n"
        bare, named, stamped = record(100), record(200, prompt="p"), record(100, stamp=first - 60)
        with closing(db.open_db(self.db_path)) as conn:
            # As 2.9.1 left it: what says no time has the file's, and one that says no prompt either has it in its id.
            write(bare + named + stamped, first, "w")
            old = [("grok:s:%d:grok-4.7" % (first * 1000), first, 100), ("grok:s:p:grok-4.7", first, 200),
                   ("grok:s:%d:grok-4.7" % ((first - 60) * 1000), first - 60, 100)]
            db.insert_events(conn, [db.make_event(i, "grok", "s", "Grok", "xai", "grok-4.7", "turn", at * 1000, n, 0, 0,
                                                  10, duration_ms=1000) for i, at, n in old])
            booked = rows()
            # A line more, and the upgrade reads the log from its start: the same rows.
            write(other, first + 100)
            grok.ingest(conn, sessions_root=root)
            self.assertEqual(rows(), booked)
            # Rewritten, so read from its start once more.
            write(other + bare + named + stamped, first + 200, "w")
            grok.ingest(conn, sessions_root=root)
            self.assertEqual(rows(), booked)
            # Appended: a call that is new is counted, the same one written again is not. Neither moves with the file.
            write(record(300) + bare, first + 300)
            grok.ingest(conn, sessions_root=root)
            new = {k: v for k, v in rows().items() if k not in booked}
            self.assertEqual(list(new.values()), [((first + 300) * 1000, 300)])
            self.assertTrue(next(iter(new)).startswith("grok:s:line-"), new)
            booked = rows()
            for at in (first + 400, first + 500):
                write(other, at)
                conn.execute("DELETE FROM meta WHERE k GLOB 'grok_file_*'")
                grok.ingest(conn, sessions_root=root)
                self.assertEqual(rows(), booked)
            # And the same log into an empty database comes to the same ids.
            conn.execute("DELETE FROM events")
            conn.execute("DELETE FROM meta")
            grok.ingest(conn, sessions_root=root)
            self.assertEqual(sorted(v[1] for v in rows().values()), [100, 100, 200, 300])
            self.assertEqual(sum(k.startswith("grok:s:line-") for k in rows()), 2)

    def test_claude_reset_and_dedup(self):
        cl_root = self.root / ".claude" / "projects"
        proj = cl_root / "-Users-demo-projects-Demo"
        proj.mkdir(parents=True)
        (cl_root / "-tmp-dsb-cc-abc123").mkdir(parents=True)
        ((cl_root / "-tmp-dsb-cc-abc123") / "skip.jsonl").write_text(
            json.dumps({"type": "assistant", "sessionId": "skip", "message": {"id": "m_skip", "model": "claude-opus-5-5", "usage": {"input_tokens": 100, "output_tokens": 50}}}) + "\n",
            encoding="utf-8",
        )
        log = proj / "sess1.jsonl"
        line1 = json.dumps({
            "type": "assistant", "sessionId": "sess1", "cwd": "/Users/demo/projects/Demo",
            "timestamp": "2026-11-22T02:00:00Z",
            "message": {
                "id": "msg_1", "model": "claude-opus-5-5",
                "usage": {"input_tokens": 10, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 500, "output_tokens": 200, "cache_creation": {"ephemeral_1h_input_tokens": 400}},
            },
        })
        line2 = json.dumps({
            "type": "assistant", "sessionId": "sess1", "cwd": "/Users/demo/projects/Demo",
            "timestamp": "2026-11-22T02:01:00Z",
            "message": {
                "id": "msg_2", "model": "claude-opus-5-5",
                "content": [{"type": "text", "text": 'Inspecting "custom-title" and "ai-title" parsing'}],
                "usage": {"input_tokens": 20, "cache_read_input_tokens": 2000, "cache_creation_input_tokens": 0, "output_tokens": 100},
            },
        })
        # Write duplicate msg_1 lines + msg_2
        log.write_text("\n".join([line1, line1, line2]) + "\n", encoding="utf-8")

        conn = db.open_db(self.db_path)
        try:
            claude.ingest(conn, projects_root=cl_root)
            conn.commit()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events WHERE source='claude'").fetchone()[0], 2)
            # A rewritten log is read again; tokens already spent stay counted, once each.
            log.write_text(line1 + "\n", encoding="utf-8")
            claude.ingest(conn, projects_root=cl_root)
            conn.commit()
            rows = conn.execute("SELECT id, cache_write_1h FROM events WHERE source='claude' ORDER BY id").fetchall()
            self.assertEqual([r["id"] for r in rows], ["claude:msg_1", "claude:msg_2"])
            self.assertEqual(rows[0]["id"], "claude:msg_1")
            self.assertEqual(rows[0]["cache_write_1h"], 400)
        finally:
            conn.close()

    def test_claude_title_is_not_taken_from_a_background_job(self):
        """T3 Code compacts in a fork of the session, and names the fork after the job."""
        root = self.root / "claude_titles"
        (root / "p").mkdir(parents=True)
        named = lambda sid, title: {"type": "custom-title", "customTitle": title, "sessionId": sid}
        call = lambda sid, n, **more: {
            "type": "assistant", "sessionId": sid, "timestamp": "2026-12-22T02:00:00Z", **more,
            "message": {"id": f"m{n}", "model": "claude-opus-5-6", "usage": {"input_tokens": 1, "output_tokens": 1}}}
        job = "T3 Code (background compaction)"
        write = lambda sid, *lines: (root / "p" / f"{sid}.jsonl").write_text(
            "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        write("a", named("a", "Main thread"), call("a", 1), named("a", job))
        conn = db.open_db(self.db_path)
        titles = lambda: dict(map(tuple, conn.execute("SELECT id, title FROM sessions ORDER BY id")))
        try:
            claude.ingest(conn, projects_root=root)
            write("b", call("b", 1, forkedFrom={"sessionId": "a"}), named("b", job), call("b", 2))
            write("c", call("c", 1, forkedFrom={"sessionId": "a"}), named("c", "Another name"))
            claude.ingest(conn, projects_root=root)
            self.assertEqual(titles(), {"a": "Main thread", "b": "Main thread", "c": "Another name"})

            # Read before the session it comes from, by way of another fork, and called after the job by an older version.
            db.upsert_sessions(conn, [("claude", "0", job, "")])
            write("0", call("0", 3, forkedFrom={"sessionId": "1"}), named("0", job))
            write("1", call("1", 3, forkedFrom={"sessionId": "z"}))
            write("z", named("z", "Last one"), call("z", 3))
            claude.ingest(conn, projects_root=root)
            self.assertEqual({k: v for k, v in titles().items() if k in "01z"}, dict.fromkeys("01z", "Last one"))
        finally:
            conn.close()

    def test_devin_generation_model_and_db_replace(self):
        dev_db = self.root / "devin_sessions.db"
        sc = sqlite3.connect(str(dev_db))
        sc.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, model TEXT, working_directory TEXT)")
        sc.execute("CREATE TABLE message_nodes (row_id INTEGER PRIMARY KEY, session_id TEXT, created_at INTEGER, chat_message TEXT)")
        sc.execute("INSERT INTO sessions VALUES ('s1', 'Work', 'SWE-2 High', '/Users/demo/projects/DS Bot')")
        sc.execute("INSERT INTO sessions VALUES ('s_test', 'Test', 'SWE-2 High', '/Users/demo/projects/worktrees/demo/.dsh-test-demo/bot/workspace')")
        sc.execute(
            "INSERT INTO message_nodes VALUES (1, 's1', 1795000000, ?)",
            (json.dumps({
                "role": "assistant",
                "metadata": {
                    "request_id": "req1",
                    "generation_model": "swe-2-flash-max",
                    "metrics": {"input_tokens": 100, "cache_read_tokens": 500, "cache_creation_tokens": 0, "output_tokens": 50},
                },
            }),),
        )
        sc.execute(
            "INSERT INTO message_nodes VALUES (2, 's_test', 1795000001, ?)",
            (json.dumps({
                "role": "assistant",
                "metadata": {
                    "request_id": "req_skip",
                    "generation_model": "swe-2-high",
                    "metrics": {"input_tokens": 999, "cache_read_tokens": 0, "cache_creation_tokens": 0, "output_tokens": 10},
                },
            }),),
        )
        sc.execute(
            "INSERT INTO message_nodes VALUES (3, 's1', 1795000002, ?)",
            (json.dumps({
                "role": "assistant",
                "metadata": {
                    "request_id": "req2",
                    "generation_model": "swe-2-1-max",
                    "metrics": {"input_tokens": 200, "cache_read_tokens": 800, "cache_creation_tokens": 0, "output_tokens": 60},
                },
            }),),
        )
        sc.execute(
            "INSERT INTO message_nodes VALUES (4, 's1', 1795000003, ?)",
            (json.dumps({
                "role": "assistant",
                "metadata": {
                    "request_id": "req3",
                    "generation_model": "swe-2-1-high-lightning",
                    "metrics": {"input_tokens": 150, "cache_read_tokens": 600, "cache_creation_tokens": 0, "output_tokens": 40},
                },
            }),),
        )
        # No numbers, once as a call of its own and once as a second copy of one that has them.
        for row, req in ((5, "req4"), (6, "req1")):
            metrics = {"input_tokens": 0, "output_tokens": 0}
            said = {"role": "assistant", "metadata": {"request_id": req, "metrics": metrics}}
            sc.execute("INSERT INTO message_nodes VALUES (?, 's1', 1795000004, ?)", (row, json.dumps(said)))
        sc.commit()
        sc.close()

        conn = db.open_db(self.db_path)
        try:
            res = devin.ingest(conn, db_path=dev_db)
            conn.commit()
            self.assertEqual(res["excluded"], 1)
            rows = conn.execute("SELECT model, session FROM events WHERE source='devin' ORDER BY id").fetchall()
            self.assertEqual(len(rows), 3)
            self.assertEqual([r["model"] for r in rows], ["swe-2-flash-max", "swe-2.1", "swe-2.1-ultrafast"])
            self.assertTrue(all(r["session"] == "s1" for r in rows))
            self.assertEqual(conn.execute("SELECT input FROM events WHERE id='devin:req1'").fetchone()[0], 100)
        finally:
            conn.close()

    def test_opencode_per_turn_and_v2_id_fallback(self):
        oc_db = self.root / "opencode.db"
        sc = sqlite3.connect(str(oc_db))
        sc.execute(
            "CREATE TABLE session_v2 (id TEXT PRIMARY KEY, title TEXT, directory TEXT, model TEXT, "
            "tokens_input INT, tokens_output INT, tokens_reasoning INT, tokens_cache_read INT, tokens_cache_write INT, time_created INT)"
        )
        sc.execute("CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, time_created INT, data TEXT)")
        sc.execute(
            "INSERT INTO session_v2 VALUES ('s1', 'Greeting', '/Users/demo/projects/DS Bot', '{\"id\":\"big-pickle\",\"providerID\":\"opencode\"}', 7630, 42, 90, 2176, 0, 1793458758948)"
        )
        sc.execute(
            "INSERT INTO session_v2 VALUES ('s2', 'Fallback', '/Users/demo/projects/DS Bot', '{\"id\":\"beam-free\",\"providerID\":\"opencode\"}', 1000, 100, 50, 200, 0, 1793459000000)"
        )
        sc.execute(
            "INSERT INTO session_message VALUES ('m1', 's1', 'assistant', 1793458759035, ?)",
            (json.dumps({
                "time": {"created": 1793458759035},
                "model": {"id": "big-pickle", "providerID": "opencode"},
                "tokens": {"input": 7547, "output": 39, "reasoning": 90, "cache": {"read": 1792, "write": 0}},
            }),),
        )
        sc.commit()
        sc.close()

        conn = db.open_db(self.db_path)
        try:
            opencode.ingest(conn, db_path=oc_db)
            conn.commit()
            rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM events WHERE source='opencode'")}
            turn, rest, only = rows["opencode:msg:m1"], rows["opencode:s1"], rows["opencode:s2"]
            self.assertEqual(turn["model"], "big-pickle")
            self.assertEqual(turn["kind"], "turn")
            self.assertEqual(turn["output"], 129)
            # s1's total holds more than its one message: 7630-7547, 2176-1792, (42+90)-(39+90)
            self.assertEqual((rest["input"], rest["cache_read"], rest["output"]), (83, 384, 3))
            self.assertEqual(only["model"], "beam-free")
            self.assertEqual(only["kind"], "session")
            self.assertEqual(only["output"], 150)
        finally:
            conn.close()

    def test_cursor_cache_splits_grokbot_and_cursor(self):
        cache = self.root / "cursor_cache.json"
        cache.write_text(json.dumps({
            "version": 2,
            "strings": ["grok-bot-automation", "sand-subagent-1234", "cursor-grok-4.6-high-fast", "sess-cur-1"],
            "accounts": {
                "acc1": {
                    "records": [
                        [1795487777315, 0, 1, 342, 216064, 0, 95, 0.109286, "ev-gb-1"],
                        [1795487788000, 2, 3, 1000, 50000, 500, 200, 0.25, "ev-cur-1"],
                    ]
                }
            },
        }), encoding="utf-8")

        conn = db.open_db(self.db_path)
        try:
            cursor_cache.ingest(conn, cache_path=cache)
            conn.commit()
            rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM events WHERE source IN ('cursor', 'grokbot')")}
            self.assertEqual(rows["ev-gb-1"]["source"], "grokbot")
            self.assertEqual(rows["ev-gb-1"]["agent"], "GrokBot")
            self.assertAlmostEqual(rows["ev-gb-1"]["reported_cost"], 0.109286, places=6)
            self.assertEqual(rows["ev-cur-1"]["source"], "cursor")
            self.assertEqual(rows["ev-cur-1"]["agent"], "Cursor")
            self.assertEqual(rows["ev-cur-1"]["model"], "grok-4.6")
            self.assertAlmostEqual(rows["ev-cur-1"]["reported_cost"], 0.25, places=6)
        finally:
            conn.close()

    def test_dsbot_usage_sqlite_and_owners(self):
        dsb_db = self.root / "usage.sqlite"
        sc = sqlite3.connect(str(dsb_db))
        sc.execute(
            "CREATE TABLE calls (key TEXT PRIMARY KEY, session TEXT NOT NULL, time INTEGER NOT NULL, "
            "provider TEXT NOT NULL, model TEXT NOT NULL, kind TEXT NOT NULL, live INTEGER NOT NULL, "
            "input INTEGER NOT NULL, cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL, output INTEGER NOT NULL)"
        )
        sc.execute("CREATE TABLE owners (session TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL)")
        sc.execute("INSERT INTO owners VALUES ('s-chief', 's-chief', 'Chief')")
        sc.execute("INSERT INTO calls VALUES ('k1', 's-chief', 1795400000000, 'deepseek-account', 'deepseek-flash', 'turn', 0, 1000, 50000, 0, 200)")
        sc.execute("INSERT INTO calls VALUES ('k2', 's-chief', 1795400010000, 'kimicoding', 'k3.1-pro', 'memory', 1, 500, 10000, 0, 80)")
        sc.execute("INSERT INTO calls VALUES ('k3', 's-chief', 1795400020000, 'custom-router', 'claude/claude-opus-5-5', 'compaction', 1, 10, 8000, 500, 120)")
        # Zero-token row should be skipped
        sc.execute("INSERT INTO calls VALUES ('k0', 's-chief', 1795400030000, 'cf', 'glm-5.3', 'turn', 0, 0, 0, 0, 0)")
        sc.commit()
        sc.close()

        conn = db.open_db(self.db_path)
        try:
            res = dsbot.ingest(conn, db_path=dsb_db)
            conn.commit()
            self.assertEqual(res["events"], 3)
            rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM events WHERE source='dsbot'")}
            self.assertEqual(rows["dsbot:k1"]["model"], "deepseek-v4.1-flash")
            self.assertEqual(rows["dsbot:k1"]["provider"], "deepseek")
            self.assertEqual(rows["dsbot:k1"]["agent"], "DS Bot")
            self.assertEqual(rows["dsbot:k2"]["model"], "k3.1-pro")
            self.assertEqual(rows["dsbot:k2"]["provider"], "moonshot")
            self.assertEqual(rows["dsbot:k2"]["kind"], "memory")
            self.assertEqual(rows["dsbot:k3"]["model"], "claude-opus-5-5")
            self.assertEqual(rows["dsbot:k3"]["provider"], "anthropic")
            self.assertEqual(rows["dsbot:k3"]["kind"], "compaction")
            srow = conn.execute("SELECT title FROM sessions WHERE source='dsbot' AND id='s-chief'").fetchone()
            self.assertEqual(srow["title"], "Chief")
        finally:
            conn.close()

    def test_pi_turns_compaction_incremental_and_reset(self):
        pi_root = self.root / ".pi" / "agent" / "sessions"
        proj = pi_root / "--Users-demo-projects-DS Bot--"
        proj.mkdir(parents=True)
        skip_dir = pi_root / "--tmp-dsb-probe-123--"
        skip_dir.mkdir(parents=True)
        (skip_dir / "2026-11-25T10-00-00-000Z_skip.jsonl").write_text(
            json.dumps({"type": "session", "id": "skip-1", "cwd": "/tmp/dsb-probe-123"}) + "\n"
            + json.dumps({
                "type": "message", "id": "m0", "timestamp": "2026-11-25T10:00:01Z",
                "message": {
                    "role": "assistant", "provider": "custom-router", "model": "devin/swe-2-1",
                    "usage": {"input": 500, "output": 100, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 600},
                },
            }) + "\n",
            encoding="utf-8",
        )

        sid = "22222222-0000-7000-8000-000000000001"
        log = proj / f"2026-11-25T18-02-14-188Z_{sid}.jsonl"
        initial_lines = [
            json.dumps({"type": "session", "version": 3, "id": sid, "timestamp": "2026-11-25T18:02:14.188Z", "cwd": "/Users/demo/projects/DS Bot"}),
            json.dumps({"type": "model_change", "id": "mc1", "provider": "custom-router", "modelId": "devin/swe-2-1"}),
            json.dumps({"type": "session_info", "id": "si1", "name": "Review auth refactor PR"}),
            json.dumps({
                "type": "message", "id": "e1", "timestamp": "2026-11-25T18:02:39.516Z",
                "message": {
                    "role": "assistant", "provider": "custom-router", "model": "devin/swe-2-1",
                    "usage": {
                        "input": 2000, "output": 300, "cacheRead": 8000, "cacheWrite": 0, "totalTokens": 10300,
                        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0, "totalFromProvider": False},
                    },
                },
            }),
            # Error/aborted zero-usage assistant message should be skipped
            json.dumps({
                "type": "message", "id": "e_err", "timestamp": "2026-11-25T18:02:45.000Z",
                "message": {
                    "role": "assistant", "provider": "custom-router", "model": "devin/swe-2-1", "stopReason": "error",
                    "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0},
                },
            }),
            json.dumps({
                "type": "compaction", "id": "cmp1", "timestamp": "2026-11-25T18:10:00.000Z",
                "usage": {
                    "input": 50000, "output": 2000, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 52000,
                    "cost": {"total": 0, "totalFromProvider": False},
                },
            }),
        ]
        log.write_text("\n".join(initial_lines) + "\n", encoding="utf-8")

        conn = db.open_db(self.db_path)
        try:
            res = pi.ingest(conn, sessions_root=pi_root)
            conn.commit()
            self.assertEqual(res["events"], 2)
            self.assertEqual(res["excluded"], 1)
            # an id is "pi:<entry>:<time>": the session has its own column
            rows = {r["id"].split(":")[1]: dict(r) for r in conn.execute("SELECT * FROM events WHERE source='pi'")}
            self.assertEqual({r["session"] for r in rows.values()}, {sid})
            self.assertEqual(rows["e1"]["model"], "swe-2.1")
            self.assertEqual(rows["e1"]["provider"], "devin")
            self.assertIsNone(rows["e1"]["reported_cost"])
            self.assertEqual(rows["cmp1"]["kind"], "compaction")
            self.assertEqual(rows["cmp1"]["model"], "swe-2.1")
            srow = conn.execute("SELECT title, project FROM sessions WHERE source='pi' AND id=?", (sid,)).fetchone()
            self.assertEqual(srow["title"], "Review auth refactor PR")
            self.assertEqual(srow["project"], "/Users/demo/projects/DS Bot")

            # Incremental append: switch model + provider-reported cost + cacheWrite1h
            extra = "\n".join([
                json.dumps({
                    "type": "message", "id": "e2", "timestamp": "2026-11-25T18:15:00.000Z",
                    "message": {
                        "role": "assistant", "provider": "custom-router", "model": "devin/claude-opus-5-5",
                        "usage": {
                            "input": 100, "output": 400, "cacheRead": 20000, "cacheWrite": 1000, "cacheWrite1h": 600,
                            "totalTokens": 21500,
                            "cost": {"total": 0.42, "totalFromProvider": True},
                        },
                    },
                }),
            ]) + "\n"
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(extra)

            res2 = pi.ingest(conn, sessions_root=pi_root)
            conn.commit()
            self.assertEqual(res2["events"], 1)
            e2 = conn.execute("SELECT * FROM events WHERE id LIKE 'pi:e2:%'").fetchone()
            self.assertEqual(e2["model"], "claude-opus-5-5")
            self.assertEqual(e2["provider"], "anthropic")
            self.assertEqual(e2["cache_write_1h"], 600)
            self.assertAlmostEqual(e2["reported_cost"], 0.42, places=6)

            # Shrink/rewrite log keeping only initial e1 -> what was counted stays
            log.write_text("\n".join(initial_lines[:4]) + "\n", encoding="utf-8")
            pi.ingest(conn, sessions_root=pi_root)
            conn.commit()
            remaining = [r["id"].split(":")[1] for r in conn.execute("SELECT id FROM events WHERE source='pi'")]
            self.assertEqual(sorted(remaining), ["cmp1", "e1", "e2"])
        finally:
            conn.close()


    def test_pi_a_shorter_file_leaves_other_sessions_counted(self):
        root = self.root / "pi_history"
        (root / "p").mkdir(parents=True)
        said = lambda n: json.dumps({"type": "message", "id": "m%d" % n, "message": {
            "role": "assistant", "model": "gpt-5", "usage": {"input": 10, "output": n}}}) + "\n"
        for sid in ("gone", "cut", "kept"):
            (root / "p" / (sid + ".jsonl")).write_text(said(1) + said(2), encoding="utf-8")
        with closing(db.open_db(self.db_path)) as conn:
            db.keep_rows(conn)  # as the collector does: what is deleted is told to the hub as not counting
            pi.ingest(conn, sessions_root=root)
            (root / "p/gone.jsonl").unlink()  # rotated away: what it said stays
            (root / "p/cut.jsonl").write_text(said(2), encoding="utf-8")
            pi.ingest(conn, sessions_root=root)
            counted = [r[0] for r in conn.execute("SELECT id FROM events WHERE calls>0 ORDER BY id")]
            self.assertEqual(counted, ["pi:cut:m1", "pi:cut:m2", "pi:gone:m1", "pi:gone:m2", "pi:kept:m1", "pi:kept:m2"])
            for other in (3, 45):  # another file of the same size, and one that is longer
                (root / "p/cut.jsonl").write_text(said(other) + (said(6) if other > 9 else ""), encoding="utf-8")
                os.utime(root / "p/cut.jsonl", (other, other))
                pi.ingest(conn, sessions_root=root)
                counted = [r[0] for r in conn.execute("SELECT id FROM events WHERE calls>0 AND session='cut' ORDER BY id")]
                self.assertEqual(counted, ["pi:cut:m1", "pi:cut:m2", "pi:cut:m3"] +
                                 ([] if other == 3 else ["pi:cut:m45", "pi:cut:m6"]))
            (root / "p/cut.jsonl").write_text("", encoding="utf-8")
            pi.ingest(conn, sessions_root=root)
            pi.ingest(conn, sessions_root=root)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events WHERE calls>0").fetchone()[0], 9)

    def test_antigravity_gen_metadata_per_step_fingerprints(self):
        def _varint(v):
            out = bytearray()
            while True:
                b = v & 0x7F
                v >>= 7
                if v:
                    out.append(b | 0x80)
                else:
                    out.append(b)
                    break
            return bytes(out)

        def _ld(field, payload):
            return _varint((field << 3) | 2) + _varint(len(payload)) + payload

        def _kv(k, v):
            return _ld(1, k.encode()) + _ld(2, v.encode())

        def _make_gm(actual, disp, last_step):
            f1 = (
                _ld(19, actual.encode())
                + _ld(20, _kv("last_step_index", str(last_step)))
                + _ld(20, _kv("model_enum", "MODEL_PLACEHOLDER_M535"))
                + _ld(21, disp.encode())
            )
            return _ld(1, f1)

        ag_root = self.root / "ag_fp"
        cid = "99999999-8888-7777-6666-555555555555"
        tr_dir = ag_root / "brain" / cid / ".system_generated" / "logs"
        tr_dir.mkdir(parents=True)
        (tr_dir / "transcript.jsonl").write_text(
            "\n".join([
                json.dumps({
                    "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-06T19:00:00Z", "model": "gemini-4-neon-xhigh",
                    "input_tokens": 1000, "cache_read_tokens": 5000, "output_tokens": 200,
                }),
                json.dumps({
                    "step_index": 7, "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-06T19:05:00Z", "model": "gemini-4-neon-xhigh",
                    "input_tokens": 1100, "cache_read_tokens": 6000, "output_tokens": 250,
                }),
            ]) + "\n",
            encoding="utf-8",
        )
        convs_dir = ag_root / "conversations"
        convs_dir.mkdir(parents=True)
        cc = sqlite3.connect(str(convs_dir / f"{cid}.db"))
        cc.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)")
        cc.execute("INSERT INTO gen_metadata VALUES (0, ?)", (_make_gm("gemini-4-neon", "Gemini 4 Neon (XHigh)", 0),))
        cc.execute("INSERT INTO gen_metadata VALUES (1, ?)", (_make_gm("gemini-4-neon-s", "Gemini 4 Neon (XHigh)", 6),))
        cc.commit()
        cc.close()

        conn = db.open_db(self.db_path)
        try:
            res = antigravity.ingest(conn, roots=[("ide", ag_root)])
            conn.commit()
            self.assertEqual(res["events"], 2)
            rows = {r["id"]: dict(r) for r in conn.execute("SELECT id, model, raw_model, fingerprint FROM events")}
            self.assertEqual(rows[f"antigravity:{cid}:1"]["model"], "gemini-4-neon")
            self.assertEqual(rows[f"antigravity:{cid}:1"]["raw_model"], "gemini-4-neon-xhigh")
            self.assertEqual(rows[f"antigravity:{cid}:1"]["fingerprint"], "gemini-4-neon")
            self.assertEqual(rows[f"antigravity:{cid}:7"]["model"], "gemini-4-neon")
            self.assertEqual(rows[f"antigravity:{cid}:7"]["raw_model"], "gemini-4-neon-xhigh")
            self.assertEqual(rows[f"antigravity:{cid}:7"]["fingerprint"], "gemini-4-neon-s")
        finally:
            conn.close()

    def test_antigravity_gen_metadata_rejects_mismatched_exact_step_and_normalizes_helium(self):
        def _varint(v):
            out = bytearray()
            while True:
                b = v & 0x7F
                v >>= 7
                if v:
                    out.append(b | 0x80)
                else:
                    out.append(b)
                    break
            return bytes(out)

        def _ld(field, payload):
            return _varint((field << 3) | 2) + _varint(len(payload)) + payload

        def _vi(field, val):
            return _varint((field << 3) | 0) + _varint(val)

        def _kv(k, v):
            return _ld(1, k.encode()) + _ld(2, v.encode())

        def _make_gm(actual, disp, last_step, inp, out, ttft_s, stream_s):
            usage_msg = _vi(2, inp) + _vi(3, out)
            f1 = (
                _ld(4, usage_msg)
                + _ld(11, _vi(1, ttft_s))
                + _ld(12, _vi(1, stream_s))
                + _ld(19, actual.encode())
                + _ld(20, _kv("last_step_index", str(last_step)))
                + _ld(21, disp.encode())
            )
            return _ld(1, f1)

        ag_root = self.root / "ag_helium_mismatch"
        cid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        tr_dir = ag_root / "brain" / cid / ".system_generated" / "logs"
        tr_dir.mkdir(parents=True)
        # Step 58 is a CHECKPOINT (21127 out tokens). Step 59 is a normal MODEL turn (640 out tokens)
        # whose gen_metadata has last_step_index=58. Step 58 must NOT borrow step 59's timing/fingerprint!
        # Step 63 is a failed 5m stream-idle-timeout turn whose timing must be cleared while tokens stay.
        (tr_dir / "transcript.jsonl").write_text(
            "\n".join([
                json.dumps({
                    "step_index": 58, "source": "SYSTEM", "type": "CHECKPOINT",
                    "created_at": "2026-12-18T10:00:00Z", "model": "gemini-helium-xhigh",
                    "input_tokens": 43420, "cache_read_tokens": 100000, "output_tokens": 21127,
                }),
                json.dumps({
                    "step_index": 59, "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-18T10:00:05Z", "model": "gemini-helium-xhigh",
                    "input_tokens": 29785, "cache_read_tokens": 120000, "output_tokens": 640,
                }),
                json.dumps({
                    "step_index": 61, "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-18T10:00:15Z", "model": "gemini-helium-high",
                    "input_tokens": 1200, "cache_read_tokens": 50000, "output_tokens": 300,
                }),
                json.dumps({
                    "step_index": 63, "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-18T10:01:00Z", "model": "gemini-helium-xhigh",
                    "input_tokens": 1500, "cache_read_tokens": 50000, "output_tokens": 1161,
                }),
            ]) + "\n",
            encoding="utf-8",
        )
        convs_dir = ag_root / "conversations"
        convs_dir.mkdir(parents=True)
        cc = sqlite3.connect(str(convs_dir / f"{cid}.db"))
        cc.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)")
        cc.execute("INSERT INTO gen_metadata VALUES (0, ?)", (_make_gm("gemini-4-helium", "Gemini Helium (XHigh)", 58, 29785, 640, 4, 2),))
        cc.execute("INSERT INTO gen_metadata VALUES (1, ?)", (_make_gm("gemini-4-helium", "Gemini Helium (High)", 60, 1200, 300, 2, 1),))
        err_gm = (
            _ld(4, _vi(2, 1500) + _vi(3, 1161))
            + _ld(11, _vi(1, 5))
            + _ld(12, _vi(1, 304))
            + _ld(17, _ld(3, b"stream reading error: stream idle timeout (5m0s): context deadline exceeded"))
            + _ld(19, b"gemini-4-helium")
            + _ld(20, _kv("last_step_index", "62"))
            + _ld(21, b"Gemini Helium (XHigh)")
        )
        cc.execute("INSERT INTO gen_metadata VALUES (2, ?)", (_ld(1, err_gm),))
        cc.commit()
        cc.close()

        conn = db.open_db(self.db_path)
        try:
            # Seed a legacy v3 meta key to verify v3 -> v5 migration triggers re-ingest
            conn.execute("INSERT INTO meta (k, v) VALUES (?, ?)", (f"antigravity_file_v3:ide:{cid}", "[0,0,null]"))
            conn.execute("INSERT INTO meta (k, v) VALUES (?, ?)", (f"antigravity_file_v4:ide:{cid}", "[0,0,null]"))
            conn.commit()
            res = antigravity.ingest(conn, roots=[("ide", ag_root)])
            conn.commit()
            self.assertEqual(res["events"], 4)
            self.assertIsNone(
                conn.execute("SELECT 1 FROM meta WHERE k LIKE 'antigravity_file_v3:%' OR k LIKE 'antigravity_file_v4:%'").fetchone()
            )
            rows = {
                r["id"]: dict(r)
                for r in conn.execute("SELECT id, model, raw_model, fingerprint, output, duration_ms, ttft_ms FROM events")
            }
            ckpt = rows[f"antigravity:{cid}:58"]
            self.assertEqual(ckpt["model"], "gemini-4-helium")
            self.assertEqual(ckpt["raw_model"], "gemini-helium-xhigh")
            self.assertIsNone(ckpt["duration_ms"])
            self.assertIsNone(ckpt["ttft_ms"])

            t59 = rows[f"antigravity:{cid}:59"]
            self.assertEqual(t59["model"], "gemini-4-helium")
            self.assertEqual(t59["fingerprint"], "gemini-4-helium")
            self.assertEqual(t59["duration_ms"], 6000)
            self.assertEqual(t59["ttft_ms"], 4000)

            t61 = rows[f"antigravity:{cid}:61"]
            self.assertEqual(t61["model"], "gemini-4-helium")
            self.assertEqual(t61["raw_model"], "gemini-helium-high")
            self.assertEqual(t61["duration_ms"], 3000)
            self.assertEqual(t61["ttft_ms"], 2000)

            t63 = rows[f"antigravity:{cid}:63"]
            self.assertEqual(t63["output"], 1161)
            self.assertIsNone(t63["duration_ms"])
            self.assertIsNone(t63["ttft_ms"])
        finally:
            conn.close()

    def test_gemini_cli_and_qwen_code_ingestors(self):
        gem_root = self.root / ".gemini"
        g_chat_dir = gem_root / "tmp" / "proj-alpha" / "chats"
        g_chat_dir.mkdir(parents=True)
        (gem_root / "tmp" / "proj-alpha" / ".project_root").write_text("/workspace/alpha\n", encoding="utf-8")
        # Gemini CLI standard inclusive input (input=10000 includes cached=6000; total = 10000+200+300 = 10500)
        (g_chat_dir / "session-2026-11-20-abc.json").write_text(json.dumps({
            "sessionId": "gem-s1",
            "startTime": "2026-11-20T10:00:00Z",
            "messages": [
                {"id": "u1", "type": "user", "content": "Fix parser edge case"},
                {
                    "id": "m1",
                    "type": "gemini",
                    "model": "gemini-2.5-pro",
                    "timestamp": "2026-11-20T10:00:05Z",
                    "tokens": {"input": 10000, "cached": 6000, "output": 200, "thoughts": 300, "tool": 0, "total": 10500},
                },
            ],
        }), encoding="utf-8")

        qwen_root = self.root / ".qwen"
        q_chat_dir = qwen_root / "tmp" / "proj-beta" / "chats"
        q_chat_dir.mkdir(parents=True)
        # Exclusive cached layout (input=4000 + cached=6000 + output=250 == total=10250)
        (q_chat_dir / "session-2026-11-21-xyz.json").write_text(json.dumps({
            "sessionId": "qwen-s1",
            "summary": "Add unit tests",
            "messages": [
                {
                    "id": "qm1",
                    "type": "assistant",
                    "model": "qwen3-coder-plus",
                    "timestamp": "2026-11-21T12:00:00Z",
                    "tokens": {"input": 4000, "cached": 6000, "output": 250, "thoughts": 0, "total": 10250},
                },
            ],
        }), encoding="utf-8")

        conn = db.open_db(self.db_path)
        try:
            res = gemini_cli.ingest(conn, gemini_root=gem_root, qwen_root=qwen_root)
            conn.commit()
            self.assertEqual(res["events"], 2)
            gr = conn.execute("SELECT * FROM events WHERE source='gemini_cli'").fetchone()
            self.assertEqual(gr["model"], "gemini-2.5-pro")
            self.assertEqual(gr["provider"], "google")
            self.assertEqual(gr["input"], 4000)
            self.assertEqual(gr["cache_read"], 6000)
            self.assertEqual(gr["output"], 500)
            gs = conn.execute("SELECT title, project FROM sessions WHERE source='gemini_cli' AND id='gem-s1'").fetchone()
            self.assertEqual(gs["title"], "")  # what somebody wrote is conversation, not a title
            self.assertEqual(gs["project"], "/workspace/alpha")

            qr = conn.execute("SELECT * FROM events WHERE source='qwen_code'").fetchone()
            self.assertEqual(qr["model"], "qwen3-coder-plus")
            self.assertEqual(qr["provider"], "qwen")
            self.assertEqual(qr["input"], 4000)
            self.assertEqual(qr["cache_read"], 6000)
            self.assertEqual(qr["output"], 250)
        finally:
            conn.close()

    def test_cline_roo_kilo_ingestor(self):
        cline_tasks = self.root / "cline" / "tasks" / "1795000001000"
        cline_tasks.mkdir(parents=True)
        (cline_tasks / "task_metadata.json").write_text(json.dumps({
            "model_usage": [{"model_id": "claude-sonnet-4-6", "model_provider_id": "anthropic"}],
        }), encoding="utf-8")
        (cline_tasks / "ui_messages.json").write_text(json.dumps([
            {"ts": 1795000001000, "type": "say", "say": "text", "text": "Refactor HTTP server"},
            {
                "ts": 1795000002000,
                "type": "say",
                "say": "api_req_started",
                "text": json.dumps({
                    "request": "Current Working Directory (/typed/by/hand)\nhello",
                    "tokensIn": 1200,
                    "tokensOut": 350,
                    "cacheWrites": 500,
                    "cacheReads": 8000,
                    "cost": 0.042,
                }),
            },
        ]), encoding="utf-8")

        # The folder comes from the extension's history, not from the request's text.
        history = self.root / "cline/state/taskHistory.json"
        history.parent.mkdir(parents=True)
        history.write_text(json.dumps([{"id": "1795000001000", "cwdOnTaskInitialization": "/workspace/web-app"}]),
                           encoding="utf-8")

        roo_tasks = self.root / "roo" / "tasks" / "1795000005000"
        roo_tasks.mkdir(parents=True)
        (roo_tasks / "ui_messages.json").write_text(json.dumps([
            {
                "ts": 1795000006000,
                "type": "say",
                "say": "api_req_started",
                "text": "{}",
                "modelId": "gpt-5",
                "tokensIn": 2000,
                "tokensOut": 400,
                "cacheWrites": 0,
                "cacheReads": 4000,
                "cost": 0.015,
            },
        ]), encoding="utf-8")

        kilo_log = self.root / "kilo/tasks/t/ui_messages.json"
        kilo_log.parent.mkdir(parents=True)
        kilo_log.write_text(json.dumps([{"type": "say", "say": "api_req_started", "tokensIn": 1}]), encoding="utf-8")

        conn = db.open_db(self.db_path)
        try:
            res = cline_family.ingest(
                conn,
                cline_dirs=[self.root / "cline" / "tasks"],
                roo_dirs=[self.root / "roo" / "tasks"],
                kilo_dirs=[self.root / "kilo/tasks"],
            )
            conn.commit()
            self.assertEqual(res["events"], 3)
            when = conn.execute("SELECT time FROM events WHERE source='kilo_code'").fetchone()[0]
            self.assertEqual(when, kilo_log.stat().st_mtime_ns // 10**6)  # the hub takes no call without a time
            cr = conn.execute("SELECT * FROM events WHERE source='cline'").fetchone()
            self.assertEqual(cr["model"], "claude-sonnet-4-6")
            self.assertEqual(cr["provider"], "anthropic")
            self.assertEqual(cr["input"], 1200)
            self.assertEqual(cr["cache_read"], 8000)
            self.assertEqual(cr["cache_write"], 500)
            self.assertEqual(cr["output"], 350)
            self.assertAlmostEqual(cr["reported_cost"], 0.042, places=6)
            cs = conn.execute("SELECT title, project FROM sessions WHERE source='cline'").fetchone()
            self.assertEqual(cs["title"], "")
            self.assertEqual(cs["project"], "/workspace/web-app")

            rr = conn.execute("SELECT * FROM events WHERE source='roo_code'").fetchone()
            self.assertEqual(rr["model"], "gpt-5")
            self.assertEqual(rr["provider"], "openai")
            self.assertAlmostEqual(rr["reported_cost"], 0.015, places=6)
        finally:
            conn.close()

    def test_opencode_legacy_json_storage_and_message_table(self):
        st_root = self.root / "oc_storage" / "storage"
        (st_root / "session" / "proj1").mkdir(parents=True)
        (st_root / "message" / "sess-json").mkdir(parents=True)
        (st_root / "session" / "proj1" / "sess-json.json").write_text(json.dumps({
            "id": "sess-json", "title": "Legacy OC", "directory": "/workspace/oc-app",
        }), encoding="utf-8")
        (st_root / "message" / "sess-json" / "msg1.json").write_text(json.dumps({
            "id": "msg1",
            "sessionID": "sess-json",
            "role": "assistant",
            "modelID": "claude-sonnet-4-5",
            "providerID": "anthropic",
            "time": {"created": 1795100000000},
            "tokens": {"input": 1200, "output": 300, "reasoning": 100, "cache": {"read": 5000, "write": 200}},
        }), encoding="utf-8")

        conn = db.open_db(self.db_path)
        try:
            res = opencode.ingest(conn, storage_dir=st_root)
            conn.commit()
            self.assertEqual(res["events"], 1)
            row = conn.execute("SELECT * FROM events WHERE source='opencode'").fetchone()
            self.assertEqual(row["model"], "claude-sonnet-4-5")
            self.assertEqual(row["provider"], "anthropic")
            self.assertEqual(row["output"], 400)
            self.assertEqual(row["cache_read"], 5000)

            # Also verify upstream `session` + `message` SQLite table schema
            oc2 = self.root / "oc_v1.db"
            sc = sqlite3.connect(str(oc2))
            sc.execute("CREATE TABLE session (id TEXT PRIMARY KEY, title TEXT, directory TEXT, time_created INT)")
            sc.execute("CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INT, data TEXT)")
            sc.execute("INSERT INTO session VALUES ('s-new', 'Upstream DB', '/workspace/up', 1795200000000)")
            sc.execute("INSERT INTO message VALUES ('m-new', 's-new', 1795200001000, ?)", (json.dumps({
                "role": "assistant",
                "modelID": "gpt-5",
                "providerID": "openai",
                "tokens": {"input": 800, "output": 120, "reasoning": 30, "cache": {"read": 2000, "write": 0}},
            }),))
            sc.commit()
            sc.close()

            res2 = opencode.ingest(conn, db_path=oc2)
            conn.commit()
            self.assertEqual(res2["events"], 1)
            row2 = conn.execute("SELECT * FROM events WHERE id='opencode:msg:m-new'").fetchone()
            self.assertEqual(row2["model"], "gpt-5")
            self.assertEqual(row2["output"], 150)
        finally:
            conn.close()

    def test_claude_advisor_run_is_counted(self):
        """A response that asked the advisor model leaves that run out of its own totals; it is a call of its own."""
        root = self.root / "projects"
        (root / "p").mkdir(parents=True)
        own = {"type": "message", "input_tokens": 2, "output_tokens": 50}
        advisor = {"type": "advisor_message", "model": "claude-fable-5-2", "input_tokens": 180000, "output_tokens": 9000}
        line = json.dumps({
            "type": "assistant", "sessionId": "s",  # no timestamp: both use the file's time
            "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {
                "input_tokens": 4, "output_tokens": 100, "speed": "standard", "iterations": [own, advisor, own]}},
        }) + "\n"
        (root / "p/a.jsonl").write_text(line * 3)
        (root / "p/fork.jsonl").write_text(line)
        with closing(db.open_db(self.db_path)) as conn:
            claude.ingest(conn, projects_root=root)
            rows = [tuple(r) for r in conn.execute("SELECT id, model, input, output, session FROM events ORDER BY id")]
            self.assertEqual(conn.execute("SELECT COUNT(DISTINCT time) FROM events").fetchone()[0], 1)
        self.assertEqual(rows, [("claude:m1", "claude-opus-5-5", 4, 100, "s"),
                                ("claude:m1:1", "claude-fable-5-2", 180000, 9000, "s")])

    def test_claude_model_asked_for_and_effort(self):
        """What was asked for is kept apart from what answered, and a copy of the call that lacks it takes nothing away."""
        root = self.root / "projects"
        (root / "p").mkdir(parents=True)

        def line(n, model, **more):
            parts = more.pop("parts", [])
            return json.dumps({"type": "assistant", "sessionId": "s", "timestamp": "2026-12-10T01:00:02.000Z", **more, "message": {
                "id": "m%d" % n, "model": model, "usage": {"input_tokens": 4, "output_tokens": 100, "speed": "fast" if n == 2 else "standard", "iterations": parts}}}) + "\n"

        advisor = {"type": "advisor_message", "model": "claude-fable-5-2", "input_tokens": 9, "output_tokens": 9}
        (root / "p/a.jsonl").write_text(
            line(1, "claude-sonnet-5-6", requestedModel="claude-opus-5-6", effort="xhigh", parts=[advisor])
            + line(2, "claude-opus-5-6", requestedModel="claude-opus-5-6[1m]", effort="max") + line(3, "claude-opus-5-6"))
        (root / "p/b.jsonl").write_text(line(1, "claude-sonnet-5-6"))
        with closing(db.open_db(self.db_path)) as conn:
            claude.ingest(conn, projects_root=root)
            rows = [tuple(r) for r in conn.execute("SELECT id, model, raw_model, fingerprint FROM events ORDER BY id")]
        self.assertEqual(rows, [
            ("claude:m1", "claude-sonnet-5-6", "claude-opus-5-6 (xhigh)", "claude-sonnet-5-6"),
            ("claude:m1:0", "claude-fable-5-2", "claude-fable-5-2", "claude-fable-5-2"),
            ("claude:m2", "claude-opus-5-6", "claude-opus-5-6 (max) [fast]", "claude-opus-5-6"),
            ("claude:m3", "claude-opus-5-6", "claude-opus-5-6", "claude-opus-5-6"),
        ])

    def test_claude_request_survives_copies_and_junk(self):
        """Whichever copy is read first, what one of them says was asked for is kept. What is no name is not taken over."""
        root = self.root / "projects"
        (root / "p").mkdir(parents=True)

        def line(n, **more):
            return json.dumps({"type": "assistant", "sessionId": "s", "timestamp": "2026-12-10T01:00:02.000Z", **more, "message": {
                "id": "m%d" % n, "model": more.get("model", "claude-sonnet-5-6"), "usage": {"input_tokens": 4, "output_tokens": 100, "speed": more.get("speed")}}}) + "\n"

        asked = {"requestedModel": "claude-opus-5-6"}
        (root / "p/a.jsonl").write_text(line(1) + line(2, **asked) + line(2) + line(3, **asked, effort="high") + line(3, **asked)
                                        + line(4, requestedModel="x" * 201, effort="high") + line(5, requestedModel={"a": "private words"}, effort={"text": "private words"})
                                        + line(6, requestedModel="private words", effort="private", speed=["private"])
                                        + line(7, requestedModel="user@example.com") + line(8, requestedModel="https://example.com/private")
                                        + line(9, **asked, effort="max", speed="fast") + line(9, **asked, speed="fast") + line(9, effort="max")
                                        + line(10, model="claude-sonnet-5-6-" + "x" * 172, effort="persistent", speed="fast"))
        (root / "p/b.jsonl").write_text(line(1, **asked) + line(2) + line(3))
        with closing(db.open_db(self.db_path)) as conn:
            claude.ingest(conn, projects_root=root)
            rows = dict(tuple(r) for r in conn.execute("SELECT id, raw_model FROM events"))
        event = claude.parse_claude_usage(json.loads(line(11, effort="high")), "s", 0)
        self.assertEqual(claude.with_request(event, "user@example.com")[claude._RAW], "claude-sonnet-5-6 (high)")
        self.assertEqual(len(rows.pop("claude:m10")), 190)
        self.assertEqual(rows.pop("claude:m9"), "claude-opus-5-6 (max) [fast]")
        for n in (7, 8):
            self.assertEqual(rows.pop("claude:m%d" % n), "claude-sonnet-5-6")
        self.assertEqual(rows, {"claude:m1": "claude-opus-5-6", "claude:m2": "claude-opus-5-6", "claude:m3": "claude-opus-5-6 (high)",
                                "claude:m4": "claude-sonnet-5-6 (high)", "claude:m5": "claude-sonnet-5-6", "claude:m6": "claude-sonnet-5-6"})

    def test_claude_and_codex_official_env_var_discovery(self):
        c1 = self.root / "claude_a"
        c2 = self.root / "claude_b"
        (c1 / "projects" / "p1").mkdir(parents=True)
        (c2 / "projects" / "p2").mkdir(parents=True)
        (c1 / "projects" / "p1" / "s1.jsonl").write_text(json.dumps({
            "type": "assistant", "sessionId": "sa", "timestamp": "2026-11-22T01:00:00Z",
            "message": {"id": "ma", "model": "claude-sonnet-4-6", "usage": {"input_tokens": 100, "output_tokens": 20}},
        }) + "\n", encoding="utf-8")
        (c2 / "projects" / "p2" / "s2.jsonl").write_text(json.dumps({
            "type": "assistant", "sessionId": "sb", "timestamp": "2026-11-22T01:05:00Z",
            "message": {"id": "mb", "model": "claude-haiku-4-5", "usage": {"input_tokens": 50, "output_tokens": 10}},
        }) + "\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": f"{c1},{c2}"}, clear=False):
            roots = claude.discover_roots()
            self.assertIn(c1 / "projects", roots)
            self.assertIn(c2 / "projects", roots)

        cx = self.root / "custom_codex"
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(cx)}, clear=False), mock.patch.object(codex, "HOME", self.root):
            self.assertEqual(codex._resolve_roots(), [cx])

    def test_omp_ingestor_separate_from_pi(self):
        omp_root = self.root / ".omp" / "agent" / "sessions"
        proj = omp_root / "--workspace-omp--"
        proj.mkdir(parents=True)
        sid = "33333333-0000-7000-8000-000000000001"
        log = proj / f"2026-11-26T10-00-00-000Z_{sid}.jsonl"
        log.write_text("\n".join([
            json.dumps({"type": "session", "id": sid, "cwd": "/workspace/omp"}),
            json.dumps({"type": "session_info", "name": "OMP Feature"}),
            json.dumps({"type": "model_change", "provider": "anthropic", "modelId": "claude-sonnet-4-6"}),
            json.dumps({
                "type": "message", "id": "om1", "timestamp": "2026-11-26T10:01:00Z",
                "message": {
                    "role": "assistant", "model": "claude-sonnet-4-6",
                    "usage": {"input": 1500, "cacheRead": 6000, "cacheWrite": 300, "output": 220},
                },
            }),
        ]) + "\n", encoding="utf-8")

        conn = db.open_db(self.db_path)
        try:
            res = pi.ingest_omp(conn, sessions_root=omp_root)
            conn.commit()
            self.assertEqual(res["events"], 1)
            row = conn.execute("SELECT * FROM events WHERE source='omp'").fetchone()
            self.assertEqual(row["agent"], "OMP")
            self.assertEqual(row["model"], "claude-sonnet-4-6")
            self.assertEqual(row["cache_read"], 6000)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events WHERE source='pi'").fetchone()[0], 0)
        finally:
            conn.close()

    def test_kimi_code_wire_jsonl_ingestor(self):
        kimi_home = self.root / ".kimi-code"
        sess_dir = kimi_home / "sessions" / "abcd1234" / "sess-k1" / "agents" / "main"
        sess_dir.mkdir(parents=True)
        (kimi_home / "config.toml").write_text('default_model = "kimi-k2.5"\n', encoding="utf-8")
        (kimi_home / "sessions" / "abcd1234" / "sess-k1" / "metadata.json").write_text(
            json.dumps({"title": "Optimize cache", "work_dir": "/workspace/kimi-app"}),
            encoding="utf-8",
        )
        wire = sess_dir / "wire.jsonl"
        wire.write_text("\n".join([
            json.dumps({
                "timestamp": "2026-11-26T08:00:00Z",
                "message": {"type": "TurnBegin", "payload": {"user_input": "Hello"}},
            }),
            json.dumps({
                "timestamp": "2026-11-26T08:00:05Z",
                "message": {
                    "type": "StatusUpdate",
                    "payload": {
                        "message_id": "km1",
                        "token_usage": {
                            "input_other": 1200,
                            "input_cache_read": 9000,
                            "input_cache_creation": 400,
                            "output": 250,
                        },
                    },
                },
            }),
            # Duplicate message_id update should overwrite cleanly
            json.dumps({
                "timestamp": "2026-11-26T08:00:06Z",
                "message": {
                    "type": "StatusUpdate",
                    "payload": {
                        "message_id": "km1",
                        "token_usage": {
                            "input_other": 1200,
                            "input_cache_read": 9000,
                            "input_cache_creation": 400,
                            "output": 300,
                        },
                    },
                },
            }),
        ]) + "\n", encoding="utf-8")

        conn = db.open_db(self.db_path)
        try:
            res = kimi.ingest(conn, roots=[kimi_home])
            conn.commit()
            self.assertEqual(res["events"], 1)
            row = conn.execute("SELECT * FROM events WHERE source='kimi'").fetchone()
            self.assertEqual(row["agent"], "Kimi Code")
            self.assertEqual(row["model"], "kimi-k2.5")
            self.assertEqual(row["provider"], "moonshot")
            self.assertEqual(row["input"], 1200)
            self.assertEqual(row["cache_read"], 9000)
            self.assertEqual(row["cache_write"], 400)
            self.assertEqual(row["output"], 300)
            # Re-run unchanged -> 0 new events
            self.assertEqual(kimi.ingest(conn, roots=[kimi_home])["events"], 0)
        finally:
            conn.close()

    def test_amp_ledger_and_messages_fallback_ingestor(self):
        amp_dir = self.root / "amp" / "threads"
        amp_dir.mkdir(parents=True)
        (amp_dir / "T-1.json").write_text(json.dumps({
            "id": "T-1",
            "title": "Add Amp support",
            "created": 1795600000000,
            "cwd": "/workspace/amp-demo",
            "usageLedger": {
                "events": [{
                    "id": "ev1",
                    "model": "claude-opus-4-6",
                    "timestamp": 1795600005000,
                    "inputTokens": 2000,
                    "outputTokens": 450,
                    "cacheCreationInputTokens": 600,
                    "cacheReadInputTokens": 12000,
                    "credits": 0.12,
                }],
            },
        }), encoding="utf-8")
        (amp_dir / "T-2.json").write_text(json.dumps({
            "id": "T-2",
            "title": "Legacy thread",
            "created": 1795600100000,
            "messages": [{
                "role": "assistant",
                "message": {
                    "id": "m1",
                    "model": "gpt-5",
                    "usage": {"input_tokens": 900, "output_tokens": 180, "cache_read_input_tokens": 3000},
                },
            }],
        }), encoding="utf-8")

        conn = db.open_db(self.db_path)
        try:
            res = amp.ingest(conn, roots=[amp_dir])
            conn.commit()
            self.assertEqual(res["events"], 2)
            rows = {r["session"]: dict(r) for r in conn.execute("SELECT * FROM events WHERE source='amp'")}
            self.assertEqual(rows["T-1"]["model"], "claude-opus-4-6")
            self.assertEqual(rows["T-1"]["cache_read"], 12000)
            self.assertEqual(rows["T-1"]["cache_write"], 600)
            self.assertEqual(rows["T-2"]["model"], "gpt-5")
            self.assertEqual(rows["T-2"]["provider"], "openai")
        finally:
            conn.close()

    def test_droid_openclaw_copilot_vibe_goose_and_hermes(self):
        # 1. Factory Droid (.jsonl + .settings.json sidecar fallback)
        dr = self.root / ".factory" / "sessions" / "-workspace-d"
        dr.mkdir(parents=True)
        (dr / "u1.jsonl").write_text(
            json.dumps({"type": "session_start", "id": "u1", "title": "Droid Run", "cwd": "/workspace/d", "created_at": "2026-11-26T01:00:00Z"}) + "\n",
            encoding="utf-8",
        )
        (dr / "u1.settings.json").write_text(json.dumps({
            "model": "claude-sonnet-4-6",
            "tokenUsage": {"inputTokens": 3000, "outputTokens": 500, "cacheCreation": 200, "cacheRead": 9000, "thinking": 150},
        }), encoding="utf-8")

        # 2. OpenClaw
        oc_sdir = self.root / ".openclaw" / "agents" / "coder" / "sessions"
        oc_sdir.mkdir(parents=True)
        (oc_sdir / "sessions.json").write_text(json.dumps({
            "main": {"sessionId": "oc-1", "label": "Nightly Triage", "cwd": "/workspace/claw"},
        }), encoding="utf-8")
        (oc_sdir / "oc-1.jsonl").write_text("\n".join([
            json.dumps({"type": "session", "id": "oc-1"}),
            json.dumps({
                "type": "message", "id": "om-1", "timestamp": "2026-11-26T02:00:00Z",
                "message": {
                    "role": "assistant", "model": "claude-opus-4-6",
                    "usage": {"inputTokens": 1250, "outputTokens": 320, "cacheRead": 800, "cost": {"total": 0.025}},
                },
            }),
        ]) + "\n", encoding="utf-8")

        # 3. GitHub Copilot CLI
        cp_dir = self.root / ".copilot" / "session-state" / "cp-s1"
        cp_dir.mkdir(parents=True)
        (cp_dir / "workspace.yaml").write_text("cwd: /workspace/cp\nsummary: Fix auth flow\n", encoding="utf-8")
        (cp_dir / "events.jsonl").write_text("\n".join([
            json.dumps({"type": "session.start", "timestamp": "2026-11-26T03:00:00Z", "data": {"model": "gpt-5"}}),
            json.dumps({
                "type": "assistant.usage", "id": "cu1", "timestamp": "2026-11-26T03:01:00Z",
                "data": {"model": "gpt-5", "usage": {"inputTokens": 5000, "cacheReadTokens": 3500, "outputTokens": 200}},
            }),
        ]) + "\n", encoding="utf-8")

        # 4. Mistral Vibe (v3 unified layout)
        vb_dir = self.root / ".vibe" / "logs" / "session" / "unified" / "vb-s1"
        vb_dir.mkdir(parents=True)
        (vb_dir / "meta.json").write_text(json.dumps({
            "session_id": "vb-s1",
            "title": "Vibe Check",
            "working_directory": "/workspace/vibe",
            "start_time": "2026-11-26T04:00:00Z",
            "config": {"active_model": "devstral"},
            "stats": {"session_prompt_tokens": 4200, "session_completion_tokens": 600, "session_cost": 0.009},
        }), encoding="utf-8")

        # 5. Block Goose (SQLite sessions.db)
        goose_db = self.root / "goose_sessions.db"
        gc = sqlite3.connect(str(goose_db))
        gc.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, name TEXT, working_dir TEXT, updated_at TEXT, "
            "provider_name TEXT, model_config_json TEXT, accumulated_input_tokens INT, accumulated_output_tokens INT, "
            "accumulated_cache_read_tokens INT, accumulated_cache_write_tokens INT, accumulated_cost REAL)"
        )
        gc.execute(
            "INSERT INTO sessions VALUES ('g-1', 'Goose Task', '/workspace/g', '2026-11-26T05:00:00Z', "
            "'anthropic', ?, 2000, 400, 7000, 300, 0.05)",
            (json.dumps({"model_name": "claude-sonnet-4-6"}),),
        )
        gc.commit()
        gc.close()

        # 6. Hermes Agent (SQLite state.db)
        hermes_db = self.root / "hermes_state.db"
        hc = sqlite3.connect(str(hermes_db))
        hc.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, cwd TEXT, model TEXT, started_at INT, "
            "input_tokens INT, output_tokens INT, reasoning_tokens INT, cache_read_tokens INT, cache_write_tokens INT, estimated_cost_usd REAL)"
        )
        hc.execute(
            "INSERT INTO sessions VALUES ('h-1', 'Hermes Task', '/workspace/h', 'gpt-5', 1795600200000, "
            "1800, 300, 120, 4000, 0, 0.019)"
        )
        hc.commit()
        hc.close()

        conn = db.open_db(self.db_path)
        try:
            self.assertEqual(droid.ingest(conn, roots=[self.root / ".factory"])["events"], 1)
            self.assertEqual(openclaw.ingest(conn, roots=[self.root / ".openclaw"])["events"], 1)
            self.assertEqual(copilot.ingest(conn, roots=[self.root / ".copilot"])["events"], 1)
            self.assertEqual(vibe.ingest(conn, roots=[self.root / ".vibe"])["events"], 1)
            self.assertEqual(sqlite_agents.ingest_goose(conn, db_path=goose_db)["events"], 1)
            self.assertEqual(sqlite_agents.ingest_hermes(conn, db_paths=[hermes_db])["events"], 1)
            conn.commit()

            by_src = {r["source"]: dict(r) for r in conn.execute("SELECT * FROM events")}
            self.assertEqual(by_src["droid"]["output"], 650)  # 500 + 150 thinking
            self.assertAlmostEqual(by_src["openclaw"]["reported_cost"], 0.025, places=6)
            self.assertEqual(by_src["copilot"]["input"], 1500)  # 5000 - 3500 cached
            self.assertEqual(by_src["copilot"]["cache_read"], 3500)
            self.assertEqual(by_src["vibe"]["provider"], "mistral")
            self.assertEqual(by_src["vibe"]["model"], "devstral")
            self.assertEqual(by_src["goose"]["model"], "claude-sonnet-4-6")
            self.assertAlmostEqual(by_src["goose"]["reported_cost"], 0.05, places=6)
            self.assertEqual(by_src["hermes"]["output"], 300)  # the 120 of reasoning are part of it
            self.assertAlmostEqual(by_src["hermes"]["reported_cost"], 0.019, places=6)
        finally:
            conn.close()

    def test_timing_extraction_across_ingestors(self):
        def _varint(v):
            out = bytearray()
            while True:
                b = v & 0x7F
                v >>= 7
                if v:
                    out.append(b | 0x80)
                else:
                    out.append(b)
                    return bytes(out)

        def _ld(field, payload):
            return _varint((field << 3) | 2) + _varint(len(payload)) + payload

        def _vi(field, val):
            return _varint((field << 3) | 0) + _varint(val)

        # 1. Antigravity: protobuf gen_metadata field 11 (TTFT=2.5s) + field 12 (stream=5.25s) -> dur=7750ms, ttft=2500ms
        ag_root = self.root / "ag_speed"
        cid = "99999999-1111-2222-3333-444444444444"
        tr_dir = ag_root / "brain" / cid / ".system_generated" / "logs"
        tr_dir.mkdir(parents=True)
        (tr_dir / "transcript.jsonl").write_text(
            json.dumps({
                "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-10T01:00:00Z", "model": "gemini-4-neon-xhigh",
                "input_tokens": 1000, "cache_read_tokens": 5000, "output_tokens": 620,
            }) + "\n",
            encoding="utf-8",
        )
        convs_dir = ag_root / "conversations"
        convs_dir.mkdir(parents=True)
        dur11 = _vi(1, 2) + _vi(2, 500_000_000)   # 2500ms TTFT
        dur12 = _vi(1, 5) + _vi(2, 250_000_000)   # 5250ms stream
        usage_msg = _vi(2, 1000) + _vi(3, 620)
        kv_step = _ld(1, b"last_step_index") + _ld(2, b"0")
        f1 = _ld(4, usage_msg) + _ld(11, dur11) + _ld(12, dur12) + _ld(19, b"gemini-4-neon-s") + _ld(20, kv_step)
        blob = _ld(1, f1)
        ac = sqlite3.connect(str(convs_dir / f"{cid}.db"))
        ac.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)")
        ac.execute("INSERT INTO gen_metadata VALUES (0, ?)", (blob,))
        ac.commit()
        ac.close()

        # 2. Pi: message.durationMs
        pi_root = self.root / "pi_speed"
        pi_root.mkdir()
        (pi_root / "2026-12-10_44444444-0000-7000-8000-000000000001.jsonl").write_text(
            "\n".join([
                json.dumps({"type": "session", "id": "pi-s1", "cwd": "/workspace/app"}),
                json.dumps({
                    "type": "message", "id": "m1", "timestamp": "2026-12-10T01:01:00Z",
                    "message": {
                        "role": "assistant", "model": "claude-haiku-5-5", "provider": "anthropic",
                        "durationMs": 4200, "usage": {"input": 500, "output": 420, "cacheRead": 1000, "cacheWrite": 0},
                    },
                }),
            ]) + "\n",
            encoding="utf-8",
        )

        # 3. Devin: metrics.total_time_ms & ttft_ms
        devin_db = self.root / "devin_speed.db"
        dc = sqlite3.connect(str(devin_db))
        dc.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, model TEXT, working_directory TEXT)")
        dc.execute("CREATE TABLE message_nodes (row_id INTEGER PRIMARY KEY, session_id TEXT, created_at INTEGER, chat_message TEXT)")
        dc.execute("INSERT INTO sessions VALUES ('d1', 'Speed Test', 'swe-2.1', '/workspace/app')")
        dc.execute(
            "INSERT INTO message_nodes VALUES (1, 'd1', 1796900000000, ?)",
            (json.dumps({
                "role": "assistant",
                "metadata": {
                    "request_id": "req-d1", "generation_model": "swe-2.1",
                    "metrics": {"input_tokens": 100, "cache_read_tokens": 2000, "output_tokens": 300, "total_time_ms": 3000, "ttft_ms": 900},
                },
            }),),
        )
        dc.commit()
        dc.close()

        # 4. Claude Code: api-request start matched to final assistant block via requestRef
        cl_root = self.root / "cl_speed"
        (cl_root / "proj").mkdir(parents=True)
        (cl_root / "proj" / "s1.jsonl").write_text(
            "\n".join([
                json.dumps({"type": "api-request", "id": "ref-1", "sessionId": "cl-s1", "timestamp": "2026-12-10T01:00:00.000Z"}),
                json.dumps({
                    "type": "assistant", "sessionId": "cl-s1", "requestRef": "ref-1",
                    "timestamp": "2026-12-10T01:00:02.000Z",
                    "message": {"id": "msg_c1", "model": "claude-sonnet-5-5", "usage": {"input_tokens": 50, "output_tokens": 100}},
                }),
                json.dumps({
                    "type": "assistant", "sessionId": "cl-s1", "requestRef": "ref-1",
                    "timestamp": "2026-12-10T01:00:05.500Z",
                    "message": {"id": "msg_c1", "model": "claude-sonnet-5-5", "usage": {"input_tokens": 50, "output_tokens": 550}},
                }),
                json.dumps({"type": "api-request", "id": "ref-2", "sessionId": "cl-s1", "timestamp": "2026-12-10T01:01:00.000Z"}),
                json.dumps({
                    "type": "assistant", "sessionId": "cl-s1", "requestRef": "ref-2", "apiBlockIndex": 0, "thinkingDurationMs": 2100,
                    "timestamp": "2026-12-10T01:01:03.000Z",
                    "message": {"id": "msg_c2", "model": "claude-sonnet-5-5", "usage": {"input_tokens": 50, "output_tokens": 90}},
                }),
                json.dumps({
                    "type": "assistant", "sessionId": "cl-s1", "requestRef": "ref-2", "apiBlockIndex": 1, "toolInputStreamMs": 900,
                    "timestamp": "2026-12-10T01:01:04.000Z",
                    "message": {"id": "msg_c2", "model": "claude-sonnet-5-5", "usage": {"input_tokens": 50, "output_tokens": 90}},
                }),
            ]) + "\n",
            encoding="utf-8",
        )

        # 5. OpenCode: time.created / firstToken / completed
        oc_db = self.root / "opencode_speed.db"
        oc = sqlite3.connect(str(oc_db))
        oc.execute("CREATE TABLE session_v2 (id TEXT PRIMARY KEY, title TEXT, directory TEXT, model TEXT, tokens_input INT, tokens_output INT, tokens_reasoning INT, tokens_cache_read INT, tokens_cache_write INT, time_created INT)")
        oc.execute("CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, time_created INT, data TEXT)")
        oc.execute("INSERT INTO session_v2 VALUES ('oc1', 'OC Speed', '/workspace/app', '{}', 0, 0, 0, 0, 0, 1796900000000)")
        oc.execute(
            "INSERT INTO session_message VALUES ('ocm1', 'oc1', 'assistant', 1796900000000, ?)",
            (json.dumps({
                "role": "assistant", "model": {"providerID": "anthropic", "id": "claude-opus-5-5"},
                "time": {"created": 1796900000000, "firstToken": 1796900001200, "streamed": 1796900005900, "completed": 1796900006000},
                "tokens": {"input": 100, "output": 480, "reasoning": 0, "cache": {"read": 2000, "write": 0}},
            }),),
        )
        oc.commit()
        oc.close()

        # 6. Codex: per call, from the last thing the model was given to its last output
        cx_root = self.root / "cx_speed"
        (cx_root / "sessions").mkdir(parents=True)

        def line(at, kind, ordinal=[0], **payload):
            ordinal[0] += 1
            return json.dumps({"timestamp": iso(at), "ordinal": ordinal[0], "type": kind, "payload": payload}, separators=(",", ":"))

        def iso(at):
            return "2026-12-10T01:%02d:%06.3fZ" % divmod(at, 60)

        def ms(at):
            return 1796864400000 + int(at * 1000)

        def usage(at, total):
            return line(at, "event_msg", type="token_count", info={"total_token_usage": {"input_tokens": total, "output_tokens": total // 10}})

        def item(at, kind, start):
            return line(at, "event_msg", type="item_completed", item={"type": kind, "id": "i"}, started_at_ms=ms(start), completed_at_ms=ms(at))

        (cx_root / "sessions" / "rollout-2026-12-10-55555555-0000-7000-8000-000000000001.jsonl").write_text(
            "\n".join([
                line(0, "turn_context", model="gpt-6.2-sol"),
                line(0, "event_msg", type="task_started"),
                line(1, "response_item", type="message", id="m", role="user"),
                item(1, "UserMessage", 1),
                item(4, "Reasoning", 2.1),
                line(4, "response_item", type="reasoning", id="r"),
                line(5, "response_item", type="custom_tool_call", id="t"),
                line(5.1, "token_usage_record", thread_id="x"),
                item(9, "CommandExecution", 5.2),
                line(9, "response_item", type="custom_tool_call_output", id="t"),
                usage(9.1, 1000),
                # only a tool call, logged once complete: its first output is not known. No token_usage_record either.
                line(12.1, "response_item", type="custom_tool_call", id="t"),
                line(20, "response_item", type="custom_tool_call_output", id="t"),
                usage(20.5, 2000),
                usage(20.6, 2000),
                line(21, "event_msg", type="task_complete", duration_ms=21000, time_to_first_token_ms=2100),
                # a call that was broken off leaves nothing behind for the next one
                line(30, "event_msg", type="task_started"),
                item(33, "Reasoning", 31),
                line(33, "response_item", type="reasoning", id="r"),
                line(40, "event_msg", type="task_started"),
                item(42, "AgentMessage", 41.5),
                line(42, "response_item", type="message", id="a", role="assistant"),
                usage(42, 3000),
                # the Mac was asleep in between
                line(43, "response_item", type="message", id="m", role="user"),
                line(43 + 900, "response_item", type="message", id="a", role="assistant"),
                usage(43 + 900, 4000),
            ]) + "\n",
            encoding="utf-8",
        )

        conn = db.open_db(self.db_path)
        try:
            antigravity.ingest(conn, roots=[("ide", ag_root)])
            pi.ingest(conn, sessions_root=pi_root)
            devin.ingest(conn, db_path=devin_db)
            claude.ingest(conn, projects_root=cl_root)
            opencode.ingest(conn, db_path=oc_db)
            codex.ingest(conn, codex_root=cx_root)
            conn.commit()

            rows = {r["id"]: dict(r) for r in conn.execute("SELECT id, source, output, duration_ms, ttft_ms FROM events")}
            ag_ev = next(r for r in rows.values() if r["source"] == "antigravity")
            self.assertEqual(ag_ev["duration_ms"], 7750)
            self.assertEqual(ag_ev["ttft_ms"], 2500)

            pi_ev = next(r for r in rows.values() if r["source"] == "pi")
            self.assertEqual(pi_ev["duration_ms"], 4200)
            self.assertIsNone(pi_ev["ttft_ms"])

            dev_ev = next(r for r in rows.values() if r["source"] == "devin")
            self.assertEqual(dev_ev["duration_ms"], 3000)
            self.assertEqual(dev_ev["ttft_ms"], 900)

            cl_ev, cl_first = (rows["claude:msg_c%d" % n] for n in (1, 2))
            self.assertEqual((cl_ev["output"], cl_ev["duration_ms"], cl_ev["ttft_ms"]), (550, 5500, None))
            self.assertEqual((cl_first["duration_ms"], cl_first["ttft_ms"]), (4000, 900))

            oc_ev = next(r for r in rows.values() if r["source"] == "opencode")
            self.assertEqual(oc_ev["duration_ms"], 6000)
            self.assertEqual(oc_ev["ttft_ms"], 1200)

            cx_evs = sorted((r for r in rows.values() if r["source"] == "codex"), key=lambda x: x["id"])
            self.assertEqual([(r["duration_ms"], r["ttft_ms"]) for r in cx_evs], [(4100, 1100), (3000, None), (2000, 1500), (None, None)])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
