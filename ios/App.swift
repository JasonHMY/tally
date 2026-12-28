import SwiftUI
import WidgetKit

@main struct TallyApp: App {
    @State private var desk = Desk.shared
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            Group { if desk.page == nil { AddressView() } else { Root().id(desk.page) } }.environment(desk).environment(\.isOnShow, phase != .background)
        }
        .onChange(of: phase, initial: true) {
            // Whoever looks at the page has the same numbers in the widgets afterwards.
            if phase == .active { Task { if await Store.refresh() { WidgetCenter.shared.reloadAllTimelines() } } }
        }
    }
}

/// The first page and the way that was taken from it: on an iPad the same as on a phone.
private struct Root: View {
    @SceneStorage("page") private var last = ""
    @SceneStorage("tab") private var tab = "" // where 2.4 kept it: taken over once, and then empty for good
    @State private var path: [Place] = []
    @State private var isSetting = false

    var body: some View {
        NavigationStack(path: $path) {
            OverviewPage().toolbar(removing: .title).navigationDestination(for: Place.self) { $0.view }
        }
        .environment(\.toSettings) { isSetting = true }
        .sheet(isPresented: $isSetting) { SettingsView { } }
        .onOpenURL { url in if let way = Place.way(to: url) { (isSetting, path) = (false, way) } }
        .onChange(of: tab, initial: true) {
            guard !tab.isEmpty else { return }
            if last.isEmpty, path.isEmpty { last = tab }
            tab = ""
        }
        .onChange(of: last, initial: true) { if path.isEmpty, let page = Page(rawValue: last) { path = Place.way(to: page) } } // it may be known a moment later
        .onChange(of: path) { last = if case .page(let page) = path.first { page.rawValue } else { "" } }
    }
}
