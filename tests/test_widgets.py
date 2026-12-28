"""What the widgets do by themselves: their own Swift files, compiled into a small program."""

import json
import plistlib
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDER = "group.isEmpty ? nil : FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group)"
CODE = """
import Foundation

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

let good = Data(glance([day("2026-12-28")]).utf8) // the answers of a server that fails, of one that is not Tally, and twice the numbers
var kept: [Bool?] = [Store.keep(Data()), Store.keep(Data("<html>".utf8)), Store.keep(good), Store.keep(good)]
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
    def test_widgets(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        server.asked = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as folder:
            store = (ROOT / "shared/Store.swift").read_text()
            self.assertIn(FOLDER, store)
            Path(folder, "Store.swift").write_text(store.replace(FOLDER, f"Optional(URL(filePath: {json.dumps(folder)}))"))
            Path(folder, "main.swift").write_text(CODE)
            Path(folder, "Info.plist").write_bytes(plistlib.dumps({"TallyAddress": f"http://127.0.0.1:{server.server_port}/"}))
            shared = [p for p in (ROOT / "shared").glob("*.swift") if p.name != "Store.swift"]
            made = subprocess.run(["xcrun", "swiftc", "-swift-version", "6", f"{folder}/main.swift", f"{folder}/Store.swift", *shared, "-o", f"{folder}/say"], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            said = json.loads(subprocess.run([f"{folder}/say"], capture_output=True, text=True, check=True).stdout)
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
