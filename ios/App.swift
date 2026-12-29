import SwiftUI
import WidgetKit

@main struct TallyApp: App {
    @State private var desk = Desk.shared
    @State private var guide = Guide(desk: .shared, used: Store.address != nil, isPhone: true)
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            Group { if guide.isOn { GuideView(guide: guide) } else if desk.page == nil { AddressView() } else { Root(guide: guide).id(desk.page) } }.onAppear(perform: prepare).environment(desk).environment(\.isOnShow, phase != .background).tint(desk.look.theme.accent).preferredColorScheme(desk.look.shade.scheme)
        }
        .onChange(of: phase, initial: true) {
            // Whoever looks at the page has the same numbers in the widgets afterwards.
            guard phase == .active else { return }
            count()
            Task { await desk.recheck() }
            Task { if await Store.refresh() { WidgetCenter.shared.reloadAllTimelines() } }
        }
    }

    /// The usage data (docs/privacy.md): the app was opened, with these widgets about.
    private func count() {
        let reports = Reports.shared
        reports.watch(desk) { "other_page" }
        reports.opened()
        let then = reports.moment
        Task {
            let widgets = await withCheckedContinuation { done in WidgetCenter.shared.getCurrentConfigurations { done.resume(returning: (try? $0.get().map(\.kind)) ?? []) } }
            reports.note(since: then) { $0.widgets = widgets }
            await reports.flush()
        }
    }
}

extension TallyApp {
    private func prepare() {
        guide.reach = { page, data in
            Store.address = page
            Store.keep(data)
            WidgetCenter.shared.reloadAllTimelines()
            Desk.shared.page = page
        }
        guide.resume()
    }
}

/// The first page and the way that was taken from it: on an iPad the same as on a phone.
private struct Root: View {
    var guide: Guide
    @SceneStorage("page") private var last = ""
    @SceneStorage("tab") private var tab = "" // where 2.4 kept it: taken over once, and then empty for good
    @State private var path: [Place] = []
    @State private var isSetting = false

    var body: some View {
        NavigationStack(path: $path) {
            OverviewPage().toolbar(removing: .title).navigationDestination(for: Place.self) { $0.view }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) { ReportNotice() }
        .environment(\.toSettings) { isSetting = true }
        .sheet(isPresented: $isSetting) {
            SettingsView { Section { Button(t("Show the Introduction Again")) { isSetting = false; withAnimation(Motion.fade) { guide.again(isPhone: true, isExample: false) } } } }
        }
        .onOpenURL { url in if let way = Place.way(to: url) { (isSetting, path) = (false, way) } }
        .onChange(of: tab, initial: true) {
            guard !tab.isEmpty else { return }
            if last.isEmpty, path.isEmpty { last = tab }
            tab = ""
        }
        .onChange(of: last, initial: true) { if path.isEmpty, let page = Page(rawValue: last) { path = Place.way(to: page) } } // it may be known a moment later
        .onChange(of: path) { last = if case .page(let page) = path.first { page.rawValue } else { "" } }
        .onChange(of: path, initial: true) { Reports.shared.saw(path: path) }
    }
}
