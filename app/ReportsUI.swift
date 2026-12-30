import SwiftUI

// What is seen of the usage data: a line on the first screen, a line for who has not said yes there, and the settings.

private let privacyPolicy = URL(string: "https://github.com/JasonHMY/tally/blob/main/docs/privacy.md")!
/// Not an address: the second link of the two lines opens the settings' own part with it, where they are.
private let usageData = URL(string: "tally-usage:settings")!

/// What the first screens say and hear. Whoever draws them calls these and needs to know nothing else.
enum Welcome {
    /// A button that goes on from the first screen was pressed: that is the yes. Called before what the button does.
    static func agreed() { Reports.shared.agree() }
    /// A step of the first use has been reached. Each counts once.
    static func reached(_ step: Reports.Step) { Reports.shared.step(step) }
}

/// Under the button of the very first screen. Not where it is off until turned on: nothing is asked for there. Turned off
/// by the link of the line, it says so, and can be turned on again in the same place.
struct ConsentLine: View {
    var reports = Reports.shared
    @State private var isOpen = false

    var body: some View {
        if reports.isAble, !reports.isOffByItself || reports.isTold {
            Linked(text: reports.isOn
                   ? t("By continuing you agree to the [Privacy Policy](%@) and [anonymous usage statistics](%@).", privacyPolicy.absoluteString, usageData.absoluteString)
                   : t("By continuing you agree to the [Privacy Policy](%@). [Anonymous usage statistics](%@) are off.", privacyPolicy.absoluteString, usageData.absoluteString),
                   reports: reports, isOpen: $isOpen, isUnderlined: true) // in the introduction they have the colour of the words
                .font(.footnote).foregroundStyle(.secondary).multilineTextAlignment(.center)
        }
    }
}

/// Over the numbers, for who had the app before this was in it, or needs no first screen. It stays until its button is
/// pressed, holds nothing up, and nothing is sent until then.
struct ReportNotice: View {
    var reports = Reports.shared
    @State private var isOpen = false

    var body: some View {
        if reports.isNoticing || isOpen { // turned off in what the link opens, it stays until that is closed
            HStack(spacing: 10) {
                Linked(text: t("Tally now collects [anonymous usage data](%@) to improve the product. You can turn this off in Settings.", usageData.absoluteString), reports: reports, isOpen: $isOpen)
                    .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity, alignment: .leading)
                Button(t("OK")) { withAnimation(Motion.quick) { reports.agree() } }.buttonStyle(.bordered).controlSize(.small)
            }
            .font(.footnote).padding(.horizontal, 16).padding(.vertical, 8).background(.bar)
        }
    }
}

/// A sentence with links written in it.
private struct Linked: View {
    var text: String, reports: Reports
    @Binding var isOpen: Bool
    var isUnderlined = false
    @Environment(\.openURL) private var outside // the system's, or what a test has in its place

    private var written: AttributedString {
        var said = (try? AttributedString(markdown: text)) ?? AttributedString(text)
        if isUnderlined { for run in said.runs where run.link != nil { said[run.range].underlineStyle = .single } }
        return said
    }

    var body: some View {
        Text(written)
            .environment(\.openURL, OpenURLAction { url in
                guard url == usageData else { outside(url); return .handled }
                isOpen = true
                return .handled
            })
            .popover(isPresented: $isOpen) { UsageData(reports: reports) }
    }
}

/// The part of the settings on its own. It takes over nothing of how the line it hangs on is written, or what is around that.
private struct UsageData: View {
    var reports: Reports

    var body: some View {
        let form = Form { ReportSettings(reports: reports) }
            .formStyle(.grouped).environment(\.font, nil).foregroundStyle(Color.primary, Color.secondary).tint(nil).multilineTextAlignment(.leading)
        #if os(macOS)
        form.frame(width: 380, height: 380)
        #else
        NavigationStack { form.navigationTitle(t("Anonymous usage statistics")).title(isLarge: false).toolbar { ToolbarItem(placement: .cancellationAction) { CloseButton() } } }
        #endif
    }
}

/// In the settings: the switch, what it sends, and the policy, which every app has to have at hand.
struct ReportSettings: View {
    var reports = Reports.shared
    @State private var isLooking = false

    var body: some View {
        @Bindable var reports = reports
        Section {
            if reports.isAble {
                Toggle(t("Share usage data"), isOn: $reports.isOn)
                DisclosureGroup(t("View What Is Sent"), isExpanded: $isLooking) { ReportPreview(reports: reports) }
            }
            Link(t("Privacy Policy"), destination: privacyPolicy).foregroundStyle(.tint)
        } footer: {
            if reports.isAble {
                VStack(alignment: .leading, spacing: 4) {
                    Text(t("Used to improve Tally. Conversations, project names and usage figures are not included."))
                    Text(t("Turning it off stops sending and deletes what is waiting. What has already arrived is part of the daily totals and cannot be taken back."))
                }
            }
        }
        .onAppear { reports.saw(page: "settings") }
    }
}

/// The reports as they would be sent now, letter by letter.
private struct ReportPreview: View {
    var reports: Reports

    var body: some View {
        let lines = reports.preview
        VStack(alignment: .leading, spacing: 8) {
            Text(lines.isEmpty ? t("Nothing is waiting to be sent.") : t("Waiting to be sent, and what is kept of today")).font(.footnote).foregroundStyle(.secondary)
            ForEach(lines, id: \.self) { Text(verbatim: $0).font(.caption.monospaced()).textSelection(.enabled) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

extension Reports {
    /// The page that is seen, by its name alone: not which model, project or session it is about.
    func saw(path: [Place]) {
        let name = switch path.last {
        case nil: "overview"
        case .page(let page): page.rawValue
        case .company: "company"
        case .model: "model"
        case .tool: "tool"
        case .project: "project"
        case .session: "session"
        case .call: "call"
        case .name: "name"
        case .names: "names"
        case .calls: "calls"
        case .unpriced: "unpriced" // not on the list of what is told, so it is left out
        }
        saw(page: name)
    }
}
