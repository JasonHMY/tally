import Foundation

/// What a widget shows: how full the plans are, and what was used on each day. The answer of `api/glance`.
nonisolated struct Snapshot: Codable, Sendable {
    struct Window: Codable, Hashable, Sendable {
        var scope: String, minutes: Double, used: Double, resets: Double?
        var at: Double? // when it was read, if that is longer ago than for the plan as a whole
    }
    struct Plan: Codable, Hashable, Sendable {
        var provider: String, name: String, plan: String, at: Double, windows: [Window]
        var seat: Int? // where the tool that asks for several accounts has it, whatever becomes of the others. Not every tool says so
        var now: Double?, number: Int?, tool: String? // the time it is looked at, which of several that look the same, and its name without what tells it apart: set by `plans(at:)`
        var place: Int?, phase: Phase?, pin: String? // also set there: which of them it is, if that is certain, when its longest window starts again, and what a widget keeps to find it by
    }
    /// Two accounts are told apart by this: in which minute of its longest window, counted from 1970, it starts again.
    struct Phase: Codable, Hashable, Sendable {
        var length: Int, minute: Int
        /// Two tools say the same moment a little differently.
        func isAlike(_ other: Phase) -> Bool {
            let apart = abs(minute - other.minute)
            return length == other.length && min(apart, length - apart) <= 10
        }
    }
    struct Day: Codable, Hashable, Sendable {
        var key: String, cost: [String: Double], tokens: [String: Double]
        var unpriced = 0.0 // how many tokens have no price. A page up to 2.7.1 does not say
    }
    var generated_at: Double
    var midnight: Double // when the last of the days is over, where the page counts them
    var limits: [Plan]? // a page from before 2.3 has none
    var days: [Day] // the last one is today
    var from: String? // whose numbers these are, once they are kept: see `Store.source`
}

nonisolated extension Snapshot.Day {
    /// What cannot be read is empty, and the day stays: without it the one before would be taken for today.
    init(from decoder: any Decoder) throws {
        let said = try? decoder.container(keyedBy: CodingKeys.self)
        key = (try? said?.decode(String.self, forKey: .key)) ?? ""
        cost = (try? said?.decode([String: Double].self, forKey: .cost)) ?? [:]
        tokens = (try? said?.decode([String: Double].self, forKey: .tokens)) ?? [:]
        unpriced = (try? said?.decode(Double.self, forKey: .unpriced)) ?? 0
    }
}

nonisolated extension Snapshot {
    init(from decoder: any Decoder) throws {
        let said = try decoder.container(keyedBy: CodingKeys.self)
        generated_at = try said.decode(Double.self, forKey: .generated_at)
        midnight = try said.decode(Double.self, forKey: .midnight)
        limits = try said.decodeIfPresent([Plan].self, forKey: .limits)
        from = try said.decodeIfPresent(String.self, forKey: .from)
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
    /// Read more than an hour before. As on the page.
    static func isOld(_ read: Double, _ now: Double) -> Bool { now - read > 3_600_000 }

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

    /// The plans at that time. A window that has started again since is empty, as far as anybody knows. Accounts of one tool are
    /// told apart by their plan, those with the same one by a number, as on the page. One without a window that can be read says
    /// nothing: it is left out, not shown as full.
    func plans(at now: Double) -> [Plan] {
        let all = limits ?? [], phases = all.map(\.ownPhase)
        /// Which one of those that look the same. Where a seat is empty nobody knows whose it was, nor which of the others was the
        /// second one then. Who has only one is not left without it: for that one no number was ever kept.
        func place(_ i: Int) -> Int? {
            let tool = all.filter { $0.provider == all[i].provider && $0.name == all[i].name }, seats = Set(tool.compactMap(\.seat))
            guard tool.count == 1 || seats.count == seats.max() ?? 0 else { return nil }
            return 1 + all.indices.count { all[$0].base == all[i].base && (all[$0].seat ?? .max, $0) < (all[i].seat ?? .max, i) }
        }
        return all.enumerated().map { i, plan in
            var plan = plan
            let same = { (x: Plan) in (x.provider, x.name, x.plan) == (all[i].provider, all[i].name, all[i].plan) }
            let alike = all.count(where: same), accounts = all.count { $0.provider == plan.provider && $0.name == plan.name }
            (plan.now, plan.tool) = (now, plan.name)
            if alike > 1 { plan.number = all[...i].count(where: same) }
            (plan.place, plan.phase) = (place(i), phases[i])
            // Only what no other one has tells it from them.
            let seat = plan.seat.flatMap { seat in all.count { same($0) && $0.seat == seat } == 1 ? seat : nil }
            let phase = phases[i].flatMap { own in all.indices.count { same(all[$0]) && phases[$0]?.isAlike(own) == true } == 1 ? own : nil }
            if alike == 1 || seat != nil || phase != nil {
                plan.pin = [plan.base, seat.map { "\($0)" } ?? "", phase.map { "\($0.length):\($0.minute)" } ?? "", alike == 1 ? "alone" : ""].joined(separator: "|")
            }
            if accounts > alike { plan.name = plan.whole } else if let n = plan.number { plan.name += " \(n)" }
            plan.windows = plan.windows.map { w in
                if let resets = w.resets, resets <= now { Window(scope: w.scope, minutes: w.minutes, used: 0, resets: nil, at: w.at) } else { w }
            }
            return plan
        }.filter { !$0.windows.isEmpty } // last, so that the others keep their numbers
    }

    /// The plan that a widget is about, by its pin. Nothing where that is not certain, or where its seat says one and the time its
    /// week starts again says another: the numbers of another account are worse than none. A new time alone says nothing, since
    /// for some tools a week begins with the first call.
    ///
    /// Up to 2.7.1 a widget kept the first or the second one of those there were, and before 2.4 the tool was no part of it:
    /// "google" was the first one of Google, "google  2" the second.
    static func chosen(_ id: String, of plans: [Plan]) -> Plan? {
        let parts = id.split(separator: "|", omittingEmptySubsequences: false).map(String.init)
        guard parts.count == 4 else {
            return plans.first { plan in plan.place.map { plan.base + ($0 > 1 ? " \($0)" : "") } == id } ?? plans.enumerated().first { i, plan in
                let counted = plans[...i].filter { $0.provider == plan.provider && $0.plan == plan.plan }
                // Also one that is alone now can have come after another one, which was counted here.
                let isShort = { (x: Plan) in x.place == nil || (x.seat ?? 1) > 1 && !plans.contains { $0.provider == x.provider && $0.tool == x.tool && $0.seat != x.seat } }
                guard let place = plan.place, counted.count == 1 || !counted.contains(where: isShort) else { return false }
                let before = counted.count { $0.base != plan.base } + place - 1
                return "\(plan.provider) \(plan.plan) \(before > 0 ? "\(before + 1)" : "")".trimmingCharacters(in: .whitespaces) == id
            }?.element
        }
        let alike = plans.filter { $0.base == parts[0] }, seat = Int(parts[1]), time = parts[2].split(separator: ":").compactMap { Int($0) }
        let only = { (found: [Plan]) in found.count == 1 ? found[0] : nil }
        let timed = time.count == 2 ? alike.filter { $0.phase?.isAlike(.init(length: time[0], minute: time[1])) == true } : []
        let seated = seat == nil ? [] : alike.filter { $0.seat == seat }
        if let one = only(seated) { return timed.isEmpty || timed.contains(one) ? one : nil }
        if !seated.isEmpty { return only(seated.filter(timed.contains)) }
        if let one = only(timed), seat == nil || one.seat == nil { return one }
        // There never was another one, and there is none now. Where a second machine has it at another seat, the time has to be the same.
        guard parts[3] == "alone", let one = only(plans.filter { $0.provider == alike.first?.provider && ($0.tool ?? $0.name) == (alike[0].tool ?? alike[0].name) }), one.number == nil else { return nil }
        return seat == nil || one.seat == nil || timed.contains(one) ? one : nil
    }
    /// What to call one that is not there: its tool and its plan.
    static func called(_ id: String) -> String {
        let base = id.split(separator: "|").first.map(String.init) ?? id
        return base.contains(" ") ? String(base.drop { $0 != " " }.dropFirst()) : base
    }

    /// When a widget has to look different although nobody answers any more: the day is over, a window starts again, the numbers
    /// are a day old. In between the time that is left goes on, every ten minutes and later every hour, where that can be seen.
    func moments(from now: Double, of plans: Bool) -> [Double] {
        let old = generated_at + 86_400_000, hour = 3_600_000.0
        let resets = plans ? (limits ?? []).flatMap(\.windows).compactMap(\.resets) : []
        let fixed = ([midnight, old] + resets).map { $0 + 1000 } // just after it, a date is not exact
        let soon = (1..<24).map { now + Double($0) * hour / 6 }, later = (4...24).map { now + Double($0) * hour }
        let steps = plans ? soon + later : []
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
    /// has come nobody knows, and neither does anybody from a reading that is old.
    func out(read: Double, now: Double) -> Double {
        let read = at ?? read
        if used >= 100 { return 0 }
        guard let resets, !Snapshot.isOld(read, now) else { return .infinity }
        let length = minutes * 60_000
        let gone = min(length, max(0, read - resets + length))
        let out = used - gone / length * 100 >= 10 ? read + gone * (100 - used) / used : .infinity
        return out > now ? out : .infinity
    }
}

nonisolated extension Snapshot.Plan {
    fileprivate var base: String { [provider, tool ?? name, plan].filter { !$0.isEmpty }.joined(separator: " ") }
    fileprivate var ownPhase: Snapshot.Phase? {
        let longest = windows.max { ($0.minutes, $0.scope.isEmpty ? 1 : 0, $0.scope) < ($1.minutes, $1.scope.isEmpty ? 1 : 0, $1.scope) }
        guard let longest, longest.minutes >= 1, let resets = longest.resets else { return nil }
        return .init(length: Int(longest.minutes), minute: Int((resets / 60_000).truncatingRemainder(dividingBy: longest.minutes)))
    }

    /// Two accounts of one tool differ only in their numbers, so the plan is part of it. For a list, not to be kept: see `pin`.
    var id: String { [provider, tool ?? name, plan, number.map { $0 > 1 ? "\($0)" : "" } ?? ""].filter { !$0.isEmpty }.joined(separator: " ") }
    /// With its plan, also where that tells nothing apart.
    var whole: String { [tool ?? name, plan, number.map { "\($0)" } ?? ""].filter { !$0.isEmpty }.joined(separator: " ") }

    func read(_ window: Snapshot.Window) -> Double { window.at ?? at }
    func isOld(_ window: Snapshot.Window) -> Bool { Snapshot.isOld(read(window), now ?? at) }
    /// Its first window says when it was read, and nothing of what is to come.
    var isOld: Bool { isOld(first) }

    /// Which of two stops the work first. One that is old comes after all others.
    static func sooner(_ a: Self, _ b: Self) -> Bool { (a.isOld ? 1 : 0, a.out(a.first), a.first.left) < (b.isOld ? 1 : 0, b.out(b.first), b.first.left) }
    private func out(_ window: Snapshot.Window) -> Double { window.out(read: at, now: now ?? at) }

    /// The window that stops the work first: one that is full, or will be at this pace, or else the one with the least left. As on the page.
    var first: Snapshot.Window { windows.min { (out($0), $0.left) < (out($1), $1.left) } ?? .init(scope: "", minutes: 0, used: 0, resets: nil) }
}
