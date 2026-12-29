import SwiftUI

func t(_ english: String, _ parts: CVarArg...) -> String {
    let word = Bundle.main.localizedString(forKey: english, value: english, table: nil)
    return parts.isEmpty ? word : String(format: word, arguments: parts)
}

let numbers = Numbers(language: Bundle.main.preferredLocalizations.first ?? "en")

enum Words {
    static func company(_ id: String) -> String { ["anthropic": "Anthropic", "openai": "OpenAI", "google": "Google", "xai": "xAI"][id] ?? t("Others") }

    /// As in the app and on the page: with a plus when some of it has no price, and in words when all of it has none.
    static func cost(_ sum: Double, unpriced: Double) -> String { unpriced > 0 && sum == 0 ? t("No price") : numbers.money(sum) + (unpriced > 0 ? "+" : "") }

    /// Which day of the week a day like 2026-12-28 is. Monday is 0.
    static func weekday(_ key: String) -> Int {
        var calendar = Foundation.Calendar(identifier: .gregorian)
        calendar.timeZone = .gmt
        let parts = key.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3, let day = calendar.date(from: .init(year: parts[0], month: parts[1], day: parts[2])) else { return 0 }
        return (calendar.component(.weekday, from: day) + 5) % 7
    }
}
