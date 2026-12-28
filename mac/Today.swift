import Foundation

/// Today's figure for the menu bar.
extension Overview {
    func text(_ figure: Preferences.Figure) -> String {
        switch figure {
        case .none: ""
        case .cost: totals.cost == 0 && totals.unpriced > 0 ? "" : numbers.money(totals.cost) + (totals.unpriced > 0 ? "+" : "") // as on the page: a model without a price is never counted as free
        case .tokens: numbers.tokens(totals.tokens)
        case .limit: left.map { numbers.share($0 / 100).whole } ?? "" // as in the page: what is left is never 0%
        }
    }

    /// Of the window that has the least left. What was read long ago only counts where nothing newer is known.
    private var left: Double? {
        let now = Date.now.timeIntervalSince1970 * 1000
        let plans = plans(now), known = plans.filter { !$0.isOld }
        return (known.isEmpty ? plans : known).flatMap(\.windows).map(\.left).min()
    }
}
