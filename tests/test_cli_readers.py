"""Readers for Kimi Code, Qwen Code, Gemini CLI, iFlow, Step Code, the OpenCode family and the Cline family."""

import itertools
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from tally import db
from tally.ingest import cline_family, gemini_cli, iflow, kimi, opencode, pi, qwen_code


def jsonl(path, records, tail=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records) + tail, encoding="utf-8")


def append(path, records):
    with path.open("a", encoding="utf-8") as f:
        f.write("".join(json.dumps(r) + "\n" for r in records))


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        db.init_db(self.tmp / "tally.db")
        self.conn = db.open_db(self.tmp / "tally.db")
        self.addCleanup(self.conn.close)

    def events(self, source):
        return self.conn.execute(
            "SELECT * FROM events WHERE source=? AND calls<>0 ORDER BY time, id", (source,)
        ).fetchall()

    def usage(self, source):
        return [(r["input"], r["cache_read"], r["cache_write"], r["output"]) for r in self.events(source)]

    def sessions(self, source):
        rows = self.conn.execute("SELECT id, title, project FROM sessions WHERE source=?", (source,))
        return {r["id"]: (r["title"], r["project"]) for r in rows}

    def assert_quiet(self, run):
        """A second look at unchanged logs changes nothing."""
        db.keep_rows(self.conn)
        self.conn.execute("UPDATE events SET dirty=0")
        run()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM events WHERE dirty=1").fetchone()[0], 0)


class KimiCodeTest(Case):
    def record(self, t, inp, scope="turn", model="kimi-code/kimi-for-coding", **extra):
        usage = {"inputOther": inp, "output": 20, "inputCacheRead": 300, "inputCacheCreation": 7}
        usage.update(extra)
        return {"type": "usage.record", "agentId": "main", "model": model, "usage": usage, "usageScope": scope, "time": t}

    def test_usage_records_forks_and_half_lines(self):
        root = self.tmp / ".kimi-code/sessions"
        session = root / "wd_demo_0a1b/session_one"
        wire = session / "agents/main/wire.jsonl"
        first = [
            {"type": "metadata", "protocol_version": "1.5", "created_at": 1},
            self.record(1_790_000_000_000, 100),
            {"type": "context.append_loop_event", "event": {"type": "step.end", "usage": {"inputOther": 999}}},
            self.record(1_790_000_001_000, 101, scope="session"),
            self.record(1_790_000_002_000, 102, scope="prediction"),
            self.record(1_790_000_003_000, 555, source="estimated"),
        ]
        jsonl(wire, first, tail='{"type": "usage.record", "model": "kimi-code/k3"')
        write_json(session / "state.json", {"cwd": "/work/demo", "title": "Fix login", "titleKind": "custom"})
        jsonl(session / "agents/agent-1/wire.jsonl", [dict(self.record(1_790_000_000_500, 50), agentId="agent-1")])

        def run():
            kimi.ingest(self.conn, roots=[root])

        run()
        self.assertEqual(self.usage("kimi"), [(100, 300, 7, 20), (50, 300, 7, 20), (101, 300, 7, 20), (102, 300, 7, 20)])
        self.assertEqual({r["model"] for r in self.events("kimi")}, {"kimi-for-coding"})
        self.assertEqual({r["provider"] for r in self.events("kimi")}, {"moonshot"})
        self.assertEqual(self.sessions("kimi")["session_one"], ("Fix login", "/work/demo"))
        self.assert_quiet(run)

        # A fork copies the records and then says where the copies end.
        fork = root / "wd_demo_0a1b/session_two"
        jsonl(
            fork / "agents/main/wire.jsonl",
            first + [{"type": "forked", "agentId": "main", "time": 1_790_000_100_000}, self.record(1_790_000_101_000, 9)],
        )
        run()
        self.assertEqual(len(self.events("kimi")), 5)
        by_session = {(r["input"], r["session"]) for r in self.events("kimi")}
        self.assertIn((100, "session_one"), by_session)
        self.assertIn((9, "session_two"), by_session)

    def test_alias_is_resolved_by_an_older_request_record(self):
        root = self.tmp / ".kimi-code/sessions"
        jsonl(
            root / "wd/s1/agents/main/wire.jsonl",
            [
                {"type": "llm.request", "kind": "loop", "provider": "anthropic", "model": "claude-sonnet-4-5",
                 "modelAlias": "work", "time": 1},
                self.record(1_790_000_000_000, 10, model="work"),
            ],
        )
        kimi.ingest(self.conn, roots=[root])
        row = self.events("kimi")[0]
        self.assertEqual((row["model"], row["provider"]), ("claude-sonnet-4-5", "anthropic"))


class QwenCodeTest(Case):
    def ledger(self, rid, session, stamp, **kw):
        row = {"schemaVersion": 1, "id": rid, "timestamp": stamp, "sessionId": session, "model": "qwen3-coder-plus",
               "authType": "openai", "source": "main", "inputTokens": 1000, "outputTokens": 200, "cachedTokens": 600,
               "thoughtsTokens": 50, "totalTokens": 1200, "apiDurationMs": 900}
        row.update(kw)
        return row

    def chat(self, uuid, session, stamp, prompt=1000, out=200, **kw):
        row = {"uuid": uuid, "sessionId": session, "timestamp": stamp, "type": "assistant", "cwd": "/work/q",
               "model": "qwen3-coder-plus",
               "usageMetadata": {"promptTokenCount": prompt, "candidatesTokenCount": out, "thoughtsTokenCount": 50,
                                 "cachedContentTokenCount": 600, "totalTokenCount": prompt + out}}
        row.update(kw)
        return row

    def test_ledger_and_chats_count_each_call_once(self):
        home = self.tmp / ".qwen"
        chats = home / "projects/-work-q/chats"
        first = self.chat("u1", "s1", "2026-12-01T10:00:00.000Z")
        jsonl(chats / "s1.jsonl", [first], tail='{"uuid": "half')
        jsonl(home / "usage/token-usage-2026-12.jsonl", [self.ledger("L1", "s1", "2026-12-01T10:00:01.000Z")])

        def run():
            qwen_code.ingest(self.conn, roots=[home])

        run()
        # One call, from the ledger; thoughts are inside the candidates because the total says so.
        self.assertEqual(self.usage("qwen_code"), [(400, 600, 0, 200)])
        self.assertEqual(self.sessions("qwen_code")["s1"], ("", "/work/q"))
        self.assert_quiet(run)

        # A call without a ledger line, its copy on a branch, and a name for the session.
        second = self.chat("u2", "s1", "2026-12-01T11:00:00.000Z", prompt=2000, out=300)
        second["usageMetadata"]["totalTokenCount"] = 2350  # thoughts beside the candidates
        append(chats / "s1.jsonl", [])
        jsonl(chats / "s1.jsonl", [first, second, {"uuid": "t1", "sessionId": "s1", "type": "system",
              "subtype": "custom_title", "systemPayload": {"customTitle": "Parser"}, "cwd": "/work/q",
              "timestamp": "2026-12-01T11:00:01.000Z"}])
        jsonl(chats / "s2.jsonl", [dict(first, sessionId="s2", forkedFrom={"sessionId": "s1", "messageUuid": "u1"}),
                                   dict(second, sessionId="s2", forkedFrom={"sessionId": "s1", "messageUuid": "u2"})])
        run()
        self.assertEqual(self.usage("qwen_code"), [(400, 600, 0, 200), (1400, 600, 0, 350)])
        self.assertEqual(self.sessions("qwen_code")["s1"][0], "Parser")

    def test_older_chats_under_tmp_and_the_ledger_coming_later(self):
        home = self.tmp / ".qwen"
        jsonl(home / "tmp/abc/chats/s9.jsonl", [self.chat("u9", "s9", "2026-02-01T10:00:00.000Z")])
        qwen_code.ingest(self.conn, roots=[home])
        self.assertEqual(len(self.events("qwen_code")), 1)
        jsonl(home / "usage/token-usage-2026-02.jsonl", [self.ledger("L9", "s9", "2026-02-01T10:00:02.000Z")])
        qwen_code.ingest(self.conn, roots=[home])
        self.assertEqual([r["id"] for r in self.events("qwen_code")], ["qwen_code:u:L9"])


class GeminiCliTest(Case):
    def message(self, mid, inp=1000, out=100, **kw):
        row = {"id": mid, "timestamp": "2026-12-01T10:00:00.000Z", "type": "gemini", "model": "gemini-3-pro",
               "tokens": {"input": inp, "output": out, "cached": 400, "thoughts": 30, "tool": 0, "total": inp + out + 30}}
        row.update(kw)
        return row

    def test_subagents_checkpoints_and_the_home_variable(self):
        home = self.tmp / "home"
        chats = home / ".gemini/tmp/demo/chats"
        (chats.parent).mkdir(parents=True)
        (chats.parent / ".project_root").write_text("/work/g", encoding="utf-8")
        meta = {"sessionId": "parent-1", "projectHash": "h", "startTime": "2026-12-01T10:00:00.000Z", "kind": "main"}
        main = chats / "session-2026-12-01T10-00-parent-1.jsonl"
        jsonl(main, [meta, self.message("m1", tokens=None), self.message("m1")], tail='{"id": "m2", "type": "gemini"')
        jsonl(chats / "parent-1/child-1.jsonl",
              [dict(meta, sessionId="child-1", kind="subagent"), self.message("c1", inp=500)])

        def run():
            with mock.patch.dict(os.environ, {"GEMINI_CLI_HOME": str(home)}, clear=False):
                os.environ.pop("TALLY_GEMINI_DIR", None)
                gemini_cli.ingest(self.conn, qwen_root=self.tmp / "none")

        run()
        self.assertEqual(self.usage("gemini_cli"), [(100, 400, 0, 130), (600, 400, 0, 130)])
        self.assertEqual({r["session"] for r in self.events("gemini_cli")}, {"parent-1"})
        self.assertEqual(self.sessions("gemini_cli")["parent-1"][1], "/work/g")
        self.assert_quiet(run)

        # A rewind takes messages off the screen, not off the bill; a checkpoint repeats what was already counted.
        jsonl(main, [meta, {"$set": {"messages": [self.message("m9", inp=700)]}}])
        run()
        self.assertEqual(len(self.events("gemini_cli")), 3)


class IflowTest(Case):
    def reply(self, uuid, inp, out):
        return {"uuid": uuid, "sessionId": "s1", "timestamp": "2026-12-01T10:00:00.000Z", "type": "assistant",
                "cwd": "/work/i",
                "message": {"id": "m-" + uuid, "role": "assistant", "model": "GLM-4.6",
                            "usage": {"input_tokens": inp, "output_tokens": out}}}

    def test_only_recorded_numbers_count_and_once(self):
        home = self.tmp / ".iflow"
        log = home / "projects/-work-i/s1.jsonl"
        jsonl(log, [self.reply("a", 900, 30), self.reply("b", 0, 0)], tail='{"uuid": "c"')
        jsonl(home / "projects/-work-i/s2.jsonl", [dict(self.reply("a", 900, 30), sessionId="s2")])

        def run():
            iflow.ingest(self.conn, roots=[home])

        run()
        self.assertEqual(self.usage("iflow"), [(900, 0, 0, 30)])
        self.assertEqual(self.sessions("iflow")["s1"], ("", "/work/i"))
        self.assert_quiet(run)


class StepCodeTest(Case):
    def test_forks_and_maintenance_calls(self):
        root = self.tmp / ".stepcode/agent/sessions"
        usage = {"input": 100, "output": 20, "cacheRead": 50, "cacheWrite": 0}
        header = {"type": "session", "version": 3, "id": "one", "timestamp": "2026-12-01T10:00:00.000Z", "cwd": "/work/s"}
        reply = {"type": "message", "id": "aaaa0001", "parentId": None, "timestamp": "2026-12-01T10:00:05.000Z",
                 "message": {"role": "assistant", "provider": "stepcode", "model": "step-3.5", "usage": usage}}
        clm = {"type": "custom", "customType": "step-auto-clm-usage", "id": "aaaa0002", "parentId": "aaaa0001",
               "timestamp": "2026-12-01T10:00:06.000Z",
               "data": {"sessionId": "one", "provider": "stepcode", "model": "step-3.5-flash",
                        "usage": dict(usage, input=7)}}
        jsonl(root / "--work-s--/2026-12-01T10-00-00_one.jsonl", [header, reply, clm])
        fork = dict(header, id="two", timestamp="2026-12-02T10:00:00.000Z", parentSession="x")
        own = dict(reply, id="bbbb0001", timestamp="2026-12-02T10:00:05.000Z")
        jsonl(root / "--a--/2026-12-02T10-00-00_two.jsonl", [fork, reply, clm, own])

        def run():
            pi.ingest_step(self.conn, sessions_root=root)

        run()
        self.assertEqual(self.usage("step_code"), [(100, 50, 0, 20), (7, 50, 0, 20), (100, 50, 0, 20)])
        self.assertEqual([r["session"] for r in self.events("step_code")], ["one", "one", "two"])
        self.assertEqual(self.events("step_code")[1]["model"], "step-3.5-flash")
        self.assert_quiet(run)


def opencode_db(path, sessions=(), messages=(), v2=(), parts=(), imports=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS session(id TEXT PRIMARY KEY, directory TEXT, title TEXT, parent_id TEXT,"
            " time_created INTEGER, time_updated INTEGER);"
            "CREATE TABLE IF NOT EXISTS message(id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER,"
            " time_updated INTEGER, data TEXT);"
            "CREATE TABLE IF NOT EXISTS session_message(id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER,"
            " time_created INTEGER, time_updated INTEGER, data TEXT);"
            "CREATE TABLE IF NOT EXISTS part(id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, data TEXT);"
        )
        for sid, created in sessions:
            conn.execute("INSERT OR REPLACE INTO session VALUES (?, '/work/o', 'Named', NULL, ?, ?)",
                         (sid, created, created))
        for mid, sid, created, data in messages:
            conn.execute("INSERT OR REPLACE INTO message VALUES (?, ?, ?, ?, ?)",
                         (mid, sid, created, created, json.dumps(data)))
        for mid, sid, kind, created, data in v2:
            conn.execute("INSERT OR REPLACE INTO session_message VALUES (?, ?, ?, 1, ?, ?, ?)",
                         (mid, sid, kind, created, created, json.dumps(data)))
        for pid, mid, data in parts:
            conn.execute("INSERT OR REPLACE INTO part VALUES (?, ?, '', ?)", (pid, mid, json.dumps(data)))
        if imports is not None:
            conn.execute("CREATE TABLE external_import(source TEXT, source_key TEXT, session_id TEXT,"
                         " time_imported INTEGER, message_ids TEXT)")
            conn.executemany("INSERT INTO external_import VALUES ('claude', ?, ?, ?, ?)", imports)
        conn.commit()


def reply(created, inp=100, role="assistant"):
    return {"role": role, "modelID": "claude-sonnet-4-5", "providerID": "anthropic",
            "time": {"created": created, "completed": created + 500},
            "tokens": {"input": inp, "output": 20, "reasoning": 5, "cache": {"read": 300, "write": 7}}}


class OpenCodeTest(Case):
    T = 1_790_000_000_000

    def run_on(self, path, fn=opencode.ingest):
        return lambda: fn(self.conn, db_path=path)

    def test_both_message_tables_forks_steps_and_compaction(self):
        path = self.tmp / "opencode.db"
        step = {"type": "step-finish", "tokens": {"input": 40, "output": 2, "reasoning": 1, "cache": {"read": 3, "write": 0}}}
        v2_reply = {"model": {"id": "claude-sonnet-4-5", "providerID": "anthropic"}, "content": ["long"],
                    "time": {"created": self.T + 3000}, "tokens": reply(0, inp=55)["tokens"]}
        opencode_db(
            path,
            sessions=[("s1", self.T), ("fork", self.T + 10_000)],
            messages=[
                ("m1", "s1", self.T + 1000, reply(self.T + 1000)),
                ("m2", "s1", self.T + 2000, reply(self.T + 2000, inp=40)),
                ("copy", "fork", self.T + 10_001, reply(self.T + 1000)),
            ],
            v2=[
                ("n1", "s1", "assistant", self.T + 3000, v2_reply),
                ("n2", "s1", "compaction", self.T + 4000,
                 {"model": {"id": "claude-sonnet-4-5", "providerID": "anthropic"}, "time": {"created": self.T + 4000},
                  "tokens": reply(0, inp=66)["tokens"]}),
                ("n3", "s1", "user", self.T + 4500, {"time": {"created": self.T + 4500}}),
            ],
            parts=[("p1", "m2", step), ("p2", "m2", step), ("p3", "m1", step)],
        )
        run = self.run_on(path)
        run()
        # m2 ran two steps: the message holds the last one only, so the steps are added up.
        self.assertEqual(self.usage("opencode"), [(100, 300, 7, 25), (80, 6, 0, 6), (55, 300, 7, 25), (66, 300, 7, 25)])
        self.assertEqual({r["session"] for r in self.events("opencode")}, {"s1"})
        self.assert_quiet(run)

    def test_what_the_tool_deletes_stays_counted(self):
        path = self.tmp / "opencode.db"
        opencode_db(path, sessions=[("s1", self.T)], messages=[("m1", "s1", self.T + 1000, reply(self.T + 1000))])
        opencode.ingest(self.conn, db_path=path)
        with closing(sqlite3.connect(path)) as src:
            src.execute("DELETE FROM message")
            src.execute("DELETE FROM session")
            src.commit()
        opencode.ingest(self.conn, db_path=path)
        self.assertEqual(len(self.events("opencode")), 1)

    def test_every_database_of_the_folder(self):
        data = self.tmp / "opencode"
        for name, mid in (("opencode.db", "a"), ("opencode-dev.db", "b")):
            opencode_db(data / name, sessions=[("s" + mid, self.T)],
                        messages=[(mid, "s" + mid, self.T + 1000, reply(self.T + 1000))])
        with mock.patch.dict(os.environ, {"OPENCODE_DATA_DIR": str(data), "TALLY_OPENCODE_DB": "",
                                          "OPENCODE_DB": "", "XDG_DATA_HOME": str(self.tmp / "x")}), \
                mock.patch.object(opencode, "platform_data_candidates", lambda *a: []):
            opencode.ingest(self.conn)
        self.assertEqual(sorted(r["id"] for r in self.events("opencode")), ["opencode:msg:a", "opencode:msg:b"])

    def test_kilo_cli_is_its_own_source(self):
        path = self.tmp / "kilo.db"
        opencode_db(path, sessions=[("s1", self.T)], messages=[("m1", "s1", self.T + 1000, reply(self.T + 1000))])
        opencode.ingest_kilo(self.conn, db_path=path)
        self.assertEqual([r["id"] for r in self.events("kilo_cli")], ["kilo_cli:msg:m1"])
        self.assertEqual(self.events("kilo_cli")[0]["agent"], "Kilo CLI")

    def kilo(self, path, replies):
        """Write or rewrite replies of Kilo CLI. replies: (id, session, what its `cost` says, what its steps cost,
        sub-agent sessions it started, whether it has its numbers yet)."""
        messages, parts = [], []
        for mid, sid, cost, steps, children, booked in replies:
            # one time for one id, however often it is written; a sub-agent answers after the reply that started it, and
            # "a1" runs before "q" resumes its session
            at = self.T + {"p": 10, "a1": 20, "b1": 25, "q": 30, "a2": 40}.get(
                mid, sum(map(ord, mid)) + (5000 if mid.startswith("of-") else 0))
            data = dict(reply(at), cost=cost)
            if not booked:
                data["tokens"] = {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}
            messages.append((mid, sid, at, data))
            parts += [("%s-s%d" % (mid, n), mid, {"type": "step-finish", "cost": c, "tokens": data["tokens"]})
                      for n, c in enumerate(steps)]
            parts += [("%s-t-%s" % (mid, child), mid, {"type": "tool", "tool": "task", "state": {
                "status": "completed", "metadata": {"sessionId": child}}}) for child in children]
        opencode_db(path, sessions=[(sid, self.T) for _, sid, *_ in replies], messages=messages, parts=parts)

    def paid(self):
        """What each reply of Kilo CLI that counts was paid, 0 where the price list says."""
        return {r["id"].split(":")[-1]: round(r["reported_cost"] or 0, 9) for r in self.events("kilo_cli")}

    def test_kilo_cli_counts_what_a_sub_agent_cost_once(self):
        # what the reply's `cost` says, what its steps cost, what each sub-agent it names has spent (None: no call of
        # it is there to be counted), and what the reply is left with
        cases = {
            "all": (0.40, [0.10], [0.30], 0.10),
            "two-steps": (0.45, [0.10, 0.05], [0.30], 0.15),
            "free": (0.30, [0], [0.30], 0),  # its own steps had no price: the table has one
            "no-sub-agent": (0.1 + 0.2, [0.1, 0.2], [], 0.3),
            "no-call-there": (0.40, [0.10], [None], 0.40),
            "part-there": (0.40, [0.10], [0.20], 0.20),
            "one-of-two": (0.70, [0.10], [0.30, None], 0.40),
            "both": (0.70, [0.10], [0.30, 0.30], 0.10),
            # the sub-agent's conversation was gone on with by hand: never below what the reply's own steps cost
            "gone-on": (0.40, [0.10], [0.50], 0.10),
            "step-without-cost": (0.40, [None], [0.30], 0.40),
        }
        replies = []
        for name, (cost, steps, spent, _) in cases.items():
            children = ["%s%d" % (name, n) for n in range(len(spent))]
            replies.append((name, "s1", cost, steps, children, True))
            replies += [("of-" + child, child, c or 0.30, [], [], c is not None)
                        for child, c in zip(children, spent)]
        path = self.tmp / "kilo.db"
        self.kilo(path, replies)
        run = self.run_on(path, opencode.ingest_kilo)
        run()
        paid = self.paid()
        self.assertEqual({name: paid[name] for name in cases}, {name: left for name, (*_, left) in cases.items()})
        said = {r[0]: r[2] for r in replies}
        self.assertEqual(said["no-sub-agent"], 0.1 + 0.2)
        self.assertEqual(self.conn.execute(
            "SELECT reported_cost FROM events WHERE id='kilo_cli:msg:no-sub-agent'").fetchone()[0], 0.1 + 0.2)
        self.assert_quiet(run)

    def test_kilo_cli_comes_to_the_same_sum_in_whatever_order(self):
        # p started a, which started b; q resumed a, which answered once more. Kilo adds each cost on the way up.
        chains = {
            "nested": [("p", "s1", 0.50, [0.10], ["a"]), ("a1", "a", 0.40, [0.10], ["b"]), ("b1", "b", 0.30, [], [])],
            "resumed": [("p", "s1", 0.40, [0.10], ["a"]), ("q", "s1", 0.30, [0.10], ["a"]),
                        ("a1", "a", 0.30, [], []), ("a2", "a", 0.20, [], [])],
        }
        left = {"nested": {"p": 0.10, "a1": 0.10, "b1": 0.30},
                "resumed": {"p": 0.10, "q": 0.10, "a1": 0.30, "a2": 0.20}}
        for name, chain in chains.items():
            for n, order in enumerate(itertools.permutations(chain)):
                with self.subTest(chain=name, order=[r[0] for r in order]):
                    path = self.tmp / ("%s%d" % (name, n)) / "kilo.db"
                    self.conn.execute("DELETE FROM events")
                    self.kilo(path, [(*r, False) for r in chain])
                    for i, arrived in enumerate(order, 1):
                        self.kilo(path, [(*arrived, True)])
                        opencode.ingest_kilo(self.conn, db_path=path)
                        here = {r[0] for r in order[:i]}
                        if name == "nested":
                            # what the highest of them says holds all below it
                            total = next(r[2] for r in chain if r[0] in here)
                        else:  # each run of the sub-agent: what is said above, or else what is here of it
                            said = {r[0]: r[2] for r in chain}
                            total = sum(said[up] if up in here else said[down] if down in here else 0
                                        for up, down in (("p", "a1"), ("q", "a2")))
                        self.assertAlmostEqual(sum(self.paid().values()), total, msg=(i, self.paid()))
                    self.assertEqual(self.paid(), left[name])

    def test_kilo_cli_reads_again_what_an_older_version_took_off(self):
        path = self.tmp / "kilo.db"
        self.kilo(path, [("p", "s1", 0.40, [0.10], ["a"], True), ("a1", "a", 0.30, [], [], False)])
        run = self.run_on(path, opencode.ingest_kilo)
        run()
        self.assertEqual(self.paid(), {"p": 0.40})
        # As 2.9.2 began it: taken off although no call of the sub-agent is counted, and the database read to its end.
        self.conn.execute("UPDATE events SET reported_cost=0.10, dirty=0")
        key, state = self.conn.execute("SELECT k, v FROM meta WHERE k GLOB 'kilo_cli_db_*'").fetchone()
        db.meta_set_json(self.conn, key, dict(json.loads(state), rules=2))
        run()
        self.assertEqual(self.paid(), {"p": 0.40})
        # The sub-agent's numbers come, then its session is deleted: what was taken off stays off.
        self.kilo(path, [("a1", "a", 0.30, [], [], True)])
        run()
        self.assertEqual(self.paid(), {"p": 0.10, "a1": 0.30})
        with closing(sqlite3.connect(path)) as src:
            src.execute("DELETE FROM session WHERE id='a'")
            src.execute("DELETE FROM message WHERE session_id='a'")
            src.execute("UPDATE message SET time_updated=time_updated+1")
            src.commit()
        run()
        self.assertEqual(self.paid(), {"p": 0.10, "a1": 0.30})

    def test_opencode_and_micode_keep_the_cost_they_say(self):
        # Neither adds a sub-agent's cost to the reply that started it. MiCode's `cost` holds more than its steps for
        # another reason (the candidates and the judge of its max mode), which is counted nowhere else.
        data = dict(reply(self.T + 1), cost=0.40)
        parts = [("s", "m", {"type": "step-finish", "cost": 0.10, "tokens": data["tokens"]}),
                 ("t", "m", {"type": "tool", "tool": "task", "state": {"metadata": {"sessionId": "child"}}})]
        for name, fn in (("opencode", opencode.ingest), ("micode", opencode.ingest_micode)):
            path = self.tmp / (name + ".db")
            opencode_db(path, sessions=[("s1", self.T), ("child", self.T)], messages=[("m", "s1", self.T + 1, data)],
                        parts=parts)
            fn(self.conn, db_path=path)
            self.assertEqual([r["reported_cost"] for r in self.events(name)], [0.40], name)

    def test_micode_leaves_out_what_it_imported(self):
        path = self.tmp / "mimocode.db"
        opencode_db(
            path,
            sessions=[("s1", self.T), ("s2", self.T)],
            messages=[
                ("old", "s1", self.T + 1000, reply(self.T + 1000)),
                ("mine", "s1", self.T + 9000, reply(self.T + 9000, inp=9)),
                ("before", "s2", self.T + 1000, reply(self.T + 1000)),
                ("after", "s2", self.T + 9000, reply(self.T + 9000, inp=8)),
            ],
            imports=[("k1", "s1", self.T + 5000, json.dumps(["old"])), ("k2", "s2", self.T + 5000, None)],
        )
        run = self.run_on(path, opencode.ingest_micode)
        run()
        self.assertEqual(sorted(r["id"] for r in self.events("micode")), ["micode:msg:after", "micode:msg:mine"])
        self.assert_quiet(run)


def api_req(ts, tokens_in=1000, **extra):
    payload = {"tokensIn": tokens_in, "tokensOut": 100, "cacheReads": 600, "cacheWrites": 50}
    payload.update(extra)
    return {"ts": ts, "type": "say", "say": "api_req_started", "text": json.dumps(payload)}


class ClineFamilyTest(Case):
    T = 1_790_000_000_000

    def run_on(self, **dirs):
        return lambda: cline_family.ingest(self.conn, **dirs)

    def task(self, name, messages, task="t1"):
        path = self.tmp / name / "tasks" / task / "ui_messages.json"
        write_json(path, messages)
        return path.parent.parent

    def test_zoo_and_roo_count_cached_tokens_once(self):
        zoo = self.task("zoo", [api_req(self.T, apiProtocol="openai")])
        roo = self.task("roo", [api_req(self.T, apiProtocol="anthropic")])
        cline = self.task("cline", [api_req(self.T)])
        self.run_on(zoo_dirs=[zoo], roo_dirs=[roo], cline_dirs=[cline])()
        self.assertEqual(self.usage("zoo_code"), [(350, 600, 50, 100)])
        self.assertEqual(self.usage("roo_code"), [(350, 600, 50, 100)])
        self.assertEqual(self.usage("cline"), [(1000, 600, 50, 100)])

    def test_deleted_messages_stay_and_released_ids_are_kept(self):
        root = self.task("cline", [{"ts": 1, "type": "say", "say": "text"}, api_req(self.T), api_req(self.T + 1000, 7)])
        # As Tally 2.4 keyed it: time and place in the list.
        db.insert_events(self.conn, [db.make_event("cline:t1:%d-1" % self.T, "cline", "t1", "Cline", "anthropic",
                                                   "claude-sonnet-4-5", "turn", self.T, 1000, 600, 50, 100)])
        run = self.run_on(cline_dirs=[root])
        db.keep_rows(self.conn)
        run()
        self.assertEqual(sorted(r["id"] for r in self.events("cline")),
                         ["cline:t1:%d-1" % self.T, "cline:t1:%d-2" % (self.T + 1000)])
        self.task("cline", [api_req(self.T + 1000, 7),
                            {"ts": self.T + 2000, "type": "say", "say": "subagent_usage",
                             "text": json.dumps({"tokensIn": 33, "tokensOut": 3, "cacheReads": 0, "cacheWrites": 0})},
                            {"ts": self.T + 3000, "type": "say", "say": "deleted_api_reqs",
                             "text": json.dumps({"tokensIn": 1000, "tokensOut": 100})}])
        run()
        self.assertEqual([r["input"] for r in self.events("cline")], [1000, 7, 33])
        self.assert_quiet(run)

    def test_current_cline_sessions(self):
        root = self.tmp / "data/sessions"
        def assistant(mid, ts, inp, **kw):
            row = {"id": mid, "role": "assistant", "ts": ts, "modelInfo": {"id": "claude-sonnet-4-5", "provider": "anthropic"},
                   "metrics": {"inputTokens": inp, "outputTokens": 100, "cacheReadTokens": 600, "cacheWriteTokens": 50}}
            row.update(kw)
            return row
        write_json(root / "s1/s1.json", {"session_id": "s1", "cwd": "/work/c", "started_at": "2026-09-21T00:00:00Z",
                                         "metadata": {"title": "the first prompt"}})
        t = 1_790_100_000_000
        write_json(root / "s1/s1.messages.json", {"version": 1, "messages": [
            {"id": "u1", "role": "user", "ts": t}, assistant("msg_a", t + 1, 1000)]})
        write_json(root / "s1/s1__agent.messages.json", {"version": 1, "messages": [assistant("msg_b", t + 2, 700)]})
        # A restored session carries the same messages again.
        write_json(root / "s2/s2.json", {"session_id": "s2", "cwd": "/work/c", "started_at": "2026-12-01T00:00:00Z"})
        write_json(root / "s2/s2.messages.json", {"version": 1, "messages": [assistant("msg_a", t + 1, 1000)]})
        # Imported from another tool: what happened before the import is that tool's.
        write_json(root / "s3/s3.json", {"session_id": "s3", "metadata": {"importedFrom": {"importedAt": t + 10}}})
        write_json(root / "s3/s3.messages.json", {"version": 1, "messages": [
            assistant("msg_x", t + 5, 5000), assistant("msg_y", t + 20, 800)]})
        run = self.run_on(cline_sessions_dirs=[root])
        run()
        self.assertEqual(self.usage("cline"), [(350, 600, 50, 100), (50, 600, 50, 100), (150, 600, 50, 100)])
        self.assertEqual({r["session"] for r in self.events("cline")}, {"s1", "s3"})
        self.assertEqual(self.sessions("cline")["s1"], ("", "/work/c"))
        self.assert_quiet(run)


class SplitSessionTest(Case):
    """One session spread over several files counts all of them (audit R6, F8 and F12)."""

    def segment(self, mid, **tokens):
        return {"sessionId": "s", "messages": [{"type": "assistant", "id": mid, "timestamp": "2026-12-01T13:59:59Z",
                                                "tokens": tokens}]}

    def test_gemini_and_qwen_fragments(self):
        for name in ("g", "q"):
            chats = self.tmp / name / "tmp/a/chats"
            write_json(chats / "session-a.json", self.segment("1", input=10, cached=7, output=4, thoughts=5, tool=2, total=21))
            write_json(chats / "session-b.json", self.segment("2", input=3))
        gemini_cli.ingest(self.conn, gemini_root=self.tmp / "g", qwen_root=self.tmp / "q")
        for source in ("gemini_cli", "qwen_code"):
            self.assertEqual(sum(sum(row) for row in self.usage(source)), 24, source)

    def test_a_jsonl_session_read_by_an_older_tally_is_not_doubled(self):
        chats = self.tmp / "g/tmp/a/chats"
        log = chats / "session-2026-12-01T13-59-abcd.jsonl"
        jsonl(log, [{"sessionId": "real-id"},
                    {"type": "gemini", "id": "1", "timestamp": "2026-12-01T13:59:59Z", "tokens": {"input": 10}}])
        # Tally 2.4 took the file name for the session.
        db.insert_events(self.conn, [db.make_event("gemini_cli:%s:1" % log.stem, "gemini_cli", log.stem, "Gemini CLI",
                                                   "google", "unknown", "turn", 1_796_000_000_000, 10, 0, 0, 0)])
        db.keep_rows(self.conn)
        gemini_cli.ingest(self.conn, gemini_root=self.tmp / "g", qwen_root=self.tmp / "none")
        self.assertEqual([(r["session"], r["input"]) for r in self.events("gemini_cli")], [("real-id", 10)])

    def test_kimi_fragments_and_a_total_that_holds_both_cache_parts(self):
        usage = {"input_tokens": 10, "cached_tokens": 7, "cache_creation_input_tokens": 2, "output_tokens": 3,
                 "total_tokens": 13}
        root = self.tmp / ".kimi/sessions"
        for work, mid in (("a", "m1"), ("b", "m2")):
            jsonl(root / work / "s/wire.jsonl", [{"timestamp": "2026-12-01T13:59:59Z", "type": "StatusUpdate",
                                                  "message_id": mid, "token_usage": usage}])
        kimi.ingest(self.conn, roots=[root])
        self.assertEqual(self.usage("kimi"), [(1, 7, 2, 3), (1, 7, 2, 3)])

    def test_cline_fragments(self):
        roots = []
        for editor, ts in (("code", 1000), ("cursor", 2000)):
            write_json(self.tmp / editor / "tasks/s/ui_messages.json", [api_req(1_796_000_000_000 + ts)])
            roots.append(self.tmp / editor)
        cline_family.ingest(self.conn, cline_dirs=roots)
        self.assertEqual(len(self.events("cline")), 2)


if __name__ == "__main__":
    unittest.main()
