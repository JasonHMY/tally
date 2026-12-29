import AppKit
import Observation

/// Where the page comes from: a server started here, which reads this Mac's own logs or makes up some, or another
/// Tally's address.
@Observable final class Source {
    enum State: Equatable { case asking, starting, ready(URL), failed(String) }

    private(set) var state = State.starting { didSet { if state != oldValue { changed() } } }
    @ObservationIgnored var changed: () -> Void = {}
    /// How far the first reading is, as long as nothing else can be shown.
    private(set) var progress: Progress?
    /// Whose numbers these are: another only with another source, not when this Mac's server starts again. This Mac and the
    /// example data may well have the same page.
    private(set) var origin = ""

    @ObservationIgnored private var server: Process?
    @ObservationIgnored private var hold: Pipe? // the server stops by itself when this closes, however this app ends
    @ObservationIgnored private var since = Date.distantPast
    @ObservationIgnored private var old: Process? // was stopped, and may still be there
    @ObservationIgnored private var going: Task<Void, Never>? // until it is not
    @ObservationIgnored private var coming: Task<Void, Never>?
    @ObservationIgnored private var following: Task<Void, Never>?

    static let folder = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appending(path: "Tally")
    static let log = FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask)[0].appending(path: "Logs/Tally.log")

    private(set) var hasStarted = false
    @ObservationIgnored var now: () -> SuspendingClock.Instant = { .now } // stands still while the Mac sleeps. A test puts it on

    func start() {
        hasStarted = true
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
            do { try serve() } catch { fail(error) }
        }
    }

    private func fail(_ error: any Error) {
        Reports.shared.problem(.serverNoStart)
        state = .failed(error.localizedDescription)
    }

    /// The same source once more. No when this Mac's logs may not be read. Whatever was picked stays picked.
    func renew() -> Bool {
        guard Preferences.example || Preferences.address != nil || Folder.open() else {
            ask()
            return Folder.open()
        }
        start()
        return true
    }

    /// For the first minutes: this Mac's logs or the example data. Whoever sees them again keeps the source they have, unless they press for
    /// the example data. Something else is picked only once it can be had.
    func begin(example: Bool, isFirst: Bool) -> Bool {
        let isUp = switch state { case .ready: true; case .starting: hasStarted; default: false }
        if example {
            if !Preferences.example || !isUp { showExample() }
            return true
        }
        if !isFirst { return isUp || renew() }
        guard Folder.open() else {
            ask()
            return Folder.open()
        }
        (Preferences.example, Preferences.address) = (false, nil)
        start()
        return true
    }

    /// A test answers for whoever sits here.
    @ObservationIgnored lazy var choose: () -> URL? = { [unowned self] in panel() }

    /// May this Mac's logs be read? Only the version from the App Store has to ask.
    func ask() {
        guard let url = choose() else { return Welcome.reached(.folderCancel) }
        Folder.keep(url)
        (Preferences.example, Preferences.address) = (false, nil)
        Welcome.reached(.folderOK) // no longer with the example numbers, of which only that they were looked at is noted
        start()
        NotificationCenter.default.post(name: .place, object: nil)
    }

    private func panel() -> URL? {
        let panel = NSOpenPanel()
        (panel.canChooseFiles, panel.canChooseDirectories, panel.showsHiddenFiles) = (false, true, true)
        panel.directoryURL = Folder.home
        panel.message = t("Allow Tally to read your home folder.")
        panel.prompt = t("Allow")
        let check = Check()
        panel.delegate = check
        NSApp.activate()
        return withExtendedLifetime(check) { panel.runModal() } == .OK ? panel.url : nil
    }

    func showExample() {
        Welcome.reached(.example)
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
        following?.cancel()
        progress = nil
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
                            "--host", "127.0.0.1", "--port", String(port), "--data-dir", Self.folder.path, "--tied"] + (Preferences.example ? ["--demo"] : [])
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
            // The server says which reader it was (tally/ingest); only that it was one is counted.
            if data.range(of: Data("ingest failed".utf8)) != nil { Task { @MainActor in Reports.shared.problem(.readerError) } }
            heard += data
            guard heard.range(of: Data("listening on".utf8)) != nil else { return }
            heard = Data()
            Task { @MainActor in
                guard let self, self.server === server else { return }
                self.following?.cancel()
                self.following = Task { await self.follow(page, of: server) }
            }
        }
        server.terminationHandler = { [weak self] _ in Task { @MainActor in self?.ended(server) } }
        try server.run()
        (self.server, self.hold) = (server, hold)
    }

    /// The server answers at once. The first time there is nothing to be shown until it has read the logs, only how far it is. That it has
    /// read them only it can say: no answer is none, and one that comes when the server has ended is not listened to.
    private func follow(_ page: URL, of server: Process) async {
        var silent: SuspendingClock.Instant? // since the first of the questions in a row that had no answer
        while state != .ready(page) {
            let began = SuspendingClock.now
            let data = try? await Asking.session.data(for: URLRequest(url: page.appending(path: "api/progress"), timeoutInterval: 20)).0
            guard !Task.isCancelled, self.server === server else { return }
            if let said = data.flatMap({ try? JSONDecoder().decode(Progress.self, from: $0) }) {
                guard said.isUnderWay else { break }
                (progress, silent) = (said, nil)
                try? await Task.sleep(for: max(.milliseconds(300), (.now - began) * 5)) // with many calls it takes the server a moment
            } else {
                let now = now(), first = silent ?? now
                silent = first
                if now - first > .seconds(60) { // it is there and says nothing
                    Reports.shared.problem(.serverNoStart)
                    state = .failed(t("Reading this Mac’s logs failed."))
                    return stop()
                }
                try? await Task.sleep(for: .milliseconds(500))
            }
            guard !Task.isCancelled, self.server === server else { return }
        }
        since = .now
        if state == .ready(page) { changed() } else { state = .ready(page) } // still ready: it was started again
    }

    private func ended(_ old: Process) {
        guard server === old else { return }
        following?.cancel()
        (server, hold, progress) = (nil, nil, nil)
        if case .ready = state { Reports.shared.problem(.serverExit) } else { Reports.shared.problem(.serverNoStart) }
        // One that ran well for a while is started again. One that fails at once would only fail again.
        if case .ready = state, Date.now.timeIntervalSince(since) > 60 {
            since = .distantFuture // until it listens
            // The state stays as it is meanwhile, or whoever looks would lose the page they are on.
            do { try serve() } catch { fail(error) }
        } else {
            state = .failed(t("Reading this Mac’s logs failed."))
        }
    }

    /// The same port every time: the page's choices are kept under its address. A test has ports of its own.
    @ObservationIgnored var usual = Array(47877...47896)
    private func freePort() throws -> Int {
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
    /// Somebody wants to see the first minutes again.
    static let guide = Notification.Name("guide")
}

/// Says so while the panel is still open, when it is not the home folder.
private final class Check: NSObject, NSOpenSavePanelDelegate {
    func panel(_ sender: Any, validate url: URL) throws {
        guard !Folder.isHome(url) else { return }
        Reports.shared.problem(.folderDenied)
        throw NSError(domain: "Tally", code: 1, userInfo: [NSLocalizedDescriptionKey: String(format: t("Please choose your home folder, %@."), Folder.home.lastPathComponent)])
    }
}
