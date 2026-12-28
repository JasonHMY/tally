import ServiceManagement
import SwiftUI

struct SettingsView: View {
    enum Place {
        case here, elsewhere, example
        static var now: Place { Preferences.example ? .example : Preferences.address != nil ? .elsewhere : .here }
    }

    var changed: () -> Void
    var ask: () -> Void
    var figureChanged: () -> Void

    @State private var place = Place.now
    @State private var folder = Folder.url
    @State private var address = Preferences.address?.absoluteString ?? ""
    @State private var figure = Preferences.figure
    @State private var atLogin = SMAppService.mainApp.status == .enabled
    @State private var problem = ""

    var body: some View {
        Form {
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
                        Button(t("Choose…"), action: ask)
                    }
                }
                if place == .elsewhere {
                    TextField(t("Address"), text: $address, prompt: Text(verbatim: "https://tally.example"))
                        .autocorrectionDisabled()
                        .onSubmit(save)
                        .onChange(of: address) { problem = address.isEmpty || pageAddress(address) != nil ? "" : wrong }
                    if !problem.isEmpty { Text(problem).foregroundStyle(.red) }
                }
            }
            Section {
                Picker(t("Menu bar shows"), selection: $figure) {
                    Text(t("Today’s cost")).tag(Preferences.Figure.cost)
                    Text(t("Today’s tokens")).tag(Preferences.Figure.tokens)
                    Text(t("Icon only")).tag(Preferences.Figure.none)
                }
                .onChange(of: figure) { Preferences.figure = figure; figureChanged() }
                Toggle(t("Open at login"), isOn: $atLogin)
                    .onChange(of: atLogin) { setLogin() }
            }
        }
        .formStyle(.grouped)
        .frame(width: 420)
        .fixedSize()
        .onAppear(perform: refresh)
        .onReceive(NotificationCenter.default.publisher(for: .place)) { _ in refresh() }
        .onDisappear { if place == .elsewhere { save() } }
    }

    private func refresh() { (place, folder) = (Place.now, Folder.url) }

    private var wrong: String { t("This address does not work. It has to start with https://.") }

    private func save() {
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
        changed()
    }

    private func setLogin() {
        let service = SMAppService.mainApp
        guard atLogin != (service.status == .enabled) else { return }
        do { try atLogin ? service.register() : service.unregister() } catch { atLogin = service.status == .enabled }
        if service.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
    }
}
