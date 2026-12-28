import Foundation

/// Today's figure for the menu bar.
struct Today: Decodable {
    struct Totals: Decodable { let cost: Double?, tokens: Double?, unpriced: Double? }
    let totals: Totals

    static func ask(_ page: URL) async -> Today? {
        var request = URLRequest(url: page.appending(path: "api/overview").appending(queryItems: [.init(name: "range", value: "today")]), timeoutInterval: 60)
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        guard let (data, answer) = try? await URLSession(configuration: .ephemeral).data(for: request),
              (answer as? HTTPURLResponse)?.statusCode == 200 else { return nil }
        return try? JSONDecoder().decode(Today.self, from: data)
    }

    func text(_ figure: Preferences.Figure) -> String {
        switch figure {
        case .none: ""
        case .cost: money(totals.cost ?? 0, unknown: (totals.unpriced ?? 0) > 0)
        case .tokens: tokens(totals.tokens ?? 0)
        }
    }

    /// As on the page: a model without a price is never counted as free.
    private func money(_ n: Double, unknown: Bool) -> String {
        if n == 0, unknown { return "" }
        let style = FloatingPointFormatStyle<Double>.Currency(code: "USD", locale: Preferences.locale)
        return n.formatted(style.presentation(.narrow).precision(.fractionLength(n < 100 ? 2 : 0))) + (unknown ? "+" : "")
    }

    private func tokens(_ n: Double) -> String {
        let words = ["zh-Hans": [" 亿", " 万"], "zh-Hant": [" 億", " 萬"], "ja": ["億", "万"], "ko": ["억", "만"]][Preferences.language]
        let units = words.map { [(1e8, $0[0]), (1e4, $0[1])] } ?? [(1e9, "B"), (1e6, "M"), (1e3, "K")]
        guard let (size, unit) = units.first(where: { n >= $0.0 }) else { return short(n, places: 0) }
        return short(n / size, places: n / size < 100 ? 1 : 0) + unit
    }

    private func short(_ n: Double, places: Int) -> String {
        n.formatted(.number.precision(.fractionLength(places)).locale(Preferences.locale))
    }
}
