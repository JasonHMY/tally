import AppKit

// Until 2.3 the language was picked in the page. It is the system's setting for this app now.
if let picked = UserDefaults.standard.string(forKey: "language") {
    UserDefaults.standard.set([picked], forKey: "AppleLanguages")
    UserDefaults.standard.removeObject(forKey: "language")
}
let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
