import SwiftUI

/// Where a row leads to.
enum Place: Hashable {
    case page(Page), company(String, Scope), model(String, Scope), tool(String), project(String, String), session(String, String), call(Calls.Call, Scope), name(String, Scope), names(Scope), calls(Scope)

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

    @ViewBuilder var view: some View {
        switch self {
        case .page(let page): page.view
        case .company(let id, let scope): CompanyPage(id: id, scope: scope)
        case .model(let id, let scope): ModelPage(id: id, scope: scope)
        case .tool(let id): ToolPage(id: id)
        case .project(let id, let name): ProjectPage(id: id, name: name)
        case .session(let source, let id): SessionPage(source: source, id: id)
        case .call(let call, let scope): CallPage(call: call, scope: scope)
        case .name(let id, let scope): NamePage(id: id, scope: scope)
        case .names(let scope): NamesPage(scope: scope)
        case .calls(let scope): CallsPage(scope: scope)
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
            HStack(spacing: 4) { Text(name).lineLimit(1).font(.round(.body, .medium)); Image(systemName: "chevron.down").imageScale(.small).foregroundStyle(.secondary) }
            #endif
        }
        .tint(.primary).fixedSize().accessibilityLabel(say("range")).accessibilityValue(name)
        .popover(isPresented: $picksDays) { DaysView().dynamicTypeSize(type) }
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

private struct ToSettings: EnvironmentKey { static let defaultValue: (() -> Void)? = nil }

extension EnvironmentValues {
    /// Opens the settings, for a page that cannot reach its server.
    var toSettings: (() -> Void)? { get { self[ToSettings.self] } set { self[ToSettings.self] = newValue } }
}

/// A page over one answer of the server. It is asked for again every minute, and when it is pulled down.
struct Screen<Answer: Decodable & Sendable, Rows: View>: View {
    var query: Query
    var title: String
    var isFirst = false
    var hasTime = true
    @ViewBuilder var rows: (Answer) -> Rows
    @Environment(Desk.self) private var desk
    @Environment(\.isOnShow) private var isOnShow
    @Environment(\.toSettings) private var toSettings
    @State private var last: (query: Query, answer: Answer)?
    @State private var isRoomy = true

    private struct Turn: Hashable { var query: Query, turn: Int, isShown: Bool }

    var body: some View {
        let exact: Answer? = desk.kept(query), failure = desk.failure(query)
        let answer = exact ?? (failure == nil ? last?.answer : nil) // the numbers of another question would not say that this one failed
        let isOld = exact == nil && last.map { $0.query.isMore(of: query) } == false // more rows of the same are no other numbers
        Form {
            if let answer {
                if let failure {
                    LabeledContent { Button(say("retry")) { desk.retry(query) } } label: { Text(failure).font(.subheadline) }
                }
                rows(answer)
            }
        }
        .modifier(Cards())
        .environment(\.isRoomy, isRoomy)
        .onGeometryChange(for: Bool.self) { $0.size.width >= 730 } action: { isRoomy = $0 }
        .opacity(isOld ? 0.5 : 1)
        .animation(Motion.fade.delay(isOld ? 0.2 : 0), value: isOld) // most answers are there before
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
        .toolbar { bar }
        #endif
        .refreshable { await desk.load(query, as: Answer.self) }
        .task(id: Turn(query: query, turn: desk.turn, isShown: isOnShow)) {
            guard isOnShow else { return }
            while !Task.isCancelled {
                await desk.need(query, as: Answer.self)
                guard !Task.isCancelled else { return }
                last = desk.kept(query).map { (query, $0) }
                try? await Task.sleep(for: .seconds(desk.failure(query) == nil ? 60 : 15))
            }
        }
        .navigationTitle(title).smallTitle()
        .preference(key: Title.self, value: title)
    }

    #if os(iOS)
    /// On a Mac it is in the shells, which have a bar of their own.
    @ToolbarContentBuilder private var bar: some ToolbarContent {
        if isFirst {
            ToolbarItem(placement: .topBarLeading) { TimeMenu() }
            if desk.machine != nil { ToolbarItem(placement: .topBarLeading) { MachineChip() } }
            ToolbarItem(placement: .topBarTrailing) { if let toSettings { MoreMenu(settings: toSettings) } }
        } else {
            if let machine = desk.machine {
                ToolbarItem(placement: .principal) {
                    VStack(spacing: 0) { Text(title).font(.headline); Text(machine).font(.caption).foregroundStyle(.secondary) }.lineLimit(1).accessibilityElement(children: .combine)
                }
            }
            if hasTime { ToolbarItem(placement: .topBarTrailing) { TimeMenu() } }
        }
    }
    #endif
}

/// For the panel, which has no bar of the system that would show it.
struct Title: PreferenceKey {
    static let defaultValue = ""
    static func reduce(value: inout String, nextValue: () -> String) { let next = nextValue(); if !next.isEmpty { value = next } }
}

/// The system's cards over our colours, no wider than a line can be read. On a Mac the system sees to that itself.
struct Cards: ViewModifier {
    @Environment(\.isInPanel) private var isInPanel
    @State private var side: CGFloat? // nothing: what the system leaves

    func body(content: Content) -> some View {
        content.formStyle(.grouped).scrollContentBackground(.hidden)
            #if os(iOS)
            .contentMargins(.horizontal, side, for: .scrollContent)
            .onGeometryChange(for: CGFloat?.self) { $0.size.width > 760 ? (($0.size.width - 720) / 2).rounded() : nil } action: { side = $0 }
            .listSectionSpacing(12)
            .contentMargins(.top, 4, for: .scrollContent)
            .modifier(Edge())
            #else
            .contentMargins(.top, isInPanel ? -12 : 0, for: .scrollContent)
            #endif
            .background { if !isInPanel { Aurora() } }
    }
}

/// The colours behind every page: they stay put while it scrolls.
struct Aurora: View {
    var body: some View {
        ZStack {
            LinearGradient(colors: [Color(light: 0xD6BDFA, dark: 0x290F61), Color(light: 0xFAB8E0, dark: 0x470D33), Color(light: 0xFFC794, dark: 0x451705)], startPoint: .leading, endPoint: .trailing)
            let foot = Color(light: 0xF5F3FA, dark: 0x05020C)
            LinearGradient(stops: [.init(color: foot.opacity(0), location: 0), .init(color: foot, location: 0.7)], startPoint: .top, endPoint: .bottom)
        }
        .ignoresSafeArea()
    }
}
