"""How full the plans are: what each tool wrote down, and what becomes of it when several tools and machines know the same."""

import itertools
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

        more = {**plan(), "seat": 2, "before": [[NOW + HOUR, NOW]], "windows": [window(used=5, at=NOW - HOUR)]}
        self.assertEqual(limits.received(more, NOW), more)
        for wrong in ({"seat": 0}, {"seat": "1"}, {"seat": 1000}, {"seat": True}, {"before": 5}, {"before": [NOW]}, {"before": ["xy"]}, {"before": [[NOW, "x"]]}, {"before": [[NOW, NOW]] * 9},
                      {"windows": [window(at=NOW + 1)]}, {"windows": [window(at="x")]}, {"windows": [window(who="someone")]}, {"account": "someone"}):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                limits.received({**plan(), **wrong}, NOW)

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

    def test_accounts_stand_where_the_other_tool_has_them(self):
        # Whatever is left of them and whenever their weeks start: as T3 Code lists them, and one that it does not know last.
        for one, two in ((20, 100), (100, 20)):
            given = [plan(9, 50, at=NOW), plan(2, two, seat=2, at=NOW - 1), plan(1, one, seat=1, at=NOW - 2)]
            self.assertEqual(self.merge(*given), [("", [("", 1)]), ("", [("", 2)]), ("", [("", 9)])])
        # Another machine only has the second one, so there it is the first.
        self.assertEqual(self.merge(plan(2, 20, seat=1), plan(1, 100, seat=1), plan(2, 20, seat=2)), [("", [("", 1)]), ("", [("", 2)])])

    def test_a_machine_that_sleeps_still_tells_of_the_week_before(self):
        awake, asleep = plan(28, left=152, before=[[NOW + 126 * HOUR, NOW - 15 * HOUR]]), plan(39, left=126, at=NOW - 16 * HOUR)
        self.assertEqual(self.merge(awake, asleep), [("", [("", 28)])])
        found, = limits.merge([awake, asleep], NOW)
        self.assertEqual(limits.merge([limits.received(found, NOW), asleep], NOW), [found]) # the hub hears of it too
        self.assertEqual(len(limits.merge([awake, {**asleep, "name": "Codex"}], NOW)), 2)
        # Heard of long after the other week began: it was never broken off, somebody else signed in there.
        self.assertCountEqual(self.merge(awake, {**asleep, "at": NOW - 9 * HOUR}), [("", [("", 28)]), ("", [("", 39)])])

    def test_each_window_says_when_it_was_read(self):
        # The 5 hours were asked for just now, the week three hours ago: that is no newer for it.
        short, week = plan(10, left=4, minutes=300), plan(50, left=150, at=NOW - 3 * HOUR)
        found, = limits.merge([short, week], NOW)
        self.assertEqual([w.get("at") for w in found["windows"]], [None, NOW - 3 * HOUR])
        self.assertEqual(limits.merge([limits.received(found, NOW)], NOW), [found])
        # And another machine that has asked for the week since knows better, although its reading as a whole is older.
        better, = limits.merge([found, plan(52, left=150, at=NOW - HOUR)], NOW)
        self.assertEqual([(w["used"], w.get("at")) for w in better["windows"]], [(10, None), (52, NOW - HOUR)])

    def test_a_week_that_was_broken_off_is_that_of_one_plan(self):
        new = plan(28, left=152, before=[[NOW + 126 * HOUR, NOW - 15 * HOUR]], tag="Max")
        self.assertEqual(len(limits.merge([new, plan(39, left=126, at=NOW - 16 * HOUR, tag="Pro")], NOW)), 2)
        self.assertEqual(len(limits.merge([new, plan(39, left=126, at=NOW - 16 * HOUR, tag="Max 20x")], NOW)), 1)
        # What the same machine has heard since of the 5 hours stays.
        both = plan(39, left=126, tag="Max")
        both["windows"] = [{**both["windows"][0], "at": NOW - 16 * HOUR}, *plan(7, left=3, minutes=300)["windows"]]
        self.assertEqual(self.merge({**new, "at": NOW - 1}, both), [("Max", [("", 7), ("", 28)])])

    def test_the_place_goes_to_the_next_week(self):
        old = plan(39, left=126, at=NOW - 16 * HOUR, seat=1)
        new, other = plan(28, left=152, before=[[NOW + 126 * HOUR, NOW - 15 * HOUR]]), plan(5, left=20, seat=2)
        for given in ([old, new, other], [other, new, old]):
            self.assertEqual(self.merge(*given), [("", [("", 28)]), ("", [("", 5)])])

    def test_each_week_has_its_own_end(self):
        # A gave way to B 18 hours ago and B to C 2 hours ago. Who heard of A 8 hours ago has another account.
        weeks = [plan(90, left=60, at=NOW - 19 * HOUR), plan(50, left=150, at=NOW - 3 * HOUR), plan(5, left=166)]
        found, = limits.follow(weeks)
        self.assertEqual(found["before"], [[NOW + 60 * HOUR, NOW - 17 * HOUR], [NOW + 150 * HOUR, NOW - HOUR]])
        self.assertEqual(len(limits.merge([found, plan(91, left=60, at=NOW - 8 * HOUR)], NOW)), 2)
        self.assertEqual(len(limits.merge([found, plan(91, left=60, at=NOW - 18 * HOUR)], NOW)), 1)
        self.assertEqual(len(limits.follow([{**weeks[0], "at": NOW - 8 * HOUR}, *weeks[1:]])), 2) # nor in one folder

    def test_it_does_not_matter_who_tells_first(self):
        # B knows that A was broken off, C that B was. Machines hear of them in any order, and merge before they send.
        weeks = [plan(90, left=60, at=NOW - 20 * HOUR, seat=1), plan(50, left=150, at=NOW - 3 * HOUR, before=[[NOW + 60 * HOUR, NOW - 17 * HOUR]]),
                 plan(5, left=166, before=[[NOW + 150 * HOUR, NOW - HOUR]])]
        whole = limits.merge(weeks, NOW)
        self.assertEqual([(x["windows"][0]["used"], x["seat"], len(x["before"])) for x in whole], [(5, 1, 2)])
        for x, y, z in itertools.permutations(weeks):
            self.assertEqual(limits.merge([*limits.merge([x, y], NOW), z], NOW), whole)
            self.assertEqual(limits.merge([z, *limits.merge([y, x], NOW)], NOW), whole)

    def test_the_plan_is_known_before_a_week_is_taken_away(self):
        # CodexBar names no plan, T3 Code says of the same week that it is Max: so the old week of a Pro is not its own.
        nameless = plan(28, left=150, before=[[NOW + 60 * HOUR, NOW - 17 * HOUR]])
        given = [plan(39, left=60, at=NOW - 20 * HOUR, tag="Pro"), nameless, plan(28, left=150, at=NOW - 1, tag="Max")]
        for order in itertools.permutations(given):
            self.assertEqual(self.merge(*order), [("Max", [("", 28)]), ("Pro", [("", 39)])])

    def test_what_is_left_of_an_old_reading_goes_to_its_own_account(self):
        old = plan(39, left=60)
        old["windows"] = [{**old["windows"][0], "at": NOW - 20 * HOUR}, *plan(7, left=3, minutes=300)["windows"]]
        new, other = plan(28, left=150, at=NOW - 2, before=[[NOW + 60 * HOUR, NOW - 17 * HOUR]]), plan(80, left=100, at=NOW - 1)
        for order in itertools.permutations([old, new, other]):
            found = {x["windows"][-1]["used"]: x for x in limits.merge(order, NOW)}
            self.assertEqual({k: len(x["windows"]) for k, x in found.items()}, {28: 2, 80: 1})
            self.assertEqual((found[28]["at"], [w.get("at") for w in found[28]["windows"]]), (NOW, [None, NOW - 2]))

    def test_a_window_that_is_there_twice(self):
        # A tool can call two of them by names that say the same to us, and an older hub has kept such a list.
        twice = plan(50, tag="Max")
        twice["windows"].append({**twice["windows"][0], "used": 51})
        self.assertEqual(self.merge(twice, plan(40, at=NOW - HOUR)), [("Max", [("", 51)])])
        self.assertEqual(self.merge(plan(40, at=NOW - HOUR), twice, twice), [("Max", [("", 51)])])
        self.assertEqual([w["used"] for w in limits.received(twice, NOW)["windows"]], [51])

    def test_a_folder_that_tells_of_one_window_at_a_time(self):
        week, short = plan(60, left=126, at=NOW - 16 * HOUR), plan(3, left=4, minutes=300)
        self.assertEqual(self.merge(*limits.follow(limits.remember([week], short))), [("", [("", 3), ("", 60)])])
        both = {**week, "windows": week["windows"] + short["windows"]}
        self.assertEqual(self.merge(*limits.follow(limits.remember([both], short))), [("", [("", 3), ("", 60)])])
        kept = [week]
        for hour in range(-60, 0, 5):  # and many short ones do not push out the week
            kept = limits.remember(kept, plan(3, left=hour + 5, minutes=300, at=NOW + hour * HOUR))
        self.assertIn(week, kept)

    def test_the_next_5_hours_are_not_the_next_week(self):
        old = plan(60, left=126, at=NOW - 16 * HOUR)
        old["windows"] += plan(20, left=-13, minutes=300)["windows"]
        kept = limits.follow(limits.remember([old], plan(3, left=4, minutes=300)))
        self.assertEqual([x.get("before") for x in kept], [None, None])
        self.assertEqual(self.merge(*kept), [("", [("", 3), ("", 60)])])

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

    def test_a_week_that_was_started_again_early(self):
        # The provider began the next week early, twice.
        self.write(self.LOG % (1, 1), "\n".join((self.call(NOW - 40 * HOUR, 80, 100), self.call(NOW - 14 * HOUR, 45, 128), self.call(NOW, 20, 153.9))) + "\n")
        codex.ingest(self.conn, self.home / ".codex")
        self.assertEqual(self.read(), [("Codex", "Plus", [("", WEEK, 20, 153)])])
        found, = plans.read(self.conn, NOW)
        self.assertEqual([end for end, _ in found["before"]], [NOW + 100 * HOUR, NOW + 128 * HOUR])

    def test_codexbar_knows_that_it_is_one_account(self):
        entry = lambda used, left, at: {"capturedAt": iso(at), "resetsAt": iso(NOW + left * HOUR), "usedPercent": used}
        weekly = lambda *entries: [{"name": "weekly", "windowMinutes": WEEK, "entries": list(entries)}]
        history = {"one": weekly(entry(45, 128, NOW - 16 * HOUR), entry(0, 160, NOW - 8 * HOUR), entry(20, 160, NOW)), "two": weekly(entry(7, 90, NOW))}
        self.write("Library/Application Support/com.steipete.codexbar/history/claude.json", {"accounts": history})
        self.t3("claudeAgent", "claudeAgent", "Claude Max Subscription", ("Weekly", WEEK, 44, 128), at=NOW - 17 * HOUR) # not asked since
        self.assertCountEqual(self.read(), [("Claude", "", [("", WEEK, 20, 160)]), ("Claude", "", [("", WEEK, 7, 90)])])
        history["one"][0]["entries"][0] = {"odd": 1}  # then only its last entry is known, and that still counts
        self.write("Library/Application Support/com.steipete.codexbar/history/claude.json", {"accounts": history})
        self.assertIn(("Claude", "", [("", WEEK, 20, 160)]), self.read())
        # The answer to an old question comes in after the week has begun anew.
        history = {"one": weekly(entry(45, 128, NOW - 600_000), entry(20, 167.9, NOW - 300_000), entry(45, 128, NOW))}
        self.write("Library/Application Support/com.steipete.codexbar/history/claude.json", {"accounts": history})
        (self.home / ".t3/caches/claudeAgent.json").unlink()
        self.assertEqual(self.read(), [("Claude", "", [("", WEEK, 20, 167)])])

    def test_accounts_in_the_order_of_t3_code(self):
        for one, two in ((46, 90), (90, 46)):
            for name, used, left in (("claudeAgent_claude_10", 3, 60), ("claudeAgent_claude_2", 2, two), ("claudeAgent", 1, one), ("antigravity", 4, 46)):
                self.t3(name, "antigravity" if name == "antigravity" else "claudeAgent", "Claude Max Subscription" if name[0] == "c" else "", ("Weekly", WEEK, used, left))
            found = plans.read(self.conn, NOW)
            self.assertEqual([(x["name"], x["seat"], x["windows"][0]["used"]) for x in found], [("Claude", 1, 1), ("Claude", 2, 2), ("Claude", 3, 3), ("Antigravity", 1, 4)])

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
