import SwiftUI

extension Font {
    /// Every number is round, and as large as the reader wants it.
    static func round(_ style: TextStyle, _ weight: Weight = .medium) -> Font { .system(style, design: .rounded, weight: weight).monospacedDigit() }
}

/// 67.8 and a smaller 亿.
struct Num: View {
    var amount: Amount?
    var style = Font.TextStyle.subheadline
    var weight = Font.Weight.medium
    var shrinks = true // where there is little room. Takes long in a long list
    var rolls = false // the few that a page is about. All the others are just there: digits that roll in every row would hold up the bars

    var body: some View {
        if let amount {
            (Text(amount.text).font(.round(style, weight)) + Text(amount.gap + amount.unit).font(style == .largeTitle ? .title3 : style == .title3 ? .caption : style == .body ? .footnote : .caption2).foregroundStyle(Tint.quiet))
                .lineLimit(1).minimumScaleFactor(shrinks ? 0.7 : 1).accessibilityLabel(amount.whole)
                .contentTransition(!rolls ? .identity : Motion.isReduced ? .opacity : .numericText(value: amount.size))
                .transaction(value: amount) { if rolls, Motion.isReduced { $0.animation = Motion.fade } }
        } else { Text(verbatim: "–").foregroundStyle(.tertiary) }
    }
}

/// As large as it wants to be, or else all of it smaller by the same measure: texts by themselves would each find a size of their own.
private struct Together: ViewModifier {
    @State private var own = 0.0
    @State private var room = 0.0

    func body(content: Content) -> some View {
        content.fixedSize().onGeometryChange(for: Double.self) { $0.size.width } action: { own = $0 }
            .scaleEffect(own > room && room > 0 ? room / own : 1, anchor: .bottomLeading)
            .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading).onGeometryChange(for: Double.self) { $0.size.width } action: { room = $0 }
    }
}

extension View {
    @ViewBuilder func shrinksTogether(_ does: Bool) -> some View { if does { modifier(Together()) } else { self } }
}

/// The colour of a company.
struct Dot: View {
    var company: String
    @Environment(Desk.self) private var desk
    @ScaledMetric(relativeTo: .footnote) private var size = 9
    var body: some View { Circle().fill(desk.tint(company)).frame(width: size, height: size).accessibilityHidden(true) }
}

/// The name of a table and of its columns, in the table itself.
struct Head<Columns: View>: View {
    var title: String
    @ViewBuilder var columns: Columns
    var body: some View {
        HStack(alignment: .firstTextBaseline) {
            Text(title).font(.headline).accessibilityAddTraits(.isHeader)
            Spacer(minLength: 8)
            columns.font(.footnote).foregroundStyle(.secondary)
        }
        .listRowSeparator(.hidden, edges: .bottom)
    }
}

/// A row with a title, what belongs to it, and one number at its end.
struct Line: View {
    var title: String
    var facts: [String] = []
    var tag = ""
    var dot = ""
    var amount: Amount?
    var under = ""
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        let isStacked = type.isAccessibilitySize
        let row = isStacked ? AnyLayout(VStackLayout(alignment: .leading, spacing: 4)) : AnyLayout(HStackLayout(alignment: .firstTextBaseline, spacing: 10))
        row {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                if !dot.isEmpty { Dot(company: dot) }
                VStack(alignment: .leading, spacing: 2) {
                    (Text(title) + Text(tag.isEmpty ? "" : "  " + tag).font(.footnote).foregroundStyle(Tint.word)).font(.subheadline).lineLimit(2)
                    let facts = facts.filter { !$0.isEmpty }
                    if !facts.isEmpty { Text(facts.joined(separator: "   ")).font(.footnote).foregroundStyle(.secondary).lineLimit(isStacked ? 2 : 1) }
                }
            }
            if !isStacked { Spacer(minLength: 0) }
            VStack(alignment: isStacked ? .leading : .trailing, spacing: 2) {
                Num(amount: amount)
                if !under.isEmpty { Text(under).font(.round(.footnote, .regular)).foregroundStyle(.secondary).lineLimit(1) }
            }
            .layoutPriority(1)
        }
        .accessibilityElement(children: .combine)
    }
}

/// A row that opens a leaf.
struct Opens<Row: View, Paper: View>: View {
    @ViewBuilder var row: Row
    @ViewBuilder var leaf: Paper
    @State private var isOpen = false
    var body: some View {
        Button { isOpen = true } label: { row.contentShape(.rect) }.wholeRow().popover(isPresented: $isOpen) { leaf }
            .onOpenURL { _ in isOpen = false } // a widget leads to a page, which it would cover
    }
}

/// A fact with its name, when there is one.
struct Fact: View {
    var name: String, value: String?, isNumber: Bool
    init(_ name: String, _ value: String?) { (self.name, self.value, isNumber) = (name, value, true) }
    init(_ name: String, words value: String?) { (self.name, self.value, isNumber) = (name, value, false) }
    var body: some View {
        if let value, !value.isEmpty {
            LabeledContent(say(name)) { Text(value).font(isNumber ? .round(.subheadline) : .subheadline).foregroundStyle(.primary).multilineTextAlignment(.trailing).textSelection(.enabled) }.font(.subheadline)
        }
    }
}

/// What the "+" behind an amount says, as on the page in the browser. `pick`: where the models without a price are listed.
struct PlusNote: View {
    var sum: Sum
    var pick: Place?
    var body: some View {
        if sum.isShort {
            Text(say("unpriced.note")).font(.footnote).foregroundStyle(.secondary).listRowSeparator(.hidden)
            if let pick { NavigationLink(say("unpriced.which"), value: pick).font(.footnote) }
        }
    }
}

struct Empty: View {
    var searching = false
    @Environment(Desk.self) private var desk
    var body: some View {
        ContentUnavailableView { Text(say(searching ? "empty.search" : "empty")).font(.headline) } actions: {
            if !searching, desk.span != .all, desk.span != .month { Button(say("empty.30d")) { desk.span = .month }.buttonStyle(.bordered) }
        }
        .listRowBackground(Color.clear)
    }
}

/// Its own name is in Chinese or in English.
func name(_ machine: Overview.Machine) -> String {
    if machine.state == "account" { // several tools have one
        let tools = listed(machine.agents ?? [])
        return tools.isEmpty ? t("Shared account") : t("%@ account", tools)
    }
    if machine.id.isEmpty { return say("machine.this") }
    return numbers.language.hasPrefix("zh") ? machine.label : machine.label_en ?? machine.label
}

func heard(_ machine: Overview.Machine) -> String {
    guard machine.state != "never", let last = machine.last_sync else { return say("sync.never") }
    let ago = numbers.since(last)
    return machine.state == "stale" ? say("sync.stale", ["ago": ago]) : ago.isEmpty ? say("sync.now") : say("sync.ago", ["ago": ago])
}

extension Desk {
    /// Names of machines, unless one is picked or there is only one.
    func names(_ ids: [String]) -> String {
        device.isEmpty ? listed(ids.compactMap { id in machines.first { $0.id == id }.map { name($0.who) } }) : ""
    }
}
