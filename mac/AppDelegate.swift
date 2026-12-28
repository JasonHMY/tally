import AppKit
import SwiftUI
import WidgetKit

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let source = Source()
    private let desk = Desk.shared
    private lazy var item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private var panel: Panel?
    private var strokes = Marks.full { didSet { drawIcon() } }
    private var slot = Panel.Slot.strokes { didSet { drawIcon() } }
    private var window: NSWindow?
    private var settings: NSWindow?
    private var sights: (panel: Sight?, window: Sight?)
    private var today: (data: Overview, at: Date)?
    private var left = Date.distantPast // when the widgets were left their numbers
    private var asking: Task<Void, Never>?
    private var clock: Timer?
    private var counting: Timer?

    func applicationDidFinishLaunching(_ note: Notification) {
        let event = NSAppleEventManager.shared().currentAppleEvent
        let atLogin = event?.eventID == kAEOpenApplication && event?.paramDescriptor(forKeyword: keyAEPropData)?.enumCodeValue == keyAELaunchedAsLogInItem

        drawIcon()
        item.button?.imagePosition = .imageLeading
        let digits = NSFont.monospacedDigitSystemFont(ofSize: NSFont.systemFontSize, weight: .regular)
        item.button?.font = digits.fontDescriptor.withDesign(.rounded).flatMap { NSFont(descriptor: $0, size: 0) } ?? digits
        item.button?.setAccessibilityLabel("Tally")
        item.button?.target = self
        item.button?.action = #selector(pressed)
        item.button?.sendAction(on: [.leftMouseDown, .rightMouseDown])

        NSApp.mainMenu = mainMenu()
        source.changed = { [weak self] in self?.sourceChanged() }
        source.start()
        if source.state == .starting { sourceChanged() } // as it was before, so nobody has said so
        wake()
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(wake), name: NSWorkspace.screensDidWakeNotification, object: nil)
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(rest), name: NSWorkspace.screensDidSleepNotification, object: nil)
        if !atLogin { openWindow() }
        #if DEBUG // so that the panel can be looked at without a hand on the mouse
        if let word = ProcessInfo.processInfo.environment["TALLY_SHOW"] {
            window?.close()
            Task {
                try? await Task.sleep(for: .seconds(1))
                guard word == "panel" else { return word == "settings" ? openSettings() : openWindow() }
                pressed()
                guard let open = Double(ProcessInfo.processInfo.environment["TALLY_OPEN"] ?? "") else { return }
                try? await Task.sleep(for: .seconds(open))
                pressed()
            }
        }
        #endif
    }

    func applicationWillTerminate(_ note: Notification) { source.quit() }

    func applicationShouldHandleReopen(_ app: NSApplication, hasVisibleWindows: Bool) -> Bool {
        openWindow()
        return false
    }

    private func sourceChanged() {
        if case .ready(let page) = source.state {
            if desk.page == page { desk.forget() } // the server was started again: what it said before is asked for anew
            desk.page = page
            Task { if window == nil { await desk.need(desk.overview(), as: Overview.self) } } // so that they are there when the panel opens
        } else { desk.page = nil }
        count(source.state == .starting)
        if Store.belongs(to: Preferences.address) { WidgetCenter.shared.reloadAllTimelines() }
        asking?.cancel()
        (today, left, asking) = (nil, .distantPast, nil)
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

    /// Nobody looks at a menu bar that is dark.
    @objc private func rest() {
        clock?.invalidate()
        asking?.cancel()
        (clock, asking) = (nil, nil)
    }

    @objc private func wake() {
        clock?.invalidate()
        clock = Timer.scheduledTimer(withTimeInterval: 300, repeats: true) { [weak self] _ in MainActor.assumeIsolated { self?.askToday() } }
        clock?.tolerance = 30
        askToday()
    }

    private func askToday() {
        showToday()
        guard case .ready(let page) = source.state, !Preferences.example, asking == nil else { return }
        asking = Task {
            for pause in [2, 4, 4, 8, 8, 16, 0] { // just awake, there is no network yet
                let (heard, left) = (await hearToday(), await leaveNumbers(from: page))
                if Task.isCancelled { return }
                if heard, left { break }
                try? await Task.sleep(for: .seconds(pause))
            }
            if !Task.isCancelled { asking = nil }
        }
    }

    /// Whether today's figures are known. They are the page's own question, so that one answer does for both.
    private func hearToday() async -> Bool {
        guard Preferences.figure != .none, (today?.at ?? .distantPast).timeIntervalSinceNow < -60 else { return true }
        let query = Query(path: "api/overview", items: Scope().items.merging(["range": Span.today.rawValue, "device": "", "lists": "0"]) { $1 })
        // An answer that came too late leaves an older one kept, which is not today's figure as of now.
        guard await desk.load(query, as: Overview.self), !Task.isCancelled, let data: Overview = desk.kept(query) else { return false }
        today = (data, .now)
        showToday()
        return true
    }

    /// The widgets ask nobody, they show what is left for them here. Where there are none, once an hour is enough.
    /// Says no when nobody answered, or not with the numbers.
    private func leaveNumbers(from page: URL) async -> Bool {
        guard Store.folder != nil, left.timeIntervalSinceNow < -240 else { return true }
        let shown = await withCheckedContinuation { done in WidgetCenter.shared.getCurrentConfigurations { done.resume(returning: (try? $0.get().isEmpty) == false) } }
        guard shown || left.timeIntervalSinceNow < -3600 else { return true }
        guard let data = await Store.ask(page), !Task.isCancelled, let new = Store.keep(data) else { return false }
        left = .now
        if new { WidgetCenter.shared.reloadAllTimelines() }
        return true
    }

    /// A figure from yesterday, or from an hour ago, is not today's, and one from the example is nobody's.
    private func showToday() {
        let fresh = !Preferences.example && today.map { Clock.split($0.at.timeIntervalSince1970 * 1000).day == Clock.today && $0.at.timeIntervalSinceNow > -3600 } ?? false
        let text = fresh ? today!.data.text(Preferences.figure) : ""
        item.button?.title = text.isEmpty ? "" : " " + text
    }

    @objc private func pressed() {
        let event = NSApp.currentEvent
        if event?.type == .rightMouseDown || event?.modifierFlags.contains(.control) == true { return showMenu() }
        if panel == nil {
            let sight = Sight()
            let view = NSHostingView(rootView: PanelView(source: source, sight: sight, open: { [weak self] in self?.openWindow() }, settings: { [weak self] in self?.openSettings() }).environment(desk))
            view.sizingOptions = []
            let new = Panel(item, page: view)
            new.count = { [weak self] in self?.strokes ?? Marks.full }
            new.slot = { [weak self] in
                if self?.slot != $0 { self?.slot = $0 }
                self?.item.button?.highlight($0 != .strokes)
            }
            sight.watch(view.window)
            (panel, sights.panel) = (new, sight)
        }
        panel?.toggle()
        if panel?.isOpen == true { askToday() }
    }

    private func showMenu() {
        panel?.close()
        let menu = NSMenu()
        menu.addItem(withTitle: t("Open Tally"), action: #selector(openWindow), keyEquivalent: "").target = self
        menu.addItem(withTitle: t("Settings…"), action: #selector(openSettings), keyEquivalent: ",").target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: t("Quit Tally"), action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.menu = menu
        item.button?.performClick(nil)
        item.menu = nil
    }

    // MARK: windows. The app is in the Dock while one is open.

    @objc private func openWindow() {
        panel?.close()
        if window == nil {
            let sight = Sight()
            let new = NSWindow(contentViewController: bridged(WindowView(source: source, sight: sight, settings: { [weak self] in self?.openSettings() })))
            new.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
            new.title = "Tally"
            new.contentMinSize = NSSize(width: 720, height: 480)
            sight.watch(new)
            new.setContentSize(NSSize(width: 900, height: 800))
            new.center()
            new.setFrameAutosaveName("Tally")
            (window, sights.window) = (new, sight)
        }
        show(window)
    }

    @objc private func openSettings() {
        panel?.close()
        if settings == nil {
            let general = General(source: source, figureChanged: { [weak self] in self?.askToday() })
            let new = NSWindow(contentViewController: bridged(SettingsView { general }))
            new.styleMask = [.titled, .closable, .resizable, .fullSizeContentView]
            new.title = t("Settings")
            (new.contentMinSize, new.contentMaxSize) = (NSSize(width: 480, height: 360), NSSize(width: 480, height: 2000))
            new.setContentSize(NSSize(width: 480, height: min(760, (NSScreen.main?.visibleFrame.height ?? 760) - 80)))
            new.center()
            settings = new
            Task { new.makeFirstResponder(nil) } // or the address is marked, ready to be typed over
        }
        show(settings)
    }

    /// Its title and what is in its bar come from the view.
    private func bridged(_ view: some View) -> NSViewController {
        let host = NSHostingController(rootView: view.environment(desk))
        host.sceneBridgingOptions = .all
        host.sizingOptions = []
        return host
    }

    private func show(_ window: NSWindow?) {
        window?.delegate = self
        window?.isReleasedWhenClosed = false
        #if DEBUG // looked at by a script, behind the windows of whoever works here
        if ProcessInfo.processInfo.environment["TALLY_AWAY"] != nil, let window {
            (window.level, window.collectionBehavior) = (NSWindow.Level(Int(CGWindowLevelForKey(.desktopIconWindow)) + 1), [.stationary, .ignoresCycle])
            return window.orderFrontRegardless()
        }
        #endif
        NSApp.setActivationPolicy(.regular)
        NSApp.activate()
        window?.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ note: Notification) {
        let closed = note.object as? NSWindow
        if closed === window { window = nil }
        if closed === settings {
            settings?.makeFirstResponder(nil) // an address that was only typed counts too
            settings = nil
        }
        if window == nil, settings == nil { NSApp.setActivationPolicy(.accessory) }
    }

    @objc private func reload() {
        if case .failed = source.state { source.start() } else { desk.turn += 1 }
    }

    @objc private func pick(_ item: NSMenuItem) { turn(to: Place.way(to: Page.menu[(Int(item.keyEquivalent) ?? 1) - 1])) }

    private func turn(to way: [Place]) {
        let isInPanel = panel?.isOpen == true
        if !isInPanel { openWindow() }
        (isInPanel ? sights.panel : sights.window)?.path = way
    }

    /// A widget was pressed.
    func application(_ app: NSApplication, open urls: [URL]) {
        guard let way = urls.compactMap({ Place.way(to: $0) }).first else { return }
        openWindow()
        sights.window?.path = way
    }

    @objc private func search() {
        turn(to: [.page(.sessions)])
        Task { // the field comes with the page
            for _ in 0..<20 {
                if let window = NSApp.keyWindow, let field = window.contentView?.superview?.searchField { window.makeFirstResponder(field); return }
                try? await Task.sleep(for: .milliseconds(50))
            }
        }
    }

    // MARK: menus

    private func mainMenu() -> NSMenu {
        let bar = NSMenu()
        @discardableResult func add(_ title: String, _ items: [(String, Selector, String)?]) -> NSMenu {
            let menu = NSMenu(title: title)
            for entry in items {
                guard let (name, action, key) = entry else { menu.addItem(.separator()); continue }
                menu.addItem(withTitle: name, action: action, keyEquivalent: key)
            }
            bar.addItem(withTitle: title, action: nil, keyEquivalent: "").submenu = menu
            return menu
        }
        let others = #selector(NSApplication.hideOtherApplications(_:))
        add("Tally", [
            (t("About Tally"), #selector(NSApplication.orderFrontStandardAboutPanel(_:)), ""), nil,
            (t("Settings…"), #selector(openSettings), ","), nil,
            (t("Hide Tally"), #selector(NSApplication.hide(_:)), "h"), (t("Hide Others"), others, "h"),
            (t("Show All"), #selector(NSApplication.unhideAllApplications(_:)), ""), nil,
            (t("Quit Tally"), #selector(NSApplication.terminate(_:)), "q"),
        ]).items.first { $0.action == others }?.keyEquivalentModifierMask = [.command, .option]
        add(t("Edit"), [
            (t("Undo"), Selector(("undo:")), "z"), (t("Redo"), Selector(("redo:")), "Z"), nil,
            (t("Cut"), #selector(NSText.cut(_:)), "x"), (t("Copy"), #selector(NSText.copy(_:)), "c"),
            (t("Paste"), #selector(NSText.paste(_:)), "v"), (t("Select All"), #selector(NSText.selectAll(_:)), "a"), nil,
            (say("search.sessions"), #selector(search), "f"),
        ])
        add(t("View"), Page.menu.enumerated().map { ($1.name, #selector(pick), String($0 + 1)) } + [nil, (t("Reload"), #selector(reload), "r")])
        NSApp.windowsMenu = add(t("Window"), [
            (t("Minimize"), #selector(NSWindow.performMiniaturize(_:)), "m"), (t("Close"), #selector(NSWindow.performClose(_:)), "w"),
        ])
        return bar
    }
}

private extension NSView {
    var searchField: NSSearchField? {
        for view in subviews { if let found = view as? NSSearchField ?? view.searchField { return found } }
        return nil
    }
}
