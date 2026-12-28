"""What the apps make of the server's answers: their own Swift files, compiled into a small program."""

import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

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

func prices(_ texts: [String]) -> [[Double]] { ["en", "de"].map { language in texts.map { Numbers(language: language).price($0) ?? -1 } } }
let english = Numbers(language: "en")
var bar = overview! // one company with a price, and one without
bar.by_model[1].who.provider = "google"
bar.by_model[1].who.providers = ["Google"]
(bar.buckets[0].by_model["c"], bar.buckets[0].cost_by_model["c"], bar.buckets[0].parts_by_model["c"]) = (5, 0, [1, 5, 0, 0, 0, 1])

// What the first page showed before 2.5, and what is kept since.
let domain = "tally-test-\\(UUID().uuidString)", store = UserDefaults(suiteName: domain)!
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

let said: [String: Any] = [
    "firsts": firsts, "details": Shown().details.map(\\.id),
    "refused": isRefused, "taken": taken, "bar": Plot(bar, .cost, of: bar.by_model).said(0),
    "signs": prices(["+1,234", "+1.234", "1e3", "1.2.3", ".5", "12."]),
    "groups": prices(["1,234", "1.234", "12,5", "12.5", "0.075", "0,075", "0.125", "1234.567", "1.234,5", "1,234.5", "1.234.567"]),
    "digits": prices(["１２.５", "１２．５", "１２，５", "١٢٫٥", "٠٫٠٧٥", "१२.५", "１，２３４", "½", "五", "②"]),
    "untouched": [("0", 0.000_000_4), ("0.0", 0.000_000_4), ("3", 0.000_000_4), ("1.234568", 1.234_567_8), ("", nil), ("2", nil)].map { english.price($0.0, was: $0.1) ?? -1 },
    "kept": isKept,
    "models": overview?.by_model.map(\\.id) ?? [], "sessions": overview?.by_session.count ?? -1, "calls": calls[0].rows.map(\\.id), "speed": speed ?? false,
    "pages": calls.map { [$0.next ?? 0, $0.isCapped ? 1 : 0] },
    "speeds": calls[0].rows.map { $0.speed(in: overview) ?? 0 }, "unknown": calls[0].rows.map { $0.speed(in: nil) ?? 0 },
    "limits": overview?.limits?.count ?? -1, "glance": glance.map { "\\($0.limits?.count ?? -1) \\($0.limits?.first?.windows.count ?? -1) \\($0.days.count)" } ?? "none",
    "nameless": nameless,
    "nothing": read(Snapshot.self, "{}") == nil,
    "day": [day?.day, day?.time], "days": ["zh-Hans", "zh-Hant", "ja", "ko"].map { Numbers(language: $0).days("2026-12-05", "2026-12-28") },
    "clocks": [fixed] + seasons, "units": units, "paid": [Figure.cost.show(paid)?.whole ?? "", Figure.cost.show(Sum())?.whole ?? ""], "mixed": mixed ?? [],
    "parts": overview?.totals.cost_parts ?? [:], "typed": ["2.5", "2,5", "0", "", "x", "nan", "-1", "1.234.5"].map { numbers.price($0) ?? -1 },
    "again": ["en", "de"].map { let n = Numbers(language: $0); return n.price(n.typed(1234.5)) ?? -1 },
    "ranks": ranks, "url": url.absoluteString, "away": away?.count ?? -1, "races": races,
]
print(String(decoding: try JSONSerialization.data(withJSONObject: said), as: UTF8.self))
"""


class Server(BaseHTTPRequestHandler):
    """A login page for the widgets' question: it leads to another address, which answers with anything. And a Tally that
    holds back its answer to the first of two questions until it has answered the second."""

    def do_POST(self):
        self.server.asked.append(self.path)
        self.say(200, {})

    def do_GET(self):
        self.server.asked.append(self.path)
        url = urlsplit(self.path)
        items = {key: values[0] for key, values in parse_qs(url.query).items()}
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

    def test_the_widgets_lead_to_pages(self):
        pages = re.search(r"enum Page: .*?\n    case (.*?)\n", (ROOT / "app/Screen.swift").read_text(), re.S)[1].split(", ")
        links = re.findall(r'"tally://(\w+)"', (ROOT / "widgets/Widgets.swift").read_text())
        self.assertEqual(links, ["limits", "overview"])
        self.assertLessEqual(set(links), set(pages))
        for file in ("mac/Info.plist", "ios/project.yml"):  # who has the address opens the app
            self.assertRegex((ROOT / file).read_text(), r"CFBundleURLSchemes\W[^\n]*\btally\b", file)

    def test_answers(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        server.held, server.lock, server.asked = {}, threading.Lock(), []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as folder:
            shared = sorted((ROOT / "shared").glob("*.swift"))
            app = [ROOT / "app" / f"{name}.swift" for name in ("Data", "Desk", "Format", "Figures")]
            swiftc = ["xcrun", "swiftc", "-swift-version", "6"]
            making = []
            for name, code, files, more in (("app", APP, app + shared, ["-default-isolation", "MainActor"]), ("widget", WIDGET, shared, [])):
                Path(folder, name).mkdir()
                Path(folder, name, "main.swift").write_text(code)
                making.append(subprocess.Popen([*swiftc, *more, f"{folder}/{name}/main.swift", *files, "-o", f"{folder}/{name}/say"], stderr=subprocess.PIPE, text=True))
            for made in making:
                errors = made.communicate()[1]
                self.assertEqual(made.returncode, 0, errors)
            run = lambda name, *args: subprocess.run([f"{folder}/{name}/say", *args], capture_output=True, text=True, check=True).stdout
            answers = [json.dumps(x) for x in ANSWERS.values()]
            said = json.loads(run("app", *answers, f"http://127.0.0.1:{server.server_port}/", *(json.dumps(x) for x in NAMELESS), "-AppleLanguages", "(zh-Hans-AU)"))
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
        with self.subTest("only the answer that is kept says so"):
            self.assertEqual(said["taken"], [["not", "taken"], ["not", "taken"], ["not", "not"]])
        with self.subTest("the first page starts with little, also where everything was on it before"):
            figures, parts = ["tokens", "cost", "speed", "first", "calls", "hit", "output"], ["chart", "limits", "models", "machines", "tools"]
            self.assertEqual(said["firsts"], [[figures[:2], ["chart"], figures[:2], ["tokens", "grouped"]], [figures[:2], ["chart"], figures[:2], ["tokens", "flat"]], [figures, parts, figures, ["tokens", "flat"]]])
            self.assertEqual(said["details"], figures[:4])  # the pages behind it leave nothing out
        with self.subTest("a question is not sent to an address it was not put to"):
            self.assertEqual([path for path in server.asked if path.startswith("/other/") and "secret" in path], [])
            self.assertEqual((said["refused"], [path for path in server.asked if "api/prices" in path]), (True, []))
        with self.subTest("every question once, and first the one that is looked at"):
            start = next(i for i, path in enumerate(server.asked) if "device=once" in path)
            ranges = [parse_qs(urlsplit(path).query)["range"][0] for path in server.asked if "device=once" in path]
            self.assertEqual(ranges, ["24h", "today", "7d", "30d"])
            self.assertEqual(sum(path.startswith("/api/config") for path in server.asked[max(0, start - 1):]), 1)
            self.assertTrue(said["kept"])
        with self.subTest("speed with the waiting in it only where nothing else is known"):
            self.assertEqual(said["speeds"], [0, 10, 20, 10])
            self.assertEqual(said["unknown"], [0, 0, 20, 0])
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
            self.assertEqual(said["again"], [1234.5, 1234.5])
        with self.subTest("a sign that may group thousands is not guessed at"):  # in English, in German
            self.assertEqual(said["groups"], [[-1, 1.234, 12.5, 12.5, 0.075, 0.075, 0.125, 1234.567, -1, -1, -1],
                                              [1.234, -1, 12.5, 12.5, 0.075, 0.075, 0.125, 1234.567, -1, -1, -1]])
        with self.subTest("a bar is read as its tip shows it"):
            self.assertEqual(said["bar"], "OpenAI $1.50listGoogle cost.nonelisttotal $1.50+")
        with self.subTest("a price is a number and nothing else"):
            self.assertEqual(said["signs"], [[-1, -1, -1, -1, 0.5, 12]] * 2)
        with self.subTest("the digits of other keyboards"):
            self.assertEqual(said["digits"], [[12.5, 12.5, 12.5, 12.5, 0.075, 12.5, -1, -1, -1, -1],
                                              [12.5, 12.5, 12.5, 12.5, 0.075, 12.5, 1.234, -1, -1, -1]])
        with self.subTest("a price nobody has touched stays as it was"):
            self.assertEqual(said["untouched"], [0.000_000_4, 0, 3, 1.234_567_8, -1, 2])
        with self.subTest("a speed with the waiting in it is only ranked against others like it"):
            self.assertEqual(said["ranks"], [[100, 10, 900, 20, -1], [10, 100, 20, 900, -1]])
        self.assertEqual(said["url"], "https://tally.example/api/calls?q=C%2B%2B%20%26%20100%25")
        self.assertEqual(said["away"], 0)  # an answer from elsewhere is none


if __name__ == "__main__":
    unittest.main()
