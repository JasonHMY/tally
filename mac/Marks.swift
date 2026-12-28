import AppKit

/// The five strokes: small and in one colour for the menu bar, and as the icon of the app.
enum Marks {
    static let full = 5

    /// Where the icon lies around the small strokes when its strokes are over them, in parts of the small picture.
    static let around = CGRect(x: 0.58 / 24, y: 0.8 / 24, width: 20.9 / 24, height: 20.9 / 24)

    // As in contrib/icon/small.svg, on a grid of 24 by 24 from the top left corner.
    private static let posts = [CGRect(x: 3.4, y: 7.6, width: 2.2, height: 9.8), CGRect(x: 6.8, y: 5.9, width: 2.6, height: 13.1),
                                CGRect(x: 10.6, y: 4.1, width: 3.1, height: 16.5), CGRect(x: 15, y: 2, width: 3.8, height: 20)]
    private static let light = line(2.6, 14.9, 0.55, 21.9, 5.9, 0.95)
    private static let cut = line(2.6, 14.9, 1.4, 21.9, 5.9, 1.8)

    /// The first few strokes.
    static func image(_ count: Int, size: CGFloat = 18) -> NSImage {
        let image = NSImage(size: NSSize(width: size, height: size), flipped: true) { _ in
            NSGraphicsContext.current.map { draw(count, in: $0.cgContext, size: size, colour: .black) }
            return true
        }
        image.isTemplate = true
        return image
    }

    /// The way back into the menu bar, where the strokes were.
    static let chevron: NSImage = {
        let image = NSImage(size: NSSize(width: 18, height: 18), flipped: true) { _ in
            guard let context = NSGraphicsContext.current?.cgContext else { return false }
            context.scaleBy(x: 18 / 24, y: 18 / 24)
            context.setLineWidth(2.4)
            context.setLineCap(.round)
            context.setLineJoin(.round)
            context.addLines(between: [CGPoint(x: 6.5, y: 14.5), CGPoint(x: 12, y: 9), CGPoint(x: 17.5, y: 14.5)])
            context.strokePath()
            return true
        }
        image.isTemplate = true
        return image
    }()

    /// The icon of the app. The system's own picture of it has a margin and a shadow.
    static func icon(size: CGFloat) -> NSImage {
        let whole = Bundle.main.resourceURL.flatMap { NSImage(contentsOf: $0.appending(path: "tally/web/icon-192.png")) }
        return NSImage(size: NSSize(width: size, height: size), flipped: false) { box in
            NSBezierPath(roundedRect: box, xRadius: size * 0.2246, yRadius: size * 0.2246).addClip()
            NSGraphicsContext.current?.imageInterpolation = .high
            whole?.draw(in: box)
            return true
        }
    }

    static func picture(_ count: Int = full, size: CGFloat, colour: NSColor, scale: CGFloat) -> CGImage? {
        let pixels = Int((size * scale).rounded())
        guard let context = CGContext(data: nil, width: pixels, height: pixels, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.displayP3)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        context.translateBy(x: 0, y: CGFloat(pixels))
        context.scaleBy(x: scale, y: -scale)
        draw(count, in: context, size: size, colour: colour)
        return context.makeImage()
    }

    /// From the top left corner.
    private static func draw(_ count: Int, in context: CGContext, size: CGFloat, colour: NSColor) {
        context.saveGState()
        defer { context.restoreGState() }
        context.scaleBy(x: size / 24, y: size / 24)
        context.beginTransparencyLayer(auxiliaryInfo: nil)
        context.setFillColor(colour.cgColor)
        for post in posts.prefix(count) { context.addPath(CGPath(roundedRect: post, cornerWidth: post.width / 2, cornerHeight: post.width / 2, transform: nil)) }
        context.fillPath()
        if count >= full {
            context.setBlendMode(.clear)
            context.addPath(cut)
            context.fillPath()
            context.setBlendMode(.normal)
            context.addPath(light)
            context.fillPath()
        }
        context.endTransparencyLayer()
    }

    /// The hull of two circles: a line that gets wider.
    private static func line(_ x1: Double, _ y1: Double, _ r1: Double, _ x2: Double, _ y2: Double, _ r2: Double) -> CGPath {
        let along = atan2(y2 - y1, x2 - x1), side = acos((r1 - r2) / hypot(x2 - x1, y2 - y1))
        let path = CGMutablePath()
        path.addArc(center: CGPoint(x: x1, y: y1), radius: r1, startAngle: along + side, endAngle: along - side, clockwise: false)
        path.addArc(center: CGPoint(x: x2, y: y2), radius: r2, startAngle: along - side, endAngle: along + side, clockwise: false)
        path.closeSubpath()
        return path
    }
}
