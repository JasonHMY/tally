import Foundation

/// The first minutes with the app, step by step. A Mac counts what is on it; a phone has nothing to count and is shown the way to a page.
struct Walk: Equatable {
    enum Step: String { case hello, counting, empty, connect, chart, bar, done }
    enum Event { case started, example, counted, nothing, connect, reached, added, opened, finished, skipped }

    let isPhone: Bool
    private(set) var step: Step
    /// Whether these are made-up numbers, which has to stand beside them.
    private(set) var isExample = false
    /// Seen by somebody who had asked for it. Their numbers are there already.
    let isAgain: Bool

    /// Nothing for whoever has been through it, or had the app before there was one: then there are numbers, or at least something they picked,
    /// from before the first look at this. An end on the way is no end: it goes on with the counting, which itself goes on where it was.
    init?(kept: String?, used: Bool, hasPreferences: Bool = false, isPhone: Bool, isExample: Bool = false) {
        guard kept != "done", kept == "begun" || !used && (kept != nil || !hasPreferences) else { return nil }
        (self.isPhone, isAgain) = (isPhone, false)
        step = kept != "begun" ? .hello : isPhone ? .connect : .counting
        self.isExample = isExample || step == .connect
    }
    init(again isPhone: Bool, isExample: Bool = false) { (self.isPhone, isAgain, self.isExample, step) = (isPhone, true, isExample, .hello) }

    /// What is written down, to go on from after an end.
    var kept: String { step == .done ? "done" : step == .hello ? "new" : "begun" }

    /// What can be picked in the app and its settings, by all the names it ever had. Not the language the system has for the app: somebody can
    /// pick that before they ever open it. The colours are where the widgets find them as well (`Store.hasColours`).
    static func hasPreferences(_ store: UserDefaults) -> Bool {
        ["bar", "figure", "look", "theme", "ground", "shade", "span", "shown", "shown.2", "tab", "english", "used"].contains { store.object(forKey: $0) != nil }
    }

    /// Says whether it led anywhere. What comes too late, or from another step, does not.
    @discardableResult mutating func take(_ event: Event) -> Bool {
        let next: Step? = switch (step, event) {
        case (_, .skipped), (_, .finished): .done
        case (.hello, .started): isPhone ? isAgain ? .chart : .connect : .counting
        case (.hello, .example), (.empty, .example): isPhone ? nil : .counting
        case (.counting, .counted): .chart
        case (.counting, .nothing): .empty
        case (.empty, .connect): .connect
        case (.hello, .connect): isPhone ? .connect : nil // its page does not answer
        case (.connect, .reached): isPhone ? .chart : .counting
        case (.chart, .added): isPhone ? nil : .bar
        case (.bar, .opened): .done
        default: nil
        }
        guard let next, step != .done else { return false }
        isExample = event == .example || next == .connect && isPhone || isExample && event != .reached
        step = next
        return true
    }
}

/// How far this Mac's server is with the logs.
nonisolated struct Progress: Decodable, Equatable, Sendable {
    struct Tool: Decodable, Equatable, Sendable, Identifiable {
        var id: String, name: String, provider: String, calls: Double
        var key: String { id + "\n" + name }
    }
    var reading = false, first = false, calls = 0.0, tools: [Tool] = []
    /// Whose logs are being read while there is no number yet, or nobody's: they are still looked for.
    var tool: String?
    /// Nobody waits for more than the first time.
    var isUnderWay: Bool { reading && first }

    init(calls: Double, tools: [Tool]) { (self.calls, self.tools) = (calls, tools) }
}

extension Progress {
    /// What is being done, for as long as there is no number to show. Without an answer the server itself is still on its way.
    static func doing(_ said: Progress?, isElsewhere: Bool) -> String {
        guard let said, said.isUnderWay else { return isElsewhere ? t("Connecting…") : t("Preparing…") }
        guard let tool = said.tool, !tool.isEmpty else { return t("Looking for logs…") }
        return t("Reading %@ logs…", tool)
    }

    /// The same of a page that does not count here. A tool has the colour of the company most of its models are from; an answer does not say
    /// how much of each, so it is that of the largest one that names the tool.
    init(_ data: Overview) {
        self.init(calls: data.totals.calls, tools: data.by_agent.filter { $0.sum.calls > 0 }.map { agent in
            Tool(id: agent.source, name: agent.label, provider: data.by_model.filter { $0.agents.contains(agent.label) }.max { $0.sum.tokens < $1.sum.tokens }?.provider ?? "", calls: agent.sum.calls)
        }.sorted { ($1.calls, $0.name) < ($0.calls, $1.name) })
    }
}

/// What is shown of it. All that is shown is true, only not all at once: one tool after the other, so that each can be read.
struct Reveal {
    static let least = 1.5, most = 4.0 // the latter from the last answer on: whatever holds it up then, nobody waits for that
    private(set) var shown: [Progress.Tool] = []
    private(set) var isReady = false
    private var since: Double, last: Double, whole: Double? // since when nothing more is to come
    var calls: Double { shown.reduce(0) { $0 + $1.calls } }

    init(at now: Double) { (since, last) = (now, now + 0.2) }

    mutating func take(_ progress: Progress, at now: Double) {
        if !progress.isUnderWay { // what is not in the last answer is not shown any more
            whole = whole ?? now
            shown.removeAll { tool in !progress.tools.contains { $0.key == tool.key } }
        }
        for i in shown.indices { if let new = progress.tools.first(where: { $0.key == shown[i].key }) { shown[i] = new } }
        let gap = min(0.34, 1.3 / Double(max(1, progress.tools.count)))
        if now - last >= gap, let next = progress.tools.first(where: { tool in !shown.contains { $0.key == tool.key } }) {
            shown.append(next)
            last = now
        }
        guard let whole else { return }
        isReady = shown.count == progress.tools.count && now - since >= Self.least && now - last >= 0.7
        if !isReady, now - whole >= Self.most { (shown, isReady) = (progress.tools, true) }
    }
}

/// The days as they are drawn, out of the page's own answer: the same bars, the same colours and the same sum as in the window afterwards.
struct Heap {
    struct Bar { var name: String, sum: Double, parts: [Double] } // the parts in the order of `Plot.slots`
    var bars: [Bar] = [], total = 0.0, title = ""

    /// Whoever began less than 30 days ago has as many days as that.
    init(_ data: Overview) {
        let plot = Plot(data, .tokens, of: data.by_model)
        let all = plot.bars.indices.map { i in
            let parts = Plot.slots.map { slot in plot.series.first { $0.id == slot }?.values[i] ?? 0 }
            return Bar(name: plot.unit == "day" ? numbers.date(String(plot.bars[i].id.prefix(10))) : numbers.name(plot.bars[i], plot.unit, full: true), sum: parts.reduce(0, +), parts: parts)
        }
        take(all, isDays: plot.unit == "day")
        total = data.totals.tokens
    }
    /// Made up, for a phone that has no page yet.
    init(_ example: Snapshot) {
        take(example.days.suffix(30).map { day in
            let parts = Plot.slots.map { day.tokens[$0] ?? 0 }
            return Bar(name: numbers.date(day.key), sum: parts.reduce(0, +), parts: parts)
        }, isDays: true)
        total = bars.reduce(0) { $0 + $1.sum }
    }

    private mutating func take(_ all: [Bar], isDays: Bool) {
        bars = Array(all.drop { $0.sum <= 0 })
        title = !isDays ? t("Usage in total") : bars.count == 1 ? t("Usage today") : t("Usage of the last %@ days", numbers.whole(Double(bars.count)))
    }

    var isEmpty: Bool { bars.isEmpty }
    var peak: Int? { bars.indices.max { (bars[$0].sum, $0) < (bars[$1].sum, $1) } }
    var parts: [Double] { Plot.slots.indices.map { slot in bars.reduce(0) { $0 + $1.parts[slot] } } }

    /// "Peak on 28 Dec · Anthropic 56%"
    var fact: String {
        guard let peak, let most = parts.indices.max(by: { parts[$0] < parts[$1] }) else { return "" }
        let whole = parts.reduce(0, +), id = Plot.slots[most]
        return t("Peak on %@ · %@ %@", bars[peak].name, id == "other" ? say("company.other") : Words.company(id), numbers.share(parts[most] / whole).whole)
    }

    /// How many of so many dots each company has in each bar. None is left over, and no day with any use goes without.
    func dots(_ count: Int) -> [[Int]] {
        let least = bars.map { $0.sum > 0 ? 1 : 0 }
        let give = Self.split(count - least.reduce(0, +), by: bars.map(\.sum))
        return bars.indices.map { Self.split(give[$0] + least[$0], by: bars[$0].parts) }
    }

    /// Whole ones, as near to the shares as they come.
    static func split(_ count: Int, by shares: [Double]) -> [Int] {
        let whole = shares.reduce(0, +)
        guard whole > 0, count > 0 else { return shares.map { _ in 0 } }
        let exact = shares.map { $0 / whole * Double(count) }
        var give = exact.map { Int($0) }
        let rest: [Double] = exact.map { $0 - $0.rounded(.down) }
        let order = exact.indices.sorted { (rest[$0], -$0) > (rest[$1], -$1) }
        for i in order.prefix(count - give.reduce(0, +)) { give[i] += 1 }
        return give
    }
}
