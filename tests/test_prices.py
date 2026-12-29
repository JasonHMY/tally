"""The money: what the official price list would charge for each call. Every number here is worked out by hand."""

import datetime as dt
import importlib.util
import io
import itertools
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from tally import analytics, config, db, hub
from tally.ingest import claude

M = 1_000_000


def at(*utc):
    return int(dt.datetime(*utc, tzinfo=dt.timezone.utc).timestamp() * 1000)


def event(name, model, ms, inp=0, cache_read=0, cache_write=0, output=0, write_1h=0, raw=None, source="claude",
          kind="turn"):
    return db.make_event(name, source, "s", "Tool", "anthropic", model, kind, ms, inp, cache_read, cache_write,
                         output, write_1h, raw_model=raw)


class Money(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        db.init_db(self.root / "t.db")
        self.conn = db.open_db(self.root / "t.db")
        self.addCleanup(self.conn.close)

    def check(self, *calls):
        """(event, dollars) pairs: each call costs that much wherever the page adds it up."""
        for name, value in (("time.time", at(2027, 6, 1) / 1000),  # some calls are dated after today
                            ("tally.analytics.zone_now", dt.datetime(2027, 6, 1))):
            later = mock.patch(name, return_value=value)
            later.start()
            self.addCleanup(later.stop)
        db.insert_events(self.conn, [call for call, _ in calls])
        want = {call[0]: money for call, money in calls}
        total = sum(want.values())
        query = {"range": ["all"]}
        rows = analytics.build_calls(self.conn, dict(query, sort=["cost"]))["rows"]
        self.assertEqual([want[r["id"]] for r in rows], sorted(want.values(), reverse=True))
        for row in rows:
            self.assertAlmostEqual(row["cost"], want[row["id"]], places=6, msg=row["id"])
        turns = analytics.build_session(self.conn, {"id": ["s"]})["turns"]
        for turn in turns:
            self.assertAlmostEqual(turn["cost"], want[turn["id"]], places=6, msg=turn["id"])
        overview = analytics.build_overview(self.conn, query)
        self.assertAlmostEqual(overview["totals"]["cost"], total, places=4)
        self.assertAlmostEqual(sum(sum(b["cost_by_model"].values()) for b in overview["buckets"]), total, places=4)


class TestSteps(Money):
    def test_every_step_of_a_long_prompt(self):
        ms = at(2026, 12, 1)
        self.check(
            (event("haiku-at", "claude-haiku-5-5", ms, 100_000), 0.01),
            (event("haiku-over", "claude-haiku-5-5", ms + 1, 100_001), 0.0500005),
            # xAI: from 200,000 on, the others: over 200,000
            (event("grok-under", "grok-4.5", ms + 2, 199_999), 0.399998),
            (event("grok-at", "grok-4.5", ms + 3, 200_000), 0.8),
            (event("gemini-at", "gemini-3.1-pro", ms + 4, 200_000, output=1000), 0.4 + 0.012),
            (event("gemini-over", "gemini-3.1-pro", ms + 5, 200_001, output=1000), 0.800004 + 0.018),
            (event("pro25-over", "gemini-2.5-pro", ms + 6, 300_000), 0.75),
            (event("m3-at", "MiniMax-M3", ms + 7, 512_000), 0.1536),
            (event("m3-over", "MiniMax-M3", ms + 8, 512_001), 0.3072006),
        )

    def test_three_steps_in_yuan(self):
        ms, yuan = at(2026, 12, 28, 2), 6.7017  # what was announced for that day, which stays its rate
        self.check(
            (event("first", "doubao-seed-2.0-pro", ms, 32_000), 32_000 * 3.2 / M / yuan),
            (event("second", "doubao-seed-2.0-pro", ms + 1, 32_001), 32_001 * 4.8 / M / yuan),
            (event("third", "doubao-seed-2.0-pro", ms + 2, 128_001, output=M), (128_001 * 9.6 + 48 * M) / M / yuan),
        )
        with mock.patch("time.time", return_value=ms / 1000):
            rates = config.model_rates("doubao-seed-2.0-pro")
        self.assertAlmostEqual(rates["input"], 3.2 / yuan, places=6)
        self.assertEqual((rates["fx"]["currency"], rates["fx"]["per_usd"], rates["fx"]["date"]), ("CNY", yuan, "2026-12-28"))
        self.assertNotIn("fx", config.model_rates("claude-opus-5-5"))


    def test_a_whole_session_is_not_one_long_prompt(self):
        """Two calls of 150,000 written as one total: nobody knows the size of either, so the base price, marked."""
        ms = at(2026, 12, 1)
        self.check(
            (event("total", "gpt-6.3-astra", ms, 300_000, kind="session"), 2.4),
            (event("small-total", "gpt-6.3-astra", ms + 1, 200_000, kind="session"), 1.6),
            (event("call", "gpt-6.3-astra", ms + 2, 272_001), 4.352016),
        )
        marks = {r["id"]: r["estimated"] for r in analytics.build_calls(self.conn, {"range": ["all"]})["rows"]}
        self.assertEqual(marks, {"total": True, "small-total": False, "call": False})


class TestToolsOwnPrice(Money):
    def test_the_split_of_a_told_price_is_marked_as_worked_out(self):
        db.insert_events(self.conn, [event("mine", "claude-opus-5-5", at(2026, 12, 1), M)])
        self.assertFalse(analytics.build_overview(self.conn, {"range": ["all"]})["totals"]["cost_parts_estimated"])
        told = db.make_event("told", "grokbot", "s", "Tool", "xai", "grok-4.6", "turn", at(2026, 12, 1), 10, 0, 0, 10,
                             reported_cost=1.0)
        db.insert_events(self.conn, [told])
        self.assertTrue(analytics.build_overview(self.conn, {"range": ["all"]})["totals"]["cost_parts_estimated"])


class TestSpeed(Money):
    def test_fast_calls_cost_the_fast_price(self):
        ms = at(2026, 12, 1)
        self.check(
            # input 8, 5-minute write none, 1-hour write 16, read 0.4, output 40
            (event("opus-fast", "claude-opus-5-5", ms, M, M, M, M, M, raw="claude-opus-5-5 (high) [fast]"), 8 + 16 + 0.4 + 40),
            (event("opus", "claude-opus-5-5", ms + 1, M, M, M, M, M, raw="claude-opus-5-5 (high)"), 4 + 8 + 0.2 + 20),
            (event("opus48", "claude-opus-4-8", ms + 2, M, raw="claude-opus-4-8 [fast]"), 10),
            (event("opus46", "claude-opus-4-6", ms + 3, M, raw="claude-opus-4-6 [fast]"), 30),
            # gpt-5.5: 2.5 times, but not for a long prompt
            (event("gpt55", "gpt-5.5", ms + 4, 100_000, output=10_000, raw="gpt-5.5 [fast]"), 1.25 + 0.75),
            (event("gpt55-long", "gpt-5.5", ms + 5, 300_000, raw="gpt-5.5 [fast]"), 3.0),
            # a tool that writes the speed into the name of the model
            (event("named", "gpt-6-sol-xhigh-fast", ms + 6, 100_000), 0.4),
            (event("foundry", "claude-opus-5-5-fast", ms + 7, 100_000), 0.8),
            (event("ultra", "gpt-6.2-astra", ms + 8, 100_000, raw="gpt-6.2-astra [ultrafast]"), 2.4),
            (event("ultra-later", "gpt-6.2-astra", at(2027, 3, 1, 8), 100_000, raw="gpt-6.2-astra [ultrafast]"), 4.8),
            # no fast price is offered: the call ran at the standard one
            (event("none", "claude-haiku-4-5", ms + 9, M, raw="claude-haiku-4-5 [fast]"), 1),
        )

    def test_flex_calls_cost_half(self):
        ms = at(2026, 12, 1)
        self.check(
            (event("flex", "gpt-5.6-sol", ms, 100_000, output=10_000, raw="gpt-5.6-sol (high) [flex]"), 0.25 + 0.15),
            (event("flex-long", "gpt-5.6-sol", ms + 1, 300_000, raw="gpt-5.6-sol [flex]"), 1.5),
            # this one has no flex price: the call ran at the standard one
            (event("none", "gpt-6.2-sol", ms + 2, 100_000, raw="gpt-6.2-sol [flex]"), 0.2),
        )

    def test_the_speed_claude_code_writes_is_charged(self):
        logs = self.root / "projects/p"
        logs.mkdir(parents=True)
        line = {"type": "assistant", "sessionId": "s", "timestamp": "2026-12-01T00:00:00Z", "effort": "high",
                "message": {"id": "m1", "model": "claude-opus-5-5",
                            "usage": {"input_tokens": M, "output_tokens": M, "speed": "fast"}}}
        (logs / "s.jsonl").write_text(json.dumps(line) + "\n")
        claude.ingest(self.conn, logs.parent)
        self.assertAlmostEqual(analytics.build_overview(self.conn, {"range": ["all"]})["totals"]["cost"], 8 + 40)


class TestDates(Money):
    def test_a_call_costs_what_held_at_its_time(self):
        self.check(
            # the introductory price of Gemini 3.8 Flash ends with 2026, Pacific time
            (event("flash-2026", "gemini-3.8-flash", at(2027, 1, 1, 7, 59), M), 0.75),
            (event("flash-2027", "gemini-3.8-flash", at(2027, 1, 1, 8), M), 1.5),
            # Sonnet 5.5 reads of the cache: 0.20, from 7 October 0.10
            (event("read-before", "claude-sonnet-5-5", at(2026, 10, 6), cache_read=M), 0.2),
            (event("read-after", "claude-sonnet-5-5", at(2026, 10, 8), cache_read=M), 0.1),
            # Gemini 4 charges 1.25 times input for writing the cache from 12 January 2027
            (event("write-before", "gemini-4-neon", at(2027, 1, 11), cache_write=M), 3.0),
            (event("write-after", "gemini-4-neon", at(2027, 1, 13), cache_write=M), 3.75),
        )

    def test_deepseek_off_the_peak(self):
        # peak: Monday to Friday, 01-04 and 06-10 UTC, but no Chinese public holiday
        self.check(
            (event("peak", "deepseek-v4.1-flash", at(2026, 12, 21, 1), M), 0.3),
            (event("noon", "deepseek-v4.1-flash", at(2026, 12, 21, 4), M), 0.15),
            (event("morning", "deepseek-v4.1-flash", at(2026, 12, 21, 9, 59), M), 0.3000),
            (event("evening", "deepseek-v4.1-flash", at(2026, 12, 21, 10), M), 0.15),
            (event("saturday", "deepseek-v4.1-flash", at(2026, 12, 26, 2), M), 0.15),
            (event("holiday", "deepseek-v4.1-flash", at(2026, 10, 1, 2), M), 0.15),
            # before 16 August 2026 there was no cheaper time, and V4 Pro cost less
            (event("old", "deepseek-v4-pro", at(2026, 8, 3, 12), M), 0.435),
            (event("pro-off", "deepseek-v4-pro", at(2026, 12, 21, 12), M), 0.66),
        )

    def test_the_hours_of_the_hub_give_the_same_money(self):
        """The hub adds up hours: speed, the date and the time of day must survive that."""
        calls = [
            event("a", "claude-opus-5-5", at(2026, 12, 21, 1, 30), M, raw="claude-opus-5-5 [fast]"),
            event("b", "claude-opus-5-5", at(2026, 12, 21, 1, 40), M),
            event("c", "deepseek-v4.1-flash", at(2026, 12, 21, 1, 30), M),
            event("d", "deepseek-v4.1-flash", at(2026, 12, 21, 12, 30), M),
            event("e", "claude-sonnet-5-5", at(2026, 10, 6), cache_read=M),
            event("f", "claude-sonnet-5-5", at(2026, 10, 8), cache_read=M),
            event("g", "grok-4.5", at(2026, 12, 1), 200_000),
            event("h", "grok-4.5", at(2026, 12, 1, 0, 1), 199_999),
        ]
        want = 8 + 4 + 0.3 + 0.15 + 0.2 + 0.1 + 0.8 + 0.399998
        from tally import hub
        with mock.patch.dict(config.CONFIG, {"timezone": "UTC"}):
            db.insert_events(self.conn, calls)
            self.conn.execute("CREATE TABLE hourly AS " + hub.hourly_sql(), (0, 0))
            hub.refresh_hours(self.conn, {call[9] // 3_600_000 * 3_600_000 for call in calls})
            for hourly in (False, True):
                got = analytics.build_overview(self.conn, {"range": ["all"]}, hourly=hourly)["totals"]["cost"]
                self.assertAlmostEqual(got, want, places=5, msg=hourly)


class TestCacheWrites(Money):
    def test_a_write_without_its_own_price_is_input(self):
        ms = at(2026, 12, 1)
        self.check(
            (event("gpt54", "gpt-5.4", ms, cache_write=100_000), 0.25),
            (event("kimi-1h", "kimi-k3.1-pro", ms + 1, cache_write=M, write_1h=M), 4.0),
            (event("kimi-5m", "k3.1-pro", ms + 2, cache_write=M), 2.0),
            (event("qwen", "qwen3.7-max", ms + 3, cache_read=M, cache_write=M), 0.25 + 3.125),  # explicit cache
        )


class TestNames(unittest.TestCase):
    def price(self, name):
        """The price a row gets: its model is what canonical_model makes of the name."""
        found = config.price_for(config.canonical_model(name), at=at(2026, 12, 28))
        return (found["input"], found["output"]) if found else None

    def test_a_name_gets_its_own_price_and_no_other(self):
        for name, want in (
            ("composer-2.5", (0.5, 2.5)), ("composer-2.5-fast", (3, 15)), ("Composer-2.5", (0.5, 2.5)),
            ("gpt-5.4", (2.5, 15)), ("gpt-5.4-mini", (0.75, 4.5)), ("gpt-5-mini-2025-08-07", (0.25, 2)),
            ("glm-5.3", (1.4, 4.4)), ("GLM-5.3", (1.4, 4.4)), ("glm-5.3-flash", (0.15, 0.5)), ("zai-org/glm-5.3-flashx", (0.37, 1.25)),
            ("glm-4.6[1m]", (0.6, 2.2)), ("kimi-k3.1-pro", (2, 10)), ("moonshotai/kimi-k3.1-pro-highspeed", (4, 20)),
            ("MiniMax-M4-Highspeed", (1.6, 6.2)), ("minimax-m4", (0.8, 3.1)),
            ("anthropic/claude-sonnet-5-6", (2, 10)), ("openrouter/anthropic/claude-opus-5-5", (4, 20)),
            ("claude-opus-4-6[1m]", (5, 25)), ("claude-3-7-sonnet-20250219", (3, 15)), ("claude-sonnet-4-20250514", (3, 15)),
            ("us.anthropic.claude-opus-4-1-20250805-v1:0", (15, 75)), ("mistral-large-latest", (0.7, 2.1)),
            ("gemini-3.1-pro-preview", (2, 12)), ("gemini-helium-high", (1.5, 7.5)), ("cursor-grok-4.6-high-fast", (2, 6)),
            ("grok-4.7-build", (2, 6)), ("deepseek-v4-flash", (0.3, 1.2)), ("seed-2-0-pro-260328", (0.5, 3)),
        ):
            with self.subTest(name=name):
                got = self.price(name)
                self.assertIsNotNone(got, name)
                self.assertAlmostEqual(got[0], want[0], places=6)
                self.assertAlmostEqual(got[1], want[1], places=6)

    def test_a_model_without_a_known_price_has_none(self):
        for name in ("glm-5.3-air", "gpt-5.4-mini-pro", "grok-4.7-mini", "gemini-3.8-live", "gemini-2.5-flash-image",
                     "qwen3-coder-next", "kimi-k3.1-pro-turbo", "glm-4.6:free", "claude-opus-6", "my-seed-2-0-pro",
                     "claude-3-5-haiku-20241022", "composer-2.5-mini", "claude-opus-5-6-mini", "gemini-3.10-pro",
                     "gemini-3.8-flash-lite", "claude-sonnet-4-6-pro", "gemini-4-carbon-mini", "deepseek-v4-pro-max-preview-2", "k3.1-pro-highspeed-2"):
            with self.subTest(name=name):
                self.assertIsNone(self.price(name))


class TestMakers(Money):
    MAKERS = (
        ("kimi-k2.5", "moonshot"), ("k3.1-pro", "moonshot"), ("glm-4.6", "zhipu"), ("MiniMax-M4", "minimax"),
        ("deepseek-v4-pro", "deepseek"), ("qwen3-coder-plus", "qwen"), ("doubao-seed-2.0-pro", "bytedance"),
        ("hy4", "tencent"), ("mimo-v2.6-pro", "xiaomi"), ("longcat-2.0", "meituan"), ("ernie-5.1", "baidu"),
        ("yi-lightning", "01ai"), ("spark-x2.6", "iflytek"), ("step-5", "stepfun"), ("muse-spark-1.3", "meta"),
        ("moonshotai/kimi-k2", "moonshot"), ("claude-opus-5-5", "anthropic"),
        ("some-new-thing", "anthropic"),  # nobody knows it: what the reader said
    )

    def test_the_company_follows_the_name_of_the_model(self):
        logs = self.root / "projects/p"
        logs.mkdir(parents=True)
        lines = [{"type": "assistant", "sessionId": "s", "timestamp": "2026-12-01T00:00:00Z",
                  "message": {"id": "m%d" % n, "model": model, "usage": {"input_tokens": 10}}}
                 for n, (model, _) in enumerate(self.MAKERS)]
        (logs / "s.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
        claude.ingest(self.conn, logs.parent)
        stored = dict(self.conn.execute("SELECT raw_model, provider FROM events").fetchall())
        self.assertEqual(stored, dict(self.MAKERS))
        names = config.get_prices()["providers"]
        self.assertEqual([p for _, p in self.MAKERS if p not in names], [])

    def test_a_row_stored_before_shows_the_right_company_too(self):
        db.insert_events(self.conn, [event("old", "kimi-k2.5", at(2026, 12, 1), 10)])
        self.conn.execute("UPDATE events SET provider='anthropic'")
        model = analytics.build_overview(self.conn, {"range": ["all"]})["by_model"][0]
        self.assertEqual((model["provider"], model["providers"]), ("moonshot", ["Moonshot (Kimi)"]))


class TestHistory(Money):
    def test_kimi_writes_for_an_hour_cost_twice_the_input(self):
        ms = at(2026, 12, 28, 2)
        self.check(
            (event("flash", "kimi-k3.2-flash", ms, cache_write=M, write_1h=M), 0.6),
            (event("fast", "kimi-k3.1-pro-highspeed", ms + 1, cache_write=M, write_1h=M), 8.0),
            (event("k3", "kimi-k3", ms + 2, cache_write=M, write_1h=M), 40 / 6.7017),
        )

    def test_qwen_cache_prices_are_the_makers(self):
        ms = at(2026, 12, 29)
        self.check(
            (event("flash", "qwen3.8-flash", ms, cache_read=M, cache_write=M), 0.016 + 0.2),
            (event("plus", "qwen3.6-plus", ms + 1, cache_read=100_000, cache_write=100_000), 0.005 + 0.0625),
            # no explicit cache for this one: a write is ordinary input
            (event("omni", "qwen3.8-omni-flash", ms + 2, cache_write=M), 0.15),
        )

    def test_the_cache_discount_of_qwen3_coder_plus_ended(self):
        self.check(
            (event("promo", "qwen3-coder-plus", at(2025, 8, 1), cache_read=30_000), 0.003),
            (event("after", "qwen3-coder-plus", at(2025, 9, 1), cache_read=30_000), 0.012),
            (event("after-long", "qwen3-coder-plus", at(2025, 9, 1, 1), cache_read=100_000), 0.072),
        )

    def test_what_deepseek_charged_then(self):
        self.check(
            (event("v4f-june", "deepseek-v4-flash", at(2026, 6, 1, 2), M, output=M), 0.14 + 0.28),
            (event("v4f-peak", "deepseek-v4-flash", at(2026, 8, 19, 2), M, M, output=M), 0.44 + 0.014 + 1.32),
            (event("v4f-off", "deepseek-v4-flash", at(2026, 8, 19, 12), M), 0.22),
            (event("v4f-now", "deepseek-v4-flash", at(2026, 9, 10, 6), M, output=M), 0.3 + 1.2),
            (event("pro-june", "deepseek-v4-pro", at(2026, 6, 1, 2), M, M, output=M), 0.435 + 0.003625 + 0.87),
            (event("pro-peak", "deepseek-v4-pro", at(2026, 8, 19, 2), M), 1.32),
            (event("chat-before", "deepseek-chat", at(2026, 4, 1), M), 0.28),
            (event("chat-routed", "deepseek-chat", at(2026, 6, 1, 3), M), 0.14),
        )

    def test_o3_before_and_after_its_price_cut(self):
        self.check(
            (event("before", "o3", at(2025, 5, 1), M, M, output=M), 10 + 2.5 + 40),
            (event("after", "o3", at(2025, 7, 1), M, M, output=M), 2 + 0.5 + 8),
        )

    def test_claude_charged_more_over_200k_for_a_while(self):
        self.check(
            (event("s4", "claude-sonnet-4", at(2026, 4, 1), 200_001), 200_001 * 6 / M),
            (event("s45", "claude-sonnet-4-5", at(2026, 4, 1, 1), 100_000, 100_001, 100_000, 1000),
             (100_000 * 6 + 100_001 * 0.6 + 100_000 * 7.5 + 1000 * 22.5) / M),
            (event("s45-under", "claude-sonnet-4-5", at(2026, 4, 1, 2), 200_000), 0.6),
            (event("s45-later", "claude-sonnet-4-5", at(2026, 5, 1), 300_000), 0.9),
            (event("o46", "claude-opus-4-6", at(2026, 3, 1), 300_000), 3.0),
            (event("o46-fast", "claude-opus-4-6", at(2026, 3, 1, 1), 300_000, raw="claude-opus-4-6 [fast]"), 18.0),
            (event("o46-later", "claude-opus-4-6", at(2026, 3, 14), 300_000), 1.5),
            (event("s46", "claude-sonnet-4-6", at(2026, 3, 1, 2), 300_000), 1.8),
        )

    def test_a_speed_mark_in_the_name_and_new_names(self):
        ms = at(2026, 12, 29)
        self.check(
            (event("mini", "gpt-5.4-mini [fast]", ms, 100_000), 0.15),
            (event("flex", "gpt-5.4 [flex]", ms + 1, 100_000), 0.125),
            (event("codex", "gpt-5.2-codex", ms + 2, M, M, output=M), 1.75 + 0.175 + 14),
        )
        for alias, key in (("豆包-Seed-2.0-Pro", "doubao-seed-2.0-pro"), ("混元HY3", "hy3")):
            self.assertEqual(config.price_for(config.canonical_model(alias)), config.price_for(key), alias)


class TestLastRound(Money):
    def test_a_tier_as_a_plain_ending(self):
        ms = at(2026, 12, 29)
        self.check(
            (event("fast", "gpt-5.4-fast", ms, 100_000), 0.5),
            (event("priority", "gpt-5.4-mini-priority", ms + 1, 100_000), 0.15),
            (event("flex", "gpt-5.4-flex", ms + 2, 100_000), 0.125),
            (event("stored", "gpt-5.4-fast", ms + 3, 100_000, raw="openai/gpt-5.4-fast"), 0.5),
            (event("spaced", "gpt-5.4", ms + 4, 200_000, raw="GPT-5.4 Priority"), 1.0),
        )
        self.assertEqual(config.canonical_model("openai/gpt-5.4-priority"), "gpt-5.4")
        for unknown in ("gpt-9-fast", "gpt-5.4-nano-fast", "gpt-5.2-codex-flex", "foo-gpt-5.4-fast", "gpt-5.4-turbo-fast",
                        "claude-opus-5-6-priority", "o3-flex"):
            found = config.price_for(config.canonical_model(unknown))
            if unknown.startswith("claude-"):  # not a tier of theirs: the name is the model, at its usual price
                self.assertEqual(config.speed_of(config.canonical_model(unknown), unknown), "", unknown)
            else:
                self.assertIsNone(found, unknown)
        own = {"models": {"gpt-9": {"input": 1, "output": 1, "fast": 2}, "gpt-9-fast": {"input": 7, "output": 7}},
               "aliases": {}}
        with mock.patch.object(config, "get_prices", return_value=own), mock.patch.dict(config._PRICE_CACHE, clear=True):
            self.assertEqual(config.canonical_model("gpt-9-fast"), "gpt-9-fast")
            self.assertEqual(config.price_for("gpt-9-fast")["input"], 7)

    def test_a_price_that_is_assumed_says_so_for_that_call(self):
        march, june, now = at(2026, 3, 1), at(2025, 6, 1), at(2026, 12, 29)
        self.check(
            (event("s46-long", "claude-sonnet-4-6", march, 300_000), 1.8),
            (event("s46-short", "claude-sonnet-4-6", march + 1, 100_000), 0.3),
            (event("s46-later", "claude-sonnet-4-6", now, 300_000), 0.9),
            (event("o3-cached", "o3", june, cache_read=M), 2.5),
            (event("o3-plain", "o3", june + 1, 200_000), 2.0),
            (event("o3-later", "o3", now + 1, cache_read=M), 0.5),
            # Qwen: with no write nobody knows which cache it was; the implicit one needs nothing set
            (event("max-read", "qwen3.7-max", now + 2, cache_read=M), 0.5),
            (event("max-wrote", "qwen3.7-max", now + 3, cache_read=M, cache_write=M), 0.25 + 3.125),
            (event("max-plain", "qwen3.7-max", now + 4, 100_000), 0.25),
            (event("small", "qwen3.5-27b", now + 5, cache_read=M), 0.3),
            (event("small-plain", "qwen3.5-27b", now + 6, 500_000), 0.15),
        )
        marks = {r["id"] for r in analytics.build_calls(self.conn, {"range": ["all"]})["rows"] if r["estimated"]}
        self.assertEqual(marks, {"s46-long", "o3-cached", "max-read", "small"})
        self.assertTrue(config.price_for("qwen3.7-max")["assumed"])
        self.assertFalse(config.price_for("qwen3.7-max", wrote=True)["assumed"])
        self.assertFalse(config.price_for("claude-sonnet-4-6", 100_000, march)["assumed"])
        self.assertTrue(config.price_for("claude-sonnet-4-6", 300_000, march)["assumed"])

    def test_the_hours_of_the_hub_keep_the_two_caches_apart(self):
        ms = at(2026, 12, 1)
        db.insert_events(self.conn, [event("read", "qwen3.7-max", ms, cache_read=M),
                                     event("wrote", "qwen3.7-max", ms + 1, cache_read=M, cache_write=M)])
        self.conn.execute("CREATE TABLE hourly AS " + hub.hourly_sql(), (0, ms + M))
        overview = analytics.build_overview(self.conn, {"range": ["all"]}, hourly=True)
        self.assertAlmostEqual(overview["totals"]["cost"], 0.5 + 0.25 + 3.125, places=6)

    def test_one_price_of_ones_own_for_cached_tokens_is_both_caches(self):
        data = config.DATA
        config.set_data_dir(self.root)
        self.addCleanup(config.set_data_dir, data)
        same = dict(model="qwen3.7-max", input=2.5, output=7.5, cache_read=0.5, cache_write=3.125)
        config.save_model_price(same)
        self.assertEqual(config.price_for("qwen3.7-max", wrote=True)["cache_read"], 0.25)
        config.save_model_price(dict(same, cache_read=0.4))
        for wrote in (False, True):
            price = config.price_for("qwen3.7-max", wrote=wrote)
            self.assertEqual((price["cache_read"], price["assumed"]), (0.4, False))

    def test_deepseek_v4_pro_at_its_launch(self):
        self.check(
            (event("launch", "deepseek-v4-pro", at(2026, 4, 24, 12), M, output=M), 1.74 + 3.48),
            (event("cut", "deepseek-v4-pro", at(2026, 6, 1, 2), M, output=M), 0.435 + 0.87),
        )


class TestSortByCost(Money):
    def test_a_price_is_written_only_where_it_differs(self):
        """Every other model's thresholds and days of change made each model a copy of its own: so much for SQLite to
        compile that every sort by cost waited for that alone."""
        db.insert_events(self.conn, [event("e", "gpt-6.2-sol", at(2026, 12, 1), M)])
        params = analytics.cost_order_sql(self.conn)[1]
        # before and after its one change, four speeds, a short and a long prompt, five rates each, and what tells them apart
        self.assertLess(len(params), 2 * 4 * 2 * 6)

    def test_the_order_is_that_of_the_costs_shown(self):
        """Every way a price can differ: long prompts, days of change, speeds, off peak, two caches, another currency,
        a tool's own price and none."""
        models = ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-4-6", "gpt-6.2-sol", "gpt-5.5", "gpt-5",
                  "qwen3.7-flash", "deepseek-v4.1-flash", "gemini-3.1-pro", "grok-4.5", "doubao-seed-2.0-pro", "nobody-9")
        times = (at(2026, 9, 25, 2), at(2026, 12, 21, 2), at(2026, 12, 27, 14), at(2027, 3, 5, 2))
        calls = []
        for n, (model, ms, prompt, write, speed) in enumerate(itertools.product(
                models, times, (1_000, 100_001, 300_000, 600_000), (0, 700), ("", " [fast]", "-ultrafast"))):
            calls.append(event("c%04d" % n, model, ms + n, prompt, n % 3 * 500, write, 900 + n % 7, raw=model + speed))
        calls.append(db.make_event("own", "cursor", "s", "Tool", "openai", "gpt-5", "turn", times[0], 1, 0, 0, 1,
                                   reported_cost=1.25))
        for name, value in (("time.time", at(2027, 6, 1) / 1000), ("tally.analytics.zone_now", dt.datetime(2027, 6, 1))):
            later = mock.patch(name, return_value=value)
            later.start()
            self.addCleanup(later.stop)
        db.insert_events(self.conn, calls)
        for way, down in (("desc", True), ("asc", False)):
            query = {"range": ["all"], "sort": ["cost"], "dir": [way], "limit": ["500"]}
            rows = [row for offset in range(0, len(calls), 500)
                    for row in analytics.build_calls(self.conn, dict(query, offset=[str(offset)]))["rows"]]
            self.assertEqual(sorted(row["id"] for row in rows), sorted(call[0] for call in calls))
            for first, second in zip(rows, rows[1:]):
                high, low = (first, second) if down else (second, first)
                self.assertGreaterEqual(high["cost"], low["cost"] - 1e-9, (way, high["id"], low["id"]))
                if first["cost"] == second["cost"]:  # the newest first, whichever way the costs go
                    self.assertGreaterEqual(first["time"], second["time"], (way, first["id"], second["id"]))


class TestNameTable(unittest.TestCase):
    """A name gets the price of exactly that model, after the decorations tools put around it, or none."""

    RIGHT = {
        "claude-opus-5-6": ("claude-opus-5-6", "Claude Opus 5.6 (High)", "anthropic/claude-opus-5-6", "claude-opus-5-6[1m]",
                            "us.anthropic.claude-opus-5-6-v1:0", "claude-opus-5-6@20261001", "claude-opus-5-6-20261001",
                            "claude-opus-5-6-latest", "claude-opus-5-6-xhigh-fast", "claude-opus-5-6-thinking",
                            "openrouter/anthropic/claude-opus-5-6", "vertex_ai/claude-opus-5-6", "eu.anthropic.claude-opus-5-6"),
        "claude-3-7-sonnet": ("claude-3-7-sonnet-20250219", "anthropic/claude-3.7-sonnet"),
        "gemini-2.5-pro": ("gemini-2.5-pro", "models/gemini-2.5-pro", "gemini-2.5-pro-preview-05-06", "google/gemini-2.5-pro"),
        "gemini-4-carbon": ("gemini-4-carbon-high", "Gemini 4 Carbon (Low)", "gemini-4-carbon"),
        "gemini-4-helium": ("gemini-helium-high",),
        "gemini-pro-orchestrator": ("Orchestrator (Carbon)", "gemini-pro-orchestrator"),
        "swe-2.1": ("SWE-2.1", "swe-2-1", "SWE-2.1 XHigh"),
        "swe-2.1-ultrafast": ("SWE-2.1 Ultrafast Max",),
        "swe-2-flash-max": ("SWE-2 Flash Max",),
        "gpt-6-sol": ("gpt-6-sol", "openai/gpt-6-sol-2026-10-01", "GPT-6 Sol XHigh Thinking", "gpt-6-sol-fast"),
        "grok-4.6": ("cursor-grok-4.6-high-fast", "xai/grok-4.6"),
        "glm-5.3": ("GLM-5.3", "zai-org/glm-5.3"),
        "k3.1-pro": ("kimi-k3.1-pro", "moonshotai/kimi-k3.1-pro"),
        "composer-2.5": ("composer-2.5", "Composer-2.5"),
        "codex-auto-review": ("codex-auto-review", "codex-auto-review (low)", "codex-auto-review (low) [fast]"),
        "compactor-luna": ("compactor", "Compactor (Luna)", "compactor-luna (high)"),
        "gemini-flash-worker": ("gemini-flash-worker-agy", "flash-worker (low)"),
        "gemini-pro-orchestrator-neon": ("gemini-pro-orchestrator-neon", "Orchestrator (Neon) (High)"),
    }
    WRONG = (
        "claude-opus-5-6-mini", "claude-opus-6", "my-claude-opus-5-6", "foo-opus-5-6", "claude-opus-5-60", "claude-opus-5-6:free",
        "claude-sonnet-3-70", "gemini-3.10-pro", "gemini-4.1-carbon", "gemini-41-carbon", "gemini-4-carbonate",
        "gemini-4-carbon-mini", "gemini-4-carbon-2", "foo-gemini-2.5-pro", "gemini-2.5-pro-max-context-beta",
        "foo-orchestrator", "orchestrator", "my-flash-worker", "precompactor", "luna", "my-summarizer-v2",
        "swe-2.10", "swe-2.5", "swe-2.1.1", "swe-20", "foo-swe-2.1", "swe-2-nano",
        "gpt-6-sol-mini", "foo-gpt-6-sol", "gpt-6-solar", "grok-4.60", "grok-4.6-mini", "foo-glm-5.3", "glm-5.30",
        "kimi-k3.10-pro", "composer-2.50", "my-auto-review-bot", "deepseek-v4-prox",
    )

    def price(self, name):
        found = config._base_price(config.canonical_model(name))
        return found and next(k for k, v in config.get_prices()["models"].items() if v is found)

    def test_names(self):
        for want, names in self.RIGHT.items():
            for name in names:
                with self.subTest(name=name):
                    self.assertEqual(self.price(name), want)
        for name in self.WRONG:
            with self.subTest(name=name):
                self.assertIsNone(self.price(name))


class TestPriceList(unittest.TestCase):
    def test_every_price_has_a_source_and_a_day(self):
        data = json.loads(config.PRICES_PATH.read_text(encoding="utf-8"))
        models = data["models"]
        for name, price in models.items():
            with self.subTest(model=name):
                if price.get("input"):  # a free model on the user's machine has no price page
                    self.assertRegex(price.get("source", ""), r"^https://")
                else:
                    self.assertTrue(price.get("source") or price.get("note"))
                self.assertGreaterEqual(dt.date.fromisoformat(price.get("read", "")), dt.date(2026, 1, 1))
                self.assertIn(price.get("currency", "USD"), {"USD", *data["fx"]})
                for part in (price, *price.get("changes", [])):
                    steps = [step["over"] for step in config.long_steps_of(part)]
                    self.assertEqual(steps, sorted(set(steps)))
                froms = [config.moment(change["from"]) for change in price.get("changes", [])]
                self.assertEqual(froms, sorted(froms))
                self.assertEqual([ms % 3_600_000 for ms in froms], [0] * len(froms))  # the hub adds up whole hours
        for alias, target in data["aliases"].items():
            self.assertIn(target, models, alias)

    def test_the_rates_of_the_yuan_are_days_in_order_with_their_source(self):
        fx = json.loads(config.PRICES_PATH.read_text(encoding="utf-8"))["fx"]["CNY"]
        self.assertRegex(fx["source"], r"^https://www\.safe\.gov\.cn/")
        self.assertRegex(fx["announced"], r"^https://www\.pbc\.gov\.cn/")
        days = [dt.date.fromisoformat("%s-%s" % (month, day)) for month, found in fx["days"].items() for day in found]
        self.assertEqual(days, sorted(set(days)))
        self.assertEqual((days[0], len(days) >= 484), (dt.date(2024, 12, 31), True))
        read = dt.date.fromisoformat(fx["read"])
        self.assertTrue(dt.timedelta(0) <= read - days[-1] <= dt.timedelta(days=10))  # fetched up to when it was read
        rates = [rate for found in fx["days"].values() for rate in found.values()]
        self.assertTrue(all(5 < rate < 9 for rate in rates))
        self.assertLess(max(abs(b / a - 1) for a, b in zip(rates, rates[1:])), 0.015)


class TestOwnPrices(Money):
    def test_a_price_of_ones_own_wins_over_an_alias(self):
        """Saved under a name before the list made it an alias of another model."""
        own = {"input": 19, "output": 19, "cache_read": 19, "cache_write": 19}
        names = ("mistral-large-latest", "deepseek-v4-flash-vision-exp", "gemini-helium")
        with mock.patch.object(config, "USER_PRICES_PATH", self.root / "prices.local.json"):
            self.addCleanup(setattr, config, "_PRICES_SIG", None)
            (self.root / "prices.local.json").write_text(json.dumps({"models": {name: own for name in names}}))
            config._PRICES_SIG = None
            config._PRICE_CACHE.clear()
            for name in names:
                self.assertEqual(config.price_for(config.canonical_model(name))["input"], 19, name)
            self.check(*((event(name, name, at(2026, 12, 29) + n, M), 19) for n, name in enumerate(names)))
        with mock.patch.object(config, "_HUB_PRICES", None), mock.patch.object(config, "_PRICES_SIG", None):
            config.use_hub_prices({"models": {name: own for name in names}})
            for name in names:
                self.assertEqual(config.price_for(config.canonical_model(name))["input"], 19, name)
        config._PRICES_SIG = None
        config._PRICE_CACHE.clear()

    def test_a_changed_price_carries_to_long_prompts_and_later_days(self):
        with mock.patch.object(config, "USER_PRICES_PATH", self.root / "prices.local.json"), \
                mock.patch("time.time", return_value=at(2026, 12, 29) / 1000):
            self.addCleanup(setattr, config, "_PRICES_SIG", None)

            def save(model, **change):
                now = config.model_rates(model)
                config.save_model_price(dict({k: now[k] for k in ("input", "output", "cache_read", "cache_write")},
                                             model=model, **change))

            save("gemini-2.5-pro", cache_write=0)
            save("gemini-3.8-flash", cache_write=0)
            for model, prompt, ms in (("gemini-2.5-pro", 1, None), ("gemini-2.5-pro", 300_000, None),
                                      ("gemini-3.8-flash", 1, at(2027, 2, 1))):
                price = config.price_for(model, prompt, ms)
                self.assertEqual((price["cache_write"], price["cache_write_1h"]), (0, 0), (model, prompt))
            save("gemini-3.1-pro", cache_write=4.0)  # twice its input of 2
            self.assertEqual(config.price_for("gemini-3.1-pro", 300_000)["cache_write"], 8.0)
            save("gpt-5.6-sol", input=10.0)  # twice: so is the long price, and fast and flex follow
            self.assertEqual(config.price_for("gpt-5.6-sol", 300_000)["input"], 20.0)
            self.assertEqual(config.price_for("gpt-5.6-sol", 300_000, speed="flex")["input"], 10.0)
        config._PRICES_SIG = None
        config._PRICE_CACHE.clear()

    def test_a_name_that_cannot_be_written_in_sql_breaks_nothing(self):
        """Price names are written into the queries: one with a NUL or half a character must not stop every page."""
        db.insert_events(self.conn, [event("e", "claude-opus-5-5", at(2026, 12, 1), M)])
        rates = {"input": 1, "output": 1, "cache_read": 0, "cache_write": 0}
        with mock.patch.object(config, "USER_PRICES_PATH", self.root / "prices.local.json"):
            self.addCleanup(setattr, config, "_PRICES_SIG", None)
            for name in ("a\x00b", "a\ud800b", "x" * 201):
                with self.assertRaises(ValueError):
                    config.save_model_price(dict(rates, model=name))
            # and one that is in the file already
            (self.root / "prices.local.json").write_text(json.dumps({"models": {"a\x00b": rates, "c\ud800d": rates, "it's": rates}}))
            config._PRICES_SIG = None
            config._PRICE_CACHE.clear()
            query = {"range": ["all"]}
            self.assertAlmostEqual(analytics.build_overview(self.conn, query)["totals"]["cost"], 4)
            self.assertAlmostEqual(analytics.build_calls(self.conn, dict(query, sort=["cost"]))["rows"][0]["cost"], 4)
        config._PRICES_SIG = None
        config._PRICE_CACHE.clear()

    def test_saving_a_price_as_it_is_changes_no_cost(self):
        calls = [("doubao-seed-2.0-pro", 40_000), ("claude-sonnet-5-5", 40_000), ("gemini-3.8-flash", 40_000),
                 ("deepseek-v4.1-flash", 40_000), ("gpt-6.2-astra", 300_000)]
        times = (at(2026, 9, 25, 2), at(2026, 12, 21, 2), at(2027, 3, 5, 2))

        def costs():
            found = []
            for model, prompt in calls:
                for ms in times:
                    price = config.price_for(model, prompt, ms, "fast", config.off_peak(ms))
                    found.append(sum(config.cost_of(price, prompt, prompt, prompt, 0, prompt)))
            return found

        with mock.patch.object(config, "USER_PRICES_PATH", self.root / "prices.local.json"), \
                mock.patch("time.time", return_value=at(2026, 12, 28) / 1000):
            self.addCleanup(setattr, config, "_PRICES_SIG", None)
            before = costs()
            for model, _ in calls:
                rates = config.model_rates(model)
                config.save_model_price({"model": model, **{k: rates[k] for k in ("input", "output", "cache_read", "cache_write")}})
            for got, want in zip(costs(), before):
                self.assertAlmostEqual(got, want, places=4)
            # twice the price now, twice at every other time and speed
            for model, _ in calls:
                rates = config.model_rates(model)
                config.save_model_price({"model": model, **{k: rates[k] * 2 for k in ("input", "output", "cache_read", "cache_write")}})
            # One typed for a price in yuan is in dollars: the rate of each day is no longer in it. That of the day it
            # was saved is 6.7017, those of the three days are 6.7489, 6.7083 and the last that is known, 6.7002.
            rates_then = [rate for model, _ in calls for rate in
                          ((6.7489 / 6.7017, 6.7083 / 6.7017, 6.7002 / 6.7017) if model.startswith("doubao") else (1, 1, 1))]
            for got, want, rate in zip(costs(), before, rates_then):
                self.assertAlmostEqual(got, want * 2 * rate, places=4)
        config._PRICES_SIG = None
        config._PRICE_CACHE.clear()


class Scratch(Money):
    """With a data folder of its own, as a fresh install: what is saved goes to a file there."""

    def setUp(self):
        super().setUp()
        data = config.DATA
        config.set_data_dir(self.root)
        self.addCleanup(config.set_data_dir, data)
        utc = mock.patch.dict(config.CONFIG, {"timezone": "UTC"})  # with the machine's own zone no hours are taken
        utc.start()
        self.addCleanup(utc.stop)

    def today(self, *day):
        later = mock.patch("time.time", return_value=at(*day) / 1000)
        later.start()
        self.addCleanup(later.stop)

    def everywhere(self, *calls):
        """check(), and the same sum from the hours of a hub and from the widgets."""
        self.check(*calls)
        self.conn.execute("CREATE TABLE hourly AS " + hub.hourly_sql(), (0, at(2030, 1, 1)))
        self.assertTrue(analytics.hours_fit(0))
        total = sum(money for _, money in calls)
        overview = analytics.build_overview(self.conn, {"range": ["all"]}, hourly=True)
        self.assertAlmostEqual(overview["totals"]["cost"], total, places=6)
        self.assertAlmostEqual(analytics.build_calls(self.conn, {"range": ["all"]}, hourly=True)["totals"]["cost"], total, places=6)


# doubao-seed-2.0-pro up to 32,000 input tokens: 3.2 yuan a million, and no change of its own
def yuan(rate, tokens=30_000):
    return tokens * 3.2 / M / rate


class TestYuanByTheDay(Scratch):
    def call(self, name, ms):
        return event(name, "doubao-seed-2.0-pro", ms, 30_000)

    def test_a_call_in_yuan_takes_the_rate_of_its_day_in_beijing(self):
        self.everywhere(
            (self.call("monday", at(2026, 1, 5, 3)), yuan(7.0230)),
            # Beijing is 8 hours ahead: its 5 January begins at 16:00 UTC the day before
            (self.call("sunday", at(2026, 1, 4, 15, 59)), yuan(7.0288)),
            (self.call("midnight", at(2026, 1, 4, 16)), yuan(7.0230)),
            (self.call("saturday", at(2026, 12, 26, 12)), yuan(6.7004)),  # that of Friday the 25th
            (self.call("holiday", at(2026, 10, 5, 12)), yuan(6.7351)),
            (self.call("not-yet", at(2027, 3, 1)), yuan(6.7002)),
            (self.call("new-year", at(2025, 1, 1, 3)), yuan(7.1884)),  # that of 31 December, the last before it
            (self.call("before-all", at(2024, 6, 1)), yuan(7.1884)),  # older than the rates that are kept
        )
        marks = {r["id"] for r in analytics.build_calls(self.conn, {"range": ["all"]})["rows"] if r["estimated"]}
        self.assertEqual(marks, {"before-all"})
        turns = {t["id"] for t in analytics.build_session(self.conn, {"id": ["s"]})["turns"] if t["estimated"]}
        self.assertEqual(turns, {"before-all"})

    def test_the_widgets_take_the_rate_of_each_day_too(self):
        db.insert_events(self.conn, [self.call("a", at(2026, 8, 3, 2)), self.call("b", at(2026, 12, 28, 2))])
        with mock.patch("tally.analytics.zone_now", return_value=dt.datetime(2026, 12, 29, 12)):
            days = analytics.build_glance(self.conn)["days"]
        self.assertAlmostEqual(sum(sum(d["cost"].values()) for d in days), yuan(6.7898) + yuan(6.7017), places=9)

    def test_dollars_stay_dollars(self):
        """What a tool was billed in dollars, and a price set on the page, are not converted again."""
        told = db.make_event("told", "claude", "s", "Tool", "bytedance", "doubao-seed-2.0-pro", "turn", at(2026, 1, 5),
                             30_000, 0, 0, 0, reported_cost=0.5)
        config.save_model_price({"model": "doubao-seed-2.0-mini", "input": 2.0, "output": 4.0})
        self.everywhere(
            (told, 0.5),
            (event("mine-jan", "doubao-seed-2.0-mini", at(2026, 1, 5), 10_000), 0.02),
            (event("mine-dec", "doubao-seed-2.0-mini", at(2026, 12, 28), 10_000), 0.02),
        )

    def test_the_window_of_a_price_says_the_day_of_its_rate(self):
        self.today(2026, 12, 27, 4)  # a Sunday
        fx = config.model_rates("kimi-k3")["fx"]
        self.assertEqual((fx["currency"], fx["per_usd"], fx["date"]), ("CNY", 6.7004, "2026-12-25"))
        self.assertAlmostEqual(config.model_rates("kimi-k3")["input"], 20 / 6.7004)

    def test_only_the_models_in_yuan_are_cut_by_the_day(self):
        self.assertEqual(analytics.since_sql(["claude-opus-5-5", "gpt-5"]), "0")
        sql = analytics.since_sql(["claude-opus-5-5", "doubao-seed-2.0-pro", "kimi-k3"])
        self.assertIn("86400000", sql)  # reckoned, not spelled out
        self.assertLess(len(sql), 300)

    def test_a_rate_of_ones_own_in_the_file_holds_for_every_day(self):
        config.USER_PRICES_PATH.write_text(json.dumps({"fx": {"CNY": {"per_usd": 8.0, "date": "2026-01-01"}}}))
        self.everywhere((self.call("a", at(2026, 1, 5)), yuan(8.0)), (self.call("b", at(2026, 12, 28)), yuan(8.0)))


class TestPastPrices(Scratch):
    def test_gpt_56_before_its_cuts(self):
        before, after = at(2026, 7, 30, 6, 59), at(2026, 7, 30, 7)  # 30 July, Pacific time
        self.everywhere(
            (event("luna-old", "gpt-5.6-luna", before, 100_000, output=10_000), 0.16),
            (event("luna-new", "gpt-5.6-luna", after, 100_000, output=10_000), 0.032),
            (event("luna-old-all", "gpt-5.6-luna", at(2026, 7, 10), 100_000, 50_000, 10_000, 10_000), 0.1 + 0.005 + 0.0125 + 0.06),
            (event("terra-old", "gpt-5.6-terra", at(2026, 7, 28), 100_000, output=10_000), 0.4),
            (event("terra-old-long", "gpt-5.6-terra", at(2026, 7, 28, 1), 300_000, output=10_000), 1.5 + 0.225),
            (event("terra-long", "gpt-5.6-terra", at(2026, 9, 1), 300_000, output=10_000), 1.2 + 0.18),
            (event("terra-old-fast", "gpt-5.6-terra", at(2026, 7, 28, 2), 100_000, raw="gpt-5.6-terra [fast]"), 0.5),
        )

    def test_gpt_56_sol_while_it_was_cheaper(self):
        promo, promo_end = at(2026, 10, 1), at(2026, 11, 30, 8)  # midnight of 30 November, Pacific time
        self.everywhere(
            (event("before", "gpt-5.6-sol", at(2026, 8, 21, 6, 59), 100_000, 50_000, 10_000, 10_000), 0.8875),
            (event("in", "gpt-5.6-sol", promo, 100_000, 50_000, 10_000, 10_000), 0.67),
            (event("long-fast", "gpt-5.6-sol", promo + 1, 300_000, output=10_000, raw="gpt-5.6-sol [fast]"), 5.4),
            (event("long-flex", "gpt-5.6-sol", promo + 2, 300_000, output=10_000, raw="gpt-5.6-sol [flex]"), 1.35),
            (event("last", "gpt-5.6-sol", promo_end - 1, 100_000), 0.4),
            (event("after", "gpt-5.6-sol", promo_end, 100_000), 0.5),
        )

    def test_deepseek_in_2025(self):
        small = dict(inp=20_000, output=10_000)
        self.everywhere(
            # V2's price went on for V3 until 8 February 2025, 16:00 UTC
            (event("v2", "deepseek-chat", at(2025, 1, 10), **small), 0.0056),
            (event("v2-read", "deepseek-chat", at(2025, 2, 8, 15, 59), cache_read=M), 0.014),
            (event("v3-first", "deepseek-chat", at(2025, 2, 8, 16), cache_read=M), 0.07),
            (event("r1", "deepseek-reasoner", at(2025, 1, 25), **small), 0.0329),
            (event("r1-read", "deepseek-reasoner", at(2025, 1, 26), cache_read=M), 0.14),
            (event("v3", "deepseek-chat", at(2025, 2, 12), **small), 0.0164),
            (event("v3-read", "deepseek-chat", at(2025, 2, 13), cache_read=M), 0.07),
            (event("v31", "deepseek-chat", at(2025, 9, 19), **small), 0.028),
            (event("v31-r", "deepseek-reasoner", at(2025, 9, 20), **small), 0.028),
            (event("v31-last", "deepseek-chat", at(2025, 9, 29, 9, 59), cache_read=M), 0.07),
            (event("v32", "deepseek-chat", at(2025, 9, 29, 10), cache_read=M), 0.028),
            (event("v32-r", "deepseek-reasoner", at(2025, 10, 2), **small), 0.0098),
        )

    def test_what_a_cached_token_of_nova_and_qwen_costs(self):
        ms = at(2026, 12, 1)
        self.everywhere(
            (event("pro", "amazon.nova-pro-v1:0", ms, cache_read=10_000), 0.002),
            (event("lite", "amazon.nova-lite-v1:0", ms + 1, cache_read=M), 0.015),
            (event("micro", "amazon.nova-micro-v1:0", ms + 2, cache_read=M), 0.00875),
            (event("premier", "amazon.nova-premier-v1:0", ms + 3, cache_read=M), 2.5),  # not confirmed: as before
            (event("implicit", "qwen3.8-max", ms + 4, cache_read=100_000), 0.025),
            (event("explicit", "qwen3.8-max-0902", ms + 5, cache_read=100_000, cache_write=10_000), 0.042),
            (event("plain", "qwen3.8-max", ms + 6, 100_000), 0.2),
        )
        marks = {r["id"] for r in analytics.build_calls(self.conn, {"range": ["all"]})["rows"] if r["estimated"]}
        self.assertEqual(marks, {"implicit"})  # without a write nobody knows which cache was read


FOUR = ("input", "output", "cache_read", "cache_write")


class TestSavingAPrice(Scratch):
    def setUp(self):
        super().setUp()
        self.today(2026, 12, 28, 2)

    def own(self):
        return (config.price_overrides() or {}).get("models", {})

    def shown(self, model, **change):
        """What a page sends that sends every field, as it was shown, with what was typed over."""
        rates = config.model_rates(model)
        return config.save_model_price(dict({k: rates[k] for k in FOUR}, model=model, **change))

    def rates(self, model, ms=None, prompt=0):
        price = config.price_for(model, prompt, ms)
        return tuple(round(price[k], 9) for k in FOUR)

    def test_saved_as_it_was_is_no_price_of_ones_own(self):
        for model in ("hy4", "kimi-k3", "qwen4-max", "gpt-6.3-astra", "gpt-5.6-sol", "openai/gpt-5.5"):
            with self.subTest(model):
                before = config.model_rates(model)
                self.shown(model)
                config.save_model_price({"model": model})  # nothing was typed
                self.assertEqual(config.model_rates(model), before)
                self.assertNotIn(model, self.own())
        self.assertFalse(config.USER_PRICES_PATH.exists())
        self.assertTrue(config.model_rates("qwen4-max")["assumed"])

    def test_an_empty_field_keeps_what_it_was_and_zero_is_free(self):
        config.save_model_price({"model": "gpt-6.3-astra", "input": 9, "output": "", "cache_read": "", "cache_write": None})
        self.assertEqual(self.rates("gpt-6.3-astra"), (9, 40, 0.4, 10))
        self.assertEqual(self.rates("gpt-6.3-astra", prompt=300_000), (18, 60, 0.8, 20))  # the long prompt follows
        config.save_model_price({"model": "gpt-6.3-astra", "cache_read": 0})
        self.assertEqual(self.rates("gpt-6.3-astra"), (9, 40, 0, 10))
        self.assertEqual(self.rates("gpt-6.3-astra", prompt=300_000), (18, 60, 0, 20))

    def test_a_new_model_with_empty_cache_fields_is_not_free_there(self):
        with self.assertRaises(ValueError):
            config.save_model_price({"model": "brand-new", "output": 2})
        config.save_model_price({"model": "brand-new", "input": 1, "output": 2, "cache_read": "", "cache_write": ""})
        self.assertEqual(self.rates("brand-new"), (1, 2, 1, 1))
        config.save_model_price({"model": "brand-new", "cache_read": 0})
        self.assertEqual(self.rates("brand-new"), (1, 2, 0, 1))

    def test_only_what_was_typed_is_ones_own(self):
        """kimi-k3 is priced in yuan: the input goes on following the list and the rate of each day."""
        self.shown("kimi-k3", output=12.0)
        for ms, rate in ((at(2026, 1, 5, 3), 7.0230), (at(2026, 12, 28, 3), 6.7017)):
            self.assertEqual(self.rates("kimi-k3", ms), (round(20 / rate, 9), 12, round(2 / rate, 9), round(20 / rate, 9)))
        fx = config.model_rates("kimi-k3")["fx"]
        self.assertEqual((fx["per_usd"], fx["date"]), (6.7017, "2026-12-28"))
        # and a later list is taken over for the rest
        table = json.loads(config.PRICES_PATH.read_text(encoding="utf-8"))
        table["models"]["kimi-k3"]["input"] = 30.0
        later = self.root / "later.json"
        later.write_text(json.dumps(table))
        with mock.patch.object(config, "PRICES_PATH", later), mock.patch.object(config, "_PRICES_SIG", None):
            config._PRICE_CACHE.clear()
            self.assertEqual(self.rates("kimi-k3")[:2], (round(30 / 6.7017, 9), 12))
        config._PRICE_CACHE.clear()

    def test_a_later_change_of_ones_own_leaves_the_earlier_one(self):
        self.shown("gemini-3.8-flash", output=7.5)  # twice the 3.75 of 2026
        config.save_model_price({"model": "gemini-3.8-flash", "input": 1.5})
        self.assertEqual(self.rates("gemini-3.8-flash", at(2026, 12, 1))[:2], (1.5, 7.5))
        self.assertEqual(self.rates("gemini-3.8-flash", at(2027, 2, 1))[:2], (3.0, 15.0))  # as the list doubles then

    def test_a_change_the_list_learns_of_later_does_not_touch_ones_own_number(self):
        """The maker halved the input, the user was first to type that, and then the list says so too."""
        config.save_model_price({"model": "gpt-6.3-astra", "input": 4})
        table = json.loads(config.PRICES_PATH.read_text(encoding="utf-8"))
        table["models"]["gpt-6.3-astra"]["changes"] = [{"from": "2026-12-29T00:00:00+00:00", "input": 4.0, "output": 20.0,
                                                        "long": [{"over": 272000, "input": 8.0, "output": 30.0}]}]
        later = self.root / "later.json"
        later.write_text(json.dumps(table))
        with mock.patch.object(config, "PRICES_PATH", later), mock.patch.object(config, "_PRICES_SIG", None):
            config._PRICE_CACHE.clear()
            after = at(2027, 1, 5)
            self.assertEqual(self.rates("gpt-6.3-astra", after)[:2], (4, 20))  # not halved twice; the output is the list's
            self.assertEqual(self.rates("gpt-6.3-astra", after, 300_000)[0], 8)
            # typing another number later moves nothing that was typed before
            config.save_model_price({"model": "gpt-6.3-astra", "cache_read": 0.1})
            self.assertEqual(self.rates("gpt-6.3-astra", after)[0], 4)
            self.assertEqual(self.rates("gpt-6.3-astra", at(2026, 12, 1))[0], 4)
        config._PRICE_CACHE.clear()

    def test_mixed_own_and_yuan_add_up_the_same_everywhere(self):
        self.shown("kimi-k3", output=12.0)
        self.everywhere(
            (event("jan", "kimi-k3", at(2026, 1, 5, 3), 100_000, output=10_000), 2 / 7.0230 + 0.12),
            (event("dec", "kimi-k3", at(2026, 12, 28, 3), 100_000, output=10_000), 2 / 6.7017 + 0.12),
        )

    def test_a_price_saved_by_an_earlier_version_stays_and_can_be_changed(self):
        old = {"label": "Kimi K3", "input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.0}
        config.USER_PRICES_PATH.write_text(json.dumps({"models": {"kimi-k3": old}}))
        self.assertEqual(self.rates("kimi-k3", at(2026, 1, 5)), (3, 15, 0.3, 3))
        config.save_model_price({"model": "kimi-k3", "output": 12})
        self.assertEqual(self.rates("kimi-k3", at(2026, 1, 5)), (3, 12, 0.3, 3))
        config.save_model_price({"model": "kimi-k3", "input": 4})
        self.assertEqual(self.rates("kimi-k3", at(2026, 1, 5)), (4, 12, 0.3, 3))

    def test_what_a_client_says_it_left_is_not_ones_own(self):
        """A page or an app sends all four, so that a hub of before takes none of them for 0, and names in `kept` those
        nobody touched. They may be another day's by now."""
        stale = {"input": 2.5, "output": 14.0, "cache_read": 0.25, "cache_write": 2.5}
        before = config.model_rates("kimi-k3")
        config.save_model_price(dict(stale, model="kimi-k3", kept=list(FOUR)))
        self.assertFalse(config.USER_PRICES_PATH.exists())
        config.save_model_price(dict(stale, model="kimi-k3", output=12, kept=["input", "cache_read", "cache_write"]))
        self.assertEqual(set(self.own()["kimi-k3"]["mine"]), {"output"})
        self.assertEqual(config.model_rates("kimi-k3")["input"], before["input"])
        config.save_model_price({"model": "kimi-k3", "cache_read": 0, "kept": []})  # typed, and free
        self.assertEqual(self.rates("kimi-k3")[1:3], (12, 0))
        # a new model with its cache fields empty: they are sent as the input, for a hub that would take none for 0
        config.save_model_price({"model": "brand-new", "input": 1, "output": 2, "cache_read": 1, "cache_write": 1,
                                 "kept": ["cache_read", "cache_write"]})
        self.assertNotIn("cache_read", self.own()["brand-new"])
        config.save_model_price({"model": "brand-new", "input": 3})
        self.assertEqual(self.rates("brand-new"), (3, 2, 3, 3))

    def change_as_an_earlier_version(self, model, **change):
        """2.7.2 takes the entry as it is, writes over the numbers and leaves the rest of it, `mine` too."""
        override = json.loads(config.USER_PRICES_PATH.read_text())
        override["models"][model].update(change)
        config.USER_PRICES_PATH.write_text(json.dumps(override))

    def test_a_price_changed_after_going_back_stays_changed(self):
        config.save_model_price({"model": "kimi-k3", "output": 12})
        self.change_as_an_earlier_version("kimi-k3", output=9.0)
        self.assertEqual(self.rates("kimi-k3", at(2026, 1, 5))[1], 9)  # the whole entry is the user's, as then
        self.assertEqual(self.rates("kimi-k3", at(2026, 1, 5))[0], round(20 / 6.7017, 9))
        config.save_model_price({"model": "kimi-k3", "input": 4})
        self.assertEqual(self.rates("kimi-k3", at(2026, 1, 5))[:2], (4, 9))
        self.change_as_an_earlier_version("kimi-k3", cache_read=0.0)
        self.assertEqual(self.rates("kimi-k3")[:3], (4, 9, 0))
        config.save_model_price({"model": "kimi-k3", "output": 8})
        self.assertEqual(self.rates("kimi-k3")[:3], (4, 8, 0))

    def test_what_is_written_for_an_earlier_version_has_the_long_prompts_and_other_days(self):
        config.save_model_price({"model": "gpt-6.3-astra", "input": 4})
        config.save_model_price({"model": "gemini-3.8-flash", "output": 7.5})
        config.save_model_price({"model": "kimi-k3", "output": 12})
        config.save_model_price({"model": "qwen3.7-max", "input": 5})
        for model in ("gpt-6.3-astra", "gemini-3.8-flash", "kimi-k3", "qwen3.7-max"):
            entry = self.own()[model]
            alone = {key: value for key, value in entry.items() if key not in ("mine", "of", "under", "wrote")}
            for ms in (at(2026, 9, 25), at(2026, 12, 28, 2), at(2027, 3, 5)):
                for prompt, speed, wrote in itertools.product((0, 300_000), ("", "fast"), (False, True)):
                    new = config.price_for(model, prompt, ms, speed, wrote=wrote)
                    old = config._rates(alone, prompt, ms, speed, False, wrote)
                    # a price in yuan was converted at one rate then: that of the day it was saved
                    day = ms if model != "kimi-k3" else at(2026, 12, 28, 2)
                    if day != ms:
                        new = config.price_for(model, prompt, day, speed, wrote=wrote)
                    for key in config.RATE_KEYS:
                        self.assertAlmostEqual(old[key], new[key], places=9, msg=(model, ms, prompt, speed, wrote, key))

    def test_an_earlier_version_still_finds_the_numbers_after_going_back(self):
        config.save_model_price({"model": "kimi-k3", "output": 12})
        entry = self.own()["kimi-k3"]
        self.assertEqual((round(entry["input"], 6), entry["output"], round(entry["cache_read"], 6)),
                         (round(20 / 6.7017, 6), 12, round(2 / 6.7017, 6)))
        # Where long prompts stopped being dearer on some day, that is said too: a step there was would go on.
        for model in ("claude-sonnet-4-6", "claude-opus-4-6"):
            config.save_model_price({"model": model, "output": 30})
            entry = self.own()[model]
            self.assertEqual((bool(entry["long"]), entry["changes"][-1]["long"]), (True, []), model)


class TestAHalfWrittenFile(Scratch):
    def price(self, model):
        found = config.price_for(model)
        return found and found["input"]

    def test_the_last_whole_file_of_ones_own_stays(self):
        config.save_model_price({"model": "gpt-6.3-astra", "input": 12})
        for broken in ('{"models":', "[1]", '{"models": []}', '{"models": {"gpt-6.3-astra": 5}}'):
            with self.subTest(broken):
                config.USER_PRICES_PATH.write_text(broken)
                self.assertEqual(self.price("gpt-6.3-astra"), 12)
        config.USER_PRICES_PATH.write_text(json.dumps({"models": {"gpt-6.3-astra": {"input": 4, "output": 30}}}))
        self.assertEqual(self.price("gpt-6.3-astra"), 4)
        config.USER_PRICES_PATH.unlink()  # taken away on purpose
        self.assertEqual(self.price("gpt-6.3-astra"), 8)

    def test_a_file_that_was_never_whole_is_not_written_over(self):
        config.USER_PRICES_PATH.write_text('{"models": {"a": {"input"')
        with self.assertRaises(ValueError):
            config.save_model_price({"model": "gpt-6.3-astra", "input": 12})
        self.assertEqual(config.USER_PRICES_PATH.read_text(), '{"models": {"a": {"input"')

    def test_the_last_whole_price_list_stays(self):
        path = self.root / "base.json"
        path.write_text(json.dumps({"models": {"a": {"input": 1, "output": 2}}}))
        with mock.patch.object(config, "PRICES_PATH", path), mock.patch.object(config, "_PRICES_SIG", None):
            override = {"models": {"b": {"input": 3, "output": 4}}}
            with mock.patch.object(config, "_HUB_PRICES", None):
                config.use_hub_prices(override)
                for broken in ('{"models":', "{}", '{"models": {"a": {"input": "x"}}}'):
                    path.write_text(broken)
                    config.use_hub_prices(override)
                    self.assertEqual((self.price("a"), self.price("b")), (1, 3), broken)
                path.write_text(json.dumps({"models": {"a": {"input": 5, "output": 6}}}))
                config.use_hub_prices(override)
                self.assertEqual((self.price("a"), self.price("b")), (5, 3))
        config._PRICES_SIG = None
        config._PRICE_CACHE.clear()


class TestAPriceListWithAMistake(Scratch):
    def test_the_one_that_ships_is_taken(self):
        config._check_prices(json.loads(config.PRICES_PATH.read_text(encoding="utf-8")), whole_list=True)

    def test_one_wrong_number_anywhere_and_the_last_list_stays(self):
        good = {"fx": {"CNY": {"days": {"2026-12": {"28": 6.7}}}}, "models": {
            "a": {"input": 1, "output": 2, "cache_read": 0.1, "fast": 2,
                  "long": [{"over": 100, "input": 2, "output": 4}],
                  "changes": [{"from": "2026-01-01T00:00:00+00:00", "input": 1, "long": [{"over": 100, "input": 2}]}]},
            "b": {"currency": "CNY", "input": 67, "output": 134}}}

        def broken(change):
            data = json.loads(json.dumps(good))
            change(data, data["models"]["a"], data["models"]["b"])
            return data

        mistakes = {
            "no output": lambda d, a, b: a.pop("output"),
            "no input": lambda d, a, b: b.pop("input"),
            "a text": lambda d, a, b: a.update(cache_read="0.1"),
            "less than nothing": lambda d, a, b: a.update(output=-2),
            "no number": lambda d, a, b: a.update(input=float("nan")),
            "a speed": lambda d, a, b: a.update(fast="2"),
            "a long step": lambda d, a, b: a["long"][0].update(output=-1),
            "a step over nothing": lambda d, a, b: a["long"][0].pop("over"),
            "a change": lambda d, a, b: a["changes"][0].update(input=None),
            "a change without its day": lambda d, a, b: a["changes"][0].pop("from"),
            "a day that is none": lambda d, a, b: a["changes"][0].update({"from": "soon"}),
            "a long step of a change": lambda d, a, b: a["changes"][0]["long"][0].update(input=float("inf")),
            "an unknown currency": lambda d, a, b: b.update(currency="EUR"),
            "a rate far off": lambda d, a, b: d["fx"]["CNY"]["days"]["2026-12"].update({"28": 67.0}),
            "a rate that is none": lambda d, a, b: d["fx"]["CNY"]["days"]["2026-12"].update({"28": "6.7"}),
            "a date that is none": lambda d, a, b: d["fx"]["CNY"]["days"].update({"2026-13": {"01": 6.7}}),
            "one rate far off": lambda d, a, b: d["fx"].update(CNY={"per_usd": 0}),
        }
        path = self.root / "list.json"
        path.write_text(json.dumps(good))
        with mock.patch.object(config, "PRICES_PATH", path), mock.patch.object(config, "_PRICES_SIG", None):
            config._PRICE_CACHE.clear()
            self.assertEqual(config.price_for("a", at=at(2026, 12, 29))["input"], 1)
            for why, change in mistakes.items():
                path.write_text(json.dumps(broken(change)) + " " * len(why))
                with self.subTest(why), mock.patch("sys.stderr", new_callable=io.StringIO) as said:
                    for _ in range(3):
                        self.assertEqual(config.price_for("a", at=at(2026, 12, 29))["input"], 1)
                    self.assertAlmostEqual(config.price_for("b", at=at(2026, 12, 29))["input"], 10)
                    self.assertEqual(said.getvalue().count("list.json"), 1, said.getvalue())  # said once
            path.write_text(json.dumps(broken(lambda d, a, b: a.update(input=5, changes=[]))))
            self.assertEqual(config.price_for("a", at=at(2026, 12, 29))["input"], 5)
        config._PRICES_SIG = None
        config._PRICE_CACHE.clear()


class TestAChangeWithinAnHour(Scratch):
    def test_the_hours_of_the_hub_add_up_to_the_calls(self):
        config.USER_PRICES_PATH.write_text(json.dumps({"models": {"demo": {"input": 1, "output": 1, "changes": [
            {"from": "2026-11-02T12:30:00+00:00", "input": 3}]}}}))
        self.everywhere((event("early", "demo", at(2026, 11, 2, 12, 10), 100_000), 0.1),
                        (event("late", "demo", at(2026, 11, 2, 12, 40), 100_000), 0.3))
        # a call that comes later redoes the whole hour
        with self.conn:
            hub.store_events(self.conn, [(event("more", "demo", at(2026, 11, 2, 12, 20), 100_000), 1)], "laptop")
        overview = analytics.build_overview(self.conn, {"range": ["all"]}, hourly=True)
        self.assertAlmostEqual(overview["totals"]["cost"], 0.5, places=9)


PAGE = """<table class="list" id="InfoTable"><tr><th>日期</th>\n <th><!-- x -->\n 美元</th><th>欧元</th></tr>
%s</table>"""


class TestUpdatingTheRates(unittest.TestCase):
    """contrib/update_rates.py, with pages as the public query answers, and none of it fetched."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("update_rates", config.ROOT / "contrib/update_rates.py")
        self.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.script)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "prices.json"
        self.before = ('{\n  "fx": {\n    "CNY": {\n      "read": "2026-12-28",\n      "days": {\n'
                       '        "2026-12": {"28": 6.7017}\n      }\n    }\n  },\n  "models": {"x": {"days": "kept"}}\n}\n')
        self.path.write_text(self.before)

    def update(self, *rows):
        asked = []

        def get(url):
            asked.append(url)
            return PAGE % "".join("<tr><td>%s</td><td>%s</td><td>714.13</td></tr>" % row for row in rows)

        added = self.script.update(self.path, get, dt.date(2027, 1, 4))
        self.assertEqual(asked, [self.script.PAGE % ("2026-12-28", "2027-01-04")])  # nothing but two dates
        return added

    def test_new_days_are_added_and_nothing_else_changes(self):
        added = self.update(("2027-01-04", "669.5"), ("2026-12-29", "670.02"), ("2026-12-28", "670.17"))
        self.assertEqual(added, ["2026-12-29", "2027-01-04"])
        data = json.loads(self.path.read_text())
        self.assertEqual(data["fx"]["CNY"]["days"], {"2026-12": {"28": 6.7017, "29": 6.7002}, "2027-01": {"04": 6.695}})
        self.assertEqual((data["fx"]["CNY"]["read"], data["models"]["x"]["days"]), ("2027-01-04", "kept"))

    def test_nothing_new_leaves_the_file(self):
        self.assertEqual(self.update(("2026-12-28", "670.17")), [])
        self.assertEqual(self.path.read_text(), self.before)

    def test_what_looks_wrong_stops_and_leaves_the_file(self):
        last = ("2026-12-28", "670.17")
        for why, rows in (
            ("the last day is missing", [("2026-12-29", "670.02")]),
            ("a day changed", [("2026-12-28", "671.0")]),
            ("for one dollar, not a hundred", [last, ("2026-12-29", "6.7002")]),
            ("a jump", [last, ("2026-12-29", "690.0")]),
            ("a day to come", [last, ("2027-02-01", "670.0")]),
            ("no number", [last, ("2026-12-29", "---")]),
        ):
            with self.subTest(why), self.assertRaises(ValueError):
                self.update(*rows)
            self.assertEqual(self.path.read_text(), self.before)
        with self.assertRaises(ValueError):
            self.script.update(self.path, lambda url: "<html>log in first</html>", dt.date(2027, 1, 4))
        self.assertEqual(self.path.read_text(), self.before)

    def test_it_reads_and_rewrites_the_file_that_is_shipped(self):
        text = config.PRICES_PATH.read_text(encoding="utf-8")
        fx = json.loads(text)["fx"]["CNY"]
        self.assertEqual(self.script.written(text, self.script.known(fx), dt.date.fromisoformat(fx["read"])), text)


if __name__ == "__main__":
    unittest.main()
