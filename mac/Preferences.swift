import Foundation

/// What the Mac app keeps between launches, besides what `Desk` does.
enum Preferences {
    enum Figure: String, CaseIterable { case cost, tokens, limit, none }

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
}
