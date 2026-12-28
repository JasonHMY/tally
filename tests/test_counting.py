"""Nothing lost and nothing twice, whatever happens to the logs between two runs."""

import io
import json
import os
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

SID = "01a268a8-b67d-73f3-b883-be8cc9ea4559"
T0 = 1765000000000


def claude_line(key, tokens):
    return json.dumps({"type": "assistant", "sessionId": "s", "timestamp": "2026-12-01T01:00:00Z", "message": {
        "id": key, "model": "claude-opus-5-6", "usage": {"input_tokens": tokens, "output_tokens": 0}}}) + "\n"


def codex_line(ordinal, total, last=None, kind="token_count", **more):
    info = {"total_token_usage": {"input_tokens": total}, "last_token_usage": {"input_tokens": last or total}}
    return json.dumps({"timestamp": "2026-12-01T01:00:%02dZ" % ordinal, "ordinal": ordinal, "type": "event_msg",
                       "payload": dict({"type": kind}, **({"info": info} if kind == "token_count" else more))}) + "\n"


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
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls), COUNT(*) FROM events"), [(1050, 3, 4)])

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
            other = first.with_name("rollout-2026-12-02T01-00-00-01a268a8-0000-73f3-b883-%012d.jsonl" % n)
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
        self.assertEqual(self.rows("SELECT SUM(input), SUM(calls) FROM events"), [(90 + 310 + 210, 212)])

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
            now = config.get_prices()["models"]["claude-haiku-5-5"]
            self.assertEqual(said["rates"]["cache_write_1h"], now["cache_write_1h"])
            self.assertAlmostEqual(now["cache_write_1h"], haiku["cache_write_1h"] * 2)
            self.assertAlmostEqual(now["long"]["output"], haiku["long"]["output"] * 2)
            self.assertEqual(now["long"]["over"], haiku["long"]["over"])
        config._PRICES_SIG = None
        config._PRICE_CACHE.clear()


if __name__ == "__main__":
    unittest.main()
