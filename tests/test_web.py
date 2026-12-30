"""The sums the page makes itself: models to a company, days to a week. Needs node; the server has none and skips it."""

import json
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tests.own_prefs import own_name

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
const { fmtRate } = await import(process.argv[1] + "/format.js");
assert.deepEqual([4, 25, 0.2, 2.5, 0.075, 1.0000000001, 1234.5].map(fmtRate), ["$4", "$25", "$0.20", "$2.50", "$0.075", "$1", "$1,234.50"]); // cents are two figures, as everywhere
assert.deepEqual([money({ tokens: 0, cost: 0 }), money({ tokens: 9, cost: 0, unpriced: 9 }), money({ tokens: 9, cost: 0, unpriced: 0 })], ["", "暂无价格", "免费"]);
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
assert.deepEqual([...new Set(texts())], ["未标注型号"]);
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
assert.match(sheet(30, 2), /Left<\\/dt><dd>70%.*Left at an even pace<\\/dt><dd>40%/); // three of five hours are gone
assert.doesNotMatch(card(60, 2), /Runs out/); // at an even pace
assert.match(card(90, 2), /Runs out in 20min/); // 90 in three hours: the last 10 take 20 minutes, and it starts again in 120
assert.doesNotMatch(card(100, 2), /Runs out/);
assert.match(card(100, 2), /full/);
const later = limitsCard({ width: 900, d: { limits: [{ provider: "openai", name: "Codex", plan: "Pro", at: now - 3 * HOUR, windows: [{ scope: "", minutes: 300, used: 50, resets: now + HOUR }] }] } });
assert.doesNotMatch(later, /Runs out/); // by then it was full, or not: nobody has looked since
assert.match(later, /3\\sh ago/);
assert.match(card(100, -1), /--left:100%/); // its time has come: nobody has used any of it yet
assert.match(sheet(100, -1), /Left<\\/dt><dd>100%.*Starts with the next call/);
assert.doesNotMatch(sheet(0, null), /even pace/); // it starts with the next call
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

# The page itself, main.js and all, with just enough of a browser around it: what is drawn is kept as text, and an answer
# can be held back. `server` is what the server knows; an answer says what it knew when it was asked.
PAGE = r"""
import assert from "node:assert/strict";
const handlers = {}, places = {}, stack = [], held = [], posts = [], asked = [], waits = [], finding = [];
const title = () => place("title").html.replace(/<i.*?<\/i>|<\/?span>/g, "");
const place = (id) => (places[id] ??= {
  id, html: "", dataset: {}, childNodes: [], children: [], clientWidth: 390, open: false,
  style: { setProperty() {} }, classList: { toggle() {}, contains: () => false },
  append(html) { this.html = html; }, replaceChildren() { this.html = ""; }, setAttribute(name, value) { this[name] = value; },
  querySelector: () => null, querySelectorAll: () => [], contains: () => false, on: {}, addEventListener(type, f) { this.on[type] = f; }, focus() {},
  showModal() { this.open = true; }, close() { this.open = false; },
});
const on = (type, f) => (handlers[type] ??= []).push(f);
const give = (name, value) => Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
give("window", globalThis);
give("navigator", { languages: ["en"] });
give("localStorage", { getItem: () => null, setItem() {}, removeItem() {} });
give("matchMedia", () => ({ matches: true }));
give("getComputedStyle", () => ({ getPropertyValue: () => "" }));
give("ResizeObserver", class { observe() {} });
give("FormData", class { constructor(form) { return Object.entries(form.fields); } });
give("scrollTo", () => {});
give("scrollY", 0);
const soon = setTimeout;
give("setTimeout", (f, ms) => (waits.push(ms), soon(f, ms)));
give("addEventListener", on);
give("location", { origin: "http://tally.test", hash: "" });
give("history", { state: null, pushState(state, _, hash) { stack.push(location.hash); this.state = state; location.hash = hash; }, replaceState(state, _, hash) { this.state = state; location.hash = hash; } });
give("document", {
  documentElement: place("html"), body: {}, activeElement: null, hidden: false, addEventListener: on,
  getElementById: place, querySelector: place,
  createElement: () => ({ content: { childNodes: [] }, set innerHTML(html) { this.content.childNodes = [html]; } }),
});

const sum = (more) => ({ tokens: 100, cost: 1, unpriced: 0, calls: 1, input: 40, cache_read: 50, cache_write: 0, output: 10, hit_rate: 0.5, times: [0, 0, 0, 0, 0, 0], ...more });
const server = { timezone: "system", refuses: "", input: 1, more: {}, by_model: null, refresh: undefined, offline: false };
const session = (id, more) => sum({ id, source: "s", agent: "Tool", label: "talk " + id, project: "fixture", project_raw: "/home/dev/hidden-folder/fixture", project_path: "~/dev/hidden-folder/fixture", models: ["Priced"], devices: [], first: 1, last: 2, duration_ms: 1, ...more });
function overview(params) {
  const priced = { id: "priced", label: "Priced", provider: "openai", providers: ["OpenAI"], agents: ["Tool"], priced: true, reported_cost: false, sessions: 1, rates: { input: server.input, output: 1, cache_read: 1, cache_write: 1, assumed: false } };
  const by_model = server.by_model || [sum({ ...priced, cost: server.input })];
  const add = (key) => by_model.reduce((n, m) => n + m[key], 0);
  return {
    generated_at: 1, unit: "hour", timezone: { id: server.timezone }, by_model, by_agent: server.by_agent || [], by_device: server.by_device || [], limits: [], active_filters: [], focus_options: { models: [] },
    ...(server.refresh ? { refresh: { ...server.refresh } } : {}),
    totals: sum({ cost: add("cost"), tokens: add("tokens"), unpriced: add("unpriced"), cost_parts: { input: 1, cache_read: 0, cache_write: 0, output: 0 }, cost_parts_estimated: false, ...server.more.totals }),
    buckets: [{ key: "2026-01-01 00", tokens: 1, cost: 1, by_model: {}, cost_by_model: {}, parts_by_model: {}, times_by_model: {} }],
    ...(params.get("lists") === "1" ? { by_session: [session("a"), session("b")], by_project: [sum({ id: "/home/dev/hidden-folder/fixture", label: "fixture", project_path: "~/dev/hidden-folder/fixture", agents: ["Tool"] })], sessions_truncated: false, ...server.more, ...((params.has("q") || params.has("sort")) && server.finds?.(params)) } : {}),
  };
}
const call = sum({ id: "c", time: 1, kind: "turn", source: "s", agent: "Tool", device: "", session: "talk", session_id: "a", project: "", project_raw: "-", model: "priced", model_label: "Priced", exact: "Priced", priced: true, estimated: true });
function answer(url) {
  if (url.pathname === "/api/overview") return overview(url.searchParams);
  if (url.pathname === "/api/calls") return { rows: [call], total: 1, totals: { calls: 1 } };
  return { refresh: server.refresh && { ...server.refresh }, timezone: server.timezone, zone: "UTC", offset: "UTC", lang: "en", demo: false, zones: [{ id: "system", label: "System", label_en: "System" }], all_zones: ["America/New_York", "Asia/Tokyo", "Europe/Berlin"] };
}
give("fetch", async (at, { body, signal } = {}) => {
  if (at === "/icon.svg") return { ok: false };
  const url = new URL(at);
  const sent = body && JSON.parse(body);
  if (server.offline) throw new TypeError("offline");
  asked.push(url.pathname);
  if (url.searchParams.has("q") || url.searchParams.has("sort")) finding.push(Object.fromEntries(url.searchParams));
  if (sent) posts.push(sent);
  let data = sent ? {} : answer(url);
  const i = held.findIndex((x) => x.when(url, sent));
  if (i >= 0) {
    const [mine] = held.splice(i, 1);
    mine.asked();
    await Promise.race([mine.gate, ...(mine.deaf ? [] : [new Promise((_, no) => signal?.addEventListener("abort", () => no(signal.reason)))])]);
    if (mine.deaf) return { ok: true, json: async () => data };
  }
  signal?.throwIfAborted();
  if (sent?.timezone && sent.timezone === server.refuses) return { ok: false, status: 400, json: async () => ({ error: "refused" }) };
  if (sent && "refresh" in sent && !(sent.refresh >= server.refresh.least && sent.refresh <= server.refresh.most)) return { ok: false, status: 400, json: async () => ({ error: "out of bounds" }) };
  if (sent?.refresh) Object.assign(server.refresh, { seconds: sent.refresh, page: server.page?.(sent.refresh) ?? sent.refresh });
  if (sent?.timezone) server.timezone = sent.timezone;
  if (sent && url.pathname === "/api/config") data = answer(url);
  if (sent?.input) server.input = Number(sent.input);
  return { ok: true, json: async () => data };
});

/** The next request like this one gets no answer until it is let go. deaf: and then also where nobody waits for it any more. */
function hold(when, deaf = false) {
  const x = { when, deaf };
  x.gate = new Promise((done) => { x.release = done; });
  x.seen = new Promise((done) => { x.asked = done; });
  held.push(x);
  return x;
}
const wait = (ms = 30) => new Promise((done) => soon(done, ms));
const fire = (type, event) => handlers[type].forEach((f) => f({ type, preventDefault() {}, ...event }));
const tap = (act, val = "") => { const el = { dataset: { act, val }, matches: () => false }; fire("click", { target: { closest: () => el } }); };
const change = (name, value) => fire("change", { target: { dataset: { change: name }, value } });
const type = (value) => fire("input", { target: { type: "search", value, dataset: {}, matches: () => true } });
const query = () => Object.fromEntries(new URLSearchParams(location.hash.slice(1)));
const range = (id) => (url) => url.pathname === "/api/overview" && url.searchParams.get("range") === id;
const [view, sheet] = [place("view"), place("sheet")];
const open = async (hash = "") => { location.hash = hash; await import(process.argv[1] + "/main.js"); await wait(60); };
const chosen = () => sheet.html.match(/data-change="tz">.*?value="([^"]+)" selected/s)?.[1];
const done = () => { console.log("true"); process.exit(0); };
"""

ZONES = PAGE + """
await open();
tap("settings");
const first = hold((url, sent) => sent?.timezone === "Europe/Berlin");
change("tz", "Europe/Berlin");
await first.seen;
change("tz", "Asia/Tokyo"); // passed over, for another one is picked before its turn
change("tz", "America/New_York");
await wait();
assert.deepEqual(posts.map((x) => x.timezone), ["Europe/Berlin"]); // the server is not told of two at once
assert.equal(chosen(), "America/New_York"); // and the page says what was picked last
first.release();
await wait(60);
assert.deepEqual(posts.map((x) => x.timezone), ["Europe/Berlin", "America/New_York"]);
assert.deepEqual([server.timezone, chosen()], ["America/New_York", "America/New_York"]);

// One that is refused stands in nobody's way, and only the last one is told of.
server.refuses = "Europe/Berlin";
change("tz", "Europe/Berlin");
change("tz", "Asia/Tokyo");
await wait(60);
assert.deepEqual([server.timezone, chosen(), /Not saved/.test(sheet.html)], ["Asia/Tokyo", "Asia/Tokyo", false]);
change("tz", "Europe/Berlin");
await wait(60);
assert.deepEqual([server.timezone, chosen(), /Not saved/.test(sheet.html)], ["Asia/Tokyo", "Asia/Tokyo", true]);
done();
"""

# How often the numbers are to be new. The bounds are the server's, and here they are not the ones it has now.
EVERY = PAGE + """
server.refresh = { seconds: 600, usual: 600, least: 20, most: 7200, page: 60, bar: 300 };
const picked = () => sheet.html.match(/aria-checked="true" tabindex="0" data-act="every" data-val="(\\d*)"/)?.[1];
const field = () => sheet.html.match(/data-change="seconds"[^>]* value="([^"]*)"/)?.[1];
const note = () => sheet.html.match(/<p class="(note|error)" data-every[^>]*>(.*?)<\\/p>/s)?.slice(1);
const sent = () => posts.splice(0).map((x) => x.refresh);
"""

EVERY_PICKED = EVERY + """
await open();
tap("settings");
assert.deepEqual([...sheet.html.matchAll(/data-act="every" data-val="(\\d*)"/g)].map((x) => x[1]), ["60", "180", "300", "600", ""]);
assert.ok(sheet.html.indexOf('data-act="every"') > sheet.html.indexOf('data-change="colour"') && sheet.html.indexOf('data-act="every"') < sheet.html.indexOf('data-change="lang"'));
assert.deepEqual([picked(), field(), note()], ["600", undefined, ["note", "Shorter intervals use more battery."]]);

// Several one after the other: the server hears of them in turn, and what is picked last is shown and kept.
const first = hold((url, sent) => sent?.refresh === 60);
tap("every", "60");
await first.seen;
assert.equal(picked(), "60"); // at once
tap("every", "180");
tap("every", "300");
await wait();
assert.deepEqual([sent(), picked()], [[60], "300"]);
const settings = hold((url, sent) => url.pathname === "/api/config" && !sent); // asked for before the last save, and answered after it
fire("focus", {});
await settings.seen;
first.release();
await wait(60);
settings.release();
await wait(60);
assert.deepEqual([sent(), picked(), server.refresh.seconds, view["aria-busy"]], [[300], "300", 300, false]);

// Nobody answers: that is said, and what counts is shown again.
server.offline = true;
tap("every", "60");
await wait(60);
assert.deepEqual([picked(), note()], ["300", ["error", "Not saved: Cannot reach the server"]]);
server.offline = false;
tap("every", "600");
await wait(60);
assert.deepEqual([sent(), picked(), note()[0]], [[600], "600", "note"]);

// Picked on another device: known when somebody comes back to the page.
Object.assign(server.refresh, { seconds: 45, page: 45 });
fire("focus", {});
await wait(60);
assert.deepEqual([picked(), field(), note()], ["", "45", ["note", "20–7200 s. Shorter intervals use more battery."]]);
Object.assign(server.refresh, { seconds: 180, page: 60 });
document.hidden = false;
fire("visibilitychange", {});
await wait(60);
assert.deepEqual([picked(), field()], ["180", undefined]);

// Another language, in the middle of it.
change("lang", "de");
await wait(60);
assert.match(sheet.html, />3\\sMin\\.</);
assert.equal(picked(), "180");
done();
"""

EVERY_OWN = EVERY + """
await open();
tap("settings");
tap("every", "");
assert.deepEqual([picked(), field(), posts.length], ["", "600", 0]); // only opened
for (const bad of ["", " ", "19", "7201", "90.5", "9e1", "-90", "soon"]) {
  change("seconds", bad);
  await wait(1);
  assert.deepEqual([posts.length, picked(), field(), note()], [0, "", bad, ["error", "Enter a whole number from 20 to 7200"]], bad);
}
change("seconds", "90");
await wait(60);
assert.deepEqual([sent(), picked(), field(), note()[0]], [[90], "", "90", "note"]);
change("seconds", "90"); // Enter, and then the field is left
await wait();
assert.deepEqual(sent(), []);
change("seconds", " １２０ "); // the digits of another keyboard
await wait(60);
assert.deepEqual([sent(), field()], [[120], "120"]);
change("seconds", "300"); // it stays where it was typed, or everything under it would move
await wait(60);
assert.deepEqual([sent(), picked(), field()], [[300], "", "300"]);
tap("close");
tap("settings");
assert.deepEqual([picked(), field()], ["300", undefined]); // and is one of the four when it is opened again

// Something wrong is typed, and the settings are closed and opened again.
tap("every", "");
change("seconds", "5");
assert.equal(note()[0], "error");
tap("close");
tap("settings");
assert.deepEqual([picked(), field(), note()[0]], ["300", undefined, "note"]);

// Escape: the browser has closed them when it says that something was typed, and they stay closed.
tap("every", "");
sheet.on.cancel?.();
sheet.open = false;
change("seconds", "77");
sheet.on.close();
await wait(60);
assert.deepEqual([sent(), sheet.open], [[77], false]);
tap("settings");
tap("every", "300");
await wait(60);
sent();

// What was typed while nobody answers is not passed off for what counts. The same can be sent once more.
tap("every", "");
server.offline = true;
change("seconds", "75");
await wait(60);
assert.deepEqual([field(), note()], ["300", ["error", "Not saved: Cannot reach the server"]]);
server.offline = false;
change("seconds", "75");
await wait(60);
assert.deepEqual([sent(), field(), note()[0]], [[75], "75", "note"]);
// Typed, and then one of the four pressed: that is a save of the one and then of the other.
change("seconds", "80");
tap("every", "60");
await wait(60);
assert.deepEqual([server.refresh.seconds, picked(), field()], [60, "60", undefined]);
// Somebody is about to type while one of the four is picked on another device: the field does not go away under their hands.
Object.assign(server.refresh, { seconds: 45 });
fire("focus", {});
await wait(60);
assert.equal(field(), "45");
fire("focusin", { target: { dataset: { change: "seconds" } } });
Object.assign(server.refresh, { seconds: 300 });
fire("focus", {});
await wait(60);
assert.deepEqual([picked(), field()], ["", "300"]);
// The time zone is saved, and what is typed wrongly stays meanwhile.
tap("every", "");
change("seconds", "7");
change("tz", "Asia/Tokyo");
for (let i = 0; i < 12; i++) assert.equal((await wait(5), field()), "7");
done();
"""

EVERY_CLOCK = EVERY + """
const pages = () => asked.splice(0).filter((x) => x === "/api/overview").length;
const next = () => waits.splice(0).filter((ms) => ms > 1000).at(-1);
if (process.argv[2] === "old") { // a server that does not know of it
  server.refresh = undefined;
  await open();
  assert.ok(next() > 59000);
  tap("settings");
  assert.ok(!sheet.html.includes('data-act="every"') && sheet.html.includes('data-change="tz"'));
  server.offline = true;
  tap("retry");
  let again; // on a busy computer it takes a while until it has failed
  for (let i = 0; !again && i < 100; i++) await wait(50), (again = next());
  assert.ok(again > 13000 && again <= 15000, `${again}`);
  done();
}
Object.assign(server.refresh, { seconds: 3600, page: 3600 });
server.page = (seconds) => (seconds === 60 ? 0.15 : seconds === 180 ? 5 : seconds);
await open("#view=calls&range=7d");
assert.ok(next() > 3599000);
await wait(200);
pages();
// More rows of the same days: what stands around them is known, but not for an hour.
tap("more", "calls:100");
await wait();
assert.equal(pages(), 0);
const clock = performance.now.bind(performance);
performance.now = () => clock() + 61000;
tap("more", "calls:150");
await wait();
assert.equal(pages(), 1);

tap("settings");
tap("every", "60"); // here that is every 150 ms, and it begins now and not in an hour
const from = clock();
let quick = 0; // the numbers around the rows too, each time. On a busy computer each takes longer, never less
for (let i = 0; quick < 3 && i < 100; i++) await wait(50), (quick += pages());
assert.ok(quick >= 3 && quick <= (clock() - from) / 150 + 2, `${quick} in ${clock() - from} ms`);
server.offline = true;
waits.length = 0;
await wait(400);
assert.ok(waits.splice(0).filter((ms) => ms > 1000).length === 0, "it waits longer after a failure than otherwise");
server.offline = false;
let back = 0;
for (let i = 0; !back && i < 100; i++) await wait(50), (back = pages());
assert.ok(back >= 1);
waits.length = 0;
tap("every", "180");
let left; // of the new interval, what is left since the last answer
for (let i = 0; !left && i < 50; i++) await wait(20), (left = next());
assert.ok(left > 1000 && left <= 5000, `${left}`);
pages();
await wait(400);
assert.equal(pages(), 0);
done();
"""

# Picked on another device while the page stays open: the numbers say it, the settings are not asked for.
EVERY_ELSEWHERE = EVERY + """
const next = () => waits.splice(0).filter((ms) => ms > 1000).at(-1);
const overviews = () => asked.splice(0);
server.page = (seconds) => (seconds === 600 ? 60 : seconds);
await open();
await wait(200);
tap("settings");
asked.length = 0;
Object.assign(server.refresh, { seconds: 30, page: 0.15 });
fire("online", {}); // any asking for numbers
const heard = []; // on a busy computer it takes a while
for (let i = 0; heard.filter((x) => x === "/api/overview").length < 3 && i < 100; i++) await wait(50), heard.push(...overviews());
assert.ok(heard.filter((x) => x === "/api/overview").length >= 3 && !heard.includes("/api/config"), heard.join());
assert.deepEqual([picked(), field()], ["", "30"]);

// An answer that was asked for before a choice of this page's own, and comes after it, does not bring the old one back.
const late = hold((url) => url.pathname === "/api/overview");
await late.seen;
tap("every", "600");
await wait(60);
assert.deepEqual([sent(), picked()], [[600], "600"]);
waits.length = 0;
late.release();
await wait(60);
assert.equal(picked(), "600");
assert.ok(next() > 59000);

// Nor does one that comes while a choice is still on its way.
const slow = hold((url, x) => x?.refresh === 180);
tap("every", "180");
await slow.seen;
Object.assign(server.refresh, { seconds: 45, page: 45 });
fire("online", {});
await wait(60);
assert.equal(picked(), "180");
slow.release();
await wait(60);
assert.deepEqual([sent(), picked(), server.refresh.seconds], [[180], "180", 180]);
done();
"""

PRICES = PAGE + """
const early = hold(range("7d")); // made ready before it is asked for
await open("#range=24h&view=model&pick=m:priced");
await early.seen;
assert.ok(view.html.includes("$1.00"));
const again = hold(range("24h"));
const typed = { input: "7", output: "1", cache_read: "", cache_write: "0" };
const elements = Object.fromEntries(Object.keys(typed).map((name) => [name, { defaultValue: "1", dataset: { was: "1.0000000000000002" } }]));
if (process.argv[2] === "price") fire("submit", { target: { dataset: { model: "priced" }, fields: typed, elements, closest: () => ({}) } });
else {
  server.input = 7; // with other days the same calls come to something else
  tap("settings");
  change("tz", "Asia/Tokyo");
}
await again.seen;
// all four go, so that a hub of before takes none for 0; those left as shown or empty go unrounded, and are named
if (process.argv[2] === "price") assert.deepEqual(posts, [{ model: "priced", input: "7", output: "1.0000000000000002", cache_read: "1.0000000000000002", cache_write: "0", kept: ["output", "cache_read"] }]);
assert.equal(view["aria-busy"], true); // the old amounts are not passed off for the new ones
again.release();
early.release();
await wait(60);
assert.ok(view["aria-busy"] === false && view.html.includes("$7.00"));
const later = hold(range("7d"));
tap("range", "7d");
await later.seen;
assert.ok(view["aria-busy"] === true && !view.html.includes("$1.00"), "an amount from before the change is back");
later.release();
await wait(60);
assert.ok(view["aria-busy"] === false && view.html.includes("$7.00"));
if (process.argv[2] === "price") { // a model without a price: an empty cache field is billed as input
  const fields = { input: "3", output: "4", cache_read: "", cache_write: "" };
  const count = posts.length;
  const send = () => fire("submit", { target: { dataset: { model: "new" }, fields, elements: Object.fromEntries(Object.keys(fields).map((name) => [name, { defaultValue: "", dataset: {} }])), closest: () => ({}) } });
  send(); // a form of another model than the one the page is about: whatever it was, its prices go nowhere
  await wait(60);
  assert.equal(posts.length, count);
  tap("model", "new");
  send();
  await wait(60);
  assert.deepEqual(posts.at(-1), { model: "new", input: "3", output: "4", cache_read: "3", cache_write: "3", kept: ["cache_read", "cache_write"] });
}
done();
"""

SEARCHES = PAGE + """
server.more = { sessions_truncated: true };
await open("#view=sessions&range=7d");
const note = () => view.html.match(/<p class="note">.*?<\\/p>/s)?.[0] || "";
assert.match(note(), /Showing only the 2 sessions with the highest usage/);
assert.ok(view.html.indexOf(note()) < view.html.indexOf('data-act="sessionInfo"')); // over the list, not at its end
type("talk a");
await wait(400);
assert.equal(finding.at(-1).q, "talk a"); // the server is asked, and one up to 2.9.1 takes no notice
assert.match(note(), /Searched only the 2 sessions with the highest usage/);
type("nowhere");
await wait(400);
assert.match(view.html, /No results/);
assert.match(note(), /Searched only.*data-act="range" data-val="24h">Shorten the time range: 24 h<.*data-act="searchCalls"/s);
tap("searchCalls");
await wait(60);
assert.deepEqual([query().view, query().q, query().range], ["calls", "nowhere", "7d"]);
type("half a wo"); // and away before it is looked for
tap("home");
await wait(400);
assert.equal(query().q, undefined);

server.more = {};
tap("view", "sessions");
await wait(60);
assert.equal(note(), "");
const before = finding.length;
tap("tab", "projects");
type("hidden-folder"); // it is in the path alone
await wait(120);
assert.match(view.html, /data-act="project"/);
tap("project", "/home/dev/hidden-folder/fixture");
await wait(120);
assert.match(view.html, /data-act="sessionInfo"/);
assert.equal(query().q, undefined);
assert.match(stack.at(-1), /q=hidden-folder/); // one step back it is there again
type("hidden-folder"); // the sessions are found by the same words
await wait(120);
assert.match(view.html, /data-act="sessionInfo"/);
assert.equal(finding.length, before); // all of the list is here: searched at once, without the server
done();
"""

# A server that searches and sorts: the list was cut off, so it is asked, and what it says is shown as it is.
FINDS = PAGE + """
const many = (n, word) => Array.from({ length: n }, (_, i) => session(word + i, { label: word + " " + i }));
let found = { by_session: many(1, "zed"), by_project: [], sessions_matched: 1, sessions_returned: 1, sessions_truncated: false };
server.more = { sessions_truncated: true };
server.finds = (params) => (params.get("q") === "nowhere" ? { by_session: [], by_project: [], sessions_matched: 0, sessions_returned: 0, sessions_truncated: false }
  : params.get("q")?.startsWith("old") ? { ...found, by_session: many(1, "stale") } : found);
await open("#view=sessions&range=7d");
const note = () => view.html.match(/<p class="note">.*?<\\/p>/s)?.[0] || "";
const rows = () => [...view.html.matchAll(/data-act="sessionInfo" data-val="s\\n([^"]+)"/g)].map((m) => m[1]);
assert.match(note(), /Showing only the 2 sessions with the highest usage/); // as ever: nothing was asked for
assert.equal(finding.length, 0);

type("unlike any of them");
await wait(120);
assert.equal(finding.length, 0); // as long as a search of the calls waits
await wait(300);
assert.deepEqual([finding.length, finding[0].q, finding[0].sort, finding[0].unnamed, finding[0].noproject], [1, "unlike any of them", "tokens", "Not named", "No project recorded"]);
assert.deepEqual(rows(), ["zed0"]); // what the server found, not searched once more here
assert.equal(note(), ""); // all were looked at: nothing is left to say

found = { by_session: many(45, "row"), by_project: [], sessions_matched: 1200, sessions_returned: 45, sessions_truncated: true };
change("sort", "cost");
await wait(60);
assert.deepEqual([finding.at(-1).sort, finding.at(-1).q], ["cost", "unlike any of them"]);
assert.match(note(), /Showing the first 45 of 1,200 sessions/);
assert.equal(rows().length, 20); // a page of them, in the order of the server
assert.deepEqual(rows().slice(0, 2), ["row0", "row1"]);
tap("more", "sessions:40");
assert.equal(rows().length, 40);

type("nowhere");
await wait(400);
assert.match(view.html, /No results/);
assert.equal(note(), "");

// A slow answer to what was typed before does not cover the one to what is typed now.
const slow = hold((url) => url.searchParams.get("q") === "old words", true);
type("old words");
await slow.seen;
await wait(10);
assert.equal(view["aria-busy"], true);
type("newer words");
await wait(400);
slow.release();
await wait(60);
assert.ok(!view.html.includes("stale"));
assert.deepEqual(rows().slice(0, 1), ["row0"]);

tap("range", "30d"); // another time: asked with the same words and order
await wait(60);
assert.deepEqual([finding.at(-1).range, finding.at(-1).q, finding.at(-1).sort], ["30d", "newer words", "cost"]);

change("sort", "tokens");
await wait(60);
const count = finding.length;
type("");
await wait(400);
assert.equal(finding.length, count); // neither words nor another order: the answer of before
assert.match(note(), /Showing only the 2 sessions with the highest usage/);
done();
"""

# What is typed is remembered at once, and only the question waits: whatever is picked meanwhile takes the words along.
FINDS_TYPED = PAGE + """
const box = { type: "search", value: "", dataset: {}, matches: () => true };
place("search").querySelector = () => box; // the one box of the page, which a drawing fills when somebody is elsewhere
const write = (value) => { box.value = value; fire("input", { target: box }); };
server.more = { sessions_truncated: true };
server.finds = () => ({ by_session: [session("z")], by_project: [], sessions_matched: 1, sessions_returned: 1, sessions_truncated: false });
await open("#view=sessions&range=7d");

const takes = async (word, pick, more) => {
  write(word);
  await wait(100); // the question has not gone out yet
  pick();
  await wait(60);
  assert.equal(box.value, word, "the box lost " + word);
  assert.equal(query().q, word);
  await wait(400);
  assert.deepEqual([box.value, query().q], [word, word]);
  const last = finding.at(-1);
  assert.deepEqual(Object.fromEntries(Object.keys({ q: word, ...more }).map((key) => [key, last?.[key]])), { q: word, ...more }, "not asked with " + word);
};
await takes("one", () => tap("range", "30d"), { range: "30d" });
await takes("two", () => tap("device", "laptop"), { device: "laptop" });
await takes("three", () => tap("unfilter", "device"), { range: "30d" });
await takes("four", () => change("sort", "cost"), { sort: "cost" });
await takes("five", () => tap("tab", "projects"), {});
assert.equal(query().tab, "projects");
await takes("six", () => tap("tab", "sessions"), {});

write("seven"); // and on to where each call is
tap("searchCalls");
await wait(60);
assert.deepEqual([query().view, query().q], ["calls", "seven"]);
await takes("eight", () => tap("range", "7d"), { range: "7d" }); // the calls are searched by the same box

write("nine"); // away to the first page: it was for the one that is left
tap("home");
await wait(400);
assert.equal(query().q, undefined);
assert.ok(!finding.some((x) => x.q === "nine"));

server.more = {}; // all of the list is here: searched on this page, at once
delete server.finds;
tap("view", "sessions");
await wait(60);
const before = finding.length;
write("talk b");
await wait(30);
tap("tab", "projects");
tap("tab", "sessions");
await wait(200);
assert.equal(box.value, "talk b");
assert.deepEqual([...view.html.matchAll(/data-act="sessionInfo" data-val="s\\n([^"]+)"/g)].map((m) => m[1]), ["b"]);
assert.equal(finding.length, before);
done();
"""

# The list grows past what comes whole while it is being searched.
FINDS_WHEN_CUT = PAGE + """
await open("#view=sessions&range=7d");
type("talk a");
await wait(120);
assert.equal(finding.length, 0); // all of it is here
server.more = { sessions_truncated: true };
server.finds = () => ({ by_session: [session("z")], sessions_matched: 1, sessions_returned: 1, sessions_truncated: false });
fire("visibilitychange", {}); // the numbers are asked for again, and now the list is cut off
await wait(120);
assert.deepEqual(finding.map((x) => x.q), ["talk a"]); // asked of the server at once, not only the next time
assert.match(view.html, /data-val="s\\nz"/);
assert.equal(view["aria-busy"], false);
done();
"""

# An address with words in it, which is the first thing asked.
FINDS_AT_ONCE = PAGE + """
server.finds = () => ({ by_session: [session("z")], by_project: [], sessions_matched: 1, sessions_returned: 1, sessions_truncated: false });
await open("#view=sessions&range=7d&q=zed");
await wait(60);
assert.deepEqual([finding[0].q, finding[0].unnamed, finding[0].noproject], ["zed", "Not named", "No project recorded"]);
assert.match(view.html, /data-val="s\\nz"/);
done();
"""

AMOUNTS = PAGE + """
const model = (id, more) => sum({ id, label: id, provider: "openai", providers: ["OpenAI"], agents: ["Tool"], priced: true, reported_cost: false, sessions: 1, rates: { input: 1, output: 1, cache_read: 1, cache_write: 1, assumed: false }, ...more });
const lacking = { cost: 0, unpriced: 100, priced: false, rates: null };
server.by_model = [model("known"), model("guessed", { rates: { input: 1, output: 1, cache_read: 1, cache_write: 1, assumed: true } }), model("lacking", lacking), model("told", { reported_cost: true, rates: { input: 1, assumed: true } })];
await open("#range=24h");
assert.match(view.html, /\\$3\\.00\\+/);
assert.match(view.html, /“\\+” means some usage has no price.*data-act="unpriced"/s);
tap("unpriced");
assert.deepEqual([...sheet.html.matchAll(/data-act="model" data-val="(\\w+)"/g)].map((x) => x[1]), ["lacking"]);
const value = () => (sheet.open ? sheet : view).html.match(/<dt>API value<\\/dt><dd[^>]*>(.*?)<\\/dd>/)[1];
const said = {};
for (const id of ["known", "guessed", "lacking", "told"]) tap("model", id), said[id] = value();
assert.deepEqual(said, { known: "$1.00", guessed: "$1.00 · estimated", lacking: "No price", told: "$1.00" }); // nothing is free, and a bill is no guess
tap("close");
for (const id of ["machines", "tools"]) {
  tap("view", id);
  await wait();
}
server.more = { totals: { cost_parts_estimated: true } };
tap("view", "cache");
tap("range", "7d");
await wait(60);
assert.match(view.html, /The breakdown is an estimate.*“\\+” means/s);
tap("view", "calls");
await wait(60);
tap("call", "c");
assert.equal(value(), "$1.00 · estimated");
tap("close");

// Nothing to explain where every price is known, nor where there is none at all.
server.more = {};
for (const [models, amount] of [[[model("known")], "$1.00"], [[model("lacking", lacking)], "No price"]]) {
  server.by_model = models;
  tap("view", "overview");
  tap("range", amount === "$1.00" ? "30d" : "all");
  await wait(60);
  assert.ok(view.html.includes(amount) && !view.html.includes("“+”"), amount);
}
done();
"""


# One figure at a time: what the bars and the order say, and the page of one model.
COMPARED = PAGE + """
const model = (id, provider, times, more) => sum({ id, label: id.toUpperCase(), provider, providers: [provider], agents: ["Tool"], priced: true, reported_cost: false, sessions: 1, rates: { input: 1, output: 1, cache_read: 1, cache_write: 1, assumed: true }, times, ...more });
server.by_model = [
  model("quick", "openai", [100, 1000, 900, 1, 100, 1900], { tokens: 100 }), model("slow", "openai", [50, 1000, 3000, 1, 50, 4000], { tokens: 400 }),
  model("whole", "google", [0, 0, 0, 0, 900, 1000], { tokens: 200 }), model("lacking", "xai", [0, 0, 0, 0, 0, 0], { tokens: 50, cost: 0, unpriced: 50, priced: false, rates: null }),
];
const rows = () => [...view.html.matchAll(/data-act="model" data-val="(\\w+)".*?<b>([^<]*)(?:<small>.*?)?<\\/b>(?:<span class="sr">[^<]*<\\/span>)?<\\/span><i class="meter( none)?".*?--left:([\\d.]+)%/gs)].map((x) => [x[1], x[3] ? null : Number(x[4])]);
const groups = () => [...view.html.matchAll(/data-key="c:(\\w+)"/g)].map((x) => x[1]);
const named = (id) => { tap("grouped", id); };
await open("#view=models&range=24h");
named("");
assert.deepEqual(rows(), [["slow", 100], ["whole", 50], ["quick", 25], ["lacking", 12.5]]);
tap("by", "speed"); // the waiting is in one of them, so it comes after the others, also where its number is larger
assert.deepEqual(rows(), [["quick", 11.11], ["slow", 5.56], ["whole", 100], ["lacking", null]]);
assert.match(view.html, /fastest first.*Grey speeds include the wait/s);
tap("by", "first"); // the shortest wait is the best, and has the shortest bar
assert.deepEqual(rows().slice(0, 2), [["quick", 30], ["slow", 100]]);
assert.match(view.html, /fastest first/);
tap("flip");
assert.deepEqual([rows()[0][0], /slowest first/.test(view.html)], ["slow", true]);
tap("by", "cost"); // another figure starts with its best again
assert.deepEqual([rows().at(-1), /largest first.*Set price:.*data-val="lacking"/s.test(view.html)], [["lacking", null], true]);
named("1");
assert.deepEqual(groups().slice(-1), ["xai"]);
assert.match(view.html, /data-act="company" data-val="openai"/);
assert.doesNotMatch(view.html, /data-act="company" data-val="google"/); // a company of one model says nothing that its model does not

// On a page of its own, and back again.
tap("by", "tokens");
tap("company", "openai");
assert.deepEqual([query().view, query().pick, rows().map((x) => x[0]), title()], ["company", "c:openai", ["slow", "quick"], "openai"]);
tap("model", "quick");
assert.deepEqual([query().view, query().pick, title()], ["model", "m:quick", "QUICK"]);
assert.match(view.html, /<dt>API value<\\/dt><dd>\\$1\\.00 · estimated<\\/dd>/);
assert.match(view.html, /data-form="price" data-model="quick".*data-act="modelNames" data-val="quick".*data-act="modelCalls" data-val="quick"/s);
assert.doesNotMatch(view.html, /<dt>Tokens/); // it is the large number
assert.match(place("back").html, /data-val="company".*openai/s);
tap("by", "speed");
assert.doesNotMatch(view.html, /includes the waiting time/);
let backs = 0;
history.back = () => backs++;
tap("back", "company");
assert.equal(backs, 1); // the browser knows where it was
tap("model", "gone");
assert.deepEqual([title(), /No usage/.test(view.html)], ["gone", true]);
history.state = null;
location.hash = "#view=cache&pick=m:whole"; // as the address was before
fire("popstate", {});
await wait();
assert.match(view.html, /data-act="by" data-val="hit"/); // it was looked at for its cache
assert.deepEqual([title(), /data-val="cache"/.test(place("back").html)], ["WHOLE", true]);
const bad = '"><img src=x>';
location.hash = "#" + new URLSearchParams({ view: "model", pick: "m:" + bad, of: bad }); // an address can come from anywhere
fire("popstate", {});
await wait();
assert.deepEqual([title().replace(/&#(\\d+);/g, (_, n) => String.fromCharCode(n)), [view, place("title"), place("back"), place("chips")].some((x) => x.html.includes("<img"))], [bad, false]);
done();
"""


# What was typed for one model is not there for another one. With the page's own patch(), and as much of a document as that needs.
DRAFTS = r"""
import assert from "node:assert/strict";
class Node { static ELEMENT_NODE = 1; }
const VOID = ["input", "br", "img", "line"];
class El extends Node {
  constructor(name, text) { super(); Object.assign(this, { nodeName: name, nodeType: name === "#text" ? 3 : 1, nodeValue: text, map: new Map(), childNodes: [], parent: null }); }
  get dataset() { return Object.fromEntries([...this.map].filter(([k]) => k.startsWith("data-")).map(([k, v]) => [k.slice(5), v])); }
  get attributes() { return [...this.map].map(([name, value]) => ({ name, value })); }
  hasAttribute(name) { return this.map.has(name); } getAttribute(name) { return this.map.get(name) ?? null; }
  setAttribute(name, value) { this.map.set(name, value); } removeAttribute(name) { this.map.delete(name); }
  get value() { return this.typed ?? this.getAttribute("value") ?? ""; } set value(x) { this.typed = x; }
  get defaultValue() { return this.getAttribute("value") ?? ""; }
  append(x) { x.remove(); x.parent = this; this.childNodes.push(x); }
  remove() { if (this.parent) this.parent.childNodes.splice(this.parent.childNodes.indexOf(this), 1); this.parent = null; }
  replaceWith(x) { const { parent } = this, at = parent.childNodes.indexOf(this); x.remove(); parent.childNodes[at] = x; x.parent = parent; this.parent = null; }
  matches(name) { return this.nodeName === name; } contains() { return false; }
  all(name) { return this.childNodes.flatMap((x) => [...(x.nodeName === name ? [x] : []), ...x.all(name)]); }
}
function parse(html) {
  const root = new El("root"), open = [root];
  for (const [, end, name, attrs, text] of html.matchAll(/<(\/?)([\w]+)((?:\s+[\w-]+(?:="[^"]*")?)*)\s*\/?>|([^<]+)/g)) {
    if (text !== undefined) { open.at(-1).append(new El("#text", text)); continue; }
    if (end) { open.pop(); continue; }
    const el = new El(name);
    for (const [, key, value = ""] of attrs.matchAll(/([\w-]+)(?:="([^"]*)")?/g)) el.setAttribute(key, value);
    open.at(-1).append(el);
    if (!VOID.includes(name)) open.push(el);
  }
  assert.equal(open.length, 1);
  return root;
}
Object.assign(globalThis, {
  Node, window: globalThis, matchMedia: () => ({ matches: true }), localStorage: { getItem: () => null, setItem() {} },
  document: { activeElement: null, documentElement: { classList: { contains: () => false } }, createElement: () => ({ set innerHTML(html) { this.content = parse(html); } }) },
});
const lib = process.argv[1];
await (await import(lib + "/i18n.js")).setLang("en");
const { patch } = await import(lib + "/dom.js");
const { renderModel } = await import(lib + "/views/model.js");
const model = (id, input) => ({ id, label: id, provider: "openai", providers: ["OpenAI"], agents: ["Tool"], priced: true, sessions: 1, cost: 1, tokens: 10, unpriced: 0, calls: 1, input: 5, cache_read: 5, cache_write: 0, output: 1, times: [0, 0, 0, 0, 0, 0], rates: { input, output: 20, cache_read: 1, cache_write: 1 } });
const host = new El("main");
const show = (id, input = 4) => patch(host, renderModel({
  s: { view: "model", pick: "m:" + id, of: "" }, ui: { open: new Set(), shown: {} }, width: 1000,
  d: { unit: "hour", buckets: [{ key: "2026-01-01 00", by_model: {}, cost_by_model: {}, parts_by_model: {}, times_by_model: {} }], by_model: [model("claude", input), model("gpt", 8)], totals: model("all", 0) },
}));
const field = () => host.all("input")[0], form = () => host.all("form")[0];
show("claude");
assert.deepEqual([form().dataset.model, field().value], ["claude", "4"]);
host.all("details")[0].setAttribute("open", "");
field().value = "98765";
show("claude", 5); // the numbers are new, and what is typed stays
assert.deepEqual([form().dataset.model, field().value, host.all("details")[0].hasAttribute("open")], ["claude", "98765", true]);
show("gpt");
assert.deepEqual([form().dataset.model, field().value, host.all("details")[0].hasAttribute("open")], ["gpt", "8", false]);
show("claude");
assert.equal(field().value, "4");
console.log("true");
"""

# An address can say anything: whatever it says, the page is one that there is, and what is picked on it is what it shows.
ADDRESSES = PAGE + """
const model = (id, more) => sum({ id, label: id.toUpperCase(), provider: "openai", providers: ["OpenAI"], agents: ["Tool"], priced: true, reported_cost: false, sessions: 1, rates: null, ...more });
server.by_model = [model("mostly", { input: 1, cache_read: 99, tokens: 100 }), model("much", { input: 900, cache_read: 100, tokens: 1000 })];
const first = () => view.html.match(/class="row rank"[^>]*data-val="(\\w+)".*?<b>([^<]*)<\\/b><\\/span><i class="meter/s)?.slice(1) ?? view.html.match(/class="row rank"[^>]*data-val="(\\w+)"/)?.slice(1);
const lit = () => view.html.match(/aria-checked="true"[^>]*data-act="by" data-val="(\\w+)"/)?.[1];
const offered = () => [...view.html.matchAll(/data-act="by" data-val="(\\w+)"/g)].map((x) => x[1]);
const visit = async (hash) => { history.state = null; location.hash = hash; fire("popstate", {}); await wait(); };
await open("#view=models&range=7d&of=cache");
assert.deepEqual([offered(), lit(), first()[0]], [["tokens", "cost", "speed", "first"], "tokens", "much"]); // `of` is only for the page of one of them
tap("by", "cost");
assert.deepEqual([lit(), /API value/.test(view.html.match(/class="row rank".*?<\\/li>/s)[0])], ["cost", true]);
tap("by", "tokens");
for (const page of ["machines", "tools", "sessions"]) {
  await visit(`#view=${page}&range=7d&of=cache&pick=m:much`);
  assert.ok(!offered().includes("hit"), page);
}
// Where it does belong, all of it is about the cache.
await visit("#view=company&pick=c:openai&of=cache&range=7d");
assert.deepEqual([offered(), lit(), first()[0]], [["hit", "read", "write", "fresh"], "hit", "mostly"]);
tap("by", "read");
assert.deepEqual([lit(), first()[0]], ["read", "much"]);
assert.match(view.html, /<dt>Cache hits/);
assert.match(place("back").html, /data-act="back" data-val="cache"/); // as from one of its models
tap("by", "hit");
await visit("#view=model&pick=m:much&of=cache&range=7d");
assert.match(place("back").html, /data-val="cache"/);
await visit("#view=company&pick=c:openai&range=7d");
assert.match(place("back").html, /data-val="models"/);

// What the state is then is what goes into the next address.
const becomes = async (hash) => { await visit(hash); tap("range", query().range === "30d" ? "7d" : "30d"); await wait(); const { range, ...rest } = query(); return rest; };
for (const [hash, state] of [
  ["#view=constructor", {}], ["#view=__proto__", {}], ["#view=nowhere&pick=m:much", { view: "model", pick: "m:much" }],
  ["#view=model", { view: "models" }], ["#view=model&pick=m:", { view: "models" }], ["#view=model&pick=c:openai", { view: "company", pick: "c:openai" }], ["#view=company&pick=m:much&of=cache", { view: "model", pick: "m:much", of: "cache" }],
  ["#view=company&pick=nothing&of=cache", { view: "models" }], ["#view=limits&pick=m:much&of=cache", { view: "limits" }],
  ["#view=sessions&tab=nowhere&sort=duration", { view: "sessions" }], ["#view=sessions&tab=projects&sort=last&q=x", { view: "sessions", tab: "projects", sort: "last", q: "x" }],
  ["#view=calls&sort=last", { view: "calls" }], ["#view=calls&sort=duration&q=x", { view: "calls", sort: "duration", q: "x" }], ["#view=models&sort=cost&q=x", { view: "models" }],
]) assert.deepEqual(await becomes(hash), state, hash);
await visit("#view=models&range=custom&from=2026-12-20&to=2026-12-10"); // the wrong way round
tap("by", "cost"); tap("device", "laptop"); // anything that writes the address
assert.deepEqual([query().from, query().to], ["2026-12-10", "2026-12-20"]);
await visit("#range=custom&from=2026-02-31&to=2026-03-02"); // no such day
tap("device", "laptop");
assert.deepEqual([query().from, query().range === "custom"], [undefined, false]);
done();
"""

# A speed that has the waiting in it says so wherever it stands, to the eye and to the ear. What only lacks a price does not.
WAITING = PAGE + """
const model = (id, times, more) => sum({ id, label: id.toUpperCase(), provider: id, providers: [id], agents: ["Tool"], priced: true, reported_cost: false, sessions: 1, rates: null, times, ...more });
const whole = [0, 0, 0, 0, 900, 1000], exact = [100, 1000, 900, 1, 100, 1900];
const machine = (id, times) => sum({ id, label: id, state: "ok", times });
server.by_model = [model("whole", whole), model("exact", exact), model("unknown", whole, { cost: 0, unpriced: 100, priced: false })];
Object.assign(server, { by_device: [machine("one", whole), machine("two", exact)], by_agent: [sum({ id: "Tool", label: "Tool", source: "tool", models: [], times: whole })] });
const seen = () => view.html.replace(/<span class="sr">.*?<\\/span>/gs, ""), heard = () => (view.html.match(/<span class="sr">[^<]*includes the waiting time/g) || []).length;
const said = () => /includes the waiting time|include the wait/.test(seen());
await open("#view=model&pick=m:whole&range=24h"); // its tokens are the large number, and the speed is one of the facts
assert.match(view.html, /<dt>Speed<\\/dt><dd class="waits">900/);
assert.deepEqual([said(), heard()], [true, 1]);
tap("by", "speed");
assert.deepEqual([said(), (seen().match(/includes the waiting time/g) || []).length], [true, 1]); // once is enough
tap("by", "first");
assert.deepEqual([said(), (seen().match(/includes the waiting time/g) || []).length, heard()], [true, 1, 1]);
tap("by", "tokens");
tap("model", "exact");
assert.deepEqual([said(), heard()], [false, 0]);

// In the lists: each such row says it by itself.
tap("view", "models");
tap("by", "speed");
assert.deepEqual([said(), heard()], [true, 2]);
tap("by", "cost"); // UNKNOWN has no price that could be set, which is grey as well
assert.match(view.html, /class="num quiet"/);
assert.deepEqual([said(), heard()], [false, 0]);

// The tables of the first page. That such a speed is listed separately is only true where the speed is the order.
const { prefs } = await import(process.argv[1] + "/prefs.js");
Object.assign(prefs, { partsOn: ["models", "machines", "tools"], figuresOn: ["tokens", "speed"] });
const notes = () => Object.fromEntries([...view.html.matchAll(/<section class="card[^>]*data-key="(models|machines|tools|companies)".*?<\/section>/gs)].map(([card, id]) => [id, /ranked separately/.test(card) ? "ranked" : /Grey speeds include/.test(card) ? "grey" : ""]));
tap("view", "overview");
tap("range", "30d");
await wait(60);
assert.deepEqual(notes(), { models: "grey", machines: "grey", tools: "grey" });
tap("sort", "speed");
assert.deepEqual(notes(), { models: "ranked", machines: "grey", tools: "grey" });
prefs.partsOn = [];
tap("by", "speed"); // now it is the companies' order
assert.deepEqual(notes(), { companies: "ranked" });
tap("range", "24h");
await wait(60);
for (const id of ["models", "machines", "tools"]) {
  tap("view", id);
  tap("by", "speed");
  assert.match(view.html, /ranked separately/, id);
}
prefs.figuresOn = ["tokens", "cost"];
tap("view", "overview");
tap("by", "tokens");

// From the page of the cache nothing of a model is left out.
tap("view", "cache");
tap("model", "exact");
assert.equal(query().of, "cache");
assert.match(view.html, /<dt>Speed<\\/dt><dd>100.*<dt>First token<\\/dt><dd>0\\.9/s);
tap("model", "whole");
assert.deepEqual([said(), heard()], [true, 1]);

// The single calls, of which the page shows the speed where it has room.
place("view").clientWidth = 1200;
Object.assign(call, { model: "whole", tps: 900 });
tap("view", "calls");
await wait(60);
assert.deepEqual([said(), heard()], [true, 1]);
tap("call", "c");
assert.match(sheet.html, /includes the waiting time/);
tap("close");
Object.assign(call, { model: "exact", decode_tps: 100 });
tap("range", "7d");
await wait(60);
assert.deepEqual([said(), heard()], [false, 0]);
done();
"""

# However fast somebody goes from one thing to the next, and whatever comes late or not at all: what stands there is what was asked for last.
LATE = PAGE + """
const at = (n) => { server.input = n; }; // the price then, so that every answer can be told from the others
const amount = () => [...view.html.matchAll(/\\$(\\d+)\\.00/g)].map((x) => Number(x[1]))[0];
const busy = () => view["aria-busy"];
at(1);
await open("#view=models&range=24h");
tap("by", "cost");
await wait(100);
server.offline = true; // the others are not made ready: they are asked for here
for (const deaf of [false, true]) {
  // One stretch of time after the other: the first answer comes last.
  server.offline = false;
  tap("device", deaf ? "one" : "two"); // nothing known of it yet
  await wait(60);
  at(2);
  const slow = hold(range("all"), deaf);
  tap("range", "all");
  await slow.seen;
  at(3);
  tap("range", "today");
  await wait(60);
  assert.deepEqual([amount(), busy()], [3, false]);
  slow.release();
  await wait(60);
  assert.deepEqual([amount(), busy()], [3, false], `late, ${deaf}`);

  // The same question twice.
  at(4);
  const old = hold(range("today"), deaf);
  tap("retry");
  await old.seen;
  at(5);
  tap("retry");
  await wait(60);
  assert.deepEqual([amount(), busy()], [5, false]);
  old.release();
  await wait(60);
  assert.deepEqual([amount(), busy()], [5, false], `again, ${deaf}`);

  // Nobody answers, and an answer from before that is still on its way. Then the line is back.
  at(6);
  const lost = hold(range("today"), deaf);
  tap("retry");
  await lost.seen;
  server.offline = true;
  tap("range", "all"); // not kept from before: it was called off
  await wait(60);
  assert.match(place("banner").html, /Cannot reach the server/);
  assert.equal(amount(), undefined, "numbers of another stretch of time under the name of this one");
  lost.release();
  await wait(60);
  assert.equal(amount(), undefined);
  at(7);
  server.offline = false;
  fire("online", {});
  await wait(60);
  assert.deepEqual([amount(), busy(), /Cannot/.test(place("banner").html)], [7, false, false]);

  // Another figure, a model and another one while it is on its way.
  at(8);
  const last = hold(range("30d"), deaf);
  tap("range", "30d");
  await last.seen;
  tap("by", "tokens");
  tap("model", "gone");
  history.state = null;
  tap("back", "models");
  tap("model", "priced");
  tap("by", "cost");
  assert.equal(busy(), true);
  last.release();
  await wait(60);
  assert.deepEqual([title(), amount(), busy()], ["Priced", 8, false]);
  history.state = null;
  tap("back", "models");
  tap("range", "24h");
  await wait(60);
}
// The calls, sorted one way and then the other.
tap("view", "calls");
await wait(60);
call.model_label = "Older";
const older = hold((url) => url.searchParams.get("sort") === "cost", true);
change("sort", "cost");
await older.seen;
call.model_label = "Newer";
change("sort", "duration");
await wait(60);
older.release();
await wait(60);
assert.deepEqual([/Newer/.test(view.html), /Older/.test(view.html), busy()], [true, false, false]);
done();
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

    def test_the_time_zone_picked_last_is_kept(self):
        self.assertTrue(self.node(ZONES))

    def test_the_interval_picked_last_is_kept(self):
        self.assertTrue(self.node(EVERY_PICKED))

    def test_an_interval_of_ones_own(self):
        self.assertTrue(self.node(EVERY_OWN))

    def test_an_open_page_hears_what_was_picked_elsewhere(self):
        self.assertTrue(self.node(EVERY_ELSEWHERE))

    def test_the_page_asks_as_often_as_was_picked(self):
        for server in ("new", "old"):
            with self.subTest(server):
                self.assertTrue(self.node(EVERY_CLOCK, server))

    def test_no_amount_from_before_a_change_comes_back(self):
        for what in ("price", "zone"):
            with self.subTest(what):
                self.assertTrue(self.node(PRICES, what))

    def test_a_search_finds_what_is_there_or_says_what_it_left_out(self):
        self.assertTrue(self.node(SEARCHES))

    def test_a_list_that_was_cut_off_is_searched_and_sorted_by_the_server(self):
        self.assertTrue(self.node(FINDS))

    def test_what_is_typed_stays_through_whatever_is_picked(self):
        self.assertTrue(self.node(FINDS_TYPED))

    def test_a_list_that_is_cut_off_while_it_is_searched_is_asked_for(self):
        self.assertTrue(self.node(FINDS_WHEN_CUT))

    def test_words_in_the_address_are_asked_for_at_once(self):
        self.assertTrue(self.node(FINDS_AT_ONCE))

    def test_one_figure_at_a_time(self):
        self.assertTrue(self.node(COMPARED))

    def test_what_was_typed_for_one_model_is_not_there_for_another(self):
        self.assertTrue(self.node(DRAFTS))

    def test_an_address_can_say_anything(self):
        self.assertTrue(self.node(ADDRESSES))

    def test_a_speed_with_the_waiting_in_it_says_so(self):
        self.assertTrue(self.node(WAITING))

    def test_what_comes_late_is_not_shown_for_what_was_asked_last(self):
        self.assertTrue(self.node(LATE))

    def test_amounts_say_what_they_rest_on(self):
        self.assertTrue(self.node(AMOUNTS))

    def test_a_total_of_several_calls_is_not_called_a_session(self):
        """The same words stand by the calls of one turn put together and by the total of one run, which is no session."""
        session = {"en": "ession", "zh": "会话", "zh-Hant": "工作階段", "ja": "セッション", "ko": "세션", "de": "itzung", "es": "esión", "fr": "ession", "pt-BR": "essão", "ru": "еанс"}
        word = {lang: re.search(r'"kind\.session": "(.*)",', (WEB / "lang" / (lang + ".js")).read_text())[1] for lang in session}
        for lang, part in session.items():
            self.assertNotIn(part, word[lang], lang)
        self.assertIn("「%s」" % word["zh"], (ROOT / "docs/counting.zh-CN.md").read_text())
        self.assertIn(word["en"].lower(), (ROOT / "docs/counting.md").read_text())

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
        say = own_name(self.addCleanup)
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "main.swift").write_text(ALIKE_APP)
            made = subprocess.run(["xcrun", "swiftc", "-swift-version", "6", folder + "/main.swift", ROOT / "shared/Snapshot.swift", ROOT / "shared/Numbers.swift", "-o", folder + "/" + say], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            app = json.loads(subprocess.run([folder + "/" + say, asked, "-AppleLanguages", "(nl)"], capture_output=True, text=True, check=True).stdout)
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
