import AppKit

/// The panel under the menu bar item. It grows out of the item and takes the five strokes with it: they leave the menu bar,
/// become the icon of the app at the head of the panel while it is open, and are the last to go back.
final class Panel: NSObject, NSWindowDelegate {
    enum Slot { case strokes, empty, chevron }

    /// What the menu bar shows where the strokes were.
    var slot: (Slot) -> Void = { _ in }
    /// How many strokes it shows: fewer while they are counted.
    var count: () -> Int = { Marks.full }
    var isOpen: Bool { card.target == 1 }
    /// Closed, and nothing is still on its way.
    var isAway: Bool { !window.isVisible }

    private static let size = NSSize(width: 440, height: 720)
    fileprivate static let round = 22.0
    private static let margin = NSSize(width: 56, height: 64) // around the panel, for its shadow
    private static let mark = NSRect(x: 24, y: 10, width: 24, height: 24) // from the top left corner
    #if DEBUG // looked at by a script, behind the windows of whoever works here: see AppDelegate.show
    fileprivate static let isBehind = ProcessInfo.processInfo.environment["TALLY_AWAY"] != nil
    private static let isStill = ProcessInfo.processInfo.environment["TALLY_STILL"] != nil // where another window covers it, nothing would move
    private static let place = Double(ProcessInfo.processInfo.environment["TALLY_AT"] ?? "") // for a picture with what is behind it
    #else
    private static let place: Double? = nil
    fileprivate static let isBehind = false
    private static let isStill = false
    #endif

    private let item: NSStatusItem
    private let window = Window(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
    private let between = Window(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
    private let shadow = CALayer()
    private let sheet = Sheet()
    private let standing = NSImageView(image: Marks.icon(size: Panel.mark.width))
    private let (leaving, arriving) = (CALayer(), CALayer()) // the strokes in the colour of the menu bar, over the icon
    private var card = Spring()
    private var strokes = Spring()
    private var link: CADisplayLink?
    private var last = 0.0
    private var clicks: Any?
    private var (from, to, stem) = (NSRect.zero, NSRect.zero, NSPoint.zero)
    private var flies = true // no strokes in the menu bar, no way for them
    private var ahead: pid_t? // the app in front when it was opened
    private var (ground, bar) = (NSRect.zero, NSRect.zero) // the screen it is on, and where the window of the item really is

    init(_ item: NSStatusItem, page: NSView) {
        self.item = item
        super.init()
        for one in [window, between] {
            (one.isOpaque, one.hasShadow, one.backgroundColor) = (false, false, .clear)
            (one.isReleasedWhenClosed, one.hidesOnDeactivate, one.animationBehavior) = (false, false, .none)
            one.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary, .transient]
            one.contentView?.wantsLayer = true
        }
        window.level = .statusBar
        window.title = "Tally"
        window.delegate = self
        window.cancel = { [weak self] in self?.close() }
        between.level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 1)
        between.ignoresMouseEvents = true
        if Self.isBehind { // as the windows, with the strokes still over the panel
            let floor = Int(CGWindowLevelForKey(.desktopIconWindow))
            for (i, one) in [window, between].enumerated() { (one.level, one.collectionBehavior) = (NSWindow.Level(floor + 1 + i), [.stationary, .ignoresCycle]) }
        }
        for layer in [arriving, leaving] { between.contentView?.layer?.addSublayer(layer) }

        shadow.shadowOpacity = 0.34
        shadow.shadowRadius = 20
        shadow.shadowOffset = CGSize(width: 0, height: -10)
        sheet.wantsLayer = true
        sheet.layer?.cornerRadius = Self.round
        sheet.layer?.cornerCurve = .continuous
        sheet.layer?.masksToBounds = true
        sheet.layer?.borderWidth = 0.5
        sheet.layerContentsRedrawPolicy = .onSetNeedsDisplay
        for view in [page, standing] { sheet.addSubview(view) }
        window.contentView?.layer?.addSublayer(shadow)
        window.contentView?.addSubview(sheet)
        page.autoresizingMask = [.width, .height]
        page.frame = sheet.bounds
        NotificationCenter.default.addObserver(self, selector: #selector(screensChanged), name: NSApplication.didChangeScreenParametersNotification, object: nil)
    }

    func toggle() { isOpen ? close() : open() }

    private func open() {
        guard let button = item.button, let window = button.window, var screen = window.screen else { return }
        // With several screens, or among the hidden items, the window may still say where the item was before (macOS 27). The press knows better.
        bar = window.frame
        if let press = NSApp.currentEvent, press.type == .leftMouseDown, press.window === window {
            let hand = NSEvent.mouseLocation
            bar.origin = NSPoint(x: hand.x - press.locationInWindow.x, y: hand.y - press.locationInWindow.y)
            screen = NSScreen.screens.first { $0.frame.contains(hand) } ?? screen
        }
        ahead = NSWorkspace.shared.frontmostApplication?.processIdentifier
        sheet.isGlass = Glass.isOn
        if isAway { place(on: screen) }
        slot(.empty)
        if Self.isBehind { self.window.orderFrontRegardless() } else { // no focus, and a press elsewhere does not close it
            self.window.makeKeyAndOrderFront(nil)
            clicks = clicks ?? NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
                // A press on the item itself is answered by the item.
                if let self, !self.bar.contains(NSEvent.mouseLocation) { self.close() }
            }
        }
        move(to: 1)
    }

    func close() {
        guard isOpen else { return }
        clicks.map(NSEvent.removeMonitor)
        clicks = nil
        slot(.empty)
        move(to: 0)
    }

    /// A sheet of the panel takes the keys for a while. Otherwise the panel is done with, if somebody went elsewhere. A menu that a
    /// script opens in another program takes the keys as well, and gives them back: nobody has done anything, so the panel stays (12-29).
    func windowDidResignKey(_ note: Notification) {
        Task {
            if !isLeft { try? await Task.sleep(for: .milliseconds(300)) } // the system may say a little later who is in front now
            if let key = NSApp.keyWindow, key === window || key.sheetParent === window || key.parent === window { return }
            if isLeft { close() }
        }
    }
    private var isLeft: Bool {
        let key = [CGEventType.keyDown, .flagsChanged].map { CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: $0) }.min()!
        return Self.isLeft(ahead, for: NSWorkspace.shared.frontmostApplication?.processIdentifier, key: key)
    }
    /// Another app is in front, or a key was just pressed, as for Spotlight. A press of the mouse elsewhere is seen by itself.
    static func isLeft(_ before: pid_t?, for now: pid_t?, key: Double) -> Bool { now != before || key < 0.5 }

    /// The screen under the panel may be gone, and with it the frames that would bring the strokes home. The system says the same whenever
    /// the Dock gets wider or narrower, which is with every app that starts or ends: that is no reason to close.
    @objc private func screensChanged() {
        guard !isAway, !NSScreen.screens.contains(where: { $0.frame == ground }) else { return }
        close()
        arrive()
    }

    // MARK: where everything is

    private func place(on screen: NSScreen) {
        let view = item.button!, image = (view.cell as? NSButtonCell)?.imageRect(forBounds: view.bounds) ?? .zero
        let (button, small) = (view.convert(view.bounds, to: nil).offsetBy(dx: bar.minX, dy: bar.minY), view.convert(image, to: nil).offsetBy(dx: bar.minX, dy: bar.minY))
        ground = screen.frame
        let edge = screen.visibleFrame.insetBy(dx: 8, dy: 0)
        let top = min(button.minY, edge.maxY) - 6
        let size = NSSize(width: Self.size.width, height: min(Self.size.height, top - edge.minY - 8))
        var left = min(max(button.midX - size.width / 2, edge.minX), edge.maxX - size.width).rounded()
        if Self.isBehind { left = Self.place ?? screen.frame.maxX - 6 }
        let panel = NSRect(x: left, y: top - size.height, width: size.width, height: size.height)
        window.setFrame(panel.insetBy(dx: -Self.margin.width, dy: -Self.margin.height), display: false)
        sheet.frame = NSRect(x: Self.margin.width, y: Self.margin.height, width: size.width, height: size.height)
        shadow.frame = sheet.frame
        shadow.shadowPath = CGPath(roundedRect: shadow.bounds, cornerWidth: Self.round, cornerHeight: Self.round, transform: nil)
        standing.frame = NSRect(x: Self.mark.minX, y: size.height - Self.mark.maxY, width: Self.mark.width, height: Self.mark.height)

        // the way of the strokes, on the screen
        let around = Marks.around
        from = NSRect(x: small.minX + around.minX * small.width, y: small.maxY - around.maxY * small.height, width: around.width * small.width, height: around.height * small.height)
        to = standing.frame.offsetBy(dx: panel.minX, dy: panel.minY)
        flies = view.image != nil
        if !flies { from = to }
        stem = NSPoint(x: button.midX - window.frame.minX, y: sheet.frame.maxY)
        between.setFrame(from.union(to).insetBy(dx: -8, dy: -8).integral, display: false)
        for layer in [leaving, arriving] { layer.contentsScale = screen.backingScaleFactor }
        arriving.contents = standing.image?.layerContents(forContentsScale: screen.backingScaleFactor)
    }

    // MARK: motion

    private func move(to end: Double) {
        (card.target, strokes.target) = (end, end)
        // Each way anew: there may be more of them by now, on a menu bar of another colour.
        item.button?.effectiveAppearance.performAsCurrentDrawingAppearance {
            leaving.contents = Marks.picture(count(), size: Self.mark.width / Marks.around.width, colour: .labelColor, scale: leaving.contentsScale)
        }
        if Self.isStill || NSWorkspace.shared.accessibilityDisplayShouldReduceMotion { return arrive() }
        draw(settled: false)
        standing.isHidden = true
        between.orderFrontRegardless()
        guard link == nil else { return }
        last = CACurrentMediaTime()
        link = window.displayLink(target: self, selector: #selector(step))
        link?.add(to: .main, forMode: .common)
    }

    /// Everything is where it was going.
    private func arrive() {
        (card.value, card.speed) = (card.target, 0)
        (strokes.value, strokes.speed) = (strokes.target, 0)
        draw(settled: true)
    }

    @objc private func step(_ link: CADisplayLink) {
        var time = min(1.0 / 30, max(0, link.targetTimestamp - last)) // a page that is still loading holds things up, it does not skip them
        #if DEBUG
        time /= Double(ProcessInfo.processInfo.environment["TALLY_SLOW"] ?? "") ?? 1
        #endif
        last = link.targetTimestamp
        // Opening, the strokes lead and the panel follows. Closing, the panel goes first.
        card.tick(time, rate: isOpen ? 20 : 27)
        strokes.tick(time, rate: isOpen ? 23 : 17)
        draw(settled: card.settled && strokes.settled)
    }

    private func draw(settled: Bool) {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        defer { CATransaction.commit() }
        let scale = 0.14 + 0.86 * card.value
        let layer = window.contentView!.layer!
        let origin = CGPoint(x: layer.anchorPoint.x * layer.bounds.width, y: layer.anchorPoint.y * layer.bounds.height)
        layer.sublayerTransform = CATransform3DConcat(CATransform3DMakeScale(scale, scale, 1),
                                                      CATransform3DMakeTranslation((stem.x - origin.x) * (1 - scale), (stem.y - origin.y) * (1 - scale), 0))
        window.alphaValue = min(1, card.value * 2.5)
        let way = strokes.value
        let now = NSRect(x: from.minX + (to.minX - from.minX) * way, y: from.minY + (to.minY - from.minY) * way,
                         width: from.width + (to.width - from.width) * way, height: from.height + (to.height - from.height) * way)
            .offsetBy(dx: -between.frame.minX, dy: -between.frame.minY)
        let around = Marks.around
        let (width, height) = (now.width / around.width, now.height / around.height)
        arriving.frame = now
        leaving.frame = NSRect(x: now.minX - around.minX * width, y: now.maxY + around.minY * height - height, width: width, height: height)
        // The strokes stay where they are, and the icon comes up around them.
        arriving.opacity = Float(min(1, way * 2.2))
        leaving.opacity = flies ? Float(1 - max(0, min(1, (way - 0.3) * 2.2))) : 0
        if isOpen, way > 0.7 || settled { slot(.chevron) }
        guard settled else { return }
        link?.invalidate()
        link = nil
        standing.isHidden = false
        if !isOpen {
            slot(.strokes)
            window.orderOut(nil)
        }
        // One frame later, so that the strokes are never gone in between.
        DispatchQueue.main.async { [self] in if link == nil { between.orderOut(nil) } }
    }
}

/// Goes to its target without passing it. It can be sent elsewhere on the way and keeps its speed.
private struct Spring {
    var (value, speed, target) = (0.0, 0.0, 0.0)
    var settled: Bool { value == target && speed == 0 }

    mutating func tick(_ time: Double, rate: Double) {
        let off = value - target
        let push = speed + rate * off
        let left = exp(-rate * time)
        value = target + (off + push * time) * left
        speed = (speed - rate * push * time) * left
        if abs(value - target) < 0.0008, abs(speed) < 0.02 { (value, speed) = (target, 0) }
    }
}

/// Its colours follow light and dark, also while the panel is open.
private final class Sheet: NSView {
    private var glass: NSView?
    var isGlass = false {
        didSet {
            guard isGlass != oldValue else { return }
            glass?.removeFromSuperview()
            glass = isGlass ? Glass.pane(round: Panel.round) : nil
            if let glass {
                (glass.frame, glass.autoresizingMask) = (bounds, [.width, .height])
                addSubview(glass, positioned: .below, relativeTo: subviews.first)
            }
            needsDisplay = true
        }
    }
    override var wantsUpdateLayer: Bool { true }
    override func updateLayer() {
        layer?.backgroundColor = isGlass ? nil : NSColor.windowBackgroundColor.cgColor
        layer?.borderColor = NSColor.labelColor.withAlphaComponent(0.14).cgColor
        layer?.borderWidth = isGlass ? 0 : 0.5
    }
}

private final class Window: NSPanel {
    var cancel: () -> Void = {}
    override var canBecomeKey: Bool { !ignoresMouseEvents && !Panel.isBehind }
    override func cancelOperation(_ sender: Any?) { cancel() }
    /// The menus of an app that is not in front get no keys.
    override func performKeyEquivalent(with event: NSEvent) -> Bool { super.performKeyEquivalent(with: event) || NSApp.mainMenu?.performKeyEquivalent(with: event) == true }
    override func performClose(_ sender: Any?) { cancel() }
    override func validateMenuItem(_ item: NSMenuItem) -> Bool { item.action == #selector(performClose(_:)) || super.validateMenuItem(item) }
    override func constrainFrameRect(_ frame: NSRect, to screen: NSScreen?) -> NSRect { frame }
}
