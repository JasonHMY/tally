"""A bad record costs itself and no other. Goose and Hermes state cache and reasoning inside input and output. OpenClaw
keeps counting what a reset or deleted session left."""

import contextlib
import io
import json
import unittest
from unittest import mock

from tally import db, ingest
from tally.ingest import (amp, claude, codex, cursor_cache, devin, droid, dsbot, openclaw, sqlite_agents, utils,
                          vibe)
from tests.test_counting import SID, T0, answer, codex_line, codex_record
from tests.test_reader_history import Case, Devin

WHEN = "2026-12-01T01:00:03Z"
# A string, below zero, not whole, more than any call.
BAD = ("n/a", -1, 1.5, 10**13)


class Readers(Case):
    def rows(self, fields="input, cache_read, cache_write, output"):
        return [tuple(r) for r in self.conn.execute("SELECT %s FROM events WHERE calls>0 ORDER BY time, id" % fields)]

    def skipped(self):
        return dict(self.conn.execute("SELECT substr(k, 13), CAST(v AS INTEGER) FROM meta WHERE k GLOB 'bad_records:*'"))

    def rounds(self, name, reader, times=2):
        """Through `ensure_fresh`, as the collector runs: what failed in each round."""
        self.conn.commit()
        with mock.patch.object(ingest, "INGESTORS", ((name, reader),)), mock.patch.object(ingest, "sweep_copies"), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return [ingest.ensure_fresh(force=True, db_path=self.root / "tally.db") for _ in range(times)]


class BadRecords(Readers):
    def rollout(self, body):
        path = self.root / "c/sessions" / ("rollout-2026-12-01T01-00-00-%s.jsonl" % SID)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return lambda conn: codex.ingest(conn, self.root / "c")

    def test_codex(self):
        odd = '{"type":"event_msg","payload":"token_count"}\n["token_count"]\n'
        run = self.rollout(odd + codex_record(1, "a", 10) + codex_line(2, 10) + codex_record(3, "b", "n/a")
                           + codex_line(4, -5) + codex_record(5, "c", 20) + codex_line(6, 30, 20))
        self.assertEqual((self.rounds("codex", run), self.tokens()), ([[], []], 30))
        self.assertEqual(self.skipped(), {"codex": 2})

    def test_codex_bad_record_does_not_move_the_running_total(self):
        # Without `last_token_usage` a call is what the total grew by: a bad line must leave the total where it was.
        def total(n, tokens):
            return json.dumps({"timestamp": WHEN, "ordinal": n, "type": "event_msg", "payload": {
                "type": "token_count", "info": {"total_token_usage": {"input_tokens": tokens}}}}) + "\n"
        self.rollout(total(1, 10) + total(2, "n/a") + total(3, 30))(self.conn)
        self.assertEqual(self.tokens(), 30)

    def test_claude(self):
        self.jsonl("claude/p/s.jsonl", answer("a", "s", 1, 9, 1), answer("bad", "s", 2, "n/a", 1),
                   dict(answer("odd", "s", 3, 9, 1), message="text"), answer("b", "s", 4, 19, 1))
        with (self.root / "claude/p/s.jsonl").open("a") as f:
            f.write('["usage"]\n')
        run = lambda conn: claude.ingest(conn, self.root / "claude")
        self.assertEqual((self.rounds("claude", run), self.tokens()), ([[], []], 30))
        self.assertEqual(self.skipped(), {"claude": 1})  # the line with no message at all has no "usage" to read

    def test_claude_bad_snapshot_hides_no_good_one(self):
        no_time = dict(answer("b", "s", 4, 9, 1), timestamp=10**20)
        self.jsonl("claude/p/s.jsonl", answer("a", "s", 1, 9, 1), answer("a", "s", 2, -1, 1),
                   answer("b", "s", 3, 9, 1), no_time)
        claude.ingest(self.conn, self.root / "claude")
        self.assertEqual(self.tokens(), 20)
        self.assertEqual(self.skipped(), {"claude": 2})

    def test_claude_bad_extra_run_leaves_the_answer(self):
        runs = [{"type": "advisor_message", "model": "claude-opus-5-6", "input_tokens": "n/a"}]
        self.jsonl("claude/p/s.jsonl", answer("a", "s", 1, 9, 1, {"iterations": runs}))
        claude.ingest(self.conn, self.root / "claude")
        self.assertEqual((self.tokens(), self.skipped()), (10, {"claude": 1}))

    def test_cursor(self):
        records = [[T0, 0, 1, bad, 0, 0, 1, 0, "bad%d" % i] for i, bad in enumerate(BAD)]
        records += [["soon", 0, 1, 9, 0, 0, 1, 0, "late"], [T0, 0, 1, 9, 0, 0, 1, "free", "good"]]
        path = self.json("cache.json", {"strings": ["grok-bot-cua", "s"], "accounts": {"x": {"records": records}}})
        run = lambda conn: cursor_cache.ingest(conn, path)
        self.assertEqual((self.rounds("cursor", run), self.tokens()), ([[], []], 10))
        self.assertEqual(self.skipped(), {"cursor": 5})

    def eight(self, bad):
        """One bad and one good record (input 10) for each of the readers of whole files and databases."""
        self.json("a/threads/a.json", {"id": "t", "created": T0, "usageLedger": {"events": [
            {"id": "a", "inputTokens": bad}, {"id": "b", "inputTokens": 10}]}})

        def message(i, usage):
            return {"type": "message", "id": str(i), "timestamp": WHEN, "message": {"role": "assistant", "usage": usage}}
        self.jsonl("d/sessions/s.jsonl", message(0, {"inputTokens": bad}), message(1, {"inputTokens": 10}))
        self.jsonl("o/agents/x/sessions/s.jsonl", message(0, {"input": bad}), message(1, {"input": 10}))
        self.json("v/logs/session/s/meta.json", {"session_id": "s", "start_time": WHEN})
        self.jsonl("v/logs/session/s/messages.jsonl", *[{"timestamp": WHEN, "usage": {"prompt_tokens": n}}
                                                        for n in (bad, 10)])
        def two(name, schema, row):
            return self.database(name, schema, (row, ("a", bad)), (row, ("b", 10)))
        h = two("h.db", "CREATE TABLE sessions(id, started_at, input_tokens)", "INSERT INTO sessions VALUES (?, 1796000000, ?)")
        g = two("g.db", "CREATE TABLE sessions(id, updated_at, accumulated_input_tokens)",
                "INSERT INTO sessions VALUES (?, 1796000000, ?)")
        ds = two("ds.db", "CREATE TABLE calls(key, session, time, provider, model, kind, input, cache_read, cache_write, output)",
                 "INSERT INTO calls VALUES (?, 's', 1796000000000, 'p', 'm', 'turn', ?, 0, 0, 0)")
        dv = self.database("devin.db", *Devin.SCHEMA, "INSERT INTO sessions VALUES ('s', '', 'swe-2', '', 100)", *[
            ("INSERT INTO message_nodes VALUES (?, 's', 1796000000, ?)", (i, json.dumps(
                {"role": "assistant", "metadata": {"request_id": str(i), "metrics": {"input_tokens": n}}})))
            for i, n in enumerate((bad, 10), start=1)])
        return {"amp": lambda c: amp.ingest(c, [self.root / "a/threads"]),
                "droid": lambda c: droid.ingest(c, [self.root / "d"]),
                "openclaw": lambda c: openclaw.ingest(c, [self.root / "o"]),
                "vibe": lambda c: vibe.ingest(c, [self.root / "v"]),
                "hermes": lambda c: sqlite_agents.ingest_hermes(c, [h]),
                "goose": lambda c: sqlite_agents.ingest_goose(c, g),
                "dsbot": lambda c: dsbot.ingest(c, ds),
                "devin": lambda c: devin.ingest(c, dv)}

    def test_the_other_eight(self):
        for bad in BAD:
            with self.subTest(bad=bad):
                self.tearDown()
                self.setUp()
                readers = self.eight(bad)
                for name, reader in readers.items():
                    self.assertEqual(self.rounds(name, reader, 1), [[]], name)
                self.assertEqual(self.tokens(), 80)
                self.assertEqual(self.skipped(), dict.fromkeys(readers, 1))

    def test_a_row_that_turns_bad_keeps_what_was_counted(self):
        schema = "CREATE TABLE sessions(id, updated_at, accumulated_input_tokens)"
        row = "INSERT INTO sessions VALUES ('a', 1796000000, %s)"
        path = self.database("g.db", schema, row % 10)
        sqlite_agents.ingest_goose(self.conn, path)
        self.database("g.db", schema, row % "'n/a'", "CREATE TABLE more(x)")
        sqlite_agents.ingest_goose(self.conn, path)
        self.assertEqual((self.tokens(), self.skipped()), (10, {"goose": 1}))

    def test_a_bad_total_is_no_total(self):
        self.jsonl("v/logs/session/s/messages.jsonl", {"timestamp": WHEN, "usage": {"prompt_tokens": 7}})
        self.json("v/logs/session/s/meta.json", {"session_id": "s", "stats": {"session_prompt_tokens": "n/a"}})
        self.jsonl("d/sessions/s.jsonl", {"type": "message", "id": "m", "timestamp": WHEN,
                                          "message": {"role": "assistant", "usage": {"inputTokens": 3}}})
        self.json("d/sessions/s.settings.json", {"tokenUsage": {"inputTokens": "n/a"}})
        vibe.ingest(self.conn, [self.root / "v"])
        droid.ingest(self.conn, [self.root / "d"])
        self.assertEqual((self.tokens(), self.skipped()), (10, {"droid": 1, "vibe": 1}))

    def test_half_a_line_is_not_a_bad_record(self):
        path = self.root / "claude/p/s.jsonl"
        path.parent.mkdir(parents=True)
        whole = (json.dumps(answer("a", "s", 1, 9, 1)) + "\n").encode()
        path.write_bytes(whole[:-9])
        claude.ingest(self.conn, self.root / "claude")
        path.write_bytes(whole)
        claude.ingest(self.conn, self.root / "claude")
        self.assertEqual((self.tokens(), self.skipped()), (10, {}))

    def test_the_count_says_nothing_of_the_record(self):
        self.jsonl("claude/p/s.jsonl", answer("secret-id", "s", 1, "secret words", 1))
        claude.ingest(self.conn, self.root / "claude")
        kept = [tuple(r) for r in self.conn.execute("SELECT k, v FROM meta WHERE k GLOB 'bad_records:*'")]
        self.assertEqual(kept, [("bad_records:claude", "1")])


class Goose(Readers):
    SCHEMA = ("CREATE TABLE sessions(id, updated_at, model_config_json, accumulated_input_tokens, accumulated_output_tokens, "
              "accumulated_total_tokens, accumulated_cache_read_tokens, accumulated_cache_write_tokens)")

    def read(self, *numbers):
        path = self.database("goose.db", self.SCHEMA, (
            "INSERT INTO sessions VALUES ('s', '2026-12-02 00:00:01', '{\"model_name\":\"m\"}', ?, ?, ?, ?, ?)", numbers))
        sqlite_agents.ingest_goose(self.conn, path)
        return self.rows()

    def test_input_holds_the_cache(self):
        self.assertEqual(self.read(100, 20, 120, 70, 10), [(20, 70, 10, 20)])

    def test_a_total_that_counts_the_cache_beside_input_leaves_input(self):
        self.assertEqual(self.read(100, 20, 200, 70, 10), [(100, 70, 10, 20)])

    def test_no_total_leaves_input(self):
        self.assertEqual(self.read(100, 20, None, 70, 10), [(100, 70, 10, 20)])

    def test_more_cache_than_input_is_not_taken_out(self):
        self.assertEqual(self.read(5, 20, 25, 70, 10), [(5, 70, 10, 20)])

    def test_read_again_once_under_the_same_id(self):
        path = self.database("goose.db", self.SCHEMA, "INSERT INTO sessions VALUES ('s', 1796000000, 'm', 100, 20, 120, 70, 10)")
        db.insert_events(self.conn, [db.make_event("goose:s", "goose", "s", "Goose", "goose", "m", "session",
                                                   1796000000000, 100, 70, 10, 20)])  # as it was counted
        db.meta_set_json(self.conn, "goose_sig_v1", sqlite_agents.file_signature(path))
        sqlite_agents.ingest_goose(self.conn, path)
        self.assertEqual(self.rows("id, input, cache_read, cache_write, output"), [("goose:s", 20, 70, 10, 20)])


class Hermes(Readers):
    SCHEMA = ("CREATE TABLE sessions(id, started_at, model, input_tokens, cache_read_tokens, cache_write_tokens, "
              "output_tokens, reasoning_tokens, estimated_cost_usd, actual_cost_usd, cost_status)")

    def write(self, *tail):
        return self.database("h/state.db", self.SCHEMA, (
            "INSERT INTO sessions VALUES ('x', 1796000000, 'm', 10, 5, 1, 8, 6, ?, ?, ?)", tail))

    def test_reasoning_is_part_of_output(self):
        sqlite_agents.ingest_hermes(self.conn, [self.write(None, None, None)])
        self.assertEqual(self.rows(), [(10, 5, 1, 8)])

    def test_what_was_paid_beats_the_estimate(self):
        for estimate, actual, status, cost in (
                (0.25, 0.125, "actual", 0.125), (0.25, 0.125, None, 0.125), (0.25, 0, "actual", 0.0),
                (0.25, 0, "estimated", 0.25), (0.25, None, "estimated", 0.25), (None, None, "unknown", None)):
            with self.subTest(actual=actual, status=status):
                self.tearDown()
                self.setUp()
                sqlite_agents.ingest_hermes(self.conn, [self.write(estimate, actual, status)])
                self.assertEqual(self.rows("reported_cost"), [(cost,)])

    def test_read_again_once_under_the_same_id(self):
        path = self.write(0.25, 0.125, "actual")
        db.insert_events(self.conn, [db.make_event("hermes:x", "hermes", "x", "Hermes", "hermes", "m", "session",
                                                   1796000000000, 10, 5, 1, 14, reported_cost=0.25)])
        db.meta_set_json(self.conn, "hermes_sig_v1", [[str(path)] + sqlite_agents.file_signature(path)])
        sqlite_agents.ingest_hermes(self.conn, [path])
        self.assertEqual(self.rows("id, output, reported_cost"), [("hermes:x", 8, 0.125)])


class OpenClawArchives(Readers):
    RESET = ".jsonl.reset.2026-12-01T01-01-00.000Z"

    def call(self, entry, tokens=14):
        return {"type": "message", "id": entry, "timestamp": WHEN,
                "message": {"role": "assistant", "model": "m", "usage": {"input": tokens}}}

    def log(self, name, *calls, session="s"):
        return self.jsonl("oc/agents/main/sessions/" + name, {"type": "session", "id": session}, *calls)

    def read(self):
        openclaw.ingest(self.conn, [self.root / "oc"])

    def test_a_call_made_just_before_a_reset(self):
        path = self.log("s.jsonl", self.call("m1"))
        self.read()
        with path.open("a") as f:
            f.write(json.dumps(self.call("m2")) + "\n")
        path.rename(path.with_name("s" + self.RESET))
        self.read()
        self.assertEqual(self.tokens(), 28)

    def test_every_counted_name(self):
        names = ("a" + self.RESET, "b.jsonl.deleted.2026-12-01T01-01-00Z",
                 "c.jsonl.deleted.2026-12-01T01-01-00.000Z." + "0" * 32)
        for name in names:
            self.log(name, self.call(name), session=name[0])
        self.read()
        self.assertEqual(self.tokens(), 42)

    def test_what_openclaw_does_not_count(self):
        checkpoint = "s.checkpoint.00000000-0000-4000-8000-000000000001"
        for i, name in enumerate((checkpoint + ".jsonl", checkpoint + self.RESET, "s.trajectory.jsonl",
                                  "s.trajectory" + self.RESET, "s.jsonl.bak.2026-12-01T01-01-00.000Z",
                                  "s.jsonl.reset.yesterday", "s.jsonl.zst", "s.jsonl.tmp")):
            self.log(name, self.call("e%d" % i))
        self.read()
        self.assertEqual(self.tokens(), 0)

    def test_an_archive_counts_a_call_once_and_changes_none(self):
        self.log("s.jsonl", self.call("m1"))
        self.log("s" + self.RESET, self.call("m1", 3))
        self.read()
        self.assertEqual(self.rows("input"), [(14,)])

    def test_a_reset_session_keeps_its_name(self):
        index = self.json("oc/agents/main/sessions/sessions.json", {"k": {"sessionId": "s", "label": "Triage"}})
        path = self.log("s.jsonl", self.call("m1"))
        self.read()
        index.write_text("{}", encoding="utf-8")
        path.rename(path.with_name("s" + self.RESET))
        self.read()
        self.assertEqual(self.conn.execute("SELECT title FROM sessions").fetchone()[0], "Triage")

    @unittest.skipUnless(codex._stdlib_zstd, "needs compression.zstd")
    def test_a_damaged_archive_waits_and_holds_nothing_up(self):
        text = "".join(json.dumps(x) + "\n" for x in ({"type": "session", "id": "a"}, self.call("m1")))
        whole = codex._stdlib_zstd.compress(text.encode())
        path = self.root / "oc/agents/main/sessions" / ("a" + self.RESET + ".zst")
        path.parent.mkdir(parents=True)
        for damaged in (b"not zstd", whole[:-5]):
            path.write_bytes(damaged)
            self.log("b.jsonl", self.call("m2", 1), session="b")
            self.read()
            self.assertEqual(self.tokens(), 1)
        path.write_bytes(whole)
        self.read()
        self.assertEqual(self.tokens(), 15)


def usage_line(total, last=None, second=1, at=None):
    """A `token_count` with exactly what is given of the running total and of the single call."""
    info = {"total_token_usage": {"input_tokens": total}}
    if last is not None:
        info["last_token_usage"] = {"input_tokens": last}
    return json.dumps({"timestamp": at or "2026-12-01T01:00:%02dZ" % second, "ordinal": second, "type": "event_msg",
                       "payload": {"type": "token_count", "info": info}}) + "\n"


TASK = json.dumps({"timestamp": WHEN, "type": "event_msg", "payload": {"type": "task_started"}}) + "\n"


class CodexLostLines(Readers):
    def read(self, *lines):
        path = self.root / "c/sessions" / ("rollout-2026-12-01T01-00-00-%s.jsonl" % SID)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write("".join(lines))
        codex.ingest(self.conn, self.root / "c")
        return self.tokens()

    def test_a_bad_single_usage_is_worked_out_from_the_total(self):
        got = self.read(usage_line(10, 10, 1), codex_record(2, "b", 20), usage_line(30, "n/a", 3), usage_line(40, second=4))
        self.assertEqual((got, self.skipped()), (40, {"codex": 1}))

    def test_a_bad_time_is_part_of_the_record(self):
        got = self.read(usage_line(10, second=1), usage_line(30, second=2, at=10**20), usage_line(40, second=3))
        self.assertEqual((got, self.skipped()), (40, {"codex": 1}))

    def test_a_lost_total_is_not_counted_beside_its_record(self):
        got = self.read(usage_line(10, 10, 1), codex_record(2, "b", 20), usage_line("n/a", second=3), usage_line(40, second=4))
        self.assertEqual(got, 40)

    def test_a_lost_total_and_the_record_of_the_next_call(self):
        got = self.read(usage_line(10, 10, 1), codex_record(2, "b", 20), usage_line("n/a", second=3),
                        codex_record(4, "c", 10), usage_line(40, second=5))
        self.assertEqual(got, 40)

    def test_a_lost_total_in_an_earlier_turn(self):
        self.read(usage_line(10, 10, 1), codex_record(2, "b", 20), usage_line("n/a", second=3), TASK)
        self.assertEqual(self.read(usage_line(40, second=4)), 40)

    def test_an_unrecorded_call_as_large_as_the_lost_one(self):
        got = self.read(usage_line(10, 10, 1), codex_record(2, "b", 20), usage_line("n/a", second=3), usage_line(50, second=4))
        self.assertEqual(got, 50)

    def test_a_record_with_a_bad_time_leaves_its_token_count(self):
        record = json.loads(codex_record(2, "b", 20))
        record["timestamp"] = 10**20
        got = self.read(usage_line(10, 10, 1), json.dumps(record) + "\n", usage_line(30, 20, 3))
        self.assertEqual((got, self.skipped()), (30, {"codex": 1}))


class Claw(Readers):
    def call(self, entry, tokens=14):
        return {"type": "message", "id": entry, "timestamp": WHEN,
                "message": {"role": "assistant", "model": "m", "usage": {"input": tokens}}}

    def claw(self, name, *lines, session="s"):
        return self.jsonl("oc/agents/main/sessions/" + name, {"type": "session", "id": session}, *lines)

    def read_claw(self):
        openclaw.ingest(self.conn, [self.root / "oc"])


class Reviewed(Claw):
    def test_an_archive_takes_no_call_back(self):
        self.claw("s.jsonl", self.call("a"))
        self.claw("s.jsonl.reset.2026-12-01T01-01-00.000Z", self.call("b"))
        self.read_claw()
        self.assertEqual(self.tokens(), 28)

    def test_the_transcripts_in_use_are_read_first(self):
        for apart in (False, True):
            with self.subTest(apart=apart):
                self.tearDown()
                self.setUp()
                self.claw("s.jsonl", self.call("one"))
                if apart:
                    self.read_claw()
                self.claw("a.jsonl.reset.2026-12-01T01-01-00.000Z", self.call("one", 3), session="a")
                self.read_claw()
                self.assertEqual(self.tokens(), 14)

    def test_an_archive_fills_an_empty_name_and_replaces_none(self):
        index = self.json("oc/agents/main/sessions/sessions.json", {"k": {"sessionId": "s", "label": "New", "cwd": "/new"}})
        self.claw("s.jsonl", self.call("a"))
        self.read_claw()
        index.write_text("{}", encoding="utf-8")
        old = ({"type": "session_info", "name": "Old"}, {"type": "session", "id": "s", "cwd": "/old"})
        self.claw("s.jsonl.reset.2026-12-01T01-01-00.000Z", *old, self.call("b"))
        self.claw("t.jsonl.reset.2026-12-01T01-01-00.000Z", {"type": "session_info", "name": "Only"},
                  self.call("c"), session="t")
        self.read_claw()
        self.assertEqual([tuple(r) for r in self.conn.execute("SELECT id, title, project FROM sessions ORDER BY id")],
                         [("s", "New", "/new"), ("t", "Only", "")])

    def test_a_plain_archive_counts_its_whole_lines(self):
        path = self.claw("s.jsonl.reset.2026-12-01T01-01-00.000Z", self.call("a"))
        with path.open("a") as f:
            f.write(json.dumps(self.call("b", 3))[:-5])
        self.read_claw()
        self.assertEqual((self.tokens(), self.skipped()), (14, {}))

    def aside(self, session, entry, tokens):
        """A row as an earlier Tally counted it from a file beside the transcripts."""
        ms = 1796086803000
        db.insert_events(self.conn, [db.make_event("openclaw:%s:%d" % (entry, ms), "openclaw", session, "OpenClaw",
                                                   "openclaw", "m", "turn", ms, tokens, 0, 0, 0)])

    def test_what_was_counted_from_beside_the_transcripts_is_taken_back_once(self):
        checkpoint = "s.checkpoint.00000000-0000-4000-8000-000000000001"
        live = self.claw("s.jsonl", self.call("real"))
        reset = self.claw("r.jsonl.reset.2026-12-01T01-01-00.000Z", self.call("old", 5), session="r")
        self.aside("s.trajectory", "real", 14)  # holds the place of the call in s.jsonl
        self.aside(checkpoint, "old", 5)        # and of the one in the archive
        self.aside("s.trajectory", "trace", 11)
        self.aside("gone", "gone", 100)         # an ordinary call whose log is gone
        db.meta_set_json(self.conn, "openclaw_file_v2:" + str(live), openclaw.file_signature(live))
        db.keep_rows(self.conn)  # as `ensure_fresh` does: what is taken back stays behind, counting nothing
        self.read_claw()
        self.assertEqual(self.rows("session, input"), [("gone", 100), ("r", 5), ("s", 14)])
        self.aside("s.trajectory", "later", 1)
        self.read_claw()
        self.assertEqual(self.tokens(), 120)  # once: nothing is looked for again
        self.assertTrue(reset.exists())

    def test_each_extra_run_stands_alone(self):
        runs = [{"type": "advisor_message", "model": "claude-opus-5-6", "input_tokens": n} for n in (7, -1, 8)]
        self.jsonl("claude/p/s.jsonl", answer("a", "s", 1, 9, 1, {"iterations": runs}))
        claude.ingest(self.conn, self.root / "claude")
        self.assertEqual((self.tokens(), self.skipped()), (25, {"claude": 1}))

    def test_a_goose_total_that_is_no_number_is_no_total(self):
        path = self.database("goose.db", Goose.SCHEMA,
                             "INSERT INTO sessions VALUES ('s', 1796000000000, 'm', 100, 20, 'n/a', 70, 10)")
        sqlite_agents.ingest_goose(self.conn, path)
        self.assertEqual(self.rows(), [(100, 70, 10, 20)])

    def test_a_latest_record_that_is_no_object(self):
        path = self.root / "c/sessions" / ("rollout-2026-12-01T01-00-00-%s.jsonl" % SID)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"timestamp": WHEN, "type": "compacted", "payload": {
            "compaction_response_id": "x", "latest_token_usage_record": "bad"}}) + "\n" + usage_line(10, 10))
        self.assertEqual(self.rounds("codex", lambda c: codex.ingest(c, self.root / "c")), [[], []])
        self.assertEqual((self.tokens(), self.skipped()), (10, {"codex": 1}))

    def test_a_session_id_that_is_a_list(self):
        self.jsonl("claude/p/s.jsonl", dict(answer("a", "s", 1, 9, 1), sessionId=["s"]), answer("b", "s", 2, 9, 1))
        self.assertEqual(self.rounds("claude", lambda c: claude.ingest(c, self.root / "claude")), [[], []])
        self.assertEqual((self.tokens(), self.skipped()), (10, {"claude": 1}))

    def test_a_cursor_model_that_is_an_object(self):
        path = self.json("cache.json", {"strings": [{"a": 1}, "s", "m"], "accounts": {"x": {"records": [
            [T0, 0, 1, 5, 0, 0, 0, 0, "bad"], [T0, 2, 1, 10, 0, 0, 0, 0, "good"]]}}})
        self.assertEqual(self.rounds("cursor", lambda c: cursor_cache.ingest(c, path)), [[], []])
        self.assertEqual((self.tokens(), self.skipped()), (10, {"cursor": 1}))

    def test_a_bad_record_still_names_its_project(self):
        # Decided: what is bad in such a record is its counters. Its model and folder are sound and are used.
        self.jsonl("claude/p/s.jsonl", dict(answer("a", "s", 1, "n/a", 1), cwd="/work"), answer("b", "s", 2, 9, 1))
        claude.ingest(self.conn, self.root / "claude")
        self.assertEqual(self.conn.execute("SELECT project FROM sessions").fetchone()[0], "/work")


# What a fault in Tally's own code raises, and what a bad record used to be told by.
FAULTS = (TypeError, ValueError, AttributeError, OverflowError)


class FaultsAreNotBadRecords(BadRecords):
    """`one_record` takes only what a check of a record raises. A fault in Tally fails the reader, keeps its place in the
    log, and all is read once the fault is gone."""

    def test_a_fault_fails_the_reader_and_loses_nothing(self):
        modules = {"codex": codex, "claude": claude, "cursor": cursor_cache, "amp": amp, "droid": droid, "openclaw": openclaw,
                   "vibe": vibe, "hermes": sqlite_agents, "goose": sqlite_agents, "dsbot": dsbot, "devin": devin}
        for fault in FAULTS:
            with self.subTest(fault=fault.__name__):
                self.tearDown()
                self.setUp()
                readers = self.eight(10)
                readers["codex"] = self.rollout(codex_line(1, 10, 10) + codex_line(2, 20, 10))
                self.jsonl("claude/p/s.jsonl", answer("a", "s", 1, 9, 1), answer("b", "s", 2, 9, 1))
                readers["claude"] = lambda c: claude.ingest(c, self.root / "claude")
                cache = self.json("cache.json", {"strings": ["m", "s"], "accounts": {"x": {"records": [
                    [T0, 0, 1, 10, 0, 0, 0, 0, "a"], [T0, 0, 1, 10, 0, 0, 0, 0, "b"]]}}})
                readers["cursor"] = lambda c: cursor_cache.ingest(c, cache)
                for name, reader in readers.items():
                    with mock.patch.object(modules[name], "make_event", side_effect=fault("a fault")):
                        self.assertEqual(self.rounds(name, reader, 1), [[name]], name)
                self.assertEqual((self.tokens(), self.skipped()), (0, {}))
                for name, reader in readers.items():
                    self.assertEqual(self.rounds(name, reader, 1), [[]], name)
                self.assertEqual((self.tokens(), self.skipped()), (220, {}))


class OddShapes(Readers):
    """An object or a list where a name, an id or another object belongs leaves out that record at most."""

    def check(self, name, reader, tokens, bad):
        self.assertEqual(self.rounds(name, reader), [[], []])
        self.assertEqual((self.tokens(), self.skipped()), (tokens, {name: bad} if bad else {}))

    def test_claude(self):
        def line(key, **change):
            said = answer(key, "s", 1, 9, 1)
            said["message"].update(change.pop("message", {}))
            return dict(said, **change)
        self.jsonl("claude/p/s.jsonl",
                   line("a", message={"model": {"a": 1}}), line("b", message={"id": ["b"]}),
                   line("c", forkedFrom={"sessionId": ["x"]}), line("d", sessionId={"a": 1}), line("e", sessionId="\ud800"),
                   line("f", cwd={"a": 1}), {"type": "custom-title", "sessionId": "s", "customTitle": {"a": 1}},
                   line("g", forkedFrom="x"))
        self.check("claude", lambda c: claude.ingest(c, self.root / "claude"), 20, 5)

    def test_codex(self):
        def line(kind, payload):
            return json.dumps({"timestamp": WHEN, "type": kind, "payload": payload}) + "\n"
        lines = [
            line("session_meta", {"meta": "bad", "originator": 5, "cwd": {"a": 1}}),
            line("event_msg", {"type": "thread_settings_applied", "thread_settings": "bad"}),
            line("token_usage_record", {"response_id": {"a": 1}, "usage": {"input_tokens": 5}}),
            line("token_usage_record", {"response_id": "r", "usage": "bad"}),
            line("compacted", {"latest_token_usage_record": ["bad"]}),
            line("event_msg", {"type": "token_count", "info": "bad"}),
            line("event_msg", {"type": "token_count", "info": {"total_token_usage": "bad"}}),
            usage_line(10, 10),
        ]
        path = self.root / "c/sessions" / ("rollout-2026-12-01T01-00-00-%s.jsonl" % SID)
        path.parent.mkdir(parents=True)
        path.write_text("".join(lines), encoding="utf-8")
        self.check("codex", lambda c: codex.ingest(c, self.root / "c"), 10, 5)

    def test_cursor(self):
        strings = [{"a": 1}, "s", "m", ["s"]]
        records = [[T0, 0, 1, 5, 0, 0, 0, 0, "a"], [T0, 2, 3, 5, 0, 0, 0, 0, "b"], [T0, {"a": 1}, 1, 5, 0, 0, 0, 0, "c"],
                   [T0, 2, 1, 5, 0, 0, 0, 0, {"a": 1}], [T0, 2, 1, 10, 0, 0, 0, 0, "good"]]
        path = self.json("cache.json", {"strings": strings, "accounts": {"x": {"records": records}}})
        self.check("cursor", lambda c: cursor_cache.ingest(c, path), 10, 4)

    def test_cursor_cache_that_is_no_object(self):
        path = self.json("cache.json", ["records"])
        self.check("cursor", lambda c: cursor_cache.ingest(c, path), 0, 0)

    def test_amp(self):
        self.json("a/threads/a.json", {"id": "t", "title": {"a": 1}, "created": 10**20, "usageLedger": {"events": [
            {"id": "a", "inputTokens": 5, "model": {"a": 1}}, {"id": ["b"], "inputTokens": 5},
            {"id": "c", "inputTokens": 5, "timestamp": 10**20},
            {"id": "d", "inputTokens": 10, "totalTokens": "n/a", "cost": 10**400}]}})
        self.check("amp", lambda c: amp.ingest(c, [self.root / "a/threads"]), 10, 4)

    def test_droid(self):
        def message(i, **change):
            return dict({"type": "message", "id": i, "timestamp": WHEN,
                         "message": {"role": "assistant", "usage": {"inputTokens": 10}}}, **change)
        self.jsonl("d/sessions/s.jsonl",
                   {"type": "session_start", "title": {"a": 1}, "cwd": ["x"], "created_at": 10**20},
                   message(["a"]), message("b", timestamp=10**20),
                   message("c", message={"role": "assistant", "model": {"a": 1}, "usage": {"inputTokens": 5}}),
                   message("d"))
        self.check("droid", lambda c: droid.ingest(c, [self.root / "d"]), 10, 4)

    def test_vibe(self):
        self.json("v/logs/session/s/meta.json", {"session_id": {"a": 1}, "title": ["x"], "start_time": 10**20,
                                                 "stats": {"session_cost": 10**400}})
        self.jsonl("v/logs/session/s/messages.jsonl",
                   {"timestamp": WHEN, "model": {"a": 1}, "usage": {"prompt_tokens": 5}},
                   {"timestamp": WHEN, "usage": {"prompt_tokens": 10}})
        self.check("vibe", lambda c: vibe.ingest(c, [self.root / "v"]), 10, 2)

    def test_openclaw(self):
        def message(i, tokens=5, **inner):
            return {"type": "message", "id": i, "timestamp": WHEN,
                    "message": dict({"role": "assistant", "usage": {"input": tokens}}, **inner)}
        self.json("oc/agents/x/sessions/sessions.json", {"k": {"sessionId": "s", "label": {"a": 1}, "cwd": "\ud800"}})
        self.jsonl("oc/agents/x/sessions/s.jsonl",
                   {"type": "session", "id": ["s"], "cwd": {"a": 1}}, {"type": "session_info", "name": ["n"]},
                   {"type": "model_change", "modelId": {"a": 1}, "provider": ["p"]},
                   message(["a"]), message("b", model={"a": 1}), dict(message("c"), timestamp=10**20),
                   {"type": "compaction", "id": "d", "timestamp": WHEN, "model": {"a": 1}, "usage": {"input": 5}},
                   message("e", 10, usage={"input": 10, "totalTokens": "n/a", "cost": {"total": 10**400}}))
        self.check("openclaw", lambda c: openclaw.ingest(c, [self.root / "oc"]), 10, 4)

    def test_dsbot(self):
        schema = "CREATE TABLE calls(key, session, time, provider, model, kind, input, cache_read, cache_write, output)"
        row = "INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?, 10, 0, 0, 0)"
        path = self.database(
            "ds.db", schema, "CREATE TABLE owners(session, owner, name)",
            "INSERT INTO owners VALUES (x'00', 'o', x'00'), ('s', 'o', 7)",
            (row, ("a", "s", 1796000000000, 5, "m", "turn")), (row, ("b", "s", 1796000000000, "p", 7, 3)),
            (row, ("c", b"s", 1796000000000, "p", "m", "turn")), (row, ("d", "s", "soon", "p", "m", "turn")),
            (row, ("e", "s", 1796000000000, "p", b"m", "turn")))
        self.check("dsbot", lambda c: dsbot.ingest(c, path), 20, 4)  # one is the row of `owners` without a name

    def test_devin(self):
        said = ("INSERT INTO message_nodes VALUES (?, 's', ?, ?)")

        def row(i, metrics, at=1796000000, **meta):
            return said, (i, at, json.dumps({"role": "assistant", "metadata": dict(meta, metrics=metrics)}))
        path = self.database(
            "devin.db", *Devin.SCHEMA, "INSERT INTO sessions VALUES ('s', 7, 7, 7, 100)",
            row(1, 5), row(2, "text"), row(3, {"input_tokens": 5}, at="soon"),
            row(5, {"input_tokens": 10}, response_dimensions=["x"]))
        self.check("devin", lambda c: devin.ingest(c, path), 10, 3)


# Opens more lists than Python reads: json raises RecursionError, not ValueError.
DEEP = "[" * 200_000


def total_line(total, second):
    """A `token_count` whose whole running total is `total`."""
    return json.dumps({"timestamp": "2026-12-01T01:00:%02dZ" % second, "ordinal": second, "type": "event_msg",
                       "payload": {"type": "token_count", "info": {"total_token_usage": total}}}) + "\n"


class LastRound(Claw):
    """What the last look found."""

    def test_a_later_call_takes_no_call_of_an_archive_back(self):
        for kind in ("reset", "deleted"):
            with self.subTest(kind):
                self.tearDown()
                self.setUp()
                path = self.claw("s.jsonl", self.call("a"))
                self.claw("s.jsonl.%s.2026-12-01T01-01-00.000Z" % kind, self.call("b"))
                self.read_claw()
                with path.open("a") as f:
                    f.write(json.dumps(self.call("c")) + "\n")
                self.read_claw()
                self.assertEqual(self.tokens(), 42)

    def test_a_call_that_gets_an_id_is_still_the_same_call(self):
        nameless = self.call("x")
        del nameless["id"]
        self.claw("s.jsonl", nameless)
        self.read_claw()
        self.claw("s.jsonl", self.call("x"))
        self.read_claw()
        self.assertEqual(self.tokens(), 14)

    def test_a_call_once_known_by_its_line_is_still_the_same_call(self):
        db.insert_events(self.conn, [db.make_event("openclaw:s:line1", "openclaw", "s", "OpenClaw", "openclaw", "m",
                                                   "turn", 1796086803000, 14, 0, 0, 0)])
        self.claw("s.jsonl", self.call("x"))
        self.read_claw()
        self.assertEqual(self.tokens(), 14)

    def codex(self, *lines):
        path = self.root / "c/sessions" / ("rollout-2026-12-01T01-00-00-%s.jsonl" % SID)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write("".join(lines))
        codex.ingest(self.conn, self.root / "c")
        return self.tokens()

    def test_more_waiting_records_than_are_carried_over(self):
        lines = [usage_line(10, 10, 1)]
        for i in range(9):
            lines += [codex_record(2 + 2 * i, "r%d" % i, 2), usage_line("n/a", second=3 + 2 * i)]
        self.codex(*lines)
        self.assertEqual(self.codex(usage_line(40, second=30)), 40)

    def test_an_empty_list_is_a_bad_total(self):
        got = self.codex(usage_line(10, 10, 1), codex_record(2, "b", 20), total_line([], 3), usage_line(40, second=4))
        self.assertEqual((got, self.skipped()), (40, {"codex": 1}))

    def test_an_empty_object_is_no_total(self):
        got = self.codex(usage_line(10, 10, 1), total_line({}, 2), usage_line(40, second=3))
        self.assertEqual((got, self.skipped()), (40, {}))

    def test_only_nothing_is_an_empty_object(self):
        self.assertEqual(utils.nested(None), {})
        for other in ([], "", 0, False, ["a"], "a"):
            with self.subTest(other=other), self.assertRaises(utils.BadRecord):
                utils.nested(other)

    def test_a_fault_in_reading_the_totals_is_not_swallowed(self):
        self.json("d/sessions/s.settings.json", {"tokenUsage": {"inputTokens": 10}})
        reader = lambda conn: droid.ingest(conn, [self.root / "d"])
        with mock.patch.object(droid, "_extract_usage", side_effect=ValueError("a fault")):
            self.assertEqual(self.rounds("droid", reader, 1), [["droid"]])
        self.assertEqual(self.rounds("droid", reader, 1), [[]])
        self.assertEqual(self.tokens(), 10)

    def test_devin_half_a_character(self):
        said = "INSERT INTO message_nodes VALUES (?, 's', 1796000000, ?)"
        path = self.database("devin.db", *Devin.SCHEMA, "INSERT INTO sessions VALUES ('s', '', 'swe-2', '', 100)", *[
            (said, (i, json.dumps({"role": "assistant", "metadata": {
                "request_id": str(i), "generation_model": model, "metrics": {"input_tokens": 10}}})))
            for i, model in ((1, "\ud800"), (2, "swe-2"))])
        self.assertEqual(self.rounds("devin", lambda c: devin.ingest(c, path)), [[], []])
        self.assertEqual((self.tokens(), self.skipped()), (20, {}))

    def test_goose_bytes_that_are_no_text(self):
        schema = "CREATE TABLE sessions(id, updated_at, name, model_config_json, working_dir, accumulated_input_tokens)"
        row = "INSERT INTO sessions VALUES ('%s', 1796000000, %s, %s, %s, 10)"
        bad = "CAST(x'ff' AS TEXT)"
        path = self.database("g.db", schema, row % ("a", bad, bad, bad), row % ("b", "'n'", "'m'", "'/w'"))
        self.assertEqual(self.rounds("goose", lambda c: sqlite_agents.ingest_goose(c, path)), [[], []])
        self.assertEqual(self.tokens(), 20)

    def test_hermes_bytes_that_are_no_text(self):
        schema = "CREATE TABLE sessions(id, started_at, title, model, cwd, input_tokens)"
        row = "INSERT INTO sessions VALUES ('%s', 1796000000, %s, %s, %s, 10)"
        bad = "CAST(x'ff' AS TEXT)"
        path = self.database("h.db", schema, row % ("a", bad, bad, bad), row % ("b", "'t'", "'m'", "'/w'"))
        self.assertEqual(self.rounds("hermes", lambda c: sqlite_agents.ingest_hermes(c, [path])), [[], []])
        self.assertEqual(self.tokens(), 20)

    def log(self, name, *lines):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(line.rstrip("\n") + "\n" for line in lines), encoding="utf-8")
        return path

    def test_a_line_nested_too_deep(self):
        def message(**usage):
            return json.dumps({"type": "message", "id": "m", "timestamp": WHEN,
                               "message": {"role": "assistant", "usage": usage}})
        self.log("claude/p/s.jsonl", '{"usage":' + DEEP, json.dumps(answer("a", "s", 1, 9, 1)))
        self.log("c/sessions/rollout-2026-12-01T01-00-00-%s.jsonl" % SID, '{"type":"token_count","x":' + DEEP,
                 usage_line(10, 10))
        self.log("o/agents/x/sessions/s.jsonl", '{"usage":' + DEEP, message(input=10))
        self.log("d/sessions/s.jsonl", DEEP, message(inputTokens=10))
        self.json("v/logs/session/s/meta.json", {"session_id": "s", "start_time": WHEN})
        self.log("v/logs/session/s/messages.jsonl", DEEP,
                 json.dumps({"timestamp": WHEN, "usage": {"prompt_tokens": 10}}))
        for name, reader in (("claude", lambda c: claude.ingest(c, self.root / "claude")),
                             ("codex", lambda c: codex.ingest(c, self.root / "c")),
                             ("openclaw", lambda c: openclaw.ingest(c, [self.root / "o"])),
                             ("droid", lambda c: droid.ingest(c, [self.root / "d"])),
                             ("vibe", lambda c: vibe.ingest(c, [self.root / "v"]))):
            self.assertEqual(self.rounds(name, reader, 1), [[]], name)
        self.assertEqual(self.tokens(), 50)

    def test_a_document_nested_too_deep_is_as_one_that_is_no_json(self):
        self.log("a/threads/a.json", DEEP)
        self.json("a/threads/b.json", {"id": "t", "created": T0, "usageLedger": {"events": [{"id": "e", "inputTokens": 10}]}})
        self.log("d/sessions/s.settings.json", DEEP)
        self.jsonl("d/sessions/s.jsonl", {"type": "message", "id": "m", "timestamp": WHEN,
                                          "message": {"role": "assistant", "usage": {"inputTokens": 10}}})
        self.log("v/logs/session/bad/meta.json", DEEP)
        self.log("o/agents/x/sessions/sessions.json", DEEP)
        self.jsonl("o/agents/x/sessions/s.jsonl", {"type": "message", "id": "m", "timestamp": WHEN,
                                                   "message": {"role": "assistant", "usage": {"input": 10}}})
        goose = self.database("g.db", "CREATE TABLE sessions(id, updated_at, model_config_json, accumulated_input_tokens)",
                              ("INSERT INTO sessions VALUES ('a', 1796000000, ?, 10)", ('{"a":' + DEEP,)))
        for name, reader in (("amp", lambda c: amp.ingest(c, [self.root / "a/threads"])),
                             ("droid", lambda c: droid.ingest(c, [self.root / "d"])),
                             ("vibe", lambda c: vibe.ingest(c, [self.root / "v"])),
                             ("openclaw", lambda c: openclaw.ingest(c, [self.root / "o"])),
                             ("goose", lambda c: sqlite_agents.ingest_goose(c, goose))):
            self.assertEqual(self.rounds(name, reader, 1), [[]], name)
        self.assertEqual(self.tokens(), 40)

    def test_a_project_address_that_cannot_be_read_is_no_project(self):
        self.json("a/threads/a.json", {"id": "t", "created": T0, "env": {"initial": {"trees": [{"uri": "file://[x"}]}},
                                       "usageLedger": {"events": [{"id": "e", "inputTokens": 10}]}})
        self.assertEqual(self.rounds("amp", lambda c: amp.ingest(c, [self.root / "a/threads"])), [[], []])
        self.assertEqual(self.tokens(), 10)
        self.assertEqual(self.conn.execute("SELECT project FROM sessions").fetchone()[0], "")


if __name__ == "__main__":
    unittest.main()
