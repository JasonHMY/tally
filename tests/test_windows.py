"""Two windows of the Mac app that share what was answered: its own Swift files, in windows that nobody sees."""

import json
import os
import platform
import plistlib
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tests.own_prefs import own_name

ROOT = Path(__file__).resolve().parents[1]
SUM = {"cost": 1.5, "tokens": 10, "unpriced": 0, "calls": 1, "input": 4, "cache_read": 3, "cache_write": 2, "output": 1}
CODE = """
import AppKit
import SwiftUI

precondition(NSApplication.shared.activationPolicy() == .prohibited)
let desk = Desk()
desk.page = URL(string: CommandLine.arguments[1])!
desk.span = .day
var late = ["held": false, "other": false], seen: [String: String] = [:], windows: [NSWindow] = []

struct Half: View {
    var name: String
    var body: some View {
        // The other one asks for something else, so that it has its answer sooner.
        Screen(query: desk.overview(lists: name == "held"), title: name) { (data: Overview) in
            let _ = (seen[name] = "\\(Int(data.generated_at))")
            Text(data.unit)
        }
    }
}
func open(_ name: String) { open(NavigationStack { Half(name: name) }.onPreferenceChange(Late.self) { late[name] = !$0.isEmpty }) }
func open(_ view: some View) {
    let view = view
        .environment(desk).environment(\\.isInPanel, true).environment(\\.isOnShow, true)
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 440, height: 600), styleMask: .borderless, backing: .buffered, defer: true)
    window.isReleasedWhenClosed = false
    window.contentView = NSHostingView(rootView: view)
    windows.append(window)
}
func comes(_ test: () -> Bool) async -> Bool {
    for _ in 0..<250 {
        for window in windows { window.layoutIfNeeded() }
        if test() { return true }
        try? await Task.sleep(for: .milliseconds(20))
    }
    return false
}
func release() async { _ = try? await URLSession.shared.data(from: desk.page!.appending(path: "release")) }

open("held")
var said = ["starts": await comes { seen["held"] == "24" } && !late["held"]!]
desk.span = .week
said["waits"] = await comes { late["held"]! } && seen["held"] == "24"
open("other")
said["other"] = await comes { seen["other"] == "7" }
try? await Task.sleep(for: .milliseconds(600))
said["still waits"] = late["held"]! && !late["other"]! && seen["held"] == "24"
desk.span = .day // back to what is there
said["back"] = await comes { !late["held"]! && seen["other"] == "24" }
desk.span = .week
said["again"] = await comes { late["held"]! } && !late["other"]!
await release()
said["comes"] = await comes { !late["held"]! && seen["held"] == "7" }

// Pages that lie on each other: only the one that is seen says that it waits.
struct Pages: View {
    @Bindable var sight: Sight
    var body: some View {
        NavigationStack(path: $sight.path) { OverviewPage().navigationDestination(for: Place.self) { $0.view } }.onPreferenceChange(Late.self) { sight.late = $0 }
    }
}
let sight = Sight(), overview = { desk.kept(desk.overview()) as Overview? }, sessions = { desk.kept(desk.overview(lists: true)) as Overview? }
sight.path = []
desk.span = .day
desk.device = "pages"
open(Pages(sight: sight))
said["first page"] = await comes { overview() != nil && !sight.isLate }
desk.span = .week
said["first waits"] = await comes { sight.isLate } && overview() == nil
sight.path = [.page(.sessions)]
said["second is there"] = await comes { sessions() != nil }
try? await Task.sleep(for: .milliseconds(600))
said["second does not wait"] = !sight.isLate && overview() == nil
sight.path = []
said["first still waits"] = await comes { sight.isLate } && overview() == nil
sight.path = [.page(.sessions)]
try? await Task.sleep(for: .milliseconds(600))
desk.span = .month
said["second waits"] = await comes { sight.isLate && overview() != nil } && sessions() == nil
sight.path = []
said["first has it"] = await comes { !sight.isLate }
said["unseen"] = !NSApplication.shared.isActive && windows.allSatisfy { !$0.isVisible }

// A page is asked for as often as the settings say, from the moment they are others.
desk.device = "often"
desk.span = .day
sight.path = []
said["often is there"] = await comes { overview() != nil }
func asked() async -> Int { (try? await URLSession.shared.data(from: desk.page!.appending(path: "asked"))).flatMap { Int(String(decoding: $0.0, as: UTF8.self)) } ?? -1 }
try? await Task.sleep(for: .milliseconds(1500))
let seldom = await asked()
_ = await desk.refresh(every: 1)
try? await Task.sleep(for: .milliseconds(3500))
let often = await asked() - seldom

// How often the menu bar asks: never held up by itself, and a figure is not from yesterday for longer than five minutes.
let rhythms = [30.0, 60, 90, 300, 420, 3600].map { every -> [Double] in
    let rhythm = Rhythm(every: every)
    return [rhythm.step, rhythm.step * rhythm.parts, rhythm.slack, rhythm.fresh, rhythm.old]
}

// The panel closes for whoever goes elsewhere, not for a program that takes the keys by itself: app before, app now, seconds since a key.
said["another app"] = Panel.isLeft(1, for: 2, key: 60)
said["a key, as for Spotlight"] = Panel.isLeft(1, for: 1, key: 0.1)
said["nobody did anything"] = !Panel.isLeft(1, for: 1, key: 60)

// Whose account it is: nobody says, one tool, two of them.
let names = try JSONDecoder().decode([Overview.Machine].self, from: Data(CommandLine.arguments[2].utf8)).map(name)
print(String(decoding: try JSONSerialization.data(withJSONObject: ["said": said, "names": names, "often": [seldom, often], "rhythms": rhythms]), as: UTF8.self))
"""


class Server(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        items = {key: values[0] for key, values in parse_qs(url.query).items()}
        if url.path == "/release":
            self.server.release.set()
        if url.path == "/asked":
            return self.say(self.server.often)
        if url.path == "/api/config":
            return self.config()
        self.server.often += items.get("device") == "often" and items.get("range") == "24h" and items.get("lists") == "0"
        if items.get("range") == "7d" and items.get("lists") == "1":
            self.server.release.wait(20)
        if items.get("device") == "pages" and (items.get("range"), items.get("lists")) in (("7d", "0"), ("30d", "1")):
            self.server.end.wait(20)
        self.say({"generated_at": 7 if items.get("range") == "7d" else 24, "unit": "hour", "totals": SUM})

    def do_POST(self):
        self.server.every = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["refresh"]
        self.config()

    def config(self):
        every = self.server.every
        self.say({"timezone": "UTC", "offset": "+00:00", "zones": [], "all_zones": [], "refresh": {"seconds": every, "usual": 60, "least": 1, "most": 3600, "page": every, "bar": every}})

    def say(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


@unittest.skipUnless(shutil.which("xcrun"), "needs Xcode")
class WindowTests(unittest.TestCase):
    def test_windows(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        server.release, server.end, server.often, server.every = threading.Event(), threading.Event(), 0, 60
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.release.set)
        self.addCleanup(server.end.set)
        with tempfile.TemporaryDirectory() as folder:
            app = Path(folder, "Say.app/Contents")  # only an app can say that it never comes to the front
            (app / "MacOS").mkdir(parents=True)
            (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": own_name(self.addCleanup), "CFBundleExecutable": "Say", "LSBackgroundOnly": True}))
            Path(folder, "main.swift").write_text(CODE)
            files = [p for part in ("app", "shared", "mac") for p in sorted((ROOT / part).glob("*.swift")) if p.name != "main.swift"]
            made = subprocess.run(["xcrun", "swiftc", "-j4", "-suppress-warnings", "-swift-version", "6", "-default-isolation", "MainActor", "-target", platform.machine() + "-apple-macos15.0", f"{folder}/main.swift", *files, "-o", app / "MacOS/Say"], capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, made.stderr)
            machines = [{"id": "account", "label": "", "state": "account", **more} for more in ({}, {"agents": ["GrokBot"]}, {"agents": ["Cursor", "GrokBot"]})]
            run = subprocess.run([app / "MacOS/Say", f"http://127.0.0.1:{server.server_port}/", json.dumps(machines), "-AppleLanguages", "(en)"],
                                 capture_output=True, text=True, timeout=90, env={**os.environ, "HOME": folder, "CFFIXED_USER_HOME": folder})
        self.assertEqual(run.returncode, 0, run.stderr)
        said = json.loads(run.stdout)
        with self.subTest("a window or a page that has its answer does not say so for another one, nor one that waits that all do"):
            self.assertEqual({key: is_so for key, is_so in said["said"].items() if not is_so}, {})
        with self.subTest("a page is asked for as often as was picked"):
            seldom, often = said["often"]
            self.assertEqual(seldom, 1)
            self.assertIn(often, (3, 4, 5))
        with self.subTest("the menu bar: a step, the interval, how late, what is new enough, what is too old"):
            self.assertEqual(said["rhythms"], [[30, 30, 3, 15, 3600], [60, 60, 6, 30, 3600], [90, 90, 9, 45, 3600], [300, 300, 30, 60, 3600], [210, 420, 21, 60, 3600], [300, 3600, 30, 60, 7200]])
        with self.subTest("an account is not said to be that of another tool"):
            self.assertEqual(said["names"], ["Shared account", "GrokBot account", "CursorlistGrokBot account"])


if __name__ == "__main__":
    unittest.main()
