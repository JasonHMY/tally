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

    static var figure: Figure {
        get { store.string(forKey: "figure").flatMap(Figure.init) ?? .cost }
        set { store.set(newValue.rawValue, forKey: "figure") }
    }

    static var port: Int {
        get { store.integer(forKey: "port") }
        set { store.set(newValue, forKey: "port") }
    }

    /// The page says which language it is in, so that the two never differ. Before that, the system decides.
    static var english: Bool {
        get { store.object(forKey: "english") as? Bool ?? !(Locale.preferredLanguages.first ?? "").hasPrefix("zh") }
        set { store.set(newValue, forKey: "english") }
    }
}

func t(_ chinese: String, _ english: String) -> String { Preferences.english ? english : chinese }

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
