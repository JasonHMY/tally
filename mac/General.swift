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
    @State private var bar = Preferences.bar
    @State private var text = ""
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
            Section(t("Menu bar")) {
                Sample(bar: bar, text: text)
                ForEach(Preferences.Figure.allCases, id: \.self) { one in
                    Toggle(name(one), isOn: Binding { bar.contains(one) } set: { on in withAnimation(Motion.quick) { if on { bar.append(one) } else { bar.removeAll { $0 == one } } } })
                        .disabled(bar == [one])
                }
            }
            .onChange(of: bar) { Preferences.bar = bar; figureChanged() }
            .onAppear(perform: figureChanged)
            .onReceive(NotificationCenter.default.publisher(for: .bar)) { text = $0.object as? String ?? "" }
            Section {
                Toggle(t("Open at login"), isOn: $atLogin)
                    .onChange(of: atLogin) { setLogin() }
                Button(t("Show the Introduction Again")) { NotificationCenter.default.post(name: .guide, object: nil) }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .place)) { _ in (place, folder) = (Place.now, Folder.url) }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in atLogin = SMAppService.mainApp.status == .enabled }
        .onDisappear(perform: save)
    }

    private func name(_ figure: Preferences.Figure) -> String {
        switch figure {
        case .icon: t("Icon")
        case .cost: t("Today’s cost")
        case .tokens: t("Today’s tokens")
        case .limit: t("Limit with the least left")
        }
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
        if url != nil, !example { Welcome.reached(.hubChosen) }
        source.start()
    }

    private func setLogin() {
        let service = SMAppService.mainApp
        guard atLogin != (service.status == .enabled) else { return }
        do { try atLogin ? service.register() : service.unregister() } catch { Reports.shared.problem(.loginItem) }
        atLogin = service.status == .enabled // it may have to be allowed first
        if service.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
    }
}

/// The item as it stands in the menu bar, with the numbers of now.
private struct Sample: View {
    var bar: [Preferences.Figure], text: String
    @Environment(Desk.self) private var desk
    private var wall: Look {
        var look = desk.look
        look.ground = .colours
        return look
    }

    var body: some View {
        HStack(spacing: 14) {
            Spacer()
            HStack(spacing: 5) {
                if bar.contains(.icon) || text.isEmpty { Image(nsImage: Marks.image(Marks.full)).renderingMode(.template) }
                if !text.isEmpty { Text(text).font(.round(.body)).monospacedDigit().contentTransition(.numericText()) }
            }
            Image(systemName: "wifi").foregroundStyle(.secondary)
            Image(systemName: "battery.75percent").foregroundStyle(.secondary)
            Text(Date.now, format: .dateTime.hour().minute()).foregroundStyle(.secondary).monospacedDigit()
        }
        .padding(.horizontal, 12).frame(height: 30)
        .background { Backdrop(sample: wall).clipShape(.rect(cornerRadius: 8, style: .continuous)) }
        .accessibilityHidden(true)
    }
}

extension Notification.Name { static let bar = Notification.Name("bar") }
