import SwiftUI

/// What is shown. A Mac has more to set before it.
struct SettingsView<First: View>: View {
    @ViewBuilder var first: First
    @Environment(Desk.self) private var desk
    @Environment(\.openURL) private var openURL
    @State private var before: (shown: Shown, colours: [String: String])? // what was taken back to the start

    var body: some View {
        @Bindable var desk = desk
        let language = numbers.locale.localizedString(forIdentifier: numbers.language) ?? ""
        NavigationStack {
            Form {
                first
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
                Section {
                    if let config = desk.config { ZonePicker(config: config) }
                    #if os(iOS)
                    LabeledContent(say("lang")) { Button(language) { openURL(URL(string: UIApplication.openSettingsURLString)!) } }
                    NavigationLink { AddressView() } label: { LabeledContent(t("Address"), value: desk.page?.host() ?? "") }
                    #else
                    LabeledContent(say("lang")) { Button(language) { openURL(URL(string: "x-apple.systempreferences:com.apple.Localization-Settings.extension")!) } }
                    #endif
                }
                if desk.shown != Shown() || !desk.colours.isEmpty {
                    Section { Button(say("shown.reset")) { before = (desk.shown, desk.colours); withAnimation(Motion.standard) { (desk.shown, desk.colours) = (Shown(), [:]) } } }
                } else if let before {
                    Section { Button(t("Undo")) { withAnimation(Motion.standard) { (desk.shown, desk.colours) = before } } }
                }
            }
            .formStyle(.grouped)
            .navigationTitle(t("Settings")).smallTitle()
            #if os(iOS)
            .toolbar { ToolbarItem(placement: .cancellationAction) { CloseButton() } }
            #endif
        }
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
        .navigationTitle(title).smallTitle().leadsBack()
    }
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
        .navigationTitle(say("tz")).smallTitle().leadsBack()
    }

    private func rows(_ zones: [(String, String)]) -> some View {
        ForEach(zones, id: \.0) { id, name in
            Button { pick(id); dismiss() } label: {
                HStack { Text(name); Spacer(); if id == config.timezone { Image(systemName: "checkmark").foregroundStyle(.tint) } }.contentShape(.rect)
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
