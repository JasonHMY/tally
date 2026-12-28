import AppKit
import SwiftUI

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let source = Source()
    private lazy var item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private var panel: (frame: Panel, page: PageController)?
    private var strokes = Marks.full { didSet { drawIcon() } }
    private var slot = Panel.Slot.strokes { didSet { drawIcon() } }
    private var window: NSWindow?
    private var settings: NSWindow?
    private var today: (figures: Today, at: Date)?
    private var counting: Timer?

    func applicationDidFinishLaunching(_ note: Notification) {
        let event = NSAppleEventManager.shared().currentAppleEvent
        let atLogin = event?.eventID == kAEOpenApplication && event?.paramDescriptor(forKeyword: keyAEPropData)?.enumCodeValue == keyAELaunchedAsLogInItem

        drawIcon()
        item.button?.imagePosition = .imageLeading
        item.button?.font = .monospacedDigitSystemFont(ofSize: NSFont.systemFontSize, weight: .regular)
        item.button?.setAccessibilityLabel("Tally")
        item.button?.target = self
        item.button?.action = #selector(pressed)
        item.button?.sendAction(on: [.leftMouseDown, .rightMouseDown])

        NSApp.mainMenu = mainMenu()
        source.changed = { [weak self] in self?.sourceChanged() }
        source.start()
        sourceChanged()
        Timer.scheduledTimer(withTimeInterval: 300, repeats: true) { [weak self] _ in MainActor.assumeIsolated { self?.askToday() } }
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(askToday), name: NSWorkspace.didWakeNotification, object: nil)
        if !atLogin { openWindow() }
        #if DEBUG // so that the panel can be looked at without a hand on the mouse
        if let word = ProcessInfo.processInfo.environment["TALLY_SHOW"] {
            window?.close()
            Task {
                try? await Task.sleep(for: .seconds(1))
                guard word == "panel" else { return act(word) }
                pressed()
                if let script = ProcessInfo.processInfo.environment["TALLY_RUN"] {
                    try? await Task.sleep(for: .seconds(1.5))
                    panel?.page.run(script)
                }
                guard let open = Double(ProcessInfo.processInfo.environment["TALLY_OPEN"] ?? "") else { return }
                try? await Task.sleep(for: .seconds(open))
                pressed()
            }
        }
        #endif
    }

    func applicationWillTerminate(_ note: Notification) { source.stop() }

    func applicationShouldHandleReopen(_ app: NSApplication, hasVisibleWindows: Bool) -> Bool {
        openWindow()
        return false
    }

    private func sourceChanged() {
        panel?.page.update()
        (window?.contentViewController as? PageController)?.update()
        count(source.state == .starting)
        today = nil
        askToday()
    }

    // MARK: menu bar

    /// While the logs are read the first time, the icon counts.
    private func count(_ on: Bool) {
        counting?.invalidate()
        counting = nil
        strokes = Marks.full
        guard on, !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion else { return }
        counting = Timer.scheduledTimer(withTimeInterval: 0.4, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.strokes = (self.strokes + 1) % (Marks.full + 1)
            }
        }
    }

    /// The strokes are in the panel while it is open.
    private func drawIcon() {
        switch slot {
        case .strokes: item.button?.image = Marks.image(strokes)
        case .empty: item.button?.image = Marks.image(0)
        case .chevron: item.button?.image = Marks.chevron
        }
    }

    @objc private func askToday() {
        showToday()
        guard case .ready(let page) = source.state, Preferences.figure != .none, !Preferences.example else { return }
        Task {
            guard let figures = await Today.ask(page), source.state == .ready(page) else { return }
            today = (figures, .now)
            showToday()
        }
    }

    /// A figure from yesterday, or from an hour ago, is not today's, and one from the example is nobody's.
    private func showToday() {
        let fresh = !Preferences.example && today.map { Calendar.current.isDateInToday($0.at) && $0.at.timeIntervalSinceNow > -3600 } ?? false
        let text = fresh ? today!.figures.text(Preferences.figure) : ""
        item.button?.title = text.isEmpty ? "" : " " + text
    }

    @objc private func pressed() {
        let event = NSApp.currentEvent
        if event?.type == .rightMouseDown || event?.modifierFlags.contains(.control) == true { return showMenu() }
        if panel == nil {
            let page = PageController(.panel, source: source)
            page.act = { [weak self] in self?.act($0) }
            let frame = Panel(item, page: page.view)
            frame.slot = { [weak self] in
                if self?.slot != $0 { self?.slot = $0 }
                self?.item.button?.highlight($0 != .strokes)
            }
            panel = (frame, page)
        }
        panel?.frame.toggle()
        askToday()
    }

    private func showMenu() {
        let menu = NSMenu()
        menu.addItem(withTitle: t("Open Tally"), action: #selector(openWindow), keyEquivalent: "").target = self
        menu.addItem(withTitle: t("Settings…"), action: #selector(openSettings), keyEquivalent: ",").target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: t("Quit Tally"), action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.menu = menu
        item.button?.performClick(nil)
        item.menu = nil
    }

    /// What the page asks for.
    private func act(_ word: String) {
        switch word {
        case "open": openWindow()
        case "covered", "clear": panel?.frame.cover(word == "covered")
        case "settings": openSettings()
        case "example", "mine":
            Preferences.example = word == "example"
            source.start()
            NotificationCenter.default.post(name: .place, object: nil)
        default:
            let language = word == "zh" ? "zh-Hans" : word
            guard Bundle.main.localizations.contains(language), language != Preferences.language else { return }
            Preferences.language = language
            NSApp.mainMenu = mainMenu()
            showToday()
        }
    }

    // MARK: windows. The app is in the Dock while one is open.

    @objc private func openWindow() {
        panel?.frame.close()
        if window == nil {
            let page = PageController(.window, source: source)
            page.act = { [weak self] in self?.act($0) }
            let new = NSWindow(contentViewController: page)
            new.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
            new.titlebarAppearsTransparent = true
            new.titleVisibility = .hidden
            new.title = "Tally"
            new.contentMinSize = NSSize(width: 400, height: 480)
            new.setContentSize(NSSize(width: 1180, height: 800))
            new.center()
            new.setFrameAutosaveName("Tally")
            window = new
        }
        show(window)
    }

    @objc private func openSettings() {
        panel?.frame.close()
        if settings == nil {
            let view = SettingsView(changed: { [weak self] in self?.source.start() }, ask: { [weak self] in self?.source.ask() }, figureChanged: { [weak self] in self?.askToday() })
            let new = NSWindow(contentViewController: NSHostingController(rootView: view))
            new.styleMask = [.titled, .closable]
            new.title = t("Settings")
            new.center()
            settings = new
        }
        show(settings)
    }

    private func show(_ window: NSWindow?) {
        window?.delegate = self
        window?.isReleasedWhenClosed = false
        NSApp.setActivationPolicy(.regular)
        NSApp.activate()
        window?.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ note: Notification) {
        let closed = note.object as? NSWindow
        if closed === window { window = nil }
        if closed === settings { settings = nil }
        if window == nil, settings == nil { NSApp.setActivationPolicy(.accessory) }
    }

    @objc private func reload() {
        if let panel, panel.frame.isOpen { return panel.page.reload() }
        (NSApp.keyWindow?.contentViewController as? PageController)?.reload()
    }

    // MARK: menus

    private func mainMenu() -> NSMenu {
        let bar = NSMenu()
        func add(_ title: String, _ items: [(String, Selector, String)?]) {
            let menu = NSMenu(title: title)
            for entry in items {
                guard let (name, action, key) = entry else { menu.addItem(.separator()); continue }
                menu.addItem(withTitle: name, action: action, keyEquivalent: key)
            }
            bar.addItem(withTitle: title, action: nil, keyEquivalent: "").submenu = menu
        }
        add("Tally", [
            (t("About Tally"), #selector(NSApplication.orderFrontStandardAboutPanel(_:)), ""), nil,
            (t("Settings…"), #selector(openSettings), ","), nil,
            (t("Hide Tally"), #selector(NSApplication.hide(_:)), "h"),
            (t("Quit Tally"), #selector(NSApplication.terminate(_:)), "q"),
        ])
        add(t("Edit"), [
            (t("Undo"), Selector(("undo:")), "z"), (t("Redo"), Selector(("redo:")), "Z"), nil,
            (t("Cut"), #selector(NSText.cut(_:)), "x"), (t("Copy"), #selector(NSText.copy(_:)), "c"),
            (t("Paste"), #selector(NSText.paste(_:)), "v"), (t("Select All"), #selector(NSText.selectAll(_:)), "a"),
        ])
        add(t("View"), [(t("Reload"), #selector(reload), "r")])
        add(t("Window"), [
            (t("Minimize"), #selector(NSWindow.performMiniaturize(_:)), "m"), (t("Close"), #selector(NSWindow.performClose(_:)), "w"),
        ])
        return bar
    }
}
