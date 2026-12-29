import AppKit

Preferences.moveLanguage() // before anything is said
let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
