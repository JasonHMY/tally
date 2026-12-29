import SwiftUI

/// What is behind the pages, in which colours, and whether it is light: the same in every window of this device.
struct Look: Codable, Equatable {
    enum Ground: String, Codable, CaseIterable { case glass, colours, plain
        var name: String { switch self { case .glass: t("Glass"); case .colours: t("Gradient"); case .plain: t("Plain") } }
    }
    enum Shade: String, Codable, CaseIterable { case system, light, dark
        var name: String { switch self { case .system: t("Automatic"); case .light: t("Light"); case .dark: t("Dark") } }
        var scheme: ColorScheme? { self == .system ? nil : self == .light ? .light : .dark }
    }
    var ground = Ground.glass, theme = Theme(), shade = Shade.system

    var kept: String { (try? JSONEncoder().encode(self)).map { String(decoding: $0, as: UTF8.self) } ?? "" }
    init(_ kept: String? = nil) { if let kept, let found = try? JSONDecoder().decode(Look.self, from: Data(kept.utf8)) { self = found } }
}

/// All colours come from one, as "#rrggbb": "" is the aurora the app was born with.
struct Theme: Codable, Equatable {
    static let picks = ["", "#2F7DF6", "#12A594", "#F0803C", "#E5517D", "#7A828C"].map { Theme(id: $0) }
    var id = ""
    /// For whoever cannot see it.
    var name: String {
        guard let c = hsb else { return t("Aurora") }
        #if os(macOS)
        return NSColor(hue: c.h, saturation: c.s, brightness: c.b, alpha: 1).accessibilityName
        #else
        return UIColor(hue: c.h, saturation: c.s, brightness: c.b, alpha: 1).accessibilityName
        #endif
    }

    private var hsb: (h: Double, s: Double, b: Double)? {
        guard let hex = UInt32(id.dropFirst(), radix: 16) else { return nil }
        let (r, g, b) = (Double(hex >> 16 & 255) / 255, Double(hex >> 8 & 255) / 255, Double(hex & 255) / 255)
        let top = max(r, g, b), gap = top - min(r, g, b)
        guard gap > 0 else { return (0, 0, top) }
        let h = top == r ? (g - b) / gap : top == g ? 2 + (b - r) / gap : 4 + (r - g) / gap
        return ((h / 6 + 1).truncatingRemainder(dividingBy: 1), gap / top, top)
    }

    /// From the left to the right.
    var wash: [Color] {
        guard let c = hsb else { return [Color(light: 0xD6BDFA, dark: 0x290F61), Color(light: 0xFAB8E0, dark: 0x470D33), Color(light: 0xFFC794, dark: 0x451705)] }
        return [-0.075, 0, 0.075].map { turn in Color(light: Self.hex((c.h + turn, c.s * 0.36, 0.98)), dark: Self.hex((c.h + turn, c.s * 1.05, 0.33))) }
    }
    /// What can be pressed. The aurora leaves it to the system.
    var accent: Color? { accents.map { Color(light: $0.light, dark: $0.dark) } }
    /// As near to the one that is picked as words in it can be read: on white, and on a dark card.
    var accents: (light: UInt32, dark: UInt32)? {
        guard let c = hsb else { return nil }
        var (light, dark) = ((c.h, min(1, c.s * 1.3), c.b), (c.h, c.s, max(c.b, 0.8))) // darker alone, orange would be brown
        while Self.contrast(Self.hex(light), 0xFFFFFF) < 4.5 { light.2 -= 0.02 }
        while Self.contrast(Self.hex(dark), 0x2C2C2E) < 4.5 { if dark.2 < 0.98 { dark.2 += 0.02 } else { dark.1 -= 0.02 } }
        return (Self.hex(light), Self.hex(dark))
    }
    static func contrast(_ a: UInt32, _ b: UInt32) -> Double {
        let light = { (hex: UInt32) in
            let part = { (shift: UInt32) in let x = Double(hex >> shift & 255) / 255; return x <= 0.04045 ? x / 12.92 : pow((x + 0.055) / 1.055, 2.4) }
            return 0.2126 * part(16) + 0.7152 * part(8) + 0.0722 * part(0) + 0.05
        }
        let (x, y) = (light(a), light(b))
        return max(x, y) / min(x, y)
    }
    /// As it is picked.
    var swatch: AnyShapeStyle { hsb.map { AnyShapeStyle(Color(hue: $0.h, saturation: $0.s, brightness: $0.b)) } ?? AnyShapeStyle(LinearGradient(colors: [Color(light: 0x8C5CF5, dark: 0x8C5CF5), Color(light: 0xFA549E, dark: 0xFA549E), Color(light: 0xFF9438, dark: 0xFF9438)], startPoint: .topLeading, endPoint: .bottomTrailing)) }

    private static func hex(_ c: (Double, Double, Double)) -> UInt32 {
        let h = (c.0 + 1).truncatingRemainder(dividingBy: 1) * 6, s = min(1, c.1), v = c.2
        let part = { (n: Double) in let k = (n + h).truncatingRemainder(dividingBy: 6); return UInt32(((v - v * s * max(0, min(k, 4 - k, 1))) * 255).rounded()) }
        return part(5) << 16 | part(3) << 8 | part(1)
    }
}
