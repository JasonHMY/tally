import SwiftUI

/// The companies' own colours, where the page's settings have no others. OpenAI and xAI both have only black and white: xAI steps back to a grey, or nobody could tell them apart.
enum Tint {
    static func of(_ provider: String, _ colours: [String: String] = Store.colours) -> Color {
        if let own = picked(provider, colours) { return Color(light: own, dark: own) }
        return switch provider {
        case "anthropic": Color(light: 0xD97757, dark: 0xD97757)
        case "openai": Color(light: 0x0D0D0D, dark: 0xF5F5F5)
        case "google": Color(light: 0x3186FF, dark: 0x3186FF)
        case "xai": Color(light: 0x71767B, dark: 0x9BA1A6)
        default: Color(light: 0x949499, dark: 0x68686C)
        }
    }
    /// What is written on it.
    static func on(_ provider: String) -> Color {
        guard let own = picked(provider, Store.colours) else {
            return switch provider {
            case "anthropic", "google": .white
            case "openai", "xai": Color(light: 0xFFFFFF, dark: 0x0D0D0D)
            default: Color(light: 0x0D0D0D, dark: 0xFFFFFF)
            }
        }
        let part = { (shift: UInt32) in pow((Double(own >> shift & 255) / 255 + 0.055) / 1.055, 2.4) } // near enough where it is dark
        return 0.2126 * part(16) + 0.7152 * part(8) + 0.0722 * part(0) > 0.188 ? Color(light: 0x0D0D0D, dark: 0x0D0D0D) : .white
    }
    private static func picked(_ provider: String, _ colours: [String: String]) -> UInt32? {
        let known = ["anthropic", "openai", "google", "xai"].contains(provider) ? provider : "other"
        return colours[known].flatMap { UInt32($0.dropFirst(), radix: 16) }
    }
    static let surface = Color(light: 0xFFFFFF, dark: 0x1C1C1E)
    static let warn = Color(light: 0xC93400, dark: 0xFFB340)
    static let danger = Color(light: 0xD70015, dark: 0xFF6961)
    /// Small coloured words: the system's own blue is too dark for them on a dark card.
    static let word = Color(light: 0x0055C4, dark: 0x8CC2FF)
    static let quiet = Color(light: 0x3C3C43, dark: 0xEBEBF5, 0.76, 0.6)
    static let track = Color(light: 0x767680, dark: 0x767680, 0.14, 0.30)
}

/// The springs of the design library. Where less movement is asked for, what would move is simply there.
@MainActor enum Motion {
    /// Something changes its place or its size.
    static var standard: Animation? { spring(0.38) }
    /// A small change: what is picked, a row that opens.
    static var quick: Animation? { spring(0.27) }
    /// Only how much of it can be seen changes.
    static var fade: Animation { .easeInOut(duration: isReduced ? 0.15 : 0.2 * scale) }

    #if canImport(UIKit)
    private static let scale = 1.0
    static var isReduced: Bool { UIAccessibility.isReduceMotionEnabled }
    #else
    private static let scale = 0.67 // with a pointer everything is quicker
    static var isReduced: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }
    #endif
    private static func spring(_ time: Double) -> Animation? { isReduced ? nil : .spring(duration: time * scale, bounce: 0) }
}

extension Font {
    /// Every number is round, as in the design system.
    static func figure(_ size: CGFloat, _ weight: Weight = .semibold) -> Font { .system(size: size, weight: weight, design: .rounded).monospacedDigit() }
}

extension Color {
    // nonisolated: an animated colour is resolved on another thread, and asking the main actor there ends the app
    nonisolated init(light: UInt32, dark: UInt32, _ a: Double = 1, _ b: Double = 1) {
        #if canImport(UIKit)
        self.init(uiColor: UIColor { UIColor($0.userInterfaceStyle == .dark ? .init(hex: dark, b) : .init(hex: light, a)) })
        #else
        self.init(nsColor: NSColor(name: nil) { NSColor($0.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? .init(hex: dark, b) : .init(hex: light, a)) })
        #endif
    }

    nonisolated private init(hex: UInt32, _ alpha: Double) {
        self.init(.sRGB, red: Double(hex >> 16 & 255) / 255, green: Double(hex >> 8 & 255) / 255, blue: Double(hex & 255) / 255, opacity: alpha)
    }
}
