import Foundation

/// What is kept between launches. The page keeps its own choices by itself.
enum Preferences {
    enum Figure: String, CaseIterable { case cost, tokens, none }

    private static let store = UserDefaults.standard

    /// The address of another Tally page. Without one, this Mac's own logs are read.
    static var address: URL? {
        get { store.string(forKey: "address").flatMap(pageAddress) }
        set { store.set(newValue?.absoluteString, forKey: "address") }
    }

    /// Made-up numbers instead of either.
    static var example: Bool {
        get { store.bool(forKey: "example") }
        set { store.set(newValue, forKey: "example") }
    }

    static var folder: Data? {
        get { store.data(forKey: "folder") }
        set { store.set(newValue, forKey: "folder") }
    }

    static var figure: Figure {
        get { store.string(forKey: "figure").flatMap(Figure.init) ?? .cost }
        set { store.set(newValue.rawValue, forKey: "figure") }
    }

    static var port: Int {
        get { store.integer(forKey: "port") }
        set { store.set(newValue, forKey: "port") }
    }

    /// The page says which language it is in, so that the two never differ. Before that, the system decides.
    static var language: String {
        get { store.string(forKey: "language") ?? Bundle.main.preferredLocalizations.first ?? "en" }
        set { store.set(newValue, forKey: "language") }
    }

    /// Numbers are written as in the region of this Mac, where it goes with the language.
    static var locale: Locale {
        Locale(identifier: Locale.preferredLanguages.first { $0 == language || $0.hasPrefix(language + "-") } ?? language)
    }
}

/// In English here, in the others in `words`.
func t(_ english: String) -> String {
    Bundle.main.path(forResource: Preferences.language, ofType: "lproj").flatMap(Bundle.init)?
        .localizedString(forKey: english, value: english, table: nil) ?? english
}

/// "tally.example" and "https://tally.example/#view=calls" are both the page at https://tally.example. Without https
/// only this Mac is asked.
func pageAddress(_ text: String) -> URL? {
    let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !text.isEmpty, var parts = URLComponents(string: text.contains("://") ? text : "https://" + text),
          let host = parts.host, !host.isEmpty, parts.user == nil, parts.password == nil else { return nil }
    let here = ["127.0.0.1", "localhost"].contains(host)
    guard parts.scheme == "https" || (parts.scheme == "http" && here) else { return nil }
    (parts.path, parts.query, parts.fragment) = ("/", nil, nil)
    return parts.url
}
