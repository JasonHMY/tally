import Foundation

/// The words of the page, which has them in web/js/lang.
nonisolated func say(_ key: String, _ holes: KeyValuePairs<String, String> = [:]) -> String {
    holes.reduce(Bundle.main.localizedString(forKey: key, value: key, table: "Page")) { $0.replacing("{\($1.key)}", with: $1.value) }
}

func listed(_ names: [String]) -> String { names.joined(separator: say("list")) }

/// A number and its unit, which is written smaller.
struct Amount: Hashable {
    var text: String, unit = ""
    var size = 0.0 // of the number itself: the digits roll up to a larger one, and down to a smaller
    /// 1.2 亿 and 1,3 s, but 1.2B, 40/s, and in English no room anywhere.
    var gap: String { unit.isEmpty || unit.hasPrefix("/") || unit.hasPrefix("%") || ["K", "M", "B"].contains(unit) || ["en", "ja", "ko"].contains(numbers.language) ? "" : "\u{a0}" }
    var whole: String { text + gap + unit }
}

extension Numbers {
    func plain(_ n: Double, _ places: Int, least: Int? = nil) -> String {
        n.formatted(.number.precision(.fractionLength((least ?? places)...places)).rounded(rule: .toNearestOrAwayFromZero).locale(locale))
    }
    func whole(_ n: Double) -> String { plain(n, 0) }

    /// 67.8 and 亿.
    func count(_ n: Double) -> Amount {
        let text = tokens(n)
        guard let end = text.lastIndex(where: { ("0"..."9").contains($0) }) else { return Amount(text: text) }
        return Amount(text: String(text[...end]), unit: text[text.index(after: end)...].trimmingCharacters(in: .whitespaces))
    }

    /// Never 100% when something is missing from it, and never 0% when there is something.
    func share(_ ratio: Double, _ places: Int = 0) -> Amount {
        let least = pow(10, -Double(places) - 2), step = 100 * least
        let text = ratio > 0 && ratio < least ? "<" + plain(step, places)
            : ratio < 1 && ratio >= 1 - least / 2 ? ">" + plain(100 - step, places) : plain(ratio * 100, places)
        return Amount(text: text, unit: "%")
    }

    /// A price as it is typed: like `rate`, but only the number.
    func typed(_ n: Double) -> String { n.formatted(.number.grouping(.never).precision(.fractionLength(0...6)).locale(locale)) }
    /// The other way round. Which sign is before the cents depends on the keyboard, so both are, and so are its digits.
    func price(_ text: String) -> Double? {
        let text = String(text.trimmingCharacters(in: .whitespaces).map { c -> Character in
            if c.unicodeScalars.first?.properties.generalCategory == .decimalNumber, let n = c.wholeNumberValue { return Character(String(n)) }
            return c == "．" ? "." : c == "，" ? "," : c
        })
        guard text.wholeMatch(of: /[0-9]+([.,٫][0-9]*)?|[.,٫][0-9]+/) != nil else { return nil }
        // Three digits after the sign that groups thousands here can be a thousand or a fraction: 1,234 in English, 1.234 in
        // German. That is not guessed. No group begins with 0, so 0.075 is clear.
        if let group = locale.groupingSeparator, text.contains(group), text.wholeMatch(of: /[1-9][0-9]{0,2}[.,][0-9]{3}/) != nil { return nil }
        return Double(text.replacing(",", with: ".").replacing("٫", with: "."))
    }

    /// What was typed into a field of a price sheet: nothing for one left empty, or as it was opened with. That keeps what
    /// holds, which may have more places than are shown, or be another day's rate by now.
    func price(_ text: String, was: Double?) -> Double? { was.map(typed) == text ? nil : price(text) }

    /// What a price sheet sends: all four, so that a hub from before 2.8 takes none of them for 0, and in `kept` those
    /// nobody typed. An empty one of a model without a price goes as the input.
    func sheet(_ texts: [String: String], opened: [String: Double]) -> (rates: [String: Double], kept: [String]) {
        var rates: [String: Double] = [:], kept: [String] = []
        for key in ["input", "output", "cache_read", "cache_write"] {
            if let typed = price(texts[key] ?? "", was: opened[key]) {
                rates[key] = typed
            } else if let held = opened[key] ?? rates["input"] {
                rates[key] = held
                kept.append(key)
            }
        }
        return (rates, kept)
    }

    /// What a million tokens cost: $4, $0.20 and $0.075, never $0.2.
    func rate(_ n: Double) -> String {
        n.formatted(.currency(code: "USD").presentation(.narrow).precision(.fractionLength(((n * 1e6).rounded().truncatingRemainder(dividingBy: 1e6) == 0 ? 0 : 2)...6)).locale(locale))
    }

    func length(_ ms: Double?) -> Amount? {
        guard let ms, ms > 0 else { return nil }
        let s = ms / 1000
        let (n, unit) = s < 1 ? (ms.rounded(), "ms") : s < 60 ? (s, "s") : s < 3600 ? ((s / 60).rounded(), "min") : s < 172_800 ? (s / 3600, "h") : (s / 86400, "d")
        return Amount(text: plain(n, n < 10 ? 1 : 0, least: 0), unit: say("span." + unit))
    }

    func speed(_ n: Double?) -> String? { n.flatMap { $0 > 0 ? say("d.speedValue", ["n": plain($0, 0)]).replacing(" ", with: "\u{a0}") : nil } }

    /// How long since, without "ago". Nothing within the first minute.
    func since(_ ms: Double) -> String {
        let min = Int((Date.now.timeIntervalSince1970 * 1000 - ms) / 60_000)
        if min < 1 { return "" }
        let (key, n) = min < 60 ? ("min", min) : min < 2880 ? ("hour", min / 60) : ("day", min / 1440)
        return say("ago." + key, ["n": whole(Double(n))]).replacing(" ", with: "\u{a0}")
    }

    // MARK: days

    private func text(_ day: String, _ style: (Date.FormatStyle) -> Date.FormatStyle) -> String {
        guard let date = try? Date(day + "T00:00:00Z", strategy: .iso8601) else { return "" }
        return date.formatted(style(.init(locale: locale, timeZone: .gmt))).replacing(" ", with: "\u{a0}")
    }

    /// Without the zeros after the point: 5 亿, not 5.0 亿.
    func bare(_ text: String) -> String {
        text.replacing(try! Regex(NSRegularExpression.escapedPattern(for: locale.decimalSeparator ?? ".") + "0+(?=\\D|$)"), with: "")
    }

    /// 12/21–12/27, where there is little room. In Chinese, Japanese and Korean the month is first wherever one lives.
    func days(_ from: String, _ to: String) -> String {
        let locale = ["zh", "ja", "ko"].contains(language.prefix(2)) ? Locale(identifier: "en_US") : locale // Korean itself writes 12. 22.
        return [from, to].map { text($0) { $0.month(.defaultDigits).day().locale(locale) } }.joined(separator: "–")
    }

    /// 12/27, 27.12., 12月27日
    func date(_ day: String, weekday: Bool = false) -> String {
        text(day) {
            var style = $0.month(["zh", "ja", "ko"].contains(language.prefix(2)) ? .wide : .defaultDigits).day()
            if day.prefix(4) != Clock.today.prefix(4) { style = style.year() }
            return weekday ? style.weekday(.abbreviated) : style
        }
    }

    func day(_ ms: Double?) -> String { ms.map { date(Clock.split($0).day) } ?? "" }

    /// 14:20 today, 12月27日 14:20 before.
    func clock(_ ms: Double?) -> String {
        guard let ms else { return "" }
        let (day, time) = Clock.split(ms)
        return day == Clock.today ? time : date(day) + "\u{a0}" + time
    }

    /// The name of a bar: for the axis, or the whole of it.
    func name(_ bar: Bar, _ unit: String, full: Bool = false) -> String {
        let day = String(bar.id.prefix(10))
        switch unit {
        case "hour": return (full ? date(day) + "\u{a0}" : "") + bar.id.dropFirst(11).prefix(2) + ":00"
        case "month": return text(day) { $0.year().month(.abbreviated) }
        case "week" where full: return date(day) + " – " + date(bar.last)
        case "day" where full: return day == Clock.today ? say("range.today") : date(day, weekday: true)
        default: return date(day)
        }
    }
}

/// The server decides where a day starts, so clocks are shown in its zone, not the phone's.
enum Clock {
    static var zone = TimeZone.current

    static func set(_ id: String?, _ system: String?) {
        let name = id == nil || id == "system" ? system ?? "" : id!
        if let fixed = try? /(?:UTC|GMT)?([+-])(\d\d):(\d\d)/.wholeMatch(in: name) {
            zone = TimeZone(secondsFromGMT: (fixed.1 == "-" ? -60 : 60) * (Int(fixed.2)! * 60 + Int(fixed.3)!)) ?? .current
        } else { zone = TimeZone(identifier: name) ?? .current }
    }

    static func split(_ ms: Double) -> (day: String, time: String) {
        let text = Date(timeIntervalSince1970: ms / 1000).formatted(.verbatim("\(year: .padded(4))-\(month: .twoDigits)-\(day: .twoDigits) \(hour: .twoDigits(clock: .twentyFourHour, hourCycle: .zeroBased)):\(minute: .twoDigits)",
            locale: Locale(identifier: "en_US_POSIX"), timeZone: zone, calendar: Calendar(identifier: .gregorian)))
        return (String(text.prefix(10)), String(text.suffix(5)))
    }
    /// When a day begins.
    static func start(_ day: String) -> Date? {
        let n = day.split(separator: "-").compactMap { Int($0) }
        guard n.count == 3 else { return nil }
        return DateComponents(calendar: Calendar(identifier: .gregorian), timeZone: zone, year: n[0], month: n[1], day: n[2]).date
    }
    static var today: String { split(Date.now.timeIntervalSince1970 * 1000).day }
}
