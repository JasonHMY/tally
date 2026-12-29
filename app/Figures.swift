import Foundation

extension Sum {
    /// An amount with a "+" behind it: some of the usage has no price.
    var isShort: Bool { cost != 0 && unpriced > 0 }
}

/// What a model, a company or a stretch of time can be measured by.
enum Figure: String, CaseIterable, Identifiable, Hashable {
    case cost, tokens, speed, first, calls, hit, output, read, write, fresh

    var id: String { rawValue }
    var name: String { say("fig." + rawValue) }
    /// A level, not an amount, so it is never stacked.
    var isLevel: Bool { [.speed, .first, .hit].contains(self) }

    /// The number, or nothing when nobody knows.
    func of(_ x: Sum) -> Double? {
        func ratio(_ a: Double, _ b: Double) -> Double? { b == 0 ? nil : a / b }
        return switch self {
        case .cost: x.cost != 0 ? x.cost : x.unpriced > 0 ? nil : 0
        case .tokens: x.tokens
        case .speed: (ratio(x.times[0] * 1000, x.times[1]) ?? ratio(x.times[4] * 1000, x.times[5])).flatMap { $0 == 0 ? nil : $0 }
        case .first: ratio(x.times[2], x.times[3])
        case .calls: x.calls
        case .hit: ratio(x.cache_read, x.input + x.cache_read + x.cache_write)
        case .output: x.output
        case .read: x.cache_read
        case .write: x.cache_write
        case .fresh: x.input
        }
    }

    func show(_ n: Double) -> Amount {
        var amount = text(n)
        amount.size = n
        return amount
    }

    private func text(_ n: Double) -> Amount {
        switch self {
        case .cost: Amount(text: numbers.money(n))
        case .tokens, .output, .read, .write, .fresh: numbers.count(n)
        case .speed: Amount(text: numbers.whole(n), unit: say("unit.speed"))
        case .first: Amount(text: numbers.plain(n / 1000, 1), unit: say("span.s"))
        case .calls: Amount(text: numbers.whole(n))
        case .hit: numbers.share(n, 1)
        }
    }

    /// As it stands in a table. A cost has models without a price in it, or is nothing because it is free.
    func show(_ x: Sum) -> Amount? {
        if self == .cost { return x.isEmpty ? nil : Amount(text: money(x), size: x.cost) }
        return x.isEmpty ? nil : of(x).map(show)
    }

    /// Best or most first, or the other way round. What nobody knows comes last, and before it the speeds with the waiting in
    /// them, which cannot be compared with the others.
    func before(_ a: Sum, _ b: Sum, flipped: Bool) -> Bool {
        guard let x = of(a), let y = of(b) else { return of(a) != nil && of(b) == nil }
        if self == .speed, a.waits != b.waits { return b.waits }
        return flipped != (self == .first) ? x < y : x > y
    }
}

/// Why a number does not look like the others.
enum Mark {
    case plain
    case quiet // nobody can put that right
    case waits // a speed with the waiting in it, which is not to be compared with the others
    case warns // somebody can put it right, or has to know
    var words: String { self == .waits ? say("times.whole") : "" }
}

extension Figure {
    func mark(_ x: Sum) -> Mark {
        switch self {
        case .speed where x.waits && show(x) != nil: .waits
        case .cost where x.cost == 0 && x.unpriced > 0: x.nameless == x.unpriced ? .quiet : .warns
        default: .plain
        }
    }
    /// For those who only hear it.
    func said(_ x: Sum) -> String { listed([show(x)?.whole ?? "–", mark(x).words].filter { !$0.isEmpty }) }

    /// All there is to say of one thing, but the figure that is large already. On the pages behind the cache its parts as well.
    static func others(_ key: String, but picked: Figure) -> [Figure] {
        [.tokens, .cost, .speed, .first, .hit, .read, .write, .fresh, .output, .calls].filter { $0 != picked && (key == "cache" || ![.read, .write, .fresh].contains($0)) }
    }
}

func money(_ x: Sum) -> String {
    if x.unpriced > 0, x.cost == 0 { return say("cost.none") }
    return x.cost == 0 ? say("cost.free") : numbers.money(x.cost) + (x.unpriced > 0 ? "+" : "")
}

extension Calls.Call {
    /// With the waiting in it only for a model that never says when its first output came: it is not to be compared with the
    /// others. As on the page. Nothing until the models are known.
    var waits: Bool { (decode_tps ?? 0) <= 0 }
    func speed(in data: Overview?) -> Double? {
        if !waits { return decode_tps }
        guard let data else { return nil }
        return data.by_model.first { $0.id == model }?.sum.waits == false ? nil : tps
    }
}

extension Of where Who == Overview.Model {
    /// Some of its calls can have come with a price and others not.
    var lacksPrice: Bool { !who.priced || sum.unpriced > 0 }
    /// Its amount rests on a price that was only assumed.
    var isGuess: Bool { if case .guess = who.rates?["assumed"], !who.reported_cost { true } else { false } }
    /// And somebody can set one.
    var wantsPrice: Bool { who.id != ModelName.none && lacksPrice }
}

extension Sum {
    /// Speed without a known first output has the waiting in it.
    var waits: Bool { times[1] == 0 && times[5] > 0 }
}

extension [Shown.Item] {
    var figures: [Figure] { compactMap { Figure(rawValue: $0.id) } }
}

/// A bar of the chart: an hour, a day, or as many days as it takes to tell them apart.
struct Bar: Identifiable { var id: String, last: String, buckets: [Overview.Bucket] }

func fold(_ data: Overview) -> (unit: String, bars: [Bar]) {
    let buckets = data.buckets
    if data.unit == "hour" || buckets.count <= 62 { return (data.unit, buckets.map { Bar(id: $0.key, last: $0.key, buckets: [$0]) }) }
    let weeks = buckets.count <= 400
    var bars: [Bar] = []
    for bucket in buckets {
        if let at = bars.last, weeks ? Words.weekday(bucket.key) != 0 : at.id.prefix(7) == bucket.key.prefix(7) {
            bars[bars.count - 1].last = bucket.key
            bars[bars.count - 1].buckets.append(bucket)
        } else { bars.append(Bar(id: bucket.key, last: bucket.key, buckets: [bucket])) }
    }
    return (weeks ? "week" : "month", bars)
}

/// What the chart draws: a series for each company with a colour, and one for all the others.
struct Plot {
    static let slots = ["anthropic", "openai", "google", "xai", "other"]
    struct Series: Identifiable { var id: String, name: String, sums: [Sum], values: [Double?] }
    var unit: String, bars: [Bar], series: [Series], figure: Figure
    /// Where the first bar stands in time, in hours, days, weeks or months: the same day has the same place, however many are shown with it.
    var start: Int

    init(_ data: Overview, _ figure: Figure, of models: [Of<Overview.Model>]) {
        let (unit, bars) = fold(data)
        (self.unit, self.bars, self.figure) = (unit, bars, figure)
        start = bars.last.map { Self.place($0.id, unit) - bars.count + 1 } ?? 0 // from the end, for a day when the clocks change has no 24 hours
        series = Self.slots.compactMap { slot in
            let own = models.filter { (Self.slots.contains($0.provider) ? $0.provider : "other") == slot }
            guard !own.isEmpty else { return nil }
            let ids = Set(own.map(\.id)), names = Set(own.map(\.who.company))
            let sums = bars.map { $0.buckets.reduce(Sum()) { $0 + $1.sum(ids) } }
            // One line shows one kind of speed: where the first output is known at all, a bar without it has none.
            let waits = sums.reduce(Sum(), +).waits
            return Series(id: slot, name: names.count > 1 ? say("company.other") : names.first!, sums: sums,
                          values: sums.map { figure == .speed && $0.waits != waits ? nil : figure.of($0) })
        }
    }

    /// What a bar is made of. The last one is all of it, which has no id, where there is more than one that can be added up.
    func rows(_ i: Int) -> [(id: String, name: String, amount: Amount?)] {
        let used = series.filter { !$0.sums[i].isEmpty }
        let all = used.count > 1 && !figure.isLevel ? [("", say("total"), figure.show(used.reduce(Sum()) { $0 + $1.sums[i] }))] : []
        return used.map { ($0.id, $0.name, figure == .cost ? Amount(text: money($0.sums[i])) : $0.values[i].map(figure.show)) } + all
    }
    /// The same in words.
    func said(_ i: Int) -> String {
        let rows = rows(i)
        return rows.isEmpty ? say("chart.none") : listed(rows.map { $0.name + " " + ($0.amount?.whole ?? "–") })
    }

    private static func place(_ key: String, _ unit: String) -> Int {
        let day = Int(((try? Date(key.prefix(10) + "T00:00:00Z", strategy: .iso8601)) ?? .distantPast).timeIntervalSince1970 / 86_400)
        return switch unit {
        case "hour": day * 24 + (Int(key.dropFirst(11).prefix(2)) ?? 0)
        case "week": (day + 3) / 7 // they begin on Mondays, and 1970 on a Thursday
        case "month": (Int(key.prefix(4)) ?? 0) * 12 + (Int(key.dropFirst(5).prefix(2)) ?? 0)
        default: day
        }
    }
    var places: Range<Int> { start..<start + bars.count }

    var isEmpty: Bool { !series.contains { $0.values.contains { $0 != nil && (figure == .hit || $0! > 0) } } }
    func at(_ bar: String) -> Int? { bars.firstIndex { $0.id == bar } }
}
