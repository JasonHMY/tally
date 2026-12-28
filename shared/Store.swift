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

    /// The numbers of another page than this one are thrown away, and it says so. None is this Mac's own server.
    @discardableResult static func belongs(to page: URL?) -> Bool {
        let page = page?.absoluteString ?? "here"
        guard let file, let defaults = UserDefaults(suiteName: group), defaults.string(forKey: "from") != page else { return false }
        try? FileManager.default.removeItem(at: file)
        defaults.set(page, forKey: "from")
        return true
    }

    static func read() -> Snapshot? {
        guard let file, let data = try? Data(contentsOf: file) else { return nil }
        return try? JSONDecoder().decode(Snapshot.self, from: data)
    }

    /// Whether there was anything new in it. An answer that was overtaken by a later one is not. Nothing when it is not the
    /// numbers at all, or cannot be written down.
    @discardableResult static func keep(_ data: Data) -> Bool? {
        guard let file, let new = try? JSONDecoder().decode(Snapshot.self, from: data) else { return nil }
        let old = read()
        if let old, old.generated_at > new.generated_at { return false }
        do { try data.write(to: file, options: .atomic) } catch { return nil }
        return old?.days != new.days || old?.limits != new.limits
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
        return keep(data) == true
    }

    /// The newest there are, or else the last ones. What came less than a minute ago, to the app or to another widget, is new.
    static func newest() async -> Snapshot? {
        let kept = file.flatMap { try? FileManager.default.attributesOfItem(atPath: $0.path)[.modificationDate] as? Date }
        if kept.map({ abs($0.timeIntervalSinceNow) > 60 }) ?? true { await refresh() }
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
