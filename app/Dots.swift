import Foundation
import simd

/// Some nine hundred dots. They are the icon, then what is counted, then the days, and in the end the icon in the menu bar: always the same ones,
/// each on a spring of its own, so that they can be sent elsewhere on the way and go on from where they are.
final class Dots {
    enum Shape: Equatable { case mark, ring, bars, spot(CGRect) }

    struct Dot {
        var at = SIMD2<Double>.zero, speed = SIMD2<Double>.zero
        var size = 1.0, alpha = 0.0, colour = SIMD3<Double>.zero
        let home: SIMD2<Double>, stroke: Int // on the icon's own grid of 1024; the fifth stroke is the light across the others
        let turn: Double, off: Double, far: Double, stiff: Double // where it is on the ring, and what sets it apart from the others
        var kind = Dots.free
        var bar = 0, row = 0
        var wait = 0.0
    }

    // As in web/icon.svg. The last post goes on under the edge of the icon there; here it ends where it is cut off.
    static let posts = [SIMD4(138.0, 382, 90, 382), SIMD4(280.0, 304, 120, 540), SIMD4(464.0, 202, 156, 742), SIMD4(692.0, 66, 200, 900)]
    static let light = (from: SIMD3(83.0, 700, 11), to: SIMD3(1109.0, 198, 36)) // the ends of the line across, and half its width there
    static let free = 5 // no company's yet: after those of `Plot.slots`

    private(set) var all: [Dot]
    private(set) var shape = Shape.mark
    private var before = Shape.mark // what those still are that wait for their turn
    /// The colours of the companies, of a dot that is nobody's yet, of the icon from top to bottom and of its light, and of the menu bar.
    var colours = Colours() { didSet { wake() } }
    struct Colours: Equatable { var slots = [SIMD3<Double>](repeating: .zero, count: 5), free = SIMD3<Double>.zero, top = SIMD3<Double>.zero, foot = SIMD3<Double>.zero, light = SIMD3<Double>.zero, bar = SIMD3<Double>.zero }
    /// Where there is room for them now.
    var frame = CGRect.zero { didSet { if frame != oldValue { wake() } } }
    /// They step aside for it.
    var hand: SIMD2<Double>? { didSet { if hand != oldValue { wake() } } }
    /// The bar that is looked at.
    var over: Int? { didSet { if over != oldValue { wake() } } }
    /// Everything is where it belongs at once.
    var isCalm = false { didSet { wake() } }
    private(set) var isAtRest = false
    var woken: () -> Void = {}

    private var since: Double?, now = 0.0 // the first picture of a shape is where its time begins
    private var hasBegun = false
    private var counts: [[Int]] = []
    private(set) var pitch = 0.0, across = 1, step = 0.0, left = 0.0
    private var random = Seeded()

    init() {
        var random = Seeded(), found: [Dot] = []
        let gap = 23.0
        for (row, y) in stride(from: 40.0, to: 990, by: gap * 0.866).enumerated() {
            for x in stride(from: 60 + Double(row % 2) * gap / 2, to: 1125, by: gap) {
                let at = SIMD2(x, y), off = Self.fromLight(at)
                guard let stroke = off < 6 ? 4 : off > 26 ? Self.posts.firstIndex(where: { Self.isIn(at, $0) }) : nil else { continue }
                found.append(Dot(home: at, stroke: stroke, turn: random.next() * 2 * .pi, off: random.next(), far: random.next(), stiff: 90 + random.next() * 70))
            }
        }
        (all, self.random) = (found, random)
    }

    private static func isIn(_ at: SIMD2<Double>, _ post: SIMD4<Double>) -> Bool {
        let r = post.z / 2, y = max(post.y + r, min(post.y + post.w - r, at.y))
        return simd_length(at - SIMD2(post.x + r, y)) <= r
    }
    /// How far it is from the edge of the light, which gets wider.
    private static func fromLight(_ at: SIMD2<Double>) -> Double {
        let a = SIMD2(light.from.x, light.from.y), b = SIMD2(light.to.x, light.to.y), way = b - a
        let t = max(0, min(1, simd_dot(at - a, way) / simd_length_squared(way)))
        return simd_length(at - a - way * t) - light.from.z - (light.to.z - light.from.z) * t
    }

    // MARK: what they are told

    /// Before the first one is seen: the posts rise from below one after the other, and the light goes across them.
    private func begin() {
        hasBegun = true
        for i in all.indices {
            let isLight = all[i].stroke == 4
            all[i].at = isLight ? [frame.minX - 60 - random.next() * 160, frame.maxY - frame.height * 0.2]
                : [frame.midX + (all[i].home.x - 560) * 0.28 + (random.next() - 0.5) * 60, frame.maxY + 300 + random.next() * 120]
            (all[i].speed, all[i].size, all[i].alpha, all[i].colour) = (.zero, 1, 0, colours.free)
            all[i].wait = Double(all[i].stroke) * 0.15 + random.next() * 0.12 + (isLight ? 0.12 + all[i].home.x / 1024 * 0.16 : 0)
        }
        since = nil
    }

    func gather() {
        for i in all.indices { (all[i].kind, all[i].wait) = (Self.free, hasBegun ? all[i].off * 0.2 : all[i].wait) }
        change(to: .mark)
    }

    func scatter() {
        for i in all.indices { all[i].wait = all[i].far * 0.25 }
        change(to: .ring)
    }

    /// Of all dots so many are each company's. Those that have a colour keep it, and one that gets one jumps.
    func light(_ shares: [Double], filled: Double) {
        let whole = shares.reduce(0, +)
        guard whole > 0 else { return }
        var want = Heap.split(Int(Double(all.count) * max(0, min(1, filled))), by: shares)
        for i in all.indices where all[i].kind != Self.free {
            if want[all[i].kind] > 0 { want[all[i].kind] -= 1 } else { all[i].kind = Self.free }
        }
        let centre = centre
        let next = all.indices.filter { all[$0].kind == Self.free }.sorted { all[$0].off < all[$1].off }
        let kinds = want.indices.flatMap { Array(repeating: $0, count: want[$0]) }
        for (i, kind) in zip(next, kinds) {
            all[i].kind = kind
            if shape == .ring, !isCalm { all[i].speed += (all[i].at - centre) * 2.4 }
        }
        wake()
    }

    /// Each to its place in a bar, and as many as can to one in the colour they have.
    func stack(_ counts: [[Int]]) {
        self.counts = counts
        over = nil
        var places: [[(bar: Int, row: Int)]] = Array(repeating: [], count: Self.free)
        for (bar, parts) in counts.enumerated() {
            var row = 0
            for (kind, n) in parts.enumerated() { for _ in 0..<n { places[kind].append((bar, row)); row += 1 } }
        }
        var idle: [Int] = []
        // From left to right as they are now, so that they do not all cross.
        for i in all.indices.sorted(by: { all[$0].at.x < all[$1].at.x }) {
            let kind = all[i].kind
            if kind < Self.free, !places[kind].isEmpty { put(i, kind, places[kind].removeFirst()) } else { idle.append(i) }
        }
        let rest = places.indices.flatMap { kind in places[kind].map { (kind, $0) } }.sorted { $0.1.bar < $1.1.bar }
        for (i, place) in zip(idle, rest) { put(i, place.0, place.1) }
        change(to: .bars)
    }
    private func put(_ i: Int, _ kind: Int, _ place: (bar: Int, row: Int)) {
        (all[i].kind, all[i].bar, all[i].row) = (kind, place.bar, place.row)
        all[i].wait = Double(place.bar) / Double(max(1, counts.count)) * 0.66 + Double(place.row) * 0.003
    }

    /// Into the menu bar, those that are nearest to it first, and with a swing.
    func fly(to spot: CGRect) {
        let end = SIMD2(Double(spot.midX), Double(spot.midY))
        let far = all.map { simd_length($0.at - end) }, (least, most) = (far.min() ?? 0, max(1, far.max() ?? 1))
        for i in all.indices {
            let way = (end - all[i].at) / max(1, far[i])
            all[i].wait = (far[i] - least) / most * 0.4 + all[i].off * 0.1
            let side = SIMD2(-way.y, way.x), swing = (all[i].far - 0.35) * 520
            all[i].speed += side * swing - way * 130
        }
        change(to: .spot(spot))
    }

    private func change(to new: Shape) {
        (before, shape, since) = (shape, new, nil)
        wake()
    }
    private func wake() {
        isAtRest = false
        woken()
    }

    // MARK: motion

    private var centre: SIMD2<Double> { SIMD2(Double(frame.midX), Double(frame.midY)) }

    /// How large the icon is, for the light to be drawn as wide as the dots stand.
    private var mark: (scale: Double, corner: SIMD2<Double>) {
        let size = max(40, min(380, frame.width * 0.74, frame.height * 0.94))
        return (size / 1024, centre - SIMD2(596, 516) * (size / 1024))
    }

    private func arrange() {
        let bars = Double(max(1, counts.count)), room = min(frame.width, 760), most = Double(counts.map { $0.reduce(0, +) }.max() ?? 1)
        step = min(room / bars, 72)
        left = frame.midX - step * bars / 2
        // As few side by side as fill most of a bar's width: then the bars are as high as there is room for.
        let broad = step - max(1.5, step * 0.12)
        across = 0
        repeat {
            across += 1
            pitch = min(13, broad / Double(across), frame.height * 0.93 / (most / Double(across)).rounded(.up))
        } while pitch * Double(across) < broad * 0.6 && across < 60
    }

    /// Which bar is there, for the whole height of the room.
    func bar(at x: Double) -> Int? {
        guard shape == .bars, step > 0, x >= left else { return nil }
        let i = Int((x - left) / step)
        return i < counts.count ? i : nil
    }

    /// Puts them on. `time` is the clock, `passed` what has gone by since the last picture.
    func tick(_ time: Double, passed: Double) {
        now = time
        if !hasBegun, !frame.isEmpty { begin() } // not before there is somebody to see it: until then the window may still change
        let start = since ?? time, age = time - start, dt = min(passed, 1.0 / 30)
        since = start
        guard hasBegun, dt > 0 || isCalm else { return }
        if shape == .bars || before == .bars { arrange() }
        let breath = shape == .mark && !isCalm ? 2.2 * max(0, 1 - max(0, age - 3) / 3) : 0 // it breathes for a while, and then it is still
        let room = Room(mark: mark, breath: breath, centre: centre, radius: min(frame.width * 0.42, 215, frame.height * 0.78))
        let fade = 1 - exp(-dt * 7)
        let (rate, damping) = switch shape { case .mark: (1.0, 0.7); case .ring: (0.35, 0.9); case .bars: (1.0, 0.68); case .spot: (0.8, 0.86) }
        var moves = !isCalm && (shape == .ring || breath > 0)
        for i in all.indices {
            let waits = age < all[i].wait && !isCalm
            if waits {
                moves = true
                if all[i].alpha == 0 { continue } // it has not come yet
            }
            let (goal, size, alpha, colour) = place(all[i], waits ? before : shape, room)
            if isCalm {
                (all[i].at, all[i].speed, all[i].size, all[i].alpha, all[i].colour) = (goal, .zero, size, alpha, colour)
                continue
            }
            let stiff = all[i].stiff * rate
            // In pieces with their types written: as one expression, older compilers give up on it.
            let pull: SIMD2<Double> = (goal - all[i].at) * stiff
            let drag: SIMD2<Double> = all[i].speed * 2 * stiff.squareRoot() * damping
            var push = pull - drag
            if let hand, shape == .mark || shape == .ring {
                let off = all[i].at - hand, q = simd_length_squared(off)
                if q < 4900 {
                    let shove: SIMD2<Double> = off * (1 - q / 4900) * 5200
                    push += shove / (q.squareRoot() + 6)
                }
            }
            all[i].speed += push * dt
            all[i].at += all[i].speed * dt
            all[i].size += (size - all[i].size) * fade
            all[i].alpha += (alpha - all[i].alpha) * fade
            all[i].colour += (colour - all[i].colour) * fade
            if !moves, simd_length_squared(all[i].speed) > 4 || abs(alpha - all[i].alpha) > 0.01 || simd_length_squared(colour - all[i].colour) > 0.0001 || simd_length_squared(goal - all[i].at) > 0.06 && (hand == nil || shape == .bars) { moves = true }
        }
        isAtRest = !moves
    }

    private struct Room { var mark: (scale: Double, corner: SIMD2<Double>), breath: Double, centre: SIMD2<Double>, radius: Double }

    /// Where it belongs in that shape at this moment, how large it is there, how much of it can be seen, and in which colour.
    @inline(__always) private func place(_ dot: Dot, _ shape: Shape, _ room: Room) -> (SIMD2<Double>, Double, Double, SIMD3<Double>) {
        switch shape {
        case .mark:
            let isLight = dot.stroke == 4
            var goal = room.mark.corner + dot.home * room.mark.scale
            goal.y += sin(now * 1.1 + dot.home.x / 160) * room.breath
            return (goal, room.mark.scale * (isLight ? 9.4 : 8.8), 1, isLight ? colours.light : simd_mix(colours.top, colours.foot, .init(repeating: dot.home.y / 1024)))
        case .ring:
            let isLit = dot.kind != Self.free, a = dot.turn + (isCalm ? 0 : now * (0.55 + dot.off * 0.5)), depth = sin(a)
            let r = room.radius * (0.8 + dot.far * 0.32) * (isLit ? 1 : 1.1), tilt = isCalm ? 0 : sin(now * 0.5) * 0.08
            let wave = cos(a * 2 + dot.off * 6) * 9
            return (room.centre + SIMD2(cos(a) * r, depth * r * (0.56 + tilt) + wave), (1.5 + depth * 0.85 + dot.off * 0.5) * (isLit ? 1.2 : 0.9),
                    0.5 + 0.5 * (depth * 0.5 + 0.5), isLit ? colours.slots[dot.kind] : colours.free)
        case .bars:
            let x = left + Double(dot.bar) * step + (step - Double(across) * pitch) / 2 + (Double(dot.row % across) + 0.5) * pitch
            return (SIMD2(x, frame.maxY - (Double(dot.row / across) + 0.5) * pitch),
                    pitch * 0.43, over == nil || over == dot.bar ? 1 : 0.22, colours.slots[min(dot.kind, 4)])
        case .spot(let spot):
            return (SIMD2(Double(spot.minX), Double(spot.minY)) + dot.home * (spot.width / 1024), max(0.45, spot.width / 1024 * 14), 1, colours.bar)
        }
    }

    /// Whether so many of them are where they fly to that the icon can take their place.
    var hasLanded: Bool {
        guard case .spot(let spot) = shape, let since else { return false }
        let near = spot.insetBy(dx: -4, dy: -4)
        return now - since > 0.5 && all.count(where: { near.contains(CGPoint(x: $0.at.x, y: $0.at.y)) }) > all.count * 97 / 100
    }
}

/// The same every time.
private struct Seeded {
    private var seed = 7.0
    mutating func next() -> Double {
        seed = (seed * 16_807).truncatingRemainder(dividingBy: 2_147_483_647)
        return seed / 2_147_483_647
    }
}
