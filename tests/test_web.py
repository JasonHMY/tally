"""The sums the page makes itself: models to a company, days to a week. Needs node; the server has none and skips it."""

import json
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web/js"

SCRIPT = """
import assert from "node:assert/strict";
// Asked before the words of the page have come, as when the address of the calls is opened.
globalThis.location = { origin: "https://tally.example" };
const urls = [];
globalThis.fetch = async (url) => (urls.push(url.search), { ok: true, json: async () => ({ rows: [] }) });
const { fetchCalls } = await import(process.argv[1] + "/api.js");
await Promise.all(["", "gpt", "not named"].map((q) => fetchCalls({ q, limit: 1 })));
assert.deepEqual(urls.sort(), ["?limit=1", "?limit=1&q=gpt", "?limit=1&q=unknown"]);
const { FIGURES, figureText, fitting, order, overTime, sumOf, sumOfBuckets, waitsInSpeed } = await import(process.argv[1] + "/figures.js");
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
// Two calls of 100 tokens in five seconds, one of them without the time of its first output. That made 100 a second and 20.
const timed = { times: [100, 1000, 4000, 1, 100, 5000] }, whole = { times: [0, 0, 0, 0, 100, 5000] };
assert.deepEqual([timed, whole].map(FIGURES.speed.of), [100, 20]);
const ranks = (flipped) => [{ sum: sumOf([]) }, { sum: whole }, { sum: { times: [10, 1000, 1, 1, 10, 1001] } }, { sum: { times: [0, 0, 0, 0, 900, 1000] } }, { sum: timed }].sort(order("speed", flipped)).map((x) => FIGURES.speed.of(x.sum));
assert.deepEqual(ranks(false), [100, 10, 900, 20, null]); // each kind by itself
assert.deepEqual(ranks(true), [10, 100, 20, 900, null]);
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

// A call that was billed without tokens is money like any other, and what lacks a price is said next to what has one.
const { lacksPrice, money } = await import(process.argv[1] + "/parts.js");
assert.equal(money({ tokens: 0, cost: 2.5, unpriced: 0 }), "$2.50");
assert.equal(money({ tokens: 9, cost: 2.5, unpriced: 4, priced: true }), "$2.50+");
assert.deepEqual([money({ tokens: 0, cost: 0 }), money({ tokens: 9, cost: 0, unpriced: 9 }), money({ tokens: 9, cost: 0, unpriced: 0 })], ["", "没有价格", "免费"]);
assert.deepEqual([{ priced: true, unpriced: 4 }, { priced: true, unpriced: 0 }, { priced: false, unpriced: 0 }].map(lacksPrice), [true, false, true]);

// Calls that name no model: words for them in the language of the moment, and no price to set. The id stays.
const { modelName, named } = await import(process.argv[1] + "/api.js");
const { wantsPrice } = await import(process.argv[1] + "/parts.js");
const { setLang } = await import(process.argv[1] + "/i18n.js");
const none = { tokens: 9, cost: 0, unpriced: 9, id: "unknown", label: "unknown", providers: ["unknown"], priced: false };
const said = named({ by_model: [none, { ...none, id: "x", label: "X", providers: ["Y"] }], by_agent: [{ models: ["unknown"], unpriced: 9 }, { models: ["unknown", "X"], unpriced: 9 }],
  by_session: [{ models: ["X", "unknown"], label: "unknown" }], focus_options: { models: [{ id: "unknown", label: "unknown" }] } });
const calls = named({ rows: [{ model: "unknown", model_label: "unknown", exact: "unknown" }] }), names = named({ names: [{ model: "unknown", id: "unknown", label: "unknown", company: "unknown" }], seen: [] });
const texts = () => [said.by_model[0].label, said.by_session[0].models[1], said.focus_options.models[0].label, calls.rows[0].model_label, calls.rows[0].exact, names.names[0].title, names.names[0].label, modelName("unknown")];
assert.deepEqual([...new Set(texts())], ["没写型号"]);
await setLang("en");
assert.deepEqual([...new Set(texts())], ["Not named"]);
await setLang("zh");
assert.deepEqual([said.by_model[0].id, said.by_model[0].providers[0], said.by_model[1].label, said.by_session[0].label, names.names[0].id, names.names[0].company], ["unknown", "其他", "X", "unknown", "unknown", "其他"]);
assert.deepEqual(said.by_model.map(wantsPrice), [false, true]);
assert.deepEqual([sumOf([said.by_model[0]]).nameless, sumOf(said.by_model).nameless, ...said.by_agent.map((x) => x.nameless)], [9, 9, 9, undefined]);

// The two large figures have one size, which leaves room for both at any length.
const pairs = [[["4,567.8", "亿"], ["$234,567+", ""]], [["457", "B"], ["234.567 $+", ""]], [["12.3", "亿"], ["$12,345+", ""]]];
assert.deepEqual(pairs.map((x) => fitting(x, 358) >= 30 && fitting(x, 288) >= 22), [true, true, true]);
assert.ok(fitting(pairs[0], 288) < fitting(pairs[2], 288) && fitting(pairs[2], 1080) >= 40);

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
const { getLang, langOf, ready, setLang } = await import(process.argv[1] + "/i18n.js");
await ready;
const f = await import(process.argv[1] + "/format.js");
const plain = (text) => text.replace(/[\\u00a0\\u202f]/g, "_");
assert.deepEqual(["zh-CN", "zh-HK", "zh-Hant-TW", "pt-PT", "en-GB", "nl"].map(langOf), ["zh", "zh-Hant", "zh-Hant", "pt-BR", "en", undefined]);
const said = [getLang()];
for (const id of ["en", "zh", "ko", "de", "es"]) {
  await setLang(id);
  said.push([f.fmtTokens(345e6), f.fmtTokens(99999999), f.fmtCost(1234.5), f.fmtCost(0.001), f.fmtPct(0.99999, 1), f.fmtSpan(1300), f.fmtBucket({ key: "2020-03-09" }, "day")].map(plain).join(" "));
}
// The scale of a chart, where 1,00,000 is a hundred thousand. And the hour of a day in the other half of the year.
await setLang("en");
said.push(["$1,00,000", "$2.00", "$1.60", "1.0B", "100.0%"].map(f.fmtRound).join(" "));
f.setZone("system", { zone: "Europe/Berlin", offset: "UTC+02:00" });
said.push(f.fmtClock(Date.UTC(2020, 0, 5, 12)).slice(-5) + f.fmtClock(Date.UTC(2020, 6, 5, 12)).slice(-5));
f.setZone("system", { zone: "", offset: "UTC+02:00" });
said.push(f.fmtClock(Date.UTC(2020, 0, 5, 12)).slice(-5));
console.log(JSON.stringify(said));
"""

# The apps count and write as the page does: the same sums in both.
ALIKE_PAGE = """
Object.defineProperty(globalThis, "navigator", { value: { languages: ["nl"] } });
const { setLang } = await import(process.argv[1] + "/i18n.js");
const f = await import(process.argv[1] + "/format.js");
const { first } = await import(process.argv[1] + "/limits.js");
const { numbers, plans } = JSON.parse(process.argv[2]);
const said = {};
for (const id of ["en", "zh", "zh-Hant", "ja", "ko", "es", "fr", "de", "pt-BR", "ru"]) {
  await setLang(id);
  said[{ zh: "zh-Hans" }[id] || id] = [...numbers.map(f.fmtTokens), ...numbers.map(f.fmtCost), ...numbers.map((n) => f.spanParts(Math.max(6e4, n))[0])];
}
said.first = plans.map((x) => { const w = first(x); return w.scope + w.minutes; });
console.log(JSON.stringify(said));
"""
ALIKE_APP = """
import Foundation
struct Asked: Decodable { var numbers: [Double], plans: [Snapshot.Plan], now: Double }
let asked = try JSONDecoder().decode(Asked.self, from: Data(CommandLine.arguments[1].utf8))
var said: [String: [String]] = [:]
for id in ["en", "zh-Hans", "zh-Hant", "ja", "ko", "es", "fr", "de", "pt-BR", "ru"] {
    let n = Numbers(language: id)
    said[id] = asked.numbers.map(n.tokens) + asked.numbers.map(n.money) + asked.numbers.map { n.span($0, short: true) }
}
said["first"] = asked.plans.map { Snapshot(generated_at: 0, midnight: 0, limits: [$0], days: []).plans(at: asked.now)[0].first }.map { "\\($0.scope)\\(Int($0.minutes))" }
let twins = Snapshot(generated_at: 0, midnight: 0, limits: [asked.plans[0], asked.plans[1]], days: []).plans(at: asked.now)
said["twins"] = twins.map(\\.name) + twins.map(\\.id) + [Numbers(language: "en").day("2020-03-09"), Numbers(language: "de").month("2020-03-09")]
said["shares"] = [[0, 0, 0, 0, 0], [99.2, 0.8, 0, 0, 0], [99.7, 0.3, 0, 0, 0], [50, 30, 20, 0, 0], [50, 30, 19, 0.5, 0.5], [40, 10, 20, 30, 0], [0, 0, 0, 0, 5]].map { (sums: [Double]) in
    Snapshot.shares(Array(zip(["a", "b", "c", "d", "other"], sums)), most: 3).map { "\\($0.0) \\((($0.1 * 10).rounded() / 10).formatted(.number.locale(.init(identifier: "en"))))" }.joined(separator: ", ")
}
print(String(decoding: try JSONEncoder().encode(said), as: UTF8.self))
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
const { followLang, getLang, ready, setLang, startIn, t } = await import(at + "/i18n.js");
await ready;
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
draw(900); shows({ figures: [{ id: "tokens", n: 5, html }] }); b.innerHTML = html(5); flow(view, true);
assert.equal(go(0.5), "5"); // another page has not moved here from the last one
console.log("true");
"""


LIMITS = """
import assert from "node:assert/strict";
const lib = process.argv[1];
const kept = { parts: ["chart", "tools", "models", "machines"], partsOn: ["models", "tools"], figures: ["cost"], figuresOn: ["cost"], colours: { openai: "#10a37f", google: "red", nobody: "#123456" } };
globalThis.localStorage = { getItem: (key) => (key === "tally.shown.v2" ? JSON.stringify(kept) : null), setItem() {} };
await (await import(lib + "/i18n.js")).setLang("en");
const { limitsCard, limitSheet, limitsShort } = await import(lib + "/limits.js");
const HOUR = 3600000, now = Date.now();
const ctx = (used, left, minutes = 300, more = []) => ({ width: 900, d: { limits: [{ provider: "openai", name: "Codex", plan: "Pro", at: now, windows: [{ scope: "", minutes, used, resets: left && now + left * HOUR }, ...more] }] } });
const card = (...x) => limitsCard(ctx(...x)), sheet = (...x) => limitSheet(ctx(...x), "openai0").html;

assert.equal(limitsCard({ width: 900, d: {} }), ""); // a server that knows none
assert.match(card(40, 2), /--left:60%/); // what is left is shown, not what is used
assert.match(sheet(30, 2), /Left<\\/dt><dd>70%.*Even pace<\\/dt><dd>40%/); // three of five hours are gone
assert.doesNotMatch(card(60, 2), /Runs out/); // at an even pace
assert.match(card(90, 2), /Runs out in 20min/); // 90 in three hours: the last 10 take 20 minutes, and it starts again in 120
assert.doesNotMatch(card(100, 2), /Runs out/);
assert.match(card(100, 2), /full/);
const later = limitsCard({ width: 900, d: { limits: [{ provider: "openai", name: "Codex", plan: "Pro", at: now - 3 * HOUR, windows: [{ scope: "", minutes: 300, used: 50, resets: now + HOUR }] }] } });
assert.doesNotMatch(later, /Runs out/); // by then it was full, or not: nobody has looked since
assert.match(later, /3\\sh ago/);
assert.match(card(100, -1), /--left:100%/); // its time has come: nobody has used any of it yet
assert.match(sheet(100, -1), /Left<\\/dt><dd>100%.*Starts with next call/);
assert.doesNotMatch(sheet(0, null), /Even pace/); // it starts with the next call
const opus = (used) => ({ scope: "Opus", minutes: 10080, used, resets: now + 84 * HOUR });
assert.doesNotMatch(card(50, 84, 10080, [opus(48)]), /Opus/);
assert.match(sheet(50, 84, 10080, [opus(48)]), /Opus/); // in the sheet there is everything
assert.doesNotMatch(card(100, 84, 10080, [opus(70)]), /Opus|Runs out/); // nothing is left for them either
assert.match(card(50, 84, 10080, [opus(70)]), /Opus/); // these models run out first

// In a few words: what has run out or will first, or else the one with the least left.
const short = (...plans) => limitsShort({ d: { limits: plans.map(([name, used, left]) => ({ provider: "openai", name, plan: "Pro", at: now, windows: [{ scope: "", minutes: 300, used, resets: now + left * HOUR }] })) } });
assert.deepEqual(short(["Codex", 90, 2], ["Claude", 95, 0.1]), { text: "Codex runs out in 20min", warn: true });
assert.deepEqual(short(["Codex", 40, 2], ["Claude", 55, 2]), { text: "Claude: 45% left", warn: false });
assert.deepEqual(short(["Codex", 90, 2], ["Claude", 100, 1]), { text: "Claude: 0% left", warn: true });
assert.equal(short(), null);
assert.equal(short(["Codex", 90, 2], ["Codex", 20, 2]).text, "Codex 1 runs out in 20min");

// What was read more than an hour ago says when that was, and nothing of what is to come. The first page does not tell of it.
const week = (used, left, ago) => ({ provider: "openai", name: "Codex", plan: "", at: now - ago * HOUR, windows: [{ scope: "", minutes: 10080, used, resets: now + left * HOUR }] });
const read = (...plans) => ({ width: 900, d: { limits: plans } }), ghost = week(45, 128.3, 14.3);
assert.doesNotMatch(limitsCard(read(ghost)), /Runs out/);
assert.match(limitsCard(read(ghost)), /14\\sh ago/);
assert.doesNotMatch(limitSheet(read(ghost), "openai0").html, /Runs out/);
assert.match(limitsCard(read(week(45, 128.3, 0.9))), /Runs out/);
assert.deepEqual(limitsShort(read(ghost, week(22, 158, 0))), { text: "Codex 2 runs out in 35h", warn: true });
assert.deepEqual(limitsShort(read(week(100, 90, 2), week(5, 90, 0))), { text: "Codex 2: 95% left", warn: false });
assert.deepEqual(limitsShort(read(ghost)), { text: "", warn: false }); // the way to the page stays
// One window was read just now, the week long before: that says nothing of what is to come either.
const mixed = { ...week(10, 4, 0), windows: [{ scope: "", minutes: 300, used: 10, resets: now + 4 * HOUR }, { scope: "", minutes: 10080, used: 50, resets: now + 150 * HOUR, at: now - 3 * HOUR }] };
assert.doesNotMatch(limitsCard(read(mixed)), /Runs out/);
assert.match(limitsCard(read(mixed)), /3\\sh ago/);
assert.match(limitSheet(read(mixed), "openai0").html, /^<h3>5h<\\/h3>((?!As of).)*<h3>7d<\\/h3>.*As of.*As of/);
assert.deepEqual(limitsShort(read(mixed)), { text: "", warn: false });

// Accounts that look the same are counted, as in the apps, and the plan is said where it tells them apart.
const many = (...plans) => ({ width: 900, d: { limits: plans.map(([name, plan]) => ({ provider: "openai", name, plan, at: now, windows: [{ scope: "", minutes: 300, used: 5, resets: null }] })) } });
const named = (...plans) => [...limitsCard(many(...plans)).matchAll(/"name"><span><b>(.*?)<\\/b>/g)].map((x) => x[1].replace(/<.*?>/g, ""));
assert.deepEqual(named(["Codex", "Pro"], ["Codex", "Pro"], ["Other", "Pro"]), ["Codex 1", "Codex 2", "Other"]);
assert.deepEqual(named(["Codex", "Plus"], ["Codex", "Pro"], ["Codex", "Pro"]), ["Codex Plus", "Codex Pro 1", "Codex Pro 2"]);
assert.deepEqual(["openai0", "openai1", "openai2"].map((id) => limitSheet(many(["Codex", "Pro"], ["Codex", "Pro"], ["Other", ""]), id).title), ["Codex Pro 1", "Codex Pro 2", "Other"]);

// A part that is new since somebody arranged the page comes in where it starts.
const { prefs, shown } = await import(lib + "/prefs.js");
assert.deepEqual(prefs.parts, ["chart", "limits", "tools", "models", "machines"]);
assert.deepEqual(shown("parts"), ["tools", "models"]); // and is off, as it starts
assert.deepEqual(prefs.colours, { openai: "#10a37f" }); // only a colour, and only of a company that has one
console.log("true");
"""


# Whoever opened the page before starts from the quiet one, once, with the colours and the time picked then.
BEFORE = """
import assert from "node:assert/strict";
const old = JSON.stringify({ range: "30d", grouped: false, colours: { openai: "#10a37f" }, figures: ["cost", "tokens"], figuresOn: ["cost"], parts: ["chart", "limits"], partsOn: ["limits"], by: { overview: "cost" }, sort: { overview: "cost" } });
const kept = new Map([["tally.shown.v1", old]]);
globalThis.localStorage = { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value) };
const { forget, keep, prefs, reread, shown } = await import(process.argv[1] + "/prefs.js");
const now = () => [shown("figures"), shown("parts"), prefs.by.overview, prefs.range, prefs.grouped, prefs.colours];
assert.deepEqual(now(), [["tokens", "cost"], ["chart"], "tokens", "30d", false, { openai: "#10a37f" }]);
assert.equal(reread(), false);
keep({ partsOn: ["models"], figuresOn: ["speed"] });
assert.equal(reread(), false);
assert.deepEqual(now().slice(0, 2), [["speed"], ["models"]]); // what is picked from now on stays
keep({ partsOn: [] });
kept.set("tally.shown.v2", kept.get("tally.shown.v2").replace('"range":"30d"', '"range":"7d"')); // in another tab
assert.equal(reread(), true);
assert.deepEqual([prefs.range, shown("parts")], ["7d", []]); // no part at all is a choice too
assert.equal(kept.get("tally.shown.v1"), old);
forget();
assert.deepEqual(now(), [["tokens", "cost"], ["chart"], "tokens", "7d", true, {}]);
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

    def test_limits(self):
        self.assertTrue(self.node(LIMITS))

    def test_choices_from_before_the_quiet_page(self):
        self.assertTrue(self.node(BEFORE))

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

    def test_what_cannot_be_read_has_words(self):
        from tally.ingest import PARTLY, SOURCE_INFO, UNREADABLE
        words = self.node(WORDS)["en"]
        self.assertEqual({k for k in words if k.startswith("partly.")}, {"partly." + why for why in PARTLY.values()})
        self.assertEqual({k for k in words if k.startswith("unread.")}, {"unread." + why for why in UNREADABLE})
        self.assertEqual(set(PARTLY) - {s["id"] for s in SOURCE_INFO if s.get("partly")}, set())

    def test_all_scripts_are_fetched_at_once(self):
        scripts = {"/js/%s" % p.relative_to(WEB).as_posix() for p in WEB.rglob("*.js") if p.parent.name != "lang"}
        self.assertEqual(set(re.findall(r'modulepreload" href="([^"]+)"', (WEB.parent / "index.html").read_text())), scripts)

    def test_icons_have_one_source(self):
        for file in (*WEB.rglob("*.js"), WEB.parent / "index.html"):
            if file.name not in ("icons.js", "board.js"):  # the chart is drawn in board.js
                self.assertNotIn("<svg", file.read_text(), file.name)
        self.assertEqual((WEB / "board.js").read_text().count("<svg"), 1)
        shapes = (WEB / "icons.js").read_text()
        self.assertIn('down: "%s"' % re.search(r' d="([^"]+)"', (WEB.parent / "chevron.svg").read_text())[1], shapes)
        for file in (ROOT / "app/Assets.xcassets").glob("*/*.svg"):
            self.assertIn('%s: "%s"' % (file.stem, re.search(r' d="([^"]+)"', file.read_text())[1]), shapes.replace("|", ""))
        small, swift = (ROOT / "contrib/icon/small.svg").read_text(), (ROOT / "mac/Marks.swift").read_text()
        numbers = lambda text: [float(n) for n in re.findall(r"[0-9.]+", text)]
        posts = [numbers(" ".join(x)) for x in re.findall(r'<rect x="(.+?)" y="(.+?)" width="(.+?)" height="(.+?)" rx', small)]
        self.assertEqual(posts, [numbers(x) for x in re.findall(r"CGRect\((x: \d[^/)]+)\)", swift)])
        self.assertEqual(sorted(numbers(x) for x in re.findall(r'data-light="(.+?)"', small)), sorted(numbers(x) for x in re.findall(r"= line\((.+?)\)", swift)))

    def test_the_app_names_whole_actions(self):
        # NSText.copy alone is the copy of any object, and Command-C ended the app.
        for file in (ROOT / "mac").glob("*.swift"):
            self.assertEqual(re.findall(r"#selector\(NS\w+\.\w+\)", file.read_text()), [], file.name)

    def test_the_app_has_every_word(self):
        source = lambda folder: "".join(p.read_text() for p in sorted((ROOT / folder).glob("*.swift")))
        used = set(re.findall(r'\bt\("([^"]+)"[),]', "".join(map(source, ("mac", "ios", "app", "widgets", "shared")))))
        used |= set(re.findall(r'"([A-Z][^"\\]*)"', source("widgets").partition("// MARK: the two")[0].rpartition("// MARK: what can be chosen")[2]))
        used |= set(re.findall(r'(?:text: |\? |: |Name\(|description\()"([A-Z][^"]*)"', source("widgets").partition("// MARK: the two")[2]))
        files = sorted((ROOT / "shared/words").glob("*/Localizable.strings"))
        self.assertEqual(len(files), len(self.node(WORDS)) - 1)  # English is in the source
        for file in files:
            words = dict(re.findall(r'^"(.+?)" = "(.+)";$', file.read_text(), re.M))
            self.assertEqual(set(words), used, file.parent.name)
            for english, text in words.items():
                self.assertEqual(english.count("%@"), text.count("%@"), (file.parent.name, english))

    def test_a_name_that_ends_in_a_number_is_told_from_the_next_one(self):
        said = [(lang, key, words[key].replace("{name}", "Codex 1").replace("{in}", "24 h").replace("{left}", "40%")) for lang, words in self.node(WORDS).items() for key in ("limits.out", "limits.left")]
        for file in sorted((ROOT / "shared/words").glob("*.lproj/Localizable.strings")):
            words = dict(re.findall(r'^"(%@.*?)" = "(.*)";$', file.read_text(), re.M))
            said += [(file.parent.name, key, words[key].replace("%@", "Codex 1", 1).replace("%@", "24 h", 1)) for key in ("%@ runs out in %@", "%@: %@ left", "%@: %@")]
        self.assertEqual(len(said), 2 * 10 + 3 * 9)
        for x in said:
            self.assertNotRegex(x[2], r"1\s*\d", x)

    def test_the_app_has_the_words_of_the_page(self):
        subprocess.run(["node", ROOT / "contrib/words.mjs", "--check"], check=True, capture_output=True)
        code = "".join(p.read_text() for folder in ("app", "mac", "ios") for p in sorted((ROOT / folder).glob("*.swift")))
        keys, used = set(self.node(WORDS)["en"]), {key for said in re.findall(r"\b(?:say|Fact)\(([^()]+)", code) for key in re.findall(r'(?<!== )"([a-z][\w.]*)"(?!:)', said)}
        self.assertGreater(len(used), 50)
        self.assertEqual({key for key in used if key not in keys and not (key.endswith(".") and any(k.startswith(key) for k in keys))}, set())

    def test_numbers_and_dates_as_people_write_them(self):
        self.assertEqual(self.node(NUMBERS, "nl,es-MX,en-GB"), [
            "es",
            "345M 100M $1,235 <$0.01 >99.9% 1.3s 09/03/2020",
            "3.5_亿 1.0_亿 $1,235 <$0.01 >99.9% 1.3_秒 2020年3月9日",
            "3.5억 1.0억 $1,235 <$0.01 >99.9% 1.3초 2020년_3월_9일",
            "345M 100M 1.235_$ <0,01_$ >99,9_% 1,3_s 9.3.2020",
            "345M 100M $1,235 <$0.01 >99.9% 1.3_s 9/3/2020",
            "$1,00,000 $2 $1.60 1B 100%", "13:0014:00", "14:00",
        ])

    @unittest.skipUnless(shutil.which("xcrun"), "needs Xcode")
    def test_the_apps_say_the_same(self):
        now, hour = time.time() * 1000, 3_600_000
        window = lambda scope, minutes, used, left: {"scope": scope, "minutes": minutes, "used": used, "resets": left and now + left * hour}
        plan = lambda *windows, ago=0: {"provider": "openai", "name": "Codex", "plan": "Pro", "at": now - ago * hour, "windows": list(windows)}
        asked = json.dumps({"now": now, "numbers": [0, 0.001, 7, 99.4, 1234.5, 99_960, 999_999, 345e6, 99_999_999, 1.3e9, 23.4e9, 38 * 60e3, 2.3 * hour, 9.96 * hour, 47.7 * hour, 3.6 * 24 * hour, 5 * 24 * hour], "plans": [
            plan(window("", 300, 20, 2), window("", 10080, 55, 84)), # the least left
            plan(window("", 300, 90, 2), window("", 10080, 95, 1)), # runs out first
            plan(window("", 300, 100, 2), window("Opus", 10080, 100, 84), window("", 10080, 80, 160)),
            plan(window("", 300, 60, 1), window("", 10080, 61, 100), ago=3), # that time has come
            plan(window("", 300, 0, None), window("", 10080, 3, 100)),
            plan(window("", 10080, 45, 128), window("Opus", 10080, 50, 80), ago=2), # too old to say when it runs out
            plan(window("", 10080, 45, 128), window("Opus", 10080, 50, 80), ago=.9),
            plan(window("", 300, 10, 4), {**window("", 10080, 50, 150), "at": now - 3 * hour}, window("Opus", 10080, 52, 80)), # only the week is old
        ]})
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "main.swift").write_text(ALIKE_APP)
            made = subprocess.run(["xcrun", "swiftc", "-swift-version", "6", folder + "/main.swift", ROOT / "shared/Snapshot.swift", ROOT / "shared/Numbers.swift", "-o", folder + "/say"], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            app = json.loads(subprocess.run([folder + "/say", asked, "-AppleLanguages", "(nl)"], capture_output=True, text=True, check=True).stdout)
        page = self.node(ALIKE_PAGE, asked)
        self.assertEqual(app["twins"][:4], ["Codex 1", "Codex 2", "openai Codex Pro", "openai Codex Pro 2"])  # both can be chosen
        self.assertRegex(" ".join(app["twins"][4:]), "Mar.* März$")
        self.assertEqual(app["shares"], ["", "a 99.2, other 0.8", "a 99.7", "a 50, b 30, c 20", "a 50, b 30, other 20", "a 40, d 30, other 30", "other 5"])
        bare = lambda text: re.sub(r"\s", "", text)
        for language, said in page.items():
            for here, there in zip(said, app[language], strict=True):
                self.assertTrue(bare(there).startswith(bare(here)), (language, here, there)) # a span is followed by its unit


if __name__ == "__main__":
    unittest.main()
