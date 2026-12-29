import SwiftUI

/// What is shown. A Mac has more to set before it.
struct SettingsView<First: View>: View {
    @ViewBuilder var first: First
    @Environment(Desk.self) private var desk
    @Environment(\.openURL) private var openURL
    @State private var before: (shown: Shown, colours: [String: String], look: Look)? // what was taken back to the start

    var body: some View {
        @Bindable var desk = desk
        let language = numbers.locale.localizedString(forIdentifier: numbers.language) ?? ""
        NavigationStack {
            Form {
                first
                Looks()
                Section {
                    NavigationLink(say("shown.figures")) { Choices(title: say("shown.figures"), items: $desk.shown.figures) { say("fig." + $0) } }
                    NavigationLink(say("shown.parts")) { Choices(title: say("shown.parts"), items: $desk.shown.parts) { say("part." + $0) } }
                    Picker(say("shown.order"), selection: $desk.shown.grouped) { Text(say("shown.grouped")).tag(true); Text(say("shown.flat")).tag(false) }
                }
                Section(say("shown.colours")) {
                    ForEach(Plot.slots, id: \.self) { id in
                        let name = id == "other" ? say("company.other") : Words.company(id)
                        let picker = ColorPicker(name, selection: Binding { desk.tint(id) } set: { desk.colours[id] = $0.hex }, supportsOpacity: false)
                        #if os(macOS)
                        HStack { Text(name).accessibilityHidden(true); Spacer(); picker.labelsHidden() } // the system puts the name above the middle
                        #else
                        picker
                        #endif
                    }
                    if !desk.colours.isEmpty { Button(say("shown.official")) { withAnimation(Motion.standard) { desk.colours = [:] } } }
                }
                if let refresh = desk.config?.refresh { RefreshPicker(refresh: refresh) }
                Section {
                    if let config = desk.config { ZonePicker(config: config) }
                    #if os(iOS)
                    LabeledContent(say("lang")) { Button(language) { openURL(URL(string: UIApplication.openSettingsURLString)!) } }
                    NavigationLink { AddressView() } label: { LabeledContent(t("Address"), value: desk.page?.host() ?? "") }
                    #else
                    LabeledContent(say("lang")) { Button(language) { openURL(URL(string: "x-apple.systempreferences:com.apple.Localization-Settings.extension")!) } }
                    #endif
                }
                ReportSettings()
                if desk.shown != Shown() || !desk.colours.isEmpty || desk.look != Look() {
                    Section { Button(say("shown.reset")) { before = (desk.shown, desk.colours, desk.look); withAnimation(Motion.standard) { (desk.shown, desk.colours, desk.look) = (Shown(), [:], Look()) } } }
                } else if let before {
                    Section { Button(t("Undo")) { withAnimation(Motion.standard) { (desk.shown, desk.colours, desk.look) = before } } }
                }
            }
            .formStyle(.grouped).tint(desk.look.theme.accent)
            .navigationTitle(t("Settings")).title(isLarge: false)
            #if os(iOS)
            .toolbar { ToolbarItem(placement: .cancellationAction) { CloseButton() } }
            #endif
        }
    }
}

/// What is behind everything, in which colours.
private struct Looks: View {
    @Environment(Desk.self) private var desk

    var body: some View {
        @Bindable var desk = desk
        Section(t("Appearance")) {
            HStack(spacing: 12) { ForEach(Look.Ground.allCases, id: \.self) { ground($0) } }.padding(.vertical, 4)
                .alignmentGuide(.listRowSeparatorLeading) { $0[.leading] } // it goes by the first words, and those are centred
            let row = canGrow ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8)) : AnyLayout(HStackLayout())
            row { Text(t("Theme color")).frame(maxWidth: .infinity, alignment: .leading); HStack(spacing: 10) { themes } }
            Picker(t("Light or dark"), selection: $desk.look.shade) { ForEach(Look.Shade.allCases, id: \.self) { Text($0.name).tag($0) } }
        }
    }

    private func ground(_ ground: Look.Ground) -> some View {
        let isOn = desk.look.ground == ground
        var sample = desk.look
        sample.ground = ground
        return Button { withAnimation(Motion.fade) { desk.look.ground = ground } } label: {
            VStack(spacing: 6) {
                Backdrop(sample: sample).frame(height: 62).overlay { Leaflet(isGlass: ground == .glass) }
                    .clipShape(.rect(cornerRadius: 10, style: .continuous))
                    .overlay { RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(.primary.opacity(0.12), lineWidth: 0.5) }
                    .padding(3).overlay { RoundedRectangle(cornerRadius: 13, style: .continuous).strokeBorder(.tint, lineWidth: 2).opacity(isOn ? 1 : 0) }
                Text(ground.name).font(.footnote).fontWeight(isOn ? .semibold : .regular).foregroundStyle(isOn ? .primary : .secondary)
            }
            .contentShape(.rect)
        }
        .buttonStyle(.plain).accessibilityLabel(ground.name).accessibilityAddTraits(isOn ? .isSelected : [])
    }

    @ViewBuilder private var themes: some View {
        @Bindable var desk = desk
        ForEach(Theme.picks, id: \.id) { theme in
            Button { withAnimation(Motion.fade) { desk.look.theme = theme } } label: { Swatch(fill: theme.swatch, isOn: desk.look.theme == theme) }
                .buttonStyle(.plain).accessibilityLabel(theme.name).accessibilityAddTraits(desk.look.theme == theme ? .isSelected : [])
        }
        let isOwn = !Theme.picks.contains(desk.look.theme)
        // The system's own is a wide pill on a Mac. It is there, and it is pressed: only what is seen of it is ours.
        ColorPicker(t("A color of your own"), selection: Binding { desk.look.theme.accent ?? .purple } set: { desk.look.theme.id = $0.hex }, supportsOpacity: false).labelsHidden()
            .frame(width: Swatch.size, height: Swatch.size).opacity(0.02)
            .background { Swatch(fill: isOwn ? desk.look.theme.swatch : AnyShapeStyle(AngularGradient(colors: [.red, .yellow, .green, .cyan, .blue, .purple, .red], center: .center)), isOn: isOwn) }
            .clipShape(.circle)
    }
}

private struct Swatch: View {
    static let size = canGrow ? 30.0 : 26.0
    var fill: AnyShapeStyle, isOn: Bool
    var body: some View {
        Circle().fill(fill).padding(3).overlay { Circle().strokeBorder(.primary.opacity(0.55), lineWidth: 1.5).opacity(isOn ? 1 : 0) }
            .frame(width: Self.size, height: Self.size).contentShape(Rectangle().inset(by: -5)) // half the way to the next one
    }
}

/// A page, very small.
private struct Leaflet: View {
    var isGlass: Bool
    var body: some View {
        HStack(alignment: .bottom, spacing: 3) {
            ForEach([0.45, 0.8, 0.6, 1, 0.7], id: \.self) { Capsule().fill(.primary.opacity(0.55)).frame(width: 4, height: 24 * $0) }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(isGlass ? AnyShapeStyle(Color(light: 0xFFFFFF, dark: 0xFFFFFF, 0.5, 0.28)) : AnyShapeStyle(Tint.surface.opacity(0.9)), in: .rect(cornerRadius: 7, style: .continuous))
        .padding(8)
    }
}

/// What is shown, and in what order.
private struct Choices: View {
    var title: String
    @Binding var items: [Shown.Item]
    var name: (String) -> String

    var body: some View {
        List {
            ForEach($items) { $item in
                Toggle(isOn: $item.on) {
                    HStack {
                        #if os(macOS)
                        Image(systemName: "line.3.horizontal").foregroundStyle(.tertiary).opacity(item.id == "chart" ? 0 : 1).accessibilityHidden(true)
                        #endif
                        Text(name(item.id))
                        Spacer()
                    }
                }
                    .disabled(item.on && items.count(where: \.on) == 1)
                    .moveDisabled(item.id == "chart") // it hangs under the figures
            }
            .onMove { from, to in
                items.move(fromOffsets: from, toOffset: to)
                if let i = items.firstIndex(where: { $0.id == "chart" }), i > 0 { items.move(fromOffsets: [i], toOffset: 0) }
            }
        }
        #if os(iOS)
        .environment(\.editMode, .constant(.active))
        #else
        .toggleStyle(.switch)
        #endif
        .navigationTitle(title).title(isLarge: false).leadsBack()
    }
}

/// How often the numbers are to be new. The server keeps it, for everybody who looks.
private struct RefreshPicker: View {
    var refresh: Config.Refresh
    @Environment(Desk.self) private var desk
    @State private var isOwn = false // in seconds of one's own, also when that comes to one of the four
    @State private var typed: String? // and not yet saved
    @State private var isWrong = false
    @State private var why = ""
    @FocusState private var isTyping: Bool

    var body: some View {
        let now = desk.every ?? refresh.seconds, isOwn = isOwn || !Config.Refresh.picks.contains(now)
        let bounds: KeyValuePairs = ["least": String(refresh.least), "most": String(refresh.most)], wrong = isWrong ? say("refresh.wrong", bounds) : why
        Section {
            Picker(say("refresh"), selection: Binding { isOwn ? 0 : now } set: { pick($0) }) {
                ForEach(Config.Refresh.picks, id: \.self) { Text(say("ago.min", ["n": String($0 / 60)])).tag($0) }
                Text(say("refresh.own")).tag(0)
            }
            if isOwn {
                HStack {
                    TextField(say("refresh"), text: Binding { typed ?? String(now) } set: { typed = $0; if refresh.read($0) != nil { isWrong = false } })
                        .labelsHidden().multilineTextAlignment(.trailing).font(.round(.body, .regular)).focused($isTyping).onSubmit(save)
                        #if os(iOS)
                        .keyboardType(.numberPad)
                        .toolbar { ToolbarItemGroup(placement: .keyboard) { Spacer(); Button(t("Done")) { isTyping = false } } } // these keys have none for it
                        #endif
                    Text(say("refresh.unit")).foregroundStyle(.secondary)
                }
            }
        } footer: {
            if wrong.isEmpty { Text(isOwn ? say("refresh.bounds", bounds) : say("refresh.note")) } else { Text(wrong).foregroundStyle(Tint.danger) }
        }
        .onChange(of: isTyping) { if isTyping { self.isOwn = true } else { save() } } // it stays there, whatever is picked elsewhere meanwhile
        .onDisappear(perform: save)
    }

    private func pick(_ seconds: Int) {
        (isOwn, typed, isWrong, why) = (seconds == 0, nil, false, "")
        if seconds > 0 { keep(seconds) }
    }

    private func save() {
        guard let typed else { return }
        guard let seconds = refresh.read(typed) else { return isWrong = true }
        (self.typed, isWrong, why) = (nil, false, "")
        if seconds != desk.every ?? refresh.seconds { keep(seconds) }
    }

    private func keep(_ seconds: Int) { Task { if let said = await desk.refresh(every: seconds) { why = said } } }
}

/// Where a day starts. The server keeps it, for everybody who looks.
private struct ZonePicker: View {
    var config: Config
    @Environment(Desk.self) private var desk
    @State private var why = ""

    var body: some View {
        NavigationLink {
            ZoneList(config: config) { zone in Task { [turn = desk.turn] in why = await desk.save("api/config", ["timezone": zone], turn: turn) ?? "" } }
        } label: {
            VStack(alignment: .leading, spacing: 2) {
                LabeledContent(say("tz"), value: name(config.timezone))
                if !why.isEmpty { Text(why).font(.footnote).foregroundStyle(Tint.danger) }
            }
        }
    }

    private func name(_ id: String) -> String { config.zones.first { $0.id == id }.map(ZoneList.name) ?? id.replacing("_", with: " ") }
}

private struct ZoneList: View {
    var config: Config
    var pick: (String) -> Void
    @State private var search = ""
    @Environment(Desk.self) private var desk
    @Environment(\.dismiss) private var dismiss

    static func name(_ zone: Config.Zone) -> String { zone.id == "system" ? say("tz.system") : numbers.language == "zh-Hans" ? zone.label : zone.label_en }

    var body: some View {
        let first = config.zones.map { ($0.id, Self.name($0)) }.filter { search.isEmpty || ($0.0 + $0.1).localizedStandardContains(search) }
        let rest = config.all_zones.filter { id in !config.zones.contains { $0.id == id } }.map { ($0, $0.replacing("_", with: " ")) }.filter { search.isEmpty || $0.1.localizedStandardContains(search) }
        List {
            Section { rows(first) }
            Section(say("tz.more")) { rows(rest) }
        }
        .searchable(text: $search)
        .navigationTitle(say("tz")).title(isLarge: false).leadsBack()
    }

    private func rows(_ zones: [(String, String)]) -> some View {
        ForEach(zones, id: \.0) { id, name in
            Button { pick(id); dismiss() } label: {
                HStack { Text(name); Spacer(); if id == config.timezone { Image(systemName: "checkmark").foregroundStyle(desk.look.theme.accent ?? .accentColor) } }.contentShape(.rect)
            }
            .wholeRow()
        }
    }
}

private extension Color {
    var hex: String {
        let c = resolve(in: EnvironmentValues())
        return "#" + [c.red, c.green, c.blue].map { String(format: "%02x", Int((max(0, min(1, $0)) * 255).rounded())) }.joined()
    }
}
