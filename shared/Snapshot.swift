import Foundation

/// What a widget shows: how full the plans are, and what was used on each day. The answer of `api/glance`.
nonisolated struct Snapshot: Codable, Sendable {
    struct Window: Codable, Hashable, Sendable {
        var scope: String, minutes: Double, used: Double, resets: Double?
    }
    struct Plan: Codable, Hashable, Sendable {
        var provider: String, name: String, plan: String, at: Double, windows: [Window]
        var now: Double?, number: Int?, tool: String? // the time it is looked at, which of several that look the same, and its name without that: set by `plans(at:)`
    }
    struct Day: Codable, Hashable, Sendable {
        var key: String, cost: [String: Double], tokens: [String: Double]
    }
    var generated_at: Double
    var midnight: Double // when the last of the days is over, where the page counts them
    var limits: [Plan]? // a page from before 2.3 has none
    var days: [Day] // the last one is today
}

nonisolated extension Snapshot.Day {
    /// What cannot be read is empty, and the day stays: without it the one before would be taken for today.
    init(from decoder: any Decoder) throws {
        let said = try? decoder.container(keyedBy: CodingKeys.self)
        key = (try? said?.decode(String.self, forKey: .key)) ?? ""
        cost = (try? said?.decode([String: Double].self, forKey: .cost)) ?? [:]
        tokens = (try? said?.decode([String: Double].self, forKey: .tokens)) ?? [:]
    }
}

nonisolated extension Snapshot {
    init(from decoder: any Decoder) throws {
        let said = try decoder.container(keyedBy: CodingKeys.self)
        generated_at = try said.decode(Double.self, forKey: .generated_at)
        midnight = try said.decode(Double.self, forKey: .midnight)
        limits = try said.decodeIfPresent([Plan].self, forKey: .limits)
        var all = try said.decode([Day].self, forKey: .days)
        // The days follow one another, so a key that cannot be read is counted from one that can. As dates alone, in no zone.
        let key = { (date: Date) in date.formatted(.iso8601.year().month().day()) }
        let dates = all.map { day in (try? Date(day.key + "T00:00:00Z", strategy: .iso8601)).flatMap { key($0) == day.key ? $0 : nil } } // 30 February is read as a day in March
        if let i = dates.firstIndex(where: { $0 != nil }) {
            for j in all.indices where dates[j] == nil { all[j].key = key(dates[i]! + Double(j - i) * 86_400) }
        } else { all = [] }
        days = all
    }
}

nonisolated extension Snapshot {
    /// Made up, for a widget that has not been put anywhere yet.
    static let example: Snapshot = {
        let now = Date.now.timeIntervalSince1970 * 1000, hour = 3_600_000.0
        func plan(_ provider: String, _ name: String, _ used: Double, _ resets: Double) -> Plan {
            Plan(provider: provider, name: name, plan: "", at: now, windows: [Window(scope: "", minutes: 10_080, used: used, resets: now + resets * hour)])
        }
        let days = (0..<182).map { i in
            let wave = 0.55 + 0.45 * sin(Double(i) * 1.9) * cos(Double(i) * 0.37)
            let part = [("anthropic", 0.6), ("openai", 0.3), ("google", 0.1)].map { ($0.0, wave * $0.1) }
            let key = Date(timeIntervalSinceNow: Double(i - 181) * 86_400).formatted(.iso8601.year().month().day())
            return Day(key: key, cost: Dictionary(uniqueKeysWithValues: part.map { ($0.0, $0.1 * 60) }), tokens: Dictionary(uniqueKeysWithValues: part.map { ($0.0, $0.1 * 9e7) }))
        }
        return Snapshot(generated_at: now, midnight: now + 24 * hour, limits: [plan("anthropic", "Claude Code", 38, 76), plan("openai", "Codex", 71, 31), plan("google", "Antigravity", 12, 120)], days: days)
    }()

    /// The plans at that time. A window that has started again since is empty, as far as anybody knows. Two accounts of one
    /// tool are told apart by their plan, or else by a number. One without a window that can be read says nothing: it is left out,
    /// not shown as full.
    func plans(at now: Double) -> [Plan] {
        let all = limits ?? []
        return all.enumerated().map { i, plan in
            var plan = plan
            (plan.now, plan.tool) = (now, plan.name)
            let before = all[..<i].count { $0.id == plan.id }
            if all.count(where: { $0.provider == plan.provider && $0.name == plan.name }) > 1 { plan.name = plan.whole }
            if before > 0 { (plan.name, plan.number) = ("\(plan.name) \(before + 1)", before + 1) }
            plan.windows = plan.windows.map { w in
                if let resets = w.resets, resets <= now { Window(scope: w.scope, minutes: w.minutes, used: 0, resets: nil) } else { w }
            }
            return plan
        }.filter { !$0.windows.isEmpty } // last, so that the others keep their numbers
    }

    /// The plan with this id. Before 2.4 the tool was no part of it: "google" was the first one of Google, "google  2" the second.
    static func chosen(_ id: String, of plans: [Plan]) -> Plan? {
        plans.first { $0.id == id } ?? plans.enumerated().first { i, plan in
            let before = plans[..<i].count { $0.provider == plan.provider && $0.plan == plan.plan }
            return "\(plan.provider) \(plan.plan) \(before > 0 ? "\(before + 1)" : "")".trimmingCharacters(in: .whitespaces) == id
        }?.element
    }

    /// When a widget has to look different although nobody answers any more: the day is over, a window starts again, the numbers
    /// are a day old. In between the time that is left goes on, every ten minutes and later every hour, where that can be seen.
    func moments(from now: Double, of plans: Bool) -> [Double] {
        let old = generated_at + 86_400_000, hour = 3_600_000.0
        let resets = plans ? (limits ?? []).flatMap(\.windows).compactMap(\.resets) : []
        let fixed = ([midnight, old] + resets).map { $0 + 1000 } // just after it, a date is not exact
        let steps = plans ? (1..<24).map { now + Double($0) * hour / 6 } + (4...24).map { now + Double($0) * hour } : []
        var last = seen(at: now)
        return [now] + (fixed + steps).filter { $0 > now && $0 <= old + 1000 }.sorted().filter { time in
            let new = seen(at: time)
            defer { last = new }
            return fixed.contains(time) || new != last
        }
    }
    private func seen(at now: Double) -> [String] {
        plans(at: now).map { plan in "\(plan.first.shown) " + (plan.first.resets.map { Numbers(language: "en").span($0 - now, short: true) } ?? "") }
    }

    /// The largest companies. What there is no room for, or less than a hundredth, is one, if it is anything in whole percents.
    static func shares(_ sums: [(String, Double)], most: Int) -> [(String, Double)] {
        let all = sums.reduce(0) { $0 + $1.1 }
        guard all > 0 else { return [] }
        var named = sums.filter { $0.0 != "other" && $0.1 / all >= 0.01 }.sorted { $0.1 > $1.1 }
        let rest = { all - named.reduce(0) { $0 + $1.1 } }
        if named.count > most || (named.count == most && rest() / all >= 0.005) { named.removeSubrange((most - 1)...) }
        return rest() / all >= 0.005 ? named + [("other", rest())] : named
    }
}

nonisolated extension Snapshot.Window {
    var left: Double { max(0, 100 - used) }
    /// In whole points, and 0 and 100 only when it is just that.
    var shown: Double { left <= 0 || left >= 100 ? left : min(99, max(1, left.rounded())) }

    /// When nothing is left at the pace it had when it was read, if that is 10 points faster than an even one. Once that time
    /// has come nobody knows.
    func out(read: Double, now: Double) -> Double {
        if used >= 100 { return 0 }
        guard let resets else { return .infinity }
        let length = minutes * 60_000
        let gone = min(length, max(0, read - resets + length))
        let out = used - gone / length * 100 >= 10 ? read + gone * (100 - used) / used : .infinity
        return out > now ? out : .infinity
    }
}

nonisolated extension Snapshot.Plan {
    /// Two accounts of one tool differ only in their numbers, so the plan is part of it.
    var id: String { [provider, tool ?? name, plan, number.map(String.init) ?? ""].filter { !$0.isEmpty }.joined(separator: " ") }
    var whole: String { "\(name) \(plan)".trimmingCharacters(in: .whitespaces) }

    /// Which of two stops the work first.
    static func sooner(_ a: Self, _ b: Self) -> Bool { (a.out(a.first), a.first.left) < (b.out(b.first), b.first.left) }
    private func out(_ window: Snapshot.Window) -> Double { window.out(read: at, now: now ?? at) }

    /// The window that stops the work first: one that is full, or will be at this pace, or else the one with the least left. As on the page.
    var first: Snapshot.Window { windows.min { (out($0), $0.left) < (out($1), $1.left) } ?? .init(scope: "", minutes: 0, used: 0, resets: nil) }
}
