import SwiftUI
import WidgetKit

/// The very first screen, and a page of the settings.
struct AddressView: View {
    @Environment(Desk.self) private var desk
    @Environment(\.dismiss) private var dismiss
    @State private var text = Store.address?.absoluteString ?? ""
    @State private var why = ""
    @State private var asking = false

    var body: some View { if desk.page == nil { first } else { form } }

    private var hint: Text { Text(t("The address of your Tally page. This device has to be able to reach it.")) }

    private var field: some View {
        TextField(t("Address"), text: $text, prompt: Text(verbatim: "https://"))
            .keyboardType(.URL).textContentType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled().submitLabel(.go)
            .onSubmit(open).disabled(asking)
    }

    private var form: some View {
        Form {
            Section { field } footer: { if why.isEmpty { hint } else { Text(why).foregroundStyle(Tint.danger) } }
        }
        .navigationTitle(t("Address")).smallTitle()
        .toolbar {
            ToolbarItem(placement: .confirmationAction) {
                if asking { ProgressView() } else { DoneButton(action: open).disabled(text.isEmpty || text == desk.page?.absoluteString) }
            }
        }
    }

    private var first: some View {
        ScrollView {
            VStack(spacing: 16) {
                Image(uiImage: UIImage(named: "icon-512.png") ?? UIImage()).resizable().frame(width: 104, height: 104)
                    .clipShape(.rect(cornerRadius: 24, style: .continuous)).accessibilityHidden(true).padding(.bottom, 8)
                Text(t("Every token, counted")).font(.title.weight(.semibold))
                hint.foregroundStyle(.secondary)
                field
                    .padding(.horizontal, 18).frame(minHeight: 52)
                    .background(.fill.tertiary, in: .capsule)
                    .padding(.top, 12)
                Text(why).font(.footnote).foregroundStyle(Tint.danger).opacity(why.isEmpty ? 0 : 1)
            }
            .padding(24)
        }
        .defaultScrollAnchor(.center, for: .alignment).scrollBounceBehavior(.basedOnSize)
        .safeAreaInset(edge: .bottom) {
            Button(action: open) {
                Text(t("Open Tally")).opacity(asking ? 0 : 1).overlay { if asking { ProgressView() } }.frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent).buttonBorderShape(.capsule).controlSize(.extraLarge)
            .disabled(asking || text.isEmpty).padding(24)
        }
        .multilineTextAlignment(.center)
        .frame(maxWidth: 480)
    }

    private func open() {
        guard !asking else { return }
        guard let page = pageAddress(text) else { return why = t("This address does not work. It has to start with https://.") }
        (why, asking) = ("", true)
        Task {
            defer { asking = false }
            guard let data = await Store.ask(page) else { return why = String(format: t("Cannot open %@."), page.host() ?? "") }
            guard (try? JSONDecoder().decode(Snapshot.self, from: data)) != nil else {
                return why = String(format: t("There is no Tally at %@, or one from before 2.3."), page.host() ?? "")
            }
            Store.address = page
            Store.keep(data)
            WidgetCenter.shared.reloadAllTimelines()
            desk.page = page
            dismiss()
        }
    }
}
