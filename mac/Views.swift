import SwiftUI

/// Whether a window can be seen, for the views in it, and which of them is.
@Observable final class Sight: NSObject {
    var tab = Tab.first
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

    var body: some View {
        @Bindable var sight = sight
        Stage(source: source, settings: settings) {
            TabView(selection: $sight.tab) {
                ForEach(Tab.allCases) { one in
                    SwiftUI.Tab(value: one) {
                        NavigationStack { one.page.toolbar(removing: .title).navigationDestination(for: Place.self) { $0.page.leadsBack() } }
                    } label: { Label { Text(one.name) } icon: { Image(one.rawValue).resizable().frame(width: 18, height: 18) } }
                }
            }
            .tabViewStyle(.sidebarAdaptable)
            .toolbar {
                ToolbarItem(placement: .principal) { TimeBar() }
                ToolbarItem { MachinePicker().fixedSize() } // or it takes the room of the search field
                ToolbarItem { Button(action: settings) { Label { Text(say("settings")) } icon: { Image("settings").resizable().frame(width: 20, height: 20) } } }
            }
        }
        .environment(\.isOnShow, sight.isOn).environment(\.toSettings, settings)
    }
}

/// The same pages under the menu bar. The icon of the app lies over the first corner: `Panel` brings it there.
struct PanelView: View {
    var source: Source, sight: Sight
    var open: () -> Void
    var settings: () -> Void
    @State private var path: [Place] = []
    @State private var title = ""

    var body: some View {
        Stage(source: source, settings: settings) {
            ViewThatFits(in: .horizontal) { // the names are too long in some languages, and then the machines go beside the icons
                head(isLong: false) { ForEach(Tab.allCases) { Text($0.name).tag($0) } }
                head(isLong: true) { ForEach(Tab.allCases) { Image(nsImage: $0.icon).accessibilityLabel($0.name).help($0.name).tag($0) } }
            }
            .padding(.horizontal, 20).padding(.top, 10).padding(.bottom, 4)
            NavigationStack(path: $path) { sight.tab.page.id(sight.tab).navigationDestination(for: Place.self) { $0.page } }
                .onPreferenceChange(Title.self) { title = $0 }
        }
        .background { Aurora() }
        .environment(\.isInPanel, true).environment(\.isOnShow, sight.isOn).environment(\.toSettings, settings)
        .onChange(of: sight.tab) { path = [] }
        .onChange(of: source.origin) { path = [] }
    }

    private func head(isLong: Bool, @ViewBuilder tabs: () -> some View) -> some View {
        @Bindable var sight = sight
        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 4) {
                if path.isEmpty {
                    Picker(t("View"), selection: $sight.tab, content: tabs).pickerStyle(.segmented).labelsHidden().fixedSize()
                    if isLong { MachinePicker().padding(.leading, 6).layoutPriority(1) }
                } else {
                    Button { path.removeLast() } label: { Label(title, systemImage: "chevron.left").lineLimit(1) }.font(.headline).keyboardShortcut("[")
                }
                Spacer(minLength: 0)
                button("open", t("Open Tally"), open)
                button("settings", say("settings"), settings)
            }
            .frame(height: 24).padding(.leading, 34)
            HStack(spacing: 8) {
                if !isLong { MachinePicker().layoutPriority(1) }
                TimeBar()
            }
            .padding(.horizontal, 2).frame(minWidth: 0, idealWidth: 0, maxWidth: .infinity, alignment: .leading)
        }
        .buttonStyle(.borderless).menuStyle(Plain()).tint(.picked)
    }

    private func button(_ icon: String, _ name: String, _ action: @escaping () -> Void) -> some View {
        Button(action: action) { Image(icon).resizable().frame(width: 18, height: 18).frame(width: 28, height: 24).contentShape(.rect) }.tint(.primary).help(name).accessibilityLabel(name)
    }
}

/// The colour of what is picked is not for the words of a menu.
private struct Plain: MenuStyle {
    func makeBody(configuration: Configuration) -> some View { Menu(configuration).tint(.primary) }
}

private extension Tab {
    static var first: Tab { UserDefaults.standard.string(forKey: "tab").flatMap(Tab.init) ?? .overview }
    /// In the size of the buttons beside it. A segment takes no other from SwiftUI.
    var icon: NSImage {
        let icon = NSImage(named: rawValue)?.copy() as? NSImage ?? NSImage()
        icon.size = NSSize(width: 18, height: 18)
        return icon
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
        case .ready: VStack(spacing: 0) { content }.id(source.origin) // nothing of another one stays
        case .starting: said(ProgressView().controlSize(.small), t("Reading the logs on this Mac. The first time takes a few minutes.")) { }
        case .failed(let why): said(icon, why) {
            Button(t("Try Again")) { source.start() }.buttonStyle(.borderedProminent)
            Button(t("Settings…"), action: settings)
        }
        case .asking: said(icon, t("Your coding tools keep their logs in your home folder. Tally only reads them, and nothing leaves this Mac."), title: t("Every token, counted")) {
            Button(t("Allow Access…"), action: source.ask).buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
            Button(t("Look at example data first")) { source.showExample() }
        }
        }
    }

    /// The panel has it in its corner.
    @ViewBuilder private var icon: some View { if !isInPanel { Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 96, height: 96) } }

    private func said(_ icon: some View, _ text: String, title: String = "", @ViewBuilder _ buttons: () -> some View) -> some View {
        ContentUnavailableView { VStack(spacing: 16) { icon; if !title.isEmpty { Text(title) } } } description: { Text(text) } actions: { buttons().buttonBorderShape(.capsule).controlSize(.large) }
            .frame(maxWidth: .infinity, maxHeight: .infinity).background { Aurora() }
    }
}
