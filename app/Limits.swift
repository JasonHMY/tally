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
            let now = Date.now.timeIntervalSince1970 * 1000, plans = data.plans(now)
            ForEach(plans) { WindowsSection(plan: $0, now: now) }
            if plans.isEmpty { ContentUnavailableView { Text(t("No limits known yet")).font(.headline) }.listRowBackground(Color.clear) }
        }
    }
}

/// Every window of one plan: the page has room for all of them.
private struct WindowsSection: View {
    var plan: Snapshot.Plan, now: Double
    @Environment(Desk.self) private var desk
    @Environment(\.isStacked) private var isStacked

    var body: some View {
        let units = Units(plan.windows.map { numbers.share($0.left / 100) })
        let line = isStacked ? AnyLayout(VStackLayout(alignment: .leading)) : AnyLayout(HStackLayout(alignment: .firstTextBaseline, spacing: 12))
        Section { Board {
            HStack(alignment: .firstTextBaseline) {
                HStack(spacing: 7) { Dot(company: plan.provider); Text(plan.whole) }.frame(maxWidth: .infinity, alignment: .leading)
                Text(say("limit.left"))
            }
            .font(.footnote).foregroundStyle(.secondary).listRowSeparator(.hidden)
            ForEach(plan.windows, id: \.self) { w in
                let out = w.out(read: plan.at, now: now), ends = out > 0 && out < .infinity
                let resets = w.resets.flatMap { numbers.length(max(60_000, $0 - now)) }.map { say("limit.resets") + " " + $0.whole } ?? say("limit.idle")
                let note = ends ? say("limit.out", ["in": numbers.length(max(60_000, out - now))?.whole ?? ""]) : plan.isOld(w) ? say("limit.old", ["ago": numbers.since(plan.read(w))]) : ""
                Opens {
                    VStack(alignment: .leading, spacing: 6 - rowRoom) {
                        Rank(amount: numbers.share(w.left / 100), units: units, part: w.left / 100, tint: desk.tint(plan.provider), mark: w.left <= 0 ? .warns : .plain) { Text(Self.name(w)) }
                        line { Text(resets).frame(maxWidth: .infinity, alignment: .leading); said(note, ends) }
                        .font(.round(.footnote, .regular)).foregroundStyle(.secondary)
                    }
                    .padding(.bottom, rowRoom).accessibilityElement(children: .combine)
                } leaf: { LimitView(plan: plan) }
                .listRowSeparator(.hidden)
            }
        } }
    }

    @ViewBuilder private func said(_ note: String, _ ends: Bool) -> some View { if !note.isEmpty { Text(note).foregroundStyle(ends ? AnyShapeStyle(Tint.warn) : AnyShapeStyle(.secondary)) } }
    static func name(_ w: Snapshot.Window) -> String { [numbers.length(w.minutes * 60_000)?.whole ?? "", w.scope].filter { !$0.isEmpty }.joined(separator: " · ") }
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
                HStack(spacing: 8) {
                    Text(say("limits")).font(.headline).accessibilityAddTraits(.isHeader)
                    Spacer()
                    if !isStacked { Group { column("limit.left", shares) { head("limit.left") }; column("limit.resets", times) { head("limit.resets") } }.foregroundStyle(.secondary) }
                }
                .listRowSeparator(.hidden, edges: .bottom)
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
                } header: { Text(WindowsSection.name(w)).fontDesign(.rounded) }
            }
            Section { Fact("limit.seen", numbers.clock(plan.at)) }
        }
    }
}
