import AppKit

/// The menu bar icon: four strokes and one across them, or the first few of them.
enum Marks {
    static let full = 5

    static func image(_ count: Int, size: CGFloat = 18) -> NSImage {
        let image = NSImage(size: NSSize(width: size, height: size), flipped: false) { _ in
            draw(count, size: size)
            return true
        }
        image.isTemplate = true
        return image
    }

    /// The way back into the menu bar, where the strokes were.
    static let chevron: NSImage = {
        let image = NSImage(size: NSSize(width: 18, height: 18), flipped: false) { _ in
            let path = NSBezierPath()
            path.lineWidth = 1.7
            path.lineCapStyle = .round
            path.lineJoinStyle = .round
            path.move(to: NSPoint(x: 5, y: 7.2))
            path.line(to: NSPoint(x: 9, y: 11))
            path.line(to: NSPoint(x: 13, y: 7.2))
            NSColor.black.setStroke()
            path.stroke()
            return true
        }
        image.isTemplate = true
        return image
    }()

    static func picture(size: CGFloat, colour: NSColor, scale: CGFloat) -> CGImage? {
        let pixels = Int((size * scale).rounded())
        guard let context = CGContext(data: nil, width: pixels, height: pixels, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.displayP3)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        context.scaleBy(x: scale, y: scale)
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(cgContext: context, flipped: false)
        draw(full, size: size, colour: colour)
        NSGraphicsContext.restoreGraphicsState()
        return context.makeImage()
    }

    private static func draw(_ count: Int, size: CGFloat, colour: NSColor = .black) {
        let path = NSBezierPath()
        path.lineWidth = 1.7
        path.lineCapStyle = .round
        for n in 0..<min(count, full - 1) {
            let x = 3.6 + Double(n) * 3.6
            path.move(to: NSPoint(x: x, y: 14))
            path.line(to: NSPoint(x: x, y: 4))
        }
        if count >= full {
            path.move(to: NSPoint(x: 1.6, y: 5.4))
            path.line(to: NSPoint(x: 16.4, y: 12.6))
        }
        path.transform(using: AffineTransform(scale: size / 18))
        path.lineWidth *= size / 18
        colour.setStroke()
        path.stroke()
    }
}
