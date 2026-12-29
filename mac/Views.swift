import SwiftUI

/// Whether a window can be seen, for the views in it, and which page it is on.
@Observable final class Sight: NSObject {
    var path = Page(rawValue: UserDefaults.standard.string(forKey: "tab") ?? "").map { Place.way(to: $0) } ?? []
    var late: Set<Place?> = []
    var isLate: Bool { late.contains(path.last) } // only the page that is seen
    #if DEBUG
    private(set) var isOn = ProcessInfo.processInfo.environment["TALLY_AWAY"] != nil
    #else
    private(set) var isOn = false
    #endif

    func watch(_ window: NSWindow?) {
        NotificationCenter.default.addObserver(self, selector: #selector(changed), name: NSWindow.didChangeOcclusionStateNotification, object: window)
    }
    @objc private func changed(_ note: Notification) {
        #if DEBUG // see AppDelegate.show
        guard ProcessInfo.processInfo.environment["TALLY_AWAY"] == nil else { return }
        #endif
        isOn = (note.object as? NSWindow)?.occlusionState.contains(.visible) == true
    }
}

struct WindowView: View {
    var source: Source, sight: Sight
    var settings: () -> Void
    @Environment(Desk.self) private var desk

    var body: some View {
        @Bindable var sight = sight
        Stage(source: source, settings: settings) {
            NavigationStack(path: $sight.path) {
                OverviewPage().toolbar(removing: .title).navigationDestination(for: Place.self) { $0.view.leadsBack() }
            }
            .onPreferenceChange(Late.self) { sight.late = $0 }
            .toolbar {
                if sight.path.last?.hasTime != false { ToolbarItem(placement: .principal) { TimeMenu(isLate: sight.isLate) } }
                if desk.machine != nil { ToolbarItem(placement: .principal) { MachineChip().fixedSize() } }
                ToolbarItem { MoreMenu(settings: settings).menuIndicator(.hidden) }
            }
        }
        .tint(desk.look.theme.accent)
        .environment(\.isOnShow, sight.isOn).environment(\.toSettings, settings)
        .onChange(of: source.origin) { sight.path = sight.path.filter { if case .page = $0 { true } else { false } } } // a model or a session is not another one's
        .onChange(of: sight.path) { Reports.shared.saw(path: sight.path) }
    }
}

/// The same pages under the menu bar. The icon of the app lies over the first corner: `Panel` brings it there.
struct PanelView: View {
    var source: Source, sight: Sight
    var open: () -> Void
    var settings: () -> Void
    @Environment(Desk.self) private var desk
    @State private var title = ""

    var body: some View {
        @Bindable var sight = sight
        Stage(source: source, settings: settings) {
            head.padding(.leading, 58).padding(.trailing, 20).padding(.top, 10).padding(.bottom, 6)
            NavigationStack(path: $sight.path) { OverviewPage().navigationDestination(for: Place.self) { $0.view } }
                .onPreferenceChange(Title.self) { title = $0 }.onPreferenceChange(Late.self) { sight.late = $0 }.tint(desk.look.theme.accent)
        }
        .background { Backdrop() }
        .environment(\.isInPanel, true).environment(\.isOnShow, sight.isOn).environment(\.toSettings, settings)
        .onChange(of: source.origin) { sight.path = [] }
        .onChange(of: sight.path) { Reports.shared.saw(path: sight.path) }
    }

    private var head: some View {
        HStack(spacing: 12) {
            if !sight.path.isEmpty {
                Button { sight.path.removeLast() } label: { Label(title, systemImage: "chevron.left").lineLimit(1) }.font(.headline).tint(.primary).foregroundStyle(.primary).keyboardShortcut("[")
                Spacer(minLength: 0)
            }
            if sight.path.last?.hasTime != false { TimeMenu(isLate: sight.isLate) }
            MachineChip().frame(maxWidth: sight.path.isEmpty ? nil : 110)
            if sight.path.isEmpty { Spacer(minLength: 0) }
            MoreMenu(open: open, settings: settings).menuIndicator(.hidden).fixedSize()
        }
        .frame(height: 24).buttonStyle(.borderless).menuStyle(.borderlessButton)
    }
}

/// The numbers, or what has to be said or done before there are any.
private struct Stage<Content: View>: View {
    var source: Source
    var settings: () -> Void
    @ViewBuilder var content: Content
    @Environment(\.isInPanel) private var isInPanel

    var body: some View {
        switch source.state {
        case .ready: VStack(spacing: 0) {
            VStack(spacing: 0) { content }.id(source.origin) // nothing of another one stays
            ReportNotice()
        }
        case .starting: said(ProgressView().controlSize(.small), t("Reading the logs on this Mac. The first time takes a few minutes.")) { }
        case .failed(let why): said(icon, why) {
            Button(t("Try Again")) { source.start() }.buttonStyle(.borderedProminent)
            Button(t("Settings…"), action: settings)
        }
        case .asking: said(icon, t("Usage data comes from the logs of coding tools in your home folder. Tally only reads them and never uploads conversations."), title: t("Every token, counted")) {
            Button(t("Allow Access…")) { Welcome.agreed(); Welcome.reached(.startTapped); source.ask() }.buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
            Button(t("Look at example data first")) { Welcome.agreed(); source.showExample() }
            ConsentLine()
        }
        .onAppear { Welcome.reached(.firstScreen) }
        }
    }

    /// The panel has it in its corner.
    @ViewBuilder private var icon: some View { if !isInPanel { Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 96, height: 96) } }

    private func said(_ icon: some View, _ text: String, title: String = "", @ViewBuilder _ buttons: () -> some View) -> some View {
        ContentUnavailableView { VStack(spacing: 16) { icon; if !title.isEmpty { Text(title) } } } description: { Text(text) } actions: { buttons().buttonBorderShape(.capsule).controlSize(.large) }
            .frame(maxWidth: .infinity, maxHeight: .infinity).background { Backdrop() }
    }
}
