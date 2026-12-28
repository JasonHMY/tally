"""What was once counted stays counted, each call once, however a tool keeps, cleans up or copies its records."""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tally import db
from tally.ingest import amp, antigravity, copilot, devin, droid, dsbot, openclaw, opencode, pi, sqlite_agents, vibe
from tally.ingest.utils import LineScan


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        db.init_db(self.root / "tally.db")
        self.conn = db.open_db(self.root / "tally.db")
        db.keep_rows(self.conn)  # as a real run does

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def tokens(self):
        sql = "SELECT COALESCE(SUM(input+cache_read+cache_write+output), 0) FROM events WHERE calls>0"
        return self.conn.execute(sql).fetchone()[0]

    def database(self, name, *statements):
        """(Re)write a tool's SQLite database."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        src = sqlite3.connect(str(path))
        for statement in statements:
            src.execute(*statement) if isinstance(statement, tuple) else src.execute(statement)
        src.commit()
        src.close()
        return path

    def jsonl(self, name, *lines):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
        return path

    def json(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")
        return path


class CleanedUpHistory(Case):
    def test_dsbot_calls_that_are_gone_stay(self):
        schema = "CREATE TABLE calls(key, session, time, provider, model, kind, input, cache_read, cache_write, output)"
        row = "INSERT INTO calls VALUES ('%s', 's', 1796000000000, 'deepseek', 'm', 'turn', %d, 0, 0, 0)"
        path = self.database("usage.sqlite", schema, row % ("gone", 10), row % ("fixed", 5), row % ("void", 3))
        dsbot.ingest(self.conn, db_path=path)
        self.assertEqual(self.tokens(), 18)

        # cleaned up, corrected by the tool, and still there but saying it counted nothing
        self.database("usage.sqlite", schema, row % ("fixed", 7), row % ("void", 0))
        dsbot.ingest(self.conn, db_path=path)
        self.assertEqual(self.tokens(), 17)  # 10 kept + 7

        path.write_bytes(b"not a database")
        self.assertTrue(dsbot.ingest(self.conn, db_path=path).get("error"))
        self.assertEqual(self.tokens(), 17)

    def test_goose_sessions_that_are_gone_stay(self):
        schema = "CREATE TABLE sessions(id, working_dir, updated_at, accumulated_input_tokens)"
        row = "INSERT INTO sessions VALUES ('%s', '%s', 1796000000000, %d)"
        path = self.database("goose.db", schema, row % ("gone", "", 10), row % ("low", "", 5),
                             row % ("void", "", 3), row % ("temp", "", 4))
        sqlite_agents.ingest_goose(self.conn, db_path=path)
        self.assertEqual(self.tokens(), 22)
        # cleaned up, a corrected total, one that now says nothing, one that turns out to be a test run
        self.database("goose.db", schema, row % ("low", "", 2), row % ("void", "", 0),
                      row % ("temp", "/tmp/dsb-x", 4))
        sqlite_agents.ingest_goose(self.conn, db_path=path)
        self.assertEqual(self.tokens(), 12)  # 10 kept + 2

    def test_hermes_keeps_what_a_missing_profile_spent(self):
        schema = "CREATE TABLE sessions(id, started_at, input_tokens)"
        row = "INSERT INTO sessions VALUES ('%s', 1796000000000, %d)"
        main = self.database("h/state.db", schema, row % ("a", 10))
        work = self.database("h/profiles/work/state.db", schema, row % ("a", 6), row % ("b", 1))
        sqlite_agents.ingest_hermes(self.conn, db_paths=[main, work])
        self.assertEqual(self.tokens(), 17)
        work.unlink()
        self.database("h/state.db", schema, row % ("c", 2))  # "a" cleaned up, "c" new
        sqlite_agents.ingest_hermes(self.conn, db_paths=[main, work])
        self.assertEqual(self.tokens(), 19)  # 17 kept + 2
        main.write_bytes(b"not a database")
        self.assertTrue(sqlite_agents.ingest_hermes(self.conn, db_paths=[main]).get("error"))
        self.assertEqual(self.tokens(), 19)


class Devin(Case):
    SCHEMA = (
        "CREATE TABLE sessions(id, title, model, working_directory, last_activity_at)",
        "CREATE TABLE message_nodes(row_id INTEGER PRIMARY KEY, session_id, created_at, chat_message)",
    )

    def write(self, activity, *calls):
        """Calls as (row, request, input tokens), all of one session last active at `activity`."""
        said = [("INSERT INTO message_nodes VALUES (?, 's', 1796000000, ?)", (row, json.dumps(
            {"role": "assistant", "metadata": {"request_id": req, "metrics": {"input_tokens": n}}})))
            for row, req, n in calls]
        session = "INSERT INTO sessions VALUES ('s', '', 'swe-2', '', %d)" % activity
        return self.database("devin.db", *self.SCHEMA, session, *said)

    def test_a_row_that_changed_below_the_cursor_is_read_again(self):
        path = self.write(100, (1, "a", 10), (2, "b", 8))
        devin.ingest(self.conn, db_path=path)
        self.assertEqual(self.tokens(), 18)
        self.write(200, (1, "a", 20), (2, "b", 8))
        devin.ingest(self.conn, db_path=path)
        self.assertEqual(self.tokens(), 28)
        self.write(300, (1, "a", 20), (2, "b", 8), (3, "a", 0))  # a second copy without numbers takes nothing back
        devin.ingest(self.conn, db_path=path)
        self.assertEqual(self.tokens(), 28)

    def test_a_late_correction_in_a_session_that_is_not_the_newest(self):
        said = lambda n, i: json.dumps({"role": "assistant", "metadata": {"request_id": i, "metrics": {"input_tokens": n}}})

        def write(active, first):
            return self.database(
                "devin.db", *self.SCHEMA,
                "INSERT INTO sessions VALUES ('old', '', 'swe-2', '', %d), ('new', '', 'swe-2', '', 200)" % active,
                ("INSERT INTO message_nodes VALUES (1, 'old', 1796000000, ?), (2, 'new', 1796000000, ?)",
                 (said(first, "a"), said(8, "b"))))

        devin.ingest(self.conn, db_path=write(100, 10))
        self.assertEqual(self.tokens(), 18)
        devin.ingest(self.conn, db_path=write(150, 20))  # still before the newest activity of the database
        self.assertEqual(self.tokens(), 28)

    def test_rows_that_are_gone_stay(self):
        path = self.write(100, (1, "a", 10), (2, "b", 8))
        devin.ingest(self.conn, db_path=path)
        self.write(200, (1, "c", 5))  # cleaned up, or another database: the highest row is lower than before
        devin.ingest(self.conn, db_path=path)
        self.assertEqual(self.tokens(), 23)  # 10 + 8 kept, 5 new


def oc_call(n, **tokens):
    said = {"role": "assistant", "modelID": "m", "providerID": "p", "time": {"created": 1796000000000}}
    return dict(said, tokens=dict({"input": n}, **tokens))


class OpenCode(Case):
    SCHEMA = (
        "CREATE TABLE session_v2(id, title, directory, model, tokens_input, tokens_output, tokens_reasoning, "
        "tokens_cache_read, tokens_cache_write, time_created, time_updated)",
        "CREATE TABLE session_message(id TEXT PRIMARY KEY, session_id, type, time_created, time_updated, data)",
    )

    def write(self, sessions, calls, name="opencode.db"):
        """sessions: (id, directory, input total). calls: (id, session, updated, data)."""
        rows = [("INSERT INTO session_v2 VALUES (?, '', ?, '{}', ?, 0, 0, 0, 0, 1796000000000, 1)", s)
                for s in sessions]
        rows += [("INSERT INTO session_message VALUES (?, ?, 'assistant', 1796000000000, ?, ?)",
                  (i, s, u, json.dumps(data))) for i, s, u, data in calls]
        return self.database(name, *self.SCHEMA, *rows)

    def read(self, sessions, calls):
        opencode.ingest(self.conn, db_path=self.write(sessions, calls))

    def rows(self):
        return dict(self.conn.execute("SELECT id, input+cache_read+cache_write+output FROM events WHERE calls>0"))

    def test_messages_that_are_gone_stay_and_the_total_adds_only_the_rest(self):
        self.read([("s", "", 30)], [("a", "s", 200, oc_call(10))])
        self.assertEqual(self.rows(), {"opencode:msg:a": 10, "opencode:s": 20})  # 30 in all, 10 of them known
        self.read([("s", "", 37)], [("a", "s", 200, oc_call(10)), ("b", "s", 300, oc_call(5))])
        self.assertEqual(self.rows(), {"opencode:msg:a": 10, "opencode:msg:b": 5, "opencode:s": 22})
        self.read([("s", "", 37)], [])  # cleaned up
        self.assertEqual(self.tokens(), 37)
        self.read([], [])  # the whole session too
        self.assertEqual(self.tokens(), 37)

    def test_a_late_row_behind_the_cursor(self):
        self.read([("s", "", 0)], [("a", "s", 200, oc_call(10))])
        sc = sqlite3.connect(str(self.root / "opencode.db"))
        sc.execute("INSERT INTO session_message VALUES ('old', 's', 'assistant', 1, 100, ?)",
                   (json.dumps(oc_call(5)),))
        sc.commit()
        sc.close()
        opencode.ingest(self.conn, db_path=self.root / "opencode.db")
        self.assertEqual(self.tokens(), 15)

    def test_a_test_run_stays_out_of_the_totals_too(self):
        self.read([("s", "/tmp/dsb-x", 30)], [])
        self.assertEqual(self.tokens(), 0)

    def test_database_and_json_files_count_the_same(self):
        call = dict(oc_call(10, output=3, total=13, cache={"read": 6}), cost=0.08)
        self.json("storage/message/s/a.json", dict(call, id="a", sessionID="s"))
        opencode.ingest(self.conn, storage_dir=self.root / "storage")
        row = "SELECT input, cache_read, output, reported_cost FROM events WHERE calls>0"
        self.assertEqual([tuple(r) for r in self.conn.execute(row)], [(4, 6, 3, 0.08)])
        # OpenCode moves into its database, whose session total counts the input as the message wrote it
        opencode.ingest(self.conn, db_path=self.write([("s", "", 10)], [("a", "s", 1, call)]))
        self.assertEqual(self.rows()["opencode:msg:a"], 13)
        self.assertEqual([tuple(r) for r in self.conn.execute(row)], [(4, 6, 3, 0.08)])
        opencode.ingest(self.conn, storage_dir=self.root / "storage")
        self.assertEqual(self.tokens(), 13)


class TotalsAndSingleCalls(Case):
    def copilot_log(self, *events):
        self.jsonl("copilot/session-state/s/events.jsonl", *events)
        copilot.ingest(self.conn, roots=[self.root / "copilot"])

    def test_copilot_counts_what_the_run_total_holds_beyond_its_calls(self):
        def call(i, model, n):
            return {"type": "assistant.usage", "id": i, "timestamp": "2026-12-01T13:00:00Z",
                    "data": {"model": model, "usage": {"inputTokens": n}}}

        def total(i, model, n):
            return {"type": "session.shutdown", "id": i, "timestamp": "2026-12-01T14:00:00Z",
                    "data": {"modelMetrics": {model: {"usage": {"inputTokens": n}}}}}

        first = [call("1", "gpt-6.3-astra", 10), total("x", "gpt-6.3-astra", 25)]
        self.copilot_log(*first)
        self.assertEqual(self.tokens(), 25)  # not 10, and not 35
        # the run goes on: its total then is 25 + 4 + 2 not noted singly = 31
        self.copilot_log(*first, call("2", "gpt-6.3-astra", 4), total("y", "gpt-6.3-astra", 31))
        self.assertEqual(self.tokens(), 31)
        # a resume starts the totals again; a total that names the model differently adds only the difference
        self.copilot_log(*first, call("2", "gpt-6.3-astra", 4), total("y", "gpt-6.3-astra", 31),
                         {"type": "session.resume", "data": {}},
                         call("3", "a-model", 5), total("z", "another-name", 8))
        self.assertEqual(self.tokens(), 39)  # 31 + 8

    def test_droid_counts_the_calls_and_the_rest_of_the_total(self):
        def call(i, n):
            return {"type": "message", "id": i, "timestamp": "2026-12-01T13:00:00Z",
                    "message": {"role": "assistant", "usage": {"inputTokens": n}}}

        def read(total, *calls):
            self.jsonl("droid/sessions/s.jsonl", *calls)
            self.json("droid/sessions/s.settings.json", {"tokenUsage": {"inputTokens": total}})
            droid.ingest(self.conn, roots=[self.root / "droid"])

        read(20, call("a", 5))
        self.assertEqual(self.tokens(), 20)  # 5 singly, 15 more in the total
        read(30, call("a", 5), call("b", 7))
        self.assertEqual(self.tokens(), 30)  # 12 singly, 18 more
        read(12, call("a", 5), call("b", 7))
        self.assertEqual(self.tokens(), 12)  # nothing more, and not 24

    def session(self, tool, total, *calls, label="laptop"):
        """One machine's copy of a droid or vibe session: its running total (None: not written) and its single calls."""
        root = self.root / label / tool
        if tool == "droid":
            usage = {} if total is None else {"tokenUsage": {"inputTokens": total}}
            self.json("%s/droid/sessions/s.settings.json" % label, usage)
            self.jsonl("%s/droid/sessions/s.jsonl" % label, *(
                {"type": "message", "timestamp": "2026-12-01T13:00:00Z",
                 "message": {"role": "assistant", "usage": {"inputTokens": n}}} for n in calls))
            droid.ingest(self.conn, roots=[root])
        else:
            stats = {} if total is None else {"session_prompt_tokens": total}
            self.json("%s/vibe/logs/session/s/meta.json" % label, {"session_id": "s", "stats": stats})
            self.jsonl("%s/vibe/logs/session/s/messages.jsonl" % label, *(
                {"role": "assistant", "timestamp": "2026-12-01T13:00:00Z", "usage": {"prompt_tokens": n}}
                for n in calls))
            vibe.ingest(self.conn, roots=[root])
        sql = "SELECT id, input+output FROM events WHERE calls>0 AND source=?"
        return dict(tuple(r) for r in self.conn.execute(sql, (tool,)))

    def forget(self):
        """Another machine: another database."""
        self.conn.close()
        (self.root / "tally.db").unlink()
        db.init_db(self.root / "tally.db")
        self.conn = db.open_db(self.root / "tally.db")
        db.keep_rows(self.conn)

    def test_droid_and_vibe_send_one_id_where_calls_are_missing_from_the_total(self):
        for tool in ("droid", "vibe"):
            self.forget()
            hub = self.session(tool, 20)  # one machine has the total only
            self.forget()
            for key, n in self.session(tool, 20, 5, label="desktop").items():  # another one a part of the calls
                hub[key] = max(n, hub.get(key, 0))  # the hub: one copy of an id
            self.assertEqual(sum(hub.values()), 20, tool)

    def days(self, tool, total, *calls, cost=None):
        """A session with calls as (day of December, model, input tokens); returns what is then counted."""
        said = lambda day: "2026-12-%02dT13:00:00Z" % day
        if tool == "droid":
            self.json("d/droid/sessions/s.settings.json", {"tokenUsage": {"inputTokens": total}} if total else {})
            self.jsonl("d/droid/sessions/s.jsonl", *(
                {"type": "message", "id": "m%d" % i, "timestamp": said(day),
                 "message": {"role": "assistant", "model": model, "usage": {"inputTokens": n}}}
                for i, (day, model, n) in enumerate(calls)))
            droid.ingest(self.conn, roots=[self.root / "d/droid"])
        else:
            stats = {"session_prompt_tokens": total} if total else {}
            if cost:
                stats["session_cost"] = cost
            self.json("d/vibe/logs/session/s/meta.json", {"session_id": "s", "stats": stats})
            self.jsonl("d/vibe/logs/session/s/messages.jsonl", *(
                {"role": "assistant", "timestamp": said(day), "model": model, "usage": {"prompt_tokens": n}}
                for day, model, n in calls))
            vibe.ingest(self.conn, roots=[self.root / "d/vibe"])
        sql = ("SELECT CAST(strftime('%d', time/1000, 'unixepoch') AS INT), model, input, kind FROM events "
               "WHERE calls>0 AND source=? ORDER BY 1, 3")
        return [tuple(r) for r in self.conn.execute(sql, (tool,))]

    THREE = ((1, "m-a", 5), (2, "m-b", 7), (3, "m-a", 8))
    BY_CALL = [(1, "m-a", 5, "turn"), (2, "m-b", 7, "turn"), (3, "m-a", 8, "turn")]

    def cost(self):
        return self.conn.execute("SELECT SUM(reported_cost) FROM events WHERE calls>0").fetchone()[0]

    def test_droid_and_vibe_calls_that_make_up_the_total_keep_their_day_and_model(self):
        for tool in ("droid", "vibe"):
            self.forget()
            self.assertEqual(self.days(tool, 20, *self.THREE, cost=0.7), self.BY_CALL, tool)
            if tool == "vibe":
                self.assertEqual(self.cost(), 0.7)  # the session's price, once and undivided

    def test_droid_and_vibe_go_over_to_calls_when_they_are_all_there_and_back(self):
        for tool in ("droid", "vibe"):
            self.forget()
            for calls in ((), self.THREE[:1], self.THREE[:2]):  # details missing: the total, in one row
                got = self.days(tool, 20, *calls, cost=0.7)
                self.assertEqual([(n, kind) for _, _, n, kind in got], [(20, "session")], tool)
            self.assertEqual(self.days(tool, 20, *self.THREE, cost=0.7), self.BY_CALL, tool)  # now complete
            got = self.days(tool, 20, *self.THREE[1:], cost=0.7)  # cut again: still 20
            self.assertEqual([(n, kind) for _, _, n, kind in got], [(20, "session")], tool)
            if tool == "vibe":
                self.assertEqual(self.cost(), 0.7)
            self.assertEqual(self.days(tool, None, *self.THREE), self.BY_CALL, tool)  # the total is gone
            if tool == "vibe":
                self.assertEqual(self.cost(), 0.7)  # its price is not

    def test_droid_and_vibe_rows_of_an_older_tally_turn_into_the_new_ones(self):
        ms = lambda day: 1796130000000 + (day - 1) * 86400000  # 13:00 on the day, UTC
        for tool in ("droid", "vibe"):
            # up to 2.4.2: the calls (vibe: by row), or the total as one row
            ids = ["droid:s:m%d" % i for i in range(3)] if tool == "droid" else ["vibe:s:%d" % i for i in range(3)]
            turns = [(key, ms(day), n, "turn") for key, (day, _, n) in zip(ids, self.THREE)]
            total = [("%s:s:session" % tool, ms(1), 20, "session")]
            for old, stated, expected in ((turns, 20, self.BY_CALL), (total, 20, self.BY_CALL),
                                          (turns, 26, [(None, None, 26, "session")]),
                                          (turns, None, self.BY_CALL)):
                self.forget()
                db.insert_events(self.conn, [db.make_event(
                    key, tool, "s", "Old", "p", "m", kind, when, n, 0, 0, 0) for key, when, n, kind in old])
                got = self.days(tool, stated, *self.THREE)
                if stated == 26:  # some calls are missing: one row with the total, the old ones taken back
                    got = [(None, None, n, kind) for _, _, n, kind in got]
                self.assertEqual(got, expected, (tool, old is turns, stated))

    def test_droid_and_vibe_keep_what_a_source_no_longer_says(self):
        for tool in ("droid", "vibe"):
            self.forget()
            self.session(tool, 20, 5)
            self.assertEqual(sum(self.session(tool, None, 5).values()), 20, tool)  # the total is gone
            self.assertEqual(sum(self.session(tool, None, 5, 30).values()), 35, tool)  # calls past it raise it
            self.forget()
            self.session(tool, None, 5, 15)
            self.assertEqual(sum(self.session(tool, None, 15).values()), 20, tool)  # cut: not 15, not 30
            self.assertEqual(sum(self.session(tool, None, 15, 7).values()), 27, tool)
            self.forget()
            self.session(tool, None, 10)
            self.assertEqual(sum(self.session(tool, None, 20).values()), 20, tool)  # the source corrects it

    def test_vibe_calls_counted_by_row_are_not_counted_twice(self):
        ms = 1796130000000
        db.insert_events(self.conn, [db.make_event(  # as up to 2.4.2
            "vibe:s:%d" % i, "vibe", "s", "Mistral Vibe", "mistral", "devstral", "turn", ms, n, 0, 0, 0)
            for i, n in enumerate((5, 15))])
        self.assertEqual(sum(self.session("vibe", None, 5, 15).values()), 20)

    def test_vibe_counts_the_calls_and_the_rest_of_the_total(self):
        def read(total, *calls):
            self.json("vibe/logs/session/s/meta.json", {"session_id": "s", "stats": {
                "session_prompt_tokens": total, "session_cost": 1.0}})
            self.jsonl("vibe/logs/session/s/messages.jsonl",
                       *({"role": "assistant", "timestamp": "2026-12-01T13:00:00Z",
                          "usage": {"prompt_tokens": p, "cached_tokens": c}} for p, c in calls))
            vibe.ingest(self.conn, roots=[self.root / "vibe"])

        read(30)
        self.assertEqual(self.tokens(), 30)
        read(30, (10, 3))
        self.assertEqual(self.tokens(), 30)  # 7 + 3 cached singly, 20 more: the total does not set the 3 apart
        cost = "SELECT SUM(reported_cost) FROM events WHERE calls>0"
        self.assertEqual(self.conn.execute(cost).fetchone()[0], 1.0)  # the session's price, once
        read(9, (10, 3))
        self.assertEqual(self.tokens(), 10)


class RewrittenLog(Case):
    def test_the_same_size_and_last_line_with_a_newer_time_is_read_again(self):
        path = self.jsonl("log.jsonl", {"n": 10}, {"end": 0})
        os.utime(path, ns=(10**18, 10**18))
        first = LineScan(path, {"offset": 0})
        self.assertEqual(len(list(first)), 2)
        self.assertFalse(LineScan(path, first.mark).changed)

        self.jsonl("log.jsonl", {"n": 20}, {"end": 0})
        os.utime(path, ns=(2 * 10**18, 2 * 10**18))
        again = LineScan(path, first.mark)
        self.assertTrue(again.reset)
        self.assertEqual(len(list(again)), 2)

        self.jsonl("log.jsonl", {"n": 20}, {"end": 0}, {"n": 30})  # appended: only the new line is read
        os.utime(path, ns=(3 * 10**18, 3 * 10**18))
        more = LineScan(path, again.mark)
        self.assertEqual((more.reset, len(list(more))), (False, 1))


    def test_a_file_that_grew_and_changed_at_the_front_is_read_again(self):
        path = self.jsonl("log.jsonl", {"n": 10}, {"end": 0})
        os.utime(path, ns=(10**18, 10**18))
        first = LineScan(path, {"offset": 0})
        list(first)
        self.jsonl("log.jsonl", {"n": 20}, {"end": 0}, {"n": 3})  # the last line read still stands where it was
        os.utime(path, ns=(2 * 10**18, 2 * 10**18))
        again = LineScan(path, first.mark)
        self.assertEqual((again.reset, [json.loads(x).get("n") for x in again]), (True, [20, None, 3]))

        old = {k: v for k, v in first.mark.items() if k != "head"}  # as saved before: no reason to read all again
        self.jsonl("log.jsonl", {"n": 10}, {"end": 0}, {"n": 3})
        os.utime(path, ns=(3 * 10**18, 3 * 10**18))
        more = LineScan(path, old)
        self.assertEqual((more.reset, len(list(more))), (False, 1))
        self.assertEqual(more.mark["head"][0], more.mark["offset"])  # and from now on the front is checked too


def pi_call(entry, n):
    return {"type": "message", "id": entry, "timestamp": "2026-12-01T13:00:00Z",
            "message": {"role": "assistant", "responseId": "r-" + entry, "usage": {"input": n}}}


class SeveralFiles(Case):
    def claw(self, name, session, *calls):
        self.jsonl("claw/agents/x/sessions/%s.jsonl" % name, {"type": "session", "id": session}, *calls)

    def read_claw(self):
        openclaw.ingest(self.conn, roots=[self.root / "claw"])

    def test_openclaw_counts_every_file_of_a_session_and_a_copied_call_once(self):
        self.claw("1", "s", pi_call("one", 10))
        self.claw("2", "s", pi_call("two", 3))
        self.read_claw()
        self.assertEqual(self.tokens(), 13)
        self.claw("3", "fork", pi_call("one", 10), pi_call("three", 5))  # a forked session starts with a copy
        self.read_claw()
        self.assertEqual(self.tokens(), 18)
        self.claw("1", "s")  # rewritten without the entry: it was still spent
        self.read_claw()
        self.assertEqual(self.tokens(), 18)

    def test_openclaw_takes_back_a_copy_an_older_tally_counted(self):
        self.claw("1", "s", pi_call("one", 10))
        self.claw("2", "fork", pi_call("one", 10))
        self.read_claw()
        ms = self.conn.execute("SELECT time FROM events").fetchone()[0]
        db.insert_events(self.conn, [db.make_event(
            "openclaw:fork:one", "openclaw", "fork", "OpenClaw", "openclaw", "unknown", "turn", ms, 10, 0, 0, 0)])
        self.conn.execute("DELETE FROM meta")
        self.read_claw()
        self.assertEqual(self.tokens(), 10)

    def test_pi_and_omp_count_a_forked_call_once(self):
        for source, read in (("pi", pi.ingest), ("omp", pi.ingest_omp)):
            self.jsonl(source + "/1.jsonl", {"type": "session", "id": "s"}, pi_call("one", 10))
            self.jsonl(source + "/2.jsonl", {"type": "session", "id": "fork"}, pi_call("one", 10), pi_call("two", 3))
            read(self.conn, self.root / source)
        self.assertEqual(self.tokens(), 26)  # 10 + 3, in each of the two tools
        ms = self.conn.execute("SELECT time FROM events").fetchone()[0]
        db.insert_events(self.conn, [db.make_event(  # as an older Tally counted the call and its copy
            "pi:%s:one" % s, "pi", s, "Pi", "pi", "unknown", "turn", ms, 10, 0, 0, 0) for s in ("s", "fork")])
        self.conn.execute("DELETE FROM meta")
        pi.ingest(self.conn, self.root / "pi")
        self.assertEqual(self.tokens(), 26)

    def forked(self, tool, label, *files):
        """One machine's sessions, as (session, calls...) in the order they are read, and what it then counts."""
        root = self.root / tool / label
        read = {"pi": pi.ingest, "omp": pi.ingest_omp, "step": pi.ingest_step, "openclaw": openclaw.ingest}[tool]
        for n, (session, *calls) in enumerate(files):
            name = "agents/x/sessions/%d.jsonl" % n if tool == "openclaw" else "%d.jsonl" % n
            self.jsonl("%s/%s/%s" % (tool, label, name), {"type": "session", "id": session}, *calls)
        read(self.conn, [root] if tool == "openclaw" else root)
        sql = "SELECT id, input FROM events WHERE calls>0 AND source=? ORDER BY id"
        return [tuple(r) for r in self.conn.execute(sql, ("step_code" if tool == "step" else tool,))]

    def test_a_forked_call_has_one_id_whichever_copy_is_read_first(self):
        call = pi_call("one", 10)
        for tool in ("pi", "omp", "openclaw"):
            here = self.forked(tool, "laptop", ("s", call), ("child", call))
            self.conn.execute("DELETE FROM meta")
            self.conn.execute("DROP TRIGGER keep_rows")
            self.conn.execute("DELETE FROM events")  # another machine, another database
            db.keep_rows(self.conn)
            there = self.forked(tool, "desktop", ("child", call), ("s", call))
            self.assertEqual(here, there)  # the hub adds by id, so this is what keeps it at 10
            self.assertEqual([n for _, n in here], [10])

    def test_a_log_rewritten_shorter_takes_nothing_back(self):
        def said(n, ms, named=True):
            call = {"type": "message", "timestamp": "2026-12-01T13:00:%02dZ" % ms,
                    "message": {"role": "assistant", "usage": {"input": n}}}
            return dict(call, id="e%d" % n) if named else call

        for tool in ("pi", "omp", "step", "openclaw"):
            for named in (True, False):
                self.forget_all()
                label = "n%d" % named
                first, second = said(7, 1, named), said(5, 2, named)
                renamed = (said(7, 1), said(5, 2))  # the log gives its entries ids now, as Pi's own migration does
                for calls, total in (((first,), 7), ((first,), 7), ((first, second), 12), (renamed, 12),
                                     (renamed[1:], 12), ((), 12)):
                    got = self.forked(tool, label, ("s", *calls))
                    self.assertEqual(sum(n for _, n in got), total, (tool, named, len(calls)))

    def forget_all(self):
        self.conn.execute("DROP TRIGGER keep_rows")
        self.conn.execute("DELETE FROM events")
        self.conn.execute("DELETE FROM meta")
        db.keep_rows(self.conn)

    def test_a_copy_keeps_its_call_when_the_original_shrinks(self):
        call = pi_call("one", 10)
        for tool in ("pi", "omp", "openclaw"):
            self.forked(tool, "laptop", ("s", call), ("child", call))
            self.assertEqual([n for _, n in self.forked(tool, "laptop", ("s",))], [10])

    def amp_thread(self, name, **parts):
        self.json("amp/threads/%s.json" % name, dict({"id": "T", "created": 1796000000000}, **parts))
        amp.ingest(self.conn, roots=[self.root / "amp/threads"])

    def test_amp_counts_every_file_of_a_thread(self):
        def said(i, n):
            return {"id": i, "role": "assistant", "usage": {"inputTokens": n}}

        self.amp_thread("1", messages=[said("a", 9)], usageLedger={"events": [{"id": "e"}]})
        self.assertEqual(self.tokens(), 9)  # a ledger without a usable entry is no ledger
        self.amp_thread("2", messages=[said("b", 4)])
        self.assertEqual(self.tokens(), 13)
        ledger = {"events": [{"id": "1", "inputTokens": 9}, {"id": "2", "inputTokens": 4}]}
        self.amp_thread("1", messages=[said("a", 9)], usageLedger=ledger)
        self.assertEqual(self.tokens(), 13)  # the ledger tells of the same calls as the messages
        self.amp_thread("2", messages=[said("b", 4), said("c", 1)])
        self.assertEqual(self.tokens(), 14)  # "c" is in no ledger
        self.amp_thread("1", usageLedger={"events": [{"id": "2", "inputTokens": 4}]})
        self.assertEqual(self.tokens(), 14)  # an entry that is gone was still spent

    def test_amp_replaces_a_message_only_with_the_ledger_entry_for_it(self):
        def said(i, n):
            return {"id": i, "role": "assistant", "usage": {"inputTokens": n}}

        def entry(i, n):
            return {"id": "e-" + i, "toMessageId": i, "inputTokens": n}

        messages = [said("a", 9), said("b", 4)]
        self.amp_thread("1", messages=messages)
        self.amp_thread("1", messages=messages, usageLedger={"events": [entry("a", 9)]})
        self.assertEqual(self.tokens(), 13)  # the ledger does not have "b" yet
        self.amp_thread("1", messages=messages, usageLedger={"events": [entry("a", 9), entry("b", 4)]})
        self.assertEqual(self.tokens(), 13)
        self.amp_thread("1", messages=messages + [said("c", 7)])  # the ledger is gone, a call is new
        self.assertEqual(self.tokens(), 20)
        self.amp_thread("2", usageLedger={"events": [entry("c", 7)]})  # its entry turns up in another file
        self.assertEqual(self.tokens(), 20)


class NarrowGates(Case):
    def test_antigravity_counts_a_step_that_only_read_the_cache(self):
        path = self.jsonl("t.jsonl", {"source": "MODEL", "step_index": 1, "input_tokens": 5, "cache_read_tokens": 12,
                                      "output_tokens": 3},
                          {"type": "CHECKPOINT", "step_index": 2, "cache_read_tokens": 7})
        db.insert_events(self.conn, antigravity.parse_antigravity(path, "c"))
        self.assertEqual(self.tokens(), 27)


if __name__ == "__main__":
    unittest.main()
