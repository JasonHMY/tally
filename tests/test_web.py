"""The sums the page makes itself: models to a company, days to a week. Needs node; the server has none and skips it."""

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web/js"

SCRIPT = """
import assert from "node:assert/strict";
const { FIGURES, figureText, order, overTime, sumOf, sumOfBuckets, waitsInSpeed } = await import(process.argv[1] + "/figures.js");
const { fold } = await import(process.argv[1] + "/buckets.js");
await (await import(process.argv[1] + "/i18n.js")).setLang("zh");

// times: output and ms after the first output, ms to it and how many calls, output and ms of whole calls
const fast = { cost: 1, tokens: 1010, calls: 1, input: 10, cache_read: 990, cache_write: 0, output: 10, times: [1000, 1000, 500, 1, 1000, 1500] };
const slow = { cost: 2, tokens: 3000, calls: 3, input: 1000, cache_read: 0, cache_write: 0, output: 30, unpriced: 5, times: [1000, 9000, 4500, 3, 1000, 13500] };
const both = sumOf([fast, slow]);
assert.equal(FIGURES.cost.of(both), 3);
assert.equal(both.unpriced, 5);
assert.equal(FIGURES.speed.of(both), 200); // all output over all the time, not the middle of 1000 and 111
assert.equal(FIGURES.first.of(both), 1250);
assert.equal(FIGURES.hit.of(both), 990 / 2000);

// No first output known: the whole time is used, and that is said.
const blind = sumOf([{ ...fast, times: [0, 0, 0, 0, 780, 10000] }]);
assert.equal(FIGURES.speed.of(blind), 78);
assert.equal(FIGURES.first.of(blind), null);
assert.ok(waitsInSpeed(blind) && !waitsInSpeed(both));
assert.equal(FIGURES.speed.of(sumOf([])), null);
assert.deepEqual(FIGURES.hit.show(0.9999), [">99.9", "%"]); // the same everywhere, and never 100 when something is missing
assert.equal(figureText("hit", 0.9999), ">99.9%");
assert.equal(figureText("first", 1250).replace(/\\s/, " "), "1.3 秒");

// 100 days become weeks, and nothing is lost.
const days = Array.from({ length: 100 }, (_, i) => {
  const key = new Date(Date.UTC(2026, 0, 1 + i)).toISOString().slice(0, 10);
  return { key, tokens: 1, cost: 1, cost_by_model: { m: 2 }, by_model: { m: 5 }, parts_by_model: { m: [1, 1, 2, 0, 2, 3] }, times_by_model: { m: [10, 100, 7, 1, 10, 107] } };
});
const { bars } = fold({ unit: "day", buckets: days });
assert.ok(bars.length < 100);
const all = sumOfBuckets(bars.flatMap((b) => b.buckets), ["m", "gone"]);
assert.deepEqual([all.cost, all.tokens, all.calls, all.cache_read, all.unpriced, all.times[0], all.times[3]], [200, 500, 100, 200, 300, 1000, 100]);

// Nothing out of the cache is 0 %, free is $0, and a model without a price has no value at all.
assert.equal(FIGURES.hit.of(sumOf([{ ...slow }])), 0);
assert.equal(FIGURES.cost.of(sumOf([{ tokens: 5 }])), 0);
assert.equal(FIGURES.cost.of(sumOf([{ tokens: 5, unpriced: 5 }])), null);
const up = [30, null, 0, 10].map((n) => ({ sum: { cost: n || 0, unpriced: n === null ? 1 : 0 } })).sort(order("cost", true)).map((x) => FIGURES.cost.of(x.sum));
assert.deepEqual(up, [0, 10, 30, null]);

// One line shows one kind of speed: an hour without a known first output is left out of it.
const row = (key, times) => ({ key, last: key, buckets: [{ by_model: { m: 1 }, cost_by_model: {}, parts_by_model: { m: [1, 0, 0, 0, 0, 0] }, times_by_model: { m: times } }] });
const line = [row("a", [100, 1000, 5, 1, 100, 2000]), row("b", [0, 0, 0, 0, 100, 25000])];
assert.deepEqual(overTime("speed", line, ["m"]).map((x) => x.n), [100, null]);
assert.deepEqual(overTime("speed", line.slice(1), ["m"]).map((x) => x.n), [4]);
"""

WORDS = """
const { LANGS } = await import(process.argv[1] + "/i18n.js");
const words = {};
for (const id of Object.keys(LANGS)) words[id] = (await import(process.argv[1] + `/lang/${id}.js`)).default;
console.log(JSON.stringify(words));
"""

NUMBERS = """
import assert from "node:assert/strict";
Object.defineProperty(globalThis, "navigator", { value: { languages: process.argv[2].split(",") } });
const { getLang, langOf, setLang } = await import(process.argv[1] + "/i18n.js");
const f = await import(process.argv[1] + "/format.js");
const plain = (text) => text.replace(/[\\u00a0\\u202f]/g, "_");
assert.deepEqual(["zh-CN", "zh-HK", "zh-Hant-TW", "pt-PT", "en-GB", "nl"].map(langOf), ["zh", "zh-Hant", "zh-Hant", "pt-BR", "en", undefined]);
const said = [getLang()];
for (const id of ["en", "zh", "ko", "de", "es"]) {
  await setLang(id);
  said.push([f.fmtTokens(345e6), f.fmtTokens(99999999), f.fmtCost(1234.5), f.fmtCost(0.001), f.fmtPct(0.99999, 1), f.fmtSpan(1300), f.fmtBucket({ key: "2020-03-09" }, "day")].map(plain).join(" "));
}
console.log(JSON.stringify(said));
"""

# Picked quickly one after the other, damaged, picked in another tab, or without its file.
PICKED = """
import assert from "node:assert/strict";
import module from "node:module";
if (!module.registerHooks) { console.log("true"); process.exit(); } // node before 22.15
const kept = new Map([["tally.lang.v1", "garbage"]]);
globalThis.localStorage = { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value), removeItem: (key) => kept.delete(key) };
Object.defineProperty(globalThis, "navigator", { value: { languages: ["fr-FR"] } });
const at = process.argv[1], away = new Set(["fr", "ko"]);
// A file that could not be had is asked for again under another name, as a browser does; node would remember the failure.
let n = 0;
module.registerHooks({ resolve(name, context, next) {
  const id = /lang\\/(.+)\\.js$/.exec(name)?.[1];
  if (away.has(id)) throw new Error("offline");
  return next(id ? `${name}?${++n}` : name, context);
} });
const { followLang, getLang, setLang, startIn, t } = await import(at + "/i18n.js");
const now = () => [getLang(), kept.get("tally.lang.v1")];
assert.equal(getLang(), "en"); // French cannot be had
assert.equal(await followLang(), false);
away.delete("fr");
assert.deepEqual([await followLang(), getLang()], [true, "fr"]); // now it can

await startIn("ja"); // what the server says is shown, but nobody has picked it
await startIn("es");
assert.deepEqual([...now(), kept.get("tally.first.v1")], ["es", "garbage", "es"]);
kept.set("tally.lang.v1", "de"); // picked in another tab while this one was loading
await startIn("ja");
assert.deepEqual(now(), ["de", "de"]);

await Promise.all([setLang("ja"), setLang("en")]);
assert.deepEqual([...now(), t("retry")], ["en", "en", "Try again"]);
await Promise.all([setLang("de"), followLang()]); // something else was kept in another tab meanwhile
assert.deepEqual(now(), ["de", "de"]);
await assert.rejects(setLang("ko"));
assert.deepEqual(now(), ["de", "de"]);
await Promise.all([setLang("ko"), setLang("ru")]); // the failure of one that nobody waits for is no failure
assert.deepEqual(now(), ["ru", "ru"]);
kept.set("tally.lang.v1", "zh-Hant");
assert.deepEqual([await followLang(), getLang(), await followLang()], [true, "zh-Hant", false]);
kept.delete("tally.lang.v1"); kept.delete("tally.first.v1");
await startIn("");
assert.deepEqual([getLang(), kept.size], ["fr", 0]); // the browser's own
console.log("true");
"""

# The figures over the chart end at what is so now, also when a unit comes or goes and when they are called back halfway.
MOVING = """
import assert from "node:assert/strict";
const steps = [];
globalThis.matchMedia = () => ({ matches: false });
globalThis.requestAnimationFrame = (step) => steps.push(step);
globalThis.window = globalThis;
globalThis.document = { documentElement: { classList: { contains: () => false } } };
const { inside } = await import(process.argv[1] + "/board.js");
const { FIGURES } = await import(process.argv[1] + "/figures.js");
const { flow, shows } = await import(process.argv[1] + "/flow.js");
await (await import(process.argv[1] + "/i18n.js")).setLang("en");
const b = {}, view = { querySelectorAll: (what) => (what === ".figures b" ? [b] : []) };
let clock;
view.animate = () => (clock = { at: 0, effect: { getComputedTiming: () => ({ progress: clock.at }) }, cancel() { this.at = null; } });
const html = (n) => inside("tokens", FIGURES.tokens.show(n));
const draw = (n) => { b.innerHTML = html(n); shows({ figures: [{ id: "tokens", n, html }] }); flow(view); };
const go = (at) => { clock.at = at; steps.splice(0).forEach((step) => step()); return b.innerHTML; };
draw(100000); go(1);
draw(500);
assert.equal(b.innerHTML, "100<small>K</small>");
assert.match(go(0.2), /^[\\d.]+<small>K<\\/small>$/);
assert.equal(go(1), "500");
draw(2e6); go(0.3); draw(7);
assert.match(b.innerHTML, /<small>[KM]<\\/small>$/);
draw(7); // a refresh on the way
assert.equal(go(null), "7");
console.log("true");
"""


@unittest.skipUnless(shutil.which("node"), "no node here")
class WebTests(unittest.TestCase):
    def test_every_script_parses(self):
        for file in sorted(WEB.rglob("*.js")):
            done = subprocess.run(["node", "--input-type=module", "--check"], input=file.read_text(), capture_output=True, text=True, timeout=20)
            self.assertEqual(done.returncode, 0, "%s\n%s" % (file.name, done.stderr))

    def test_sums(self):
        run = subprocess.run(["node", "--input-type=module", "-e", SCRIPT, WEB.as_uri()], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)

    def node(self, script, *more):
        run = subprocess.run(["node", "--input-type=module", "-e", script, WEB.as_uri(), *more], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def test_the_language_that_was_picked(self):
        self.assertTrue(self.node(PICKED))

    def test_figures_on_the_move(self):
        self.assertTrue(self.node(MOVING))

    def test_every_language_has_every_word(self):
        holes = lambda text: sorted(re.findall(r"\{\w+\}", text))
        words = self.node(WORDS)
        self.assertEqual({p.stem for p in (WEB / "lang").iterdir()}, set(words))
        for lang, has in words.items():
            self.assertEqual(list(has), list(words["en"]), lang)
            for key, text in has.items():
                self.assertTrue(text, (lang, key))
                self.assertEqual(holes(text), holes(words["en"][key]), (lang, key))
        code = "".join(p.read_text() for p in WEB.rglob("*.js") if p.parent.name != "lang")
        self.assertEqual(set(re.findall(r'\bt\("([^"]+[^".])"[,)]', code)) - set(words["en"]), set())

    def test_the_app_names_whole_actions(self):
        # NSText.copy alone is the copy of any object, and Command-C ended the app.
        for file in (ROOT / "mac").glob("*.swift"):
            self.assertEqual(re.findall(r"#selector\(NS\w+\.\w+\)", file.read_text()), [], file.name)

    def test_the_app_has_every_word(self):
        used = set(re.findall(r'\bt\("([^"]+)"\)', "".join(p.read_text() for p in (ROOT / "mac").glob("*.swift"))))
        files = sorted((ROOT / "mac/words").glob("*/Localizable.strings"))
        self.assertEqual(len(files), len(self.node(WORDS)) - 1)  # English is in the source
        for file in files:
            words = dict(re.findall(r'^"(.+?)" = "(.+)";$', file.read_text(), re.M))
            self.assertEqual(set(words), used, file.parent.name)
            for english, text in words.items():
                self.assertEqual(english.count("%@"), text.count("%@"), (file.parent.name, english))

    def test_numbers_and_dates_as_people_write_them(self):
        self.assertEqual(self.node(NUMBERS, "nl,es-MX,en-GB"), [
            "es",
            "345M 100M $1,235 <$0.01 >99.9% 1.3s 09/03/2020",
            "3.5_亿 1.0_亿 $1,235 <$0.01 >99.9% 1.3_秒 2020年3月9日",
            "3.5억 1.0억 $1,235 <$0.01 >99.9% 1.3초 2020년_3월_9일",
            "345M 100M 1.235_$ <0,01_$ >99,9_% 1,3_s 9.3.2020",
            "345M 100M $1,235 <$0.01 >99.9% 1.3_s 9/3/2020",
        ])


if __name__ == "__main__":
    unittest.main()
