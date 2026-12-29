import Foundation

/// Calls whose log names no model count for `unknown`. That id stays; what is shown for it are words, by this alone.
@propertyWrapper nonisolated struct ModelName: Decodable, Hashable, Sendable {
    static let none = "unknown"
    var wrappedValue: String
    init(from decoder: any Decoder) throws { wrappedValue = Self.shown(try decoder.singleValueContainer().decode(String.self)) }

    static func shown(_ name: String) -> String { name == none ? say("model.unnamed") : name }
    /// What the server finds them by.
    static func asked(_ search: String) -> String { search.localizedCaseInsensitiveCompare(shown(none)) == .orderedSame ? none : search }
}

// What the server answers. Only what is shown here is read.

/// Everything that can be added up. A model, a machine and an hour have the same.
nonisolated struct Sum: Sendable, Hashable {
    var cost = 0.0, tokens = 0.0, unpriced = 0.0, nameless = 0.0, calls = 0.0, input = 0.0, cache_read = 0.0, cache_write = 0.0, output = 0.0
    /// `nameless` is how much of `unpriced` has no model that a price could be set for.
    /// output and ms after the first output, ms to the first output and how many calls, output and ms of whole calls
    var times = [0.0, 0, 0, 0, 0, 0]
    /// The cost by kind of token. Only the total of an answer has it.
    var cost_parts: [String: Double] = [:]
    /// Whether that split is worked out, not told: a tool's own price is one sum.
    var cost_parts_estimated = false
    /// Some calls are paid for without a token.
    var isEmpty: Bool { tokens == 0 && cost == 0 }

    static func + (a: Sum, b: Sum) -> Sum {
        var sum = a
        for part in [\Sum.cost, \.tokens, \.unpriced, \.nameless, \.calls, \.input, \.cache_read, \.cache_write, \.output] { sum[keyPath: part] += b[keyPath: part] }
        sum.times = zip(a.times, b.times).map(+)
        return sum
    }

    /// Times that are not complete are none.
    static func whole(_ times: [Double]?) -> [Double] { times.flatMap { $0.count == 6 ? $0 : nil } ?? Sum().times }
}

nonisolated extension Sum: Decodable {
    private enum Key: String, CodingKey { case cost, tokens, unpriced, calls, input, cache_read, cache_write, output, times, cost_parts, cost_parts_estimated }

    init(from decoder: any Decoder) throws {
        let said = try decoder.container(keyedBy: Key.self), n = { try said.decode(Double.self, forKey: $0) }
        self.init(cost: try n(.cost), tokens: try n(.tokens), unpriced: try n(.unpriced), calls: try n(.calls), input: try n(.input), cache_read: try n(.cache_read),
                  cache_write: try n(.cache_write), output: try n(.output), times: Self.whole(try? said.decode([Double].self, forKey: .times)),
                  cost_parts: (try? said.decode([String: Double].self, forKey: .cost_parts)) ?? [:],
                  cost_parts_estimated: (try? said.decode(Bool.self, forKey: .cost_parts_estimated)) ?? false)
    }
}

/// A row of a table: a sum, and whose it is.
@dynamicMemberLookup nonisolated struct Of<Who: Decodable & Sendable>: Decodable, Sendable {
    var sum: Sum, who: Who

    init(from decoder: any Decoder) throws {
        (sum, who) = (try Sum(from: decoder), try Who(from: decoder))
        if (who as? Overview.Model)?.id == ModelName.none { sum.nameless = sum.unpriced }
    }
    subscript<T>(dynamicMember part: KeyPath<Who, T>) -> T { who[keyPath: part] }
}

nonisolated struct Overview: Decodable, Sendable {
    struct Bucket: Decodable, Sendable {
        var key: String, by_model: [String: Double], cost_by_model: [String: Double], parts_by_model: [String: [Double]], times_by_model: [String: [Double]]

        /// What these models did in it.
        func sum(_ models: Set<String>) -> Sum {
            parts_by_model.reduce(Sum()) { sum, x in
                let (id, n) = x
                guard models.contains(id), n.count == 6 else { return sum }
                return sum + Sum(cost: cost_by_model[id] ?? 0, tokens: by_model[id] ?? 0, unpriced: n[5], calls: n[0], input: n[1], cache_read: n[2], cache_write: n[3], output: n[4],
                                 times: Sum.whole(times_by_model[id]))
            }
        }
    }
    struct Model: Decodable, Sendable {
        var id: String, provider: String, providers: [String], agents: [String], priced: Bool, reported_cost: Bool, sessions: Double
        @ModelName var label: String
        var rates: [String: Rate]?
        var company: String { ["other", ModelName.none].contains(provider) ? say("company.other") : providers.first ?? provider }
    }
    /// A price, or whether it is a guess.
    enum Rate: Decodable, Sendable {
        case price(Double), guess, other
        init(from decoder: any Decoder) throws {
            let value = try? decoder.singleValueContainer()
            self = (try? value?.decode(Bool.self)) == true ? .guess : (try? value?.decode(Double.self)).map(Rate.price) ?? .other
        }
        var price: Double { if case .price(let n) = self { n } else { 0 } }
    }
    struct Agent: Decodable, Sendable { var id: String, label: String, source: String }
    struct Machine: Decodable, Sendable {
        var id: String, label: String, label_en: String?, state: String?, last_sync: Double?
        var agents: [String]? // the tools whose account it is, if it is one. A server up to 2.7.1 does not say
        var silent: Bool { state == "stale" || state == "never" }
    }
    struct Session: Decodable, Sendable {
        var id: String, source: String, agent: String, label: String, project: String, project_raw: String, project_path: String?, models: [ModelName], devices: [String]
        var first: Double?, last: Double?, duration_ms: Double?
    }
    struct Project: Decodable, Sendable { var id: String, label: String, project_path: String?, agents: [String], last: Double? }
    struct Zone: Decodable, Sendable { var id: String }

    var generated_at: Double, unit: String, totals: Sum, timezone: Zone?, sessions_truncated: Bool?
    var sessions_matched: Double? // of all of them, how many matched what was to be searched and sorted. A server up to 2.9.1 does not say
    var buckets: [Bucket], by_model: [Of<Model>], by_agent: [Of<Agent>], by_device: [Of<Machine>], by_session: [Of<Session>], by_project: [Of<Project>]
    var limits: [Snapshot.Plan]?
    var refresh: Config.Refresh? // a server from 2.8 says it here too: another device may pick how often
}

extension Overview {
    /// The sessions as their page shows them. A server that searches has searched and sorted them; of any other it is done
    /// here. `sort` "": as they came.
    func sessions(search: String, sort: String) -> [Of<Session>] {
        sessions_matched != nil ? by_session : found(by_session, search, sort, last: \.last) {
            [$0.label, projectName($0.project_raw, $0.project), $0.project_path ?? "", $0.agent] + $0.models.map(\.wrappedValue)
        }
    }

    func projects(search: String, sort: String) -> [Of<Project>] {
        sessions_matched != nil ? by_project : found(by_project, search, sort, last: \.last) { [projectName($0.id, $0.label), $0.project_path ?? ""] }
    }

    private func found<Who>(_ rows: [Of<Who>], _ search: String, _ sort: String, last: (Of<Who>) -> Double?, _ texts: (Of<Who>) -> [String]) -> [Of<Who>] {
        let words = plain(search.trimmingCharacters(in: .whitespaces))
        let rows = words.isEmpty ? rows : rows.filter { (plain(texts($0).joined(separator: " ")) as NSString).range(of: words, options: .literal).location != NSNotFound }
        return sort.isEmpty ? rows : rows.sorted { sort == "cost" ? $0.sum.cost > $1.sum.cost : sort == "last" ? (last($0) ?? 0) > (last($1) ?? 0) : $0.sum.tokens > $1.sum.tokens }
    }

    /// What has to be said of a list that the server cut off. With one that searches, all of them were looked at.
    func capped(search: String) -> String? {
        guard sessions_truncated == true else { return nil }
        let n = numbers.whole(Double(by_session.count))
        if let sessions_matched { return say("sessions.first", ["n": n, "total": numbers.whole(sessions_matched)]) }
        return say(search.trimmingCharacters(in: .whitespaces).isEmpty ? "sessions.capped" : "sessions.searched", ["n": n])
    }
}

/// Letters as the server compares them for the apps (`loose` in tally/analytics.py), so that a list finds the same before and
/// after it is cut off: taken apart, without the accents of Latin, Greek and Cyrillic letters, and folded. It is compared by
/// code points, so that か is found in が. tests/test_app.py puts one table of words to both.
nonisolated func plain(_ text: String) -> String {
    var kept = String.UnicodeScalarView()
    for scalar in text.decomposedStringWithCompatibilityMapping.unicodeScalars where !(0x300...0x36F).contains(scalar.value) { kept.append(scalar) }
    var folded = ""
    for scalar in String(kept).folding(options: .caseInsensitive, locale: nil).unicodeScalars {
        // the old forms of some Cyrillic letters, which the system does not fold
        if (0x1C80...0x1C88).contains(scalar.value) { folded += scalar.properties.uppercaseMapping.lowercased() } else { folded.unicodeScalars.append(scalar) }
    }
    return folded
}

/// The folder is the project; where none was recorded, words for that.
nonisolated func projectName(_ id: String, _ label: String) -> String { id == "-" ? say("project.none") : label }

nonisolated struct Calls: Decodable, Sendable {
    struct Call: Decodable, Sendable, Identifiable, Hashable {
        var id: String, time: Double, source: String, agent: String, device: String, provider: String, session_id: String, session: String, project: String, project_raw: String
        @ModelName var model_label: String
        @ModelName var exact: String
        var model: String, effort: String, kind: String, calls: Double?
        var input: Double, cache_read: Double, cache_write: Double, output: Double, tokens: Double, hit_rate: Double, cost: Double, priced: Bool
        var duration_ms: Double?, ttft_ms: Double?, tps: Double?, decode_tps: Double?
        var times: Double { calls ?? 1 }
    }
    var total: Int, limit: Int, totals: Sum, rows: [Call]

    // By `limit`, which is what the server sent: fewer rows than that may have been readable here.
    /// What to ask for when the end is reached, if there is more to show.
    var next: Int? { total > limit && limit < 500 ? min(500, limit + 50) : nil }
    var isCapped: Bool { total > limit && limit >= 500 }
}

nonisolated struct Names: Decodable, Sendable {
    struct Name: Decodable, Sendable { @ModelName var id: String; @ModelName var label: String; var model: String, provider: String, company: String, asked: [String], agents: [String], efforts: [Of<Effort>] }
    struct Effort: Decodable, Sendable { var effort: String }
    struct Seen: Decodable, Sendable, Hashable { @ModelName var id: String; @ModelName var label: String; var model: String, provider: String, company: String, kind: String, first: Double, last: Double, calls: Double, asked: [String] }
    var generated_at: Double, since: Double?, names: [Of<Name>], seen: [Seen]
}

nonisolated struct Config: Decodable, Sendable {
    struct Zone: Decodable, Sendable, Identifiable { var id: String, label: String, label_en: String }
    /// How often the numbers are to be new, in seconds. `seconds` counts now; `page` and `bar` are how often a page that is open and a menu bar ask.
    struct Refresh: Decodable, Sendable, Equatable {
        static let picks = [60, 180, 300, 600]
        var seconds: Int, usual: Int, least: Int, most: Int, page: Int, bar: Int

        /// What was typed: whole seconds within the bounds, also in the digits of other keyboards.
        func read(_ text: String) -> Int? {
            let typed = text.trimmingCharacters(in: .whitespaces)
            guard typed.allSatisfy(\.isWholeNumber), let n = Int(typed.compactMap { $0.wholeNumberValue.map(String.init) }.joined()), n >= least, n <= most else { return nil }
            return n
        }
    }
    var timezone: String, offset: String, zone: String?, zones: [Zone], all_zones: [String], demo: Bool?
    var refresh: Refresh? // an older server does not know of it
    /// What the server's own clock shows: the name of its zone, which knows summer from winter, or else how far ahead it is now.
    var clock: String { zone.flatMap { $0.isEmpty ? nil : $0 } ?? offset }
}

/// One question to the server. The same question has the same answer for a while.
nonisolated struct Query: Hashable, Sendable {
    var path: String, items: [String: String]

    /// The same question, but for the number of rows.
    func isMore(of other: Query) -> Bool { path == other.path && items.merging(["limit": ""]) { $1 } == other.items.merging(["limit": ""]) { $1 } }

    func url(_ page: URL) -> URL {
        var parts = URLComponents(url: page.appending(path: path), resolvingAgainstBaseURL: false)!
        parts.queryItems = items.filter { !$0.value.isEmpty }.sorted { $0.key < $1.key }.map { URLQueryItem(name: $0.key, value: $0.value) }
        parts.percentEncodedQuery = parts.percentEncodedQuery?.replacing("+", with: "%2B") // which the server takes for a space
        return parts.url!
    }
}

/// What only a part of the usage is asked for by.
nonisolated struct Scope: Hashable, Sendable {
    var agent = "", model = "", project = "", session = "", source = ""
    var items: [String: String] { ["agent": agent, "model": model, "project": project, "session": session, "session_source": source] }
}
