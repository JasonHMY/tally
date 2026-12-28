import AppKit
import Observation

/// Where the page comes from: a server started here, which reads this Mac's own logs or makes up some, or another
/// Tally's address.
@Observable final class Source {
    enum State: Equatable { case asking, starting, ready(URL), failed(String) }

    private(set) var state = State.starting { didSet { if state != oldValue { changed() } } }
    @ObservationIgnored var changed: () -> Void = {}
    /// Whose numbers these are: another only with another source, not when this Mac's server starts again. This Mac and the
    /// example data may well have the same page.
    private(set) var origin = ""

    @ObservationIgnored private var server: Process?
    @ObservationIgnored private var hold: Pipe? // the server stops by itself when this closes, however this app ends
    @ObservationIgnored private var since = Date.distantPast
    @ObservationIgnored private var old: Process? // was stopped, and may still be there
    @ObservationIgnored private var going: Task<Void, Never>? // until it is not
    @ObservationIgnored private var coming: Task<Void, Never>?

    static let folder = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appending(path: "Tally")
    static let log = FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask)[0].appending(path: "Logs/Tally.log")

    func start() {
        stop()
        let now = Preferences.example ? "example" : Preferences.address?.absoluteString ?? "here"
        if now != origin { (origin, state) = (now, .starting) } // nothing of another one stays
        if !Preferences.example {
            if let address = Preferences.address { state = .ready(address); return }
            guard Folder.open() else { state = .asking; return }
        }
        state = .starting
        coming = Task {
            await going?.value // its port has to be free again
            if Task.isCancelled { return }
            do { try serve() } catch { state = .failed(error.localizedDescription) }
        }
    }

    /// May this Mac's logs be read? Only the version from the App Store has to ask.
    func ask() {
        let panel = NSOpenPanel()
        (panel.canChooseFiles, panel.canChooseDirectories, panel.showsHiddenFiles) = (false, true, true)
        panel.directoryURL = Folder.home
        panel.message = t("Allow Tally to read your home folder.")
        panel.prompt = t("Allow")
        let check = Check()
        panel.delegate = check
        NSApp.activate()
        guard withExtendedLifetime(check, { panel.runModal() }) == .OK, let url = panel.url else { return }
        Folder.keep(url)
        (Preferences.example, Preferences.address) = (false, nil)
        start()
        NotificationCenter.default.post(name: .place, object: nil)
    }

    func showExample() {
        Preferences.example = true
        start()
        NotificationCenter.default.post(name: .place, object: nil)
    }

    /// The app ends, and the server with it.
    func quit() {
        stop()
        for _ in 0..<50 where old?.isRunning == true { usleep(20_000) }
        kill()
    }

    private func stop() {
        coming?.cancel()
        guard let server else { return }
        server.terminationHandler = nil
        try? hold?.fileHandleForWriting.close()
        server.terminate()
        going = Task {
            for _ in 0..<50 where server.isRunning { try? await Task.sleep(for: .milliseconds(20)) }
            kill()
        }
        (old, self.server, hold) = (server, nil, nil)
    }

    /// One that is stuck does not hold this app up.
    private func kill() { if let old, old.isRunning { Darwin.kill(old.processIdentifier, SIGKILL) } }

    private func serve() throws {
        let port = try freePort()
        let files = FileManager.default
        try files.createDirectory(at: Self.folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try files.createDirectory(at: Self.log.deletingLastPathComponent(), withIntermediateDirectories: true)
        let last = (try? Data(contentsOf: Self.log))?.suffix(20_000) // why the one before ended
        files.createFile(atPath: Self.log.path, contents: last, attributes: [.posixPermissions: 0o600])
        let log = try FileHandle(forWritingTo: Self.log)
        try log.seekToEnd()
        let resources = Bundle.main.resourceURL!
        let (server, hold, said) = (Process(), Pipe(), Pipe())
        server.executableURL = resources.appending(path: "python/bin/python3")
        server.arguments = ["-B", "-E", "-s", "-u", resources.appending(path: "tally/server.py").path,
                            "--port", String(port), "--data-dir", Self.folder.path, "--tied"] + (Preferences.example ? ["--demo"] : [])
        if Folder.isAsked { server.environment = ProcessInfo.processInfo.environment.merging(["HOME": Folder.home.path]) { $1 } }
        server.currentDirectoryURL = Self.folder
        server.qualityOfService = .utility
        server.standardInput = hold
        server.standardOutput = said
        server.standardError = log
        let page = URL(string: "http://127.0.0.1:\(port)/")!
        nonisolated(unsafe) var heard = Data() // only ever used by the one handler
        said.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil; return }
            heard += data
            guard heard.range(of: Data("listening on".utf8)) != nil else { return }
            heard = Data()
            Task { @MainActor in
                guard let self, self.server === server else { return }
                self.since = .now
                if self.state == .ready(page) { self.changed() } else { self.state = .ready(page) } // still ready: it was started again
            }
        }
        server.terminationHandler = { [weak self] _ in Task { @MainActor in self?.ended(server) } }
        try server.run()
        (self.server, self.hold) = (server, hold)
    }

    private func ended(_ old: Process) {
        guard server === old else { return }
        (server, hold) = (nil, nil)
        // One that ran well for a while is started again. One that fails at once would only fail again.
        if case .ready = state, Date.now.timeIntervalSince(since) > 60 {
            since = .distantFuture // until it listens
            // The state stays as it is meanwhile, or whoever looks would lose the page they are on.
            do { try serve() } catch { state = .failed(error.localizedDescription) }
        } else {
            state = .failed(t("Reading this Mac’s logs failed."))
        }
    }

    /// The same port every time: the page's choices are kept under its address.
    private func freePort() throws -> Int {
        let usual = Array(47877...47896)
        for port in ([Preferences.port].filter(usual.contains) + usual) where isFree(port) {
            if port != Preferences.port { Preferences.port = port }
            return port
        }
        throw CocoaError(.featureUnsupported)
    }

    private func isFree(_ port: Int) -> Bool {
        let socket = socket(AF_INET, SOCK_STREAM, 0)
        defer { close(socket) }
        var yes: Int32 = 1 // as Python does, so a page just closed does not count as in use
        setsockopt(socket, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))
        var address = sockaddr_in()
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = in_port_t(port).bigEndian
        address.sin_addr.s_addr = inet_addr("127.0.0.1")
        return withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(socket, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) == 0 }
        }
    }
}

extension Notification.Name {
    /// Where the numbers come from was changed outside the settings.
    static let place = Notification.Name("place")
}

/// Says so while the panel is still open, when it is not the home folder.
private final class Check: NSObject, NSOpenSavePanelDelegate {
    func panel(_ sender: Any, validate url: URL) throws {
        guard !Folder.isHome(url) else { return }
        throw NSError(domain: "Tally", code: 1, userInfo: [NSLocalizedDescriptionKey: String(format: t("Please choose your home folder, %@."), Folder.home.lastPathComponent)])
    }
}
