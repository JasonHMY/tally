import Foundation

/// Asks a page. Tally's server sends nobody on to another address, so an answer from there is not its own.
nonisolated final class Asking: NSObject, URLSessionTaskDelegate {
    static let session = URLSession(configuration: .ephemeral, delegate: Asking(), delegateQueue: nil)
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection answer: HTTPURLResponse, newRequest: URLRequest) async -> URLRequest? { nil }
}

/// All the widgets are drawn in the same moment: one question is enough for them.
private actor Shared {
    static let questions = Shared()
    private var asked: [URL: Task<Data?, Never>] = [:]
    func ask(_ page: URL) async -> Data? {
        let task = asked[page] ?? Task { await Store.ask(page) }
        asked[page] = task
        defer { asked[page] = nil }
        return await task.value
    }
}

/// What the app and its widgets share: where the numbers come from, and the last ones.
enum Store {
    /// Named in Info.plist: on a Mac it starts with the team that has signed the app.
    static let group = Bundle.main.object(forInfoDictionaryKey: "TallyGroup") as? String ?? ""
    static let folder = group.isEmpty ? nil : FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group)
    private static let file = folder?.appending(path: "glance.json")

    /// The page the numbers are asked for at: the one that was typed, or that this copy was built for. None on a Mac: there
    /// the app leaves them here.
    static var address: URL? {
        get { (UserDefaults(suiteName: group)?.string(forKey: "address") ?? Bundle.main.object(forInfoDictionaryKey: "TallyAddress") as? String).flatMap(pageAddress) }
        set {
            UserDefaults(suiteName: group)?.set(newValue?.absoluteString, forKey: "address")
            if let newValue { belongs(to: newValue) }
        }
    }

    /// What was picked in the page's settings instead of the companies' own colours: "#d97757".
    static var colours: [String: String] {
        get { UserDefaults(suiteName: group)?.dictionary(forKey: "colours") as? [String: String] ?? [:] }
        set { UserDefaults(suiteName: group)?.set(newValue, forKey: "colours") }
    }

    /// Whether any ever were.
    static var hasColours: Bool { UserDefaults(suiteName: group)?.object(forKey: "colours") != nil }

    /// The numbers of another page than this one are thrown away, and it says so. None is this Mac's own server.
    @discardableResult static func belongs(to page: URL?) -> Bool {
        let page = page?.absoluteString ?? "here"
        guard let file, let defaults = UserDefaults(suiteName: group), defaults.string(forKey: "from") != page else { return false }
        try? FileManager.default.removeItem(at: file)
        defaults.set(page, forKey: "from")
        return true
    }

    /// Whose numbers are to be shown now: the address says so, where there is one. On a Mac the app has left word.
    static var source: String { address?.absoluteString ?? from ?? "here" }
    private static var from: String? { UserDefaults(suiteName: group)?.string(forKey: "from") }

    static func read() -> Snapshot? { file.flatMap { try? Data(contentsOf: $0) }.flatMap(read) }
    /// Nothing also when they are another page's. Up to 2.7.1 that was not written down with them.
    private static func read(_ data: Data) -> Snapshot? {
        guard let kept = try? JSONDecoder().decode(Snapshot.self, from: data), kept.from ?? from ?? source == source else { return nil }
        return kept
    }

    /// Whether there was anything new in it. An answer that was overtaken by a later one is not. Nothing when it is not the
    /// numbers at all, is no longer of the page that is shown, or cannot be written down.
    ///
    /// The app and its widgets are processes of their own and can do this at the same time. The files change places, so that
    /// nothing gets lost, and what turns out to be newer goes back. No lock: iOS ends a process that goes to sleep with one in a
    /// shared folder. One that is ended between the two steps leaves numbers that are a little older, until the next ones come.
    /// The address can change meanwhile as well: then the numbers of the new one go back, whatever their time.
    @discardableResult static func keep(_ data: Data, of source: String = Store.source) -> Bool? {
        guard let file, source == Store.source, var new = try? JSONDecoder().decode(Snapshot.self, from: data) else { return nil }
        let old = read()
        if let old, old.generated_at > new.generated_at { return false }
        new.from = source
        let folder = file.deletingLastPathComponent(), own = folder.appending(path: "glance-\(UUID().uuidString).json")
        for left in (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: [.contentModificationDateKey])) ?? [] // by one that was ended
        where left.lastPathComponent.hasPrefix("glance-") && (try? left.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate).map({ $0.timeIntervalSinceNow < -3600 }) ?? false {
            try? FileManager.default.removeItem(at: left)
        }
        defer { try? FileManager.default.removeItem(at: own) }
        do { try JSONEncoder().encode(new).write(to: own) } catch { return nil }
        var put = new // what was put there last
        for _ in 0..<20 {
            if renamex_np(own.path, file.path, UInt32(RENAME_SWAP)) == 0 {
                let before = try? Data(contentsOf: own)
                if before == nil, FileManager.default.fileExists(atPath: own.path) { // not a file. One that is gone was old, and another process has tidied up
                    renamex_np(own.path, file.path, UInt32(RENAME_SWAP))
                    return nil
                }
                let now = Store.source
                guard var other = before.flatMap(read), put.from != now || other.generated_at > put.generated_at else {
                    return source != now ? nil : put.generated_at == new.generated_at && (old?.days != new.days || old?.limits != new.limits)
                }
                other.from = now // it was read as such, also if it does not say so
                put = other
            } else if errno == ENOENT { // the first one
                if renamex_np(own.path, file.path, UInt32(RENAME_EXCL)) == 0 { return source == Store.source ? true : nil } // those of an address before are not read
                if errno != EEXIST { return nil }
            } else { return nil }
        }
        return nil
    }

    /// Nothing when nobody answers, and nothing in it when it is not the answer that was asked for.
    static func ask(_ page: URL) async -> Data? {
        var request = URLRequest(url: page.appending(path: "api/glance"), timeoutInterval: 20)
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        guard let (data, answer) = try? await Asking.session.data(for: request) else { return nil }
        return (answer as? HTTPURLResponse)?.statusCode == 200 ? data : Data()
    }

    /// Asks for new numbers and says whether there are any. Another address may have been given meanwhile.
    @discardableResult static func refresh() async -> Bool {
        guard let page = address, let data = await Shared.questions.ask(page), page == address else { return false }
        return keep(data, of: page.absoluteString) == true
    }

    /// The newest there are, or else the last ones. What came less than a minute ago, to the app or to another widget, is new.
    static func newest() async -> Snapshot? {
        let kept = file.flatMap { try? FileManager.default.attributesOfItem(atPath: $0.path)[.modificationDate] as? Date }
        if kept.map({ abs($0.timeIntervalSinceNow) > 60 }) ?? true || read() == nil { await refresh() } // or it is another page's: the address has just been changed
        return read()
    }
}

/// "tally.example" and "https://tally.example/#view=calls" are both the page at https://tally.example. Without https
/// only this Mac is asked.
func pageAddress(_ text: String) -> URL? {
    let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !text.isEmpty, var parts = URLComponents(string: text.contains("://") ? text : "https://" + text),
          let scheme = parts.scheme?.lowercased(), let host = parts.host?.lowercased(), !host.isEmpty, parts.port != 0, parts.user == nil, parts.password == nil else { return nil }
    let here = ["127.0.0.1", "localhost"].contains(host)
    guard scheme == "https" || (scheme == "http" && here) else { return nil }
    if parts.port == (scheme == "https" ? 443 : 80) { parts.port = nil } // the server compares the address letter by letter
    (parts.scheme, parts.host, parts.path, parts.query, parts.fragment) = (scheme, host, "/", nil, nil)
    return parts.url
}
