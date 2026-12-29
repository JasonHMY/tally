"""Nothing lost and nothing twice, whatever happens to the logs between two runs."""

import hashlib
import io
import itertools
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest import mock

from tally import analytics, config, db, ingest
from tally.ingest import claude, codex, cursor_cache

try:
    from tally import collect
except ImportError:  # no flock
    collect = None

SID = "01900000-1111-7000-8000-000000004559"
T0 = 1765000000000


def claude_line(key, tokens):
    return json.dumps({"type": "assistant", "sessionId": "s", "timestamp": "2026-12-01T01:00:00Z", "message": {
        "id": key, "model": "claude-opus-5-6", "usage": {"input_tokens": tokens, "output_tokens": 0}}}) + "\n"


CLAUDE_T = 1796086800000  # 2026-12-01T01:00:00Z


def claude_time(second):
    return "2026-12-01T01:00:%02dZ" % second


def answer(key, session, second, tokens, output, usage=(), **more):
    return {"type": "assistant", "sessionId": session, "timestamp": claude_time(second), "requestId": "req_" + key, **more, "message": {
        "id": key, "model": "claude-opus-5-6", "usage": {"input_tokens": tokens, "output_tokens": output, **dict(usage)}}}


def codex_line(ordinal, total, last=None, kind="token_count", **more):
    info = {"total_token_usage": {"input_tokens": total}, "last_token_usage": {"input_tokens": last or total}}
    return json.dumps({"timestamp": "2026-12-01T01:00:%02dZ" % ordinal, "ordinal": ordinal, "type": "event_msg",
                       "payload": dict({"type": kind}, **({"info": info} if kind == "token_count" else more))}) + "\n"


def codex_record(ordinal, response, tokens, thread=SID):
    return json.dumps({"timestamp": "2026-12-01T01:00:%02dZ" % ordinal, "ordinal": ordinal, "type": "token_usage_record",
                       "payload": {"thread_id": thread, "response_id": response, "usage": {"input_tokens": tokens}}}) + "\n"


def codex_meta(session, parent=None):
    return json.dumps({"timestamp": "2026-12-01T02:00:00Z", "type": "session_meta",
                       "payload": dict({"id": session}, **({"forked_from_id": parent} if parent else {}))}) + "\n"


class TestCounting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = mock.patch.multiple(config, DATA=self.root, DB_PATH=self.root / "t.db")
        cfg.start()
        self.addCleanup(cfg.stop)
        db.init_db()
        self.conn = db.open_db()
        self.addCleanup(self.conn.close)

    def run_reader(self, reader):
        with mock.patch.object(ingest, "INGESTORS", (("r", reader),)):
            self.assertEqual(ingest.ensure_fresh(force=True, db_path=config.DB_PATH), [])

    def rows(self, sql="SELECT id, input, calls, dirty FROM events ORDER BY id"):
        return [tuple(r) for r in self.conn.execute(sql)]

    def event(self, key, tokens, kind="turn", ms=T0, session="s"):
        return db.make_event(key, "tool", session, "Tool", "openai", "gpt-5", kind, ms, tokens, 0, 0, 0)

    def test_what_a_reader_drops_stays_as_zero_until_it_is_read_again(self):
        def reader(*events):
            def read(conn):
                conn.execute("DELETE FROM events WHERE source='tool'")
                db.insert_events(conn, events)
            return read

        total, one, two = self.event("total", 400, "session"), self.event("t1", 200), self.event("t2", 200)
        self.run_reader(reader(total))
        for events, expected in (((one, two), [("t1", 200, 1), ("t2", 200, 1), ("total", 0, 0)]),
                                 ((total,), [("t1", 0, 0), ("t2", 0, 0), ("total", 400, 1)])):
            self.conn.execute("UPDATE events SET dirty=0")
            self.conn.commit()
            self.run_reader(reader(*events))
            self.assertEqual(self.rows("SELECT id, input, calls FROM events ORDER BY id"), expected)
            self.assertEqual(self.rows("SELECT DISTINCT dirty FROM events"), [(1,)])  # the hub hears about all of them
        totals = analytics.build_overview(self.conn, {"range": ["all"]})["totals"]
        self.assertEqual((totals["tokens"], totals["calls"]), (400, 1))
        self.assertEqual(analytics.build_calls(self.conn, {"range": ["all"]})["total"], 1)
        self.conn.execute("UPDATE events SET dirty=0")
        self.conn.commit()
        self.run_reader(lambda conn: conn.execute("DELETE FROM events WHERE id='t1'"))
        self.assertEqual(self.rows("SELECT SUM(dirty) FROM events"), [(0,)])  # nothing new, so nothing to send

    def test_cursor_cache_that_moved_on_and_calls_without_an_id(self):
        cache = self.root / "cache.json"

        def write(*records):
            cache.write_text(json.dumps({"strings": ["m1", "m2", "sess"], "accounts": {"x": {"records": list(records)}}}))

        same_ms = [[T0, 0, 2, 0, 0, 100, 0, 0.01], [T0, 1, 2, 0, 0, 200, 0, 0.03], [T0, 1, 2, 0, 0, 200, 0, 0.03]]
        write(*same_ms)
        self.run_reader(lambda conn: cursor_cache.ingest(conn, cache_path=cache))
        write([T0 + 9, 0, 2, 5, 0, 0, 0, 0.01, "id-1"])
        self.run_reader(lambda conn: cursor_cache.ingest(conn, cache_path=cache))
        self.assertEqual(self.rows("SELECT COUNT(*), SUM(cache_write), SUM(input) FROM events"), [(4, 500, 5)])
        # Two alike, one with an id and one without, and the first one leaves the cache.
        for left in ([T0 + 15, 0, 2, 0, 0, 0, 0, 1, "c"], [T0 + 15, 0, 2, 0, 0, 0, 0, 1]), ([T0 + 15, 0, 2, 0, 0, 0, 0, 1],):
            write(*left)
            self.run_reader(lambda conn: cursor_cache.ingest(conn, cache_path=cache))
            self.assertEqual(self.rows("SELECT SUM(calls), SUM(cache_write), SUM(input) FROM events"), [(6, 500, 5)])
        # Same numbers, ids of their own; and names as long as a name may be.
        write([T0 + 20, 0, 2, 7, 0, 0, 0, 0, "a"], [T0 + 20, 0, 2, 7, 0, 0, 0, 0, "b"])
        self.run_reader(lambda conn: cursor_cache.ingest(conn, cache_path=cache))
        write([T0 + 20, 0, 2, 7, 0, 0, 0, 0, "b"], [T0 + 30, "m" * 90, "s" * 200, 1, 0, 0, 0, 0])
        self.run_reader(lambda conn: cursor_cache.ingest(conn, cache_path=cache))
        self.assertEqual(self.rows("SELECT SUM(calls), SUM(input), MAX(length(id)) < 300 FROM events"), [(9, 20, 1)])

    def test_log_replaced_by_one_of_the_same_or_greater_length(self):
        log = self.root / "p/a.jsonl"
        log.parent.mkdir()
        for lines in ([claude_line("m1", 100)], [claude_line("m2", 900)], [claude_line("m3", 500), claude_line("m4", 600)]):
            log.write_text("".join(lines))
            os.utime(log, ns=(1, time.time_ns()))
            self.run_reader(lambda conn: claude.ingest(conn, projects_root=self.root))
        self.assertEqual(self.rows("SELECT id, input FROM events ORDER BY id"),
                         [("claude:m1", 100), ("claude:m2", 900), ("claude:m3", 500), ("claude:m4", 600)])

    def codex_file(self, stamp, text, suffix=""):
        path = self.root / ("c/sessions/rollout-2026-12-01T0%d-00-00-%s.jsonl%s" % (stamp, SID, suffix))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return path

    def read_codex(self):
        self.run_reader(lambda conn: codex.ingest(conn, codex_root=self.root / "c"))

    def test_codex_log_cut_short_counts_what_it_says_now(self):
        first, second = codex_line(1, 100), codex_line(2, 300, 200)
        path = self.codex_file(1, first + second)
        self.read_codex()
        db.insert_events(self.conn, [db.make_event("codex:sample:r", "codex", SID, "Codex", "openai", "gpt-5", "turn", T0, 700, 0, 0, 0)])
        self.conn.commit()
        path.write_text(first)
        for _ in range(2):
            self.read_codex()
            self.assertEqual(self.rows("SELECT SUM(input), SUM(calls), COUNT(*) FROM events"), [(800, 2, 3)])
        path.write_text(first + codex_line(3, 350, 50))
        self.read_codex()
        # The running total still holds the call that was cut out: only the new call's own size is added.
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls), COUNT(*) FROM events"), [(850, 3, 4)])

    def test_codex_file_that_is_gone_keeps_its_calls_when_a_later_one_is_rewritten(self):
        gone = self.codex_file(1, codex_line(1, 100))
        later = self.codex_file(2, codex_line(1, 300, 200) + codex_line(2, 400, 100))
        self.read_codex()
        gone.unlink()
        later.write_text(codex_line(1, 300, 200))
        self.read_codex()
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls) FROM events"), [(300, 2)])

    def test_codex_middle_file_that_is_gone(self):
        self.codex_file(1, codex_line(1, 100))
        middle = self.codex_file(2, codex_line(1, 300, 200))
        last = self.codex_file(3, codex_line(1, 600, 300) + codex_line(2, 1000, 400))
        self.read_codex()
        middle.unlink()
        last.write_text(codex_line(1, 600, 300))
        self.read_codex()
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls) FROM events"), [(600, 3)])

    @unittest.skipUnless(codex._stdlib_zstd, "needs compression.zstd")
    def test_codex_archive_replaced_by_a_shorter_or_a_damaged_one(self):
        pack = lambda text: codex._stdlib_zstd.compress(text.encode())
        whole = pack(codex_line(1, 100) + codex_line(2, 300, 200))
        for data, total in ((whole, 300), (whole[: len(whole) // 2], 300), (pack(codex_line(1, 100)), 100)):
            self.codex_file(1, data, ".zst")
            self.read_codex()
            self.assertEqual(self.rows("SELECT SUM(input) FROM events"), [(total,)])

    def test_codex_running_total_that_starts_again(self):
        # A long thread starts its total from zero in the middle of the file: those are calls like any other.
        path = self.codex_file(1, codex_line(1, 100) + codex_line(2, 300, 200) + codex_line(3, 40))
        self.read_codex()
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls) FROM events"), [(340, 3)])
        # The same across two reads, with the total written once more in between.
        with path.open("a") as f:
            f.write(codex_line(4, 40) + codex_line(5, 90, 50))
        self.read_codex()
        with path.open("a") as f:
            f.write(codex_line(6, 30) + codex_line(7, 55, 25))
        self.read_codex()
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls) FROM events"), [(445, 6)])

    def test_codex_later_file_that_repeats_what_came_after_the_total_started_again(self):
        history = codex_line(1, 100) + codex_line(2, 300, 200) + codex_line(3, 40)
        first = self.codex_file(1, history)
        self.codex_file(2, history + codex_line(4, 90, 50))
        self.read_codex()
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls) FROM events"), [(390, 4)])
        # Read again from the start, as when it is moved to the archive: nothing changes, and nothing is sent again.
        self.conn.execute("UPDATE events SET dirty=0")
        self.conn.commit()
        archive = self.root / "c/archived_sessions"
        archive.mkdir()
        first.rename(archive / first.name)
        self.read_codex()
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls), SUM(dirty) FROM events"), [(390, 4, 0)])

    def test_codex_fork_that_copies_its_parents_calls(self):
        parent = codex_line(1, 100) + codex_line(2, 300, 200)
        self.codex_file(1, parent)
        kid = "01900000-0000-7000-8000-000000000001"
        meta = json.dumps({"timestamp": "2026-12-01T02:00:00Z", "type": "session_meta", "payload": {"forked_from_id": SID}}) + "\n"
        # The fork's file begins with the parent's lines, and a fork of that fork with both.
        own = codex_line(3, 350, 50)
        (self.root / ("c/sessions/rollout-2026-12-01T02-00-00-%s.jsonl" % kid)).write_text(meta + parent + own)
        (self.root / ("c/sessions/rollout-2026-12-01T03-00-00-%s.jsonl" % kid.replace("001", "002"))).write_text(
            meta.replace(SID, kid) + parent + own + codex_line(4, 420, 70))
        self.read_codex()
        self.assertEqual(self.rows("SELECT input FROM events ORDER BY input"), [(50,), (70,), (100,), (200,)])

    def test_codex_call_that_compacts_the_context(self):
        # No token_count reports it: only the `compacted` line that follows says what it used.
        def compacted(ordinal, answered, thread=SID, asked="c1"):
            return json.dumps({"timestamp": "2026-12-01T01:00:%02dZ" % ordinal, "ordinal": ordinal, "type": "compacted", "payload": {
                "compaction_response_id": asked, "latest_token_usage_record": {
                    "thread_id": thread, "response_id": answered, "model": "gpt-5",
                    "usage": {"input_tokens": 500, "output_tokens": 0}}}}) + "\n"

        # The second line names the last record, which a token_count reported, and the third is a parent's copy.
        history = (codex_line(1, 100) + compacted(2, "c1") + compacted(3, "r1", asked=None)
                   + compacted(4, "p1", thread="p", asked="p1") + codex_line(5, 300, 200))
        self.codex_file(1, history)
        self.codex_file(2, history)
        for _ in range(2):
            self.read_codex()
            self.assertEqual(self.rows("SELECT input FROM events ORDER BY time"), [(100,), (500,), (200,)])

    def test_codex_shorter_copy_of_a_log_in_another_home(self):
        whole = self.codex_file(1, codex_line(1, 100) + codex_line(2, 300, 200))
        copy = self.root / "d/sessions" / whole.name
        copy.parent.mkdir(parents=True)
        copy.write_text(codex_line(1, 100))
        self.read_codex()
        self.run_reader(lambda conn: codex.ingest(conn, codex_root=self.root / "d"))
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls) FROM events"), [(300, 2)])
        # And what it holds is still known: a later file that repeats it adds nothing.
        self.codex_file(2, codex_line(1, 100) + codex_line(2, 300, 200))
        self.read_codex()
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls) FROM events"), [(300, 2)])

    def codex_session(self, hour, session, text):
        path = self.root / ("c/sessions/rollout-2026-12-01T%02d-00-00-%s.jsonl" % (hour, session))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def codex_total(self):
        return self.rows("SELECT SUM(input), SUM(calls) FROM events")

    def test_codex_response_id_says_what_a_call_is(self):
        # The third call brings the total back to where the first one left it.
        self.codex_file(1, "".join(codex_record(n, "r%d" % n, last) + codex_line(n, total, last)
                                   for n, total, last in ((1, 100, 100), (2, 300, 200), (3, 100, 100))))
        # Two forks of one session, each with a call of its own that happens to have the same numbers.
        for n in (1, 2):
            kid = SID[:-1] + str(n)
            self.codex_session(1 + n, kid, codex_meta(kid, SID) + codex_record(5, "k%d" % n, 50, kid) + codex_line(5, 350, 50))
        self.read_codex()
        self.assertEqual(self.codex_total(), [(500, 5)])

    def test_codex_fork_of_a_fork_read_first_or_with_the_middle_one_gone(self):
        a, b, c = (SID[:-1] + n for n in "abc")
        first, second, third = codex_line(1, 100), codex_line(2, 300, 200), codex_line(3, 350, 50)
        kid = codex_meta(c, b) + codex_meta(b, a) + codex_meta(a) + first + second + third
        for hours, middle in (((1, 2, 3), True), ((3, 2, 1), True), ((1, 2, 3), False)):
            with self.subTest(hours=hours, middle=middle):
                self.conn.executescript("DELETE FROM events; DELETE FROM meta")
                for old in self.root.glob("c/sessions/*"):
                    old.unlink()
                self.codex_session(hours[0], a, codex_meta(a) + first)
                if middle:
                    self.codex_session(hours[1], b, codex_meta(b, a) + codex_meta(a) + first + second)
                self.codex_session(hours[2], c, kid)
                self.read_codex()
                self.assertEqual(self.codex_total(), [(350, 3)])

    def test_codex_response_is_counted_once_however_it_is_logged(self):
        def compacted(n, response, tokens):
            return json.dumps({"timestamp": "2026-12-01T01:00:%02dZ" % n, "ordinal": n, "type": "compacted", "payload": {
                "compaction_response_id": response, "latest_token_usage_record": {
                    "thread_id": SID, "response_id": response, "usage": {"input_tokens": tokens}}}}) + "\n"

        record, count = codex_record(1, "r", 100), codex_line(3, 100)
        for text in (record + compacted(2, "r", 100) + count, count + compacted(4, "r", 100), count + record,
                     record + count, compacted(2, "r", 100) + count, record, record + compacted(2, "r", 100)):
            with self.subTest(text=[json.loads(line)["type"] for line in text.splitlines()]):
                self.conn.executescript("DELETE FROM events; DELETE FROM meta")
                self.codex_file(1, text).touch()
                self.read_codex()
                self.assertEqual(self.codex_total(), [(100, 1)])

    def test_codex_record_read_before_its_token_count(self):
        path = self.codex_file(1, codex_record(1, "r", 100))
        self.read_codex()
        self.assertEqual(self.codex_total(), [(100, 1)])  # a turn that was broken off gets no token_count
        with path.open("a") as f:
            f.write(codex_line(2, 100) + codex_record(3, "s", 70))
        self.read_codex()
        self.assertEqual(self.codex_total(), [(170, 2)])
        with path.open("a") as f:
            f.write(codex_record(4, "t", 30) + codex_line(5, 130, 30))
        self.read_codex()
        self.assertEqual(self.codex_total(), [(200, 3)])

    def test_codex_resumed_file_without_the_size_of_its_call(self):
        self.codex_file(1, codex_line(1, 100))
        self.codex_file(2, json.dumps({"timestamp": "2026-12-01T01:00:02Z", "ordinal": 2, "type": "event_msg", "payload": {
            "type": "token_count", "info": {"total_token_usage": {"input_tokens": 300}, "last_token_usage": None}}}) + "\n")
        self.read_codex()
        self.assertEqual(self.codex_total(), [(300, 2)])

    def test_codex_call_copied_into_a_fork_is_counted_once_whichever_file_comes_first(self):
        a, b, c = (SID[:-1] + n for n in "abc")

        def call(n, session, response, total, last):
            return codex_record(n, response, last, session) + codex_line(n, total, last)

        first, second, third = call(1, a, "r1", 100, 100), call(2, b, "r2", 130, 30), call(3, c, "r3", 138, 8)
        parent, child = codex_meta(a) + first, codex_meta(b, a) + codex_meta(a) + first + second
        grandchild = codex_meta(c, b) + codex_meta(b, a) + codex_meta(a) + first + second + third
        cases = {
            "child first": ([[(2, a, parent), (1, b, child)]], (130, 2)),
            "parent seen only later": ([[(2, b, child)], [(1, a, parent)]], (130, 2)),
            "grandchild first": ([[(1, c, grandchild), (2, b, child), (3, a, parent)]], (138, 3)),
            "middle one gone": ([[(1, c, grandchild), (3, a, parent)]], (138, 3)),
        }
        for name, (runs, (tokens, calls)) in cases.items():
            with self.subTest(name):
                self.conn.executescript("DELETE FROM events; DELETE FROM meta")
                for old in self.root.glob("c/sessions/*"):
                    old.unlink()
                for files in runs:
                    for hour, session, text in files:
                        self.codex_session(hour, session, text)
                    self.read_codex()
                self.assertEqual(self.codex_total(), [(tokens, calls)])
        with self.subTest("rows of the reader before"):
            self.conn.executescript("DELETE FROM events; DELETE FROM meta")
            for old in self.root.glob("c/sessions/*"):
                old.unlink()
            for hour, session, text, ordinals in ((2, a, parent, [(1, 100)]), (1, b, child, [(1, 100), (2, 30)])):
                path = self.codex_session(hour, session, text)
                db.insert_events(self.conn, [db.make_event(
                    "codex:%s:%s:%d" % (session, path.stem, n), "codex", session, "Codex", "openai", "gpt-5", "turn", T0, v,
                    0, 0, 0) for n, v in ordinals])
            self.conn.commit()
            self.read_codex()
            self.assertEqual(self.rows("SELECT SUM(input), SUM(calls) FROM events WHERE calls>0"), [(130, 2)])

    def test_codex_call_without_a_record_is_not_taken_for_one_of_a_later_turn(self):
        self.codex_file(1, codex_line(1, 100) + codex_line(2, 0, kind="task_started") + codex_record(3, "r", 100))
        self.read_codex()
        self.assertEqual(self.codex_total(), [(200, 2)])

    def test_codex_record_of_a_broken_off_turn_is_not_taken_by_the_next_turn(self):
        self.codex_file(1, codex_record(1, "r", 100) + codex_line(2, 0, kind="task_started") + codex_line(3, 100))
        self.read_codex()
        self.assertEqual(self.codex_total(), [(200, 2)])

    def test_codex_resumed_file_that_goes_to_zero_first(self):
        def bare(n, total):
            return json.dumps({"timestamp": "2026-12-01T01:00:%02dZ" % n, "ordinal": n, "type": "event_msg", "payload": {
                "type": "token_count", "info": {"total_token_usage": {"input_tokens": total}, "last_token_usage": None}}}) + "\n"

        self.codex_file(1, codex_line(1, 20) + codex_line(2, 100, 80))
        self.codex_file(2, bare(3, 0) + bare(4, 70))
        self.read_codex()
        self.assertEqual(self.codex_total(), [(170, 3)])

    def test_codex_copy_that_stops_at_the_record(self):
        path = self.codex_file(1, codex_record(1, "r", 100))
        self.read_codex()
        with path.open("a") as f:
            f.write(codex_line(2, 100))
        self.read_codex()
        copy = self.root / "c/archived_sessions" / path.name
        copy.parent.mkdir(parents=True)
        copy.write_text(codex_record(1, "r", 100))
        self.read_codex()
        self.assertEqual(self.codex_total(), [(100, 1)])

    def test_codex_record_after_its_token_count_in_one_file_and_before_it_in_the_next(self):
        self.codex_file(1, codex_line(1, 100) + codex_record(2, "r", 100))
        self.codex_file(2, codex_record(3, "r", 100) + codex_line(4, 100))
        self.read_codex()
        self.assertEqual(self.codex_total(), [(100, 1)])

    def test_codex_call_is_timed_by_its_record(self):
        self.codex_file(1, codex_record(1, "r", 100) + codex_line(9, 100) + codex_line(10, 130, 30))
        self.read_codex()
        self.assertEqual(self.rows("SELECT time % 60000 FROM events ORDER BY time"), [(1000,), (10000,)])

    def test_codex_service_tier_is_marked_like_claudes_speed(self):
        def tier(n, value):
            settings = dict({"model": "gpt-5"}, **({"service_tier": value} if value else {}))
            return codex_line(n, 0, kind="thread_settings_applied", thread_id=SID, thread_settings=settings)

        turn = json.dumps({"timestamp": "2026-12-01T01:00:00Z", "type": "turn_context",
                           "payload": {"model": "gpt-5", "effort": "high"}}) + "\n"
        path = self.codex_file(1, turn + codex_line(1, 100) + tier(2, "priority") + codex_line(3, 200, 100))
        self.read_codex()
        with path.open("a") as f:  # the tier outlasts the read
            f.write(codex_line(4, 300, 100) + tier(5, "flex") + codex_record(6, "r", 7) + tier(7, "ultrafast")
                    + codex_line(8, 400, 100) + tier(9, "default") + codex_line(10, 500, 100) + tier(11, None))
        self.read_codex()
        self.assertEqual([r[0] for r in self.rows("SELECT raw_model FROM events ORDER BY time")], [
            "gpt-5 (high)", "gpt-5 (high) [fast]", "gpt-5 (high) [fast]", "gpt-5 (high) [flex]", "gpt-5 (high) [ultrafast]",
            "gpt-5 (high)"])
        self.assertEqual(self.rows("SELECT DISTINCT model, fingerprint FROM events"), [("gpt-5", "gpt-5")])

    def test_codex_nothing_but_names_and_ids_leaves_the_log(self):
        turn = json.dumps({"timestamp": "2026-12-01T01:00:00Z", "type": "turn_context",
                           "payload": {"model": "/Users/someone/model", "effort": "see the notes"}}) + "\n"
        record = codex_record(1, "a sentence: from the log", 100, None).replace('"ordinal": 1', '"ordinal": "one two"')
        path = self.root / "c/sessions/rollout-my secret plan.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(turn + record + codex_line(2, 100).replace('"ordinal": 2', '"ordinal": "a b"')
                        + codex_record(3, "also a sentence", 7, None))
        self.read_codex()
        sent = json.dumps(self.rows("SELECT id, session, model, raw_model, fingerprint FROM events"))
        self.assertEqual(self.codex_total(), [(107, 2)])
        for word in ("secret", "sentence", "someone", "notes", "one two", "a b"):
            self.assertNotIn(word, sent)

    def test_codex_ids_of_real_logs_stay_as_they_are(self):
        second = "01900000-1111-7000-8000-000000004560"
        name = "rollout-2026-12-01T01-00-00-%s_%s" % (SID, second)
        path = self.root / ("c/sessions/%s.jsonl" % name)
        path.parent.mkdir(parents=True)
        path.write_text(codex_line(1, 100) + codex_record(2, "resp_0a1B-2c", 7))
        self.read_codex()
        self.assertEqual(self.rows("SELECT id FROM events ORDER BY id"), [
            ("codex:%s:%s:1" % (SID, name),), ("codex:%s:%s:resp_0a1B-2c" % (SID, name),)])

    def added(self, hour, tokens, n=1, model="gpt-5", run=False, written=0):
        """A row that was added for a log that was gone: see `codex._give_back`."""
        four = [tokens + written, 0, written, 0]
        key = "run:" + model if run else "t3:%s%s" % (
            hashlib.sha1(json.dumps(four).encode()).hexdigest()[:16], "-%d" % n if n > 1 else "")
        event_id = "codex:%s:%s" % (SID, key)
        db.insert_events(self.conn, [db.make_event(
            event_id, "codex", SID, "Codex", "openai", model, "turn",
            codex.iso_ms("2026-12-01T%02d:00:01Z" % hour), *four)])
        self.conn.commit()
        return event_id

    def restored(self, *calls, hour=1, before=0):
        """A log of the session, with calls of these sizes at the start of `hour`."""
        total, text = before, json.dumps({"type": "turn_context", "payload": {"model": "gpt-5"}}) + "\n"
        for n, tokens in enumerate(calls, 1):
            total += tokens
            text += codex_line(n, total, tokens).replace("T01:", "T%02d:" % hour)
        return self.codex_file(hour, text)

    def counted(self):
        return dict(self.rows("SELECT id, input + cache_write FROM events WHERE calls>0"))

    def test_codex_restored_log_takes_back_what_was_added_for_it(self):
        self.added(1, 11)
        path = self.restored(11)
        for _ in range(2):
            self.read_codex()
            self.assertEqual(self.codex_total(), [(11, 1)])
        self.assertEqual(sorted(v for _, v in self.rows("SELECT id, calls FROM events")), [0, 1])  # a zero for the hub
        dirty = self.rows()
        self.read_codex()
        self.assertEqual(self.rows(), dirty)
        with path.open("a") as f:
            f.write(codex_line(2, 18, 7))
        self.read_codex()
        self.assertEqual(self.codex_total(), [(18, 2)])

    def test_codex_restored_log_takes_back_one_row_for_each_of_its_calls(self):
        early, late = self.added(1, 11), self.added(5, 11, n=2)
        self.restored(11, hour=5, before=11)  # the session's second call
        self.read_codex()
        self.assertEqual(sorted(i for i in self.counted() if i in (early, late)), [early])
        self.assertEqual(self.codex_total(), [(22, 2)])
        self.restored(11, hour=1)
        self.read_codex()
        self.assertEqual(self.codex_total(), [(22, 2)])
        self.assertNotIn(early, self.counted())

    def test_codex_call_takes_back_no_second_row_later(self):
        first, second = self.added(1, 11), self.added(1, 11, n=2)
        path = self.restored(11)
        self.read_codex()
        with path.open("a") as f:
            f.write(codex_line(2, 16, 5))
        self.read_codex()
        self.assertEqual(len({first, second} & set(self.counted())), 1)
        self.assertEqual(self.codex_total(), [(27, 3)])

    def test_codex_log_of_part_of_a_session_takes_back_only_its_own_calls(self):
        kept = [self.added(1, 100), self.added(3, 40), self.added(1, 7, model="gpt-5-mini", run=True)]
        self.added(1, 30, written=4)  # counted when a cache write was still input too
        self.added(1, 500, run=True)
        record = codex_record(1, "r", 34).replace('"input_tokens": 34', '"input_tokens": 34, "cache_write_input_tokens": 4')
        line = codex_line(2, 34).replace('"input_tokens": 34', '"input_tokens": 34, "cache_write_input_tokens": 4')
        turn = json.dumps({"type": "turn_context", "payload": {"model": "gpt-5"}}) + "\n"
        self.codex_file(1, turn + record + line)
        self.read_codex()
        self.assertEqual(sorted(i for i in self.counted() if ":t3:" in i or ":run:" in i), sorted(kept))

    def test_codex_added_rows_go_in_the_transaction_that_records_the_reading(self):
        self.read_codex()
        self.added(1, 11)
        self.restored(11)
        for n in range(100):  # what was read is committed on the way as well
            other = SID[:-3] + "%03d" % n
            self.codex_session(2, other, codex_meta(other) + codex_line(1, 1))
        kept = codex.meta_set_json

        def killed(conn, key, value):
            if key == "codex_extra_excluded_v1":  # written after the last file
                raise RuntimeError("killed")
            kept(conn, key, value)

        with mock.patch.object(codex, "meta_set_json", killed), redirect_stdout(io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(AssertionError):
                self.read_codex()
        self.read_codex()
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls) FROM events WHERE session='%s'" % SID), [(11, 1)])

    def test_codex_log_read_before_added_rows_were_taken_back(self):
        # A restored log the version before this one has read: its file will not be read again.
        db.insert_events(self.conn, [db.make_event(
            "codex:%s:rollout-2026-12-01T01-00-00-%s:1" % (SID, SID), "codex", SID, "Codex", "openai", "gpt-5", "turn",
            codex.iso_ms("2026-12-01T01:00:01Z"), 11, 0, 0, 0)])
        self.added(1, 11)
        for _ in range(2):
            self.read_codex()
            self.assertEqual(self.codex_total(), [(11, 1)])

    def test_codex_cache_writes_are_not_input_as_well(self):
        usage = {"input_tokens": 29205, "cached_input_tokens": 0, "cache_write_input_tokens": 29202, "output_tokens": 5}
        self.codex_file(1, json.dumps({"timestamp": "2026-12-01T01:00:00Z", "ordinal": 1, "type": "event_msg", "payload": {
            "type": "token_count", "info": {"total_token_usage": usage, "last_token_usage": usage}}}) + "\n")
        self.read_codex()
        path = self.root / "t3/usage/codex-samples/x/s.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"type": "token_usage_record", "timestamp": "2026-12-01T01:00:00Z",
                                    "payload": {"response_id": "r", "usage": usage}}) + "\n")
        with mock.patch.object(codex, "t3_userdata_dirs", return_value=[self.root / "t3"]):
            self.run_reader(codex._ingest_t3_samples)
        self.assertEqual(self.rows("SELECT input, cache_write FROM events"), [(3, 29202)] * 2)

    def test_codex_logs_read_by_the_reader_before_this_one(self):
        """What it left: rows that stopped where the total started again, copies in a fork, and its own marks."""
        gone = self.codex_file(1, codex_line(1, 100))
        here = self.codex_file(2, codex_line(1, 300, 200) + codex_line(2, 40) + codex_line(3, 90, 50))
        old = lambda stamp, ordinal, tokens: db.make_event(
            "codex:%s:rollout-2026-12-01T0%d-00-00-%s:%d" % (SID, stamp, SID, ordinal), "codex", SID, "Codex", "openai",
            "unknown", "turn", codex.iso_ms("2026-12-01T01:00:%02dZ" % ordinal), tokens, 0, 0, 0, fingerprint="unknown")
        # The third line of the later file stands for a row that no longer counts.
        db.insert_events(self.conn, [old(1, 1, 100), old(2, 1, 200), old(2, 9, 7)])
        self.conn.execute("UPDATE events SET dirty=0")
        st = here.stat()
        db.meta_set_json(self.conn, "codex_file_v4:" + str(here), {"offset": st.st_size, "line": 3, "mtime": st.st_mtime_ns})
        db.meta_set_json(self.conn, "codex_sess_v2:" + SID, [300, 0, 0, 0])
        self.conn.commit()
        gone.unlink()
        self.read_codex()
        self.assertEqual([r[1:] for r in self.rows()], [
            (100, 1, 0),  # its file is gone
            (200, 1, 0),  # read again, the same
            (40, 1, 1), (50, 1, 1),  # were missing
            (0, 0, 1),  # no longer counts
        ])

    def test_t3_sample_without_usage_is_no_call(self):
        path = self.root / "t3/usage/codex-samples/x/s.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("".join(json.dumps({"type": "token_usage_record", "timestamp": "2026-12-01T01:00:00Z", "payload": {
            "response_id": "r%d" % n, "usage": {"input_tokens": n}}}) + "\n" for n in (0, 5)))
        with mock.patch.object(codex, "t3_userdata_dirs", return_value=[self.root / "t3"]):
            self.run_reader(codex._ingest_t3_samples)
        self.assertEqual(self.rows("SELECT id, input FROM events"), [("codex:sample:r5", 5)])

    def test_codex_session_that_turns_out_to_be_excluded(self):
        self.codex_file(1, codex_line(1, 100))
        self.read_codex()
        with closing(sqlite3.connect(self.root / "c/state_5.sqlite")) as src, src:
            src.execute("CREATE TABLE threads (id, title, originator, cwd)")
            src.execute("INSERT INTO threads VALUES (?, '', 'ds-bot', '/p')", (SID,))
        self.read_codex()
        self.assertEqual(self.rows("SELECT input, calls FROM events"), [(0, 0)])

    def test_codex_rewrite_that_is_interrupted(self):
        first = self.codex_file(1, codex_line(1, 100))
        for n in range(105):
            other = first.with_name("rollout-2026-12-02T01-00-00-01900000-0000-7000-8000-%012d.jsonl" % n)
            other.write_text(codex_line(1, 1))
        last = self.codex_file(9, codex_line(5, 400, 300))
        last = last.rename(last.with_name(last.name.replace("12-01T09", "12-03T09")))
        self.read_codex()
        first.write_text(codex_line(1, 90))
        for path in first.parent.glob("*-0000-*"):
            path.write_text(codex_line(1, 1) + codex_line(2, 2, 1))
        seen, real = [], codex._session_id_from_path

        def stop(path):
            seen.append(path)
            if seen.count(last) == 2:  # the first time is the look for rewritten files
                raise RuntimeError("stopped")
            return real(path)

        with mock.patch.object(codex, "_session_id_from_path", stop), self.assertRaises(RuntimeError):
            db.keep_rows(self.conn)
            codex.ingest(self.conn, codex_root=self.root / "c")
        self.conn.rollback()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM events WHERE calls=0"), [(1,)])  # it did stop in between
        self.read_codex()
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls) FROM events"), [(90 + 300 + 210, 212)])

    @unittest.skipUnless(codex._stdlib_zstd, "needs compression.zstd")
    def test_codex_archive_repaired_after_a_later_file(self):
        whole = codex._stdlib_zstd.compress((codex_line(1, 100) + codex_line(2, 300, 200)).encode())
        self.codex_file(1, whole[: len(whole) // 2], ".zst")
        self.codex_file(2, codex_line(3, 600, 300))
        self.read_codex()
        self.assertEqual(self.rows(), [])
        self.codex_file(1, whole, ".zst")
        self.read_codex()
        self.assertEqual(self.rows("SELECT input FROM events ORDER BY id"), [(100,), (200,), (300,)])

    @unittest.skipUnless(codex._stdlib_zstd, "needs compression.zstd")
    def test_codex_archive_damaged_for_good_holds_nothing_up(self):
        self.codex_file(1, b"not an archive", ".zst")
        self.codex_file(2, codex_line(3, 600, 300))
        self.read_codex()
        self.assertEqual(self.rows(), [])
        with mock.patch.object(codex.time, "time", return_value=time.time() + 90_000):
            self.read_codex()
        self.assertEqual(self.rows("SELECT input FROM events"), [(300,)])
        self.codex_file(1, codex._stdlib_zstd.compress((codex_line(1, 100) + codex_line(2, 300, 200)).encode()), ".zst")
        self.read_codex()
        self.assertEqual(self.rows("SELECT input FROM events ORDER BY id"), [(100,), (200,), (300,)])

    def test_codex_speed_does_not_depend_on_when_it_is_read(self):
        def line(at, typ, **payload):
            return json.dumps({"timestamp": "2026-12-01T01:00:%02dZ" % at, "ordinal": at, "type": typ, "payload": payload},
                              separators=(",", ":")) + "\n"

        def call(at):
            return [line(at, "response_item", type="message", role="user"),
                    line(at + 4, "event_msg", type="item_completed", item={"type": "Reasoning"}, started_at_ms=codex.iso_ms("2026-12-01T01:00:%02dZ" % (at + 1))),
                    line(at + 5, "response_item", type="function_call"),
                    line(at + 8, "response_item", type="function_call_output"),
                    codex_line(at + 9, at * 100 + 100, 100)]

        path = self.codex_file(1, "")
        text = ""
        for part in call(1) + call(11) + call(21):
            text += part
            path.write_text(text)
            self.read_codex()
        in_steps = self.rows("SELECT id, duration_ms, ttft_ms FROM events ORDER BY id")
        self.conn.executescript("DELETE FROM events; DELETE FROM meta WHERE k LIKE 'codex%'")
        self.read_codex()
        self.assertEqual(in_steps, self.rows("SELECT id, duration_ms, ttft_ms FROM events ORDER BY id"))
        self.assertEqual([r[1:] for r in in_steps], [(5000, 1000)] * 3)

    def claude_logs(self, **files):
        root = self.root / "claude"
        shutil.rmtree(root, ignore_errors=True)
        for name, lines in files.items():
            (root / "p").mkdir(parents=True, exist_ok=True)
            (root / "p" / (name + ".jsonl")).write_text("".join(json.dumps(line) + "\n" for line in lines))
        return root

    def claude_rows(self, root):
        self.run_reader(lambda conn: claude.ingest(conn, root))
        return self.rows("SELECT id, session, (time - %d) / 1000, input, output, calls FROM events ORDER BY id" % CLAUDE_T)

    def test_a_claude_call_stays_with_the_session_that_made_it(self):
        """Session p asks at second 1 and gets its answer in two blocks, at 5 and 9. Session a goes on from p, b from a, and
        both begin with a copy of p. Then b makes a call of its own. 10+20 tokens in p, 7+3 in b, none in a."""
        ask = {"type": "api-request", "id": "r", "sessionId": "p", "timestamp": claude_time(1)}
        own = [ask, answer("m", "p", 5, 10, 20, requestRef="r"), answer("m", "p", 9, 10, 20, requestRef="r")]
        copy = lambda session, of: [answer("m", session, at, 10, 20, requestRef="r", forkedFrom={"sessionId": of}) for at in (5, 9)]
        logs = {"p": own, "a": copy("a", "p"), "b": copy("b", "a") + [
            dict(ask, id="r2", sessionId="b", timestamp=claude_time(20)), answer("n", "b", 25, 7, 3, requestRef="r2")]}
        expected = [("claude:m", "p", 5, 10, 20, 1), ("claude:n", "b", 25, 7, 3, 1)]
        for order in itertools.permutations(logs):  # which file is read first is up to its name
            with self.subTest(order=order):
                self.conn.executescript("DELETE FROM events; DELETE FROM meta")
                root = self.claude_logs(**{"%d%s" % (n, name): logs[name] for n, name in enumerate(order)})
                self.assertEqual(self.claude_rows(root), expected)
                self.assertEqual(self.claude_rows(root), expected)
            with self.subTest(one_file_a_run=order):
                self.conn.executescript("DELETE FROM events; DELETE FROM meta")
                for n in range(1, 4):
                    found = self.claude_rows(self.claude_logs(**{name: logs[name] for name in order[:n]}))
                self.assertEqual(found, expected)

    def test_claude_rows_from_before_are_put_right_in_place(self):
        ask = {"type": "api-request", "id": "r", "sessionId": "p", "timestamp": claude_time(1)}
        root = self.claude_logs(p=[ask, answer("m", "p", 5, 10, 20, requestRef="r")],
                                q=[answer("m", "child", 5, 10, 20, requestRef="r", forkedFrom={"sessionId": "p"})])
        old = lambda key, output: db.make_event("claude:" + key, "claude", "child", "Claude Code", "anthropic", "claude-opus-5-6",
                                                "turn", CLAUDE_T + 9000, 10, 0, 0, output)
        db.insert_events(self.conn, [old("m", 20), old("gone", 5)])  # the log of the second one is no longer there
        self.conn.execute("UPDATE events SET dirty=0")
        self.conn.commit()
        self.assertEqual(self.claude_rows(root), [("claude:gone", "child", 9, 10, 5, 1), ("claude:m", "p", 5, 10, 20, 1)])
        self.assertEqual(self.rows("SELECT id, dirty FROM events ORDER BY id"), [("claude:gone", 0), ("claude:m", 1)])
        self.conn.execute("UPDATE events SET dirty=0")
        self.conn.commit()
        self.claude_rows(root)
        self.assertEqual(self.rows("SELECT SUM(dirty) FROM events"), [(0,)])  # a second run has nothing to say

    def test_an_older_part_of_a_claude_answer_never_replaces_the_whole(self):
        """10+5 is the whole answer, 10+2 is what was written while it was still coming."""
        whole, part = answer("m", "s", 9, 10, 5), answer("m", "s", 5, 10, 2)
        for logs in ({"a": [whole], "b": [part]}, {"a": [part], "b": [whole]}, {"a": [whole, part]}, {"a": [part, whole]}):
            with self.subTest(logs=logs):
                self.conn.executescript("DELETE FROM events; DELETE FROM meta")
                self.assertEqual(self.claude_rows(self.claude_logs(**logs)), [("claude:m", "s", 5, 10, 5, 1)])

    def test_the_extra_runs_of_a_claude_call_go_where_it_goes(self):
        """The copy tells of the advisor (30+4), the session's own first block does not yet."""
        parts = {"iterations": [{"type": "message"}, {"type": "advisor_message", "model": "claude-fable-5-2", "input_tokens": 30, "output_tokens": 4}]}
        ask = {"type": "api-request", "id": "r", "sessionId": "p", "timestamp": claude_time(1)}
        own = [ask, answer("m", "p", 5, 10, 2, requestRef="r")]
        copy = [answer("m", "child", 5, 10, 2, requestRef="r", forkedFrom={"sessionId": "x"}),
                answer("m", "child", 9, 10, 20, requestRef="r", forkedFrom={"sessionId": "x"}, usage=parts)]
        expected = [("claude:m", "p", 5, 10, 20, 1), ("claude:m:1", "p", 5, 30, 4, 1)]
        for logs in ({"a": own, "b": copy}, {"a": copy, "b": own}):
            self.conn.executescript("DELETE FROM events; DELETE FROM meta")
            self.assertEqual(self.claude_rows(self.claude_logs(**logs)), expected)

    def test_a_claude_copy_whose_original_is_gone_counts_for_the_session_it_names(self):
        root = self.claude_logs(a=[answer("m", "child", 5, 10, 20, requestRef="r", forkedFrom={"sessionId": "p"})])
        self.assertEqual(self.claude_rows(root), [("claude:m", "p", 5, 10, 20, 1)])

    def test_a_claude_fork_of_a_fork_leads_to_the_first_one_that_is_named(self):
        """The log of a is gone. z went on from a, and b and c from z. Their names say nothing of the order."""
        copy = lambda session, of: [answer("m", session, 5, 10, 20, forkedFrom={"sessionId": of})]
        for a, z in (("a", "z"), ("z", "a")):
            logs = {"1": copy(z, a), "2": copy("b", z), "3": copy("c", z)}
            for order in itertools.permutations(logs):
                self.conn.executescript("DELETE FROM events; DELETE FROM meta")
                for n in range(1, 4):  # one more file in each run
                    found = self.claude_rows(self.claude_logs(**{name: logs[name] for name in order[:n]}))
                self.assertEqual(found, [("claude:m", a, 5, 10, 20, 1)], order)

    def test_claude_logs_are_read_again_after_an_older_version_ran(self):
        """The version before this one kept its place under claude_file_v3 and let the copy it read last win."""
        ask = {"type": "api-request", "id": "r", "sessionId": "p", "timestamp": claude_time(1)}
        root = self.claude_logs(p=[ask, answer("m", "p", 5, 10, 20, requestRef="r")],
                                q=[answer("m", "child", 9, 4, 0, requestRef="r", forkedFrom={"sessionId": "p"})])

        def old(n):
            with self.conn:
                self.conn.execute("INSERT OR REPLACE INTO meta VALUES ('claude_file_v3:q', ?)", ('{"offset": %d}' % n,))

        old(1)
        right = [("claude:m", "p", 5, 10, 20, 1)]
        self.assertEqual(self.claude_rows(root), right)
        for n in (2, 3):
            self.conn.execute("UPDATE events SET session='child', time=time+4000, input=4, output=0")
            old(n)
            self.assertEqual(self.claude_rows(root), right)
        self.conn.execute("UPDATE events SET input=5")
        self.conn.commit()
        self.assertEqual(self.claude_rows(root)[0][3], 5)  # nothing is read again without need

    def test_claude_copy_without_times_does_not_wipe_them(self):
        def answer(ref, output=9):
            return json.dumps({"type": "assistant", "sessionId": "s", "requestRef": ref, "apiBlockIndex": 0, "thinkingDurationMs": 3000,
                               "timestamp": "2026-12-01T01:00:05Z", "message": {
                                   "id": "m", "model": "claude-opus-5-6", "usage": {"input_tokens": 1, "output_tokens": output}}}) + "\n"

        logs = self.root / "claude" / "p"
        logs.mkdir(parents=True)
        (logs / "a.jsonl").write_text(json.dumps({"type": "api-request", "id": "r", "timestamp": "2026-12-01T01:00:00Z"}) + "\n" + answer("r"))
        for name in ("b", "c"):
            (logs / (name + ".jsonl")).write_text(answer("r"))
            claude.ingest(self.conn, logs.parent)
            self.assertEqual(self.rows("SELECT duration_ms, ttft_ms FROM events"), [(5000, 2000)])
        (logs / "d.jsonl").write_text(answer("r", 10))
        claude.ingest(self.conn, logs.parent)
        self.assertEqual(self.rows("SELECT output, duration_ms, ttft_ms FROM events"), [(10, None, None)])

    def test_codex_title_is_never_the_first_message(self):
        home = self.root / "c"
        home.mkdir()
        with closing(sqlite3.connect(home / "state_5.sqlite")) as src:
            src.execute("CREATE TABLE threads (id, title, name, first_user_message, cwd)")
            src.executemany("INSERT INTO threads VALUES (?,?,?,?,'/p')", [
                ("1", "please fix my private thing", None, "please fix my private thing"),
                ("2", "please fix my private thing and", "", " please fix my private thing and more"),
                ("3", "please fix it", "Fix it", "please fix it"), ("4", "Tidy the parser", None, "clean this up"), ("5", "odd", None, "")])
            src.commit()
        self.read_codex()
        self.assertEqual(self.rows("SELECT id, title FROM sessions ORDER BY id"), [("1", ""), ("2", ""), ("3", "Fix it"), ("4", ""), ("5", "")])

    @unittest.skipIf(collect is None, "needs flock")
    def test_row_that_moves_to_another_month_leaves_the_old_file(self):
        out, dec, nov = self.root / "out", 1796083200000, 1796083200000 - 86_400_000
        def read(conn):  # drops them and reads them again, as many readers do
            conn.execute("DELETE FROM events")
            db.insert_events(conn, [self.event("e", tokens, ms=ms), self.event("f", tokens, ms=ms)])

        for ms, tokens, expected in ((dec, 100, {"2026-12": 2}), (nov, 400, {"2026-11": 2, "2026-12": 0})):
            with mock.patch.object(ingest, "INGESTORS", (("r", read),)), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(collect.main(["--out", str(out)]), 0)
            files = {p.name[:7]: len(collect.gzip.decompress(p.read_bytes()).splitlines()) for p in out.glob("*.gz")}
            self.assertEqual(files, expected)

    def test_a_title_is_looked_through_before_it_is_cut(self):
        key = "A1b2C3d4" * 5
        for title, kept in (("x" * 60 + " " + key, ""), ("y" * 75 + " password: hunter2", ""), ("z " * 60, ("z " * 60).strip()[:80])):
            self.assertEqual(db.clip(title), kept)

    def test_saving_a_price_unchanged_changes_no_cost(self):
        saved = {}
        with mock.patch.object(config, "USER_PRICES_PATH", self.root / "prices.local.json"):
            self.addCleanup(setattr, config, "_PRICES_SIG", None)
            for model in ("gpt-6.3-astra", "claude-haiku-5-5", "claude-opus-5-5"):
                before = dict(config.get_prices()["models"][model])
                config.save_model_price({"model": model, **{k: before[k] for k in ("input", "output", "cache_read", "cache_write")}})
                self.assertEqual(config.get_prices()["models"][model], before)
                saved[model] = before
            before = config.price_for("openai/gpt-5.5", 1)
            config.save_model_price({"model": "openai/gpt-5.5", **{k: config.price_for("openai/gpt-5.5")[k] for k in ("input", "output", "cache_read", "cache_write")}})
            self.assertEqual(config.price_for("openai/gpt-5.5", 1), before)
            haiku = saved["claude-haiku-5-5"]
            said = config.save_model_price({"model": "claude-haiku-5-5", **{k: haiku[k] * 2 for k in ("input", "output", "cache_read", "cache_write")}})
            over, now = haiku["long"][0]["over"], config.price_for("claude-haiku-5-5")
            self.assertEqual(said["rates"]["cache_write_1h"], now["cache_write_1h"])
            self.assertAlmostEqual(now["cache_write_1h"], haiku["cache_write_1h"] * 2)
            self.assertAlmostEqual(config.price_for("claude-haiku-5-5", over)["output"], haiku["output"] * 2)
            self.assertAlmostEqual(config.price_for("claude-haiku-5-5", over + 1)["output"], haiku["long"][0]["output"] * 2)
        config._PRICES_SIG = None
        config._PRICE_CACHE.clear()


if __name__ == "__main__":
    unittest.main()
