import Charts
import SwiftUI

/// The figures of the first page, and the chart of the one that is picked.
struct FiguresView: View {
    var data: Overview
    var figures: [Figure]
    var chart = true
    var legend = false
    @Environment(Desk.self) private var desk
    @Environment(\.isStacked) private var isStacked
    @Namespace private var space

    var body: some View {
        let picked = figures.first { $0.rawValue == desk.shown.by["overview"] } ?? figures[0]
        let sum = data.totals
        let across = isStacked ? 2 : figures.count < 5 ? figures.count : 4
        let picks = chart || !desk.shown.has("models") // whether anything follows the one that is picked
        VStack(alignment: .leading, spacing: 12) {
            if Set(figures).isSubset(of: [.tokens, .cost]) { // nobody takes one for the other, so they need no names
                let row = isStacked ? AnyLayout(VStackLayout(alignment: .leading, spacing: 4)) : AnyLayout(HStackLayout(alignment: .firstTextBaseline, spacing: 20))
                row {
                    ForEach(figures) { figure in
                        Button { pick(figure) } label: { Num(amount: figure.show(sum), style: .largeTitle, weight: .semibold, rolls: true).opacity(figure == picked || !picks ? 1 : desk.look.ground == .glass ? 0.62 : 0.45).contentShape(.rect) }
                            .buttonStyle(.plain).allowsHitTesting(picks).help(figure.name)
                            .accessibilityLabel(figure.name + " " + (figure.show(sum)?.whole ?? "–")).accessibilityAddTraits(figure == picked ? .isSelected : [])
                    }
                }
                .shrinksTogether(!isStacked).padding(.horizontal, edge).padding(.top, 4)
            } else {
                Grid(horizontalSpacing: 0, verticalSpacing: 4) {
                    ForEach(Array(stride(from: 0, to: figures.count, by: across)), id: \.self) { start in
                        GridRow {
                            ForEach(figures[start..<min(start + across, figures.count)]) { figure in
                                Button { pick(figure) } label: {
                                    VStack(alignment: .leading, spacing: 0) {
                                        Text(figure.name).font(.footnote).foregroundStyle(.secondary).lineLimit(1).minimumScaleFactor(0.8)
                                        Spacer(minLength: 2) // a number that had to get smaller stands on the same line as the others
                                        Num(amount: figure.show(sum), style: .title3, weight: .semibold, rolls: true).accessibilityLabel(figure.said(sum))
                                    }
                                    .padding(8).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
                                    .background { if figure == picked, picks { RoundedRectangle(cornerRadius: 14, style: .continuous).fill(.fill.tertiary).matchedGeometryEffect(id: "picked", in: space) } }
                                    .contentShape(.rect)
                                }
                                .buttonStyle(.plain).allowsHitTesting(picks) // disabled, they would be pale
                                .accessibilityElement(children: .combine).accessibilityAddTraits(!picks ? .isStaticText : figure == picked ? .isSelected : []).accessibilityRemoveTraits(picks ? [] : .isButton)
                            }
                        }
                    }
                }
                .fixedSize(horizontal: false, vertical: true)
                if figures.contains(where: { $0.mark(sum) == .waits }) { Text(Mark.waits.words).font(.footnote).foregroundStyle(.secondary).padding(.horizontal, edge) }
            }
            if chart {
                let plot = Plot(data, picked, of: data.by_model)
                if !plot.isEmpty { PlotView(plot: plot, legend: legend, isBare: true).padding(.horizontal, edge) }
            }
        }
        .sensoryFeedback(.selection, trigger: picked)
        .listRowInsets(.init(top: 8, leading: 8, bottom: 12, trailing: 8))
    }

    private func pick(_ figure: Figure) { withAnimation(Motion.quick) { desk.shown.by["overview"] = figure.rawValue } }
}

struct PlotView: View {
    var plot: Plot
    var legend: Bool
    var isBare = false // only the bars, and the days they begin and end with
    @Environment(Desk.self) private var desk
    @Environment(\.isInPanel) private var isInPanel
    @Environment(\.shownQuery) private var shownQuery
    @Environment(\.colorScheme) private var scheme
    @Environment(\.dynamicTypeSize) private var type
    @State private var picked: String?
    @State private var drawn = Drawn()

    var body: some View {
        let at = picked.flatMap(plot.at)
        ZStack { chart(at).id(drawn.number(plot, shownQuery)).transition(.opacity.animation(Motion.fade)) }
            .frame(height: !isBare ? 180 : isInPanel ? 100 : 150)
            .sensoryFeedback(.selection, trigger: picked) { $1 != nil }
            .onChange(of: shownQuery) { picked = nil }
        if isBare, let first = plot.bars.first, let last = plot.bars.last {
            HStack { Text(numbers.name(first, plot.unit)); Spacer(); if last.id != first.id { Text(numbers.name(last, plot.unit)) } }
                .font(.round(.caption, .regular)).foregroundStyle(.secondary).dynamicTypeSize(...DynamicTypeSize.xLarge).accessibilityHidden(true) // each bar says it
        }
        if legend { // one text, so that it goes on in a second line
            plot.series.reduce(Text(verbatim: "")) { $0 + Text(Image(systemName: "circle.fill")).font(.system(size: 9)).baselineOffset(1).foregroundStyle(desk.tint($1.id)) + Text("\u{a0}\u{a0}" + $1.name.replacing(" ", with: "\u{a0}") + "    ") }
                .font(.footnote).foregroundStyle(.secondary).accessibilityLabel(listed(plot.series.map(\.name)))
        }
    }

    /// By their place in time, not by name: the system would show bars that are new only once the others have moved.
    private func chart(_ at: Int?) -> some View {
        let names = plot.bars.map { numbers.name($0, plot.unit, full: true) }, time = say("range"), name = plot.figure.name
        // Resolved once: a colour that knows light and dark would be asked again for each bar in each frame.
        var light = EnvironmentValues()
        light.colorScheme = scheme
        let tints = Dictionary(uniqueKeysWithValues: Plot.slots.map { ($0, Color(desk.tint($0).resolve(in: light))) })
        return Chart {
            if plot.figure.isLevel {
                ForEach(plot.series) { series in
                    ForEach(Array(plot.bars.enumerated()), id: \.element.id) { i, _ in
                        if let n = series.values[i] {
                            LineMark(x: .value(say("range"), middle(i)), y: .value(plot.figure.name, n), series: .value("", "\(series.id)\(part(series, i))"))
                                .foregroundStyle(desk.tint(series.id)).lineStyle(.init(lineWidth: 2, lineCap: .round, lineJoin: .round))
                            if alone(series, i) { PointMark(x: .value(say("range"), middle(i)), y: .value(plot.figure.name, n)).foregroundStyle(desk.tint(series.id)).symbolSize(20) }
                        }
                    }
                }
            } else {
                // Also those that are empty or before the first one, with no height: a bar that is new to the chart would be at its place at once, under the ones that still move.
                ForEach(plot.places.upperBound - max(["day": 31, "hour": 24][plot.unit] ?? 0, plot.bars.count)..<plot.places.upperBound, id: \.self) { place in
                    let i = place - plot.start
                    ForEach(parts(i)) { part in
                        RectangleMark(xStart: .value(time, middle(i) - 0.38), xEnd: .value(time, middle(i) + 0.38), yStart: .value(name, part.from), yEnd: .value(name, part.to))
                            .foregroundStyle(tints[part.id]!).opacity(at == nil || at == i ? 1 : 0.35)
                            .clipShape(Segment(isTop: part.isTop, isBottom: part.isBottom))
                    }
                }
            }
            if let at, plot.figure.isLevel { RuleMark(x: .value(say("range"), middle(at))).foregroundStyle(.secondary).lineStyle(.init(lineWidth: 1)) }
        }
        // By itself the chart reads the marks of a bar as one, named by its key, with a sum that has no unit.
        .accessibilityChildren {
            HStack(spacing: 0) { ForEach(Array(plot.bars.enumerated()), id: \.element.id) { i, _ in Rectangle().accessibilityLabel(names[i]).accessibilityValue(plot.said(i)) } }
        }
        .chartXScale(domain: Double(plot.places.lowerBound)...Double(plot.places.upperBound))
        .chartYScale(domain: .automatic(includesZero: true, dataType: Double.self) { if plot.figure == .hit { $0 = [0, 1] } })
        .animation(Motion.fade, value: at == nil)
        .looks(at: Binding { at.map(middle) } set: { x in picked = x.map { Int($0.rounded(.down)) }.flatMap { plot.places.contains($0) ? plot.bars[$0 - plot.start].id : nil } })
        .chartOverlay { chart in // the system's material is only right over a chart, not in it
            GeometryReader { room in
                if let at, let area = chart.plotFrame, let x = chart.position(forX: middle(at)) {
                    // beside the bar and inside of the chart: a row of the list cuts off what stands out
                    let bar = room[area].minX + x, isLeft = at * 2 >= plot.bars.count, all = room.size.width
                    Tip(plot: plot, at: at).transaction { $0.animation = nil }.visualEffect { tip, own in // what it says is there at once: rows that come and go would lie over each other
                        tip.offset(x: max(0, min(all - own.size.width, isLeft ? bar - 12 - own.size.width : bar + 12)))
                    }
                    .animation(Motion.quick, value: isLeft) // from bar to bar it is where the pointer is, but it does not jump over to the other side
                    .allowsHitTesting(false).transition(.opacity.animation(Motion.fade))
                }
            }
        }
        .chartXAxis {
            AxisMarks(values: named) { mark in
                // By itself the system begins a name at the middle of its bar, where it would be read as that of the next one.
                AxisValueLabel(collisionResolution: .disabled, horizontalSpacing: 0) {
                    let i = Int(mark.as(Double.self) ?? -1) - plot.start
                    if plot.bars.indices.contains(i) { Text(numbers.name(plot.bars[i], plot.unit)).font(.round(.caption2, .regular)).foregroundStyle(Tint.quiet).fixedSize().frame(width: 1) }
                }
            }
        }
        .chartYAxis {
            AxisMarks(position: .leading, values: .automatic(desiredCount: 3)) { mark in
                AxisGridLine().foregroundStyle(Color.line.opacity(0.5))
                AxisValueLabel { if let n = mark.as(Double.self), n > 0 { Text(numbers.bare(plot.figure.show(n).whole)).font(.round(.caption2, .regular)).foregroundStyle(Tint.quiet) } }
            }
        }
        .chartLegend(.hidden)
        .chartXAxis(isBare ? .hidden : .automatic).chartYAxis(isBare ? .hidden : .automatic)
        .chartPlotStyle { $0.clipped() } // what comes in and goes out at the side
        .dynamicTypeSize(...DynamicTypeSize.xLarge)
    }

    private func middle(_ i: Int) -> Double { Double(plot.start + i) + 0.5 }

    /// Of the bars, those with a name under them: so few that no name reaches the next one.
    private var named: [Double] {
        let every = max(1, Int((Double(plot.bars.count) / ((["hour", "month"].contains(plot.unit) ? 4 : 5) - (type > .large ? 1 : 0))).rounded(.up)))
        return stride(from: 0, to: plot.bars.count, by: every).map(middle)
    }
    private func has(_ series: Plot.Series, _ i: Int) -> Bool { series.values.indices.contains(i) && series.values[i] != nil }
    /// A line is broken where nothing is known.
    private func part(_ series: Plot.Series, _ i: Int) -> Int { series.values[..<i].count { $0 == nil } }
    private func alone(_ series: Plot.Series, _ i: Int) -> Bool { !has(series, i - 1) && !has(series, i + 1) }
    private struct Part: Identifiable { var id: String, from = 0.0, to = 0.0, isBottom = false, isTop = false }
    /// What a bar is made of, from the bottom to the top.
    private func parts(_ i: Int) -> [Part] {
        var parts = Plot.slots.map { Part(id: $0) }, sum = 0.0
        for at in parts.indices {
            let n = i < 0 ? 0 : max(0, plot.series.first { $0.id == parts[at].id }?.values[i] ?? 0)
            (parts[at].from, parts[at].to) = (sum, sum + n)
            sum += n
        }
        if let bottom = parts.firstIndex(where: { $0.to > 0 }), let top = parts.lastIndex(where: { $0.to > $0.from }) { (parts[bottom].isBottom, parts[top].isTop) = (true, true) }
        return parts
    }
}

/// Counts the charts that have nothing to do with the one before: they take its place. In the others the bars go to where they are now.
private final class Drawn {
    private var last: (plot: Plot, query: Query?)?, count = 0

    func number(_ plot: Plot, _ query: Query?) -> Int {
        if let last, last.plot.unit != plot.unit || last.plot.figure != plot.figure || !last.plot.places.overlaps(plot.places) || (plot.figure.isLevel && last.plot.places != plot.places) || (Motion.isReduced && last.query != query) { count += 1 }
        last = (plot, query)
        return count
    }
}

/// A part of a bar: round at the very top, and a little above the one under it.
nonisolated private struct Segment: Shape {
    var isTop: Bool, isBottom: Bool
    func path(in box: CGRect) -> Path {
        let gap = isBottom || box.height < 3 ? 0 : 1.5, round = isTop ? min(3, box.height) : 0
        return UnevenRoundedRectangle(topLeadingRadius: round, topTrailingRadius: round, style: .continuous).path(in: CGRect(x: box.minX, y: box.minY, width: box.width, height: box.height - gap))
    }
}

/// What one bar is made of.
private struct Tip: View {
    var plot: Plot
    var at: Int

    var body: some View {
        let rows = plot.rows(at)
        VStack(alignment: .leading, spacing: 4) {
            Text(numbers.name(plot.bars[at], plot.unit, full: true)).font(.round(.footnote, .regular)).foregroundStyle(.secondary)
            if rows.isEmpty { Text(say("chart.none")) }
            ForEach(rows, id: \.id) { x in
                if x.id.isEmpty { Divider() }
                row(x.name, x.amount, x.id)
            }
        }
        .font(.footnote).padding(10)
        .background(.regularMaterial, in: .rect(cornerRadius: 12, style: .continuous))
        .fixedSize()
    }

    private func row(_ name: String, _ amount: Amount?, _ company: String) -> some View {
        HStack(spacing: 6) {
            Dot(company: company).opacity(company.isEmpty ? 0 : 1)
            Text(name)
            Spacer(minLength: 14)
            Num(amount: amount, style: .footnote, weight: .semibold)
        }
    }
}

// MARK: tables

/// Side by side on a phone, where there is only room for four.
private struct Rows<Cell: View>: View {
    var figures: [Figure]
    @ViewBuilder var cell: (Figure) -> Cell

    var body: some View {
        ForEach(Array(stride(from: 0, to: figures.count, by: 4)), id: \.self) { start in
            HStack(spacing: 8) {
                ForEach(0..<(figures.count > 4 ? 4 : figures.count), id: \.self) { i in
                    if start + i < figures.count { cell(figures[start + i]).frame(maxWidth: .infinity, alignment: .leading) } else { Color.clear.frame(maxWidth: .infinity, maxHeight: 1) }
                }
            }
        }
    }
}

/// The numbers of a row in columns: under its name on a phone, beside it where there is room.
struct Columns<Name: View>: View {
    var figures: [Figure], sum: Sum
    var weight = Font.Weight.medium
    @ViewBuilder var name: Name
    @ScaledMetric(relativeTo: .subheadline) private var width = 92
    @Environment(\.isWide) private var isWide
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        if type.isAccessibilitySize { // too large for columns, so each number says what it is
            VStack(alignment: .leading, spacing: 4) {
                name
                ForEach(figures) { x in HStack { Text(x.name).font(.footnote).foregroundStyle(.secondary); Spacer(); number(x) } }
            }
        } else if isWide {
            HStack(spacing: 8) { name.frame(minWidth: 120, maxWidth: .infinity, alignment: .leading); numbers(.trailing, width).layoutPriority(1) } // the name has all that they leave
        } else {
            VStack(alignment: .leading, spacing: 4) { name; Rows(figures: figures) { number($0, named: true) } }
        }
    }

    private func numbers(_ side: Alignment, _ width: CGFloat) -> some View {
        ForEach(figures) { x in number(x, named: true).frame(maxWidth: width, alignment: side) }
    }

    /// A speed with the waiting in it is grey, and says so to whoever cannot see that.
    private func number(_ x: Figure, named: Bool = false) -> some View {
        Num(amount: x.show(sum), weight: weight).foregroundStyle([.waits, .quiet].contains(x.mark(sum)) ? .secondary : .primary)
            .accessibilityLabel((named ? x.name + " " : "") + x.said(sum))
    }
}

/// Under a table where such a speed is on show.
struct Waits: View {
    var figures: [Figure], sums: [Sum]
    let by: Figure? // what they are in the order of, where that is a figure: only in the order of the speed do these come after the others
    var words: String? { figures.contains(.speed) && sums.contains { Figure.speed.mark($0) == .waits } ? say(by == .speed ? "speed.waits" : "speed.grey") : nil }
    var body: some View { if let words { Text(words) } }
}

/// The models by company, best first, as a table on the first page.
private struct ModelsSection: View {
    var data: Overview
    var figures: [Figure]
    @Environment(Desk.self) private var desk
    @State private var open: Set<String> = []

    var body: some View {
        let view = "overview"
        let by = figures.first { $0.rawValue == desk.shown.sort[view] } ?? figures[0]
        let flipped = desk.shown.flipped[view] ?? false
        let sorted = data.by_model.sorted { by.before($0.sum, $1.sum, flipped: flipped) }
        let companies = !desk.shown.grouped ? [] : Dictionary(grouping: sorted) { $0.provider }.map { (id: $0, sum: $1.reduce(Sum()) { $0 + $1.sum }, models: $1) }.sorted { by.before($0.sum, $1.sum, flipped: flipped) }
        let onShow = desk.shown.grouped ? companies.flatMap { fold($0.models, $0.id).shown } : fold(sorted, "all").shown
        Section {
            Heads(title: say("by.model"), figures: figures, by: by, flipped: flipped) { figure in
                withAnimation(Motion.standard) { (desk.shown.sort[view], desk.shown.flipped[view]) = (figure.rawValue, figure == by && !flipped) }
            }
            if desk.shown.grouped {
                ForEach(companies, id: \.id) { company in
                    if company.models.count == 1 { row(company.models[0], dot: true) } else {
                        NavigationLink(value: Place.company(company.id, Scope())) {
                            Columns(figures: figures, sum: company.sum, weight: .semibold) {
                                HStack(spacing: 8) { Dot(company: company.id); Text(company.models[0].who.company).font(.subheadline.weight(.semibold)) }
                            }
                        }
                        .listRowSeparator(.hidden, edges: .bottom)
                        rows(company.models, company.id, dot: false)
                    }
                }
            } else { rows(sorted, "all", dot: true) }
            let missing = figures.contains(.cost) ? data.by_model.filter(\.wantsPrice) : []
            ForEach(missing, id: \.id) { model in NavigationLink("\(say("price.missing")) \(model.label)", value: Place.model(model.id, Scope())).font(.footnote) }
        } footer: { Waits(figures: figures, sums: companies.map(\.sum) + onShow.map(\.sum), by: by) }
    }

    /// The ones that hardly count are behind one row.
    private func fold(_ models: [Of<Overview.Model>], _ key: String) -> (folds: Bool, small: Int, shown: [Of<Overview.Model>]) {
        let small = models.filter { $0.sum.cost < 0.01 * data.totals.cost && $0.sum.tokens < 0.01 * data.totals.tokens && !$0.wantsPrice }
        let folds = models.count > 3 && small.count > 1
        return (folds, small.count, folds && !open.contains(key) ? models.filter { model in !small.contains { $0.id == model.id } } : models)
    }

    @ViewBuilder private func rows(_ models: [Of<Overview.Model>], _ key: String, dot: Bool) -> some View {
        let (folds, small, shown) = fold(models, key)
        ForEach(shown, id: \.id) { model in
            row(model, dot: dot).listRowSeparator(dot || (!folds && model.id == shown.last?.id) ? .automatic : .hidden, edges: .bottom)
        }
        if folds {
            Button(open.contains(key) ? say("less") : say("models.more", ["n": numbers.whole(Double(small))])) {
                withAnimation(Motion.quick) { _ = open.remove(key) ?? open.insert(key).memberAfterInsert }
            }
            .font(.subheadline).buttonStyle(.borderless)
        }
    }

    private func row(_ model: Of<Overview.Model>, dot: Bool) -> some View {
        NavigationLink(value: Place.model(model.id, Scope())) {
            Columns(figures: figures, sum: model.sum) { HStack(spacing: 8) { if dot { Dot(company: model.provider) }; Text(model.label).font(.subheadline) }.padding(.leading, dot ? 0 : 17) }
        }
    }
}

/// The names of the columns. A tap sorts by one, a second one the other way round.
private struct Heads: View {
    var title: String
    var figures: [Figure]
    var by: Figure?
    var flipped = false
    var leads = true // whether its rows do, with an arrow at their end
    var sort: ((Figure) -> Void)?
    @ScaledMetric(relativeTo: .subheadline) private var width = 92
    @Environment(\.isWide) private var isWide
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        let title = Text(title).font(.headline).accessibilityAddTraits(.isHeader).accessibilityHidden(title.isEmpty)
        Group {
            if type.isAccessibilitySize {
                if !self.title.isEmpty || sort != nil { VStack(alignment: .leading, spacing: 4) { // the names of the numbers are in each row
                    if !self.title.isEmpty { title }
                    if let by, let sort {
                        HStack {
                            Picker(say("sort"), selection: Binding { by } set: { sort($0) }) { ForEach(figures) { Text($0.name).tag($0) } }.pickerStyle(.menu).labelsHidden().fixedSize()
                            Button { sort(by) } label: { arrow }.accessibilityLabel(say(isUp ? "sorted.up" : "sorted.down"))
                        }
                        .buttonStyle(.borderless)
                    }
                } }
            } else if isWide { HStack(spacing: 8) { title.frame(minWidth: 120, maxWidth: .infinity, alignment: .leading); names(.trailing, width).layoutPriority(1) } } else {
                VStack(alignment: .leading, spacing: 10) { if !self.title.isEmpty { title }; Rows(figures: figures) { name($0, .leading, .infinity) } }
            }
        }
        .padding(.trailing, leads ? arrowWidth : 0)
        .listRowSeparator(.hidden, edges: .bottom)
    }

    private var isUp: Bool { flipped != (by == .first) }
    private var arrow: some View { Image(systemName: "chevron.down").imageScale(.small).rotationEffect(.degrees(isUp ? 180 : 0)) }

    private func names(_ side: Alignment, _ width: CGFloat) -> some View {
        ForEach(figures) { name($0, side, width) }
    }

    private func name(_ figure: Figure, _ side: Alignment, _ width: CGFloat) -> some View {
        Button { sort?(figure) } label: {
            HStack(spacing: 2) {
                Text(figure.name).lineLimit(1).minimumScaleFactor(0.6)
                if figure == by { arrow }
            }
            .font(.footnote).foregroundStyle(figure == by ? .primary : .secondary).frame(maxWidth: width, alignment: side).contentShape(.rect)
        }
        .buttonStyle(.plain).allowsHitTesting(sort != nil) // disabled, they would be pale
        .accessibilityHidden(sort == nil) // each number says it
        .accessibilityValue(figure == by ? say(isUp ? "sorted.up" : "sorted.down") : "")
    }
}

// MARK: pages

/// How much, when and with whom. All the rest is a row that leads to it, unless it was put back here in the settings.
struct OverviewPage: View {
    @Environment(Desk.self) private var desk

    var body: some View {
        let shown = desk.shown, cards = shown.parts.filter(\.on).map(\.id)
        Screen(query: desk.overview(), title: Page.overview.name, isFirst: true) { (data: Overview) in
            let figures = shown.figures.filter(\.on).figures
            if data.totals.isEmpty { Empty() } else {
                FiguresView(data: data, figures: figures, chart: shown.has("chart"), legend: shown.has("models") && !shown.grouped)
                if figures.contains(.cost) { PlusNote(sum: data.totals, pick: .unpriced(Scope(), "")) }
                if !shown.has("models") { CompaniesSection(data: data, figure: figures.first { $0.rawValue == shown.by["overview"] } ?? figures[0]) }
            }
            ForEach(cards, id: \.self) { card in
                switch card {
                case "limits": LimitsSection(data: data)
                case "models" where !data.totals.isEmpty: ModelsSection(data: data, figures: figures)
                case "machines" where !data.totals.isEmpty: MachinesSection(data: data, figures: figures)
                case "tools" where !data.totals.isEmpty: ToolsSection(data: data, figures: figures)
                default: EmptyView()
                }
            }
            MoreSection(data: data)
        }
        .task { await desk.loadAhead() }
    }
}

/// The companies with one number each, best first.
private struct CompaniesSection: View {
    var data: Overview, figure: Figure
    @State private var isOpen = false
    private typealias Company = (id: String, sum: Sum, models: [Of<Overview.Model>])

    var body: some View {
        let all: [Company] = Dictionary(grouping: data.by_model) { $0.provider }.map { (id: $0, sum: $1.reduce(Sum()) { $0 + $1.sum }, models: $1) }.sorted { figure.before($0.sum, $1.sum, flipped: false) }
        let most = all.count == 5 ? 5 : min(4, all.count) // a row that says “1 more” takes the place of that one
        Section {
            ForEach(all.prefix(most), id: \.id) { row($0) }
            if most < all.count {
                let rest = all[most...]
                DisclosureGroup(isExpanded: $isOpen) { ForEach(rest, id: \.id) { row($0) } } label: {
                    value(rest.reduce(Sum()) { $0 + $1.sum }) { Text(t("%@ more", numbers.whole(Double(rest.count)))).foregroundStyle(.secondary).padding(.leading, 19) }
                }
                .disclosureGroupStyle(Fold())
            }
        } footer: { Waits(figures: [figure], sums: all.map(\.sum), by: figure) }
    }

    /// One with a single model has nothing to say that its model does not.
    private func row(_ company: Company) -> some View {
        NavigationLink(value: company.models.count == 1 ? Place.model(company.models[0].id, Scope()) : .company(company.id, Scope())) {
            value(company.sum) { HStack(spacing: 10) { Dot(company: company.id); Text(company.models[0].who.company) } }
        }
    }

    private func value(_ sum: Sum, @ViewBuilder _ name: () -> some View) -> some View {
        LabeledContent { Num(amount: figure.show(sum), style: .body).foregroundStyle(figure.mark(sum) == .waits ? Tint.quiet : .primary).accessibilityLabel(figure.said(sum)) } label: { name() }
    }
}

/// The pages behind this one, each with a short word that is known already.
private struct MoreSection: View {
    var data: Overview
    @Environment(Desk.self) private var desk

    var body: some View {
        let now = Date.now.timeIntervalSince1970 * 1000, shown = desk.shown, all = data.totals
        Section {
            if !shown.has("limits"), let plan = data.plans(now).min(by: Snapshot.Plan.sooner) { row(.limits) { if !plan.isOld { FirstLimit(plan: plan, now: now) } } }
            row(shown.has("models") ? .names : .models) { }
            row(.sessions) { }
            row(.cache) { number(Figure.hit.show(all)) }
            row(.calls) { number(Figure.calls.show(all)) }
            if !shown.has("machines"), desk.machines.count > 1 { row(.machines) { number(Figure.calls.show(Double(desk.machines.count))) } }
            if !shown.has("tools"), data.by_agent.count > 1 { row(.tools) { number(Figure.calls.show(Double(data.by_agent.count))) } }
        }
    }

    private func row(_ page: Page, @ViewBuilder _ value: () -> some View) -> some View {
        NavigationLink(value: Place.page(page)) { LabeledContent { value() } label: { Text(page.name) } }
    }

    @ViewBuilder private func number(_ amount: Amount?) -> some View { if let amount { Num(amount: amount, style: .body, weight: .regular).foregroundStyle(Color.secondary) } }
}

/// The models with all that is known of them, and the way to the names they answered with.
struct ModelsPage: View {
    @Environment(Desk.self) private var desk

    var body: some View {
        Screen(query: desk.overview(), title: Page.models.name) { (data: Overview) in
            if data.totals.isEmpty { Empty() } else {
                let measure = Measure.details(desk.shown)
                FigurePicks(measure: measure)
                ModelRanks(data: data, measure: measure)
                if measure.picked(desk.shown) == .cost, data.totals.isShort { Section { PlusNote(sum: data.totals, pick: .unpriced(Scope(), "")) } }
                Trend(data: data, measure: measure)
            }
            Section { NavigationLink(say("act.names"), value: Place.names(Scope())).font(.subheadline) }
        }
    }
}

/// One tool alone.
struct ToolPage: View {
    var id: String
    @Environment(Desk.self) private var desk

    var body: some View {
        let scope = Scope(agent: id)
        Screen(query: desk.overview(scope), title: id) { (data: Overview) in
            let measure = Measure.details(desk.shown)
            if data.totals.isEmpty { Empty() } else {
                FigurePicks(measure: measure)
                Hero(data: data, measure: measure, sum: data.totals, legend: !desk.shown.grouped)
                ModelRanks(data: data, measure: measure, scope: scope)
                Section { Rest(measure: measure, sum: data.totals); PlusNote(sum: data.totals, pick: .unpriced(scope, "")) }
                if desk.shown.has("machines") { MachinesSection(data: data, figures: desk.shown.details.figures) }
            }
        }
    }
}

struct MachinesPage: View {
    @Environment(Desk.self) private var desk
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        Screen(query: desk.overview(), title: Page.machines.name) { (data: Overview) in
            let measure = Measure.details(desk.shown), machines = data.by_device.filter { !$0.sum.isEmpty || $0.silent }
            if machines.isEmpty { Empty() } else {
                FigurePicks(measure: measure)
                Section {
                    RankedRows(measure: measure, rows: machines.map { Ranked(id: $0.id + ($0.state ?? ""), sum: $0.sum) }) { x, how in
                        let machine = machines.first { $0.id + ($0.state ?? "") == x.id }!, isOne = !machine.id.isEmpty && machine.state != "account"
                        Button { desk.device = desk.device == machine.id ? "" : machine.id; dismiss() } label: { // to what it did: the first page says its name
                            Rank(amount: how.some.show(x.sum), units: how.units, part: how.part, tint: Tint.quiet, mark: how.some.mark(x.sum)) { MachineName(machine: machine) }.contentShape(.rect)
                        }
                        .wholeRow().listRowSeparator(.hidden)
                        .allowsHitTesting(isOne).accessibilityRemoveTraits(isOne ? [] : .isButton) // disabled, it would be pale
                    }
                    if measure.picked(desk.shown) == .cost { PlusNote(sum: data.totals, pick: .unpriced(Scope(), "")) }
                } footer: { Waits(figures: [measure.picked(desk.shown)], sums: machines.map(\.sum), by: measure.picked(desk.shown)) }
            }
        }
    }
}

struct ToolsPage: View {
    @Environment(Desk.self) private var desk

    var body: some View {
        Screen(query: desk.overview(), title: Page.tools.name) { (data: Overview) in
            let measure = Measure.details(desk.shown)
            if data.totals.isEmpty { Empty() } else {
                FigurePicks(measure: measure)
                Section {
                    RankedRows(measure: measure, rows: data.by_agent.map { Ranked(id: $0.id, sum: $0.sum) }) { x, how in
                        NavigationLink(value: Place.tool(x.id)) {
                            Rank(amount: how.some.show(x.sum), units: how.units, part: how.part, tint: Tint.quiet, mark: how.some.mark(x.sum)) { Text(data.by_agent.first { $0.id == x.id }?.label ?? x.id) }
                        }
                        .listRowSeparator(.hidden)
                    }
                    if measure.picked(desk.shown) == .cost { PlusNote(sum: data.totals, pick: .unpriced(Scope(), "")) }
                } footer: { Waits(figures: [measure.picked(desk.shown)], sums: data.by_agent.map(\.sum), by: measure.picked(desk.shown)) }
            }
        }
    }
}

/// A tap shows only that one, a second tap all of them again.
private struct MachinesSection: View {
    var data: Overview, figures: [Figure]
    @Environment(Desk.self) private var desk

    var body: some View {
        let machines = data.by_device.filter { !$0.sum.isEmpty || $0.silent }
        Section {
            Heads(title: say("part.machines"), figures: figures, leads: false)
            ForEach(machines, id: \.id) { x in
                Button { desk.device = desk.device == x.id ? "" : x.id } label: {
                    Columns(figures: figures, sum: x.sum) {
                        MachineName(machine: x).font(.subheadline)
                    }
                }
                .wholeRow()
                .allowsHitTesting(!x.id.isEmpty && x.state != "account").accessibilityRemoveTraits(x.id.isEmpty || x.state == "account" ? .isButton : []) // disabled, it would be pale
            }
        } footer: { Waits(figures: figures, sums: machines.map(\.sum), by: nil) }
    }
}

/// With what there is to be said of it.
private struct MachineName: View {
    var machine: Of<Overview.Machine>
    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(name(machine.who))
            if machine.silent || machine.state == "account" { Text(machine.silent ? heard(machine.who) : say("account.note")).font(.footnote).foregroundStyle(machine.silent ? AnyShapeStyle(Tint.warn) : AnyShapeStyle(.secondary)) }
        }
    }
}

private struct ToolsSection: View {
    var data: Overview, figures: [Figure]

    var body: some View {
        Section {
            Heads(title: say("part.tools"), figures: figures)
            ForEach(data.by_agent, id: \.id) { x in
                NavigationLink(value: Place.tool(x.id)) { Columns(figures: figures, sum: x.sum) { Text(x.label).font(.subheadline) } }
            }
        } footer: { Waits(figures: figures, sums: data.by_agent.map(\.sum), by: nil) }
    }
}

/// How much of what is sent comes out of the cache.
struct CachePage: View {
    @Environment(Desk.self) private var desk

    var body: some View {
        Screen(query: desk.overview(), title: Page.cache.name) { (data: Overview) in
            if data.totals.isEmpty { Empty() } else {
                FigurePicks(measure: .cache)
                ModelRanks(data: data, measure: .cache, scope: Scope())
                Trend(data: data, measure: .cache)
                mix(data)
            }
        }
    }

    /// What was paid for which kind of token.
    private func mix(_ data: Overview) -> some View {
        let all = data.totals
        let kinds = [(Figure.read, "cache_read"), (.fresh, "input"), (.write, "cache_write"), (.output, "output")].map { figure, key in
            (figure, Sum(cost: all.cost_parts[key] ?? 0, tokens: figure.of(all) ?? 0, unpriced: data.by_model.contains { $0.lacksPrice && figure.of($0.sum) != 0 } ? 1 : 0))
        }
        .filter { $1.tokens > 0 }.sorted { ($0.1.cost, $0.1.tokens) > ($1.1.cost, $1.1.tokens) }
        let units = Units(kinds.map { Figure.cost.show($0.1) })
        return Section {
            Board { Text(say("cache.mix")).font(.headline).accessibilityAddTraits(.isHeader).listRowSeparator(.hidden); ForEach(kinds, id: \.0) { figure, sum in
                Rank(amount: Figure.cost.show(sum), units: units, part: Figure.cost.part(sum, of: kinds.map(\.1)), tint: Tint.quiet) {
                    VStack(alignment: .leading, spacing: 2) { Text(figure.name); Text(figure.show(sum.tokens).whole).font(.round(.footnote, .regular)).foregroundStyle(.secondary) }
                }
            } }
            if all.cost_parts_estimated { Text(say("cache.estimated")).font(.footnote).foregroundStyle(.secondary).listRowSeparator(.hidden) }
            PlusNote(sum: all, pick: .unpriced(Scope(), ""))
        }
    }
}

/// One company alone.
struct CompanyPage: View {
    var id: String, scope: Scope
    @Environment(Desk.self) private var desk
    @State private var name: String? // the last one known: it stays while another stretch of time is asked for

    var body: some View {
        let known: Overview? = desk.kept(desk.overview(scope)), found = known?.by_model.first { $0.provider == id }?.who.company
        Screen(query: desk.overview(scope), title: found ?? name ?? Words.company(id)) { (data: Overview) in
            let measure = Measure.details(desk.shown), models = data.by_model.filter { $0.provider == id }, sum = models.reduce(Sum()) { $0 + $1.sum }
            if models.isEmpty { Empty() } else {
                FigurePicks(measure: measure)
                Hero(data: data, measure: measure, sum: sum, only: models)
                ModelRanks(data: data, measure: measure, only: models, scope: scope)
                Section { Rest(measure: measure, sum: sum); PlusNote(sum: sum, pick: models.count > 1 ? .unpriced(scope, id) : nil) }
            }
        }
        .onChange(of: found, initial: true) { if let found { name = found } }
    }
}

/// What a sum leaves out: the models without a price. One can be set on the page of each.
struct UnpricedPage: View {
    var scope: Scope, company: String // "": of all of them
    @Environment(Desk.self) private var desk

    var body: some View {
        Screen(query: desk.overview(scope), title: say("cost.none")) { (data: Overview) in
            let models = data.by_model.filter { $0.lacksPrice && (company.isEmpty || $0.provider == company) }
            if models.isEmpty { Empty() } else {
                Section {
                    ForEach(models, id: \.id) { model in
                        NavigationLink(value: Place.model(model.id, scope)) { Line(title: model.label, dot: model.provider, amount: Figure.tokens.show(Sum(tokens: model.sum.unpriced))) }
                    }
                }
            }
        }
    }
}

/// Two beside each other, each under its name.
private struct Tiles: View {
    var all: [(name: String, value: String)]
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        let across = type.isAccessibilitySize ? 1 : 2
        Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 14) {
            ForEach(Array(stride(from: 0, to: all.count, by: across)), id: \.self) { start in
                GridRow {
                    ForEach(start..<min(all.count, start + across), id: \.self) { i in
                        VStack(alignment: .leading, spacing: 2) { Text(all[i].name).font(.footnote).foregroundStyle(.secondary); Text(all[i].value).font(.round(.body, .semibold)) }
                            .frame(maxWidth: .infinity, alignment: .leading).accessibilityElement(children: .combine)
                    }
                }
            }
        }
        .padding(.vertical, 4)
    }
}

/// One model alone, with its price.
struct ModelPage: View {
    static let rates = [("input", "price.input"), ("output", "fig.output"), ("cache_read", "fig.read"), ("cache_write", "fig.write")]
    var id: String, scope: Scope
    @Environment(Desk.self) private var desk
    @State private var name: String? // the last one known: it stays while another stretch of time is asked for

    var body: some View {
        let known: Overview? = desk.kept(desk.overview(scope)), found = known?.by_model.first { $0.id == id }?.label
        Screen(query: desk.overview(scope), title: found ?? name ?? ModelName.shown(id)) { (data: Overview) in
            if let x = data.by_model.first(where: { $0.id == id }) {
                let measure = Measure.details(desk.shown)
                FigurePicks(measure: measure)
                Hero(data: data, measure: measure, sum: x.sum, only: [x])
                Section {
                    Rest(measure: measure, sum: x.sum, isGuess: x.isGuess)
                    Fact("d.sessions", numbers.whole(x.sessions))
                    Fact("tool", words: listed(x.agents))
                    PlusNote(sum: x.sum)
                }
                if id != ModelName.none { Section {
                    if x.reported_cost, !x.lacksPrice { Text(say("price.reported")).font(.subheadline).foregroundStyle(.secondary) } else {
                        if let rates = x.rates { Tiles(all: Self.rates.map { key, word in (say(word), rates[key].map { $0.price == 0 ? say("cost.free") : numbers.rate($0.price) } ?? "–") }) }
                        Opens { Text(say(x.rates == nil ? "price.set" : "price.edit")).font(.subheadline).foregroundStyle(desk.look.theme.accent ?? .accentColor) } leaf: { PriceView(model: x).id(x.id) } // what is typed belongs to this one
                    }
                } header: { Text(say("price") + (x.isGuess ? " · " + say("estimated") : "")) } }
                Section {
                    var inside = scope
                    let _ = inside.model = id
                    NavigationLink(say("act.names"), value: Place.names(inside))
                    NavigationLink(say("act.calls"), value: Place.calls(inside))
                }
            } else { Empty() }
        }
        .onChange(of: found, initial: true) { if let found { name = found } }
    }
}

private struct PriceView: View {
    var model: Of<Overview.Model>
    @Environment(Desk.self) private var desk
    @Environment(\.dismiss) private var dismiss
    @Environment(\.dynamicTypeSize) private var type
    @State private var prices: [String: String] = [:]
    @State private var opened: [String: Double] = [:] // what the fields were opened with
    @State private var why = ""
    @State private var isSaving = false

    var body: some View {
        // What the cache costs can be left empty: it stays as it is.
        let isReady = ModelPage.rates.allSatisfy { key, _ in
            let text = prices[key] ?? ""
            return numbers.price(text) != nil || (key.hasPrefix("cache") && text.isEmpty)
        }
        let row = type.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading)) : AnyLayout(HStackLayout())
        Leaf(title: model.label, height: 250, isReady: isReady && !isSaving, done: save) {
            Section {
                ForEach(ModelPage.rates, id: \.0) { key, word in
                    row { // not LabeledContent: the field would take half of it, and long names lose their end
                        Text(say(word)).layoutPriority(1)
                        // As text: a number would only be known once the keyboard has left the field.
                        TextField(say(word), text: Binding { prices[key] ?? "" } set: { prices[key] = $0 }, prompt: Text(verbatim: key.hasPrefix("cache") ? opened[key].map(numbers.typed) ?? "" : "0")).labelsHidden().multilineTextAlignment(type.isAccessibilitySize ? .leading : .trailing).font(.round(.body, .regular))
                            #if os(iOS)
                            .keyboardType(.decimalPad)
                            #endif
                    }
                }
            } header: { Text(say("price")) } footer: { Text(why).foregroundStyle(Tint.danger) }
        }
        .onAppear {
            for (key, _) in ModelPage.rates {
                opened[key] = model.rates?[key]?.price
                prices[key] = opened[key].map(numbers.typed)
            }
        }
    }

    private func save() {
        isSaving = true
        let sent = numbers.sheet(prices, opened: opened)
        var body: [String: any Sendable] = ["model": model.id, "kept": sent.kept]
        for (key, n) in sent.rates { body[key] = n }
        Task { [body, turn = desk.turn] in
            why = await desk.save("api/prices", body, turn: turn) ?? ""
            isSaving = false
            if why.isEmpty { dismiss() }
        }
    }
}
