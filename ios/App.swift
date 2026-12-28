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

/// The five views, in the system's own bar: at the bottom of a phone, at the top or the side of an iPad.
private struct Root: View {
    @SceneStorage("tab") private var tab = Tab.overview
    @State private var isSetting = false

    var body: some View {
        TabView(selection: $tab) {
            ForEach(Tab.allCases) { one in
                SwiftUI.Tab(value: one) {
                    NavigationStack {
                        one.page
                            .toolbar(removing: .title)
                            .toolbar {
                                ToolbarItem(placement: .topBarLeading) { MachinePicker() }
                                ToolbarItem(placement: .topBarTrailing) {
                                    Button { isSetting = true } label: { Label { Text(t("Settings")) } icon: { Image("settings").resizable().frame(width: 24, height: 24) } }
                                }
                            }
                            .navigationDestination(for: Place.self) { $0.page }
                    }
                } label: { Label(one.name, image: one.rawValue) }
            }
        }
        .tabViewStyle(.sidebarAdaptable)
        .environment(\.toSettings) { isSetting = true }
        .sheet(isPresented: $isSetting) { SettingsView { } }
    }
}
