import Foundation

/// Numbers as the page writes them.
nonisolated struct Numbers: Sendable {
    let language: String

    /// As in the region of this device, where it goes with the language.
    var locale: Locale { Locale(identifier: Locale.preferredLanguages.first { $0 == language || $0.hasPrefix(language + "-") } ?? language) }

    func money(_ n: Double) -> String {
        if n > 0, n < 0.01 { return "<" + money(0.01) }
        return n.formatted(FloatingPointFormatStyle<Double>.Currency(code: "USD", locale: locale).presentation(.narrow).precision(.fractionLength(n < 100 ? 2 : 0)).rounded(rule: .toNearestOrAwayFromZero))
    }

    func tokens(_ n: Double) -> String {
        let words = ["zh-Hans": [" 亿", " 万"], "zh-Hant": [" 億", " 萬"], "ja": ["億", "万"], "ko": ["억", "만"]][language]
        let steps = words.map { [(1e8, $0[0]), (1e4, $0[1])] } ?? [(1e9, "B"), (1e6, "M"), (1e3, "K")]
        guard let i = steps.firstIndex(where: { n >= $0.0 }) else { return plain(n, places: 0) }
        let (size, unit) = steps[i]
        let places = (n / size * 10).rounded() < (size == 1e8 ? 10_000 : 1000) ? 1 : 0
        // 99,999,999 rounds to 1 亿, not to 10,000 万.
        if i > 0, plain(n / size, places: places) == plain(steps[i - 1].0 / size, places: places) { return plain(1, places: 1) + steps[i - 1].1 }
        return plain(n / size, places: places) + unit
    }

    func percent(_ n: Double) -> String { (n / 100).formatted(.percent.precision(.fractionLength(0)).locale(locale)) }

    /// 3.6 days, 2.3 hours, 38 minutes.
    func span(_ milliseconds: Double, short: Bool = false) -> String {
        let minutes = max(1, (milliseconds / 60_000).rounded())
        let (unit, size): (Duration.UnitsFormatStyle.Unit, Double) = minutes < 60 ? (.minutes, 1) : minutes < 2880 ? (.hours, 60) : (.days, 1440)
        let tenths = (minutes / size * 10).rounded()
        let places = tenths < 100 && tenths.truncatingRemainder(dividingBy: 10) != 0 ? 1 : 0
        let text = Duration.seconds(minutes * 60).formatted(
            .units(allowed: [unit], width: short ? .narrow : .wide, maximumUnitCount: 1, fractionalPart: .show(length: places)).locale(locale))
        return language.hasPrefix("zh") ? text.replacing(/([0-9])(\p{Han})/) { "\($0.output.1) \($0.output.2)" } : text
    }

    /// 28 Dec, for 2026-12-28.
    func day(_ key: String) -> String { date(key) { $0.month(.abbreviated).day() } }
    /// December, for the same.
    func month(_ key: String) -> String { date(key) { $0.month(.wide) } }

    private func date(_ key: String, _ style: (Date.FormatStyle) -> Date.FormatStyle) -> String {
        (try? Date(key + "T00:00:00Z", strategy: .iso8601))?.formatted(style(.init(locale: locale, timeZone: .gmt))) ?? ""
    }

    private func plain(_ n: Double, places: Int) -> String { n.formatted(.number.precision(.fractionLength(places)).rounded(rule: .toNearestOrAwayFromZero).locale(locale)) }
}
