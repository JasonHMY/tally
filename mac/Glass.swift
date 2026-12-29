import AppKit
import SwiftUI

/// What is behind the windows shows through them, as the system does it: Liquid Glass, and before macOS 26 its frosted kind.
enum Glass {
    static var isOn: Bool { Desk.shared.look.ground == .glass && !NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency }

    static func pane(round: Double) -> NSView {
        if #available(macOS 26, *) {
            let pane = NSGlassEffectView()
            pane.cornerRadius = round
            return pane
        }
        return frost(round > 0 ? .popover : .underWindowBackground)
    }

    private static func frost(_ material: NSVisualEffectView.Material) -> NSView {
        let frost = NSVisualEffectView()
        (frost.material, frost.blendingMode, frost.state) = (material, .behindWindow, .followsWindowActiveState)
        return frost
    }
}

/// Under the pages of a window.
struct Pane: NSViewRepresentable {
    func makeNSView(context: Context) -> NSView { Glass.pane(round: 0) }
    func updateNSView(_ view: NSView, context: Context) {}
}
