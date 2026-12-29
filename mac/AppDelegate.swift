import AppKit
import ServiceManagement
import SwiftUI
import WidgetKit

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let source = Source()
    private let desk = Desk.shared
    private lazy var item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private var panel: Panel?
    private var strokes = Marks.full { didSet { drawIcon() } }
    private var slot = Panel.Slot.strokes { didSet { drawIcon() } }
    private var hasIcon = true { didSet { if hasIcon != oldValue { drawIcon() } } } // without a figure to show there is one in any case
    private var window: NSWindow?
    private var settings: NSWindow?
    private var sights: (panel: Sight?, window: Sight?)
    private var today: (data: Overview, at: Date)?
    private var left = Date.distantPast // when the widgets were left their numbers
    private var asking: Task<Void, Never>?
    private var clock: Timer?
    private var rhythm = Rhythm()
    private var steps = 0.0 // of the clock, since it was set
    private var counting: Timer?
    private lazy var guide = Guide(desk: desk, used: Guide.hasHistory, isPhone: false, isExample: Preferences.example)
    private lazy var flight = Flight()
    private var starting: Date? // since when this Mac's own server is awaited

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
        dress()
        keepTime()
        // Before the source: one who is new has no folder for a database yet.
        Reports.shared.watch(desk) { Preferences.example ? "example" : Preferences.address != nil ? "other_page" : "this_mac" }
        source.changed = { [weak self] in self?.sourceChanged() }
        prepareGuide()
        if !guide.isWaiting { source.start() }
        if guide.step == .counting { guide.count() } // it was ended on the way
        if source.state == .starting, !guide.isWaiting { sourceChanged() } // as it was before, so nobody has said so
        wake()
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(wake), name: NSWorkspace.screensDidWakeNotification, object: nil)
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(rest), name: NSWorkspace.screensDidSleepNotification, object: nil)
        #if DEBUG // so that the panel can be looked at without a hand on the mouse. "bar": only the item, for a script that has one
        let word = ProcessInfo.processInfo.environment["TALLY_SHOW"]
        if word == "bar" { return }
        #endif
        if !atLogin { openWindow() }
        #if DEBUG
        if let word {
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
        timeStart()
        if Store.belongs(to: Preferences.address) { WidgetCenter.shared.reloadAllTimelines() }
        asking?.cancel()
        (today, left, asking) = (nil, .distantPast, nil)
        askToday()
    }

    // MARK: usage data (docs/privacy.md)

    /// How long this Mac's own server took to answer.
    private func timeStart() {
        if source.state == .starting { return starting = .now }
        guard let from = starting, case .ready = source.state, !Preferences.example, Preferences.address == nil else { return }
        starting = nil
        let seconds = Date.now.timeIntervalSince(from)
        Reports.shared.note { $0.start = $0.start ?? seconds }
    }

    /// The app was looked at: which page, and how it is set up. What is waiting goes out now.
    private func noteUse(_ sight: Sight?) {
        let reports = Reports.shared
        reports.opened()
        reports.saw(path: sight?.path ?? [])
        reports.looks(desk, ownLogs: Preferences.address == nil)
        let bar = Preferences.bar.map(\.rawValue), isAtLogin = SMAppService.mainApp.status == .enabled
        reports.note { ($0.menubar, $0.loginItem) = (bar, isAtLogin) }
        let then = reports.moment
        Task {
            let widgets = await withCheckedContinuation { done in WidgetCenter.shared.getCurrentConfigurations { done.resume(returning: (try? $0.get().map(\.kind)) ?? []) } }
            reports.note(since: then) { $0.widgets = widgets }
            await reports.flush()
        }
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
        guard hasIcon else {
            item.button?.image = nil
            return
        }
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
        setClock()
        askToday()
        Task { await desk.recheck() }
        Task { await Reports.shared.flush() } // the Mac is awake anyway
    }

    private func setClock() {
        clock?.invalidate()
        steps = 0
        clock = Timer.scheduledTimer(withTimeInterval: rhythm.step, repeats: true) { [weak self] _ in MainActor.assumeIsolated { self?.step() } }
        clock?.tolerance = rhythm.slack
    }

    private func step() {
        steps += 1
        askToday(figure: steps.truncatingRemainder(dividingBy: rhythm.parts) == 0)
    }

    /// As often as the settings of the server say, from the moment they say so.
    private func keepTime() {
        let new = withObservationTracking { Rhythm(every: Double(desk.config?.refresh?.bar ?? 300)) } onChange: { [weak self] in Task { @MainActor in self?.keepTime() } }
        guard new != rhythm else { return } // the settings come again each time the panel is opened
        rhythm = new
        guard clock != nil else { return } // nobody looks
        setClock()
        askToday()
    }

    /// The figure, and what the widgets show. In between it is only for those.
    private func askToday(figure: Bool = true) {
        showToday()
        guard case .ready(let page) = source.state, !Preferences.example, asking == nil else { return }
        asking = Task {
            for pause in [2, 4, 4, 8, 8, 16, 0] { // just awake, there is no network yet
                let (heard, left) = (figure ? await hearToday() : true, await leaveNumbers(from: page))
                if Task.isCancelled { return }
                if heard, left { break }
                try? await Task.sleep(for: .seconds(pause))
            }
            if !Task.isCancelled { asking = nil }
        }
    }

    /// Whether today's figures are known. They are the page's own question, so that one answer does for both.
    private func hearToday() async -> Bool {
        guard Preferences.bar != [.icon], (today?.at ?? .distantPast).timeIntervalSinceNow < -rhythm.fresh else { return true }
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
        let source = Store.source
        guard let data = await Store.ask(page), !Task.isCancelled, let new = Store.keep(data, of: source) else { return false }
        left = .now
        if new { WidgetCenter.shared.reloadAllTimelines() }
        return true
    }

    /// A figure from yesterday, or from hours ago, is not today's, and one from the example is nobody's.
    private func showToday() {
        let fresh = !Preferences.example && today.map { Clock.split($0.at.timeIntervalSince1970 * 1000).day == Clock.today && $0.at.timeIntervalSinceNow > -rhythm.old } ?? false
        let text = fresh ? today!.data.text(Preferences.bar) : ""
        hasIcon = text.isEmpty || Preferences.bar.contains(.icon)
        item.button?.title = !hasIcon || text.isEmpty ? text : " " + text
        NotificationCenter.default.post(name: .bar, object: text)
    }

    @objc private func pressed() {
        let event = NSApp.currentEvent
        if event?.type == .rightMouseDown || event?.modifierFlags.contains(.control) == true { return showMenu() }
        if guide.isOn, guide.step != .bar { return openWindow() }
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
        flight.stop() // before the panel takes the strokes out of the icon
        panel?.toggle()
        guard panel?.isOpen == true else { return }
        guide.opened()
        Welcome.reached(.panelOpened)
        noteUse(sights.panel)
        askToday()
        Task { await desk.recheck() }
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

    // MARK: the first minutes

    private func prepareGuide() {
        if guide.isOn { item.isVisible = true } // it may have ended while it was not
        guide.begin = { [weak self] example in
            guard let self else { return false }
            return source.begin(example: example, isFirst: guide.isFirst)
        }
        guide.renew = { [weak self] in self?.source.renew() == true }
        guide.elsewhere = { !Preferences.example && Preferences.address != nil }
        guide.source = { [weak self] in
            guard let source = self?.source else { return .waiting(nil) }
            return switch source.state {
            case .ready(let page) where self?.desk.page == page: .there
            case .failed(let why): .failed(why)
            case .asking: .failed(t("Allow Tally to read your home folder."))
            default: .waiting(source.progress)
            }
        }
        guide.reach = { [weak self] page, _ in
            (Preferences.address, Preferences.example) = (page, false)
            self?.source.start()
            NotificationCenter.default.post(name: .place, object: nil)
        }
        guide.fly = { [weak self] in self?.fly() }
        guide.hide = { [weak self] in self?.window?.performClose(nil) }
        guide.ended = { [weak self] in
            guard let self else { return }
            flight.stop()
            if slot == .empty { slot = .strokes }
            item.isVisible = true
            if !source.hasStarted { source.start() }
        }
        NotificationCenter.default.addObserver(self, selector: #selector(guideAgain), name: .guide, object: nil)
    }

    @objc private func guideAgain() {
        flight.stop()
        if let canvas = window?.contentView?.first(DotsCanvas.self) { // it was not over yet, and they had left this window
            (canvas.isHidden, canvas.isResting) = (false, false)
            canvas.take()
        }
        guide.again(isPhone: false, isExample: Preferences.example)
        settings?.performClose(nil)
        openWindow()
    }

    /// The dots become the icon. It is put there first, without its strokes, and the system takes a moment to give it a place.
    private func fly() {
        slot = .empty
        item.isVisible = true
        Task {
            var last = NSRect.null, frame = NSRect.null, isSeen = false // one that the system puts away for want of room has a place too, but cannot be seen there
            for _ in 0..<14 {
                try? await Task.sleep(for: .milliseconds(40))
                (last, frame, isSeen) = (frame, item.button?.window?.frame ?? .null, item.button?.window?.occlusionState.contains(.visible) == true)
                if frame == last, isSeen, frame.width > 10 { break }
            }
            guard guide.step == .chart, let button = item.button, let window else { // closed or passed over meanwhile
                slot = .strokes
                return guide.leave(.there)
            }
            let screens = NSScreen.screens.map { screen in
                (frame: screen.frame, visible: screen.visibleFrame, notch: screen.auxiliaryTopLeftArea.flatMap { left in
                    screen.auxiliaryTopRightArea.map { NSRect(x: left.maxX, y: left.minY, width: $0.minX - left.maxX, height: left.height) } })
            }
            switch Flight.end(icon: isSeen ? frame : nil, on: screens, window: window.frame) {
            case .spot(let place):
                guide.leave(.there)
                guard !Motion.isReduced, let canvas = window.contentView?.first(DotsCanvas.self) else {
                    slot = .strokes
                    window.contentView?.first(DotsCanvas.self)?.isHidden = true
                    return flight.point(at: strokes(in: button, at: place))
                }
                var ink = NSColor.labelColor
                button.effectiveAppearance.performAsCurrentDrawingAppearance { ink = NSColor.labelColor.usingColorSpace(.sRGB) ?? ink }
                flight.start(guide.dots, from: canvas, to: strokes(in: button, at: place), colour: ink) { self.slot = .strokes }
            case .away: stay(.away)
            case .hidden: stay(.hidden)
            case .crowded: stay(.crowded)
            }
        }
    }

    /// There is nowhere to fly to: they become the icon in the window.
    private func stay(_ seat: Guide.Seat) {
        slot = .strokes
        guide.leave(seat)
        guide.dots.gather()
    }

    /// Where the icon with its strokes is on the screen, as large as `Panel` takes it to be.
    private func strokes(in button: NSStatusBarButton, at place: NSRect) -> NSRect {
        let image = (button.cell as? NSButtonCell)?.imageRect(forBounds: button.bounds) ?? .zero, around = Marks.around
        let small = button.convert(image, to: nil).offsetBy(dx: place.minX, dy: place.minY)
        return NSRect(x: small.minX + around.minX * small.width, y: small.maxY - around.maxY * small.height, width: around.width * small.width, height: around.height * small.height)
    }

    /// Light or dark whatever the system says, if that is picked.
    private func dress() {
        withObservationTracking { NSApp.appearance = desk.look.shade.scheme.flatMap { NSAppearance(named: $0 == .dark ? .darkAqua : .aqua) } } onChange: { [weak self] in Task { @MainActor in self?.dress() } }
    }

    // MARK: windows. The app is in the Dock while one is open.

    @objc private func openWindow() {
        panel?.close()
        if window == nil {
            let sight = Sight()
            let new = NSWindow(contentViewController: bridged(FrontView(guide: guide, pages: WindowView(source: source, sight: sight, settings: { [weak self] in self?.openSettings() }))))
            new.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
            new.title = "Tally"
            new.contentMinSize = NSSize(width: 720, height: 480)
            (new.isOpaque, new.backgroundColor) = (false, .clear)
            sight.watch(new)
            new.setContentSize(NSSize(width: 900, height: 800))
            new.center()
            new.setFrameAutosaveName("Tally")
            (window, sights.window) = (new, sight)
        }
        show(window)
        if guide.isFirst, [.hello, .counting, .empty, .connect, .chart].contains(guide.step) { item.isVisible = false } // it is put there later on the way
        noteUse(sights.window)
        Task { await desk.recheck() }
    }

    @objc private func openSettings() {
        panel?.close()
        Reports.shared.note { _ in } // so that there is today's report to look at there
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
        if closed === window {
            window = nil
            flight.stop()
            item.isVisible = true // or there would be no way back
        }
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
