import Metal
import QuartzCore
import simd
import SwiftUI

#if os(macOS)
typealias SystemView = NSView
private typealias Wrapped = NSViewRepresentable
#else
typealias SystemView = UIView
private typealias Wrapped = UIViewRepresentable
#endif

/// The dots under the words of a page.
struct DotsView: Wrapped {
    var dots: Dots
    #if os(macOS)
    func makeNSView(context: Context) -> DotsCanvas { DotsCanvas(dots) }
    func updateNSView(_ view: DotsCanvas, context: Context) {}
    #else
    func makeUIView(context: Context) -> DotsCanvas { DotsCanvas(dots) }
    func updateUIView(_ view: DotsCanvas, context: Context) {}
    #endif
}

/// Draws them on the graphics processor, as often as the screen shows a picture, and not at all once they are at rest.
final class DotsCanvas: SystemView {
    private let dots: Dots
    private var link: CADisplayLink?
    private var last = 0.0, still = 0
    /// Where the dots' own corner lies in this view: another place in the window that takes them to the menu bar.
    var corner = CGPoint.zero
    /// Only one view moves them.
    var isResting = false { didSet { isResting ? stop() : go() } }
    /// After each picture.
    var drawn: () -> Void = {}

    init(_ dots: Dots) {
        self.dots = dots
        super.init(frame: .zero)
        #if os(macOS)
        wantsLayer = true
        layerContentsRedrawPolicy = .never
        setAccessibilityElement(false)
        #else
        isUserInteractionEnabled = false
        isOpaque = false
        backgroundColor = .clear
        isAccessibilityElement = false
        #endif
        surface.device = Painter.shared?.device
        surface.pixelFormat = .bgra8Unorm
        surface.colorspace = CGColorSpace(name: CGColorSpace.sRGB)
        surface.isOpaque = false
        take()
    }
    @available(*, unavailable) required init?(coder: NSCoder) { fatalError() }

    /// From now on this one draws them.
    func take() {
        dots.woken = { [weak self] in self?.go() }
        go()
    }

    #if os(macOS)
    override func makeBackingLayer() -> CALayer { CAMetalLayer() }
    private var surface: CAMetalLayer { layer as! CAMetalLayer }
    override var isFlipped: Bool { true }
    override func hitTest(_ point: NSPoint) -> NSView? { nil }
    override func layout() { super.layout(); fit() }
    override func viewDidChangeBackingProperties() { super.viewDidChangeBackingProperties(); fit() }
    override func viewDidMoveToWindow() { super.viewDidMoveToWindow(); stop(); fit() }
    private var scale: CGFloat { window?.backingScaleFactor ?? 2 }
    #else
    override class var layerClass: AnyClass { CAMetalLayer.self }
    private var surface: CAMetalLayer { layer as! CAMetalLayer }
    override func layoutSubviews() { super.layoutSubviews(); fit() }
    override func didMoveToWindow() { super.didMoveToWindow(); stop(); fit() }
    private var scale: CGFloat { traitCollection.displayScale }
    #endif

    private func fit() {
        surface.contentsScale = scale
        let size = CGSize(width: (bounds.width * scale).rounded(), height: (bounds.height * scale).rounded())
        if size.width > 0, size.height > 0, surface.drawableSize != size { surface.drawableSize = size }
        go()
    }

    private func go() {
        guard link == nil, !isResting, window != nil, Painter.shared != nil else { return }
        #if os(macOS)
        #if DEBUG // behind the windows of whoever works here nothing would move: see AppDelegate.show
        let isBehind = ProcessInfo.processInfo.environment["TALLY_AWAY"] != nil
        link = isBehind ? (window?.screen ?? .main)?.displayLink(target: self, selector: #selector(step)) : displayLink(target: self, selector: #selector(step))
        #else
        link = displayLink(target: self, selector: #selector(step))
        #endif
        #else
        link = CADisplayLink(target: self, selector: #selector(step))
        #endif
        link?.preferredFrameRateRange = CAFrameRateRange(minimum: 60, maximum: 120, preferred: 120) // what the screen can do
        (last, still) = (0, 0)
        link?.add(to: .main, forMode: .common)
    }

    private func stop() {
        link?.invalidate()
        link = nil
    }

    @objc private func step(_ link: CADisplayLink) {
        let time = link.targetTimestamp, began = CACurrentMediaTime()
        dots.tick(time, passed: last == 0 ? link.duration : max(0, time - last))
        Beat.shared?.note(gap: last == 0 ? 0 : time - last, due: link.duration)
        last = time
        let waited = Painter.shared?.draw(dots.all, on: surface, size: bounds.size, corner: corner, scale: scale) ?? 0
        Beat.shared?.note(work: CACurrentMediaTime() - began - waited)
        drawn()
        still = dots.isAtRest ? still + 1 : 0
        if still > 2 { // the last picture is only sure to be on the screen when another one follows it
            stop()
            Beat.shared?.say()
        }
    }
}

/// A round dot, or one that is as long as it is fast.
private final class Painter {
    static let shared = Painter()

    let device: any MTLDevice
    private let queue: any MTLCommandQueue, pipe: any MTLRenderPipelineState
    private var stores: [any MTLBuffer] = [], turn = 0
    private struct Spot { var at: SIMD2<Float>, along: SIMD2<Float>, colour: SIMD4<Float>, size: Float }

    private init?() {
        guard let device = MTLCreateSystemDefaultDevice(), let queue = device.makeCommandQueue(), let library = try? device.makeLibrary(source: Self.source, options: nil) else { return nil }
        let how = MTLRenderPipelineDescriptor()
        (how.vertexFunction, how.fragmentFunction) = (library.makeFunction(name: "corner"), library.makeFunction(name: "colour"))
        let paint = how.colorAttachments[0]!
        (paint.pixelFormat, paint.isBlendingEnabled) = (.bgra8Unorm, true)
        (paint.sourceRGBBlendFactor, paint.sourceAlphaBlendFactor) = (.one, .one)
        (paint.destinationRGBBlendFactor, paint.destinationAlphaBlendFactor) = (.oneMinusSourceAlpha, .oneMinusSourceAlpha)
        guard let pipe = try? device.makeRenderPipelineState(descriptor: how) else { return nil }
        (self.device, self.queue, self.pipe) = (device, queue, pipe)
    }

    /// Says how long it waited for the screen to give back a picture.
    func draw(_ dots: [Dots.Dot], on surface: CAMetalLayer, size: CGSize, corner: CGPoint, scale: CGFloat) -> Double {
        let began = CACurrentMediaTime()
        guard size.width > 0, size.height > 0, let picture = surface.nextDrawable(), let work = queue.makeCommandBuffer() else { return CACurrentMediaTime() - began }
        let waited = CACurrentMediaTime() - began
        let length = MemoryLayout<Spot>.stride * dots.count
        if stores.first.map({ $0.length < length }) ?? true { stores = (0..<4).compactMap { _ in device.makeBuffer(length: length, options: .storageModeShared) } } // one more than there are pictures on their way
        guard stores.count == 4 else { return waited }
        turn = (turn + 1) % 4
        let spots = stores[turn].contents().bindMemory(to: Spot.self, capacity: dots.count)
        let place = SIMD2(Double(corner.x), Double(corner.y))
        for (i, dot) in dots.enumerated() {
            let speed = simd_length(dot.speed), along = speed > 90 ? dot.speed / speed * min(dot.size * 2.4, (speed - 90) * 0.006) : .zero
            let alpha = Float(max(0, min(1, dot.alpha))), colour = SIMD3<Float>(dot.colour) * alpha
            spots[i] = Spot(at: SIMD2<Float>(dot.at + place), along: SIMD2<Float>(along), colour: SIMD4(colour, alpha), size: Float(max(0.3, dot.size)))
        }
        let pass = MTLRenderPassDescriptor()
        pass.colorAttachments[0].texture = picture.texture
        (pass.colorAttachments[0].loadAction, pass.colorAttachments[0].storeAction, pass.colorAttachments[0].clearColor) = (.clear, .store, MTLClearColorMake(0, 0, 0, 0))
        guard let pen = work.makeRenderCommandEncoder(descriptor: pass) else { return waited }
        var room = SIMD3(Float(size.width), Float(size.height), Float(scale))
        pen.setRenderPipelineState(pipe)
        pen.setVertexBuffer(stores[turn], offset: 0, index: 0)
        pen.setVertexBytes(&room, length: MemoryLayout.size(ofValue: room), index: 1)
        pen.drawPrimitives(type: .triangleStrip, vertexStart: 0, vertexCount: 4, instanceCount: dots.count)
        pen.endEncoding()
        work.present(picture)
        work.commit()
        return waited
    }

    private static let source = """
    #include <metal_stdlib>
    using namespace metal;
    struct Spot { float2 at; float2 along; float4 colour; float size; };
    struct Point { float4 position [[position]]; float2 at; float2 along; float4 colour [[flat]]; float size [[flat]]; float soft [[flat]]; };
    vertex Point corner(uint v [[vertex_id]], uint i [[instance_id]], constant Spot *spots [[buffer(0)]], constant float3 &room [[buffer(1)]]) {
        Spot s = spots[i];
        float soft = 0.75 / room.z, far = length(s.along);
        float2 way = far > 0 ? s.along / far : float2(1, 0), side = float2(-way.y, way.x);
        float2 c = float2(v & 1 ? 1 : -1, v & 2 ? 1 : -1);
        float2 at = way * c.x * (far + s.size + soft) + side * c.y * (s.size + soft);
        float2 p = (s.at + at) / room.xy * 2 - 1;
        Point o;
        o.position = float4(p.x, -p.y, 0, 1);
        o.at = at; o.along = s.along; o.colour = s.colour; o.size = s.size; o.soft = soft;
        return o;
    }
    fragment float4 colour(Point p [[stage_in]]) {
        float q = dot(p.along, p.along), t = q > 0 ? clamp(dot(p.at, p.along) / q, -1.0, 1.0) : 0;
        return p.colour * (1 - smoothstep(-p.soft, p.soft, length(p.at - p.along * t) - p.size));
    }
    """
}

/// How evenly the pictures come and what each costs, for whoever measures it: TALLY_BEAT=1, or -beat YES, in a debug build.
private final class Beat {
    #if DEBUG
    static let shared = ProcessInfo.processInfo.environment["TALLY_BEAT"] == nil && !UserDefaults.standard.bool(forKey: "beat") ? nil : Beat()
    #else
    static let shared: Beat? = nil
    #endif
    private var gaps: [Double] = [], works: [Double] = [], due = 0.0

    func note(gap: Double, due: Double) { if gap > 0 { gaps.append(gap); self.due = due } }
    func note(work: Double) { works.append(work); if works.count >= 600 { say() } }
    func say() {
        guard gaps.count > 20 else { return }
        let (g, w) = (gaps.sorted(), works.sorted()), at = { (list: [Double], part: Double) in list[min(list.count - 1, Int(Double(list.count) * part))] * 1000 }
        print(String(format: "beat: %d pictures, screen %.2f ms, gap median %.2f p99 %.2f max %.2f, late %d; work median %.2f p99 %.2f max %.2f ms", gaps.count, due * 1000, at(g, 0.5), at(g, 0.99), at(g, 1),
                     gaps.count { $0 > due * 1.5 }, at(w, 0.5), at(w, 0.99), at(w, 1)))
        fflush(stdout)
        (gaps, works) = ([], [])
    }
}
