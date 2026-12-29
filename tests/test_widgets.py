"""What the widgets do by themselves: their own Swift files, compiled into a small program."""

import json
import platform
import plistlib
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.own_prefs import own_name

ROOT = Path(__file__).resolve().parents[1]
FOLDER = "group.isEmpty ? nil : FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group)"
HOLD = "let old = read()"
# Between what was there and what is written, another process may write.
PAUSE = """
        if CommandLine.arguments.count > 2, CommandLine.arguments[2].hasPrefix("/") {
            FileManager.default.createFile(atPath: CommandLine.arguments[2] + "/waits", contents: nil)
            for _ in 0..<1000 where !FileManager.default.fileExists(atPath: CommandLine.arguments[2] + "/goes-on") { usleep(10_000) }
        }
"""
CODE = """
import SwiftUI

if CommandLine.arguments.last == "mac" { // no address at all: the app says whose numbers it leaves here
    let good = Data(#"{"generated_at":5,"midnight":9,"limits":[],"days":[]}"#.utf8)
    Store.belongs(to: URL(string: "https://one.example/")!)
    let isKept = Store.keep(good) == true && Store.read()?.from == "https://one.example/"
    Store.belongs(to: nil)
    print(Store.address == nil, isKept, Store.read() == nil && Store.keep(good) == true && Store.read()?.from == "here")
    UserDefaults(suiteName: Store.group)?.removeObject(forKey: "from")
    exit(0)
}
if CommandLine.arguments.last == "back" { // to the address this copy was built for
    Store.address = nil
    exit(0)
}
if CommandLine.arguments.last == "picks" { // another address, and nothing of it is there yet
    Store.address = URL(string: "https://two.example/")
    exit(0)
}
if CommandLine.arguments.count > 1 { // another process: writes what was made at that time, and says what is there then
    if CommandLine.arguments.last == "moves" { Store.address = URL(string: "https://two.example/") }
    let kept = Store.keep(Data(#"{"generated_at":\\#(CommandLine.arguments[1]),"midnight":9,"limits":[],"days":[]}"#.utf8))
    print(Store.read().map { Int($0.generated_at) } ?? 0, kept.map { "\\($0)" } ?? "failed")
    exit(0)
}
let hour = 3_600_000.0, now = 1_798_459_200_000.0
func plan(_ provider: String, _ name: String, _ plan: String = "", _ hours: Double = 100) -> Snapshot.Plan {
    .init(provider: provider, name: name, plan: plan, at: now, windows: [.init(scope: "", minutes: 10_080, used: 50, resets: now + hours * hour)])
}
func show(_ plans: [Snapshot.Plan]) -> Snapshot { .init(generated_at: now, midnight: now + 5 * hour, limits: plans, days: []) }
let plans = show([plan("google", "Antigravity"), plan("google", "Gemini"), plan("openai", "Codex", "Pro"), plan("openai", "Codex", "Pro")]).plans(at: now)
let later = show([plan("google", "Gemini"), plan("openai", "Codex", "Pro")]).plans(at: now)
// As the widgets compute the time of an entry.
func entries(_ snapshot: Snapshot, _ plans: Bool, from: Double = now) -> [Double] { snapshot.moments(from: from, of: plans).map { Date(timeIntervalSince1970: $0 / 1000).timeIntervalSince1970 * 1000 } }
let near = show([plan("openai", "Codex", "", 2.3), plan("anthropic", "Claude", "", 90)]), limits = entries(near, true), usage = entries(near, false)
let left = limits.map { time in near.plans(at: time)[0].first.left }
var said: [String: Any] = [
    "mixed": show([plan("openai", "Codex", "Plus"), plan("openai", "Codex", "Pro"), plan("openai", "Codex", "Pro"), plan("xai", "Grok"), plan("xai", "Grok")]).plans(at: now).map { "\\($0.name) | \\($0.whole)" },
    "names": plans.map(\\.name), "ids": plans.map(\\.id), "one": later.map(\\.id),
    "old": ["google", "google  2", "openai Pro", "openai Pro 2", "openai Codex Pro 2", "xai"].map { Snapshot.chosen($0, of: plans)?.name ?? "" },
    "usage": usage.map { (($0 - now) / hour * 10).rounded() / 10 }, "over": usage.map { $0 >= near.midnight }, "aged": usage.map { near.generated_at < $0 - 86_400_000 },
    "count": limits.count, "sorted": limits == limits.sorted(), "last": (limits.last! - now) / hour,
    "reset": zip(limits, left).allSatisfy { ($0 >= now + 2.3 * hour) == ($1 == 100) }, "soon": limits.contains { abs($0 - now - 2.3 * hour) < 2000 },
    "past": entries(near, true, from: now + 30 * hour).count,
    "pages": ["HTTPS://Tally.Example:443/#view=calls", "tally.example", "https://tally.example:8452", "http://LOCALHOST:80", "http://127.0.0.1:8798/x?y", "https://tally.example:0", "http://tally.example", "https://a:b@tally.example"].map { pageAddress($0)?.absoluteString ?? "" },
]
func week(_ used: Double, _ left: Double, _ ago: Double) -> Snapshot.Plan {
    .init(provider: "openai", name: "Codex", plan: "", at: now - ago * hour, windows: [.init(scope: "", minutes: 10_080, used: used, resets: now + left * hour)])
}
// One that was read long ago comes after all others, and no time is said for it.
let ghost = week(45, 128.3, 14.3), aged = show([ghost, week(5, 90, 0)]).plans(at: now)
said["aged first"] = [aged.min(by: Snapshot.Plan.sooner)!.name] + aged.map { "\\($0.isOld)" }
said["aged out"] = [week(45, 128.3, 0.9), ghost].map { $0.windows[0].out(read: $0.at, now: now) < .infinity }
var mixed = week(10, 4, 0)
mixed.windows = [.init(scope: "", minutes: 300, used: 10, resets: now + 4 * hour), .init(scope: "", minutes: 10_080, used: 50, resets: now + 150 * hour, at: now - 3 * hour)]
let mix = show([mixed, week(5, 90, 0)]).plans(at: now)
said["mixed ages"] = ["\\(mix[0].isOld)", "\\(mix[0].read(mix[0].first) == now - 3 * hour)", mix.min(by: Snapshot.Plan.sooner)!.name]
async let a = Store.newest(), b = Store.newest(), c = Store.newest()
let first = await [a, b, c].compactMap { $0?.generated_at }
said["asked"] = [first.count, await Store.newest() == nil ? 0 : 1]

func read(_ text: String) -> Snapshot { try! JSONDecoder().decode(Snapshot.self, from: Data(text.utf8)) }
func day(_ key: String, _ cost: String = "1") -> String { #"{"key":"\\#(key)","cost":{"openai":\\#(cost)},"tokens":{}}"# }
func glance(_ days: [String], _ limits: String = "[]") -> String { #"{"generated_at":5,"midnight":6,"limits":\\#(limits),"days":[\\#(days.joined(separator: ","))]}"# }
// Nothing of the first and of the last row can be read, of another only its key, of the next no key.
let broken = read(glance(["null", day("2026-12-31", "2"), day("2027-01-01", "null"), #"{"cost":{"openai":3},"tokens":{}}"#, "null"])).days
said["days"] = broken.map(\\.key)
said["costs"] = broken.map { $0.cost["openai"] ?? 0 }
said["unknown"] = read(glance(["null", "{}"])).days.count
func limit(_ name: String, _ windows: String) -> String { #"{"provider":"openai","name":"\\#(name)","plan":"","at":1,"windows":\\#(windows)}"# }
let empty = [limit("Unread", "[null]"), limit("None", "[]"), limit("Codex", #"[{"scope":"","minutes":60,"used":40}]"#)]
said["twin"] = read(glance([], "[\\(limit("Codex", "[null]")),\\(limit("Codex", #"[{"scope":"","minutes":60,"used":40}]"#))]")).plans(at: 0).map(\\.id)
said["february"] = read(glance([day("2026-02-30"), day("2026-12-31")])).days.map(\\.key)
said["readable"] = read(glance([], "[\\(empty.joined(separator: ","))]")).plans(at: 0).map(\\.name)

// Which plan a widget shows: the first, then the second one of two that look the same, and what is left of whom.
func seated(_ seat: Int?, _ used: Double, _ hours: Double, plan: String = "Pro") -> Snapshot.Plan {
    .init(provider: "openai", name: "Codex", plan: plan, at: now, windows: [.init(scope: "", minutes: 300, used: 0, resets: now + 2 * hour), .init(scope: "", minutes: 10_080, used: used, resets: now + hours * hour)], seat: seat)
}
func find(_ pins: [String?], _ plans: [Snapshot.Plan]) -> [Int] {
    pins.map { pin in pin.flatMap { Snapshot.chosen($0, of: show(plans).plans(at: now)) }.map { Int($0.windows[1].used) } ?? -1 }
}
func pins(_ plans: [Snapshot.Plan]) -> [String?] { show(plans).plans(at: now).map(\\.pin) }
let (a1, a2) = (seated(1, 10, 110), seated(2, 80, 130)), (b1, b2) = (seated(nil, 10, 110), seated(nil, 80, 130))
let week2 = 7 * 24.0, old = ["openai Codex Pro", "openai Codex Pro 2"]
var chosen: [String: [[Int]]] = [:]
for (name, one, two) in [("seats", a1, a2), ("times", b1, b2)] {
    let kept = pins([one, two])
    chosen[name] = [[one, two], [two, one], [one], [two], []].map { find(kept, $0) }
    chosen["before, " + name] = [[one, two], [one], [two]].map { find(old, $0) }
}
chosen["another week"] = [find(pins([a1, a2]), [seated(1, 11, 115), seated(2, 81, 120)]), find(pins([a1, a2]), [seated(2, 81, 120)]), find(pins([b1, b2]), [seated(nil, 11, 115), seated(nil, 81, 120)])]
// Two machines, each with one account of its own; and one that has not started its week, beside another one.
chosen["same seat"] = { let two = [a1, seated(1, 80, 130)]; return [find(pins(two), two), find(pins(two), [two[1]]), find(old, two)] }()
var idle = b2
idle.windows[1].resets = nil
chosen["idle"] = [find(pins([b1, idle]), [b1, idle]), find(pins([b1, idle]), [b1])]
// The only one there is stays the one, with another week, another seat or none. It is not another one's when there are two.
let alone = pins([seated(1, 10, 110)])
chosen["alone"] = [[seated(1, 11, 115)], [seated(nil, 11, 115)], [seated(2, 10, 110)], [a1, a2], [seated(2, 80, 130)]].map { find(alone, $0) }
chosen["alone, no seat"] = [[seated(nil, 11, 115)], [seated(1, 11, 115)], [b1, b2], [b2, seated(nil, 11, 115)]].map { find(pins([b1]), $0) }
// The account before it has another plan, and is not heard of any more.
let mixedPlans = [seated(1, 5, 60, plan: "Plus"), a2]
chosen["another plan"] = [find(pins(mixedPlans), mixedPlans), find(pins(mixedPlans), [a2]), find(["openai Codex Plus", "openai Codex Pro"], mixedPlans)]
// Three of them, and the first is not heard of any more: nobody knows which was the second one. When the last one is gone that is
// known, and whoever has only one sees it. The oldest widgets counted all the tools of a company.
let three = [seated(1, 5, 60, plan: "Plus"), seated(2, 80, 130), seated(3, 60, 20)], oldest = ["openai Pro", "openai Pro 2"]
chosen["a gap"] = [three, Array(three.dropFirst()), Array(three.dropLast()), [three[2]]].map { find(old + oldest, $0) }
let twoTools = [plan("openai", "Other", "Pro", 10), three[1], three[2]].map { var x = $0; if x.name == "Other" { x.seat = 2; x.windows.append(x.windows[0]) }; return x }
chosen["a gap in another tool"] = [find(["openai Pro 2", "openai Pro 3"], [twoTools[0], seated(1, 80, 130), seated(2, 60, 20)])]
// All of them start their week at another time, and the second one when the first one did: its seat says one, the time another.
let moved = [seated(1, 10, 110), seated(2, 80, 130), seated(3, 60, 20)]
chosen["all moved"] = [find(pins(moved), [seated(1, 12, 50), seated(2, 85, 110), seated(3, 60, 40)])]
said["chosen"] = chosen
said["called"] = [Snapshot.called(pins([a1])[0]!), Snapshot.called("google"), Snapshot.called(old[1])]
said["seat"] = read(glance([], #"[{"provider":"openai","name":"Codex","plan":"","at":1,"seat":2,"windows":[]}]"#)).limits![0].seat ?? 0

// What was paid, where some or all of it has no price. A server up to 2.7 does not say how much that is.
let priced = read(glance([day("2026-12-30"), #"{"key":"2026-12-31","cost":{"openai":1},"tokens":{},"unpriced":7}"#])).days
said["unpriced"] = priced.map(\\.unpriced)
said["money"] = [Words.cost(1.5, unpriced: 0), Words.cost(1.5, unpriced: 7), Words.cost(0, unpriced: 7), Words.cost(0, unpriced: 0)]

let good = Data(glance([day("2026-12-28")]).utf8) // the answers of a server that fails, of one that is not Tally, and twice the numbers
var kept: [Bool?] = [Store.keep(Data()), Store.keep(Data("<html>".utf8)), Store.keep(good), Store.keep(good)]
// Whose numbers they are is kept with them.
let theirs = Data(glance([day("2026-12-28")]).replacing(#""generated_at":5"#, with: #""generated_at":99,"from":"https://other.example/""#).utf8)
let late = Store.keep(theirs, of: "https://other.example/"), stays = Store.read()?.generated_at
try theirs.write(to: Store.folder!.appending(path: "glance.json"))
said["other"] = ["\\(late == nil)", "\\(stays == 5)", "\\(Store.read() == nil)", "\\(Store.keep(good) == true)", "\\(Store.read()?.generated_at == 5)"]
// The app is ended after the address has been written down, and before it is said that the numbers are another page's.
let defaults = UserDefaults(suiteName: Store.group)!, (one, two) = ("https://one.example/", "https://two.example/")
Store.address = URL(string: one)
let isOne = Store.keep(good) == true && Store.read()?.from == one
defaults.set(two, forKey: "address")
said["ended"] = [isOne, Store.read() == nil, Store.keep(good, of: one) == nil, Store.keep(good, of: two) == true, Store.read()?.from == two]
// The address is taken away: the one this copy was built for goes on.
Store.address = nil
let built = Store.address!.absoluteString
said["cleared"] = [Store.read() == nil, Store.keep(good, of: built) == true, Store.read()?.from == built]
// Up to 2.7.1 the numbers did not say whose they are.
Store.address = URL(string: one)
try good.write(to: Store.folder!.appending(path: "glance.json"))
let isRead = Store.read() != nil
defaults.set(two, forKey: "address")
said["unsigned"] = [isRead, Store.read() == nil]
(defaults.removeObject(forKey: "address"), defaults.removeObject(forKey: "from"))

// What one that was ended has left is taken away after an hour, and not what another one is just writing.
func names() -> [String] { try! FileManager.default.contentsOfDirectory(atPath: Store.folder!.path).filter { $0.hasPrefix("glance-") }.sorted() }
for (name, ago) in [("glance-old.json", 7200.0), ("glance-young.json", 60)] {
    try good.write(to: Store.folder!.appending(path: name))
    try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: -ago)], ofItemAtPath: Store.folder!.appending(path: name).path)
}
_ = Store.keep(good)
var residue = [names()]
try? FileManager.default.removeItem(at: Store.folder!.appending(path: "glance-old.json"))
try FileManager.default.removeItem(at: Store.folder!.appending(path: "glance-young.json"))
// The disk is full in the middle of it.
signal(SIGXFSZ, SIG_IGN)
var most = rlimit()
getrlimit(RLIMIT_FSIZE, &most)
var little = rlimit(rlim_cur: 10, rlim_max: most.rlim_max)
setrlimit(RLIMIT_FSIZE, &little)
let isFull = Store.keep(good) == nil
setrlimit(RLIMIT_FSIZE, &most)
residue.append(names() + (isFull ? [] : ["written"]))
said["left"] = residue

// The whole of a sum can be read, in the small widget and in the wide one.
var cut: [String] = []
@MainActor func draws(_ cost: Double, _ style: UsageStyle, wide: Bool) {
    var days = read(glance([day("2026-12-31", "\\(cost)")])).days
    days[0].unpriced = 7
    var isCut: Bool?
    let size = wide ? CGSize(width: 329, height: 155) : CGSize(width: 155, height: 155)
    let view = Usage(days: days, style: style, measure: .cost, period: .today, wide: wide).frame(width: size.width, height: size.height)
        .onPreferenceChange(Text.LayoutKey.self) { all in
            let layouts = all.map(\\.layout)
            isCut = layouts.isEmpty ? nil : layouts.contains { $0.isTruncated }
        }
    _ = ImageRenderer(content: view).cgImage
    if isCut != false { cut.append("\\(cost) \\(style) \\(wide) \\(isCut as Any)") }
}
for cost in [12.5, 1234, 12345, 123_456, 1_234_567] { for wide in [false, true] { draws(cost, .number, wide: wide); draws(cost, .bars, wide: wide) } }
said["cut"] = cut

let place = Store.folder!.appending(path: "glance.json") // where nothing can be written any more
try FileManager.default.removeItem(at: place)
try FileManager.default.createDirectory(at: place, withIntermediateDirectories: false)
kept.append(Store.keep(good))
said["keep"] = kept.map { $0.map { $0 ? "new" : "same" } ?? "failed" }
print(String(decoding: try JSONSerialization.data(withJSONObject: said), as: UTF8.self))
"""


class Server(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.asked.append(self.path)
        time.sleep(0.3)
        data = json.dumps({"generated_at": 1, "midnight": 2, "limits": [], "days": []}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


@unittest.skipUnless(shutil.which("xcrun"), "needs Xcode")
class WidgetTests(unittest.TestCase):
    maxDiff = None

    def test_widgets(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        server.asked = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        say = own_name(self.addCleanup)
        with tempfile.TemporaryDirectory() as folder:
            store = (ROOT / "shared/Store.swift").read_text()
            self.assertEqual((store.count(FOLDER), store.count(HOLD)), (1, 1))
            Path(folder, "Store.swift").write_text(store.replace(FOLDER, f"Optional(URL(filePath: {json.dumps(folder)}))").replace(HOLD, HOLD + PAUSE))
            Path(folder, "main.swift").write_text(CODE)
            Path(folder, "Widgets.swift").write_text((ROOT / "widgets/Widgets.swift").read_text().replace("@main ", ""))
            group = f"{folder}/defaults"  # a path, so that nothing of it is kept elsewhere
            Path(folder, "Info.plist").write_bytes(plistlib.dumps({"TallyGroup": group, "TallyAddress": f"http://127.0.0.1:{server.server_port}/"}))
            shared = [p for p in (ROOT / "shared").glob("*.swift") if p.name != "Store.swift"]
            made = subprocess.run(["xcrun", "swiftc", "-swift-version", "6", "-suppress-warnings", "-target", platform.machine() + "-apple-macos15.0", f"{folder}/main.swift", f"{folder}/Store.swift", f"{folder}/Widgets.swift", ROOT / "widgets/Views.swift", *shared, "-o", f"{folder}/{say}"], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            ran = subprocess.run([f"{folder}/{say}"], capture_output=True, text=True)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            said = json.loads(ran.stdout)
            Path(folder, "glance.json").rmdir()
            self.assertEqual(sorted(p.name for p in Path(folder).glob("glance*")), [])  # nothing of it stays behind
            write = lambda *args, at=f"{folder}/{say}": subprocess.run([at, *args], capture_output=True, text=True, check=True, timeout=20).stdout.split()
            Path(folder, "mac").mkdir()
            shutil.copy(f"{folder}/{say}", f"{folder}/mac/{say}")
            Path(folder, "mac/Info.plist").write_bytes(plistlib.dumps({"TallyGroup": group}))
            mac = write("mac", at=f"{folder}/mac/{say}")
            Path(folder, "glance.json").unlink()
            with self.subTest("the app and a widget write at the same time"):
                self.assertEqual([write("1"), write("3"), write("2")], [["1", "true"], ["3", "false"], ["3", "false"]])
                for there in (True, False):  # also when nothing was there before
                    Path(folder, "glance.json").unlink()
                    for name in ("waits", "goes-on"):
                        Path(folder, name).unlink(missing_ok=True)
                    if there:
                        write("1")
                    slow = subprocess.Popen([f"{folder}/{say}", "2", folder], stdout=subprocess.PIPE, text=True)
                    until = time.monotonic() + 10
                    while not Path(folder, "waits").exists() and time.monotonic() < until:
                        time.sleep(0.01)
                    self.assertEqual(write("3")[0], "3")  # it does not wait for the other one
                    Path(folder, "goes-on").touch()
                    self.assertEqual(slow.communicate(timeout=20)[0].split(), ["3", "false"])
            with self.subTest("what is late for the address before does not take the place of the new one's"):
                for step, there, ends in (("moves", "7", ["7", "failed"]), ("picks", None, ["0", "failed"])):
                    for name in ("waits", "goes-on", "glance.json"):
                        Path(folder, name).unlink(missing_ok=True)
                    write("back")
                    write("1")
                    slow = subprocess.Popen([f"{folder}/{say}", "9", folder], stdout=subprocess.PIPE, text=True)
                    until = time.monotonic() + 10
                    while not Path(folder, "waits").exists() and time.monotonic() < until:
                        time.sleep(0.01)
                    self.assertEqual(write("7", step), [there, "true"] if there else [])
                    Path(folder, "goes-on").touch()
                    self.assertEqual((step, slow.communicate(timeout=20)[0].split()), (step, ends))
                    if there:
                        self.assertEqual(json.loads(Path(folder, "glance.json").read_text())["from"], "https://two.example/")
                    self.assertEqual(write("8", "moves"), ["8", "true" if not there else "false"])  # and it goes on
                    self.assertEqual([p.name for p in Path(folder).glob("glance-*")], [])
        with self.subTest("a widget shows the account it was set to, or none"):
            same, none = [[10, 80], [10, 80], [10, -1], [-1, 80], [-1, -1]], [-1, -1]
            self.assertEqual(said["chosen"], {
                "seats": same, "times": same,
                "before, seats": [[10, 80], [10, -1], [80, -1]],  # one alone: as for whoever only has one
                "before, times": [[10, 80], [10, -1], [80, -1]],
                "a gap": [[80, 60] * 2, none * 2, [80, -1] * 2, [60, -1] * 2],
                "a gap in another tool": [none], "all moved": [[-1, 85, 60]],
                "another week": [[11, 81], [-1, 81], none],
                "same seat": [[10, 80], [-1, 80], [10, 80]],
                "idle": [[10, -1], [10, -1]],
                "alone": [[11], [11], [10], [10], [-1]], "alone, no seat": [[11], [11], [10], [-1]],
                "another plan": [[5, 80], [-1, 80], [5, 80]]})
            self.assertEqual(said["called"], ["Codex Pro", "google", "Codex Pro 2"])
            self.assertEqual(said["seat"], 2)
        with self.subTest("what has no price is not free, and a sum without it is not all"):
            self.assertEqual(said["unpriced"], [0, 7])
            self.assertEqual(said["money"], ["$1.50", "$1.50+", "No price", "$0.00"])
        with self.subTest("the numbers of another page are not kept and not shown"):
            self.assertEqual(said["other"], ["true"] * 5)
        with self.subTest("the address says whose numbers are shown, also when the app was ended while it changed"):
            self.assertEqual((said["ended"], said["cleared"], said["unsigned"]), ([True] * 5, [True] * 3, [True] * 2))
            self.assertEqual(mac, ["true"] * 3)
        with self.subTest("nothing is left behind by one that was ended, or that had no room"):
            self.assertEqual(said["left"], [["glance-young.json"], []])
        with self.subTest("a sum is never cut off"):
            self.assertEqual(said["cut"], [])
        with self.subTest("two tools of one company are two plans"):
            self.assertEqual(said["names"], ["Antigravity", "Gemini", "Codex 1", "Codex 2"])
            self.assertEqual(said["ids"], ["google Antigravity", "google Gemini", "openai Codex Pro", "openai Codex Pro 2"])
            self.assertEqual(said["one"], ["google Gemini", "openai Codex Pro"])
        with self.subTest("accounts that look the same are counted, and the plan is said where it tells them apart"):
            self.assertEqual(said["mixed"], ["Codex Plus | Codex Plus", "Codex Pro 1 | Codex Pro 1", "Codex Pro 2 | Codex Pro 2", "Grok 1 | Grok 1", "Grok 2 | Grok 2"])
        with self.subTest("what was read long ago is not what runs out first"):
            self.assertEqual(said["aged first"], ["Codex 2", "true", "false"])
            self.assertEqual(said["aged out"], [True, False])
            self.assertEqual(said["mixed ages"], ["true", "true", "Codex 2"])  # by the window that decides
        with self.subTest("a widget from before keeps its plan"):
            self.assertEqual(said["old"], ["Antigravity", "Gemini", "Codex 1", "Codex 2", "Codex 2", ""])
        with self.subTest("midnight, a reset and the age of a day come without an answer"):
            self.assertEqual((said["usage"], said["over"], said["aged"]), ([0, 5, 24], [False, True, True], [False, False, True]))
            self.assertTrue(said["reset"] and said["soon"] and said["sorted"])
            self.assertAlmostEqual(said["last"], 24, 2)
            self.assertLess(said["count"], 40)
            self.assertEqual(said["past"], 1)
        with self.subTest("a day that cannot be read keeps its place, and no other is called today"):
            self.assertEqual(said["days"], ["2026-12-30", "2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03"])
            self.assertEqual(said["costs"], [0, 2, 0, 3, 0])
            self.assertEqual(said["unknown"], 0)
            self.assertEqual(said["february"], ["2026-12-30", "2026-12-31"])  # a day that does not exist
        with self.subTest("a plan without a window that can be read is not one with everything left"):
            self.assertEqual(said["readable"], ["Codex"])
            self.assertEqual(said["twin"], ["openai Codex 2"])  # and the other of its kind keeps its own name
        with self.subTest("an answer that is not the numbers is not the same numbers"):
            self.assertEqual(said["keep"], ["failed", "failed", "new", "same", "failed"])
        with self.subTest("an address is written in one way"):
            self.assertEqual(said["pages"], ["https://tally.example/", "https://tally.example/", "https://tally.example:8452/", "http://localhost/", "http://127.0.0.1:8798/", "", "", ""])
        with self.subTest("widgets that are drawn together, or within a minute, ask once"):
            self.assertEqual((said["asked"], server.asked), ([3, 1], ["/api/glance"]))


if __name__ == "__main__":
    unittest.main()
