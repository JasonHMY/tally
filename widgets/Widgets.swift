import AppIntents
import SwiftUI
import WidgetKit

@main struct TallyWidgets: WidgetBundle {
    var body: some Widget {
        LimitWidget()
        UsageWidget()
    }
}

// MARK: what can be chosen

enum LimitStyle: String, AppEnum {
    case bars, rings, level, strokes, number
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "Style"
    static let caseDisplayRepresentations: [LimitStyle: DisplayRepresentation] = [
        .bars: "Bars", .rings: "Rings", .level: "Level", .strokes: "Strokes", .number: "Numbers"]
}

enum UsageStyle: String, AppEnum {
    case bars, curve, calendar, shares, number
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "Style"
    static let caseDisplayRepresentations: [UsageStyle: DisplayRepresentation] = [
        .bars: "Columns", .curve: "Running total", .calendar: "Calendar", .shares: "Shares", .number: "Numbers"]
}

enum Measure: String, AppEnum {
    case cost, tokens
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "Figure"
    static let caseDisplayRepresentations: [Measure: DisplayRepresentation] = [.cost: "Cost", .tokens: "Tokens"]
}

enum Period: String, AppEnum {
    case today, week, month, thisMonth
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "Time"
    static let caseDisplayRepresentations: [Period: DisplayRepresentation] = [
        .today: "Today", .week: "7 days", .month: "30 days", .thisMonth: "This month"]
}

enum Ground: String, AppEnum {
    case automatic, light, dark
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "Background"
    static let caseDisplayRepresentations: [Ground: DisplayRepresentation] = [.automatic: "Automatic", .light: "Light", .dark: "Dark"]
}

/// Every plan, the one that runs out first, or one of those there are.
struct Choice: AppEntity {
    var id: String
    var name: String?

    static let all = Choice(id: "all")
    static let first = Choice(id: "first")
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "Plan"
    static let defaultQuery = Choices()
    var displayRepresentation: DisplayRepresentation {
        switch id {
        case "all": DisplayRepresentation(title: "All plans")
        case "first": DisplayRepresentation(title: "The first to run out")
        default: DisplayRepresentation(title: "\(name ?? Snapshot.called(id))")
        }
    }
}

struct Choices: EntityQuery {
    private var known: [Snapshot.Plan] { Store.read()?.plans(at: 0) ?? [] }
    func entities(for ids: [String]) async throws -> [Choice] {
        // One that is not heard of just now is still the one that was chosen.
        let known = known
        return ids.map { Choice(id: $0, name: Snapshot.chosen($0, of: known)?.whole) }
    }
    func suggestedEntities() async throws -> [Choice] { [.all, .first] + known.compactMap { plan in plan.pin.map { Choice(id: $0, name: plan.whole) } } } // not one that could not be found again
    func defaultResult() async -> Choice? { .all }
}

struct LimitOptions: WidgetConfigurationIntent {
    static let title: LocalizedStringResource = "Limits"
    @Parameter(title: "Plan") var plan: Choice?
    @Parameter(title: "Style", default: .bars) var style: LimitStyle
    @Parameter(title: "Show when it resets", default: true) var resets: Bool
    @Parameter(title: "Background", default: .automatic) var ground: Ground
}

struct UsageOptions: WidgetConfigurationIntent {
    static let title: LocalizedStringResource = "Usage"
    @Parameter(title: "Style", default: .bars) var style: UsageStyle
    @Parameter(title: "Figure", default: .cost) var measure: Measure
    @Parameter(title: "Time", default: .today) var period: Period
    @Parameter(title: "Background", default: .automatic) var ground: Ground
}

// MARK: when

struct Entry<Options: WidgetConfigurationIntent>: TimelineEntry {
    var date: Date
    var snapshot: Snapshot?
    var options: Options
    var now: Double { date.timeIntervalSince1970 * 1000 }
    var isOld: Bool { snapshot.map { $0.generated_at < now - 86_400_000 } ?? false }
}

struct Provider<Options: WidgetConfigurationIntent>: AppIntentTimelineProvider {
    func placeholder(in context: Context) -> Entry<Options> { Entry(date: .now, snapshot: .example, options: Options()) }

    func snapshot(for options: Options, in context: Context) async -> Entry<Options> {
        Entry(date: .now, snapshot: context.isPreview ? Store.read() ?? .example : await Store.newest(), options: options)
    }

    /// Asked for again after 20 minutes, or when the system allows it. Until then it goes on by itself.
    func timeline(for options: Options, in context: Context) async -> Timeline<Entry<Options>> {
        let snapshot = await Store.newest(), now = Date.now
        let moments = snapshot?.moments(from: now.timeIntervalSince1970 * 1000, of: Options.self == LimitOptions.self) ?? [now.timeIntervalSince1970 * 1000]
        return Timeline(entries: moments.map { Entry(date: Date(timeIntervalSince1970: $0 / 1000), snapshot: snapshot, options: options) }, policy: .after(now + 1200))
    }
}

// MARK: the two

struct LimitWidget: Widget {
    #if os(iOS)
    private let families: [WidgetFamily] = [.systemSmall, .systemMedium, .systemLarge, .accessoryCircular, .accessoryRectangular, .accessoryInline]
    #else
    private let families: [WidgetFamily] = [.systemSmall, .systemMedium, .systemLarge]
    #endif

    var body: some WidgetConfiguration {
        AppIntentConfiguration(kind: "limits", intent: LimitOptions.self, provider: Provider()) { LimitFace(entry: $0).widgetURL(URL(string: "tally://limits")) }
            .configurationDisplayName("Limits")
            .description("What is left of each plan, and when it resets.")
            .supportedFamilies(families)
            .contentMarginsDisabled()
    }
}

struct UsageWidget: Widget {
    var body: some WidgetConfiguration {
        AppIntentConfiguration(kind: "usage", intent: UsageOptions.self, provider: Provider()) { UsageFace(entry: $0).widgetURL(URL(string: "tally://overview")) }
            .configurationDisplayName("Usage")
            .description("What your coding tools have used.")
            .supportedFamilies([.systemSmall, .systemMedium])
            .contentMarginsDisabled()
    }
}

struct LimitFace: View {
    var entry: Entry<LimitOptions>
    @Environment(\.widgetFamily) private var family

    var body: some View {
        let all = entry.snapshot?.plans(at: entry.now) ?? []
        let chosen = switch entry.options.plan?.id ?? "all" {
        case "all": all
        case "first": all.min(by: Snapshot.Plan.sooner).map { [$0] } ?? []
        case let id: Snapshot.chosen(id, of: all).map { [$0] } ?? []
        }
        let isOne = !["all", "first"].contains(entry.options.plan?.id ?? "all")
        let (style, resets) = (entry.options.style, entry.options.resets)
        let one = chosen.count == 1 ? chosen[0] : nil
        Group {
            if entry.isOld {
                Note(text: "Open Tally for newer numbers")
            } else if chosen.isEmpty {
                Note(text: entry.snapshot == nil ? "Open Tally to begin" : isOne ? "This plan cannot be read right now" : "No limits known yet")
            } else {
                switch family {
                case .systemSmall:
                    if let one { OneLimit(plan: one, style: style, now: entry.now, resets: resets) } else { AllLimits(plans: chosen, style: style, now: entry.now) }
                case .systemMedium:
                    AllLimits(plans: chosen, style: style, now: entry.now, wide: true, resets: resets)
                case .systemLarge:
                    VStack(spacing: 0) {
                        AllLimits(plans: chosen, style: style, now: entry.now, wide: true, resets: resets)
                        Rectangle().fill(Tint.track).frame(height: 1).padding(.horizontal, 16)
                        Usage(days: entry.snapshot!.days, isOver: entry.now >= entry.snapshot!.midnight, style: .bars, wide: true, tall: style == .bars && one != nil)
                    }
                #if os(iOS)
                case .accessoryCircular: LockGauge(plan: one ?? chosen.min(by: Snapshot.Plan.sooner)!)
                case .accessoryInline:
                    let plan = one ?? chosen.min(by: Snapshot.Plan.sooner)!
                    Text(t("%@: %@", plan.name, numbers.percent(plan.first.shown)))
                case .accessoryRectangular: LockBars(plans: chosen)
                #endif
                default: EmptyView()
                }
            }
        }
        .ground(entry.options.ground, !entry.isOld && one != nil && style == .number && family == .systemSmall ? Tint.of(one!.provider) : Tint.surface)
    }
}

struct UsageFace: View {
    var entry: Entry<UsageOptions>
    @Environment(\.widgetFamily) private var family

    var body: some View {
        Group {
            if entry.isOld {
                Note(text: "Open Tally for newer numbers")
            } else if let snapshot = entry.snapshot, !snapshot.days.isEmpty {
                Usage(days: snapshot.days, isOver: entry.now >= snapshot.midnight, style: entry.options.style, measure: entry.options.measure, period: entry.options.period, wide: family == .systemMedium)
            } else {
                Note(text: "Open Tally to begin")
            }
        }
        .ground(entry.options.ground, Tint.surface)
    }
}

/// Said when there is nothing to show.
struct Note: View {
    var text: String
    @Environment(\.widgetFamily) private var family
    var body: some View {
        #if os(iOS)
        if family == .accessoryCircular { LockGauge().accessibilityLabel(t(text)) } else { words }
        #else
        words
        #endif
    }
    private var words: some View { Text(t(text)).font(.system(size: 13)).foregroundStyle(Tint.quiet).multilineTextAlignment(.center).padding(12) }
}

private extension View {
    @ViewBuilder func ground(_ ground: Ground, _ colour: Color) -> some View {
        switch ground {
        case .automatic: containerBackground(colour, for: .widget)
        case .light: environment(\.colorScheme, .light).containerBackground(for: .widget) { colour.environment(\.colorScheme, .light) }
        case .dark: environment(\.colorScheme, .dark).containerBackground(for: .widget) { colour.environment(\.colorScheme, .dark) }
        }
    }
}
