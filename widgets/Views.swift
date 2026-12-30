import Charts
import SwiftUI
import WidgetKit

// MARK: parts

/// "29" and a smaller "%".
struct Share: View {
    var window: Snapshot.Window
    var size: CGFloat
    var colour: Color?
    var tight: CGFloat? // how much smaller 100 is, where there is only room for two digits

    var body: some View {
        Group { if let tight, window.shown >= 100 { ViewThatFits(in: .horizontal) { text(1); text(tight) } } else { text(1) } }
            .foregroundStyle(colour ?? (window.left < 15 ? Tint.warn : .primary))
            .accessibilityElement(children: .ignore).accessibilityLabel(numbers.percent(window.shown))
    }

    private func text(_ scale: CGFloat) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: size > 24 ? 1.5 : 0.5) {
            Text(window.shown, format: .number.precision(.fractionLength(0))).font(.figure(size * scale))
            Text(verbatim: "%").font(.figure(max(10, size * 0.5) * scale, .medium)).opacity(colour == nil ? 0.7 : 1)
        }
        .fixedSize()
    }
}

struct Meter: View {
    var left: Double
    var colour: Color
    var height: CGFloat = 8

    var body: some View {
        GeometryReader { box in
            Capsule().fill(Tint.track)
            if left > 0 { Capsule().fill(colour).frame(width: max(height, box.size.width * left / 100)).widgetAccentable() }
        }
        .frame(height: height)
    }
}

struct Ring: View {
    var left: Double
    var colour: Color
    var line: CGFloat

    var body: some View {
        ZStack {
            Circle().stroke(Tint.track, lineWidth: line)
            if left > 0 { Circle().trim(from: 0, to: left / 100).stroke(colour, style: .init(lineWidth: line, lineCap: .round)).rotationEffect(.degrees(-90)).widgetAccentable() }
        }
        .padding(line / 2)
    }
}

/// The five posts of the icon. Each stands for a fifth and empties from the top.
struct Strokes: View {
    var left: Double
    var colour: Color

    var body: some View {
        GeometryReader { box in
            let gap = box.size.width * 0.075
            let wide = (box.size.width - 4 * gap) / 5
            HStack(alignment: .bottom, spacing: gap) {
                ForEach(0..<5, id: \.self) { i in
                    let high = box.size.height * (0.52 + 0.12 * Double(i))
                    let part = min(1, max(0, left / 20 - Double(i)))
                    ZStack(alignment: .bottom) {
                        Rectangle().fill(Tint.track)
                        Rectangle().fill(colour).frame(height: high * part).widgetAccentable()
                    }
                    .frame(width: wide, height: high)
                    .clipShape(RoundedRectangle(cornerRadius: min(wide * 0.3, 6), style: .continuous))
                }
            }
            .frame(maxHeight: .infinity, alignment: .bottom)
        }
    }
}

/// The same words twice, so that they can be read where the colour is behind them and where it is not.
struct Filled<Words: View>: View {
    var left: Double
    var provider: String
    var edge: Edge
    @ViewBuilder var words: (_ colour: Color?) -> Words
    @Environment(\.widgetRenderingMode) private var mode

    var body: some View {
        GeometryReader { box in
            let size = CGSize(width: edge == .leading ? box.size.width * left / 100 : box.size.width,
                              height: edge == .bottom ? box.size.height * left / 100 : box.size.height)
            let part = Rectangle().frame(width: size.width, height: size.height)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: edge == .leading ? .leading : .bottom)
            ZStack {
                if mode != .fullColor { part.opacity(0.3).widgetAccentable() } // the system gives everything one colour
                words(nil).frame(maxWidth: .infinity, maxHeight: .infinity)
                if mode == .fullColor {
                    part.foregroundStyle(Tint.of(provider))
                    words(Tint.on(provider)).frame(maxWidth: .infinity, maxHeight: .infinity).mask(part).accessibilityHidden(true)
                }
            }
        }
    }
}

// MARK: limits

/// One plan, by the window that stops the work first.
struct OneLimit: View {
    var plan: Snapshot.Plan
    var style: LimitStyle
    var now: Double
    var resets = true
    @Environment(\.widgetRenderingMode) private var mode
    @Environment(\.showsWidgetContainerBackground) private var ground

    var body: some View {
        let window = plan.first
        let colour = Tint.of(plan.provider)
        switch style {
        case .bars:
            VStack(alignment: .leading, spacing: 0) {
                name()
                Spacer(minLength: 4)
                Share(window: window, size: 46)
                Spacer(minLength: 6)
                Meter(left: window.left, colour: colour, height: 10)
                if resets, window.resets != nil { until(window).padding(.top, 9) }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading).padding(16)
        case .rings:
            ZStack {
                Ring(left: window.left, colour: colour, line: 13)
                VStack(spacing: 0) {
                    Share(window: window, size: 32)
                    Text(plan.name).font(.system(size: 12, weight: .medium)).foregroundStyle(Tint.quiet).lineLimit(1).minimumScaleFactor(0.7).frame(maxWidth: 80)
                }
                .offset(y: 2)
            }
            .padding(15)
        case .level:
            Filled(left: window.left, provider: plan.provider, edge: .bottom) { on in
                VStack(alignment: .leading, spacing: 0) {
                    name(on)
                    Spacer()
                    Share(window: window, size: 52, colour: on, tight: 0.86)
                    if resets, window.resets != nil { until(window, on) }
                }
                .frame(maxWidth: .infinity, alignment: .leading).padding(16)
            }
        case .strokes:
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .firstTextBaseline) {
                    name()
                    Spacer(minLength: 0)
                    Share(window: window, size: 22)
                }
                Strokes(left: window.left, colour: colour)
            }
            .padding(16)
        case .number:
            let on = mode == .fullColor && ground ? Tint.on(plan.provider) : .primary
            VStack(alignment: .leading, spacing: 0) {
                name(on)
                Spacer(minLength: 0)
                Share(window: window, size: 68, colour: on, tight: 0.68).padding(.leading, -3)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading).padding(16)
        }
    }

    private func name(_ colour: Color? = nil) -> some View { Text(plan.name).font(.system(size: 15, weight: .semibold)).lineLimit(1).minimumScaleFactor(0.7).foregroundStyle(colour ?? .primary) }
    private func until(_ window: Snapshot.Window, _ colour: Color? = nil) -> some View {
        Text(window.resets.map { t("resets in %@", numbers.span($0 - now)) } ?? "").font(.figure(12, .regular)).lineLimit(1).minimumScaleFactor(0.7).fixedSize(horizontal: false, vertical: true).foregroundStyle(colour ?? Tint.quiet)
    }
}

/// Every plan, each by the window that stops the work first.
struct AllLimits: View {
    var plans: [Snapshot.Plan]
    var style: LimitStyle
    var now: Double
    var wide = false
    var resets = true

    var body: some View {
        let plans = plans.most(style == .strokes && !wide ? 2 : 4), alone = wide && plans.count == 1
        switch style {
        case .bars where wide:
            Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 0) {
                each(plans) { plan, window in
                    GridRow {
                        name(plan, 15).layoutPriority(1) // the bar has what is left
                        Meter(left: window.left, colour: Tint.of(plan.provider))
                        Share(window: window, size: 18).gridColumnAlignment(.trailing)
                        if resets { until(window).gridColumnAlignment(.trailing) }
                    }
                }
            }
            .padding(.horizontal, 18).padding(.vertical, 18)
        case .bars:
            VStack(spacing: 0) {
                each(plans) { plan, window in
                    VStack(spacing: 3) {
                        HStack(alignment: .firstTextBaseline, spacing: 4) {
                            name(plan, 13)
                            Spacer(minLength: 0)
                            Share(window: window, size: 16)
                        }
                        Meter(left: window.left, colour: Tint.of(plan.provider), height: 6)
                    }
                }
            }
            .padding(.horizontal, 16).padding(.vertical, 14)
        case .rings where wide:
            HStack(spacing: 14) {
                ForEach(plans, id: \.self) { plan in
                    let window = plan.first
                    VStack(spacing: 7) {
                        ring(plan, window, size: alone ? 28 : 20, line: alone ? 11 : 8)
                        name(plan, 13)
                        if resets { until(window).padding(.top, -5) }
                    }
                    .frame(maxWidth: .infinity)
                }
            }
            .padding(.horizontal, 16).padding(.vertical, 14)
        case .rings:
            Grid(horizontalSpacing: 10, verticalSpacing: 6) {
                ForEach([0, 2], id: \.self) { i in
                    GridRow {
                        ForEach(plans.dropFirst(i).prefix(2), id: \.self) { plan in
                            VStack(spacing: 2) {
                                ring(plan, plan.first, size: 15, line: 5.5)
                                name(plan, 10).foregroundStyle(Tint.quiet)
                            }
                        }
                    }
                }
            }
            .padding(12)
        case .level:
            VStack(spacing: 6) {
                ForEach(plans, id: \.self) { plan in
                    let window = plan.first
                    Filled(left: window.left, provider: plan.provider, edge: .leading) { on in
                        HStack(alignment: .firstTextBaseline, spacing: wide ? 6 : 3) {
                            Text(plan.name).font(.system(size: alone ? 17 : 13, weight: .medium)).lineLimit(1).allowsTightening(true).minimumScaleFactor(0.65).foregroundStyle(on ?? .primary)
                            Spacer(minLength: 0)
                            if wide, resets { Text(window.resets.map { numbers.span($0 - now, short: true) } ?? "").font(.figure(alone ? 15 : 12, .regular)).foregroundStyle(on ?? Tint.quiet).accessibilityLabel(when(window)) }
                            Share(window: window, size: alone ? 34 : 16, colour: on)
                        }
                        .padding(.horizontal, 11)
                    }
                    .background(Tint.track)
                    .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
                }
            }
            .padding(12)
        case .strokes:
            HStack(alignment: .bottom, spacing: wide ? 20 : 10) {
                ForEach(plans, id: \.self) { plan in
                    VStack(alignment: .leading, spacing: 8) {
                        VStack(alignment: .leading, spacing: 0) {
                            Share(window: plan.first, size: 22)
                            name(plan, wide ? 12 : 11).foregroundStyle(Tint.quiet)
                        }
                        Strokes(left: plan.first.left, colour: Tint.of(plan.provider))
                    }
                }
            }
            .padding(wide ? 18 : 16)
        case .number:
            let columns = wide ? 4 : 2
            Grid(alignment: .leading, horizontalSpacing: 0, verticalSpacing: 0) {
                ForEach(Array(stride(from: 0, to: plans.count, by: columns)), id: \.self) { i in
                    GridRow {
                        ForEach(plans.dropFirst(i).prefix(columns), id: \.self) { plan in
                            VStack(alignment: .leading, spacing: 0) {
                                Share(window: plan.first, size: alone ? 60 : wide ? 34 : 27, colour: plan.first.left < 15 ? nil : digits(plan.provider), tight: 0.75)
                                name(plan, alone ? 17 : wide ? 13 : 11).foregroundStyle(Tint.quiet)
                            }
                            .padding(.trailing, 4)
                            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
                        }
                    }
                }
            }
            .padding(.leading, 18).padding(.trailing, wide ? 6 : 4).padding(.vertical, 12)
        }
    }

    private func ring(_ plan: Snapshot.Plan, _ window: Snapshot.Window, size: CGFloat, line: CGFloat) -> some View {
        ZStack {
            Ring(left: window.left, colour: Tint.of(plan.provider), line: line)
            Share(window: window, size: size, tight: 0.7).padding(.horizontal, window.shown >= 100 ? line + 1.5 : 0)
        }
        .aspectRatio(1, contentMode: .fit)
    }
    private func name(_ plan: Snapshot.Plan, _ size: CGFloat) -> some View { Text(plan.name).font(.system(size: size, weight: size > 13 ? .medium : .regular)).lineLimit(1).allowsTightening(true).minimumScaleFactor(0.7) }
    private func until(_ window: Snapshot.Window) -> some View { Text(window.resets.map { numbers.span($0 - now, short: true) } ?? "").font(.figure(12, .regular)).foregroundStyle(Tint.quiet).fixedSize().accessibilityLabel(when(window)) }
    private func when(_ window: Snapshot.Window) -> String { window.resets.map { t("resets in %@", numbers.span($0 - now)) } ?? "" }
    /// The light grey of all the others is too pale to be read.
    private func digits(_ provider: String) -> Color { order.dropLast().contains(provider) || Store.colours["other"] != nil ? Tint.of(provider) : .primary }

    private func each(_ plans: [Snapshot.Plan], @ViewBuilder _ row: @escaping (Snapshot.Plan, Snapshot.Window) -> some View) -> some View {
        ForEach(Array(plans.enumerated()), id: \.element) { i, plan in
            if i > 0 || plans.count == 2 { Spacer(minLength: i > 0 ? 4 : 0) }
            row(plan, plan.first)
            if i == 1, plans.count == 2 { Spacer(minLength: 0) }
        }
    }
}

extension [Snapshot.Plan] {
    /// Where there is no room for all of them, those that run out first.
    func most(_ n: Int) -> Self {
        let first = sorted(by: Snapshot.Plan.sooner).prefix(n)
        return filter(first.contains)
    }
}

// MARK: usage

/// As large as there is room for, and never without its end: a sum that is not all has a plus there.
struct Total: View {
    var text: String, size: CGFloat
    var body: some View { Text(text).font(.figure(size)).lineLimit(1).minimumScaleFactor(12 / size) }
}

struct Usage: View {
    var days: [Snapshot.Day] // all there are, the last one is today
    var isOver = false // or was, when nobody has answered since
    var style: UsageStyle
    var measure = Measure.cost
    var period = Period.today
    var wide = false
    var tall = false // there is room for higher columns
    @Environment(\.widgetRenderingMode) private var mode

    var body: some View {
        let period = style == .curve && period == .today ? .thisMonth : period // the sum of one day has no way to go
        let shown = switch period {
        case .today: days.suffix(1)
        case .week: days.suffix(7)
        case .month: days.suffix(30)
        case .thisMonth: days.filter { $0.key.prefix(7) == days.last?.key.prefix(7) }[...]
        }
        let sum = shown.reduce(0) { $0 + $1.all(measure) }
        let unpriced = measure == .cost ? shown.reduce(0) { $0 + $1.unpriced } : 0
        let total = measure == .cost ? Words.cost(sum, unpriced: unpriced) : numbers.tokens(sum)
        let isWord = unpriced > 0 && sum == 0 // longer than a number
        let figure = Total(text: total, size: isWord ? 28 : style == .number ? (wide ? 72 : 46) : 32)
        let last = days.last?.key ?? ""
        let time = isOver && period == .today ? numbers.day(last) : isOver && period == .thisMonth ? numbers.month(last) : period.word
        let caption = Text(time).font(.system(size: 13)).foregroundStyle(Tint.quiet)
        let sums = order.map { who in (who, shown.reduce(0) { $0 + $1.by(measure)[who, default: 0] }) }
        let high: CGFloat = wide ? 86 : 66
        let drawn = Array(period == .today && style == .bars ? days.suffix(wide ? 30 : 7) : shown) // another name than `days`: older compilers take the two for one
        VStack(alignment: .leading, spacing: 0) {
            if style == .number {
                caption
                Spacer(minLength: 0)
                figure
            } else {
                if wide { HStack(alignment: .firstTextBaseline) { figure; Spacer(); caption } } else { figure; caption }
                Spacer(minLength: 8)
            }
            switch style {
            case .bars: Bars(days: drawn, measure: measure, gap: drawn.count < 15 ? 5 : wide ? 3 : 1.5).frame(minHeight: high, maxHeight: tall ? 160 : high).widgetAccentable()
            case .curve: Curve(days: drawn, measure: measure).frame(height: wide ? 92 : 72).padding(.horizontal, -16).padding(.bottom, -16).widgetAccentable()
            case .calendar: Calendar(days: self.days, measure: measure, size: wide ? 9.4 : 8).widgetAccentable()
            case .shares: Shares(sums: sums, wide: wide)
            case .number: EmptyView()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
        .padding(16)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(([total, time] + Snapshot.shares(sums, most: 5).map { "\(Words.company($0.0)) \(numbers.percent($0.1 / sum * 100))" }).joined(separator: ", "))
    }
}

private let order = ["anthropic", "openai", "google", "xai", "other"]

/// The colour of a company. Where the system gives everything one colour, each has a strength of its own.
private func paint(_ who: String, _ mode: WidgetRenderingMode) -> Color {
    mode == .fullColor ? Tint.of(who) : .primary.opacity(1 - 0.2 * Double(order.firstIndex(of: who) ?? 4))
}

extension Snapshot.Day {
    func by(_ measure: Measure) -> [String: Double] { measure == .cost ? cost : tokens }
    func all(_ measure: Measure) -> Double { by(measure).values.reduce(0, +) }
}

extension Period {
    var word: String {
        switch self {
        case .today: t("Today")
        case .week: t("7 days")
        case .month: t("30 days")
        case .thisMonth: t("This month")
        }
    }
}

/// A bar for each day.
struct Bars: View {
    var days: [Snapshot.Day]
    var measure: Measure
    var gap: CGFloat
    @Environment(\.widgetRenderingMode) private var mode

    var body: some View {
        GeometryReader { box in
            let peak = days.map { $0.all(measure) }.max() ?? 0, most = peak > 0 ? peak : 1
            let n = CGFloat(days.count), thick = min(28, (box.size.width - gap * (n - 1)) / n), round = max(3, thick / 5)
            HStack(alignment: .bottom, spacing: thick < 28 ? gap : min(26, (box.size.width - thick * n) / max(1, n - 1))) {
                ForEach(days, id: \.key) { day in
                    VStack(spacing: 1) {
                        ForEach(order.reversed().filter { day.by(measure)[$0, default: 0] / most * box.size.height >= 1.5 }, id: \.self) { who in
                            Rectangle().fill(paint(who, mode)).frame(height: day.by(measure)[who]! / most * box.size.height - 1)
                        }
                    }
                    .frame(maxWidth: thick < 28 ? .infinity : thick)
                    .clipShape(UnevenRoundedRectangle(topLeadingRadius: round, bottomLeadingRadius: 1, bottomTrailingRadius: 1, topTrailingRadius: round, style: .continuous))
                }
            }
            .frame(maxHeight: .infinity, alignment: .bottom)
        }
    }
}

/// What the month has added up to, day by day.
struct Curve: View {
    var days: [Snapshot.Day]
    var measure: Measure
    @Environment(\.widgetRenderingMode) private var mode

    var body: some View {
        let from = days.count == 1 ? -1 : 0 // one point has no area: the first of a month begins with nothing
        Chart {
            ForEach(order, id: \.self) { who in
                ForEach(from..<days.count, id: \.self) { i in
                    AreaMark(x: .value("day", i - from), y: .value("cost", days[..<(i + 1)].reduce(0) { $0 + $1.by(measure)[who, default: 0] })).foregroundStyle(by: .value("who", who))
                }
            }
            .interpolationMethod(.monotone)
        }
        .chartForegroundStyleScale(domain: order, range: order.map { paint($0, mode) })
        .chartXScale(domain: 0...max(1, days.count - 1))
        .chartXAxis(.hidden).chartYAxis(.hidden).chartLegend(.hidden)
    }
}

/// A square for each day, in the colour of the company that was used most, the stronger the more it was.
struct Calendar: View {
    var days: [Snapshot.Day]
    var measure: Measure
    var size: CGFloat
    @Environment(\.widgetRenderingMode) private var mode

    var body: some View {
        GeometryReader { box in
            let step = size + 3, last = Words.weekday(days.last?.key ?? "") + 1
            let weeks = min(Int((box.size.width + 3) / step), max(0, days.count - last) / 7 + 1) // each begins on a Monday
            let gap = (box.size.width - CGFloat(weeks) * size) / CGFloat(max(1, weeks - 1))
            let shown = Array(days.suffix((weeks - 1) * 7 + last))
            let sums = shown.map { $0.all(measure) }.sorted()
            let usual = sums.dropLast(sums.count / 20).last // the highest but for one day in twenty
            let most = [usual, sums.last].compactMap { $0 }.first { $0 > 0 } ?? 1
            HStack(alignment: .top, spacing: gap) {
                ForEach(0..<weeks, id: \.self) { week in
                    VStack(spacing: 3) {
                        ForEach(shown.dropFirst(week * 7).prefix(7), id: \.key) { day in
                            let who = day.by(measure).max { $0.value < $1.value }?.key ?? "other"
                            let part = min(1, day.all(measure) / most)
                            RoundedRectangle(cornerRadius: 2.5, style: .continuous)
                                .fill(part < 0.01 ? Tint.track : (mode == .fullColor ? Tint.of(who) : .primary).opacity(0.25 + 0.75 * (part * 4).rounded(.up) / 4))
                                .frame(width: size, height: size)
                        }
                    }
                }
            }
        }
        .frame(height: 7 * size + 18)
    }
}

struct Shares: View {
    var sums: [(String, Double)]
    var wide = false
    @Environment(\.widgetRenderingMode) private var mode

    var body: some View {
        let all = sums.reduce(0) { $0 + $1.1 }
        let parts = Snapshot.shares(sums, most: wide ? 4 : 3)
        if wide {
            ViewThatFits(in: .horizontal) {
                VStack(alignment: .leading, spacing: 14) { bar(parts, all, 34); HStack(spacing: 18) { rows(parts, all) } }
                VStack(alignment: .leading, spacing: 14) { bar(parts, all, 34); HStack(spacing: 8) { rows(parts, all) } }
                VStack(alignment: .leading, spacing: 10) {
                    bar(parts, all, 20)
                    LazyVGrid(columns: [GridItem(spacing: 24), GridItem()], spacing: 2) { rows(parts, all, spread: true) }
                }
            }
        } else {
            VStack(alignment: .leading, spacing: 7) { bar(parts, all, 8); VStack(spacing: 2) { rows(parts, all, spread: true) } }
        }
    }

    private func bar(_ parts: [(String, Double)], _ all: Double, _ height: CGFloat) -> some View {
        GeometryReader { box in
            HStack(spacing: 2) {
                if parts.isEmpty { Rectangle().fill(Tint.track) }
                ForEach(parts, id: \.0) { who, cost in
                    Rectangle().fill(paint(who, mode)).frame(width: max(3, (box.size.width - 2 * CGFloat(parts.count - 1)) * cost / all))
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: wide ? 8 : 4, style: .continuous))
            .widgetAccentable()
        }
        .frame(height: height)
    }

    private func rows(_ parts: [(String, Double)], _ all: Double, spread: Bool = false) -> some View {
        ForEach(parts, id: \.0) { who, cost in
            HStack(spacing: 5) {
                Circle().fill(paint(who, mode)).frame(width: 7, height: 7).widgetAccentable()
                Text(Words.company(who)).font(.system(size: 12)).lineLimit(1)
                if spread { Spacer(minLength: 0) }
                Text(numbers.percent(cost / all * 100)).font(.figure(12, .medium)).fixedSize()
            }
        }
    }
}

// MARK: lock screen

/// The system's ring, with the name in it. Empty when there is no plan to show.
struct LockGauge: View {
    var plan: Snapshot.Plan?
    var body: some View {
        Gauge(value: plan?.first.left ?? 0, in: 0...100) { EmptyView() } currentValueLabel: {
            VStack(spacing: -2) {
                Text(plan.map { "\(Int($0.first.shown))" } ?? "–").font(.figure(20))
                Text(plan?.name ?? "Tally").font(.system(size: 9, weight: .semibold)).lineLimit(1).minimumScaleFactor(0.6)
            }
        }
        .gaugeStyle(.accessoryCircularCapacity)
        .accessibilityElement(children: .ignore).accessibilityLabel(plan.map { t("%@: %@", $0.name, numbers.percent($0.first.shown)) } ?? "")
    }
}

struct LockBars: View {
    var plans: [Snapshot.Plan]
    var body: some View {
        Grid(alignment: .leading, horizontalSpacing: 8, verticalSpacing: 5) {
            ForEach(plans.most(3), id: \.self) { plan in
                GridRow {
                    Text(plan.name).font(.system(size: 13, weight: .semibold)).lineLimit(1).minimumScaleFactor(0.7).frame(width: 52, alignment: .leading)
                    GeometryReader { box in
                        Capsule().fill(.white.opacity(0.3))
                        if plan.first.left > 0 { Capsule().fill(.white).frame(width: max(5, box.size.width * plan.first.left / 100)) }
                    }
                    .frame(height: 5)
                    Text(numbers.percent(plan.first.shown)).font(.figure(13)).fixedSize().frame(minWidth: 34, alignment: .trailing)
                }
            }
        }
        .foregroundStyle(.white)
    }
}
