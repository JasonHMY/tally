import Foundation

/// What the Mac app keeps between launches, besides what `Desk` does.
enum Preferences {
    /// What the menu bar shows, in this order.
    enum Figure: String, CaseIterable { case icon, cost, tokens, limit }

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

    static var bar: [Figure] {
        get { read(bar: store.string(forKey: "bar"), figure: store.string(forKey: "figure")) }
        set { store.set(Figure.allCases.filter(newValue.contains).map(\.rawValue).joined(separator: ","), forKey: "bar") }
    }
    /// Never nothing: there would be no item left to press. Up to 2.5 it was the icon with one figure, or with none.
    static func read(bar: String?, figure: String?) -> [Figure] {
        let kept = bar.map { $0.split(separator: ",").compactMap { Figure(rawValue: String($0)) } } ?? [.icon] + (figure.map { Figure(rawValue: $0).map { [$0] } ?? [] } ?? [.cost])
        return kept.isEmpty ? [.icon] : kept
    }

    /// Until 2.3 the language was picked in the page. It is the system's setting for this app now, which says nothing of who made it: that
    /// the app was used before is written down as well (`Walk.hasPreferences`).
    static func moveLanguage() {
        guard let picked = store.string(forKey: "language") else { return }
        store.set([picked], forKey: "AppleLanguages")
        store.set(true, forKey: "used")
        store.removeObject(forKey: "language")
    }

    static var port: Int {
        get { store.integer(forKey: "port") }
        set { store.set(newValue, forKey: "port") }
    }
}
