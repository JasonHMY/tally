import Foundation
import Observation
#if os(iOS)
import UIKit
#endif

/// What this app says about how it is used: a few values from a fixed list, and nothing else (docs/privacy.md).
///
/// The list is reports/report-list.json, the same one the server takes reports by. Every value that leaves goes through it:
/// what is not on it is not said. The models are those of prices.json, and of all others only how many.
///
/// Where it goes is in Info.plist (`TallyReport`), which is empty in the repository and filled in when an app is packaged
/// for others. Without it nothing is noted and nothing is sent.
@Observable final class Reports {
    /// How far the first use has come. Each of them once.
    enum Step: String, CaseIterable {
        case firstScreen = "first_screen"
        case startTapped = "start_tapped"
        case folderOK = "folder_ok"
        case folderCancel = "folder_cancel"
        case firstNumbers = "first_numbers"
        case noTool = "no_tool_found"
        case example
        case menubarAdded = "menubar_added"
        case panelOpened = "panel_opened"
        case hubChosen = "hub_chosen"
        case skipped
        case addressShown = "address_shown"
        case addressOK = "address_ok"
        case addressFail = "address_fail"
    }

    /// What kind of thing went wrong, without any words of it. Each at most once a day.
    enum Problem: String, CaseIterable {
        case folderDenied = "folder_denied"
        case folderLost = "folder_lost"
        case serverNoStart = "server_no_start"
        case serverExit = "server_exit"
        case readerError = "reader_error"
        case pageLoad = "page_load_failed"
        case hubUnreachable = "hub_unreachable"
        case hubOld = "hub_old"
        case loginItem = "login_item_failed"
    }

    /// One day of use, as it is kept on this device until the next one.
    struct Today: Codable, Equatable {
        var day = ""
        var opens = 0
        var pages: Set<String> = [], spans: Set<String> = [], models: Set<String> = []
        var unknown: Int? // the most models of one answer that are not on the price list
        var tools: Int?
        var source: String?, theme: String?, shade: String?, refresh: String?
        var menubar: [String]?, widgets: [String]?
        var loginItem: Bool?
        var start: Double? // seconds until this Mac's own server answered
    }

    /// The EU and the EEA, with the parts of their countries that have a code of their own. There it is off until turned on.
    static let offByItself: Set<String> = [
        "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT", "LV", "LT", "LU", "MT",
        "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE", "IS", "LI", "NO", "AX", "EA", "IC", "GF", "GP", "MF", "MQ", "RE", "YT",
    ]

    /// The switch in the settings.
    var isOn: Bool {
        didSet {
            guard isOn != oldValue else { return }
            store.set(isOn, forKey: "report.on")
            (turn, asked) = (turn + 1, "") // what was asked for before this is of no use any more
            if !isOn { // at once, and what was not sent is gone
                sending?.cancel()
                for key in ["report.queue", "report.today", "report.steps", "report.problems"] { store.removeObject(forKey: key) }
            } else if isOffByItself { // nothing asks there: turning it on is the yes
                tell()
            }
        }
    }
    /// A button that goes on from the first screen was pressed, or "OK" on the line that says it. Nothing is sent before.
    private(set) var isTold: Bool
    /// The line over the numbers is wanted: it stays until its button is pressed.
    var isNoticing: Bool { isAble && isOn && !isTold }
    /// The EU, the EEA, and where the region is not known.
    let isOffByItself: Bool
    var isAble: Bool { address != nil && !list.isEmpty }
    var isSending: Bool { sending != nil }

    @ObservationIgnored private let store: UserDefaults
    @ObservationIgnored private let address: URL?
    @ObservationIgnored private let list: [String: Any]
    @ObservationIgnored private let models: [String: String] // every name on the price list, and the model it is
    @ObservationIgnored private let about: [String: String]
    @ObservationIgnored private let isFresh: Bool // nothing of the app was on this device before
    @ObservationIgnored private let now: () -> Date
    @ObservationIgnored let isExample: () -> Bool
    @ObservationIgnored private var sending: Task<Void, Never>?
    @ObservationIgnored var isWatching = false
    @ObservationIgnored var asked = "" // the day and page whose tools were last asked for
    @ObservationIgnored private var turn = 0 // how often the switch has been turned

    init(store: UserDefaults, address: URL?, region: String?, list: Data?, prices: Data?, about: [String: String],
         fresh: @autoclosure () -> Bool, installed: Date?, now: @escaping () -> Date = { .now }, isExample: @escaping () -> Bool = { false }) {
        // Only https, or this machine for a test.
        let isSafe = address.map { $0.scheme == "https" || ($0.scheme == "http" && ["127.0.0.1", "localhost"].contains($0.host() ?? "")) } ?? false
        (self.store, self.address, self.about, self.now, self.isExample) = (store, isSafe ? address : nil, about, now, isExample)
        self.list = list.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
        let sheet = prices.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
        let priced = (sheet["models"] as? [String: Any] ?? [:]).keys
        var names = (sheet["aliases"] as? [String: String] ?? [:]).filter { priced.contains($0.value) }
        for name in priced { names[name] = name }
        models = names
        isOffByItself = region.map { Self.offByItself.contains($0) } ?? true
        // As a launch argument it is a word, which bool(forKey:) reads and `as? Bool` does not.
        isOn = store.object(forKey: "report.on") != nil ? store.bool(forKey: "report.on") : !isOffByItself
        isTold = store.bool(forKey: "report.told")
        let able = isSafe && !self.list.isEmpty
        if able, store.object(forKey: "report.fresh") == nil {
            store.set(fresh(), forKey: "report.fresh")
            store.set(Self.day(installed ?? now()), forKey: "report.first")
        }
        isFresh = store.bool(forKey: "report.fresh")
    }

    static let shared: Reports = {
        let bundle = Bundle.main, defaults = UserDefaults.standard
        #if DEBUG
        let address: URL? = nil // a build for development says nothing
        #else
        let address = (bundle.object(forInfoDictionaryKey: "TallyReport") as? String).flatMap(URL.init(string:))
        #endif
        let read = { (name: String, folder: String?) in bundle.url(forResource: name, withExtension: "json", subdirectory: folder).flatMap { try? Data(contentsOf: $0) } }
        let system = ProcessInfo.processInfo.operatingSystemVersion
        #if os(macOS)
        let device = "mac"
        // The folder of the database was made at the first start, long ago for one who had the app before.
        let folder = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appending(path: "Tally")
        let installed = (try? folder.resourceValues(forKeys: [.creationDateKey]))?.creationDate
        let fresh = installed == nil && defaults.object(forKey: "folder") == nil && defaults.object(forKey: "address") == nil
        #else
        let device = UIDevice.current.userInterfaceIdiom == .pad ? "ipad" : "iphone"
        let installed: Date? = nil, fresh = Store.address == nil
        #endif
        return Reports(store: defaults, address: address, region: Locale.current.region?.identifier, // without an address neither list is read
                       list: address.flatMap { _ in read("report-list", nil) }, prices: address.flatMap { _ in read("prices", "tally") ?? read("prices", nil) },
                       about: ["device": device, "lang": numbers.language, "os": String(system.majorVersion),
                               "version": bundle.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""],
                       fresh: fresh, installed: installed, isExample: { defaults.bool(forKey: "example") })
    }()

    // MARK: what happens

    /// The yes: a button that goes on from the first screen, or "OK" on the line. Where it is off, it is a yes to nothing.
    func agree() {
        guard isAble, isOn else { return }
        tell()
        start()
    }

    private func tell() {
        isTold = true
        store.set(true, forKey: "report.told")
    }

    /// Kept until the yes, so that the very first screen can be counted.
    func step(_ step: Step) {
        guard isAble, isOn, isFresh, !isExample() || step == .example else { return }
        var done = Set(store.stringArray(forKey: "report.steps") ?? [])
        guard done.insert(step.rawValue).inserted else { return }
        store.set(done.sorted(), forKey: "report.steps")
        add(payload("setup", Self.day(now()), ["step": step.rawValue]))
    }

    func problem(_ problem: Problem) {
        guard isAble, isOn, isTold, !isExample() else { return }
        var had = store.dictionary(forKey: "report.problems") as? [String: String] ?? [:]
        let day = Self.day(now())
        guard had[problem.rawValue] != day else { return }
        had[problem.rawValue] = day
        store.set(had, forKey: "report.problems")
        add(payload("problem", day, ["kind": problem.rawValue]))
    }

    /// Writes something down about today. Nothing while it is off, before the yes, or while the example numbers are shown.
    func note(_ change: (inout Today) -> Void) {
        guard isAble, isOn, isTold, !isExample() else { return }
        roll()
        var today = kept ?? Today(day: Self.day(now()))
        let before = today
        change(&today)
        if today != before || kept == nil { store.set(try? JSONEncoder().encode(today), forKey: "report.today") }
    }

    /// When something was asked for. What is answered later counts only if the switch and the day are still the same.
    struct Moment: Equatable { fileprivate var turn: Int, day: String }
    var moment: Moment { Moment(turn: turn, day: Self.day(now())) }
    func note(since then: Moment, _ change: (inout Today) -> Void) { if then == moment { note(change) } }

    func opened() { note { $0.opens += 1 } }
    func saw(page: String) { if list(of: "pages").contains(page) { note { $0.pages.insert(page) } } }
    func saw(span: String) { if list(of: "spans").contains(span) { note { $0.spans.insert(span) } } }

    /// The names of the models stay here unless they are on the price list.
    func saw(models seen: [String]) {
        let listed = seen.compactMap { models[$0] }
        note {
            $0.models.formUnion(listed)
            $0.unknown = max($0.unknown ?? 0, seen.count - listed.count)
        }
    }

    // MARK: what would be sent

    /// What is waiting to be sent, and what is kept of today, each as it would be sent now.
    var preview: [String] {
        guard isAble, isOn else { return [] }
        let day = kept.flatMap { isTold && $0.day >= oldest ? payload("day", $0.day, fields($0)) : nil }
        return (waiting + [day].compactMap { $0 }).map { String(decoding: $0, as: UTF8.self) }
    }

    private var kept: Today? { store.data(forKey: "report.today").flatMap { try? JSONDecoder().decode(Today.self, from: $0) } }

    private var queue: [Data] {
        get { store.array(forKey: "report.queue") as? [Data] ?? [] }
        set { store.set(Array(newValue.suffix(20)), forKey: "report.queue") }
    }

    private var oldest: String { Self.day(now().addingTimeInterval(-7 * 86_400)) }
    /// The queue without what is over a week old: that is neither sent nor shown.
    private var waiting: [Data] {
        let oldest = oldest
        return queue.filter { body in ((try? JSONSerialization.jsonObject(with: body) as? [String: Any])?["day"] as? String).map { $0 >= oldest } ?? false }
    }

    /// The day that is over goes into the queue.
    private func roll() {
        guard isAble, isOn, isTold, let today = kept, today.day != Self.day(now()) else { return }
        if let body = payload("day", today.day, fields(today)) { queue.append(body) }
        store.set(today.day, forKey: "report.last")
        store.removeObject(forKey: "report.today")
    }

    private func fields(_ today: Today) -> [String: Any] {
        var said: [String: Any] = [:]
        let last = store.string(forKey: "report.last"), this = Self.date(today.day)
        var weeks = Calendar(identifier: .iso8601)
        weeks.timeZone = .gmt
        let same = { (part: Calendar.Component) in last.map { weeks.isDate(Self.date($0), equalTo: this, toGranularity: part) } ?? false }
        said["new_week"] = !same(.weekOfYear)
        said["new_month"] = !same(.month)
        if let first = store.string(forKey: "report.first") {
            let age = Int(this.timeIntervalSince(Self.date(first)) / 86_400)
            said["age"] = age < 1 ? "0" : age < 2 ? "1" : age < 7 ? "2-6" : age < 30 ? "7-29" : age < 90 ? "30-89" : "90+"
        }
        let opens = today.opens
        said["opens"] = opens < 1 ? "0" : opens < 2 ? "1" : opens < 6 ? "2-5" : opens < 21 ? "6-20" : "21+"
        for (field, values) in ["pages": today.pages.sorted(), "spans": today.spans.sorted(), "menubar": today.menubar ?? [], "widgets": today.widgets ?? []] {
            let allowed = list(of: field)
            var new = Set<String>()
            let some = values.filter { allowed.contains($0) && new.insert($0).inserted }
            if !some.isEmpty { said[field] = some }
        }
        for (field, value) in ["source": today.source, "theme": today.theme, "shade": today.shade, "refresh": today.refresh] {
            if let value { said[field] = value }
        }
        let listed = today.models.filter { models[$0] == $0 }.sorted().prefix(40)
        if !listed.isEmpty { said["models"] = Array(listed) }
        if let n = today.unknown { said["unknown_models"] = n < 1 ? "0" : n < 4 ? "1-3" : "4+" }
        if let n = today.tools { said["tool_count"] = n < 3 ? String(max(0, n)) : n < 6 ? "3-5" : "6+" }
        if let on = today.loginItem { said["login_item"] = on }
        if let s = today.start { said["start"] = s < 1 ? "<1s" : s < 3 ? "1-3s" : s < 10 ? "3-10s" : s < 60 ? "10-60s" : "60s+" }
        return said.filter { field, value in (value as? String).map { list(of: field).contains($0) } ?? true } // no word that is not on the list
    }

    /// The values that a field of a day can have.
    private func list(of field: String) -> [String] {
        let value = ((list["events"] as? [String: Any])?["day"] as? [String: Any])?[field]
        return value as? [String] ?? (value as? [String: Any])?["some"] as? [String] ?? []
    }

    /// The whole report, or nothing when what it says of the app itself is not on the list.
    private func payload(_ event: String, _ day: String, _ fields: [String: Any]) -> Data? {
        guard let version = list["v"] as? Int, let always = list["always"] as? [String: [String]], let formats = list["formats"] as? [String: String] else { return nil }
        var said = fields
        for (key, allowed) in always {
            guard var value = about[key] else { return nil }
            if !allowed.contains(value) { value = "other" }
            guard allowed.contains(value) else { return nil }
            said[key] = value
        }
        for (key, format) in formats {
            guard let value = about[key], value.range(of: "^(\(format))$", options: .regularExpression) != nil, !value.contains("\n") else { return nil }
            said[key] = value
        }
        said.merge(["v": version, "event": event, "day": day]) { $1 }
        return try? JSONSerialization.data(withJSONObject: said, options: [.sortedKeys, .withoutEscapingSlashes])
    }

    // MARK: sending

    private func add(_ body: Data?) {
        guard let body else { return }
        queue.append(body)
        if isTold { start() }
    }

    private func start() { Task { await flush() } }

    /// Sends what is waiting, one after the other. A server that does not take it is left alone until the next day, and what
    /// is a week old is dropped. Only called when somebody uses the device: nothing wakes it for this.
    func flush() async {
        if sending == nil { sending = Task { await send() } }
        await sending?.value
    }

    private func send() async {
        defer { sending = nil }
        roll()
        while isAble, isOn, isTold, !Task.isCancelled, let address, store.string(forKey: "report.failed") != Self.day(now()) {
            queue = waiting
            guard let body = queue.first else { return }
            let status = await Self.post(body, to: address)
            guard isOn, !Task.isCancelled else { return }
            // Refused is refused: it would be tomorrow as well.
            if (200..<300).contains(status) || ((400..<500).contains(status) && status != 429) {
                if let i = queue.firstIndex(of: body) { queue.remove(at: i) }
            } else {
                store.set(Self.day(now()), forKey: "report.failed")
            }
        }
    }

    /// Nothing but the report: no cookies, and not the languages or the system's version that are added by themselves.
    nonisolated private static let session: URLSession = {
        let setup = URLSessionConfiguration.ephemeral
        (setup.httpCookieStorage, setup.urlCache, setup.httpShouldSetCookies, setup.allowsConstrainedNetworkAccess) = (nil, nil, false, false)
        setup.timeoutIntervalForResource = 8 // of the whole of it: one that feeds a byte now and then is never silent for long
        return URLSession(configuration: setup, delegate: Asking(), delegateQueue: nil) // sends nobody on to another address
    }()

    @concurrent nonisolated private static func post(_ body: Data, to address: URL) async -> Int {
        var request = URLRequest(url: address, timeoutInterval: 5)
        (request.httpMethod, request.httpBody, request.httpShouldHandleCookies) = ("POST", body, false)
        for (name, value) in ["Content-Type": "application/json", "User-Agent": "Tally", "Accept-Language": "en"] { request.setValue(value, forHTTPHeaderField: name) }
        guard let (rest, answer) = try? await session.bytes(for: request) else { return 0 }
        rest.task.cancel() // the status is all that is asked for
        return (answer as? HTTPURLResponse)?.statusCode ?? 0
    }

    /// The day in UTC, without the time of day.
    private static func day(_ date: Date) -> String { date.formatted(.iso8601.year().month().day()) }
    private static func date(_ day: String) -> Date { (try? Date(day, strategy: .iso8601.year().month().day())) ?? .distantPast }
}
