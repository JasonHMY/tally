import SwiftUI

extension Snapshot.Plan: Identifiable {}

extension Overview {
    /// The plans as of now.
    func plans(_ now: Double) -> [Snapshot.Plan] { Snapshot(generated_at: generated_at, midnight: 0, limits: limits, days: []).plans(at: now) }
}

struct LimitsPage: View {
    @Environment(Desk.self) private var desk

    var body: some View {
        Screen(query: desk.overview(), title: Page.limits.name, hasTime: false) { (data: Overview) in
            LimitsSection(data: data, isAlone: true)
            if data.plans(Date.now.timeIntervalSince1970 * 1000).isEmpty { ContentUnavailableView { Text(t("No limits known yet")).font(.headline) }.listRowBackground(Color.clear) }
        }
    }
}

/// The one plan that matters most, in a few words: the first that is used up before it starts again, or else the one with the least left.
struct FirstLimit: View {
    var plan: Snapshot.Plan, now: Double
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        let w = plan.first, out = w.out(read: plan.at, now: now), ends = out > 0 && out < .infinity
        let text = ends ? t("%@ runs out in %@", plan.name, numbers.length(max(60_000, out - now))?.whole ?? "") : t("%@: %@ left", plan.name, numbers.share(w.left / 100).whole)
        Text(text).font(.round(.body, .regular)).foregroundStyle(ends ? Tint.warn : w.left <= 0 ? Tint.danger : .secondary).multilineTextAlignment(type.isAccessibilitySize ? .leading : .trailing)
    }
}

/// What is left of each plan, by the window that stops the work first.
struct LimitsSection: View {
    var data: Overview
    var isAlone = false // on a page that has its name already
    @Environment(Desk.self) private var desk
    @Environment(\.isStacked) private var isStacked
    @ScaledMetric(relativeTo: .subheadline) private var names = 100
    @ScaledMetric(relativeTo: .subheadline) private var shares = 46
    @ScaledMetric(relativeTo: .subheadline) private var times = 66

    var body: some View {
        let now = Date.now.timeIntervalSince1970 * 1000
        let plans = data.plans(now)
        if !plans.isEmpty {
            Section {
                if !isAlone || !isStacked {
                    HStack(spacing: 8) {
                        if !isAlone { Text(say("limits")).font(.headline).accessibilityAddTraits(.isHeader) }
                        Spacer()
                        if !isStacked { Group { column("limit.left", shares) { head("limit.left") }; column("limit.resets", times) { head("limit.resets") } }.foregroundStyle(.secondary) }
                    }
                    .listRowSeparator(.hidden, edges: .bottom)
                }
                ForEach(plans) { plan in Opens { row(plan, now) } leaf: { LimitView(plan: plan) } }
            }
        }
    }

    private func head(_ word: String) -> some View { Text(say(word)).font(.footnote).lineLimit(1) }

    /// Never narrower than its name, which is long in some languages.
    private func column(_ word: String, _ width: CGFloat, @ViewBuilder _ value: () -> some View) -> some View {
        ZStack(alignment: .trailing) { head(word).hidden(); value() }.frame(minWidth: width, alignment: .trailing)
    }

    private func row(_ plan: Snapshot.Plan, _ now: Double) -> some View {
        let w = plan.first, out = w.out(read: plan.at, now: now)
        let ends = out > 0 && out < .infinity
        let note = ends ? say("limit.out", ["in": numbers.length(max(60_000, out - now))?.whole ?? ""]) : plan.isOld ? say("limit.old", ["ago": numbers.since(plan.read(w))]) : ""
        let gauge = Gauge(value: w.left, in: 0...100) { EmptyView() }.gaugeStyle(.left).tint(desk.tint(plan.provider)).accessibilityHidden(true)
        let share = numbers.share(w.left / 100), time = w.resets.flatMap { numbers.length(max(60_000, $0 - now)) }
        let left = Num(amount: share).foregroundStyle(w.left <= 0 ? Tint.danger : .primary).accessibilityLabel(say("limit.left") + " " + share.whole)
        let resets = Num(amount: time, weight: .regular).foregroundStyle(.secondary).accessibilityLabel(time.map { say("limit.resets") + " " + $0.whole } ?? "")
        return VStack(alignment: .leading, spacing: 3) {
            if isStacked {
                Text(plan.name).font(.subheadline)
                gauge
                HStack { left; Spacer(); resets }
            } else {
                HStack(spacing: 8) {
                    Text(plan.name).font(.subheadline).lineLimit(1).minimumScaleFactor(0.7).frame(width: names, alignment: .leading)
                    gauge
                    column("limit.left", shares) { left }
                    column("limit.resets", times) { resets }
                }
            }
            if !(w.scope + note).isEmpty {
                (Text(w.scope + (w.scope.isEmpty || note.isEmpty ? "" : "   ")) + Text(note).foregroundStyle(ends ? AnyShapeStyle(Tint.warn) : AnyShapeStyle(.secondary))).font(.round(.footnote, .regular)).foregroundStyle(.secondary)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// Everything known about one plan.
struct LimitView: View {
    var plan: Snapshot.Plan

    var body: some View {
        let first = plan.first
        Leaf(title: plan.whole, height: 400) {
            ForEach(plan.windows.filter { $0 == first } + plan.windows.filter { $0 != first }, id: \.self) { w in
                Section {
                    Fact("limit.left", numbers.share(w.left / 100).whole)
                    if let resets = w.resets {
                        let length = w.minutes * 60_000, out = w.out(read: plan.at, now: plan.now ?? plan.at)
                        Fact("limit.even", numbers.share(1 - min(length, max(0, plan.read(w) - resets + length)) / length).whole)
                        if out > 0, out < .infinity { Fact("limit.outAt", numbers.clock(out)) }
                        Fact("limit.at", numbers.clock(resets))
                    } else { Fact("limit.at", words: say("limit.idle")) }
                    if plan.isOld(w), plan.read(w) < plan.at { Fact("limit.seen", numbers.clock(plan.read(w))) }
                } header: { Text([w.scope, numbers.length(w.minutes * 60_000)?.whole ?? ""].filter { !$0.isEmpty }.joined(separator: " · ")).fontDesign(.rounded) }
            }
            Section { Fact("limit.seen", numbers.clock(plan.at)) }
        }
    }
}
