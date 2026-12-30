"""The first minutes with the apps: the steps, what is shown when, and the dots. Their own Swift files, compiled into a small program."""

import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tally.ingest import DAILY_SOURCES, SOURCE_INFO
from tests.own_ports import own_ports
from tests.own_prefs import own_name
from tests.test_widgets import FOLDER

ROOT = Path(__file__).resolve().parents[1]
SUM = {"cost": 0, "unpriced": 0, "input": 0, "cache_read": 0, "cache_write": 0, "output": 0}


def overview(days):
    """An answer about so many days, of which the first ones may be empty. Each is {model: tokens}."""
    models = {"claude": "anthropic", "gpt": "openai", "swe": "devin"}
    whole = {m: sum(day.get(m, 0) for day in days) for m in models}
    parts = lambda day: {m: [1, n, 0, 0, 0, 0] for m, n in day.items()}
    return {"generated_at": 1, "unit": "day", "totals": {**SUM, "tokens": sum(whole.values()), "calls": sum(len(d) for d in days)},
            "buckets": [{"key": "2026-12-%02d" % (i + 1), "by_model": day, "cost_by_model": {}, "parts_by_model": parts(day), "times_by_model": {}} for i, day in enumerate(days)],
            "by_model": [{**SUM, "tokens": whole[m], "calls": 1, "id": m, "label": m, "provider": p, "providers": [p], "agents": [{"claude": "Claude Code", "gpt": "Codex", "swe": "Devin"}[m]],
                          "priced": True, "reported_cost": False, "sessions": 1} for m, p in models.items() if whole[m]],
            "by_agent": [{**SUM, "tokens": whole[m], "calls": n, "id": a, "label": a, "source": s} for m, a, s, n in
                         (("claude", "Claude Code", "claude", 7), ("gpt", "Codex", "codex", 9), ("swe", "Devin", "devin", 0))]}


MONTH = [{"claude": 100 + 40 * i, "gpt": 300 if i % 3 else 0, "swe": 5} for i in range(30)]
SHORT = [{}] * 26 + [{"claude": 900}, {}, {"claude": 1, "gpt": 1}, {"claude": 100}]
CODE = """
import Foundation

func read<T: Decodable>(_ type: T.Type, _ text: String) -> T { try! JSONDecoder().decode(type, from: Data(text.utf8)) }
let asked = CommandLine.arguments

func walk(_ start: Walk?, _ events: [Walk.Event]) -> [String] {
    guard var walk = start else { return ["none"] }
    return [walk.step.rawValue] + events.map { event in
        let isTaken = walk.take(event)
        return walk.step.rawValue + (walk.isExample ? " example" : "") + (isTaken ? "" : " not")
    } + [walk.kept]
}
let new = { (isPhone: Bool) in Walk(kept: nil, used: false, isPhone: isPhone) }
let walks: [String: [String]] = [
    "mac": walk(new(false), [.started, .counted, .added, .opened]),
    "refused": walk(new(false), [.counted, .started, .counted]),
    "nothing": walk(new(false), [.started, .nothing, .connect, .reached, .counted]),
    "example": walk(new(false), [.example, .counted, .added, .finished]),
    "emptyExample": walk(new(false), [.started, .nothing, .example, .counted]),
    "late": walk(new(false), [.counted, .opened, .added, .started, .started, .skipped, .counted]),
    "phone": walk(new(true), [.started, .added, .reached, .finished]),
    "phoneAgain": walk(Walk(again: true), [.started, .finished]),
    "phoneAgainFails": walk(Walk(again: true), [.connect, .reached]),
    "againExample": walk(Walk(again: false, isExample: true), [.started, .counted, .added, .finished]),
    "againExampleToo": walk(Walk(again: false), [.example, .counted]),
    "looked": walk(Walk(kept: "new", used: false, hasPreferences: true, isPhone: false), []),
    "lookedAndUsed": walk(Walk(kept: "new", used: true, isPhone: false), []),
    "onlyPreferences": walk(Walk(kept: nil, used: false, hasPreferences: true, isPhone: false), []),
    "used": walk(Walk(kept: nil, used: true, isPhone: false), []),
    "done": walk(Walk(kept: "done", used: false, isPhone: false), []),
    "ended": walk(Walk(kept: "begun", used: true, isPhone: false), [.counted]),
    "endedExample": walk(Walk(kept: "begun", used: true, isPhone: false, isExample: true), [.counted]),
    "endedPhone": walk(Walk(kept: "begun", used: false, isPhone: true), []),
    "again": walk(Walk(again: false), [.started, .counted, .added, .finished]),
]

let tool = { (id: String, calls: Double) in Progress.Tool(id: id, name: id, provider: "", calls: calls) }
/// When each tool came, when it was enough, and what had been said by then.
func reveal(_ said: (Double) -> Progress) -> [Double] {
    var reveal = Reveal(at: 100), times: [Double] = [], now = 100.0
    while now < 130 {
        reveal.take(said(now - 100), at: now)
        while times.count < reveal.shown.count { times.append(now - 100) }
        if reveal.isReady { return times + [now - 100, reveal.calls] }
        now += 0.05
    }
    return times + [-1, reveal.calls]
}
let four = Progress(calls: 100, tools: [tool("a", 60), tool("b", 30), tool("c", 9), tool("d", 1)])
var under = Progress(calls: 10, tools: [tool("a", 10)])
(under.reading, under.first) = (true, true)
/// A tool that was there on the way, and is not in the end.
var gone = Progress(calls: 2, tools: [tool("A", 2)])
(gone.reading, gone.first) = (true, true)
let instead = Progress(calls: 3, tools: [tool("B", 3)]), twice = Progress(calls: 4, tools: [tool("a", 2), tool("a", 2)])
let ends = [reveal { $0 < 2 ? gone : instead }, reveal { _ in twice }]
let traces = ["figure", "bar", "look", "span", "shown", "shown.2", "guide", "report.first", "AppleLanguages"].map { key -> Bool in
    let store = UserDefaults(suiteName: asked[4])!
    store.removePersistentDomain(forName: asked[4])
    store.set(key == "guide" ? "new" : "x", forKey: key)
    defer { store.removePersistentDomain(forName: asked[4]) }
    return Walk.hasPreferences(store)
}
let reveals = [reveal { _ in four }, reveal { $0 < 8 ? under : four }, reveal { _ in Progress(calls: 0, tools: []) }, reveal { _ in Progress(calls: 78, tools: (1...12).map { tool("t\\($0)", Double($0)) }) }]

let heaps = asked[1...3].map { Heap(read(Overview.self, $0)) }, dots = Dots()
let said: [[String: Any]] = heaps.map { heap in
    let give = heap.dots(dots.all.count)
    return ["title": heap.title, "bars": heap.bars.count, "total": heap.total, "sums": heap.bars.map(\\.sum), "names": heap.bars.map(\\.name), "dots": give, "fact": heap.fact, "peak": heap.peak ?? -1]
}
let from = Progress(read(Overview.self, asked[1]))

// The dots themselves, 60 pictures a second.
var time = 50.0
func run(_ seconds: Double) -> Double {
    let start = time
    while time - start < seconds { time += 1 / 60; dots.tick(time, passed: 1 / 60); if dots.isAtRest { break } }
    return dots.isAtRest ? time - start : -1
}
func jump() -> Double { // the farthest any of them goes from one picture to the next
    let before = dots.all.map(\\.at)
    time += 1 / 60
    dots.tick(time, passed: 1 / 60)
    return zip(before, dots.all).map { simd_length($0 - $1.at) }.max()!
}
dots.frame = CGRect(x: 40, y: 60, width: 640, height: 260)
var motion: [String: Any] = ["count": dots.all.count, "strokes": (0..<5).map { stroke in dots.all.count { $0.stroke == stroke } }]
motion["mark"] = run(12)
let edge = { () -> [Double] in let xs = dots.all.map(\\.at.x), ys = dots.all.map(\\.at.y); return [xs.min()!, ys.min()!, xs.max()!, ys.max()!] }
motion["markEdge"] = edge()
dots.hand = [360, 190]
_ = run(1)
motion["hand"] = dots.all.map { simd_length($0.at - SIMD2(360, 190)) }.min()!
dots.hand = nil
dots.scatter()
motion["ring"] = run(1.2) // never at rest
dots.light([0.6, 0.4, 0, 0, 0], filled: 0.5)
motion["half"] = (0...5).map { kind in dots.all.count { $0.kind == kind } }
dots.light([0.6, 0.4, 0, 0, 0], filled: 1)
motion["lit"] = (0...5).map { kind in dots.all.count { $0.kind == kind } }
motion["jumpToBars"] = { dots.stack(heaps[0].dots(dots.all.count)); return jump() }()
_ = run(0.3)
dots.gather() // somebody changes their mind on the way
motion["jumpBack"] = jump()
_ = run(0.2)
dots.stack(heaps[0].dots(dots.all.count))
motion["bars"] = run(8)
motion["barsEdge"] = edge()
motion["inBars"] = (0..<30).map { bar in (0..<5).map { kind in dots.all.count { $0.bar == bar && $0.kind == kind } } }
motion["at"] = [dots.bar(at: dots.left + 0.5) ?? -1, dots.bar(at: dots.left + dots.step * 29.5) ?? -1, dots.bar(at: 5) ?? -1, dots.bar(at: 700) ?? -1]
let spot = CGRect(x: 900, y: -200, width: 16, height: 16)
dots.fly(to: spot)
var landed = 0.0
let left = time
while !dots.hasLanded, time - left < 5 { _ = jump(); landed = time - left }
motion["landed"] = landed
motion["home"] = run(5)
motion["homeEdge"] = edge()
let calm = Dots()
calm.isCalm = true
calm.frame = CGRect(x: 0, y: 0, width: 400, height: 300)
calm.scatter()
calm.tick(1, passed: 0)
motion["calm"] = calm.isAtRest
print(String(decoding: try JSONSerialization.data(withJSONObject: ["walks": walks, "reveals": reveals, "ends": ends, "traces": traces, "heaps": said, "motion": motion, "tools": from.tools.map { "\\($0.name) \\($0.provider) \\($0.calls)" }, "calls": from.calls,
    "example": Heap(Snapshot.example).bars.count]), as: UTF8.self))
"""


PLACES = """
import AppKit

let wide = (frame: NSRect(x: 0, y: 0, width: 2560, height: 1440), visible: NSRect(x: 0, y: 0, width: 2560, height: 1410), notch: nil as NSRect?)
let own = (frame: NSRect(x: 221, y: -1347, width: 2064, height: 1347), visible: NSRect(x: 221, y: -1256, width: 2064, height: 1208), notch: NSRect(x: 1218, y: -48, width: 290, height: 48) as NSRect?)
let bare = (frame: wide.frame, visible: wide.frame, notch: nil as NSRect?) // its menu bar hides itself
let window = NSRect(x: 803, y: 300, width: 900, height: 800), low = NSRect(x: 803, y: -955, width: 900, height: 800)
func end(_ icon: NSRect?, _ screens: [(frame: NSRect, visible: NSRect, notch: NSRect?)], _ window: NSRect) -> String {
    switch Flight.end(icon: icon, on: screens, window: window) { case .spot(let spot): "\\(Int(spot.minX)) \\(Int(spot.minY))"; case .away: "away"; case .hidden: "hidden"; case .crowded: "crowded" }
}
let icon = { (x: Double, y: Double) in NSRect(x: x, y: y, width: 66, height: 24) }
print([end(icon(1550, 1413), [wide, own], window), end(icon(1050, -36), [wide, own], low), end(icon(1550, 1413), [wide, own], low), end(icon(1050, -36), [wide, own], window),
       end(icon(1550, 1441), [bare], window), end(nil, [wide], window), end(icon(-900, 1413), [wide], window), end(icon(1300, -36), [own], low), end(icon(0, 0), [], window), end(nil, [bare], window)].joined(separator: ","))
"""


@unittest.skipUnless(shutil.which("xcrun"), "needs Xcode")
class FlightTests(unittest.TestCase):
    def test_where_the_dots_fly_to(self):
        """To the real icon, or nowhere: with a hidden menu bar, no room for the icon, or the icon on another screen they stay in the window."""
        source = (ROOT / "mac/Flight.swift").read_text()
        body = re.search(r"    /// Where the icon, if it can be seen.*?\n    }\n", source, re.S)[0]
        say = own_name(self.addCleanup)
        ends = re.search(r"    enum End.*\n", source)[0]
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "main.swift").write_text(PLACES.replace("let wide", "enum Flight {\n" + ends + body + "}\nlet wide", 1))
            made = subprocess.run(["xcrun", "swiftc", f"{folder}/main.swift", "-o", f"{folder}/{say}"], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            said = subprocess.run([f"{folder}/{say}"], capture_output=True, text=True, check=True).stdout.strip().split(",")
        self.assertEqual(said, ["1550 1413", "1050 -36", "away", "away", "hidden", "crowded", "crowded", "crowded", "crowded", "hidden"])


@unittest.skipUnless(shutil.which("xcrun"), "needs Xcode")
class GuideTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        say = own_name(cls.addClassCleanup)
        files = [ROOT / "app" / f"{name}.swift" for name in ("Walk", "Dots", "Data", "Desk", "Format", "Figures", "Theme")] + sorted((ROOT / "shared").glob("*.swift"))
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "main.swift").write_text("import simd\n" + CODE)
            made = subprocess.run(["xcrun", "swiftc", "-swift-version", "6", "-default-isolation", "MainActor", f"{folder}/main.swift", *files, "-o", f"{folder}/{say}"], capture_output=True, text=True)
            if made.returncode:
                raise AssertionError(made.stderr)
            answers = [json.dumps(overview(days)) for days in (MONTH, SHORT, [{}] * 30)]
            cls.said = json.loads(subprocess.run([f"{folder}/{say}", *answers, own_name(cls.addClassCleanup), "-AppleLanguages", "(en)"], capture_output=True, text=True, check=True).stdout)

    def test_the_steps_follow_one_another(self):
        walks = self.said["walks"]
        self.assertEqual(walks["mac"], ["hello", "counting", "chart", "bar", "done", "done"])
        self.assertEqual(walks["phone"], ["hello", "connect example", "connect example not", "chart", "done", "done"])
        self.assertEqual(walks["example"], ["hello", "counting example", "chart example", "bar example", "done example", "done"])
        with self.subTest("nothing is counted before somebody wants it"):
            self.assertEqual(walks["refused"], ["hello", "hello not", "counting", "chart", "begun"])
        with self.subTest("without any tool there are two ways on"):
            self.assertEqual(walks["nothing"], ["hello", "counting", "empty", "connect", "counting", "chart", "begun"])
            self.assertEqual(walks["emptyExample"], ["hello", "counting", "empty", "counting example", "chart example", "begun"])
        with self.subTest("what comes too late leads nowhere"):
            self.assertEqual(walks["late"], ["hello", "hello not", "hello not", "hello not", "counting", "counting not", "done", "done not", "done"])

    def test_who_sees_it(self):
        walks = self.said["walks"]
        self.assertEqual((walks["used"], walks["done"]), (["none"], ["none"]))  # those who had the app before never do
        self.assertEqual(walks["ended"], ["counting", "chart", "begun"])
        self.assertEqual(walks["endedExample"], ["counting", "chart example", "begun"])
        self.assertEqual(walks["endedPhone"], ["connect", "begun"])
        self.assertEqual(walks["again"], ["hello", "counting", "chart", "bar", "done", "done"])
        self.assertEqual(walks["phoneAgain"], ["hello", "chart", "done", "done"])
        self.assertEqual(walks["phoneAgainFails"], ["hello", "connect example", "chart", "begun"])
        with self.subTest("whoever looked at it and pressed nothing sees it again, whatever they picked in the settings meanwhile"):
            self.assertEqual((walks["looked"], walks["lookedAndUsed"]), (["hello", "new"], ["none"]))
        with self.subTest("a menu bar or a look that was picked is left of somebody who had the app before"):
            self.assertEqual(walks["onlyPreferences"], ["none"])
            self.assertEqual(self.said["traces"], [True] * 6 + [False] * 3)

    def test_example_data_says_so_when_it_is_seen_again(self):
        walks = self.said["walks"]
        self.assertEqual(walks["againExample"], ["hello", "counting example", "chart example", "bar example", "done example", "done"])
        self.assertEqual(walks["againExampleToo"], ["hello", "counting example", "chart example", "begun"])

    def test_no_more_than_three_presses(self):
        presses = {"started", "example", "connect", "reached", "added", "opened", "finished"}
        for way in (["started", "added", "opened"], ["example", "added", "finished"], ["started", "reached", "finished"]):
            self.assertLessEqual(len([x for x in way if x in presses]), 3)

    def test_one_tool_after_the_other_and_never_too_quick(self):
        quick, slow, none, many = self.said["reveals"]
        *came, ready, calls = quick
        self.assertEqual((len(came), calls), (4, 100))
        self.assertTrue(all(b - a >= 0.29 for a, b in zip(came, came[1:])), came)
        self.assertTrue(1.5 <= ready <= 2.8, ready)
        *came, ready, calls = slow
        self.assertGreaterEqual(ready, 8.6)  # not before the logs are read
        self.assertEqual(calls, 100)
        self.assertTrue(1.5 <= none[0] <= 1.7)
        self.assertLessEqual(many[-2], 3)  # twelve tools take no longer than a few
        self.assertEqual(many[-1], 78)

    def test_the_last_answer_is_the_one_that_counts(self):
        """The window does not count what the first reading showed on the way: a tool that is gone, a time that is ahead."""
        gone, twice = self.said["ends"]
        self.assertTrue(2.7 <= gone[-2] <= 4, gone)
        self.assertEqual(gone[-1], 3)
        with self.subTest("whatever is not as thought, it goes on after a few seconds"):
            self.assertTrue(3.5 <= twice[-2] <= 4.5, twice)

    def test_the_bars_are_the_numbers_of_the_page(self):
        month, short, none = self.said["heaps"]
        self.assertEqual((month["bars"], month["title"]), (30, "Usage of the last 30 days"))
        self.assertEqual(month["total"], sum(sum(day.values()) for day in MONTH))
        self.assertEqual(month["sums"], [sum(day.values()) for day in MONTH])
        self.assertEqual(month["peak"], 29)
        self.assertRegex(month["fact"], r"^Peak on .*30.* · Anthropic \d+%$")
        count = self.said["motion"]["count"]
        for heap, days in ((month, MONTH), (short, SHORT[26:])):
            dots, whole = heap["dots"], heap["total"]
            self.assertEqual(sum(map(sum, dots)), count)
            for given, day in zip(dots, days):
                share = sum(day.values()) / whole * count
                self.assertLessEqual(abs(sum(given) - share), 2, (given, day))
                if sum(day.values()):
                    self.assertGreaterEqual(sum(given), 1)
                    self.assertLess(abs(given[0] - sum(given) * day.get("claude", 0) / sum(day.values())), 1)
                else:
                    self.assertEqual(sum(given), 0)
        with self.subTest("whoever began four days ago has four days"):
            self.assertEqual((short["bars"], short["title"]), (4, "Usage of the last 4 days"))
        self.assertEqual(none["bars"], 0)
        self.assertEqual(self.said["example"], 30)
        with self.subTest("the tools of a page that is not counted here"):
            self.assertEqual(self.said["tools"], ["Codex openai 9.0", "Claude Code anthropic 7.0"])

    def test_the_dots(self):
        m = self.said["motion"]
        self.assertTrue(700 <= m["count"] <= 1100, m["count"])
        self.assertGreater(min(m["strokes"]), 20)
        with self.subTest("they come to rest, so that nothing is drawn any more"):
            self.assertTrue(5 < m["mark"] < 9, m["mark"])  # it breathes for six seconds
            self.assertTrue(0 < m["bars"] < 3, m["bars"])
            self.assertTrue(0 < m["home"] < 3, m["home"])
            self.assertTrue(m["calm"])
            self.assertEqual(m["ring"], -1)
        with self.subTest("they stay where there is room"):
            x, y, right, foot = m["markEdge"]
            self.assertTrue(x >= 40 and y >= 58 and right <= 680 and foot <= 322, m["markEdge"])
            x, y, right, foot = m["barsEdge"]
            self.assertTrue(x >= 39 and y >= 59 and right <= 681 and foot <= 321, m["barsEdge"])
        self.assertGreater(m["hand"], 15)
        with self.subTest("nobody jumps when it goes on in the middle"):
            self.assertLess(max(m["jumpToBars"], m["jumpBack"]), 40)
        with self.subTest("the colours are the shares"):
            count = m["count"]
            self.assertLessEqual(abs(m["half"][5] - count / 2), 1)
            self.assertLessEqual(abs(m["lit"][0] - count * 0.6), 1)
            self.assertEqual(m["lit"][5], 0)
            self.assertEqual(m["inBars"], self.said["heaps"][0]["dots"])
        self.assertEqual(m["at"], [0, 29, -1, -1])
        self.assertTrue(0.5 < m["landed"] < 1.6, m["landed"])
        x, y, right, foot = m["homeEdge"]
        self.assertTrue(x >= 898 and y >= -201 and right <= 919 and foot <= -183, m["homeEdge"])

    def test_the_number_of_tools_is_the_real_one(self):
        said = int(re.search(r"toolCount = (\d+)", (ROOT / "app/Guide.swift").read_text())[1])
        self.assertEqual(said, len([s for s in SOURCE_INFO if s["id"] not in DAILY_SOURCES]))


# A server of its own for the app: it says what it is told to in a file, or ends.
SERVER = """
import json, os, socket, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
socket.getfqdn = lambda name="": name # asked for before it listens: on some Macs that takes half a minute
plan = lambda: json.loads(Path(os.environ["PLAN"]).read_text())
with open(os.environ["PLAN"] + ".starts", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        now, path = plan(), self.path.split("?")[0]
        if path == "/api/progress":
            if now["progress"] == "end":
                os._exit(1)
            if now["progress"] == "broken":
                return self.send_error(500)
            under = now["progress"] == "under"
            return self.say({"reading": under, "first": under, "calls": 2 if under else 0, "tools": [{"id": "a", "name": "A", "provider": "openai", "calls": 2}] if under else []})
        self.say(now["overview"] if path == "/api/overview" else {})
    def say(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def log_message(self, *_):
        pass
server = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), Handler)
print("listening on", flush=True)
server.serve_forever()
"""

MAC = """
import AppKit
import SwiftUI

precondition(NSApplication.shared.activationPolicy() == .prohibited)
let plan = URL(filePath: ProcessInfo.processInfo.environment["PLAN"]!), overview = CommandLine.arguments[1]
var said: [String: Any] = [:]
func tell(_ progress: String) { try! Data("{\\"progress\\": \\"\\(progress)\\", \\"overview\\": \\(overview)}".utf8).write(to: plan, options: .atomic) }
func starts() -> Int { ((try? String(contentsOf: plan.appendingPathExtension("starts"), encoding: .utf8)) ?? "").split(separator: "\\n").count }
func comes(_ seconds: Double = 8, _ test: () -> Bool) async -> Bool {
    for _ in 0..<Int(seconds * 50) { if test() { return true }; try? await Task.sleep(for: .milliseconds(20)) }
    return false
}
let isUp = { (state: Source.State) in if case .ready = state { true } else { false } }
let isDown = { (state: Source.State) in if case .failed = state { true } else { false } }
let other = URL(string: "https://tally.example/")!
/// What is picked, in one word.
func picked() -> String { "\\(Preferences.address?.host() ?? "here")\\(Preferences.example ? " example" : "")" }

// The server of this Mac: with the example data, for which no folder is asked for.
let source = Source()
source.usual = ProcessInfo.processInfo.environment["PORTS"]!.split(separator: " ").map { Int($0)! }
var states: [String] = [], asked = 0
source.changed = { states.append(isUp(source.state) ? "ready" : isDown(source.state) ? "failed" : "starting") }
source.choose = { asked += 1; return nil }
Preferences.example = true
tell("under")
source.start()
said["is followed"] = await comes { source.progress?.calls == 2 }
tell("broken")
try? await Task.sleep(for: .milliseconds(1500))
said["no answer is no end"] = source.state == .starting
// Only questions in a row that nobody answers are counted, and not the time before: by a clock that stands still while the Mac sleeps.
tell("under")
try? await Task.sleep(for: .milliseconds(1200)) // it is heard again
var ahead = 0.0
source.now = { SuspendingClock.now + .seconds(ahead) }
ahead = 78 // a question that took 13 seconds, and 65 until the next one
tell("broken")
try? await Task.sleep(for: .milliseconds(1500))
said["the first one after a while"] = source.state == .starting
ahead += 50
try? await Task.sleep(for: .milliseconds(800))
tell("under")
try? await Task.sleep(for: .milliseconds(1200))
tell("broken")
ahead += 50
try? await Task.sleep(for: .milliseconds(1200))
said["an answer begins anew"] = source.state == .starting
let silent = starts()
ahead += 61
said["silent for too long"] = await comes { isDown(source.state) } && source.progress == nil
source.now = { .now }
tell("under")
said["and once more"] = source.renew()
_ = await comes { source.progress?.calls == 2 }
states = []
tell("end")
said["ends"] = await comes { isDown(source.state) } && starts() == silent + 1
try? await Task.sleep(for: .milliseconds(700))
said["never ready"] = isDown(source.state) && !states.contains("ready")
tell("done")
let before = starts()
said["starts anew"] = source.renew()
said["is ready"] = await comes { isUp(source.state) } && starts() == before + 1

// Seen again: with what there is.
said["again"] = source.begin(example: false, isFirst: false) && picked() == "here example" && starts() == before + 1
said["again, example"] = source.begin(example: true, isFirst: false) && picked() == "here example" && starts() == before + 1
Preferences.address = other
tell("end")
source.start()
_ = await comes { isDown(source.state) }
tell("done")
said["again, after an end"] = source.begin(example: false, isFirst: false) && picked() == "tally.example example"
said["again, it comes"] = await comes { isUp(source.state) }
Preferences.example = false
source.start()
said["again, elsewhere"] = source.begin(example: false, isFirst: false) && picked() == "tally.example" && source.state == .ready(other) && asked == 0
said["folder not given"] = !source.begin(example: false, isFirst: true) && picked() == "tally.example" && source.state == .ready(other) && asked == 1
Preferences.address = nil
source.start()
said["again, not given"] = !source.begin(example: false, isFirst: false) && picked() == "here" && asked == 2
Preferences.example = true
source.start()
_ = await comes { isUp(source.state) }

// The guide with what the server says. Nothing is agreed to that cannot be read yet.
guard case .ready(let page) = source.state else { fatalError("no page") }
let desk = Desk()
desk.page = page
/// Whether somebody who starts this for the first time is shown around.
func isShown() -> Bool {
    UserDefaults.standard.removeObject(forKey: "guide")
    return Guide(desk: Desk(), used: false, isPhone: false).isOn
}
UserDefaults.standard.set(["de"], forKey: "AppleLanguages") // the system's own choice for this app, before it is ever opened
Preferences.moveLanguage()
said["a language of the system"] = isShown()
Store.colours = ["openai": "#123456"]
said["colours of their own"] = !isShown()
UserDefaults(suiteName: Store.group)?.removeObject(forKey: "colours")
said["none"] = isShown()
UserDefaults.standard.set("fr", forKey: "language") // as up to 2.3
Preferences.moveLanguage()
said["a language from before"] = !isShown() && UserDefaults.standard.string(forKey: "language") == nil && UserDefaults.standard.persistentDomain(forName: Bundle.main.bundleIdentifier!)?["AppleLanguages"] as? [String] == ["fr"]
Preferences.moveLanguage()
said["also the next time"] = !isShown()
UserDefaults.standard.removeObject(forKey: "used")
UserDefaults.standard.removeObject(forKey: "guide")
let guide = Guide(desk: desk, used: false, isPhone: false)
said["is new"] = guide.step == .hello && UserDefaults.standard.string(forKey: "guide") == "new"
var begun = 0, phase = Guide.Answer.waiting(nil)
guide.begin = { _ in begun += 1; return true }
guide.source = { phase }
guide.start()
guide.example()
guide.finish(.skipped)
said["not before it can be read"] = guide.step == .hello && guide.isOn && begun == 0
/// The buttons somebody hears of who does not see them, and whether these say that they can be pressed.
func buttons(_ x: AnyObject, _ depth: Int = 0) -> [(name: String, isOn: Bool)] {
    let get = { (key: String, name: String) in x.responds(to: Selector((name))) ? x.value(forKey: key) : nil }
    let mine = get("accessibilityRole", "accessibilityRole") as? String == "AXButton" ? [(get("accessibilityLabel", "accessibilityLabel") as? String ?? "", get("accessibilityEnabled", "isAccessibilityEnabled") as? Bool ?? false)] : []
    return mine + (depth > 40 ? [] : (get("accessibilityChildren", "accessibilityChildren") as? [AnyObject] ?? []).flatMap { buttons($0, depth + 1) })
}
NSApp.accessibilitySetValue(true, forAttribute: NSAccessibility.Attribute(rawValue: "AXEnhancedUserInterface")) // as when somebody listens
let hall = NSWindow(contentRect: NSRect(x: -20_000, y: -20_000, width: 900, height: 700), styleMask: [.borderless], backing: .buffered, defer: false)
hall.isReleasedWhenClosed = false
hall.contentView = NSHostingView(rootView: GuideView(guide: guide).environment(desk).frame(width: 900, height: 700))
hall.orderFrontRegardless()
var heard: [String: Set<Bool>] = [:], wrong = 0
for _ in 0..<150 {
    try? await Task.sleep(for: .milliseconds(20))
    for x in buttons(hall.contentView!) {
        heard[x.name, default: []].insert(x.isOn)
        if x.isOn, !guide.isReadable { wrong += 1 }
    }
}
said["buttons"] = heard.mapValues { $0.map { $0 ? "can" : "cannot" }.sorted() }
said["wrong"] = wrong
hall.orderOut(nil)
hall.contentView = nil
guide.isReadable = true
guide.start()
said["then it can"] = guide.step == .counting && begun == 1

// Until there is a number it says what is being done, to the eye and to the ear.
func texts(_ x: AnyObject, _ depth: Int = 0) -> [String] {
    let get = { (key: String) in x.responds(to: Selector((key))) ? x.value(forKey: key) : nil }
    return [get("accessibilityLabel"), get("accessibilityValue")].compactMap { $0 as? String } + (depth > 40 ? [] : (get("accessibilityChildren") as? [AnyObject] ?? []).flatMap { texts($0, depth + 1) })
}
func hears(_ wanted: String) async -> Bool { await comes(3) { texts(hall.contentView!).contains(wanted) } && !texts(hall.contentView!).contains { $0.hasPrefix("0") } }
hall.contentView = NSHostingView(rootView: GuideView(guide: guide).environment(desk).frame(width: 900, height: 700))
hall.orderFrontRegardless()
var early = Progress(calls: 0, tools: [])
(early.reading, early.first, early.tool) = (true, true, "")
said["says that it starts"] = await hears("Preparing…")
phase = .waiting(early)
said["says that it looks"] = await hears("Looking for logs…")
early.tool = "Codex"
phase = .waiting(early)
said["says what it reads"] = await hears("Reading Codex logs…")
var under = Progress(calls: 2, tools: [Progress.Tool(id: "gone", name: "Gone", provider: "", calls: 2)])
(under.reading, under.first) = (true, true)
phase = .waiting(under)
said["on the way"] = await comes { guide.tools.map(\\.name) == ["Gone"] }
said["then the number"] = await comes(3) { texts(hall.contentView!).contains("2 calls") } && !texts(hall.contentView!).contains("Reading Codex logs…")
under = Progress(calls: 1000, tools: [Progress.Tool(id: "gone", name: "Gone", provider: "", calls: 1000)])
(under.reading, under.first) = (true, true)
phase = .waiting(under)
var most = 0
for _ in 0..<75 {
    try? await Task.sleep(for: .milliseconds(20))
    for text in texts(hall.contentView!) { most = max(most, Int(text.filter(\\.isNumber)) ?? 0) }
}
said["no more than there are"] = most == 1000
hall.orderOut(nil)
hall.contentView = nil
said["elsewhere"] = Progress.doing(nil, isElsewhere: true) == "Connecting…"
phase = .there
said["days"] = await comes { guide.step == .chart } && guide.calls == 16 && !guide.tools.contains { $0.name == "Gone" }

// A phone that was ended after it had found its page.
func phone(_ page: URL?) -> (Guide, Desk) {
    UserDefaults.standard.set("begun", forKey: "guide")
    let desk = Desk()
    desk.page = page
    return (Guide(desk: desk, used: page != nil, isPhone: true), desk)
}
let (known, knownDesk) = phone(page)
said["is asked nothing"] = known.step == .connect && known.heap == nil && known.typed == page.absoluteString
known.resume()
said["goes on"] = await comes { known.step == .chart } && known.walk?.isExample == false && knownDesk.page == page
let (lost, _) = phone(URL(string: "http://127.0.0.1:9/")!)
lost.resume()
said["asks again"] = await comes { lost.failure != nil } && lost.step == .connect && lost.typed == "http://127.0.0.1:9/" && lost.heap != nil && !lost.isBusy
let (none, _) = phone(nil)
none.resume()
said["knows none"] = none.step == .connect && none.typed == "" && none.heap != nil && !none.isBusy
lost.again(isPhone: true, isExample: false)
lost.isReadable = true
lost.start()
said["seen again, no answer"] = await comes { lost.step == .connect } && lost.failure != nil && lost.typed != ""

// The way to the menu bar, and an end on it.
let window = NSWindow(contentRect: NSRect(x: 100, y: 100, width: 300, height: 200), styleMask: .borderless, backing: .buffered, defer: true)
window.isReleasedWhenClosed = false
func leave(_ flight: Flight, landing: Bool) -> (canvas: () -> DotsCanvas?, landed: () -> Int, panel: NSWindow?) {
    let dots = Dots(), view = DotsCanvas(dots)
    view.frame = NSRect(x: 0, y: 0, width: 300, height: 200)
    window.contentView = view
    (dots.isCalm, dots.frame) = (landing, CGRect(x: 0, y: 0, width: 300, height: 200))
    dots.tick(1, passed: 1 / 60)
    let known = Set(NSApp.windows.map(ObjectIdentifier.init))
    var landed = 0
    flight.start(dots, from: view, to: NSRect(x: 400, y: 500, width: 16, height: 16), colour: .black) { landed += 1 }
    let panel = NSApp.windows.first { $0.contentView?.first(DotsCanvas.self) != nil && $0 !== window } ?? NSApp.windows.first { !known.contains(ObjectIdentifier($0)) }
    weak let canvas = panel?.contentView?.first(DotsCanvas.self)
    if landing { dots.tick(2, passed: 1 / 60); canvas?.drawn() }
    return ({ canvas }, { landed }, panel)
}
let first = Flight(), cut = autoreleasepool { leave(first, landing: false) }
said["flies"] = cut.canvas() != nil && cut.panel?.isVisible == true && cut.landed() == 0
autoreleasepool { first.stop() }
said["the icon is there"] = cut.landed() == 1
said["nothing is left"] = await comes(2) { cut.canvas() == nil } && cut.panel?.isVisible == false
let second = Flight(), late = autoreleasepool { leave(second, landing: true) }
said["lands"] = late.landed() == 1
second.stop()
try? await Task.sleep(for: .milliseconds(250))
said["no ring afterwards"] = late.panel?.isVisible == false && late.landed() == 1
let third = Flight(), whole = autoreleasepool { leave(third, landing: true) }
said["a ring otherwise"] = await comes(2) { whole.panel?.frame.width == 46 && whole.panel?.isVisible == true }
third.stop()
source.quit()

// Grey speeds are only said to be listed separately where the speed is the order.
let waiting = Sum(tokens: 1, times: [0, 0, 0, 0, 900, 1000]), timed = Sum(tokens: 1, times: [100, 1000, 900, 1, 100, 1900])
said["notes"] = [Waits(figures: [.cost, .speed], sums: [waiting, timed], by: nil).words, Waits(figures: [.cost, .speed], sums: [waiting], by: .cost).words, Waits(figures: [.cost, .speed], sums: [waiting], by: .speed).words,
                 Waits(figures: [.speed], sums: [timed], by: .speed).words, Waits(figures: [.cost], sums: [waiting], by: .cost).words].map { $0 ?? "" }
print(String(decoding: try JSONSerialization.data(withJSONObject: said), as: UTF8.self))
"""


@unittest.skipUnless(shutil.which("xcrun"), "needs Xcode")
class MacTests(unittest.TestCase):
    """All of the Mac app without its delegate, with a server that does what it is told."""

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            app, plan = Path(folder, "Say.app/Contents"), Path(folder, "plan.json")
            (app / "MacOS").mkdir(parents=True)
            (app / "Resources/python/bin").mkdir(parents=True)
            (app / "Resources/tally").mkdir()
            (app / "Resources/python/bin/python3").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
            (app / "Resources/python/bin/python3").chmod(0o755)
            (app / "Resources/tally/server.py").write_text(SERVER)
            (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": own_name(cls.addClassCleanup), "CFBundleExecutable": "Say", "LSBackgroundOnly": True,
                                                                "TallyGroup": f"{folder}/shared"}))
            Path(folder, "main.swift").write_text(MAC)
            store = (ROOT / "shared/Store.swift").read_text()
            assert store.count(FOLDER) == 1
            Path(folder, "Store.swift").write_text(store.replace(FOLDER, f"Optional(URL(filePath: {json.dumps(folder)}))"))
            files = [p for part in ("app", "shared", "mac") for p in sorted((ROOT / part).glob("*.swift")) if p.name not in ("main.swift", "Store.swift")]
            made = subprocess.run(["xcrun", "swiftc", "-j4", "-suppress-warnings", "-swift-version", "6", "-default-isolation", "MainActor", "-target", platform.machine() + "-apple-macos15.0", f"{folder}/main.swift", f"{folder}/Store.swift", *files, "-o", app / "MacOS/Say"], capture_output=True, text=True)
            if made.returncode:
                raise AssertionError(made.stderr)
            ports = [str(port) for port in own_ports(4)]
            # As in the App Store, so that the home folder would have to be asked for: it never is given here.
            run = subprocess.run([app / "MacOS/Say", json.dumps(overview(MONTH)), "-AppleLanguages", "(en)"], capture_output=True, text=True, timeout=120,
                                 env={**os.environ, "HOME": folder, "CFFIXED_USER_HOME": folder, "PLAN": str(plan), "PORTS": " ".join(ports), "APP_SANDBOX_CONTAINER_ID": "test"})
            if run.returncode:
                raise AssertionError(run.stderr)
            cls.ports = ports
            cls.said, cls.starts = json.loads(run.stdout), [json.loads(line) for line in Path(f"{plan}.starts").read_text().splitlines()]

    def holds(self, *names):
        self.assertEqual({name: self.said.get(name) for name in names if self.said.get(name) is not True}, {})

    def test_a_server_that_ends_is_not_ready(self):
        self.holds("is followed", "no answer is no end", "ends", "never ready", "starts anew", "is ready")

    def test_a_server_is_given_up_only_when_it_is_silent(self):
        """Not after a sleep, nor after a question that took long."""
        self.holds("the first one after a while", "an answer begins anew", "silent for too long", "and once more")

    def test_who_had_the_app_before_is_not_shown_around(self):
        self.holds("a language of the system", "colours of their own", "none", "a language from before", "also the next time")
        start = (ROOT / "mac/main.swift").read_text()
        self.assertLess(start.index("Preferences.moveLanguage()"), start.index("AppDelegate()"))  # or nobody would know of it any more

    def test_a_button_that_does_nothing_yet_says_so(self):
        self.assertEqual(self.said["wrong"], 0)
        self.assertEqual(self.said["buttons"], dict.fromkeys(("Start Counting", "View Example Data", "Skip"), ["can", "cannot"]))

    def test_what_is_said_of_grey_speeds(self):
        self.assertEqual(self.said["notes"], ["speed.grey", "speed.grey", "speed.waits", "", ""])

    def test_the_server_listens_on_this_mac_only(self):
        self.assertTrue(self.starts)
        for words in self.starts:
            self.assertEqual(words[words.index("--host") + 1], "127.0.0.1")
            self.assertIn(words[words.index("--port") + 1], self.ports)  # and here on none of the app's own

    def test_seen_again_nothing_that_was_picked_is_lost(self):
        self.holds("again", "again, example", "again, after an end", "again, it comes", "again, elsewhere", "folder not given", "again, not given")

    def test_nothing_is_agreed_to_before_it_can_be_read(self):
        self.holds("is new", "not before it can be read", "then it can")

    def test_there_is_no_0_that_stands_still(self):
        self.holds("says that it starts", "says that it looks", "says what it reads", "then the number", "elsewhere")

    def test_a_number_on_its_way_does_not_go_too_far(self):
        self.holds("no more than there are")

    def test_a_tool_that_is_gone_holds_nothing_up(self):
        self.holds("on the way", "days")

    def test_a_phone_goes_on_with_its_page(self):
        self.holds("is asked nothing", "goes on", "asks again", "knows none", "seen again, no answer")

    def test_an_end_on_the_way_to_the_menu_bar(self):
        self.holds("flies", "the icon is there", "nothing is left", "lands", "no ring afterwards", "a ring otherwise")


if __name__ == "__main__":
    unittest.main()
