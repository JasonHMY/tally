import SwiftUI

/// Where a row leads to.
enum Place: Hashable {
    case page(Page), company(String, Scope), model(String, Scope), tool(String), project(String, String), session(String, String, [String: String] = [:]), call(Calls.Call, Scope), name(String, Scope), names(Scope), calls(Scope, String = ""), unpriced(Scope, String)

    /// A widget, or whoever else has the address of a page: tally://limits. The first one has no way before it.
    static func way(to url: URL) -> [Place]? { url.scheme == "tally" ? Page(rawValue: url.host() ?? "").map { way(to: $0) } : nil }
    static func way(to page: Page) -> [Place] { page == .overview ? [] : [.page(page)] }

    /// What is left and what one call was are the same whatever stretch of time is picked.
    var hasTime: Bool {
        switch self {
        case .page(.limits), .call: false
        default: true
        }
    }

    var view: some View { content.environment(\.place, self) }
    @ViewBuilder private var content: some View {
        switch self {
        case .page(let page): page.view
        case .company(let id, let scope): CompanyPage(id: id, scope: scope)
        case .model(let id, let scope): ModelPage(id: id, scope: scope)
        case .tool(let id): ToolPage(id: id)
        case .project(let id, let name): ProjectPage(id: id, name: name)
        case .session(let source, let id, let search): SessionPage(source: source, id: id, search: search)
        case .call(let call, let scope): CallPage(call: call, scope: scope)
        case .name(let id, let scope): NamePage(id: id, scope: scope)
        case .names(let scope): NamesPage(scope: scope)
        case .calls(let scope, let search): CallsPage(scope: scope, search: search)
        case .unpriced(let scope, let company): UnpricedPage(scope: scope, company: company)
        }
    }
}

/// The first page, and those that are one tap behind it.
enum Page: String, CaseIterable, Identifiable {
    case overview, models, sessions, cache, calls, limits, machines, tools, names
    static let menu: [Page] = [.overview, .models, .sessions, .cache, .calls, .limits] // with a key for each on a Mac
    var id: String { rawValue }
    var name: String {
        switch self {
        case .models, .names: say("view.names")
        case .limits, .machines, .tools: say("part." + rawValue)
        default: say("view." + rawValue)
        }
    }

    @ViewBuilder var view: some View {
        switch self {
        case .overview: OverviewPage()
        case .models: ModelsPage()
        case .sessions: SessionsPage()
        case .cache: CachePage()
        case .calls: CallsPage()
        case .limits: LimitsPage()
        case .machines: MachinesPage()
        case .tools: ToolsPage()
        case .names: NamesPage()
        }
    }
}

extension Desk {
    /// The machine that everything is about, if it is one.
    var machine: String? { machines.first { $0.id == device }.map { name($0.who) } }
}

/// Everything that is not about time: which machine, and the settings.
struct MoreMenu: View {
    var open: (() -> Void)? // in a window, from the panel
    var settings: () -> Void
    @Environment(Desk.self) private var desk

    var body: some View {
        if desk.machines.isEmpty, open == nil { Button(action: settings) { icon }.accessibilityLabel(say("settings")) } else {
            Menu { rows } label: { icon }.accessibilityLabel(say("range.more"))
        }
    }

    @ViewBuilder private var rows: some View {
        @Bindable var desk = desk
        if !desk.machines.isEmpty {
            Picker(say("machine"), selection: $desk.device) {
                Text(say("machine.all")).tag("")
                ForEach(desk.machines, id: \.id) { Text(name($0.who) + ($0.silent ? " (\(heard($0.who)))" : "")).tag($0.id) }
            }
            .pickerStyle(.inline)
        }
        if let open { Button(t("Open Tally"), action: open) }
        Button(t("Settings…"), action: settings)
    }

    private var icon: some View { Image("settings").resizable().frame(width: iconSize, height: iconSize) }
}

/// Said only when it is one machine. A tap brings all of them back.
struct MachineChip: View {
    @Environment(Desk.self) private var desk

    var body: some View {
        if let machine = desk.machine {
            Button { withAnimation(Motion.quick) { desk.device = "" } } label: {
                HStack(spacing: 5) { Text(machine).lineLimit(1); Image(systemName: "xmark").imageScale(.small).foregroundStyle(.secondary) }.contentShape(.rect)
            }
            .tint(.primary).accessibilityLabel(say("filter.clear", ["name": machine]))
        }
    }
}

/// The stretch of time that every page is about.
struct TimeMenu: View {
    var isLate = false // the page under it, in this window
    @Environment(Desk.self) private var desk
    @Environment(\.dynamicTypeSize) private var type
    @State private var picksDays = false

    var body: some View {
        let name = desk.span == .custom ? numbers.days(desk.from, desk.to) : desk.span.name
        Menu {
            Picker(say("range"), selection: Binding { desk.span } set: { $0 == .custom ? picksDays = true : (desk.span = $0) }) {
                ForEach(Span.allCases, id: \.self) { Text($0.name).tag($0) }
            }
            .pickerStyle(.inline).labelsHidden()
        } label: {
            #if os(macOS)
            Text(name).font(.round(.body, .medium))
            #else
            HStack(spacing: 4) { Text(name).lineLimit(1).font(.round(.body, .medium)); Image(systemName: "chevron.down").imageScale(.small).foregroundStyle(.secondary).modifier(Waiting(isLate: isLate)) }
            #endif
        }
        .tint(.primary).fixedSize().accessibilityLabel(say("range")).accessibilityValue(name)
        #if os(macOS)
        .menuIndicator(isLate ? .hidden : .automatic).padding(.trailing, isLate ? 14 : 0).overlay(alignment: .trailing) { Color.clear.frame(width: 10, height: 10).modifier(Waiting(isLate: isLate)).offset(x: -6) } // where the arrow was
        #endif
        .popover(isPresented: $picksDays) { DaysView().dynamicTypeSize(type) }
        .onOpenURL { _ in picksDays = false } // a widget leads to a page, which it would cover
    }
}

/// The arrow of the menu turns into this while the answer takes its time.
private struct Waiting: ViewModifier {
    var isLate: Bool
    func body(content: Content) -> some View {
        content.opacity(isLate ? 0 : 1).overlay { if isLate { ProgressView().controlSize(.mini).scaleEffect(0.8).transition(.opacity) } }.animation(Motion.fade, value: isLate)
    }
}

/// From a day to a day.
private struct DaysView: View {
    @Environment(Desk.self) private var desk
    @Environment(\.dismiss) private var dismiss
    @State private var from = Date.now.addingTimeInterval(-6 * 86_400)
    @State private var to = Date.now

    var body: some View {
        Leaf(title: say("range.custom"), height: 150, done: {
            (desk.from, desk.to, desk.span) = (Clock.split(from.timeIntervalSince1970 * 1000).day, Clock.split(to.timeIntervalSince1970 * 1000).day, .custom)
            dismiss()
        }) {
            DatePicker(say("range.from"), selection: $from, in: ...to, displayedComponents: .date)
            DatePicker(say("range.to"), selection: $to, in: from...Date.now, displayedComponents: .date)
        }
        .environment(\.timeZone, Clock.zone)
        .onAppear {
            if desk.span == .custom, let start = Clock.start(desk.from), let end = Clock.start(desk.to) { (from, to) = (start, end) }
        }
    }
}

/// What opens over a page: a sheet on a phone, and a bubble beside what was pressed where there is room.
struct Leaf<Rows: View>: View {
    var title: String
    var height: CGFloat // about what the rows need, until they have been laid out
    var isReady = true
    var done: (() -> Void)?
    @ViewBuilder var rows: Rows
    @State private var found: CGFloat?

    var body: some View {
        let form = Form { rows }.onScrollGeometryChange(for: CGFloat.self) { $0.contentSize.height + $0.contentInsets.top } action: { _, new in found = new }
        #if os(macOS)
        VStack(spacing: 0) {
            Text(title).font(.headline).padding(.top, 16)
            form.formStyle(.grouped).scrollContentBackground(.hidden).frame(height: min(found ?? height, 540))
            if let done { Button(t("Done"), action: done).buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction).disabled(!isReady).padding(.bottom, 16) }
        }
        .frame(width: 340)
        #else
        NavigationStack {
            form
                .navigationTitle(title).navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { CloseButton() }
                    if let done { ToolbarItem(placement: .confirmationAction) { DoneButton(action: done).disabled(!isReady) } }
                }
        }
        .frame(idealWidth: 360, idealHeight: found ?? height + 110)
        .presentationDetents([.height(found ?? height + 110)])
        #endif
    }
}

#if os(iOS)
struct CloseButton: View {
    @Environment(\.dismiss) private var dismiss
    var body: some View {
        if #available(iOS 26, *) { Button(role: .close) { dismiss() } } else { Button(say("close")) { dismiss() } }
    }
}

struct DoneButton: View {
    var action: () -> Void
    var body: some View {
        if #available(iOS 26, *) { Button(role: .confirm, action: action) } else { Button(t("Done"), action: action) }
    }
}
#endif

extension Color {
    /// What is picked in a segmented control of a Mac outside of a window's bar: there the system would take blue.
    static let picked = Color(light: 0xFFFFFF, dark: 0x636366)
}

private struct ShownQuery: EnvironmentKey { static let defaultValue: Query? = nil }
private struct ToSettings: EnvironmentKey { static let defaultValue: (() -> Void)? = nil }
private struct OwnPlace: EnvironmentKey { static let defaultValue: Place? = nil }

extension EnvironmentValues {
    /// The question whose answer a page shows, which can still be the one before.
    var shownQuery: Query? { get { self[ShownQuery.self] } set { self[ShownQuery.self] = newValue } }
    /// The page this is a part of. Nothing on the first one.
    var place: Place? { get { self[OwnPlace.self] } set { self[OwnPlace.self] = newValue } }
    /// Opens the settings, for a page that cannot reach its server.
    var toSettings: (() -> Void)? { get { self[ToSettings.self] } set { self[ToSettings.self] = newValue } }
}

/// A page over one answer of the server. It is asked for again as often as the settings say, and when it is pulled down.
struct Screen<Answer: Decodable & Sendable, Rows: View>: View {
    var query: Query
    var title: String
    var isFirst = false
    var hasTime = true
    var isLong = false // a list of so many rows is there at once: nobody can follow where each of them goes
    var isNamed = false // by somebody, at any length: the system's large title has one line, and cuts off the rest
    var search = "" // with another one the rows begin at the top: the best ones are there
    @ViewBuilder var rows: (Answer) -> Rows
    @Environment(Desk.self) private var desk
    @Environment(\.isOnShow) private var isOnShow
    @Environment(\.toSettings) private var toSettings
    @Environment(\.place) private var place
    @Environment(\.dynamicTypeSize) private var type
    @State private var last: (query: Query, answer: Answer)?
    @State private var isRoomy = true
    @State private var settled: Query? // whose numbers have come to rest
    @State private var late: Query? // what this page, in this window, has waited for long enough that it has to be said

    @State private var top = 0 // counts the other lists that came: a long one is read from its beginning

    private struct Top: Hashable { var search: String, turn: Int }
    private struct Seen: Equatable { var query: Query?, time: Double? }
    private struct Turn: Hashable { var query: Query, turn: Int, isShown: Bool, pause: Int }

    var body: some View {
        let exact: Answer? = desk.kept(query), failure = desk.failure(query)
        let answer = exact ?? (failure == nil ? last?.answer : nil) // the numbers of another question would not say that this one failed
        let shown = exact != nil ? query : last?.query
        let moves = settled != nil && settled != shown // new numbers of the same question are just there, but do not cut off what still moves
        let isLate = exact == nil && late == query // under the name of another stretch of time these numbers would be taken for its own
        Form {
            #if os(iOS)
            if isInRows { Text(title).font(.title.bold()).lineLimit(5).accessibilityAddTraits(.isHeader).listRowInsets(.init(top: 8, leading: 8, bottom: 4, trailing: 8)).listRowBackground(Color.clear) } // the corners of the row would cut into it
            #endif
            if let answer {
                if let failure {
                    LabeledContent { Button(say("retry")) { desk.retry(query) } } label: { Text(failure).font(.subheadline) }
                }
                Group { rows(answer) }.modifier(Card())
            }
        }
        .id(Top(search: search, turn: top))
        .animation(Motion.fade) { $0.opacity(isLate ? 0.5 : 1) } // not what is behind
        .modifier(Cards())
        .environment(\.isRoomy, isRoomy)
        .onGeometryChange(for: Bool.self) { $0.size.width >= 730 } action: { isRoomy = $0 }
        .environment(\.shownQuery, shown)
        .animation(moves && !isLong ? Motion.standard : nil, value: Seen(query: shown, time: shown.flatMap(desk.time)))
        .onChange(of: shown) { if isLong, let old = $0, $1?.isMore(of: old) == false { top += 1 } }
        .task(id: shown) { if (try? await Task.sleep(for: .milliseconds(600))) != nil { settled = shown } }
        .task(id: query) {
            late = nil
            if last?.query.isMore(of: query) == false, exact == nil, (try? await Task.sleep(for: .milliseconds(400))) != nil { late = query }
        }
        .overlay {
            if answer == nil {
                if let failure {
                    ContentUnavailableView { Text(failure).font(.headline).foregroundStyle(Color.primary) } description: { Text(verbatim: desk.page?.host() ?? "") } actions: {
                        Button(say("retry")) { desk.retry(query) }.buttonStyle(.bordered)
                        if let toSettings { Button(t("Settings…"), action: toSettings) }
                    }
                } else { ProgressView().controlSize(.large) }
            }
        }
        #if os(iOS)
        .toolbar { bar(isLate && failure == nil) }
        #endif
        .refreshable { await desk.load(query, as: Answer.self) }
        .task(id: Turn(query: query, turn: desk.turn, isShown: isOnShow, pause: desk.pause)) {
            guard isOnShow else { return }
            if let kept: Answer = desk.kept(query) { last = (query, kept) } // what is seen stays until there is something else
            while !Task.isCancelled {
                await desk.need(query, as: Answer.self)
                guard !Task.isCancelled else { return }
                last = desk.kept(query).map { (query, $0) }
                try? await Task.sleep(for: .seconds(desk.failure(query) == nil ? desk.pause : min(15, desk.pause)))
            }
        }
        .navigationTitle(barTitle).title(isLarge: !isFirst && !isInRows && desk.machine == nil) // with a machine picked, both names stand in the bar
        .preference(key: Title.self, value: title)
        .preference(key: Late.self, value: isLate && failure == nil ? [place] : [])
    }

    /// Whether the title stands in the first row. Also where the letters are very large, and on an iPad, where the large title of the system would not be over the cards.
    private var isInRows: Bool {
        #if os(iOS)
        !isFirst && (isNamed || type.isAccessibilitySize || UIDevice.current.userInterfaceIdiom == .pad)
        #else
        isNamed
        #endif
    }

    private var barTitle: String {
        #if os(iOS)
        isInRows ? "" : title
        #else
        title
        #endif
    }

    #if os(iOS)
    /// On a Mac it is in the shells, which have a bar of their own.
    @ToolbarContentBuilder private func bar(_ isLate: Bool) -> some ToolbarContent {
        if isFirst {
            ToolbarItem(placement: .topBarLeading) { TimeMenu(isLate: isLate) }
            if desk.machine != nil { ToolbarItem(placement: .topBarLeading) { MachineChip() } }
            ToolbarItem(placement: .topBarTrailing) { if let toSettings { MoreMenu(settings: toSettings) } }
        } else {
            if let machine = desk.machine {
                ToolbarItem(placement: .principal) {
                    VStack(spacing: 0) { if !isInRows { Text(title).font(.headline) }; Text(machine).font(.caption).foregroundStyle(.secondary) }.lineLimit(1).accessibilityElement(children: .combine)
                }
            }
            if hasTime { ToolbarItem(placement: .topBarTrailing) { TimeMenu(isLate: isLate) } }
        }
    }
    #endif
}

/// For the panel, which has no bar of the system that would show it.
struct Title: PreferenceKey {
    static let defaultValue = ""
    static func reduce(value: inout String, nextValue: () -> String) { let next = nextValue(); if !next.isEmpty { value = next } }
}

/// The pages that show older numbers while they wait, for a menu that is not in them. One that another page lies on is there too.
struct Late: PreferenceKey {
    static let defaultValue: Set<Place?> = []
    static func reduce(value: inout Set<Place?>, nextValue: () -> Set<Place?>) { value.formUnion(nextValue()) }
}

/// Over glass a card is no more than a little light. On a Mac the system has it so.
struct Card: ViewModifier {
    @Environment(Desk.self) private var desk
    @Environment(\.accessibilityReduceTransparency) private var isSolid
    func body(content: Content) -> some View {
        #if os(iOS)
        if desk.look.ground == .glass, !isSolid { content.listRowBackground(Color(light: 0xFFFFFF, dark: 0xFFFFFF, 0.5, 0.09)) } else { content }
        #else
        content
        #endif
    }
}

/// The system's cards over our colours, no wider than a line can be read. On a Mac the system sees to that itself.
struct Cards: ViewModifier {
    @Environment(\.isInPanel) private var isInPanel
    @State private var side: CGFloat? // nothing: what the system leaves

    func body(content: Content) -> some View {
        content.formStyle(.grouped).scrollContentBackground(.hidden)
            #if os(iOS)
            .foregroundStyle(.primary, Tint.quiet) // the system's own grey is too pale over our colours. On a Mac the lines between the rows would turn black as well
            .contentMargins(.horizontal, side, for: .scrollContent)
            .onGeometryChange(for: CGFloat?.self) { $0.size.width > 760 ? (($0.size.width - 720) / 2).rounded() : nil } action: { side = $0 }
            .listSectionSpacing(12)
            .contentMargins(.top, 4, for: .scrollContent)
            .modifier(Edge())
            #else
            .contentMargins(.top, isInPanel ? -12 : 0, for: .scrollContent)
            #endif
            .background { if !isInPanel { Backdrop() } }
    }
}
