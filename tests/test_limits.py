"""How full the plans are: what each tool wrote down, and what becomes of it when several tools and machines know the same."""

import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from tally import db, limits
from tally.ingest import codex, plans

HOUR = 3_600_000
NOW = 1_798_436_000_000
WEEK = 10_080


def iso(ms):
    return limits.time.strftime("%Y-%m-%dT%H:%M:%SZ", limits.time.gmtime(ms / 1000))


def plan(used=50, left=40, at=NOW, minutes=WEEK, provider="anthropic", tag="", scope="", **more):
    window = {"scope": scope, "minutes": minutes, "used": used, "resets": NOW + left * HOUR if left else None}
    return {"provider": provider, "name": "Claude", "plan": tag, "at": at, "windows": [window], **more}


class TestMerge(unittest.TestCase):
    def merge(self, *plans, now=NOW):
        return [(x["plan"], [(w["scope"], w["used"]) for w in x["windows"]]) for x in limits.merge(plans, now)]

    def test_one_account_known_to_several(self):
        old, new = plan(40, at=NOW - HOUR, tag="Max"), plan(50)
        new["windows"][0]["resets"] += 60_000  # another tool, a minute off
        self.assertEqual(self.merge(old, new), [("Max", [("", 50)])])
        old["windows"].append({"scope": "Opus", "minutes": WEEK, "used": 9, "resets": NOW + 40 * HOUR})
        self.assertEqual(self.merge(new, old), [("Max", [("", 50), ("Opus", 9)])])

    def test_two_accounts_of_one_company(self):
        self.assertCountEqual(self.merge(plan(50), plan(20, left=90)), [("", [("", 50)]), ("", [("", 20)])])

    def test_nobody_knows_whether_it_is_another_account(self):
        # A week that was started again early, or a plan that was changed: the older one is shown for one more day.
        for new in (plan(5, left=162), plan(0, left=None), plan(5, tag="Max")):
            old = plan(37, at=NOW - 7 * HOUR, tag="Pro" if new["plan"] else "")
            with self.subTest(new=new):
                self.assertEqual(sorted(x["windows"][0]["used"] for x in limits.merge([new, old], NOW)), sorted([new["windows"][0]["used"], 37]))
                self.assertEqual([x["windows"][0]["used"] for x in limits.merge([{**new, "at": NOW + 18 * HOUR}, old], NOW + 18 * HOUR)], [new["windows"][0]["used"]])

    def test_no_account_gets_lost(self):
        minute = NOW - 60_000
        self.assertCountEqual(self.merge(plan(57, left=48), plan(20, left=91, at=minute)), [("", [("", 57)]), ("", [("", 20)])])
        self.assertCountEqual(self.merge(plan(10, left=167), plan(81, left=91, at=NOW - 2 * HOUR)), [("", [("", 81)]), ("", [("", 10)])])
        # One that has not started is not the other one that has.
        self.assertEqual(self.merge(plan(0, left=None), plan(57, at=minute)), [("", [("", 0)]), ("", [("", 57)])])
        self.assertEqual(self.merge(plan(57), plan(0, left=None, at=minute)), [("", [("", 0)]), ("", [("", 57)])])
        # Nor is it when both only say how much of one model is left.
        self.assertCountEqual(self.merge(plan(9, left=90, scope="Opus"), plan(8, left=50, scope="Opus")), [("", [("Opus", 8)]), ("", [("Opus", 9)])])

    def test_two_tools_of_one_company_are_two_plans(self):
        antigravity = plan(10, left=3, minutes=300, provider="google", name="Antigravity")
        gemini = plan(20, left=20, minutes=1440, provider="google", at=NOW - 25 * HOUR, name="Gemini")
        self.assertEqual([x["name"] for x in limits.merge([antigravity, gemini], NOW)], ["Antigravity", "Gemini"])
        self.assertEqual(len(limits.remember([antigravity], gemini)), 2)

    def test_what_another_machine_says_is_taken_by_the_same_rules(self):
        window = lambda **more: {"scope": "", "minutes": WEEK, "used": 57.123456, "resets": NOW + HOUR, **more}
        given = {**plan(), "plan": "Claude Max 20x Subscription",
                 "windows": [window(scope="Claude weekly"), window(minutes=300, used=0, resets=NOW + 300 * 60_000)]}
        self.assertEqual(limits.received(given, NOW), {**plan(), "plan": "Max 20x", "windows": [
            window(scope="Claude", used=57.1), window(minutes=300, used=0, resets=None)]})

    def test_the_longest_window_decides(self):
        # Two accounts whose 5 hours end at the same time, and only the week of one model tells them apart.
        given = [plan(1, left=3, minutes=300), plan(2, left=3, minutes=300)]
        for x, left in zip(given, (50, 90)):
            x["windows"].append({"scope": "Opus", "minutes": WEEK, "used": 5, "resets": NOW + left * HOUR})
        self.assertEqual(len(limits.merge(given, NOW)), 2)
        self.assertEqual(len(limits.remember([given[0]], given[1])), 2)

    def test_the_first_call_of_a_week(self):
        before = limits.window("", WEEK, 0, NOW + WEEK * limits.MINUTE, NOW)
        self.assertIsNone(before["resets"])
        few, more = limits.window("", WEEK, .4, NOW + WEEK * limits.MINUTE, NOW), limits.window("", WEEK, 1.1, NOW + WEEK * limits.MINUTE, NOW + HOUR)
        given = [{**plan(), "at": at, "windows": [w]} for at, w in ((NOW, before), (NOW, few), (NOW + HOUR, more))]
        self.assertEqual(self.merge(*given, now=NOW + HOUR), [("", [("", 1.1)])])

    def test_never_more_than_a_hub_takes(self):
        scoped, general = plan(5), plan(6, at=NOW - 1)
        scoped["windows"] = [{**scoped["windows"][0], "scope": "Opus %d" % n} for n in range(limits.MOST)]
        found, = limits.merge([scoped, general], NOW)
        self.assertEqual(found["windows"][0]["scope"], "")
        self.assertIsNotNone(limits.received(found, NOW))

    def test_plans(self):
        self.assertEqual(self.merge(plan(50, tag="Max"), plan(20, tag="Pro")), [("Max", [("", 50)]), ("Pro", [("", 20)])])
        self.assertEqual(self.merge(plan(50, tag="Pro"), plan(20, tag="Pro 5x", at=NOW - HOUR)), [("Pro 5x", [("", 50)])])

    def test_an_account_nobody_uses_any_more(self):
        month = {"left": 500, "minutes": 43_200}
        self.assertEqual(self.merge(plan(50, at=NOW - 6 * 24 * HOUR, **month)), [("", [("", 50)])])
        self.assertEqual(self.merge(plan(50, at=NOW - 8 * 24 * HOUR, **month)), [])

    def test_what_has_started_again_is_not_known_any_more(self):
        self.assertEqual(self.merge(plan(97, left=2), now=NOW + 3 * HOUR), [])
        self.assertEqual(self.merge(plan(0, left=None, minutes=300), now=NOW + 6 * HOUR), [])

    def test_two_that_look_the_same_keep_their_places(self):
        """A widget may be about the second one, also after the week of the first one has started again."""
        week, later = WEEK / 60, NOW + 30 * HOUR
        self.assertEqual(self.merge(plan(1, 20, tag="Pro"), plan(2, 100, tag="Pro", at=NOW - 1)), [("Pro", [("", 1)]), ("Pro", [("", 2)])][::self.first(20, 100)])
        self.assertEqual(self.merge(plan(1, 20 + week, tag="Pro", at=later), plan(2, 100, tag="Pro", at=later - 1), now=later), [("Pro", [("", 1)]), ("Pro", [("", 2)])][::self.first(20, 100)])

    @staticmethod
    def first(a, b):
        return 1 if (NOW + a * HOUR) % (WEEK * 60_000) < (NOW + b * HOUR) % (WEEK * 60_000) else -1

    def test_nothing_given_is_changed(self):
        given = [plan(50), plan(40, at=NOW - HOUR, scope="Opus")]
        before = json.dumps(given)
        limits.merge(given, NOW)
        self.assertEqual(json.dumps(given), before)


class TestWords(unittest.TestCase):
    """Only words that plans and models are called by are kept."""

    def test_plans(self):
        for label, name in (("Claude Max Subscription", "Max"), ("ChatGPT Pro 5x Subscription", "Pro 5x"), ("Claude Max 20x", "Max 20x"), ("plus", "Plus"),
                            ("Claude Alice Subscription", ""), ("Pro Alice", ""), ("someone@example.invalid", ""), ("Google account", ""),
                            ("Pro \ud800", ""), ("Pro 5551234", ""), ("Claude 123 456 789 Subscription", ""), ("Claude Pro A123 Subscription", ""), ("Pro 123", ""), (None, ""), (7, ""), ({"a": "b"}, "")):
            with self.subTest(label=label):
                self.assertEqual(limits.plan_name(label), name)

    def test_models(self):
        for label, name in (("Weekly", ""), (None, ""), ("Overall", ""), ("Opus", "Opus"), ("Claude and GPT weekly", "Claude and GPT"), ("Cursor Models", "Cursor Models"),
                            ("GPT-6.3-Codex-Max", "GPT-6.3-Codex-Max"), ("a@example.invalid weekly", None), ("Alice weekly", None), ("Opus \ud800", None),
                            ("0400 123 456", None), ("04-12-34-56-78 weekly", None), ("Opus 04 12 34 weekly", None), ("Opus 123.45 678.90 weekly", None), ("Claude Opus 5.6 weekly", "Claude Opus 5.6"), ("GPT-6.3 weekly", "GPT-6.3"), ("Opus " * 7, None)):
            with self.subTest(label=label):
                self.assertEqual(limits.scope_name(label), name)


class TestRead(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        found = mock.patch.multiple(plans, HOME=self.home, discover_roots=lambda: [self.home / ".claude/projects"],
                                    t3_userdata_dirs=lambda home: [Path(home) / ".t3/userdata"])
        found.start()
        self.addCleanup(found.stop)
        db.init_db(self.home / "t.db")
        self.conn = db.open_db(self.home / "t.db")
        self.addCleanup(self.conn.close)

    def write(self, name, body):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")

    def t3(self, name, driver, label, *windows, at=NOW):
        self.write(".t3/caches/%s.json" % name, {
            "driver": driver, "auth": {"label": label, "email": "someone@example.invalid"},
            "usageLimits": {"checkedAt": iso(at), "windows": [
                {"label": title, "windowDurationMins": minutes, "usedPercent": used, "resetsAt": left and iso(NOW + left * HOUR)}
                for title, minutes, used, left in windows]}})

    LOG = ".codex/sessions/2026/12/28/rollout-2026-12-28T00-00-0%d-0123abcd-0000-0000-0000-00000000000%d.jsonl"

    def call(self, ms, used, left, kind="codex", name=None):
        return json.dumps({"timestamp": iso(ms), "type": "event_msg", "payload": {"type": "token_count", "info": None, "rate_limits": {
            "limit_id": kind, "limit_name": name, "plan_type": "plus", "secondary": None, "credits": {"balance": "273.4"},
            "primary": {"used_percent": used, "window_minutes": WEEK, "resets_at": (NOW + left * HOUR) // 1000}}}})

    def read(self):
        found = plans.read(self.conn, NOW)
        self.assertNotIn("@", json.dumps(found))
        return [(x["name"], x["plan"], [(w["scope"], w["minutes"], w["used"], w["resets"] and (w["resets"] - NOW) // HOUR)
                                       for w in x["windows"]]) for x in found]

    def test_nothing_there(self):
        self.assertEqual(self.read(), [])

    def test_t3_code(self):
        self.t3("a", "claudeAgent", "Claude Max Subscription", ("Weekly", WEEK, 57.24, 46), ("Fable", WEEK, 0, 46))
        self.t3("b", "antigravity", "someone@example.invalid", ("Session", 300, 9, 2), ("Claude and GPT weekly", WEEK, 0, None))
        self.t3("c", "cursor", "Grok Build account", ("Overall", WEEK, 7, 74))
        self.t3("d", "nobody", "x", ("Weekly", WEEK, 7, 74))
        self.assertEqual(self.read(), [
            ("Claude", "Max", [("", WEEK, 57.2, 46), ("Fable", WEEK, 0, 46)]),
            ("Antigravity", "", [("", 300, 9, 2), ("Claude and GPT", WEEK, 0, None)]),
            ("Grok", "", [("", WEEK, 7, 74)]),
        ])

    def test_codexbar(self):
        entry = lambda used, left, at=NOW: {"capturedAt": iso(at), "resetsAt": iso(NOW + left * HOUR), "usedPercent": used}
        self.write("Library/Application Support/com.steipete.codexbar/history/codex.json", {"accounts": {
            "hash-of-one": [{"name": "weekly", "windowMinutes": WEEK, "entries": [entry(1, 90), entry(5, 90)]},
                            {"name": "session", "windowMinutes": 300, "entries": [entry(80, 1, NOW - 90 * HOUR)]}],
            "hash-of-two": [{"name": "weekly", "windowMinutes": WEEK, "entries": [entry(99, -50, NOW - 90 * HOUR)]}]}})
        self.assertEqual(self.read(), [("Codex", "", [("", WEEK, 5, 90)])])

    def test_claude_code_by_itself(self):
        self.write(".claude.json", {"mcpServers": {"x": {"env": {"KEY": "sk-secret"}}}, "cachedUsageUtilization": {
            "fetchedAtMs": NOW, "accountUuid": "someone", "utilization": {
                "five_hour": {"utilization": 12, "resets_at": iso(NOW + 2 * HOUR)}, "seven_day": {"utilization": 57, "resets_at": iso(NOW + 46 * HOUR)},
                "seven_day_opus": None, "limits": [
                    {"group": "weekly", "percent": 57, "resets_at": iso(NOW + 46 * HOUR), "scope": None},
                    {"group": "weekly", "percent": 80, "resets_at": iso(NOW + 46 * HOUR), "scope": {"model": {"display_name": "Opus"}}}]}}})
        self.assertEqual(self.read(), [("Claude", "", [("", 300, 12, 2), ("", WEEK, 57, 46), ("Opus", WEEK, 80, 46)])])
        self.assertNotIn("someone", json.dumps(plans.read(self.conn, NOW)))

    def test_files_nobody_expects(self):
        self.t3("a", "codex", "ChatGPT Pro 5x Subscription", ("Weekly", WEEK, 5, 90))
        for broken in ("{", "[]", '{"driver": "codex", "usageLimits": {"windows": [1, {"usedPercent": "x"}]}}', '{"driver": ["codex"]}'):
            self.write(".t3/caches/b.json", broken)
            self.write(".claude.json", '{"cachedUsageUtilization": %s' % broken)
            self.write("Library/Application Support/com.steipete.codexbar/history/claude.json", broken)
            with self.subTest(broken=broken):
                self.assertEqual(self.read(), [("Codex", "Pro 5x", [("", WEEK, 5, 90)])])

    def test_codex_logs(self):
        self.write(self.LOG % (1, 1), "\n".join((self.call(NOW - HOUR, 30, 90), self.call(NOW, 31, 90), self.call(NOW, 4, 90, "codex_x", "GPT Flash"))) + "\n")
        self.write(self.LOG % (2, 2), self.call(NOW - 9 * HOUR, 12, 90) + "\n")
        codex.ingest(self.conn, self.home / ".codex")
        self.assertEqual(self.read(), [("Codex", "Plus", [("", WEEK, 31, 90), ("GPT Flash", WEEK, 4, 90)])])
        # T3 Code asked later about the same week.
        self.t3("a", "codex", "ChatGPT Plus Subscription", ("Weekly", WEEK, 32, 90), at=NOW + 60_000)
        self.assertEqual(self.read(), [("Codex", "Plus", [("", WEEK, 32, 90), ("GPT Flash", WEEK, 4, 90)])])

    def test_somebody_else_signed_in_to_codex(self):
        self.write(self.LOG % (1, 1), "\n".join((self.call(NOW - 9 * HOUR, 60, 20), self.call(NOW - HOUR, 30, 90), self.call(NOW, 31, 90))) + "\n")
        codex.ingest(self.conn, self.home / ".codex")
        self.assertCountEqual(self.read(), [("Codex", "Plus", [("", WEEK, 60, 20)]), ("Codex", "Plus", [("", WEEK, 31, 90)])])

    def test_no_limits_keep_a_call_from_being_counted(self):
        call = json.loads(self.call(NOW, 31, 90, "codex_x", "\ud800"))
        call["payload"]["info"] = {"total_token_usage": {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 5, "reasoning_output_tokens": 0, "total_tokens": 15}}
        odd = [{"plan_type": "\ud800"}, {"primary": 5}, {"primary": {"used_percent": 5, "window_minutes": WEEK, "resets_at": float("inf")}},
               {"primary": {"used_percent": 5, "window_minutes": WEEK, "resets_at": [1], "account": "someone"}}, {"limit_id": ["x"]}]
        for n, more in enumerate(odd):
            with self.subTest(more=more):
                body = json.loads(json.dumps(call))
                body["payload"]["rate_limits"].update(more)
                self.write(self.LOG % (n, n), json.dumps(body) + "\n")
                self.assertEqual(codex.ingest(self.conn, self.home / ".codex")["events"], 1)
        kept = str([tuple(x) for x in self.conn.execute("SELECT * FROM meta WHERE k LIKE 'codex_limits%'")])
        self.assertNotIn("someone", kept)

    def test_what_could_not_be_read_is_not_nothing(self):
        self.assertEqual(plans.look(self.conn, NOW), ([], False))
        self.write(".t3/caches/a.json", '{"driver": "claudeAgent"}')
        self.assertEqual(plans.look(self.conn, NOW), ([], False))
        self.write(".t3/caches/a.json", '{"driver": "claude')
        self.assertEqual(plans.look(self.conn, NOW), ([], True))


if __name__ == "__main__":
    unittest.main()
