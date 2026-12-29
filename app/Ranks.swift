import SwiftUI

// What the pages behind the first one are made of: one figure at a time, and everything compared by it. As on the page in the browser.

/// The figures of a page and which of them is looked at. The cache has its own, all the others share one choice.
struct Measure {
    var figures: [Figure], key: String
    static let cache = Measure(figures: [.hit, .read, .write, .fresh], key: "cache")
    static let names = Measure(figures: [.calls, .speed, .first], key: "names")
    static func details(_ shown: Shown) -> Measure { Measure(figures: shown.details.figures, key: "models") }

    func picked(_ shown: Shown) -> Figure { figures.first { $0.rawValue == shown.by[key] } ?? figures[0] }
    func isFlipped(_ shown: Shown) -> Bool { shown.flipped[key] ?? false }
    /// On the cache page every figure is about the cache, so that is left out of their names.
    func name(_ figure: Figure) -> String { key == "cache" ? say("head." + figure.rawValue) : figure.name }
}

/// The system's own control for one of a few, over the cards of a page and as wide as they are. More of them than have room beside each other are in a menu.
struct Picks<Value: Hashable, Choices: View>: View {
    var name: String, count: Int
    @Binding var picked: Value
    @ViewBuilder var choices: Choices
    @Environment(\.isWide) private var isWide
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        let picker = Picker(name, selection: $picked) { choices }
        let control = Group {
            if type.isAccessibilitySize || count > (isWide ? 7 : 4) {
                #if os(iOS)
                picker.pickerStyle(.menu).labelsHidden().frame(maxWidth: .infinity, alignment: .leading) // what is picked says enough, and begins where the title does
                #else
                picker.pickerStyle(.menu)
                #endif
            } else { picker.pickerStyle(.segmented).labelsHidden().tint(.picked).fills() }
        }
        .controlSize(.large).frame(maxWidth: .infinity)
        Group {
            #if os(macOS)
            Section { } header: { control.fontWeight(.regular) } // over the cards: a Mac puts every row into one
            #else
            Section { control.listRowInsets(.init()).listRowBackground(Color.clear).listRowSeparator(.hidden) }
            #endif
        }
        .sensoryFeedback(.selection, trigger: picked)
    }
}

/// Which figure a page is about.
struct FigurePicks: View {
    var measure: Measure
    @Environment(Desk.self) private var desk

    var body: some View {
        Picks(name: say("figures"), count: measure.figures.count, picked: Binding { measure.picked(desk.shown) } set: { figure in
            withAnimation(Motion.standard) { (desk.shown.by[measure.key], desk.shown.flipped[measure.key]) = (figure.rawValue, false) }
        }) { ForEach(measure.figures) { Text(measure.name($0)).tag($0) } }
    }
}

/// How wide the units of a table are, and the numbers before them: as wide as the widest, so that all of them stand under each other.
struct Units: Equatable {
    var all: [String] = []
    init(_ amounts: [Amount?]) { all = Array(Set(amounts.compactMap { $0?.unit }.filter { !$0.isEmpty })).sorted() }
}

/// A number that ends where all the others end, and its unit in a column of its own.
struct Measured: View {
    var amount: Amount?
    var units: Units
    var style = Font.TextStyle.body
    var weight = Font.Weight.semibold

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: units.all.isEmpty ? 0 : 3) {
            if let amount { Text(amount.text).font(.round(style, weight)) } else { Text(verbatim: "–").foregroundStyle(.tertiary) }
            ZStack(alignment: .leadingFirstTextBaseline) {
                ForEach(units.all, id: \.self) { Text($0).hidden() }
                if let amount { Text(amount.unit).foregroundStyle(Tint.quiet) }
            }
            .font(style == .footnote ? .caption2 : .caption)
        }
        .lineLimit(1).fixedSize().accessibilityElement(children: .ignore).accessibilityLabel(amount?.whole ?? "–")
    }
}

/// A name, its number, and a bar under them. part: how much of the bar is full; nothing where nobody knows.
struct Rank<Name: View>: View {
    var amount: Amount?
    var units: Units
    var part: Double?
    var tint: Color
    var mark = Mark.plain
    var said = "" // what the number is, for those who only hear it
    @ViewBuilder var name: Name
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        let row = type.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 2)) : AnyLayout(HStackLayout(alignment: .firstTextBaseline, spacing: 10))
        VStack(alignment: .leading, spacing: 6) {
            row {
                name.frame(maxWidth: .infinity, alignment: .leading)
                Measured(amount: amount, units: units).foregroundStyle(mark == .warns ? AnyShapeStyle(Tint.warn) : mark == .plain ? AnyShapeStyle(.primary) : AnyShapeStyle(.secondary))
            }
            if let part { Gauge(value: min(1, max(0, part))) { EmptyView() }.gaugeStyle(.left).tint(tint).accessibilityHidden(true) }
        }
        .padding(.vertical, rowRoom).listRowSeparator(.hidden)
        .accessibilityElement(children: .combine).accessibilityValue(mark.words)
    }
}

private extension View {
    /// As wide as the page, also on a Mac.
    @ViewBuilder func fills() -> some View { if #available(iOS 26, macOS 26, *) { buttonSizing(.flexible) } else { self } }
}

/// The rows of one table. By itself a Mac draws a line under each and makes them as high as a setting, so there all of them are one row.
struct Board<Rows: View>: View {
    @ViewBuilder var rows: Rows

    var body: some View {
        #if os(macOS)
        VStack(alignment: .leading, spacing: 0) { rows }.buttonStyle(Lit())
        #else
        rows
        #endif
    }
}

#if os(macOS)
/// What can be pressed says so under the pointer.
private struct Lit: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View { Row(label: configuration.label, isPressed: configuration.isPressed) }
    private struct Row<Label: View>: View {
        var label: Label, isPressed: Bool
        @State private var isOver = false
        var body: some View {
            label.contentShape(.rect).background { RoundedRectangle(cornerRadius: 8, style: .continuous).fill(.fill.tertiary).padding(.horizontal, -6).opacity(isPressed ? 1 : isOver ? 0.6 : 0) }.onHover { isOver = $0 }
        }
    }
}
let rowRoom = 6.0 // over and under what stands in a row
#else
let rowRoom = 2.0
#endif

/// Over the rows: which of them come first. A tap turns them round.
struct OrderHead: View {
    var measure: Measure
    @Environment(Desk.self) private var desk

    var body: some View {
        let figure = measure.picked(desk.shown), isFlipped = measure.isFlipped(desk.shown)
        let word = figure == .speed || figure == .first ? (isFlipped ? "sorted.slow" : "sorted.fast") : isFlipped ? "sorted.up" : "sorted.down"
        Button { withAnimation(Motion.standard) { desk.shown.flipped[measure.key] = !isFlipped } } label: {
            HStack(spacing: 3) { Text(say(word)); Image(systemName: "chevron.down").imageScale(.small).rotationEffect(.degrees(isFlipped ? 180 : 0)) }.font(.footnote).foregroundStyle(.secondary).contentShape(.rect)
        }
        .buttonStyle(.plain).padding(.bottom, rowRoom).listRowSeparator(.hidden) // as under every row, so that the first company is no nearer than the others
    }
}

extension Figure {
    /// How long the bar of each is: of the longest one, and a share of the whole. A long wait is a long bar.
    func part(_ x: Sum, of all: [Sum]) -> Double? {
        let most = self == .hit ? 1 : all.compactMap(of).max() ?? 0
        return most > 0 ? of(x).map { $0 / most } : nil
    }
}

/// One row of a table that is not of models.
struct Ranked: Identifiable { var id: String, sum: Sum }

/// Things of any kind by the figure that is picked, best first.
struct RankedRows<Row: View>: View {
    var measure: Measure, rows: [Ranked]
    @ViewBuilder var row: (Ranked, (some: Figure, units: Units, part: Double?)) -> Row
    @Environment(Desk.self) private var desk

    var body: some View {
        let figure = measure.picked(desk.shown), isFlipped = measure.isFlipped(desk.shown)
        let all = rows.map(\.sum), units = Units(all.map(figure.show))
        Board {
            if rows.count > 1 { OrderHead(measure: measure) }
            ForEach(rows.sorted { figure.before($0.sum, $1.sum, flipped: isFlipped) }) { x in row(x, (figure, units, figure.part(x.sum, of: all))) }
        }
    }
}

/// The models by the figure that is picked: under their companies, or all in one list, as the settings say.
struct ModelRanks: View {
    var data: Overview, measure: Measure
    var only: [Of<Overview.Model>]? // of one company
    var scope = Scope()
    @Environment(Desk.self) private var desk
    @State private var open: Set<String> = []

    var body: some View {
        let figure = measure.picked(desk.shown), isFlipped = measure.isFlipped(desk.shown)
        let models = (only ?? data.by_model).sorted { figure.before($0.sum, $1.sum, flipped: isFlipped) }
        let units = Units(models.map { figure.show($0.sum) })
        let companies = !desk.shown.grouped || only != nil ? [] : Dictionary(grouping: models) { $0.provider }.map { (id: $0, sum: $1.reduce(Sum()) { $0 + $1.sum }, models: $1) }.sorted { figure.before($0.sum, $1.sum, flipped: isFlipped) }
        Section { Board {
            if models.count > 1 { OrderHead(measure: measure) }
            if companies.isEmpty { rows(models, "all", figure, units) }
            ForEach(companies, id: \.id) { company in
                if company.models.count > 1 {
                    NavigationLink(value: Place.company(company.id, scope)) {
                        HStack(alignment: .firstTextBaseline) { title(company.models[0]); if figure.of(company.sum) != nil { Measured(amount: figure.show(company.sum), units: units, style: .footnote, weight: .regular).foregroundStyle(.secondary).accessibilityValue(figure.mark(company.sum).words) } }
                    }
                    .listRowSeparator(.hidden)
                } else { title(company.models[0]) }
                rows(company.models, company.id, figure, units)
            }
            if figure == .cost {
                let missing = models.filter(\.wantsPrice)
                ForEach(missing, id: \.id) { model in NavigationLink("\(say("price.missing")) \(model.label)", value: Place.model(model.id, scope)).font(.footnote).listRowSeparator(.hidden) }
            }
        } } footer: { Waits(figures: [figure], sums: models.map(\.sum), by: figure) }
    }

    private func title(_ model: Of<Overview.Model>) -> some View {
        HStack(spacing: 7) { Dot(company: model.provider); Text(model.who.company) }.font(.footnote).foregroundStyle(.secondary).frame(maxWidth: .infinity, alignment: .leading).padding(.top, rowRoom * 2).listRowSeparator(.hidden)
    }

    /// The ones that hardly count are behind one row.
    @ViewBuilder private func rows(_ models: [Of<Overview.Model>], _ key: String, _ figure: Figure, _ units: Units) -> some View {
        let small = Set(models.filter { $0.sum.cost < 0.01 * data.totals.cost && $0.sum.tokens < 0.01 * data.totals.tokens && !$0.wantsPrice }.map(\.id))
        let folds = models.count > 3 && small.count > 1, all = (only ?? data.by_model).map(\.sum)
        ForEach(folds && !open.contains(key) ? models.filter { !small.contains($0.id) } : models, id: \.id) { model in
            NavigationLink(value: Place.model(model.id, scope)) {
                Rank(amount: figure.show(model.sum), units: units, part: figure.part(model.sum, of: all), tint: desk.tint(model.provider), mark: figure.mark(model.sum)) { Text(model.label) }
            }
            .listRowSeparator(.hidden)
        }
        if folds {
            Button(open.contains(key) ? say("less") : say("models.more", ["n": numbers.whole(Double(small.count))])) { withAnimation(Motion.quick) { _ = open.remove(key) ?? open.insert(key).memberAfterInsert } }
                .font(.subheadline).buttonStyle(.borderless).listRowSeparator(.hidden)
        }
    }
}

/// The figure that is picked of all of them together, and how it went.
struct Trend: View {
    var data: Overview, measure: Measure
    @Environment(Desk.self) private var desk

    var body: some View {
        let figure = measure.picked(desk.shown), plot = Plot(data, figure, of: data.by_model)
        if !plot.isEmpty {
            Section {
                VStack(alignment: .leading, spacing: 12) {
                    HStack(alignment: .firstTextBaseline) { Text(say("part.chart")).font(.headline).accessibilityAddTraits(.isHeader); Spacer(); Num(amount: figure.show(data.totals), style: .body, weight: .semibold).accessibilityLabel(figure.said(data.totals)) }
                    PlotView(plot: plot, legend: !desk.shown.grouped)
                }
                .padding(.vertical, 4)
            }
        }
    }
}

/// What a page about one thing is about: a large number, and how it came to be. chart: not for what has no hours.
struct Hero: View {
    var data: Overview, measure: Measure, sum: Sum
    var only: [Of<Overview.Model>]?
    var chart = true, legend = false
    @Environment(Desk.self) private var desk

    var body: some View {
        let figure = measure.picked(desk.shown), plot = Plot(data, figure, of: only ?? data.by_model)
        Section {
            VStack(alignment: .leading, spacing: 14) {
                Num(amount: figure.show(sum), style: .largeTitle, weight: .bold, rolls: true).foregroundStyle(figure == .speed && sum.waits ? .secondary : .primary)
                    .accessibilityLabel(figure.name + " " + (figure.show(sum)?.whole ?? "–"))
                if [.speed, .first].contains(figure), sum.times[3] == 0 { Text(say(sum.waits ? "times.whole" : "times.none")).font(.footnote).foregroundStyle(.secondary) }
                if chart, !plot.isEmpty { PlotView(plot: plot, legend: legend) }
            }
            .padding(.vertical, 4)
        }
    }
}

/// All that the large number does not say already.
struct Rest: View {
    var measure: Measure, sum: Sum
    var isGuess = false // the price behind the amount
    @Environment(Desk.self) private var desk

    var body: some View {
        let picked = measure.picked(desk.shown)
        ForEach(Figure.others(measure.key, but: picked)) { figure in
            if figure.mark(sum) == .waits, picked != .first { // or else the large number says it
                VStack(alignment: .leading, spacing: 2) { Fact("fig." + figure.rawValue, figure.show(sum)?.whole); Text(figure.mark(sum).words).font(.footnote).foregroundStyle(.secondary) }.accessibilityElement(children: .combine)
            } else if figure.of(sum) != nil || figure == .cost { Fact("fig." + figure.rawValue, figure.show(sum).map { figure == .cost && isGuess ? "\($0.whole) · \(say("estimated"))" : $0.whole }) }
        }
    }
}

/// What the tokens were, each as a share of all of them.
struct Parts: View {
    var sum: Sum

    var body: some View {
        let kinds = [Figure.read, .write, .fresh, .output].filter { ($0.of(sum) ?? 0) > 0 }, all = kinds.reduce(0) { $0 + ($1.of(sum) ?? 0) }, units = Units(kinds.map { $0.show(sum) })
        Board { ForEach(kinds) { figure in Rank(amount: figure.show(sum), units: units, part: (figure.of(sum) ?? 0) / all, tint: Tint.quiet) { Text(figure.name) }.font(.subheadline) } }
    }
}
