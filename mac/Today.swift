import Foundation

/// How often the menu bar asks, in seconds.
struct Rhythm: Equatable {
    var every = 300.0
    /// Where it asks seldom it looks at the clock in between: a figure from yesterday goes within five minutes.
    var parts: Double { (every / 300).rounded(.up) }
    var step: Double { every / parts }
    var slack: Double { step / 10 }
    /// What is no older than this is not asked for again. Never as long as the interval, or every other time would be left out.
    var fresh: Double { min(60, every / 2) }
    /// What is older than this is not today's figure any more. Never before the next one can be there.
    var old: Double { max(3600, every * 2) }
}

/// Today's figure for the menu bar.
extension Overview {
    func text(_ figures: [Preferences.Figure]) -> String { figures.map(text).filter { !$0.isEmpty }.joined(separator: "  ") }

    private func text(_ figure: Preferences.Figure) -> String {
        switch figure {
        case .icon: ""
        case .cost: totals.cost == 0 && totals.unpriced > 0 ? "" : numbers.money(totals.cost) + (totals.unpriced > 0 ? "+" : "") // as on the page: a model without a price is never counted as free
        case .tokens: numbers.tokens(totals.tokens)
        case .limit: left.map { t("%@ left", numbers.share($0 / 100).whole) } ?? "" // as in the page: what is left is never 0%
        }
    }

    /// Of the window that has the least left. What was read long ago only counts where nothing newer is known.
    private var left: Double? {
        let now = Date.now.timeIntervalSince1970 * 1000
        let plans = plans(now), known = plans.filter { !$0.isOld }
        return (known.isEmpty ? plans : known).flatMap(\.windows).map(\.left).min()
    }
}
