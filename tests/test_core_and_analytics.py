"""Unit tests for config, model normalization, pricing hot-reload, DST analytics, and reported_cost."""

import datetime as dt
import json
import os
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from tally import analytics, config, db


class TestConfigAndPricing(unittest.TestCase):
    def test_canonical_model_and_provider_inference(self):
        cases = [
            ("Claude Opus 5.5 High", "claude-opus-5-5", "anthropic"),
            ("claude-sonnet-5-5-high", "claude-sonnet-5-5", "anthropic"),
            ("claude-fable-5-1-thinking-high", "claude-fable-5-1", "anthropic"),
            ("claude-opus-5-6", "claude-opus-5-6", "anthropic"),
            ("claude-opus-5-6-20261201", "claude-opus-5-6", "anthropic"),
            ("Claude Sonnet 5.6 (High)", "claude-sonnet-5-6", "anthropic"),
            ("claude-opus-5", "claude-opus-5", "anthropic"),
            ("claude-opus-5-20260801", "claude-opus-5", "anthropic"),
            ("claude-opus-6", "claude-opus-6", "anthropic"),
            ("gpt-6-3-astra-high", "gpt-6.3-astra", "openai"),
            ("gpt-6.3-astra", "gpt-6.3-astra", "openai"),
            ("grok-4.7-build", "grok-4.7", "xai"),
            ("Gemini 4 Neon (XHigh)", "gemini-4-neon", "google"),
            ("gemini-4-neon-high", "gemini-4-neon", "google"),
            ("Gemini 4 Hydrogen (Medium)", "gemini-4-hydrogen", "google"),
            ("Orchestrator (Carbon)", "gemini-pro-orchestrator", "google"),
            ("gemini-flash-worker-agy", "gemini-flash-worker", "google"),
            ("GPT-6.2 Sol XHigh Thinking", "gpt-6.2-sol", "openai"),
            ("gpt-6-2-sol-xhigh", "gpt-6.2-sol", "openai"),
            ("gpt-6.2-sol", "gpt-6.2-sol", "openai"),
            ("GPT-6.2 Astra High Thinking", "gpt-6.2-astra", "openai"),
            ("gpt-6-2-astra-medium", "gpt-6.2-astra", "openai"),
            ("SWE-2.1 High", "swe-2.1", "devin"),
            ("swe-2-1-max", "swe-2.1", "devin"),
            ("swe-2-1-medium", "swe-2.1", "devin"),
            ("swe-2-1-max-lightning", "swe-2.1-ultrafast", "devin"),
            ("SWE-2.1 Ultrafast High", "swe-2.1-ultrafast", "devin"),
            ("SWE-2 High", "swe-2-high", "devin"),
            ("SWE-2 Max", "swe-2-max", "devin"),
            ("swe-2-flash-max", "swe-2-flash-max", "devin"),
            ("SWE-2 Flash Medium", "swe-2-flash-medium", "devin"),
            ("big-pickle", "big-pickle", "opencode"),
            ("beam-free", "beam-free", "opencode"),
            ("grok-bot-automation", "grok-bot-automation", "xai"),
            ("cursor-grok-4.6-high-fast", "grok-4.6", "xai"),
            ("grok-4.7-xhigh-fast", "grok-4.7", "xai"),
            ("composer-2.5-fast", "composer-2.5-fast", "cursor"),
        ]
        for raw, expected_model, expected_prov in cases:
            got = config.canonical_model(raw)
            self.assertEqual(got, expected_model, f"canonical_model({raw!r}) -> {got!r}")
            self.assertEqual(
                config.infer_provider(got, fallback="devin"),
                expected_prov,
                f"infer_provider({got!r})",
            )

    def test_a_model_without_a_minor_version(self):
        for raw, expected in (("gpt-6-astra-high", "gpt-6-astra"), ("GPT-6 Astra (High)", "gpt-6-astra"), ("GPT-6 Sol XHigh Thinking", "gpt-6-sol"),
                              ("gpt-6-astra (ultra)", "gpt-6-astra"), ("openai/gpt-6-luna-20261001", "gpt-6-luna")):
            self.assertEqual(config.canonical_model(raw), expected, raw)
        for other in ("gpt-6-astra-mini", "gpt-6.3-astra-mini", "gpt-6-solar", "gpt-6-luna-2", "gpt-6-astra (preview of 7)"):
            self.assertEqual(config.canonical_model(other), other)

    def test_a_new_model_never_borrows_an_older_version_price(self):
        prices = {"models": {"claude-opus-5": {"input": 5}, "gpt-6.2-sol": {"input": 2}, "gpt-5": {"input": 1}}, "aliases": {}}
        with mock.patch.object(config, "get_prices", return_value=prices), mock.patch.dict(config._PRICE_CACHE, clear=True):
            for model in ("claude-opus-5-9", "claude-opus-5.9", "gpt-5.9-luna", "gpt-6.2-sol2"):
                self.assertIsNone(config.price_for(model), model)
            self.assertEqual(config.price_for("claude-opus-5-20260801")["input"], 5)
            self.assertEqual(config.price_for("router/gpt-6.2-sol-high")["input"], 2)

    def test_cost_of_5m_vs_1h_and_reported_cost(self):
        price = {"input": 4.0, "output": 20.0, "cache_read": 0.2, "cache_write": 5.0, "cache_write_1h": 8.0}
        parts = config.cost_of(price, 1_000_000, 2_000_000, 1_000_000, 600_000, 500_000)
        # input: $4, cw: 0.4M*$5 + 0.6M*$8 = $6.8, cr: $0.4, out: $10
        self.assertAlmostEqual(parts[0], 4.0, places=6)
        self.assertAlmostEqual(parts[1], 6.8, places=6)
        self.assertAlmostEqual(parts[2], 0.4, places=6)
        self.assertAlmostEqual(parts[3], 10.0, places=6)

        # Authoritative reported_cost sums cleanly to exact reported amount
        rc_parts = config.cost_of(None, 1000, 9000, 0, 0, 200, reported_cost=1.25)
        self.assertAlmostEqual(sum(rc_parts), 1.25, places=6)

    def test_prices_hot_reload(self):
        with tempfile.TemporaryDirectory() as td:
            pfile = Path(td) / "prices.json"
            pfile.write_text(json.dumps({"providers": {}, "models": {"m-a": {"label": "A", "input": 1, "output": 2, "cache_read": 0, "cache_write": 0}}}), encoding="utf-8")
            with mock.patch.object(config, "PRICES_PATH", pfile), \
                 mock.patch.object(config, "_PRICES_SIG", None), \
                 mock.patch.object(config, "_PRICES_DATA", {"providers": {}, "models": {}, "aliases": {}}), \
                 mock.patch.object(config, "_PRICE_CACHE", {}):
                self.assertIsNotNone(config.price_for("m-a"))
                self.assertIsNone(config.price_for("m-b"))
                pfile.write_text(json.dumps({"providers": {}, "models": {"m-a": {"label": "A", "input": 1, "output": 2, "cache_read": 0, "cache_write": 0}, "m-b": {"label": "B", "input": 3, "output": 6, "cache_read": 0, "cache_write": 0}}}), encoding="utf-8")
                self.assertIsNotNone(config.price_for("m-b"))
                self.assertEqual(config.price_for("m-b")["input"], 3)

    def test_user_overrides_do_not_modify_repo_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_prices = root / "prices.json"
            user_prices = root / "data" / "prices.local.json"
            base_cfg = root / "config.json"
            user_cfg = root / "data" / "config.json"

            base_prices_text = json.dumps({
                "providers": {"openai": "OpenAI"},
                "models": {
                    "m-base": {"label": "Base", "input": 1.0, "output": 2.0, "cache_read": 0.1, "cache_write": 0.0},
                    "m-keep": {"label": "Keep", "input": 4.0, "output": 8.0, "cache_read": 0.4, "cache_write": 0.0},
                },
                "aliases": {},
            })
            base_prices.write_text(base_prices_text, encoding="utf-8")
            base_cfg.write_text('{"timezone": "system"}\n', encoding="utf-8")

            with mock.patch.object(config, "PRICES_PATH", base_prices), \
                 mock.patch.object(config, "USER_PRICES_PATH", user_prices), \
                 mock.patch.object(config, "CONFIG_PATH", base_cfg), \
                 mock.patch.object(config, "USER_CONFIG_PATH", user_cfg), \
                 mock.patch.object(config, "_PRICES_SIG", None), \
                 mock.patch.object(config, "_PRICES_DATA", {"providers": {}, "models": {}, "aliases": {}}), \
                 mock.patch.object(config, "_PRICE_CACHE", {}), \
                 mock.patch.dict(config.CONFIG, {"timezone": "system"}, clear=True):
                config.save_model_price({"model": "m-base", "input": 9.0, "output": 18.0})
                self.assertEqual(base_prices.read_text(encoding="utf-8"), base_prices_text)
                self.assertTrue(user_prices.is_file())
                self.assertEqual(config.price_for("m-base")["input"], 9.0)
                self.assertEqual(config.price_for("m-keep")["input"], 4.0)

                config.save_timezone("UTC")
                self.assertEqual(base_cfg.read_text(encoding="utf-8"), '{"timezone": "system"}\n')
                # How often is kept beside it, and neither takes the other away.
                self.assertEqual(config.save_config({"refresh": 180})["refresh"]["page"], 180)
                config.save_config({"timezone": "Asia/Tokyo"})
                self.assertEqual(config.load_config(), {"timezone": "Asia/Tokyo", "refresh": 180})
                self.assertEqual(config.save_config({"refresh": None})["refresh"], {
                    "seconds": 60, "usual": 60, "least": 30, "most": 3600, "page": 60, "bar": 300})
                config.USER_CONFIG_PATH.write_text('{"timezone": "UTC", "refresh": 5}', encoding="utf-8")  # by hand
                self.assertEqual(config.load_config(), {"timezone": "UTC", "refresh": None})
                self.assertEqual(json.loads(user_cfg.read_text(encoding="utf-8"))["timezone"], "UTC")

    def test_demo_dataset_populates_clean_events(self):
        from tally.demo import populate_demo_db

        with tempfile.TemporaryDirectory() as td:
            demo_db = Path(td) / "demo.db"
            stats = populate_demo_db(demo_db, days=7, seed=7)
            self.assertGreater(stats["events"], 0)
            self.assertGreater(stats["sessions"], 0)
            conn = db.open_db(demo_db)
            try:
                ov = analytics.build_overview(conn, {"range": ["all"]})
                self.assertEqual(ov["totals"]["calls"], stats["events"])
                unpriced = [m["id"] for m in ov["by_model"] if not m["priced"]]
                self.assertEqual(unpriced, [])
            finally:
                conn.close()


class TestAnalyticsAndDST(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        db.init_db(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_dst_day_and_hour_bucketing_los_angeles(self):
        if "America/Los_Angeles" not in config.all_timezones():
            self.skipTest("IANA tzdata not available in this Python environment")
        # 2026-11-01 is US DST fall-back day (PDT UTC-7 -> PST UTC-8 at 02:00 local).
        # 2026-10-31 23:30 PDT == 2026-11-01 06:30:00 UTC -> MUST bucket to 2026-10-31 in LA!
        # With constant PST (-8h) offset bug it would still be 10-31 22:30, so test the reverse:
        # 2026-10-31 00:30 PDT == 2026-10-31 07:30:00 UTC -> with PST (-8h) bug it shifts to 2026-10-30 23:30 (WRONG DAY!)
        ts_pdt = int(dt.datetime(2026, 10, 31, 7, 30, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        ts_pst = int(dt.datetime(2026, 11, 2, 8, 30, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)  # 2026-11-02 00:30 PST

        conn = db.open_db(self.db_path)
        try:
            db.insert_events(conn, [
                db.make_event("e1", "claude", "s1", "Claude Code", "anthropic", "claude-opus-5-5", "turn", ts_pdt, 100, 0, 0, 50),
                db.make_event("e2", "claude", "s1", "Claude Code", "anthropic", "claude-opus-5-5", "turn", ts_pst, 200, 0, 0, 50),
            ])
            conn.commit()
            with mock.patch.dict(config.CONFIG, {"timezone": "America/Los_Angeles"}):
                groups = analytics.fetch_groups(conn, 0, bucket="day")
                buckets = {g.bucket: g.input for g in groups}
                self.assertEqual(buckets.get("2026-10-31"), 100)
                self.assertEqual(buckets.get("2026-11-02"), 200)
                self.assertNotIn("2026-10-30", buckets)
        finally:
            conn.close()

    def test_the_last_24_hours_and_the_hours_of_a_day_around_a_clock_change(self):
        at = lambda *utc: int(dt.datetime(2026, 3, *utc, tzinfo=dt.timezone.utc).timestamp() * 1000)
        with mock.patch.dict(config.CONFIG, {"timezone": "America/New_York"}):
            with mock.patch.object(analytics, "zone_now", return_value=dt.datetime(2026, 3, 9, 1, 30)):  # 05:30 UTC
                info = analytics.parse_range({"range": ["24h"]})
                self.assertEqual(info["start"], at(8, 6))
                keys = analytics.bucket_keys("hour", info["start"], ())
                self.assertEqual((len(keys), keys[0], keys[-1]), (24, "2026-03-08 01", "2026-03-09 01"))
                self.assertNotIn("2026-03-08 02", keys)  # the clock never said it
            with mock.patch.object(analytics, "zone_now", return_value=dt.datetime(2026, 3, 8, 23, 0)):
                start = analytics.parse_range({"range": ["today"]})["start"]
                self.assertEqual(len(analytics.bucket_keys("hour", start, ())), 23)
        with mock.patch.dict(config.CONFIG, {"timezone": "Australia/Lord_Howe"}), \
                mock.patch.object(analytics, "zone_now", return_value=dt.datetime(2026, 10, 4, 23, 10)):  # half an hour is left out
            start = analytics.parse_range({"range": ["today"]})["start"]
            self.assertEqual(analytics.bucket_keys("hour", start, ()), ["2026-10-04 %02d" % hour for hour in range(24)])

    def usage(self, *calls, **query):
        """What the page gets of calls (id, epoch ms, tokens): the total, and the bars that have something."""
        conn = db.open_db(self.db_path)
        try:
            conn.execute("DELETE FROM events")
            db.insert_events(conn, [db.make_event(key, "claude", "s", "Claude Code", "anthropic", "claude-opus-5-5", "turn", ms, n, 0, 0, 0)
                                    for key, ms, n in calls])
            conn.commit()
            args = {key.rstrip("_"): [value] for key, value in query.items()}
            shown = analytics.build_overview(conn, args)
            listed = analytics.build_calls(conn, args)
            self.assertEqual((listed["totals"]["tokens"], sum(row["tokens"] for row in listed["rows"])), (shown["totals"]["tokens"],) * 2)
            bars = [(bar["key"], sum(bar["by_model"].values())) for bar in shown["buckets"]]
            return shown["totals"]["tokens"], [bar for bar in bars if bar[1]], len(bars)
        finally:
            conn.close()

    def test_calls_of_a_clock_that_runs_ahead_wait_for_their_time(self):
        """It is 23:20 on 12-01 in Brisbane. 5 tokens at 22:20, 1 at 23:40 which is this hour's bar, 10 at 01:20 tomorrow."""
        now = dt.datetime(2026, 12, 1, 23, 20)
        with mock.patch.dict(config.CONFIG, {"timezone": "Australia/Brisbane"}), mock.patch.object(analytics, "zone_now", return_value=now):
            ms = config.zone_ms(now)
            calls = ("a", ms - 3_600_000, 5), ("b", ms + 1_200_000, 1), ("c", ms + 7_200_000, 10)
            for name in ("24h", "today", "7d", "30d", "all"):
                total, bars, _ = self.usage(*calls, range=name)
                self.assertEqual((total, sum(n for _, n in bars)), (6, 6), name)
            self.assertEqual(self.usage(*calls, range="24h")[1:], ([("2026-12-01 22", 5), ("2026-12-01 23", 1)], 24))
        with mock.patch.dict(config.CONFIG, {"timezone": "Australia/Brisbane"}), \
                mock.patch.object(analytics, "zone_now", return_value=now + dt.timedelta(hours=2)):
            self.assertEqual(self.usage(*calls, range="all")[:2], (16, [("2026-12-01", 6), ("2026-12-02", 10)]))

    def test_the_widget_ends_where_the_overview_does(self):
        """At 10:12 a call of 12:12 waits, in both."""
        now = dt.datetime(2026, 12, 1, 10, 12)
        with mock.patch.dict(config.CONFIG, {"timezone": "Australia/Brisbane"}), mock.patch.object(analytics, "zone_now", return_value=now):
            self.assertEqual(self.usage(("a", config.zone_ms(now) + 7_200_000, 5), ("b", config.zone_ms(now), 2), range="today")[0], 2)
            conn = db.open_db(self.db_path)
            self.addCleanup(conn.close)
            self.assertEqual(analytics.build_glance(conn)["days"][-1]["tokens"], {"anthropic": 2})

    def test_the_hour_that_comes_twice_has_two_bars(self):
        """In Los Angeles 01:15 on 2026-11-01 is at 08:15 UTC and, with the clock set back, at 09:15 UTC again."""
        at = lambda *utc: int(dt.datetime(2026, *utc, tzinfo=dt.timezone.utc).timestamp() * 1000)
        calls = ("a", at(11, 1, 7, 15), 4), ("b", at(11, 1, 8, 15), 1), ("c", at(11, 1, 9, 15), 2), ("d", at(11, 1, 10, 15), 8)
        with mock.patch.dict(config.CONFIG, {"timezone": "America/Los_Angeles"}):
            total, bars, count = self.usage(*calls, range="custom", from_="2026-11-01", to="2026-11-01")
            self.assertEqual((total, count), (15, 25))
            self.assertEqual([(key[:13], n) for key, n in bars], [("2026-11-01 00", 4), ("2026-11-01 01", 1), ("2026-11-01 01", 2), ("2026-11-01 02", 8)])
            self.assertEqual(len({key for key, _ in bars}), 4)
            for minute, seen in ((dt.datetime(2026, 11, 1, 1, 30), [4, 1]), (dt.datetime(2026, 11, 1, 1, 30, fold=1), [4, 1, 2])):
                with mock.patch.object(analytics, "zone_now", return_value=minute):
                    for name in ("today", "24h"):
                        self.assertEqual([n for _, n in self.usage(*calls, range=name)[1]], seen)
        with mock.patch.dict(config.CONFIG, {"timezone": "Australia/Lord_Howe"}):  # 01:30 to 02:00 twice, from 14:30 and 15:00 UTC
            total, bars, count = self.usage(("a", at(4, 4, 14, 45), 1), ("b", at(4, 4, 15, 15), 2), range="custom", from_="2026-04-05", to="2026-04-05")
            self.assertEqual((total, [n for _, n in bars], count), (3, [1, 2], 25))

    def test_very_small_amounts_are_added_before_they_are_rounded(self):
        """Three days of one token at $0.40 a million: $0.0000004 each and $0.0000012 together."""
        day = 1796083200000
        conn = db.open_db(self.db_path)
        try:
            db.insert_events(conn, [db.make_event(str(n), "claude", "s", "Claude Code", "anthropic", "claude-opus-5-5", "turn",
                                                  day + n * 86_400_000, 1, 0, 0, 0, reported_cost=0.0000004) for n in range(3)])
            shown = analytics.build_overview(conn, {"range": ["custom"], "from": ["2026-11-30"], "to": ["2026-12-05"]})
        finally:
            conn.close()
        bars = sum(cost for bar in shown["buckets"] for cost in bar["cost_by_model"].values())
        for value in (bars, shown["totals"]["cost"], shown["totals"]["cost_parts"]["input"], shown["by_model"][0]["cost"]):
            self.assertAlmostEqual(value, 0.0000012, places=12)

    def test_the_name_of_the_zone(self):
        for chosen, name in (("Australia/Sydney", "Australia/Sydney"), ("UTC", "UTC"), ("UTC+08:00", ""), ("Mars/Olympus", "")):
            with mock.patch.dict(config.CONFIG, {"timezone": chosen}):
                self.assertEqual(config.config_payload()["zone"], name)
        with mock.patch.dict(config.CONFIG, {"timezone": "system"}):
            with mock.patch.dict(os.environ, {"TZ": ":Europe/Berlin"}):
                self.assertEqual(config.config_payload()["zone"], "Europe/Berlin")
            with mock.patch.dict(os.environ, {"TZ": "AEST-10"}):
                self.assertEqual(config.config_payload()["zone"], "")

    def test_sessions_name_every_machine_and_a_missing_price_is_not_hidden(self):
        conn = db.open_db(self.db_path)
        self.addCleanup(conn.close)
        now = int(time.time() * 1000)
        db.insert_events(conn, [db.make_event("e%d" % i, "tool", "s", "Tool", "openai", "model-x", "turn", now - i, 10, 0, 0, 10,
                                              reported_cost=None if i else 0.5) for i in range(3)])
        for i, device in enumerate(("a", "b", "c")):
            conn.execute("UPDATE events SET device=? WHERE id=?", (device, "e%d" % i))
        ov = analytics.build_overview(conn, {})
        self.assertEqual(ov["by_session"][0]["devices"], ["a", "b", "c"])
        model = ov["by_model"][0]
        self.assertEqual((model["priced"], model["unpriced"], model["reported_cost"]), (True, 40, False))
        self.assertEqual([m["priced"] for m in ov["focus_options"]["models"]], [False])
        self.assertEqual(analytics.build_session(conn, {"id": ["s"]})["totals"]["unpriced"], 40)

    def test_the_root_folder_is_a_project(self):
        conn = db.open_db(self.db_path)
        self.addCleanup(conn.close)
        db.insert_events(conn, [db.make_event("a", "claude", "s", "Claude Code", "anthropic", "claude-opus-5-6", "turn", int(time.time() * 1000), 1, 0, 0, 0)])
        db.upsert_sessions(conn, [("claude", "s", "", "/")])
        self.assertEqual([(p["id"], p["label"]) for p in analytics.build_overview(conn, {})["by_project"]], [("/", "/")])
        self.assertEqual(analytics.build_overview(conn, {"project": ["/"]})["totals"]["calls"], 1)

    def test_a_country_that_changed_its_clocks_for_good(self):
        """Almaty went from six to five hours ahead on 1 March 2024, with no summer time before or after."""
        ts = int(dt.datetime(2024, 2, 25, 18, 30, tzinfo=dt.timezone.utc).timestamp() * 1000)  # 00:30 on the 26th
        conn = db.open_db(self.db_path)
        self.addCleanup(conn.close)
        db.insert_events(conn, [db.make_event("e", "claude", "s", "Claude Code", "anthropic", "claude-opus-5-5", "turn", ts, 1, 0, 0, 0)])
        with mock.patch.dict(config.CONFIG, {"timezone": "Asia/Almaty"}):
            self.assertEqual([g.bucket for g in analytics.fetch_groups(conn, 0, bucket="day")], ["2024-02-26"])

    def test_a_better_name_for_a_model_is_due_for_the_next_push(self):
        conn = db.open_db(self.db_path)
        self.addCleanup(conn.close)
        db.insert_events(conn, [db.make_event("e", "codex", "s", "Codex", "openai", "gpt-6-astra", "turn", 1_795_000_000_000, 1, 0, 0, 0)])
        conn.execute("UPDATE events SET model='gpt-6-astra-high', dirty=0")
        conn.commit()
        db.init_db(self.db_path)
        self.assertEqual(tuple(conn.execute("SELECT model, dirty FROM events").fetchone()), ("gpt-6-astra", 1))
        conn.execute("UPDATE events SET dirty=0")
        conn.commit()
        db.init_db(self.db_path)
        self.assertEqual(conn.execute("SELECT dirty FROM events").fetchone()[0], 0)

    def test_glance(self):
        """The same sums as on the page, day by day, and the older days are not added up again each time."""
        noon = config.zone_now().replace(hour=0, minute=0, second=0, microsecond=0)
        ago = lambda days: config.zone_ms(dt.datetime(noon.year, noon.month, noon.day) - dt.timedelta(days=days)) + 1000
        call = lambda key, days, provider="anthropic", model="claude-opus-5-5", tokens=1_000_000: db.make_event(
            key, "claude", "s", "Claude Code", provider, model, "turn", ago(days), tokens, 0, 0, 0)
        conn = db.open_db(self.db_path)
        self.addCleanup(conn.close)
        db.insert_events(conn, [call("a", 0), call("b", 1), call("c", 10), call("d", 10, "openai", "gpt-6.3-astra"),
                                call("e", 10, "deepseek", "deepseek-v4.1-flash"), call("f", 400), call("g", -1),
                                call("k", 20, "deepseek", "deepseek-v4.1-flash", 1)])
        glance = analytics.build_glance(conn)
        self.assertEqual(config.zone_clock_dt(glance["midnight"]).isoformat()[:16], (noon.date() + dt.timedelta(days=1)).isoformat() + "T00:00")
        days = glance["days"]
        self.assertEqual((len(days), days[-1]["key"]), (analytics.GLANCE_DAYS, noon.date().isoformat()))
        self.assertEqual({day["key"]: day["tokens"] for day in days if day["tokens"]}, {
            config.zone_clock_dt(ago(20)).date().isoformat(): {"other": 1},
            config.zone_clock_dt(ago(10)).date().isoformat(): {"anthropic": 1_000_000, "openai": 1_000_000, "other": 1_000_000},
            config.zone_clock_dt(ago(1)).date().isoformat(): {"anthropic": 1_000_000}, noon.date().isoformat(): {"anthropic": 1_000_000}})
        page = {b["key"]: sum(b["cost_by_model"].values()) for b in analytics.build_overview(conn, {"range": ["30d"]})["buckets"]}
        for day in days[-30:]:
            self.assertAlmostEqual(sum(day["cost"].values()), page[day["key"]], places=6)
        self.assertAlmostEqual(days[-21]["cost"]["other"] * 1_000_000, days[-11]["cost"]["other"], places=9) # nothing is rounded before it is added up
        # Tokens without a price are said to be so, today and in the days that are kept.
        self.assertEqual({day["unpriced"] for day in days}, {0})
        db.insert_events(conn, [call(key, ago, "nobody", "nobody-1", 7) for key, ago in (("n0", 0), ("n10", 10))])
        for _ in range(2):
            days = analytics.build_glance(conn)["days"]
            self.assertEqual([days[-1 - n]["unpriced"] for n in (0, 1, 10)], [7, 0, 7])
        db.insert_events(conn, [call("h", 0), call("i", 1)])
        with mock.patch.object(analytics, "fetch_groups", wraps=analytics.fetch_groups) as added:
            days = analytics.build_glance(conn)["days"]
        self.assertEqual(added.call_count, 1)
        self.assertEqual([days[-1 - n]["tokens"]["anthropic"] for n in (0, 1, 10)], [2_000_000, 2_000_000, 1_000_000])
        db.insert_events(conn, [call("j", 10)])  # the logs of older days are read after the first look
        self.assertEqual(analytics.build_glance(conn)["days"][-11]["tokens"]["anthropic"], 2_000_000)

    def test_reported_cost_and_deterministic_provider(self):
        now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
        conn = db.open_db(self.db_path)
        try:
            db.insert_events(conn, [
                db.make_event("d1", "devin", "sd1", "Devin", "devin", "claude-opus-5-5", "turn", now_ms, 1_000_000, 0, 0, 0),
                db.make_event("c1", "claude", "sc1", "Claude Code", "anthropic", "claude-opus-5-5", "turn", now_ms, 1_000_000, 0, 0, 0),
                db.make_event("g1", "grokbot", "sg1", "GrokBot", "xai", "grok-bot-default", "turn", now_ms, 500, 10_000, 0, 200, reported_cost=2.5),
            ])
            db.upsert_sessions(conn, [
                ("devin", "sd1", "Devin Task", "/Users/demo/projects/demo"),
                ("claude", "sc1", "Claude Task", "/Users/demo/projects/demo"),
                ("grokbot", "sg1", "Grok Session", ""),
            ])
            conn.commit()

            ov = analytics.build_overview(conn, {"range": ["7d"]})
            by_model = {m["id"]: m for m in ov["by_model"]}
            # Provider for claude-opus-5-5 MUST be anthropic even though Devin used it too
            self.assertEqual(by_model["claude-opus-5-5"]["provider"], "anthropic")
            # grok-bot-default MUST be priced via reported_cost ($2.50)
            self.assertTrue(by_model["grok-bot-default"]["priced"])
            self.assertTrue(by_model["grok-bot-default"]["reported_cost"])
            self.assertAlmostEqual(by_model["grok-bot-default"]["cost"], 2.5, places=6)
            self.assertEqual(len(ov["by_session"]), 3)
            self.assertFalse(ov["sessions_truncated"])
            self.assertNotIn("saved", ov["totals"])
            self.assertNotIn("no_cache_cost", ov["totals"])
            # Regression check: the buckets MUST match total calls (not silently 0)
            self.assertEqual(sum(parts[0] for b in ov["buckets"] for parts in b["parts_by_model"].values()), 3)

            # Calls sorting by cost should put $4.00 rows before $2.50 row
            calls = analytics.build_calls(conn, {"range": ["7d"], "sort": ["cost"], "dir": ["desc"]})
            self.assertEqual(len(calls["rows"]), 3)
            self.assertEqual(calls["rows"][-1]["id"], "g1")
            self.assertTrue(calls["rows"][-1]["reported_cost"])
            # Unpriced filter MUST NOT include reported_cost events
            unp = analytics.build_calls(conn, {"range": ["7d"], "unpriced": ["1"]})
            self.assertEqual(unp["total"], 0)
        finally:
            conn.close()


    def test_variant_fingerprint_detection_and_analytics(self):
        self.assertTrue(config.is_variant_fingerprint("gemini-4-neon", "gemini-4-neon-r"))
        self.assertTrue(config.is_variant_fingerprint("gemini-4-neon", "gemini-4-neon-s"))
        self.assertTrue(config.is_variant_fingerprint("gemini-4-argon", "gemini-4-argon-trial"))
        self.assertTrue(config.is_variant_fingerprint("deepseek-v4.1-flash", "deepseek-v4.1-flash-1017"))
        self.assertTrue(config.is_variant_fingerprint("claude-opus-5-5", "claude-opus-5-5-20261201"))
        self.assertTrue(config.is_variant_fingerprint("swe-2.1", "devin/swe-2-1-preview"))
        self.assertFalse(config.is_variant_fingerprint("gemini-4-neon", "gemini-4-neon"))
        self.assertFalse(config.is_variant_fingerprint("gemini-4-neon", "gemini-4-neon-xhigh"))
        self.assertFalse(config.is_variant_fingerprint("grok-4.7", "grok-4.7-xhigh-fast"))
        self.assertFalse(config.is_variant_fingerprint("swe-2.1", "swe-2-1-xhigh"))
        self.assertFalse(config.is_variant_fingerprint("deepseek-v4.1-flash", "deepseek-flash"))
        self.assertFalse(config.is_variant_fingerprint("gpt-6.2-sol", "gpt-6.2-sol (xhigh)"))
        self.assertEqual(config.canonical_model("gemini-helium-xhigh"), "gemini-4-helium")
        self.assertEqual(config.canonical_model("gemini-helium-high"), "gemini-4-helium")
        self.assertEqual(config.canonical_model("Gemini Helium (XHigh)"), "gemini-4-helium")
        self.assertEqual(config.model_label("gemini-4-helium"), "Gemini 4 Helium")
        self.assertFalse(config.is_variant_fingerprint("gemini-4-helium", "gemini-4-helium"))
        self.assertTrue(config.is_variant_fingerprint("gemini-4-helium", "gemini-4-helium-r"))

        now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
        conn = db.open_db(self.db_path)
        try:
            db.insert_events(conn, [
                db.make_event("a1", "antigravity", "sa1", "Antigravity", "google", "gemini-4-neon-xhigh", "turn", now_ms, 1000, 9000, 0, 200, raw_model="gemini-4-neon-xhigh", fingerprint="gemini-4-neon"),
                db.make_event("a2", "antigravity", "sa1", "Antigravity", "google", "gemini-4-neon-xhigh", "turn", now_ms + 1000, 1200, 9500, 0, 300, raw_model="gemini-4-neon-xhigh", fingerprint="gemini-4-neon-r"),
                db.make_event("c1", "codex", "sc1", "Codex", "openai", "gpt-6.2-sol", "turn", now_ms + 2000, 500, 4000, 0, 100, raw_model="gpt-6.2-sol (xhigh)", fingerprint="gpt-6.2-sol"),
            ])
            db.upsert_sessions(conn, [("antigravity", "sa1", "Neon XHigh Test", ""), ("codex", "sc1", "Codex Test", "")])
            conn.commit()

            names = analytics.build_names(conn, {"range": ["7d"]})["names"]
            self.assertEqual({(n["id"], n["model"], n["kind"]): [(e["effort"], e["calls"]) for e in n["efforts"]] for n in names}, {
                ("gemini-4-neon", "gemini-4-neon", ""): [("xhigh", 1)],
                ("gemini-4-neon-r", "gemini-4-neon", "variant"): [("xhigh", 1)],
                ("gpt-6.2-sol", "gpt-6.2-sol", ""): [("xhigh", 1)],
            })

            sess = analytics.build_session(conn, {"source": ["antigravity"], "id": ["sa1"]})
            self.assertEqual(len(sess["fingerprint_switches"]), 1)
            self.assertEqual(sess["fingerprint_switches"][0]["from"], "gemini-4-neon")
            self.assertEqual(sess["fingerprint_switches"][0]["to"], "gemini-4-neon-r")

            filtered = analytics.build_calls(conn, {"range": ["7d"], "fingerprint": ["gemini-4-neon-r"]})
            self.assertEqual(filtered["total"], 1)
            self.assertEqual(filtered["rows"][0]["fingerprint"], "gemini-4-neon-r")
            self.assertTrue(filtered["rows"][0]["is_variant"])
        finally:
            conn.close()

    def test_exact_names(self):
        """The name a provider answers with, apart from what the tools wrap around it."""
        for model, answered, want in (
            ("claude-opus-5-6", "claude-opus-5-6", ("claude-opus-5-6", "")),
            ("claude-haiku-4-5", "claude-haiku-4-5-20251001", ("claude-haiku-4-5-20251001", "dated")),
            ("gemini-4-argon", "gemini-4-argon-trial", ("gemini-4-argon-trial", "trial")),
            ("swe-2.1", "devin/swe-2-1-preview", ("swe-2-1-preview", "trial")),
            ("gemini-4-hydrogen", "gemini-4-hydrogen-tiered-high", ("gemini-4-hydrogen", "")),
            ("gemini-4-neon", "Gemini 4 Neon (High)", ("gemini-4-neon", "")),
            ("grok-4.7", "grok-4.7-build-fast", ("grok-4.7-build-fast", "variant")),
            ("qwen3-preview", "qwen3-preview", ("qwen3-preview", "trial")),
            ("gemini-4-argon", "gemini-4-argon-persistent", ("gemini-4-argon", "")),
            ("gemini-4-neon", "gemini-4-neon-preview-high", ("gemini-4-neon-preview", "trial")),
            ("gemini-4-neon", "gemini-4-neon-preview-low", ("gemini-4-neon-preview", "trial")),
        ):
            self.assertEqual(config.exact_name(model, answered), want)
        for model, raw, want in (
            ("gpt-6.3-astra", "gpt-6.3-astra (persistent)", "persistent"), ("gemini-4-neon", "gemini-4-neon-xhigh", "xhigh"),
            ("claude-opus-5-6", "claude-opus-5-6 (max) [fast]", "max"), ("qwen3-max", "qwen3-max", ""),
            ("gpt-6.2-sol", "gpt-6.2-sol", ""), ("gemini-4-helium", "Gemini 4 Helium (High)", "high"),
        ):
            self.assertEqual(config.effort_of(model, raw), want)

    def test_another_name_is_not_another_model(self):
        """Only two different models of the price list are said to stand in for each other."""
        for model, answered in (("gpt-5", "router/gpt-5"), ("gpt-5-mini", "gpt-5-mini-20261228"), ("o3", "OpenAI o3"),
                                ("deepseek-v4.1-flash", "deepseek-v4-1-flash-1017-max"), ("claude-haiku-4-5", "claude-haiku-4-5-20251001"),
                                ("gemini-4-neon", "Gemini 4 Neon (High)"), ("gemini-4-neon", "")):
            self.assertEqual(analytics.answerer(model, answered), model)
            self.assertEqual(analytics.asked_instead(model, answered), set())
        self.assertEqual(analytics.answerer("gemini-4-neon", "gemini-4-argon-trial"), "gemini-4-argon")
        self.assertEqual(analytics.asked_instead("claude-sonnet-5-6", "claude-opus-5-6 (max) [fast]"), {"Claude Opus 5.6"})
        self.assertEqual(analytics.asked_instead("claude-sonnet-5-6", "sonnet"), set())

    def test_names_ever_seen(self):
        """Another model than the one asked for is told, and a trial name stays listed after the stretch of time looked at."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.open_db(path)
            now, day = int(dt.datetime.now().timestamp() * 1000), 86_400_000
            db.insert_events(conn, [
                db.make_event("old", "antigravity", "s", "Antigravity", "google", "gemini-4-argon-high", "turn", now - 40 * day, 10, 0, 0, 10, raw_model="gemini-4-argon-high", fingerprint="gemini-4-argon-trial"),
                db.make_event("a", "claude", "s", "Claude Code", "anthropic", "claude-sonnet-5-6", "turn", now, 10, 0, 0, 10, raw_model="claude-opus-5-6 (high)", fingerprint="claude-sonnet-5-6"),
                db.make_event("b", "antigravity", "s", "Antigravity", "google", "gemini-4-neon", "turn", now, 10, 0, 0, 10, raw_model="MODEL_PLACEHOLDER_M535", fingerprint="gemini-4-neon"),
                db.make_event("c", "codex", "s", "Codex", "openai", "gpt-6-astra", "turn", now, 10, 0, 0, 10, raw_model="gpt-6-astra (ultra)", fingerprint="gpt-6-astra"),
                db.make_event("d", "antigravity", "s", "Antigravity", "google", "gemini-4-neon", "turn", now, 10, 0, 0, 10, raw_model="gemini-4-neon-high", fingerprint="gemini-4-argon"),
            ])
            conn.commit()
            answer = analytics.build_names(conn, {"range": ["24h"]})
            self.assertEqual({n["id"]: n["asked"] for n in answer["names"]}, {"claude-sonnet-5-6": ["Claude Opus 5.6"], "gemini-4-neon": [], "gpt-6-astra": [], "gemini-4-argon": ["Gemini 4 Neon"]})
            seen = {n["id"]: n for n in answer["seen"]}
            self.assertEqual(set(seen), {"gemini-4-argon-trial", "claude-sonnet-5-6", "gemini-4-neon", "gpt-6-astra", "gemini-4-argon"})
            # Another model answered: it is called by its own name, and counted where the call is counted.
            self.assertEqual([seen["gemini-4-argon"][k] for k in ("label", "model", "kind")], ["Gemini 4 Argon", "gemini-4-neon", ""])
            self.assertEqual((seen["gemini-4-argon-trial"]["first"], seen["gemini-4-argon-trial"]["kind"]), (now - 40 * day, "trial"))
            self.assertEqual(answer["since"], now - 40 * day)
            conn.close()

    def test_custom_timezones_fixed_offsets_and_case_insensitive_iana(self):
        self.assertEqual(config.parse_fixed_offset("UTC+8")[0], "UTC+08:00")
        self.assertEqual(config.parse_fixed_offset("+05:30")[0], "UTC+05:30")
        self.assertEqual(config.parse_fixed_offset("GMT-4")[0], "UTC-04:00")
        self.assertEqual(config.parse_fixed_offset("utc")[0], "UTC")
        self.assertIsNone(config.parse_fixed_offset("UTC+25:00"))
        self.assertIsNone(config.parse_fixed_offset("UTC+14:30"))

        with tempfile.TemporaryDirectory() as td:
            user_cfg = Path(td) / "config.json"
            with mock.patch.object(config, "USER_CONFIG_PATH", user_cfg), \
                 mock.patch.dict(config.CONFIG, {"timezone": "system"}, clear=True):
                res = config.save_timezone("+05:30")
                self.assertEqual(res["timezone"], "UTC+05:30")
                self.assertEqual(res["offset"], "UTC+05:30")
                self.assertIn("all_zones", res)
                self.assertEqual(config.zone_offset(1795500000000), 5 * 3600 + 30 * 60)
                if "Asia/Seoul" in config.all_timezones():
                    res2 = config.save_timezone("asia/seoul")
                    self.assertEqual(res2["timezone"], "Asia/Seoul")
                with self.assertRaises(ValueError):
                    config.save_timezone("Mars/Olympus_Mons")

    def test_custom_date_range_upper_bound_buckets_and_validation(self):
        # Insert 3 events across 3 distinct UTC days: Nov 10, Nov 12, Nov 15
        ms_10 = int(dt.datetime(2026, 11, 10, 12, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        ms_12 = int(dt.datetime(2026, 11, 12, 9, 30, tzinfo=dt.timezone.utc).timestamp() * 1000)
        ms_15 = int(dt.datetime(2026, 11, 15, 18, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        conn = db.open_db(self.db_path)
        try:
            db.insert_events(conn, [
                db.make_event("e10", "claude", "s10", "Claude Code", "anthropic", "claude-opus-5-5", "turn", ms_10, 100, 0, 0, 10),
                db.make_event("e12", "claude", "s12", "Claude Code", "anthropic", "claude-opus-5-5", "turn", ms_12, 200, 0, 0, 20),
                db.make_event("e15", "codex", "s15", "Codex", "openai", "gpt-6.2-sol", "turn", ms_15, 400, 0, 0, 40),
            ])
            db.upsert_sessions(conn, [
                ("claude", "s10", "Day 10", r"C:\Users\demo\repo"),
                ("claude", "s12", "Day 12", "/Users/demo/repo"),
                ("codex", "s15", "Day 15", "/Users/demo/repo"),
            ])
            conn.commit()
            with mock.patch.dict(config.CONFIG, {"timezone": "UTC"}):
                # Multi-day custom range: Nov 11..Nov 13 -> ONLY Nov 12 included
                ov = analytics.build_overview(conn, {"range": ["custom"], "from": ["2026-11-11"], "to": ["2026-11-13"]})
                self.assertEqual(ov["unit"], "day")
                self.assertEqual(ov["totals"]["calls"], 1)
                self.assertEqual([b["key"] for b in ov["buckets"]], ["2026-11-11", "2026-11-12", "2026-11-13"])

                calls = analytics.build_calls(conn, {"range": ["custom"], "from": ["2026-11-11"], "to": ["2026-11-13"]})
                self.assertEqual(calls["total"], 1)
                self.assertEqual(calls["rows"][0]["id"], "e12")

                # Single-day custom range -> hourly unit (24 hourly buckets)
                ov_day = analytics.build_overview(conn, {"range": ["custom"], "from": ["2026-11-12"], "to": ["2026-11-12"]})
                self.assertEqual(ov_day["unit"], "hour")
                self.assertEqual(len(ov_day["buckets"]), 24)
                self.assertEqual(ov_day["totals"]["calls"], 1)

                # Invalid order rejected
                with self.assertRaises(ValueError):
                    analytics.parse_range({"range": ["custom"], "from": ["2026-11-15"], "to": ["2026-11-10"]})

            # Windows project path basename extraction
            self.assertEqual(analytics.project_label(r"C:\Users\demo\my-app\\"), "my-app")
        finally:
            conn.close()

    def test_copies_of_a_project_count_as_one(self):
        """Work copies, subfolders and other machines' paths belong to the project, in the list and in the filter."""
        same = ("/Users/a/Developer/Shop", "/Users/a/Desktop/Shop/api/src", "/Users/a/.t3/worktrees/Shop/t3-1-2",
                "/Users/a/.codex/worktrees/fix/Shop", "/var/lib/openbot/Developer/Shop", "/Users/a/Developer/Shop/.claude/worktrees/x")
        self.assertEqual({analytics.project_key(p) for p in same + ("Shop",)}, {"Shop"})
        for path in ("/Users/a/.t3/scratch/2026-11-23-x", "/private/tmp", "/tmp/x/y", "/var/folders/lt/_7/T/agents-Un/antigravity"):
            self.assertEqual(analytics.project_key(path), "临时文件夹")
        self.assertEqual([analytics.project_label(p) for p in ("/Users/a", "/Users/a/.agents", "/srv/x/y", "")], ["~", ".agents", "y", "未记录"])
        now = int(time.time() * 1000)
        with tempfile.TemporaryDirectory() as tmp:
            db.init_db(Path(tmp) / "t.db")
            with closing(db.open_db(Path(tmp) / "t.db")) as conn:
                for i, path in enumerate(same + ("/Users/a/Developer/Other",)):
                    db.insert_events(conn, [db.make_event("e%d" % i, "claude", "s%d" % i, "Claude Code", "anthropic", "claude-opus-5-6", "turn", now, 1, 0, 0, 0)])
                    db.upsert_sessions(conn, [("claude", "s%d" % i, "t", path)])
                answer = analytics.build_overview(conn, {"range": ["24h"]})
                self.assertEqual([(p["id"], p["tokens"]) for p in answer["by_project"]], [("Shop", 6), ("Other", 1)])
                for picked in ("Shop", same[2]):
                    self.assertEqual(analytics.build_overview(conn, {"range": ["24h"], "project": [picked]})["totals"]["tokens"], 6)
                light = analytics.build_overview(conn, {"range": ["24h"], "lists": ["0"]})
                self.assertEqual((light["totals"], len(answer["by_session"])), (answer["totals"], 7))
                self.assertEqual({**light, "generated_at": 0}, {k: v for k, v in {**answer, "generated_at": 0}.items() if k in light})
                self.assertFalse({"by_session", "by_project"} & set(light))

    def test_model_speed_metrics_sorting_and_outlier_guard(self):
        now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
        conn = db.open_db(self.db_path)
        try:
            db.insert_events(conn, [
                # Fast model: 600 out in 4000ms (150 tok/s), TTFT 1000ms -> decode 600/3s = 200 tok/s
                db.make_event("s1", "antigravity", "sess1", "Antigravity", "google", "gemini-4-neon", "turn", now_ms, 500, 5000, 0, 600, duration_ms=4000, ttft_ms=1000),
                # Same model with thinking-in-TTFT artifact (ttft >= 95% of dur): included in e2e & avg_ttft, excluded from decode_tps!
                db.make_event("s2", "devin", "sess2", "Devin", "google", "gemini-4-neon", "turn", now_ms + 1000, 500, 5000, 0, 400, duration_ms=6000, ttft_ms=5900),
                # Slower model: 250 out in 5000ms (50 tok/s), no TTFT
                db.make_event("s3", "pi", "sess3", "Pi", "anthropic", "claude-opus-5-5", "turn", now_ms + 2000, 200, 1000, 0, 250, duration_ms=5000),
                # Model without timing: tps must be None and must not pollute weighted averages
                db.make_event("s4", "dsbot", "sess4", "DS Bot", "deepseek", "deepseek-v4.1-flash", "turn", now_ms + 3000, 200, 1000, 0, 1000),
            ])
            conn.commit()

            ov = analytics.build_overview(conn, {"range": ["7d"]})
            by_m = {m["id"]: m for m in ov["by_model"]}

            # gemini-4-neon: (600 + 400) / (4s + 6s) = 100.0 tok/s e2e; decode_tps only uses s1 -> 200.0 tok/s
            g = by_m["gemini-4-neon"]
            self.assertEqual(g["tps"], 100.0)
            self.assertEqual(g["decode_tps"], 200.0)
            self.assertEqual(g["avg_ttft_ms"], 3450)
            self.assertEqual(g["times"], [600, 3000, 6900, 2, 1000, 10000])
            hours = [b for b in ov["buckets"] if b["times_by_model"]]
            self.assertEqual([sum(v) for v in zip(*(b["times_by_model"]["gemini-4-neon"] for b in hours))], g["times"])
            self.assertEqual([sum(v) for v in zip(*(b["parts_by_model"]["gemini-4-neon"] for b in hours))],
                             [g[key] for key in ("calls", "input", "cache_read", "cache_write", "output", "unpriced")])
            self.assertFalse(any("deepseek-v4.1-flash" in b["times_by_model"] for b in hours))

            # claude-opus-5-5: 250 / 5s = 50.0 tok/s, no TTFT
            c = by_m["claude-opus-5-5"]
            self.assertEqual(c["tps"], 50.0)
            self.assertIsNone(c["decode_tps"])
            self.assertIsNone(c["avg_ttft_ms"])

            # deepseek-v4.1-flash: no timing
            d = by_m["deepseek-v4.1-flash"]
            self.assertIsNone(d["tps"])

            # Totals weighted average: (600+400+250) / (4+6+5) = 1250 / 15 = 83.3 tok/s (ignores untimed s4)
            self.assertEqual(ov["totals"]["tps"], 83.3)

            # Calls sorting by tps DESC puts timed rows in order (150, 66.7, 50) and untimed last
            calls_desc = analytics.build_calls(conn, {"range": ["7d"], "sort": ["tps"], "dir": ["desc"]})
            self.assertEqual([r["id"] for r in calls_desc["rows"]], ["s1", "s2", "s3", "s4"])
            self.assertEqual(calls_desc["rows"][0]["tps"], 150.0)
            self.assertEqual(calls_desc["rows"][0]["decode_tps"], 200.0)
            self.assertIsNone(calls_desc["rows"][1]["decode_tps"])  # outlier guarded!
            self.assertIsNone(calls_desc["rows"][3]["tps"])

            # Calls sorting by tps ASC still keeps untimed rows at the bottom (50, 66.7, 150, None)
            calls_asc = analytics.build_calls(conn, {"range": ["7d"], "sort": ["tps"], "dir": ["asc"]})
            self.assertEqual([r["id"] for r in calls_asc["rows"]], ["s3", "s2", "s1", "s4"])

            # Calls sorting by decode_tps DESC uses pure decode speed (200, fallback 66.7, fallback 50, None)
            dec_desc = analytics.build_calls(conn, {"range": ["7d"], "sort": ["decode_tps"], "dir": ["desc"]})
            self.assertEqual([r["id"] for r in dec_desc["rows"]], ["s1", "s2", "s3", "s4"])

            # Session detail exposes per-turn speed and model speed
            sess = analytics.build_session(conn, {"source": ["antigravity"], "id": ["sess1"]})
            self.assertEqual(sess["totals"]["tps"], 150.0)
            self.assertEqual(sess["turns"][0]["duration_ms"], 4000)
            self.assertEqual(sess["turns"][0]["ttft_ms"], 1000)
            self.assertEqual(sess["turns"][0]["tps"], 150.0)
            self.assertEqual(sess["turns"][0]["decode_tps"], 200.0)
        finally:
            conn.close()

    def test_long_prompts_cost_the_long_price_everywhere(self):
        price = {"label": "M", "input": 1.0, "output": 10.0, "cache_read": 0.0, "cache_write": 0.0,
                 "long": {"over": 272000, "input": 2.0, "output": 15.0, "cache_read": 0.0, "cache_write": 0.0}}
        prices = {"providers": {}, "models": {"m": price}, "aliases": {}}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(config, "get_prices", return_value=prices), \
                mock.patch.object(analytics, "get_prices", return_value=prices), mock.patch.dict(config._PRICE_CACHE, clear=True):
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.open_db(path)
            now = int(dt.datetime.now().timestamp() * 1000)
            db.insert_events(conn, [
                db.make_event("short", "codex", "s", "Codex", "openai", "m", "turn", now, 272_000, 0, 0, 100_000),
                db.make_event("long", "codex", "s", "Codex", "openai", "m", "turn", now, 1_000_000, 0, 0, 100_000),
            ])
            want = (0.272 + 1.0) + (2.0 + 1.5)
            ov = analytics.build_overview(conn, {})
            for name, got in {
                "totals": ov["totals"]["cost"], "model": ov["by_model"][0]["cost"],
                "session": ov["by_session"][0]["cost"], "machine": sum(d["cost"] for d in ov["by_device"]),
                "bucket": sum(sum(b["cost_by_model"].values()) for b in ov["buckets"]), "name": sum(n["cost"] for n in analytics.build_names(conn, {})["names"]),
                "detail": analytics.build_session(conn, {"id": ["s"]})["totals"]["cost"],
                "calls": sum(r["cost"] for r in analytics.build_calls(conn, {"sort": ["cost"]})["rows"]),
            }.items():
                self.assertAlmostEqual(got, want, places=5, msg=name)
            self.assertEqual([r["id"] for r in analytics.build_calls(conn, {"sort": ["cost"]})["rows"]], ["long", "short"])
            conn.close()

    def test_usage_by_machine(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db.init_db(path)
            conn = db.open_db(path)
            now = int(dt.datetime.now().timestamp() * 1000)
            for i, (device, tokens) in enumerate((("laptop", 600), ("server", 300), ("account", 100))):
                source = "cursor" if device == "account" else "claude"
                conn.execute(db.upsert_sql(("device",)), db.make_event(
                    "e%d" % i, source, "s%d" % i, source, "x", "m", "turn", now, tokens, 0, 0, 0) + (device,))
            conn.execute("INSERT INTO devices (id, seen) VALUES ('laptop', ?), ('server', ?)", (now, now - 5 * 3_600_000))

            both = analytics.build_overview(conn, {})
            self.assertEqual([(d["id"], d["tokens"], d["state"]) for d in both["by_device"]],
                             [("laptop", 600, "ok"), ("desktop", 0, "never"), ("server", 300, "stale"), ("account", 100, "account")])
            one = analytics.build_overview(conn, {"device": ["server"]})
            self.assertEqual(one["totals"]["tokens"], 300)
            self.assertEqual(len(one["by_device"]), 4)  # the others stay visible
            self.assertEqual(one["by_session"][0]["devices"], ["server"])
            calls = analytics.build_calls(conn, {"device": ["laptop"]})
            self.assertEqual([r["device"] for r in calls["rows"]], ["laptop"])
            conn.close()


if __name__ == "__main__":
    unittest.main()
