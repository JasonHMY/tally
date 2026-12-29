import AppKit
import SwiftUI

/// The window: the first minutes in it, and from then on the pages.
struct FrontView: View {
    var guide: Guide, pages: WindowView

    var body: some View {
        if guide.isOn {
            GuideView(guide: guide).toolbar(removing: .title).toolbarBackgroundVisibility(.hidden, for: .windowToolbar)
        } else { pages.transition(.opacity) }
    }
}

extension Guide {
    /// Whether there was anything of the app on this Mac before.
    static var hasHistory: Bool {
        Preferences.port != 0 || Preferences.address != nil || Preferences.example || Preferences.folder != nil || FileManager.default.fileExists(atPath: Source.folder.appending(path: "tally.db").path)
    }
}

/// The dots leave the window for the menu bar.
final class Flight {
    enum End: Equatable { case spot(NSRect), away, hidden, crowded }

    private let window = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
    private let hint = CAShapeLayer()
    private var canvas: DotsCanvas?
    private var landing: Task<Void, Never>?
    private var landed: (() -> Void)? // until it was said

    init() {
        (window.isOpaque, window.hasShadow, window.backgroundColor, window.ignoresMouseEvents) = (false, false, .clear, true)
        (window.isReleasedWhenClosed, window.hidesOnDeactivate, window.animationBehavior) = (false, false, .none)
        window.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary, .transient]
        window.level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 1)
        window.contentView?.wantsLayer = true
    }

    /// Where the icon, if it can be seen, is on the screen the window is on. An icon that has no room is put beside the screen, or behind its notch; and a menu bar that
    /// hides itself takes the icon with it.
    static func end(icon: NSRect?, on screens: [(frame: NSRect, visible: NSRect, notch: NSRect?)], window: NSRect) -> End {
        guard let here = screens.first(where: { $0.frame.contains(NSPoint(x: window.midX, y: window.midY)) }) ?? screens.first else { return .crowded }
        guard here.visible.maxY < here.frame.maxY - 1 else { return .hidden }
        guard let icon, icon.width > 0, let there = screens.first(where: { $0.frame.contains(NSPoint(x: icon.midX, y: icon.midY)) }) else { return .crowded }
        // Every screen shows the same items, but not in the same places: a notch pushes them aside. A wrong place is worse than none.
        guard there.frame == here.frame else { return .away }
        return here.notch?.intersects(icon) == true ? .crowded : .spot(icon)
    }

    /// Takes the dots over from the view they are in, in the same place, and sends them to the icon. `landed` is said once, also when they
    /// are stopped on the way: the icon is empty until then.
    func start(_ dots: Dots, from view: DotsCanvas, to spot: NSRect, colour: NSColor, landed: @escaping () -> Void) {
        stop()
        guard let home = view.window else { return landed() }
        self.landed = landed
        let from = home.convertToScreen(view.convert(view.bounds, to: nil)), all = from.union(spot).insetBy(dx: -40, dy: 0).integral
        let canvas = DotsCanvas(dots)
        self.canvas = canvas
        window.setFrame(all, display: false)
        canvas.frame = NSRect(origin: .zero, size: all.size)
        canvas.corner = CGPoint(x: from.minX - all.minX, y: all.maxY - from.maxY)
        hint.removeFromSuperlayer()
        window.contentView?.addSubview(canvas)
        window.orderFrontRegardless()
        if let bar = colour.usingColorSpace(.sRGB) { dots.colours.bar = SIMD3(bar.redComponent, bar.greenComponent, bar.blueComponent) }
        dots.fly(to: CGRect(x: spot.minX - from.minX, y: from.maxY - spot.maxY, width: spot.width, height: spot.height))
        var isSeen = false
        canvas.drawn = { [weak self, weak view, weak canvas] in
            if !isSeen, let view { // not before there is a picture of them here
                (view.isHidden, view.isResting) = (true, true)
                isSeen = true
            }
            guard dots.hasLanded || dots.isAtRest, let self, let canvas, self.canvas === canvas else { return }
            canvas.drawn = {}
            land()
            landing = Task { [weak self] in // the icon is there: one picture later nobody sees them go
                guard (try? await Task.sleep(for: .milliseconds(60))) != nil else { return }
                self?.clear()
                self?.point(at: spot)
            }
        }
    }

    /// A ring around the icon, until it is pressed.
    func point(at spot: NSRect) {
        let size = 46.0, frame = NSRect(x: spot.midX - size / 2, y: spot.midY - size / 2, width: size, height: size)
        window.setFrame(frame, display: false)
        window.contentView?.layer?.addSublayer(hint)
        (hint.frame, hint.path) = (CGRect(origin: .zero, size: frame.size), CGPath(ellipseIn: CGRect(x: 3, y: 3, width: size - 6, height: size - 6), transform: nil))
        (hint.fillColor, hint.strokeColor, hint.lineWidth, hint.opacity) = (nil, NSColor(red: 0.45, green: 0.32, blue: 1, alpha: 1).cgColor, 2.5, 0)
        window.orderFrontRegardless()
        if Motion.isReduced { return hint.opacity = 0.9 }
        let (grow, fade, both) = (CABasicAnimation(keyPath: "transform.scale"), CAKeyframeAnimation(keyPath: "opacity"), CAAnimationGroup())
        (grow.fromValue, grow.toValue) = (0.35, 1.05)
        (fade.values, fade.keyTimes) = ([0, 0.95, 0, 0], [0, 0.12, 0.8, 1])
        (both.animations, both.duration, both.repeatCount, both.timingFunction) = ([grow, fade], 1.5, 40, CAMediaTimingFunction(name: .easeOut)) // a minute, and no longer
        hint.add(both, forKey: "ring")
    }

    func stop() {
        landing?.cancel()
        clear()
        hint.removeAllAnimations()
        window.orderOut(nil)
        land()
    }

    private func clear() {
        canvas?.drawn = {}
        canvas?.isResting = true
        canvas?.removeFromSuperview()
        canvas = nil
    }

    private func land() {
        let said = landed
        landed = nil
        said?()
    }
}

extension NSView {
    /// The first view of a kind in this one.
    func first<T: NSView>(_ kind: T.Type) -> T? { subviews.lazy.compactMap { $0 as? T ?? $0.first(kind) }.first }
}
