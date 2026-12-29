"""What the apps make of the server's answers: their own Swift files, compiled into a small program."""

import json
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import closing
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tally.db import init_db, insert_events, make_event, open_db, upsert_sessions
from tally.http_server import make_server
from tests.own_prefs import own_name

ROOT = Path(__file__).resolve().parents[1]
SUM = {"cost": 1.5, "tokens": 10, "unpriced": 0, "calls": 1, "input": 4, "cache_read": 3, "cache_write": 2, "output": 1, "times": [1, 2, 3, 4, 5, 6]}
MODEL = {**SUM, "id": "a", "label": "A", "provider": "openai", "providers": ["OpenAI"], "agents": [], "priced": True, "reported_cost": False, "sessions": 1}
CALL = {**SUM, "id": "1", "time": 1, "source": "s", "agent": "x", "device": "", "provider": "openai", "session_id": "", "session": "", "project": "", "project_raw": "",
        "model": "a", "model_label": "A", "exact": "a", "effort": "", "kind": "turn", "hit_rate": 0, "priced": True, "tps": 10}
BAD = {**CALL, "model_label": None}
PLAN = {"provider": "openai", "name": "Codex", "plan": "", "at": 1, "windows": [{"scope": "", "minutes": 60, "used": 1}, None]}
CALLS = [BAD, CALL, {**CALL, "id": "2", "model": "c"}, {**CALL, "id": "3", "decode_tps": 20}, {**CALL, "id": "4", "model": "new"}]
ANSWERS = {
    "overview": {"generated_at": 1, "unit": "hour", "totals": {**SUM, "times": [1, 2], "cost_parts": {"input": 1.5}}, "limits": [PLAN, None],
                 "by_agent": [], "by_model": [MODEL, {**MODEL, "label": None}, None, {**MODEL, "id": "b", "cost": None}, {**MODEL, "id": "c", "times": [0, 0, 0, 0, 5, 6]}],
                 "buckets": [{"key": "2026-12-28 01", "by_model": {"a": 10}, "cost_by_model": {"a": 1.5}, "parts_by_model": {"a": [1, 4, 3, 2, 1, 0]}, "times_by_model": {"a": [1]}}]},
    # The server sent as many as were asked for, and one of them cannot be read.
    "calls": [{"total": 60, "limit": 50, "totals": SUM, "rows": CALLS}, {"total": 900, "limit": 500, "totals": SUM, "rows": [BAD, CALL]}, {"total": 2, "limit": 50, "totals": SUM, "rows": [BAD, CALL]}],
    "glance": {"generated_at": 1, "midnight": 2, "limits": [PLAN, None], "days": [{"key": "2026-12-28", "cost": {}, "tokens": {}}, None]},
}
NONE = {**SUM, "id": "unknown", "label": "unknown", "provider": "unknown", "providers": ["unknown"], "agents": [], "priced": False, "reported_cost": False, "sessions": 1, "cost": 0, "unpriced": 10}
NAME = {**SUM, "model": "unknown", "id": "unknown", "label": "unknown", "provider": "unknown", "company": "unknown", "asked": [], "agents": [], "efforts": [], "kind": "", "first": 1, "last": 2}
NAMELESS = [
    {"generated_at": 1, "unit": "hour", "totals": SUM, "by_agent": [], "buckets": [], "by_model": [NONE, {**MODEL, "priced": False, "unpriced": 10}],
     "by_session": [{**SUM, "id": "s", "source": "s", "agent": "x", "label": "", "project": "", "project_raw": "", "models": ["unknown"], "devices": []}]},
    {"total": 1, "limit": 50, "totals": SUM, "rows": [{**CALL, "model": "unknown", "model_label": "unknown", "exact": "unknown"}]},
    {"generated_at": 1, "names": [NAME], "seen": [NAME]},
]
# The page of the sessions: what a server up to 2.9.1 answers, and one that searches. Both were cut off.
ROW = lambda label, agent, project, raw, path, model, tokens, cost, last: {**SUM, "id": label or "-", "source": "s", "agent": agent, "label": label, "project": project,
    "project_raw": raw, "project_path": path, "models": [model], "devices": [], "tokens": tokens, "cost": cost, "last": last}
SESSIONS = [ROW("Alpha", "Codex", "shop", "/home/x/shop", "~/Developer/shop", "GPT", 30, 1, 3), ROW("Café", "Codex", "garden", "/home/x/garden", "~/Developer/garden", "GPT", 20, 3, 1),
            ROW("", "Claude Code", "?", "-", "", "unknown", 10, 2, 2)]
PROJECTS = [{**SUM, "id": "/home/x/shop", "label": "shop", "project_path": "~/Developer/shop", "agents": [], "tokens": 30, "cost": 1, "last": 1},
            {**SUM, "id": "-", "label": "?", "project_path": "", "agents": [], "tokens": 20, "cost": 3, "last": 3}]
LISTED = {"generated_at": 1, "unit": "hour", "totals": {**SUM, "cost_parts_estimated": True}, "sessions_truncated": True, "by_session": SESSIONS, "by_project": PROJECTS}
FOUND = {**LISTED, "totals": SUM, "sessions_matched": 1200, "sessions_returned": 3}
# One table of words for the app and the server. Titles of conversations, and two folders with names of their own.
TITLES = ["ＡＰＰ 全角", "がぎ", "かき", "Café Noël", "Straße", "İSTANBUL", "ΟΔΟΣ", "ﬁle", "ｶﾞｲﾄﾞ", "한글", "Ёлка й", "𠮷野家", "👩‍💻 pair", "①②", "plain"]
FOLDERS = {"ＡＰＰ 全角": "/home/u/Developer/Ｓｈｏｐ", "plain": "/home/u/Developer/がらくた"}
WORDS = ["a", "app", "\u3000app\u3000", "か", "が", "き", "cafe", "café", "noel", "é", "strasse", "straße", "istanbul", "οδοσ", "οδος", "fi", "ガイド", "カ", "하", "한",
         "елка", "и", "𠮷", "吉", "👩", "12", "shop", "ｓｈｏｐ", "がら", "全角 shop", "project.none", "model.unnamed", "nowhere"]
MUST = [("a", "ＡＰＰ 全角"), ("app", "ＡＰＰ 全角"), ("か", "がぎ"), ("が", "がぎ"), ("cafe", "Café Noël"), ("strasse", "Straße"), ("istanbul", "İSTANBUL"), ("οδοσ", "ΟΔΟΣ"),
        ("fi", "ﬁle"), ("ガイド", "ｶﾞｲﾄﾞ"), ("하", "한글"), ("елка", "Ёлка й"), ("и", "Ёлка й"), ("𠮷", "𠮷野家"), ("👩", "👩‍💻 pair"), ("12", "①②"), ("model.unnamed", "plain")]
NEVER = [("吉", "𠮷野家"), ("が", "かき"), ("nowhere", "plain")]


def listing(folder, count):
    """A hub's list of `count` conversations: those of the table, which used the most, and others that no word is meant for."""
    now, path = int(time.time() * 1000), f"{folder}/{count}.db"
    init_db(db_path=path)
    events, sessions = [], []
    for n in range(count):
        title = TITLES[n] if n < len(TITLES) else f"·{n}"
        model = "unknown" if title == "plain" else "gpt-6.2-sol"
        events.append(make_event(f"e{n}", "codex", f"s{n:04d}", "Codex", "openai", model, "turn", now - 3_600_000, 100_000 - n, 0, 0, 0))
        sessions.append(("codex", f"s{n:04d}", title, FOLDERS.get(title, "")))
    with closing(open_db(db_path=path)) as conn:
        insert_events(conn, events)
        upsert_sessions(conn, sessions)
        conn.commit()
    return make_server(port=0, db_path=path, allow_ingest=False)


# Compiled like the widgets, which have only shared/.
WIDGET = """
import Foundation

let read = try? JSONDecoder().decode(Snapshot.self, from: Data(CommandLine.arguments[1].utf8))
print(read.map { "\\($0.limits?.count ?? -1) \\($0.limits?.first?.windows.count ?? -1) \\($0.days.count)" } ?? "none")
"""
APP = """
import Foundation

let asked = CommandLine.arguments, decoder = JSONDecoder()
func read<T: Decodable>(_ type: T.Type, _ text: String) -> T? { try? decoder.decode(type, from: Data(text.utf8)) }
let overview = read(Overview.self, asked[1]), calls = read([Calls].self, asked[2])!, glance = read(Snapshot.self, asked[3])
let speed = overview.map { Figure.speed.of($0.totals) == nil && Figure.speed.of($0.buckets[0].sum(["a"])) == nil }
Clock.set("Australia/Brisbane", nil)
let day = Clock.start("2026-12-28").map { Clock.split($0.timeIntervalSince1970 * 1000) }
let split = { (ms: Double) in [Clock.split(ms).day, Clock.split(ms).time] }
let server = { (zone: String?, offset: String) in Clock.set("system", Config(timezone: "system", offset: offset, zone: zone, zones: [], all_zones: [], demo: nil).clock) }
server("", "+09:00") // it does not know its zone
let fixed = split(0)
server("Australia/Sydney", "+11:00") // the offset is only today's
let seasons = [split(1_782_864_000_000), split(1_798_416_000_000)]
Clock.set("Australia/Brisbane", nil)
let units = ["zh-Hans", "zh-Hant", "ja", "ko", "en"].map { let x = Numbers(language: $0).count(123_400_000); return [x.text, x.unit] }
let paid = Sum(cost: 2, calls: 1), mixed = overview.map { var x = $0.by_model[0]; x.sum.unpriced = 1; return [$0.by_model[0].lacksPrice, x.lacksPrice] }
let quick = [[100, 1000, 4000, 1, 100, 5000], [0, 0, 0, 0, 100, 5000], [10, 1000, 1, 1, 10, 1001], [0, 0, 0, 0, 900, 1000], [0, 0, 0, 0, 0, 0]].map { Sum(tokens: 1, times: $0) }
// Grey is not always for the same reason: a speed with the waiting in it, or an amount that nobody can put a price to.
let blind = Sum(cost: 1, tokens: 10, calls: 1, times: [0, 0, 0, 0, 900, 1000]), exact = Sum(cost: 1, tokens: 10, calls: 1, times: [100, 1000, 900, 1, 100, 1900])
let unnamed = Sum(cost: 0, tokens: 10, unpriced: 10, nameless: 10, calls: 1, times: [0, 0, 0, 0, 900, 1000]), unset = Sum(cost: 0, tokens: 10, unpriced: 10, calls: 1)
let marks: [String] = [(Figure.speed, blind), (.speed, exact), (.speed, unset), (.cost, blind), (.cost, unnamed), (.cost, unset), (.tokens, unnamed), (.speed, unnamed)].map { "\($0.0.mark($0.1)) \($0.0.said($0.1))" }
let rests: [[String]] = ["models", "cache"].map { Figure.others($0, but: $0 == "cache" ? .hit : .tokens).map(\.rawValue) }
let ranks = [false, true].map { flipped in quick.sorted { Figure.speed.before($0, $1, flipped: flipped) }.map { Figure.speed.of($0) ?? -1 } }
let url = Query(path: "api/calls", items: ["q": "C++ & 100%", "device": ""]).url(URL(string: "https://tally.example/")!)
let page = URL(string: asked[4])!
let away = await Store.ask(page)

// Two requests for the same, and the first is answered last.
let desk = Desk()
desk.page = page
var taken: [[String]] = []
func race(_ device: String, ahead: Bool = false) async -> [Any] {
    desk.device = device
    var query = desk.overview()
    if ahead { query.items["range"] = "today" }
    let older = Task { () -> any Sendable in if ahead { return await desk.loadAhead() } else { return await desk.load(query, as: Overview.self) } }
    try? await Task.sleep(for: .milliseconds(200))
    let newer: any Sendable = await desk.load(query, as: Overview.self)
    let first = await older.value
    if !ahead { taken.append([first as? Bool, newer as? Bool].map { $0.map { $0 ? "taken" : "not" } ?? "unsaid" }) }
    let kept: Overview? = desk.kept(query)
    return [kept?.generated_at ?? 0, desk.failure(query) != nil]
}
let races: [Any] = [await race("answer"), await race("failure"), await race("after"), await race("ahead", ahead: true)]

// A page and what is asked for ahead of time start together. Everything was forgotten, but the settings stay in sight.
desk.device = "once"
desk.forget()
let isKept = desk.config != nil
async let first: Void = desk.need(desk.overview(), as: Overview.self)
async let ahead: Void = desk.loadAhead()
_ = await (first, ahead)

// The address changes after a question was put, and before it is sent.
let question = desk.calls(Scope(session: "mine"), search: "secret", sort: "time", limit: 50)
let asker = Task { await desk.need(question, as: Calls.self) }
let mover = Task { desk.page = page.appending(path: "other/") }
await asker.value
await mover.value
let back = Task { desk.page = page }
let saver = Task { [turn = desk.turn] in await desk.save("api/prices", ["model": "secret"], turn: turn) }
let isRefused = await saver.value != nil
await back.value

// An answer about another stretch of time was made before the one that is there, and comes after it.
func state() -> [String] { [desk.machines.first?.state ?? "", Clock.zone.identifier, desk.config?.timezone ?? ""] }
func span(_ range: String) -> Query { var query = desk.overview(); query.items["range"] = range; return query }
desk.page = page.appending(path: "mixed/")
let slow = Task { await desk.need(span("today"), as: Overview.self) }
try? await Task.sleep(for: .milliseconds(200))
await desk.need(span("7d"), as: Overview.self)
var states = [state()], orders: [[String]] = []
await slow.value
states.append(state())
let both: [Overview?] = [desk.kept(span("today")), desk.kept(span("7d"))]
// Both answers were made in the same moment; and then the server's clock was put back.
for place in ["same", "back"] {
    desk.page = page.appending(path: place + "/")
    let slow = Task { await desk.need(span("today"), as: Overview.self) }
    if place == "same" { try? await Task.sleep(for: .milliseconds(200)) } else { await slow.value }
    await desk.need(span("7d"), as: Overview.self)
    await slow.value
    orders.append(state())
}
// The settings never say what the answers say; and here they are never answered at all.
for place in ["never", "broken"] {
    desk.page = page.appending(path: place + "/")
    for range in ["today", "24h", "7d", "30d", "today"] { await desk.load(span(range), as: Overview.self) }
    let back = Task { await desk.recheck() } // somebody comes back to the app, and its page asks as well
    await desk.load(span("today"), as: Overview.self)
    await back.value
    await desk.load(span("24h"), as: Overview.self)
}
desk.now = { .now + .seconds(61) } // a minute later once more, and no more often than that
for _ in 1...3 { await desk.load(span("today"), as: Overview.self) }
desk.now = { .now }
// Another zone was picked, and just then the settings do not come: a minute later they do, or as soon as somebody asks for it.
var missed: [[String]] = []
for place in ["later", "retry", "lost"] {
    desk.page = page.appending(path: place + "/")
    for _ in 1...5 { await desk.load(span("today"), as: Overview.self) }
    missed.append(state())
    if place == "retry" { desk.retry(span("today")) } else { desk.now = { .now + .seconds(61) } }
    for _ in 1...3 { await desk.load(span("today"), as: Overview.self) }
    desk.now = { .now }
    missed.append(state())
}
// The settings do not come when somebody comes back to the app: those from before are not taken for the server's any more.
desk.page = page.appending(path: "away/")
await desk.load(span("today"), as: Overview.self)
await desk.recheck()
missed.append(state())
await desk.load(span("today"), as: Overview.self)
missed.append(state())
// Somebody picks another zone on another device. And then the server's own clock is taken to another one.
desk.page = page.appending(path: "zones/")
for range in ["today", "24h", "7d", "30d"] {
    await desk.need(span(range), as: Overview.self)
    states.append(state())
}
await desk.recheck()
states.append(state())
// Something is saved, and before that is said another address is picked: its numbers stay. On the same one all is asked for again.
var receipts: [Bool] = []
for next in ["b/", "a/"] {
    desk.page = page.appending(path: "a/")
    let saving = Task { [turn = desk.turn] in await desk.save("api/config", ["timezone": "UTC"], turn: turn) }
    try? await Task.sleep(for: .milliseconds(150))
    desk.page = page.appending(path: next)
    await desk.need(span("today"), as: Overview.self)
    let turn = desk.turn, isSaved = await saving.value == nil
    let still: Overview? = desk.kept(span("today"))
    receipts += [isSaved, still != nil, desk.turn == turn]
}

// The line breaks while an answer is on its way, and that one comes after it was said that there is none. Then the line is back.
desk.page = page.appending(path: "cut/")
var broken: [[Int]] = []
let line = { let there: Overview? = desk.kept(span("today")); broken.append([Int(there?.generated_at ?? 0), desk.failure(span("today")) == nil ? 0 : 1]) }
await desk.load(span("today"), as: Overview.self)
line()
let onItsWayThen = Task { await desk.load(span("today"), as: Overview.self) }
try? await Task.sleep(for: .milliseconds(150))
await desk.load(span("7d"), as: Overview.self) // cuts it
await desk.load(span("today"), as: Overview.self)
line()
await onItsWayThen.value
line()
let isUnknown = (desk.kept(span("30d")) as Overview?) == nil // what is there of today is not passed off for other days
await desk.load(span("24h"), as: Overview.self) // mends it
await desk.load(span("today"), as: Overview.self)
line()

// How often the numbers are to be new. Several are picked one after the other, and the first is slow to be saved.
var every: [String: [Int]] = [:]
let interval = { () -> [Int] in [desk.every ?? 0, desk.config?.refresh?.seconds ?? 0, desk.pause] }
desk.page = page.appending(path: "older/")
await desk.need(span("today"), as: Overview.self)
every["older"] = interval()
desk.page = page.appending(path: "every/")
await desk.need(span("today"), as: Overview.self)
every["before"] = interval()
var turnThen = desk.turn, whys: [String?] = []
let pick = { (seconds: Int) in Task { await desk.refresh(every: seconds) } }
var pickings = [pick(60)]
try? await Task.sleep(for: .milliseconds(100))
pickings += [pick(180), pick(300)]
try? await Task.sleep(for: .milliseconds(50))
every["shown"] = interval() // the last one at once
let early = Task { await desk.recheck() } // asked for before it is saved, and answered after it
for picking in pickings { whys.append(await picking.value) }
await early.value
every["picked"] = interval()
let hasNumbers = desk.turn == turnThen && (desk.kept(span("today")) as Overview?) != nil
whys.append(await desk.refresh(every: 77)) // refused
every["refused"] = interval()
let leaving = Task { await desk.refresh(every: 60) } // and before that is saved another address is picked
try? await Task.sleep(for: .milliseconds(100))
desk.page = page.appending(path: "older/")
await desk.need(span("today"), as: Overview.self)
_ = await leaving.value
every["left"] = interval()
// Picked on another device: the answers say it, and the settings are not asked for again.
desk.page = page.appending(path: "said/")
var heardElsewhere: [[Int]] = []
for range in ["today", "24h", "7d"] { // the last one of a server that says nothing of it: what there is stays
    await desk.load(span(range), as: Overview.self)
    heardElsewhere.append(interval())
}
// One that was asked earlier and comes later says nothing any more.
let overtaken = Task { await desk.load(span("all"), as: Overview.self) }
try? await Task.sleep(for: .milliseconds(200))
await desk.load(span("today"), as: Overview.self)
_ = await overtaken.value
heardElsewhere.append(interval())
// Nor one from before a choice of its own, or one that comes while that is on its way.
let before = Task { await desk.load(span("30d"), as: Overview.self) }
try? await Task.sleep(for: .milliseconds(100))
whys.append(await desk.refresh(every: 300))
_ = await before.value
heardElsewhere.append(interval())
let onItsWay = Task { await desk.refresh(every: 600) }
try? await Task.sleep(for: .milliseconds(100))
await desk.load(span("today"), as: Overview.self)
heardElsewhere.append(interval())
whys.append(await onItsWay.value)
heardElsewhere.append(interval())
for (i, one) in heardElsewhere.enumerated() { every["said\(i)"] = one }
let bounds = Config.Refresh(seconds: 600, usual: 600, least: 20, most: 7200, page: 60, bar: 300)
every["typed"] = ["20", "7200", " 90 ", "１２０", "٩٠", "19", "7201", "", " ", "90.5", "9e1", "-90", "+90", "soon", "99999999999999999999"].map { bounds.read($0) ?? 0 }

func prices(_ texts: [String]) -> [[Double]] { ["en", "de"].map { language in texts.map { Numbers(language: language).price($0) ?? -1 } } }
let english = Numbers(language: "en")
var bar = overview! // one company with a price, and one without
bar.by_model[1].who.provider = "google"
bar.by_model[1].who.providers = ["Google"]
(bar.buckets[0].by_model["c"], bar.buckets[0].cost_by_model["c"], bar.buckets[0].parts_by_model["c"]) = (5, 0, [1, 5, 0, 0, 0, 1])

// What the first page showed before 2.5, and what is kept since.
let domain = CommandLine.arguments[0] + "-defaults", store = UserDefaults(suiteName: domain)! // a path: in the test's own folder
var old = Shown()
old.grouped = false
for i in old.parts.indices { old.parts[i].on = true }
for i in old.figures.indices { old.figures[i].on = true }
let on = { (shown: Shown) in [shown.figures, shown.parts, shown.details].map { $0.filter(\\.on).map(\\.id) } + [[shown.by["overview"]!, shown.grouped ? "grouped" : "flat"]] }
var firsts = [on(Desk.read(store))]
for key in ["shown", "shown.2"] {
    store.set(try JSONEncoder().encode(old), forKey: key)
    firsts.append(on(Desk.read(store)))
}
store.removePersistentDomain(forName: domain)

// Calls that name no model: words for them, and no price to set.
let none = read(Overview.self, asked[5])!, call = read(Calls.self, asked[6])!.rows[0], names = read(Names.self, asked[7])!
let nameless: [String] = [none.by_model[0].id, none.by_model[0].label, none.by_model[0].who.company, none.by_session[0].models[0].wrappedValue, call.model, call.model_label, call.exact, names.names[0].id, names.seen[0].id,
    "\\(none.by_model.map(\\.lacksPrice)) \\(none.by_model.map(\\.wantsPrice))", "\\(none.by_model.map { $0.sum.nameless })", ModelName.asked(ModelName.shown("unknown")), ModelName.asked("gpt")]

// Bars stand where they are in time, so that those of 7 days go to their places among those of 30.
func places(_ unit: String, _ keys: [String]) -> [Int] {
    var data = overview!
    (data.unit, data.buckets) = (unit, keys.map { Overview.Bucket(key: $0, by_model: [:], cost_by_model: [:], parts_by_model: [:], times_by_model: [:]) })
    let plot = Plot(data, .tokens, of: data.by_model)
    return [plot.places.lowerBound, plot.places.upperBound]
}
let december = (1...31).map { String(format: "2026-12-%02d", $0) }
let run = { (from: String, n: Int) in (0..<n).map { i in Clock.split(Clock.start(from)!.timeIntervalSince1970 * 1000 + Double(i) * 86_400_000).day } }

// What is behind the pages, as it is kept, and what the menu bar shows.
var own = Look()
(own.ground, own.shade, own.theme) = (.plain, .dark, Theme(id: "#ffee00"))
let looks = [Look(own.kept), Look(nil), Look("{}"), Look(#"{"ground":"new"}"#)].map { "\\($0.ground) \\($0.shade) \\($0.theme.id)" }
let accents = (Theme.picks + ["#ffee00", "#000000", "#ffffff", "#0000ff"].map { Theme(id: $0) }).map { theme in theme.accents.map { [Theme.contrast($0.light, 0xFFFFFF), Theme.contrast($0.dark, 0x2C2C2E)] } ?? [] }
let bars = [(nil, nil), (nil, "tokens"), (nil, "none"), ("cost", "tokens"), ("icon,cost,limit", nil), ("", nil), ("later", nil)].map { Preferences.read(bar: $0.0, figure: $0.1).map(\\.rawValue).joined(separator: " ") }

// The page of the sessions. Of a list that was cut off the server is asked; a whole one is searched and sorted here.
var asks: [[String: String]] = []
let inWords = { (query: Query) in query.items.filter { ["q", "sort", "unnamed", "noproject", "loose"].contains($0.key) } }
for place in ["big", "small"] {
    desk.page = page.appending(path: place + "/")
    asks.append(inWords(desk.sessions(search: " Foo ", sort: "tokens"))) // nothing is known of the list yet
    await desk.need(desk.overview(lists: true), as: Overview.self)
    asks.append(inWords(desk.sessions(search: "", sort: "tokens")))
    asks.append(inWords(desk.sessions(search: "", sort: "cost")))
    asks.append(inWords(desk.sessions(search: " Foo ", sort: "tokens")))
}
// One that is typed past is taken back, and says nothing of itself.
desk.page = page.appending(path: "slow/")
let passed = desk.sessions(search: "one", sort: "tokens"), began = ContinuousClock.now
let waiting = Task { await desk.need(passed, as: Overview.self) }
try? await Task.sleep(for: .milliseconds(300))
waiting.cancel()
await waiting.value
let takenBack = [ContinuousClock.now - began < .milliseconds(1500), desk.failure(passed) == nil, (desk.kept(passed) as Overview?) == nil]

let listed = read(Overview.self, asked[8])!, found = read(Overview.self, asked[9])!
let titles = { (rows: [Of<Overview.Session>]) in rows.map(\.label) }
let rowsHere = [("", "tokens"), ("", "cost"), ("", "last"), ("developer/shop", "tokens"), (" CAFE ", "tokens"), ("project.none", "tokens"), ("model.unnamed", "tokens"), ("nowhere", "tokens"), ("", "")]
    .map { titles(listed.sessions(search: $0.0, sort: $0.1)) }
let rowsThere = titles(found.sessions(search: "nothing like it", sort: "cost"))
let projectsHere = [("", "cost"), ("shop", "tokens"), ("project.none", "tokens")].map { listed.projects(search: $0.0, sort: $0.1).map(\.id) }
var whole = listed
whole.sessions_truncated = false
let notes = [listed.capped(search: ""), listed.capped(search: " a "), found.capped(search: "a"), whole.capped(search: "a")].map { $0 ?? "" }
let guessed = [listed.totals.cost_parts_estimated, found.totals.cost_parts_estimated]
let short = [Sum(cost: 1, unpriced: 5), Sum(cost: 0, unpriced: 5), Sum(cost: 1)].map(\.isShort)

// The same words put to the app and to the server. A list of 1,000 comes whole and the app searches it; of one of 1,001
// the server is asked.
let table = read([String: [String]].self, asked[10])!
var sides: [[String: Any]] = []
for address in [asked[11], asked[12]] {
    desk.page = URL(string: address)!
    await desk.need(desk.overview(lists: true), as: Overview.self)
    var count = 0, rows: [[String]] = [], folders: [[String]] = []
    for word in table["words"]! {
        let query = desk.sessions(search: word, sort: "tokens")
        if query.items["q"] != nil { count += 1 }
        if (desk.kept(query) as Overview?) == nil { await desk.need(query, as: Overview.self) }
        let data: Overview? = desk.kept(query)
        rows.append(data?.sessions(search: word, sort: "tokens").map(\.label).filter(table["titles"]!.contains) ?? ["?"])
        folders.append(data?.projects(search: word, sort: "tokens").map(\.label) ?? ["?"])
    }
    sides.append(["asked": count, "rows": rows, "folders": folders])
}

// What was searched for is not remembered for longer than its answer. One that is still on its way is: it is asked twice,
// and the first answer is the last to come.
desk.page = page.appending(path: "many/")
func search(_ word: String) -> Query { var query = desk.overview(lists: true); query.items["q"] = word; return query }
let words = { desk.remembered.compactMap { $0.items["q"] }.sorted() }
let slower = Task { await desk.load(search("race"), as: Overview.self) }
try? await Task.sleep(for: .milliseconds(300))
await desk.load(search("race"), as: Overview.self)
for n in 0..<20 { await desk.load(search("old\(n)"), as: Overview.self) }
for n in 0..<20 { await desk.load(search("bad\(n)"), as: Overview.self) }
let still: Overview? = desk.kept(search("race")) // forty questions old, and still on its way
await desk.load(search("release"), as: Overview.self) // lets the first answer go
let isTaken = await slower.value
let raced = [isTaken ? 1 : 0, Int(still?.generated_at ?? 0)]
let isForgotten = desk.failure(search("bad0")) == nil
for n in 0..<20 { await desk.load(search("new\(n)"), as: Overview.self) }

let said: [String: Any] = [
    "sides": sides, "raced": raced, "isForgotten": isForgotten, "words": words(), "remembered": desk.remembered.count,
    "asks": asks, "takenBack": takenBack, "rowsHere": rowsHere, "rowsThere": rowsThere, "projectsHere": projectsHere, "notes": notes, "guessed": guessed, "short": short,
    "places": [places("day", Array(december.suffix(7))), places("day", december), places("hour", ["2026-12-31 22", "2026-12-31 23"]), places("hour", (0...23).map { String(format: "2026-12-31 %02d", $0) }),
               places("hour", ["2026-10-04 01", "2026-10-04 03"]), places("day", run("2026-10-01", 92)), places("day", run("2025-01-01", 730))],
    "looks": looks, "accents": accents, "bars": bars,
    "firsts": firsts, "details": Shown().details.map(\\.id),
    "refused": isRefused, "taken": taken, "bar": Plot(bar, .cost, of: bar.by_model).said(0),
    "signs": prices(["+1,234", "+1.234", "1e3", "1.2.3", ".5", "12."]),
    "groups": prices(["1,234", "1.234", "12,5", "12.5", "0.075", "0,075", "0.125", "1234.567", "1.234,5", "1,234.5", "1.234.567"]),
    "digits": prices(["１２.５", "１２．５", "１２，５", "١٢٫٥", "٠٫٠٧٥", "१२.५", "１，２３４", "½", "五", "②"]),
    "untouched": [("0", 0.000_000_4), ("0.0", 0.000_000_4), ("3", 0.000_000_4), ("1.234568", 1.234_567_8), ("", nil), ("2", nil)].map { english.price($0.0, was: $0.1) ?? -1 },
    "kept": isKept, "states": states, "orders": orders, "missed": missed, "both": both.allSatisfy { $0 != nil }, "receipts": receipts,
    "models": overview?.by_model.map(\\.id) ?? [], "sessions": overview?.by_session.count ?? -1, "calls": calls[0].rows.map(\\.id), "speed": speed ?? false,
    "pages": calls.map { [$0.next ?? 0, $0.isCapped ? 1 : 0] },
    "speeds": calls[0].rows.map { $0.speed(in: overview) ?? 0 }, "unknown": calls[0].rows.map { $0.speed(in: nil) ?? 0 },
    "limits": overview?.limits?.count ?? -1, "glance": glance.map { "\\($0.limits?.count ?? -1) \\($0.limits?.first?.windows.count ?? -1) \\($0.days.count)" } ?? "none",
    "nameless": nameless,
    "nothing": read(Snapshot.self, "{}") == nil,
    "day": [day?.day, day?.time], "days": ["zh-Hans", "zh-Hant", "ja", "ko"].map { Numbers(language: $0).days("2026-12-05", "2026-12-28") },
    "clocks": [fixed] + seasons, "units": units, "paid": [Figure.cost.show(paid)?.whole ?? "", Figure.cost.show(Sum())?.whole ?? ""], "mixed": mixed ?? [],
    "parts": overview?.totals.cost_parts ?? [:], "typed": ["2.5", "2,5", "0", "", "x", "nan", "-1", "1.234.5"].map { numbers.price($0) ?? -1 },
    "prices": [4, 25, 0.2, 2.5, 0.075, 1.0000000001].map { Numbers(language: "en").rate($0) },
    "again": ["en", "de"].map { let n = Numbers(language: $0); return n.price(n.typed(1234.5)) ?? -1 },
    "every": every, "whys": whys.map { $0 ?? "" }, "hasNumbers": hasNumbers,
    "sheets": [(["input": "3", "output": "14.924928", "cache_read": "", "cache_write": "0"], ["input": 2.9849855228202142, "output": 14.924927614101072, "cache_read": 0.29849855228202143, "cache_write": 2.9849855228202142]),
               (["input": "1", "output": "2", "cache_read": "", "cache_write": ""], [:])].map { texts, opened in
        let sent = english.sheet(texts, opened: opened)
        return ["rates": sent.rates, "kept": sent.kept] as [String: Any]
    },
    "broken": broken, "unknownDays": isUnknown, "marks": marks, "rests": rests, "ranks": ranks, "url": url.absoluteString, "away": away?.count ?? -1, "races": races,
]
print(String(decoding: try JSONSerialization.data(withJSONObject: said), as: UTF8.self))
"""


class Server(BaseHTTPRequestHandler):
    """A login page for the widgets' question: it leads to another address, which answers with anything. And a Tally that
    holds back its answer to the first of two questions until it has answered the second."""

    def do_POST(self):
        self.server.asked.append(self.path)
        if self.path.startswith("/said/"):
            seconds = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["refresh"]
            time.sleep(0.5)
            return self.say(200, self.every(seconds))
        if self.path.startswith("/a/"):
            time.sleep(0.5)
        if self.path.startswith("/every/"):
            seconds = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["refresh"]
            self.server.picked.append(seconds)
            if seconds == 77:
                return self.say(400, {"error": "no"})
            time.sleep(0.4)
            self.server.every = seconds
            return self.say(200, self.every())
        self.say(200, {})

    def every(self, seconds=None):
        seconds = seconds or self.server.every
        return {"timezone": "UTC", "offset": "+00:00", "zones": [], "all_zones": [], "refresh": {"seconds": seconds, "usual": 600, "least": 30, "most": 3600, "page": min(seconds, 60), "bar": min(seconds, 300)}}

    def do_GET(self):
        self.server.asked.append(self.path)
        url = urlsplit(self.path)
        items = {key: values[0] for key, values in parse_qs(url.query).items()}
        where = url.path.split("/")[1]
        if where == "many":
            if url.path.endswith("config"):
                return self.say(200, {"timezone": "Australia/Brisbane", "offset": "+10:00", "zones": [], "all_zones": []})
            word = items.get("q", "")
            if word == "release":
                self.server.release.set()
            if word.startswith("bad"):
                return self.say(500, {"error": "no"})
            number = 3
            if word == "race":
                with self.server.lock:
                    self.server.races += 1
                    number = self.server.races
                if number == 1:  # until all that is asked after it has been answered
                    self.server.release.wait(30)
            return self.say(200, {"generated_at": number, "unit": "hour", "totals": SUM})
        if where in ("big", "small", "slow"):
            if url.path.endswith("config"):
                return self.say(200, {"timezone": "Australia/Brisbane", "offset": "+10:00", "zones": [], "all_zones": []})
            if where == "slow":
                time.sleep(2)
            try:
                return self.say(200, {"generated_at": 1, "unit": "hour", "totals": SUM, "sessions_truncated": where != "small"})
            except OSError:  # taken back meanwhile
                return
        if where == "said":  # the settings say 45, and the numbers what another device picks meanwhile
            if url.path.endswith("config"):
                return self.say(200, self.every(45))
            span = items.get("range")
            if span in ("all", "30d"):
                time.sleep(0.8)
            seconds = {"today": 45, "24h": 200, "all": 100, "30d": 100}.get(span)
            more = {"refresh": self.every(seconds)["refresh"]} if seconds else {}
            return self.say(200, {"generated_at": 1, "unit": "hour", "totals": SUM, **more})
        if where == "cut" and not url.path.endswith("config"):
            span = items["range"]
            if span != "today":
                self.server.is_cut = span == "7d"
            elif self.server.is_cut:
                self.close_connection = True
                return self.connection.shutdown(socket.SHUT_RDWR)
            else:
                self.server.answered += 1
            number = self.server.answered
            if number == 2 and span == "today":
                time.sleep(0.6)
            return self.say(200, {"generated_at": number, "unit": "hour", "totals": SUM})
        if where in ("every", "older"):
            if url.path.endswith("config"):
                said = self.every() if where == "every" else {"timezone": "UTC", "offset": "+00:00", "zones": [], "all_zones": []}
                if self.server.picked == [60]:
                    time.sleep(1.2)  # what it says is older than what is saved meanwhile
                return self.say(200, said)
            return self.say(200, {"generated_at": 1, "unit": "hour", "totals": SUM})
        if where in ("mixed", "same", "back", "never", "broken", "later", "retry", "lost", "away", "zones", "a", "b"):
            return self.elsewhere(where, url.path.rpartition("/")[2], items.get("range"))
        if url.path == "/api/config":
            return self.say(200, {"timezone": "Australia/Brisbane", "offset": "+10:00", "zones": [], "all_zones": []})
        if url.path != "/api/overview":
            return self.say(302 if url.path == "/api/glance" else 200, {})
        device = items.get("device", "")
        if device == "once" or device == "ahead" and items["range"] != "today":
            return self.say(200, {"generated_at": 3, "unit": "hour", "totals": SUM})
        with self.server.lock:
            second, answered = self.path in self.server.held, self.server.held.setdefault(self.path, threading.Event())
        if not second:
            answered.wait(5)
        fails = device == ("after" if second else "failure")
        self.say(500 if fails else 200, {"error": "no"} if fails else {"generated_at": 2 if second else 1, "unit": "hour", "totals": SUM})
        if second:
            time.sleep(0.1)
            answered.set()

    def elsewhere(self, where, what, span):
        asked = sum(path.startswith("/zones/api/config") for path in self.server.asked)
        zone = "Australia/Brisbane"
        if where == "zones":
            zone = "Asia/Tokyo" if asked < 2 and span in (None, "today") else "system"
        if what == "config" and where == "broken":
            return self.say(500, {"error": "no"})
        if where in ("later", "retry", "lost"):  # UTC at first, and then the server's own zone, which is Tokyo's
            times = sum(path.startswith(f"/{where}/api/{what}") for path in self.server.asked)
            if what == "config":
                if times == 2 or times > 2 and where == "lost":
                    return self.say(500, {"error": "no"})
                return self.say(200, {"timezone": "UTC" if times < 2 else "system", "zone": "UTC" if times < 2 else "Asia/Tokyo", "offset": "+00:00" if times < 2 else "+09:00", "zones": [], "all_zones": []})
            zone = "UTC" if times < 2 else "system"
        if where == "away":  # always the server's own zone, and that has become another one
            times = sum(path.startswith("/away/api/config") for path in self.server.asked)
            if what == "config":
                return self.say(500 if times == 2 else 200, {"timezone": "system", "zone": "UTC" if times < 2 else "Asia/Tokyo", "offset": "+00:00", "zones": [], "all_zones": []})
            zone = "system"
        if where == "never" and what != "config":
            zone = "UTC"
        if what == "config":  # the server itself is in Brisbane, and later in Sydney
            return self.say(200, {"timezone": zone, "zone": zone if zone != "system" else "Australia/Brisbane" if asked < 3 else "Australia/Sydney", "offset": "+10:00", "zones": [], "all_zones": []})
        old = where in ("mixed", "same", "back") and span == "today"
        if old and where != "back":
            time.sleep(0.6)
        self.say(200, {"generated_at": {"mixed": 1, "same": 2, "back": 9}[where] if old else 2, "unit": "hour", "totals": SUM, "timezone": {"id": "UTC" if old else zone},
                       "by_device": [{**SUM, "id": "laptop", "label": "L", "state": "stale" if old else "ok"}]})

    def say(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/login")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


@unittest.skipUnless(shutil.which("xcrun"), "needs Xcode")
class AppTests(unittest.TestCase):
    def test_rows_are_not_tried_on(self):
        # A Mac lays out every row of a list at once. With ViewThatFits in each of them the page of calls stood still for seconds.
        for path in (ROOT / "app").glob("*.swift"):
            self.assertNotIn("ViewThatFits", path.read_text(), path.name)

    def test_the_apps_have_the_notes_of_the_page(self):
        code = "".join(path.read_text() for path in (ROOT / "app").glob("*.swift"))
        for key in ("unpriced.note", "unpriced.which", "cache.estimated", "sessions.searched", "sessions.first"):
            self.assertIn('"%s"' % key, code, key)

    def test_the_widgets_lead_to_pages(self):
        pages = re.search(r"enum Page: .*?\n    case (.*?)\n", (ROOT / "app/Screen.swift").read_text(), re.S)[1].split(", ")
        links = re.findall(r'"tally://(\w+)"', (ROOT / "widgets/Widgets.swift").read_text())
        self.assertEqual(links, ["limits", "overview"])
        self.assertLessEqual(set(links), set(pages))
        for file in ("mac/Info.plist", "ios/project.yml"):  # who has the address opens the app
            self.assertRegex((ROOT / file).read_text(), r"CFBundleURLSchemes\W[^\n]*\btally\b", file)

    def test_answers(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        server.held, server.lock, server.asked, server.every, server.picked = {}, threading.Lock(), [], 45, []
        server.is_cut, server.answered, server.races, server.release = False, 0, 0, threading.Event()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        say = own_name(self.addCleanup)
        with tempfile.TemporaryDirectory() as folder:
            hubs = [listing(folder, count) for count in (1000, 1001)]
            for hub in hubs:
                threading.Thread(target=hub.serve_forever, daemon=True).start()
                self.addCleanup(hub.server_close)
                self.addCleanup(hub.shutdown)
            table = json.dumps({"words": WORDS, "titles": TITLES})
            shared = sorted((ROOT / "shared").glob("*.swift"))
            app = [ROOT / "app" / f"{name}.swift" for name in ("Data", "Desk", "Format", "Figures", "Theme")] + [ROOT / "mac/Preferences.swift"]
            swiftc = ["xcrun", "swiftc", "-swift-version", "6"]
            making = []
            for name, code, files, more in (("app", APP, app + shared, ["-default-isolation", "MainActor"]), ("widget", WIDGET, shared, [])):
                Path(folder, name).mkdir()
                Path(folder, name, "main.swift").write_text(code)
                making.append(subprocess.Popen([*swiftc, *more, f"{folder}/{name}/main.swift", *files, "-o", f"{folder}/{name}/{say}"], stderr=subprocess.PIPE, text=True))
            for made in making:
                errors = made.communicate()[1]
                self.assertEqual(made.returncode, 0, errors)
            run = lambda name, *args: subprocess.run([f"{folder}/{name}/{say}", *args], capture_output=True, text=True, check=True).stdout
            answers = [json.dumps(x) for x in ANSWERS.values()]
            said = json.loads(run("app", *answers, f"http://127.0.0.1:{server.server_port}/", *(json.dumps(x) for x in (*NAMELESS, LISTED, FOUND)), table,
                                  *(f"http://127.0.0.1:{hub.server_port}/" for hub in hubs), "-AppleLanguages", "(zh-Hans-AU)"))
            widget = run("widget", answers[-1]).strip()
        with self.subTest("one that cannot be read does not take the others with it"):
            self.assertEqual(said["models"], ["a", "c"])
            self.assertEqual(said["calls"], ["1", "2", "3", "4"])
            self.assertEqual(said["sessions"], 0)
        with self.subTest("pages follow what the server sent, not what could be read"):
            self.assertEqual(said["pages"], [[100, 0], [0, 1], [0, 0]])
        with self.subTest("words for what has no name, by the same key as the page has"):
            words = "model.unnamed"  # this program has no words with it, so it says the key
            self.assertEqual(said["nameless"], ["unknown", words, "company.other", words, "unknown", words, words, words, words,
                                                "[true, true] [false, true]", "[10.0, 0.0]", "unknown", "gpt"])
        with self.subTest("nor does one in a list that may be missing"):
            self.assertEqual(said["limits"], 1)
        with self.subTest("the app and the widgets read the same"):
            self.assertEqual((said["glance"], widget), ("1 1 2", "1 1 2"))  # a day that cannot be read is an empty day
            self.assertTrue(said["nothing"])
        with self.subTest("a later question wins"):
            self.assertEqual(said["races"], [[2, False], [2, False], [0, True], [2, False]])
        with self.subTest("an answer from before the line broke does not take back that there is none"):
            self.assertEqual(said["broken"], [[1, 0], [1, 1], [1, 1], [3, 0]])
            self.assertTrue(said["unknownDays"])
        with self.subTest("only the answer that is kept says so"):
            self.assertEqual(said["taken"], [["not", "taken"], ["not", "taken"], ["not", "not"]])
        with self.subTest("the first page starts with little, also where everything was on it before"):
            figures, parts = ["tokens", "cost", "speed", "first", "calls", "hit", "output"], ["chart", "limits", "models", "machines", "tools"]
            self.assertEqual(said["firsts"], [[figures[:2], ["chart"], figures[:2], ["tokens", "grouped"]], [figures[:2], ["chart"], figures[:2], ["tokens", "flat"]], [figures, parts, figures, ["tokens", "flat"]]])
            self.assertEqual(said["details"], figures[:4])  # the pages behind it leave nothing out
        with self.subTest("what is behind the pages is kept, and nothing that cannot be read is"):
            self.assertEqual(said["looks"], ["plain dark #ffee00"] + ["glass system "] * 3)
        with self.subTest("words in the colour of a theme can be read"):
            self.assertEqual(said["accents"][0], [])  # the aurora leaves it to the system
            for pair in said["accents"][1:]:
                self.assertGreaterEqual(min(pair), 4.5, said["accents"])
        with self.subTest("the menu bar shows what it did before, and never nothing"):
            self.assertEqual(said["bars"], ["icon cost", "icon tokens", "icon", "cost", "icon cost limit", "icon", "icon"])
        with self.subTest("a question is not sent to an address it was not put to"):
            self.assertEqual([path for path in server.asked if path.startswith("/other/") and "secret" in path], [])
            self.assertEqual((said["refused"], [path for path in server.asked if "api/prices" in path]), (True, []))
        with self.subTest("an old answer does not say what the machines and the clocks are"):
            here = ["ok", "Australia/Brisbane"]
            self.assertEqual(said["states"][:2], [[*here, "Australia/Brisbane"]] * 2)
            self.assertTrue(said["both"])
        with self.subTest("the last question says it, whatever the server's clock says"):
            self.assertEqual(said["orders"], [["ok", "Australia/Brisbane", "Australia/Brisbane"]] * 2)
        with self.subTest("settings that do not agree, or do not come, are asked for once more and again when somebody comes back"):
            self.assertEqual([sum(path.startswith(f"/{where}/api/config") for path in server.asked) for where in ("never", "broken")], [3, 3])
        with self.subTest("settings that did not come once are asked for again after a minute, or when somebody wants it"):
            before, after = ["ok", "GMT", "UTC"], ["ok", "Asia/Tokyo", "system"]
            self.assertEqual(said["missed"], [before, after, before, after, before, before, ["ok", "GMT", "system"], after])
            self.assertEqual([sum(path.startswith(f"/{where}/api/config") for path in server.asked) for where in ("later", "retry", "lost")], [3, 3, 3])
        with self.subTest("another zone is noticed, and the settings are asked for no more often than that"):
            self.assertEqual(said["states"][2:], [["ok", "Asia/Tokyo", "Asia/Tokyo"], *[[*here, "system"]] * 3, ["ok", "Australia/Sydney", "system"]])
            self.assertEqual(sum(path.startswith("/zones/api/config") for path in server.asked), 3)
        with self.subTest("what was saved on one server leaves the numbers of the next one alone"):
            self.assertEqual(said["receipts"], [True, True, True, True, False, False])
        with self.subTest("how often: the last one picked is shown at once and kept, whatever comes back late"):
            every = said["every"]
            self.assertEqual(every["older"], [0, 0, 60])  # a server that does not know of it
            self.assertEqual(every["before"], [0, 45, 45])
            self.assertEqual(every["shown"], [300, 45, 45])
            self.assertEqual(every["picked"], [0, 300, 60])
            self.assertEqual(server.picked, [60, 300, 77, 60])  # the one in between was passed over
            self.assertEqual(said["whys"], ["", "", "", "saveFailed", "", ""])
            self.assertEqual(every["refused"], [0, 300, 60])
            self.assertEqual(every["left"], [0, 0, 60])  # nothing of it on another server
            self.assertTrue(said["hasNumbers"])  # they are not others by that
        with self.subTest("what another device picked comes with the numbers, and never over a choice of one's own"):
            self.assertEqual([said["every"][f"said{i}"] for i in range(7)], [
                [0, 45, 45], [0, 200, 60], [0, 200, 60],  # the last answer says nothing of it
                [0, 45, 45],  # the one that was overtaken said 100
                [0, 300, 60], [600, 300, 60], [0, 600, 60]])
            self.assertEqual(sum(path.startswith("/said/api/config") for path in server.asked), 3)  # once, and the two that were saved
        with self.subTest("seconds are whole and within the bounds of the server"):
            self.assertEqual(every["typed"], [20, 7200, 90, 120, 90] + [0] * 10)
        with self.subTest("every question once, and first the one that is looked at"):
            start = next(i for i, path in enumerate(server.asked) if "device=once" in path)
            ranges = [parse_qs(urlsplit(path).query)["range"][0] for path in server.asked if "device=once" in path]
            self.assertEqual(ranges, ["24h", "today", "7d", "30d"])
            self.assertEqual(sum(path.startswith("/api/config") for path in server.asked[max(0, start - 1):]), 1)
            self.assertTrue(said["kept"])
        with self.subTest("what is grey for another reason is not said to have the waiting in it"):
            waiting = "waits 900unit.speedlisttimes.whole"  # this program has no words with it
            self.assertEqual(said["marks"], [waiting, "plain 100unit.speed", "plain –", "plain $1.00", "quiet cost.none", "warns cost.none", "plain 10", waiting])
        with self.subTest("from the page of the cache nothing of a model is left out"):
            self.assertEqual(said["rests"], [["cost", "speed", "first", "hit", "output", "calls"], ["tokens", "cost", "speed", "first", "read", "write", "fresh", "output", "calls"]])
        with self.subTest("speed with the waiting in it only where nothing else is known"):
            self.assertEqual(said["speeds"], [0, 10, 20, 10])
            self.assertEqual(said["unknown"], [0, 0, 20, 0])
        with self.subTest("the server is asked to search and sort only where it cut the list off"):
            asked = lambda q, sort="tokens": {"sort": sort, "q": q, "unnamed": "model.unnamed", "noproject": "project.none", "loose": "1"}
            bare = {"sort": "cost", "loose": "1"}
            self.assertEqual(said["asks"], [asked("Foo"), {}, bare, asked("Foo"), asked("Foo"), {}, {}, {}])
        with self.subTest("what is typed past is taken back"):
            self.assertEqual(said["takenBack"], [True, True, True])
        with self.subTest("a server that does not search leaves it to the app"):
            self.assertEqual(said["rowsHere"], [["Alpha", "Café", ""], ["Café", "", "Alpha"], ["Alpha", "", "Café"], ["Alpha"], ["Café"], [""], [""], [], ["Alpha", "Café", ""]])
            self.assertEqual(said["projectsHere"], [["-", "/home/x/shop"], ["/home/x/shop"], ["-"]])
        with self.subTest("what a server has searched and sorted is shown as it is"):
            self.assertEqual(said["rowsThere"], ["Alpha", "Café", ""])
        one, two = said["sides"]
        with self.subTest("the app searches the list that came whole, and the server is asked for the other"):
            self.assertEqual((one["asked"], two["asked"]), (0, len(WORDS)))
        found = dict(zip(WORDS, two["rows"]))
        for word, here, there, folders, others in zip(WORDS, one["rows"], two["rows"], one["folders"], two["folders"], strict=True):
            with self.subTest("1,000 and 1,001 conversations find the same", word=word):
                self.assertEqual((here, folders), (there, others))
        with self.subTest("by the rules of the server"):
            self.assertEqual([(word, title) for word, title in MUST if title not in found[word]], [])
            self.assertEqual([(word, title) for word, title in NEVER if title in found[word]], [])
        with self.subTest("what was searched for goes with its answer, but not while it is still asked"):
            self.assertEqual(said["raced"], [0, 2])
            self.assertTrue(said["isForgotten"])
            self.assertEqual([word for word in said["words"] if not word.startswith("new")], [])
            self.assertLessEqual(said["remembered"], 16)
        with self.subTest("what was left out is said, and never that only some were searched when all were"):
            self.assertEqual(said["notes"], ["sessions.capped", "sessions.searched", "sessions.first", ""])
        with self.subTest("a split that is worked out, and an amount that leaves something out, say so"):
            self.assertEqual(said["guessed"], [True, False])
            self.assertEqual(said["short"], [True, False, False])
        self.assertTrue(said["speed"])  # times that are not complete are none
        self.assertEqual(said["day"], ["2026-12-28", "00:00"])
        self.assertEqual(said["days"], ["12/5–12/28"] * 4)
        with self.subTest("clocks are in the zone of the server, on every day of the year"):
            self.assertEqual(said["clocks"], [["1970-01-01", "09:00"], ["2026-07-01", "10:00"], ["2026-12-28", "11:00"]])
        with self.subTest("a unit is not a part of its number"):
            self.assertEqual(said["units"], [["1.2", "亿"], ["1.2", "億"], ["1.2", "億"], ["1.2", "억"], ["123", "M"]])
        with self.subTest("what was paid for without a token is not nothing"):
            self.assertEqual(said["paid"], ["$2.00", ""])
        self.assertEqual(said["mixed"], [False, True])  # some calls of a model can lack a price
        self.assertEqual(said["parts"], {"input": 1.5})
        with self.subTest("a price is read as it is typed"):
            self.assertEqual(said["typed"], [2.5, 2.5, 0, -1, -1, -1, -1, -1])
            self.assertEqual(said["prices"], ["$4", "$25", "$0.20", "$2.50", "$0.075", "$1"])
            self.assertEqual(said["again"], [1234.5, 1234.5])
        with self.subTest("a price sheet sends all four, and says which of them nobody typed"):
            self.assertEqual(said["sheets"], [
                {"rates": {"input": 3, "output": 14.924927614101072, "cache_read": 0.29849855228202143, "cache_write": 0},
                 "kept": ["output", "cache_read"]},
                {"rates": {"input": 1, "output": 2, "cache_read": 1, "cache_write": 1}, "kept": ["cache_read", "cache_write"]}])
        with self.subTest("a sign that may group thousands is not guessed at"):  # in English, in German
            self.assertEqual(said["groups"], [[-1, 1.234, 12.5, 12.5, 0.075, 0.075, 0.125, 1234.567, -1, -1, -1],
                                              [1.234, -1, 12.5, 12.5, 0.075, 0.075, 0.125, 1234.567, -1, -1, -1]])
        with self.subTest("a bar is read as its tip shows it"):
            self.assertEqual(said["bar"], "OpenAI $1.50listGoogle cost.nonelisttotal $1.50+")
        with self.subTest("a bar has the same place however many are shown with it"):
            week, month, night, whole, clocks, quarter, years = said["places"]
            day = (date(2026, 12, 31) - date(1970, 1, 1)).days
            self.assertEqual((week, month), ([day - 6, day + 1], [day - 30, day + 1]))
            self.assertEqual((night, whole), ([day * 24 + 22, day * 24 + 24], [day * 24, day * 24 + 24]))
            self.assertEqual(clocks[1] - clocks[0], 2)  # no gap where an hour is left out
            self.assertEqual([quarter[1] - quarter[0], years[1] - years[0]], [14, 24])  # weeks that begin on Mondays, and months
        with self.subTest("a price is a number and nothing else"):
            self.assertEqual(said["signs"], [[-1, -1, -1, -1, 0.5, 12]] * 2)
        with self.subTest("the digits of other keyboards"):
            self.assertEqual(said["digits"], [[12.5, 12.5, 12.5, 12.5, 0.075, 12.5, -1, -1, -1, -1],
                                              [12.5, 12.5, 12.5, 12.5, 0.075, 12.5, 1.234, -1, -1, -1]])
        with self.subTest("a price nobody has touched, or an empty field, is not sent, and a typed zero is"):
            self.assertEqual(said["untouched"], [-1, 0, 3, -1, -1, 2])
        with self.subTest("a speed with the waiting in it is only ranked against others like it"):
            self.assertEqual(said["ranks"], [[100, 10, 900, 20, -1], [10, 100, 20, 900, -1]])
        self.assertEqual(said["url"], "https://tally.example/api/calls?q=C%2B%2B%20%26%20100%25")
        self.assertEqual(said["away"], 0)  # an answer from elsewhere is none


if __name__ == "__main__":
    unittest.main()
