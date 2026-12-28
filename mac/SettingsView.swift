import ServiceManagement
import SwiftUI

struct SettingsView: View {
    var changed: () -> Void
    var figureChanged: () -> Void

    @State private var elsewhere = Preferences.address != nil
    @State private var address = Preferences.address?.absoluteString ?? ""
    @State private var figure = Preferences.figure
    @State private var atLogin = SMAppService.mainApp.status == .enabled
    @State private var problem = ""

    var body: some View {
        Form {
            Section {
                Picker(t("数据来自", "Data from"), selection: $elsewhere) {
                    Text(t("这台 Mac", "This Mac")).tag(false)
                    Text(t("另一个 Tally 网页", "Another Tally page")).tag(true)
                }
                .onChange(of: elsewhere) {
                    problem = ""
                    if !elsewhere { use(nil) } else if let url = pageAddress(address) { use(url) }
                }
                if elsewhere {
                    TextField(t("地址", "Address"), text: $address, prompt: Text(verbatim: "https://tally.example"))
                        .autocorrectionDisabled()
                        .onSubmit(save)
                        .onChange(of: address) { problem = address.isEmpty || pageAddress(address) != nil ? "" : wrong }
                    if !problem.isEmpty { Text(problem).foregroundStyle(.red) }
                }
            }
            Section {
                Picker(t("菜单栏显示", "Menu bar shows"), selection: $figure) {
                    Text(t("今天的折算金额", "Today’s cost")).tag(Preferences.Figure.cost)
                    Text(t("今天的用量", "Today’s tokens")).tag(Preferences.Figure.tokens)
                    Text(t("只有图标", "Icon only")).tag(Preferences.Figure.none)
                }
                .onChange(of: figure) { Preferences.figure = figure; figureChanged() }
                Toggle(t("登录时打开", "Open at login"), isOn: $atLogin)
                    .onChange(of: atLogin) { setLogin() }
            }
        }
        .formStyle(.grouped)
        .frame(width: 420)
        .fixedSize()
        .onDisappear { if elsewhere { save() } }
    }

    private var wrong: String { t("这个地址用不了，要以 https:// 开头。", "This address does not work. It has to start with https://.") }

    private func save() {
        guard let url = pageAddress(address) else {
            problem = address.isEmpty ? "" : wrong
            return
        }
        problem = ""
        address = url.absoluteString
        use(url)
    }

    private func use(_ url: URL?) {
        guard url != Preferences.address else { return }
        Preferences.address = url
        changed()
    }

    private func setLogin() {
        let service = SMAppService.mainApp
        guard atLogin != (service.status == .enabled) else { return }
        do { try atLogin ? service.register() : service.unregister() } catch { atLogin = service.status == .enabled }
        if service.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
    }
}
