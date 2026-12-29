import Foundation

/// The version from the App Store may only read what it has been shown, so it asks once for the home folder and
/// remembers it. The server is started afterwards and may read the same.
enum Folder {
    static let isAsked = ProcessInfo.processInfo.environment["APP_SANDBOX_CONTAINER_ID"] != nil
    /// The real one. The system's own answer is this app's container.
    static let home: URL = {
        #if DEBUG
        if let other = ProcessInfo.processInfo.environment["TALLY_HOME"] { return URL(filePath: other, directoryHint: .isDirectory) }
        #endif
        return URL(filePath: String(cString: getpwuid(getuid()).pointee.pw_dir), directoryHint: .isDirectory)
    }()
    private(set) static var url: URL?

    static func open() -> Bool {
        if !isAsked || url != nil { return true }
        var old = false
        guard let kept = Preferences.folder else { return false }
        guard let found = try? URL(resolvingBookmarkData: kept, options: .withSecurityScope, relativeTo: nil, bookmarkDataIsStale: &old),
              isHome(found), found.startAccessingSecurityScopedResource() else {
            Reports.shared.problem(.folderLost)
            return false
        }
        url = found
        if old { keep(found) }
        return true
    }

    /// The logs of all tools together are only in here, or in what this lies in.
    static func isHome(_ url: URL) -> Bool {
        let (home, other) = (home.resolvingSymlinksInPath().pathComponents, url.resolvingSymlinksInPath().pathComponents)
        return home.starts(with: other)
    }

    static func keep(_ new: URL) {
        url = new
        Preferences.folder = try? new.bookmarkData(options: [.withSecurityScope, .securityScopeAllowOnlyReadAccess])
    }
}
