import simd
import SwiftUI

/// The first minutes with the app: what has to be known of them, and done. The steps themselves are in `Walk`.
@Observable final class Guide {
    static let toolCount = 44 // that can be read; a test compares it with the readers

    /// What became of the icon in the menu bar.
    enum Seat { case there, away, hidden, crowded }
    /// Where the numbers come from, as far as that has got.
    enum Answer { case waiting(Progress?), there, failed(String) }

    private(set) var walk: Walk?
    private(set) var tools: [Progress.Tool] = []
    private(set) var calls = 0.0
    /// Instead of a number, until there is one.
    private(set) var doing = ""
    private(set) var heap: Heap?
    private(set) var failure: String?
    private(set) var isSlow = false // so that nobody has to stay
    private(set) var isBusy = false
    private(set) var seat = Seat.there
    /// What a press on the first page agrees to can be read there. Before that no press counts.
    var isReadable = false
    /// The numbers are those of another page.
    private(set) var isElsewhere = false
    var over: Int? { didSet { if over != oldValue { dots.over = over } } }
    @ObservationIgnored let dots = Dots()

    // What a Mac and a phone do differently.
    /// Starts to read, or to make up. No when somebody did not want to give what it takes.
    @ObservationIgnored var begin: (_ example: Bool) -> Bool = { _ in true }
    /// The same source once more, with a server of its own started anew where it has one.
    @ObservationIgnored var renew: () -> Bool = { true }
    @ObservationIgnored var source: () -> Answer = { .there }
    @ObservationIgnored var elsewhere: () -> Bool = { false }
    @ObservationIgnored var reach: (_ page: URL, _ data: Data) -> Void = { _, _ in }
    @ObservationIgnored var fly: () -> Void = {}
    @ObservationIgnored var ended: () -> Void = {}
    /// The counting goes on without the window, which can be opened again.
    @ObservationIgnored var hide: () -> Void = {}

    @ObservationIgnored private let desk: Desk
    @ObservationIgnored private var counting: Task<Void, Never>?
    @ObservationIgnored private var span = Span.month

    init(desk: Desk, used: Bool, isPhone: Bool, isExample: Bool = false) {
        self.desk = desk
        let store = UserDefaults.standard
        walk = Walk(kept: store.string(forKey: "guide"), used: used, hasPreferences: Walk.hasPreferences(store) || Store.hasColours, isPhone: isPhone, isExample: isExample)
        if step == .hello { store.set(walk?.kept, forKey: "guide") } // from now on a look or a figure that is picked says nothing of an earlier version
        if step == .connect, desk.page == nil { showExample() }
    }
    /// The address a phone has already.
    var typed: String { walk?.isPhone == true ? desk.page?.absoluteString ?? "" : "" }

    var step: Walk.Step { walk?.step ?? .done }
    var isOn: Bool { walk != nil }
    /// Before the first button nothing is read.
    var isWaiting: Bool { step == .hello && walk?.isAgain == false }
    var isFirst: Bool { walk?.isAgain == false }

    private func take(_ event: Walk.Event) {
        guard var next = walk, next.take(event) else { return }
        switch event { // the others are noted where they happen: see `Welcome`
        case .started: Welcome.reached(.startTapped)
        case .added: Welcome.reached(.menubarAdded)
        case .skipped: Welcome.reached(.skipped)
        default: break
        }
        if !next.isAgain { UserDefaults.standard.set(next.kept, forKey: "guide") }
        over = nil
        withAnimation(Motion.isReduced ? Motion.fade : .easeInOut(duration: 0.24)) { walk = next }
    }

    // MARK: what is pressed

    func again(isPhone: Bool, isExample: Bool) {
        counting?.cancel()
        (walk, tools, calls, heap, failure, isSlow, isBusy, seat) = (Walk(again: isPhone, isExample: isExample), [], 0, nil, nil, false, false, .there)
        dots.gather()
    }

    func start() {
        guard step == .hello, isReadable, !isBusy else { return }
        Welcome.agreed()
        if walk?.isPhone == true {
            guard walk?.isAgain == true else { take(.started); return showExample() }
            return show(.started)
        }
        guard begin(false) else { return } // the folder was not given: it can be asked for again
        take(.started)
        count()
    }

    /// A phone that was ended on the way and has its page already goes on with that.
    func resume() {
        guard walk?.isPhone == true, step == .connect, desk.page != nil, heap == nil, !isBusy else { return }
        show(.reached)
    }
    /// The days of the page it has. Where that does not answer, its address can be looked at.
    private func show(_ event: Walk.Event) {
        isBusy = true
        Task {
            await showDays(event)
            isBusy = false
            guard failure != nil, step == .hello || step == .connect else { return }
            take(.connect)
            showExample()
        }
    }

    func example() {
        guard step != .hello || isReadable else { return }
        Welcome.agreed()
        guard begin(true) else { return }
        take(.example)
        count()
    }

    func toConnect() { take(.connect); dots.gather() }

    /// Says why not.
    func connect(_ text: String) async -> String {
        failure = nil
        let why = await open(text)
        if walk?.isPhone == true, !why.isEmpty { Welcome.reached(.addressFail) }
        return why
    }
    private func open(_ text: String) async -> String {
        guard let page = pageAddress(text) else { return t("This address does not work. It has to start with https://.") }
        guard let data = await Store.ask(page) else { return String(format: t("Cannot open %@."), page.host() ?? "") }
        guard (try? JSONDecoder().decode(Snapshot.self, from: data)) != nil else { return String(format: t("There is no Tally at %@, or one from before 2.3."), page.host() ?? "") }
        guard step == .connect else { return "" }
        Welcome.reached(walk?.isPhone == true ? .addressOK : .hubChosen)
        reach(page, data)
        if walk?.isPhone == true { await showDays(.reached) } else { take(.reached); count() }
        return failure ?? ""
    }

    func retry() {
        desk.retry(query(.all))
        if renew() { count() }
    }

    func add() {
        guard step == .chart, !isBusy else { return }
        isBusy = true
        fly()
    }
    /// It is known where the icon is, or that there is none.
    func leave(_ seat: Seat) {
        (isBusy, self.seat) = (false, seat)
        take(.added)
    }

    func finish(_ event: Walk.Event = .finished) {
        guard isOn, event != .skipped || step != .hello || isReadable else { return }
        if event == .skipped { Welcome.agreed() }
        counting?.cancel()
        // The window goes on with the same days.
        if isFirst, heap != nil, event != .skipped { (desk.span, desk.device, desk.shown.by["overview"]) = (span, "", Figure.tokens.rawValue) }
        take(event)
        ended()
        withAnimation(Motion.isReduced ? Motion.fade : .easeInOut(duration: 0.4)) { walk = nil }
    }

    /// The panel has opened out of the icon. Behind it the window becomes the one it will be from now on.
    func opened() {
        guard step == .bar else { return }
        Task {
            try? await Task.sleep(for: .milliseconds(500))
            finish(.opened)
        }
    }

    // MARK: numbers

    private func query(_ span: Span) -> Query {
        var query = desk.overview()
        query.items.merge(["range": span.rawValue, "device": ""]) { $1 }
        (query.items["from"], query.items["to"]) = (nil, nil)
        return query
    }
    private func ask(_ span: Span) async -> Overview? {
        let query = query(span)
        if let kept: Overview = desk.kept(query) { return kept }
        await desk.need(query, as: Overview.self)
        return desk.kept(query)
    }

    /// The numbers are followed until they are all there, and then shown as days.
    func count() {
        counting?.cancel()
        (tools, calls, failure, isSlow, isElsewhere) = ([], 0, nil, false, elsewhere())
        doing = Progress.doing(nil, isElsewhere: isElsewhere)
        dots.scatter()
        counting = Task {
            let start = CACurrentMediaTime()
            var reveal = Reveal(at: start), answer: Progress?, asked: Int?, filled = 0.0, lit: [Double] = []
            while !Task.isCancelled {
                // The window's own numbers are the last word, whatever becomes of the server after them.
                if let answer { reveal.take(answer, at: CACurrentMediaTime()) } else {
                    switch source() {
                    case .failed(let why): return fail(why)
                    case .waiting(let progress):
                        if let progress { reveal.take(progress, at: CACurrentMediaTime()) }
                        let now = Progress.doing(progress, isElsewhere: isElsewhere)
                        if now != doing { withAnimation(Motion.fade) { doing = now } }
                        if !isSlow, CACurrentMediaTime() - start > 3 { withAnimation(Motion.fade) { isSlow = true } }
                    case .there where asked != desk.turn: // or the server was started again, and nobody will answer what it was asked before
                        let turn = desk.turn
                        asked = turn
                        Task {
                            if let all = await ask(.all) { answer = Progress(all) } else if !Task.isCancelled, step == .counting, turn == desk.turn { failure = desk.failure(query(.all)) ?? say("down") }
                            _ = await ask(.month)
                        }
                    case .there: break
                    }
                }
                if let failure { return fail(failure) }
                if reveal.shown != tools {
                    withAnimation(Motion.isReduced ? Motion.fade : .spring(duration: 0.5, bounce: 0.28)) { tools = reveal.shown }
                    withAnimation(Motion.isReduced ? nil : .timingCurve(0.16, 1, 0.3, 1, duration: 0.7)) { calls = reveal.calls }
                }
                let shares = Plot.slots.map { slot in tools.reduce(0) { $0 + (Self.slot($1.provider) == slot ? $1.calls : 0) } }
                if shares != lit {
                    lit = shares
                    filled = max(filled, answer.map { $0.calls > 0 ? reveal.calls / $0.calls : 0 } ?? 0.7) // the rest is still to come
                    dots.light(shares, filled: filled)
                }
                if answer != nil, reveal.isReady { break }
                try? await Task.sleep(for: .milliseconds(50))
            }
            guard !Task.isCancelled else { return }
            if answer?.calls == 0 { return nothing() }
            await showDays(.counted)
        }
    }

    static func slot(_ provider: String) -> String { Plot.slots.contains(provider) ? provider : "other" }

    private func fail(_ why: String) {
        withAnimation(Motion.fade) { failure = why }
        dots.gather()
    }

    private func nothing() {
        take(.nothing)
        dots.gather()
    }

    private func showDays(_ event: Walk.Event) async {
        failure = nil
        span = .month
        var found = await ask(.month).map { Heap($0) }
        if found?.isEmpty == true { (span, found) = (.all, await ask(.all).map { Heap($0) }) } // nothing for a month, but before that
        guard !Task.isCancelled else { return }
        guard let found else { return walk?.isPhone == true ? failure = desk.failure(query(.month)) ?? say("down") : fail(desk.failure(query(.month)) ?? say("down")) }
        if found.isEmpty { return walk?.isPhone == true ? finish() : nothing() }
        heap = found
        take(event)
        dots.stack(found.dots(dots.all.count))
    }

    private func showExample() {
        let made = Heap(Snapshot.example)
        heap = made
        dots.stack(made.dots(dots.all.count))
        Welcome.reached(.addressShown)
    }
}

// MARK: what is seen

struct GuideView: View {
    var guide: Guide
    @Environment(Desk.self) private var desk
    @Environment(\.self) private var surroundings
    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var isCalm
    @State private var origin = CGPoint.zero

    var body: some View {
        ZStack {
            switch guide.step {
            case .hello: Hello(guide: guide)
            case .counting: Counting(guide: guide)
            case .empty: NoUsage(guide: guide)
            case .connect: Connect(guide: guide)
            case .chart: Days(guide: guide)
            case .bar: InBar(guide: guide)
            case .done: Color.clear
            }
        }
        .transition(.opacity)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background {
            ZStack {
                Sky(step: guide.step)
                DotsView(dots: guide.dots).onGeometryChange(for: CGPoint.self) { $0.frame(in: .global).origin } action: { origin = $0 }.accessibilityHidden(true)
            }
            .ignoresSafeArea()
        }
        .environment(\.dotsOrigin, origin)
        #if os(macOS)
        .onContinuousHover(coordinateSpace: .global) { phase in
            guard case .active(let point) = phase else { return look(nil) }
            look(point)
        }
        #endif
        .onChange(of: scheme, initial: true) { paint() }
        .onChange(of: desk.colours) { paint() }
        .onChange(of: isCalm, initial: true) { guide.dots.isCalm = isCalm }
    }

    private func paint() {
        let resolve = { (colour: Color) in let c = colour.resolve(in: surroundings), part = { (x: Float) in Double(max(0, min(1, x))) }; return SIMD3(part(c.red), part(c.green), part(c.blue)) }
        var colours = guide.dots.colours
        colours.slots = Plot.slots.map { resolve(desk.tint($0)) }
        (colours.free, colours.top, colours.foot, colours.light) = (resolve(Hue.free), resolve(Hue.top), resolve(Hue.foot), resolve(Hue.light))
        guide.dots.colours = colours
    }

    private func look(_ point: CGPoint?) {
        let at = point.map { SIMD2($0.x - origin.x, $0.y - origin.y) }
        guide.dots.hand = at
        guide.look(at)
    }
}

extension Guide {
    /// The bar under the pointer or the finger.
    func look(_ at: SIMD2<Double>?) {
        guard heap != nil, [.chart, .connect].contains(step) else { return }
        over = at.flatMap { dots.frame.insetBy(dx: 0, dy: -10).contains(CGPoint(x: $0.x, y: $0.y)) ? dots.bar(at: $0.x) : nil }
    }
    func step(by n: Int) {
        guard let heap, !heap.isEmpty else { return }
        over = max(0, min(heap.bars.count - 1, (over ?? (n > 0 ? -1 : heap.bars.count)) + n))
    }
}

private struct DotsOrigin: EnvironmentKey { static let defaultValue = CGPoint.zero }
private extension EnvironmentValues { var dotsOrigin: CGPoint { get { self[DotsOrigin.self] } set { self[DotsOrigin.self] = newValue } } }

private enum Hue {
    static let ground = Color(light: 0xFBFAFF, dark: 0x0C0914)
    static let ink = Color(light: 0x14121C, dark: 0xF6F3FF)
    static let quiet = Color(light: 0x4A4757, dark: 0xC4BED6)
    static let button = Color(light: 0x17151F, dark: 0xEFEAFF)
    static let onButton = Color(light: 0xFFFFFF, dark: 0x17151F)
    static let free = Color(light: 0xA594FA, dark: 0x7D68D8)
    static let top = Color(light: 0x9680FF, dark: 0xC9BBFF)
    static let foot = Color(light: 0x5430E8, dark: 0x8362FF)
    static let light = Color(light: 0x241278, dark: 0xFFFFFF)
}

/// Pale at the foot and coloured above, and a little different on every step. It moves only when the step does.
private struct Sky: View {
    var step: Walk.Step

    var body: some View {
        let n = switch step { case .hello, .empty: 0.0; case .counting: 1.0; case .connect, .chart: 2.0; case .bar, .done: 3.0 }
        GeometryReader { room in
            let (w, h) = (room.size.width, room.size.height)
            ZStack {
                Hue.ground
                glow(Color(light: 0xCFC0FF, dark: 0x35208A), w * 1.0, h * 1.0).position(x: w * (0.14 + 0.05 * n), y: h * (0.1 + 0.03 * n))
                glow(Color(light: 0xFFD0E2, dark: 0x5A1A48), w * 0.9, h * 0.9).position(x: w * (0.95 - 0.05 * n), y: h * (0.05 + 0.04 * n))
                glow(Color(light: 0xE4DCFF, dark: 0x241560), w * 0.8, h * 0.8).position(x: w * (0.5 + 0.06 * n), y: h * 0.2)
            }
        }
        .animation(Motion.isReduced ? nil : .spring(duration: 1.6, bounce: 0), value: n)
    }

    private func glow(_ colour: Color, _ width: Double, _ height: Double) -> some View {
        EllipticalGradient(stops: (0...8).map { let x = Double($0) / 8; return .init(color: colour.opacity(0.8 * pow(cos(x * .pi / 2), 2)), location: x) })
            .frame(width: width, height: height)
    }
}

/// Words above and below, and between them all the room there is for the dots.
private struct Spread<Head: View, Middle: View, Foot: View>: View {
    var guide: Guide
    var hasDots = true
    @ViewBuilder var head: Head
    @ViewBuilder var middle: Middle
    @ViewBuilder var foot: Foot
    @Environment(\.dotsOrigin) private var origin
    @Environment(\.dynamicTypeSize) private var type
    @State private var place = CGRect.zero
    #if os(iOS)
    @Environment(\.verticalSizeClass) private var height
    private var isFlat: Bool { height == .compact }
    #else
    private let isFlat = false
    #endif

    var body: some View {
        GeometryReader { room in
            ScrollView {
                Group {
                    if isFlat { HStack(spacing: 24) { gap; VStack(spacing: 20) { head; foot }.frame(maxWidth: .infinity) } } else { VStack(spacing: 0) { head; gap; foot; if !hasDots { Color.clear.frame(minHeight: 0, maxHeight: .infinity) } } } // without them the words are in the middle
                }
                .multilineTextAlignment(.center).foregroundStyle(Hue.ink)
                .padding(.horizontal, 24).padding(.vertical, 20).padding(.top, type.isAccessibilitySize ? 32 : 0).frame(maxWidth: .infinity, minHeight: room.size.height) // the way out stands beside the first line, where that is not too large
            }
            .scrollBounceBehavior(.basedOnSize)
        }
        .overlay(alignment: .topTrailing) {
            QuietButton(title: t("Skip")) { guide.finish(.skipped) }.disabled(guide.step == .hello && !guide.isReadable).dynamicTypeSize(...DynamicTypeSize.xLarge).frame(minWidth: 44, minHeight: 44).padding(.horizontal, 16)
        }
    }

    private var gap: some View {
        Color.clear.frame(maxWidth: .infinity, minHeight: hasDots ? 150 : 0, maxHeight: .infinity).contentShape(.rect)
            .overlay { middle }
            .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { place = $0; settle() }
            .onChange(of: origin) { settle() }
            #if os(iOS)
            .simultaneousGesture(DragGesture(minimumDistance: 0, coordinateSpace: .global).onChanged { touch in
                let at = SIMD2(touch.location.x - origin.x, touch.location.y - origin.y)
                guide.dots.hand = at
                guide.look(at)
            }.onEnded { _ in guide.dots.hand = nil })
            #endif
    }
    private func settle() { if hasDots, !place.isEmpty { guide.dots.frame = place.offsetBy(dx: -origin.x, dy: -origin.y).insetBy(dx: 0, dy: 14) } }
}

/// One after the other, the most important first.
private struct Arrives: ViewModifier {
    var after: Double
    @State private var isThere = false

    func body(content: Content) -> some View {
        content.opacity(isThere ? 1 : 0).offset(y: isThere || Motion.isReduced ? 0 : 14).blur(radius: isThere || Motion.isReduced ? 0 : 6)
            .onAppear { withAnimation(Motion.isReduced ? .easeInOut(duration: 0.15) : .spring(duration: 0.6, bounce: 0).delay(after)) { isThere = true } }
    }
}
private extension View {
    func arrives(_ after: Double) -> some View { modifier(Arrives(after: after)) }
}

private struct Headline: View {
    var text: String
    @AccessibilityFocusState private var isRead: Bool
    var body: some View {
        Text(text).font(.system(.largeTitle, weight: .bold)).fixedSize(horizontal: false, vertical: true).accessibilityAddTraits(.isHeader).accessibilityFocused($isRead).onAppear { isRead = true }
    }
}
private struct Sentence: View {
    var text: String
    var body: some View { Text(text).font(.body).foregroundStyle(Hue.quiet).lineSpacing(3).fixedSize(horizontal: false, vertical: true).frame(maxWidth: 520) }
}

private struct MainButton: View {
    var title: String, isBusy = false
    var action: () -> Void
    @Environment(\.isEnabled) private var isEnabled
    #if os(macOS)
    @Environment(\.appearsActive) private var isInFront // the button is grey in a window behind another
    #else
    private let isInFront = true
    #endif
    var body: some View {
        Button(action: action) {
            Text(title).fontWeight(.semibold).foregroundStyle(isEnabled && isInFront ? Hue.onButton : Hue.quiet).opacity(isBusy ? 0 : 1).overlay { if isBusy { ProgressView().controlSize(.small) } }.padding(.horizontal, 20).frame(minWidth: 130)
        }
        .buttonStyle(.borderedProminent).buttonBorderShape(.capsule).controlSize(.extraLarge).tint(Hue.button).keyboardShortcut(.defaultAction).disabled(isBusy)
    }
}
private struct QuietButton: View {
    var title: String, action: () -> Void
    @Environment(\.isEnabled) private var isEnabled
    var body: some View { Button(action: action) { Text(title).foregroundStyle(Hue.quiet).opacity(isEnabled ? 1 : 0.4).padding(.vertical, 6).contentShape(.rect) }.buttonStyle(.plain).font(.callout) }
}

private struct Hello: View {
    var guide: Guide

    var body: some View {
        let isPhone = guide.walk?.isPhone == true
        Spread(guide: guide) {} middle: {} foot: {
            VStack(spacing: 0) {
                Headline(text: t("All your AI usage at a glance")).arrives(0.85)
                Sentence(text: isPhone ? t("The usage of all your computers, on this device") : t("Works with Claude Code, Codex, Cursor and more: %@ tools", String(Guide.toolCount))).padding(.top, 8).arrives(0.93)
                VStack(spacing: 0) { // together: what is pressed, and what that agrees to
                    MainButton(title: isPhone ? t("Continue") : t("Start Counting"), isBusy: guide.isBusy, action: guide.start).disabled(!guide.isReadable)
                    Group {
                        #if os(macOS)
                        if Folder.isAsked, Folder.url == nil { Text(t("Next, choose your home folder. Tally only reads the logs of your tools.")).padding(.bottom, 4) }
                        #endif
                        ConsentLine().foregroundStyle(Hue.quiet, Hue.quiet).tint(Hue.quiet)
                    }
                    .font(.footnote).foregroundStyle(Hue.quiet).padding(.top, 12)
                    if !isPhone { QuietButton(title: t("View Example Data"), action: guide.example).disabled(!guide.isReadable).padding(.top, 10) }
                }
                .padding(.top, 24).arrives(1.05)
            }
            .onAppear { Welcome.reached(.firstScreen) }
            .task {
                guide.isReadable = false
                guard (try? await Task.sleep(for: .seconds(Motion.isReduced ? 0.15 : 1.4))) != nil else { return }
                withAnimation(Motion.fade) { guide.isReadable = true }
            }
        }
    }
}

private struct Counting: View {
    var guide: Guide

    var body: some View {
        Spread(guide: guide) {} middle: {
            if guide.failure == nil {
                ZStack {
                    if guide.tools.isEmpty { // a 0 that stands still says nothing
                        Text(guide.doing).font(.title2.weight(.semibold)).contentTransition(.opacity).multilineTextAlignment(.center).padding(.horizontal, 24)
                            .accessibilityAddTraits([.isHeader, .updatesFrequently]).transition(.opacity)
                    } else {
                        VStack(spacing: 2) {
                            Rolling(value: guide.calls) { Text(numbers.whole($0)) }.font(.figure(60, .bold))
                            Text(t("calls")).font(.body).foregroundStyle(Hue.quiet)
                        }
                        .accessibilityElement(children: .ignore).accessibilityLabel(numbers.whole(guide.calls) + " " + t("calls")).accessibilityAddTraits([.isHeader, .updatesFrequently])
                        .transition(.opacity)
                    }
                }
                .arrives(0.05)
            }
        } foot: {
            if let failure = guide.failure {
                VStack(spacing: 20) {
                    Headline(text: failure).font(.title2)
                    MainButton(title: t("Try Again"), action: guide.retry)
                }
                .transition(.opacity)
            } else {
                VStack(spacing: 16) {
                    Flow(gap: 8) { ForEach(guide.tools.prefix(8)) { Chip(tool: $0).transition(.scale(scale: 0.8).combined(with: .offset(y: 14)).combined(with: .opacity)) }
                        if guide.tools.count > 8 { Text(verbatim: "+\(guide.tools.count - 8)").font(.callout).foregroundStyle(Hue.quiet).padding(.vertical, 7) }
                    }
                    .frame(minHeight: 34)
                    Sentence(text: guide.walk?.isExample == true ? t("Example Data") : guide.isElsewhere ? t("Another Tally page") : guide.isSlow ? t("The first time takes a few minutes. No sign-in needed.") : t("From the logs on this Mac. No sign-in needed.")).contentTransition(.opacity).arrives(0.15)
                    #if os(macOS)
                    Button(t("Continue in Background"), action: guide.hide).buttonBorderShape(.capsule).controlSize(.large).opacity(guide.isSlow ? 1 : 0).disabled(!guide.isSlow).accessibilityHidden(!guide.isSlow)
                    #endif
                }
            }
        }
    }
}

private struct Chip: View {
    var tool: Progress.Tool
    @Environment(Desk.self) private var desk
    var body: some View {
        HStack(spacing: 8) {
            RoundedRectangle(cornerRadius: 3).fill(desk.tint(Guide.slot(tool.provider))).frame(width: 9, height: 9)
            Text(tool.name)
            Rolling(value: tool.calls) { Text(numbers.whole($0)) }.monospacedDigit().foregroundStyle(Hue.quiet)
                .animation(Motion.isReduced ? nil : .timingCurve(0.16, 1, 0.3, 1, duration: 0.7), value: tool.calls) // no bounce: that would show more than there are
        }
        .font(.callout).lineLimit(1).padding(.horizontal, 14).padding(.vertical, 7)
        .background(Color(light: 0xFFFFFF, dark: 0xFFFFFF, 0.85, 0.1), in: .capsule).accessibilityElement(children: .combine)
    }
}

/// The number on its way, and in the end exactly that one.
private struct Rolling: View, Animatable {
    var value: Double
    @ViewBuilder var show: (Double) -> Text
    var animatableData: Double { get { value } set { value = newValue } }
    var body: some View { show(value) }
}

/// How much, and what is to be said of it. While a bar is looked at it is about that one.
private struct Total: View {
    var guide: Guide, heap: Heap
    @State private var part = 0.0

    var body: some View {
        let bar = guide.over.flatMap { heap.bars.indices.contains($0) ? heap.bars[$0] : nil }
        VStack(spacing: 4) {
            if guide.walk?.isExample == true { Text(t("Example Data")).font(.footnote.weight(.medium)).foregroundStyle(Hue.quiet).padding(.horizontal, 10).padding(.vertical, 4).background(Hue.ink.opacity(0.08), in: .capsule).arrives(0) }
            Text(bar?.name ?? heap.title).font(.body).foregroundStyle(Hue.quiet).arrives(0)
            Rolling(value: bar == nil ? part : 1) { Self.text(bar?.sum ?? heap.total, $0) }.lineLimit(1).minimumScaleFactor(0.6).arrives(0.08)
            Text(heap.fact).font(.body).foregroundStyle(Hue.quiet).opacity(bar == nil ? 1 : 0).arrives(0.7)
        }
        .accessibilityElement(children: .ignore).accessibilityAddTraits(.isHeader)
        .accessibilityLabel([guide.walk?.isExample == true ? t("Example Data") : "", heap.title, numbers.count(heap.total).whole + " token", heap.fact].filter { !$0.isEmpty }.joined(separator: ", "))
        .onAppear { if Motion.isReduced { part = 1 } else { withAnimation(.timingCurve(0.16, 1, 0.3, 1, duration: 1.6)) { part = 1 } } }
    }

    /// A part of it, in the unit that all of it has.
    private static func text(_ whole: Double, _ part: Double) -> Text {
        let amount = numbers.count(whole)
        let sizes: [String: Double] = ["K": 1e3, "M": 1e6, "B": 1e9, "万": 1e4, "萬": 1e4, "만": 1e4, "亿": 1e8, "億": 1e8, "억": 1e8], size = sizes[amount.unit] ?? 1
        let hasPlaces = amount.text != numbers.whole(whole / size)
        return Text(part >= 1 ? amount.text : numbers.plain(whole / size * part, hasPlaces ? 1 : 0)).font(.figure(60, .bold))
            + Text(amount.gap + amount.unit + "\u{a0}token").font(.title3).foregroundStyle(Hue.quiet)
    }
}

/// The bars for whoever does not see them, or has no pointer.
private struct Bars: ViewModifier {
    var guide: Guide, heap: Heap
    @FocusState private var isFocused: Bool

    func body(content: Content) -> some View {
        content.overlay {
            Color.clear.contentShape(.rect).allowsHitTesting(false)
                .accessibilityElement().accessibilityLabel(say("part.chart")).accessibilityValue(guide.over.map { heap.bars[$0].name + ", " + numbers.count(heap.bars[$0].sum).whole } ?? heap.title)
                .accessibilityAdjustableAction { guide.step(by: $0 == .increment ? 1 : -1) }
                .focusable().focused($isFocused).focusEffectDisabled()
                .onKeyPress(.leftArrow) { guide.step(by: -1); return .handled }.onKeyPress(.rightArrow) { guide.step(by: 1); return .handled }
                .onAppear { isFocused = true }
        }
    }
}

private struct Days: View {
    var guide: Guide

    var body: some View {
        if let heap = guide.heap {
            Spread(guide: guide) { Total(guide: guide, heap: heap) } middle: { Color.clear.modifier(Bars(guide: guide, heap: heap)) } foot: {
                if guide.walk?.isPhone == true {
                    VStack(spacing: 16) {
                        Sentence(text: t("You can add Tally widgets to your Home Screen."))
                        MainButton(title: t("Get Started")) { guide.finish() }
                    }
                    .padding(.top, 16).arrives(1)
                } else { MainButton(title: t("Add to Menu Bar"), action: guide.add).padding(.top, 20).arrives(1) }
            }
        }
    }
}

private struct InBar: View {
    var guide: Guide

    var body: some View {
        Spread(guide: guide, hasDots: guide.seat != .there) {} middle: {} foot: {
            VStack(spacing: 0) {
                Headline(text: t("Always in your menu bar")).arrives(0.1)
                Sentence(text: text).padding(.top, 8).contentTransition(.opacity).arrives(0.18)
                MainButton(title: t("Get Started")) { guide.finish() }.padding(.top, 24).arrives(1.4)
            }
        }
    }

    private var text: String {
        switch guide.seat {
        case .there, .away: t("Click the icon to see your usage and limits at any time.")
        case .hidden: t("Your menu bar is hidden. Move the pointer to the top of the screen, and the icon is there.")
        case .crowded: t("There is no room in the menu bar right now. The icon appears as soon as there is.")
        }
    }
}

private struct NoUsage: View {
    var guide: Guide

    var body: some View {
        Spread(guide: guide) {} middle: {} foot: {
            VStack(spacing: 0) {
                Headline(text: t("No usage found")).arrives(0.1)
                if !guide.isElsewhere { Sentence(text: t("There are no logs of a supported tool on this Mac yet.")).padding(.top, 8).arrives(0.18) }
                MainButton(title: t("View Example Data"), action: guide.example).padding(.top, 24).arrives(0.26)
                QuietButton(title: t("Connect to Another Tally Page"), action: guide.toConnect).padding(.top, 12).arrives(0.34)
            }
        }
    }
}

private struct Connect: View {
    var guide: Guide
    @State private var text: String
    @State private var said = ""
    @State private var isTrying = false
    @FocusState private var isTyping: Bool

    init(guide: Guide) {
        self.guide = guide
        _text = State(initialValue: guide.typed)
    }

    var body: some View {
        let heap = guide.walk?.isPhone == true ? guide.heap : nil
        let why = said.isEmpty ? guide.failure ?? "" : said, isAsking = isTrying || guide.isBusy
        Spread(guide: guide) { if let heap { Total(guide: guide, heap: heap) } } middle: { if let heap { Color.clear.modifier(Bars(guide: guide, heap: heap)) } } foot: {
            VStack(spacing: 14) {
                if heap == nil { Headline(text: t("Connect to Another Tally Page")).arrives(0.1) }
                TextField(t("Address"), text: $text, prompt: Text(verbatim: "https://").foregroundStyle(Hue.quiet)).textFieldStyle(.plain).accessibilityLabel(t("Address")).autocorrectionDisabled().focused($isTyping).onSubmit(connect).disabled(isAsking)
                    #if os(iOS)
                    .keyboardType(.URL).textContentType(.URL).textInputAutocapitalization(.never).submitLabel(.go)
                    #endif
                    .padding(.horizontal, 18).frame(maxWidth: 420, minHeight: 48).background(Color(light: 0xFFFFFF, dark: 0xFFFFFF, 0.8, 0.1), in: .capsule)
                    .contentShape(.capsule).onTapGesture { isTyping = true }.arrives(0.4)
                Text(why.isEmpty ? t("The address of your Tally page. This device has to be able to reach it.") : why).font(.footnote).foregroundStyle(why.isEmpty ? Hue.quiet : Tint.danger).fixedSize(horizontal: false, vertical: true).arrives(0.48)
                MainButton(title: t("Connect"), isBusy: isAsking, action: connect).disabled(text.isEmpty).arrives(0.56)
            }
            .padding(.top, 16)
        }
    }

    private func connect() {
        guard !isTrying, !guide.isBusy, !text.isEmpty else { return }
        (said, isTrying) = ("", true)
        Task {
            said = await guide.connect(text)
            isTrying = false
            if !said.isEmpty { AccessibilityNotification.Announcement(said).post() }
        }
    }
}

/// From the middle, in as many lines as it takes.
private struct Flow: Layout {
    var gap: Double

    private func lines(_ views: Subviews, _ width: Double) -> [(views: [Int], size: CGSize)] {
        var lines: [(views: [Int], size: CGSize)] = []
        for i in views.indices {
            let size = views[i].sizeThatFits(ProposedViewSize(width: width, height: nil))
            if let last = lines.last, last.size.width + gap + size.width <= width {
                lines[lines.count - 1] = (last.views + [i], CGSize(width: last.size.width + gap + size.width, height: max(last.size.height, size.height)))
            } else { lines.append(([i], size)) }
        }
        return lines
    }
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? 600, lines = lines(subviews, width)
        return CGSize(width: width.isFinite ? width : 600, height: lines.reduce(0) { $0 + $1.size.height } + gap * Double(max(0, lines.count - 1)))
    }
    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var y = bounds.minY
        for line in lines(subviews, bounds.width) {
            var x = bounds.midX - line.size.width / 2
            for i in line.views {
                let size = subviews[i].sizeThatFits(ProposedViewSize(width: bounds.width, height: nil))
                subviews[i].place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
                x += size.width + gap
            }
            y += line.size.height + gap
        }
    }
}
