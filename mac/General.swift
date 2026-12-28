import ServiceManagement
import SwiftUI

/// Where the numbers come from, and the app itself.
struct General: View {
    enum Place {
        case here, elsewhere, example
        static var now: Place { Preferences.example ? .example : Preferences.address != nil ? .elsewhere : .here }
    }

    var source: Source
    var figureChanged: () -> Void

    @State private var place = Place.now
    @State private var folder = Folder.url
    @State private var address = Preferences.address?.absoluteString ?? ""
    @State private var figure = Preferences.figure
    @State private var atLogin = SMAppService.mainApp.status == .enabled
    @State private var problem = ""
    @FocusState private var isTyping: Bool

    var body: some View {
        Group {
            Section {
                Picker(t("Data from"), selection: $place) {
                    Text(t("This Mac")).tag(Place.here)
                    Text(t("Another Tally page")).tag(Place.elsewhere)
                    Text(t("Example Data")).tag(Place.example)
                }
                .onChange(of: place) {
                    problem = ""
                    switch place {
                    case .here: use(nil)
                    case .elsewhere: if let url = pageAddress(address) { use(url) }
                    case .example: use(Preferences.address, example: true)
                    }
                }
                if place == .here, Folder.isAsked {
                    LabeledContent(t("Folder")) {
                        if let folder { Text(verbatim: folder.path).lineLimit(1).truncationMode(.middle) }
                        Button(t("Choose…"), action: source.ask)
                    }
                }
                if place == .elsewhere {
                    TextField(t("Address"), text: $address, prompt: Text(verbatim: "https://tally.example"))
                        .autocorrectionDisabled()
                        .focused($isTyping)
                        .onSubmit(save)
                        .onChange(of: isTyping) { if !isTyping { save() } }
                        .onChange(of: address) { problem = address.isEmpty || pageAddress(address) != nil ? "" : wrong }
                    if !problem.isEmpty { Text(problem).foregroundStyle(Tint.danger) }
                }
            }
            Section {
                Picker(t("Menu bar shows"), selection: $figure) {
                    Text(t("Today’s cost")).tag(Preferences.Figure.cost)
                    Text(t("Today’s tokens")).tag(Preferences.Figure.tokens)
                    Text(t("Limit with the least left")).tag(Preferences.Figure.limit)
                    Text(t("Icon only")).tag(Preferences.Figure.none)
                }
                .onChange(of: figure) { Preferences.figure = figure; figureChanged() }
                Toggle(t("Open at login"), isOn: $atLogin)
                    .onChange(of: atLogin) { setLogin() }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .place)) { _ in (place, folder) = (Place.now, Folder.url) }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in atLogin = SMAppService.mainApp.status == .enabled }
        .onDisappear(perform: save)
    }

    private var wrong: String { t("This address does not work. It has to start with https://.") }

    private func save() {
        guard place == .elsewhere else { return }
        guard let url = pageAddress(address) else {
            problem = address.isEmpty ? "" : wrong
            return
        }
        problem = ""
        address = url.absoluteString
        use(url)
    }

    private func use(_ url: URL?, example: Bool = false) {
        guard url != Preferences.address || example != Preferences.example else { return }
        (Preferences.address, Preferences.example) = (url, example)
        source.start()
    }

    private func setLogin() {
        let service = SMAppService.mainApp
        guard atLogin != (service.status == .enabled) else { return }
        try? atLogin ? service.register() : service.unregister()
        atLogin = service.status == .enabled // it may have to be allowed first
        if service.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
    }
}
