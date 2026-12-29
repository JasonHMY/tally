import Foundation
import Observation

// What of the pages' own answers is counted. Only counts, choices from fixed lists and the names of listed models.
extension Reports {
    /// Looks at what the pages show, for as long as the app runs. `source` is where the numbers come from: "this_mac",
    /// "other_page" or "example".
    func watch(_ desk: Desk, source: @escaping @MainActor () -> String) {
        guard !isWatching else { return }
        isWatching = true
        look(at: desk, source: source)
    }

    private func look(at desk: Desk, source: @escaping @MainActor () -> String) {
        withObservationTracking {
            _ = desk.page // another source is another page, also after the example numbers
            guard isOn, isTold else { return }
            let now = source()
            guard now != "example" else { return }
            let query = desk.overview()
            if let data: Overview = desk.kept(query) { saw(data, of: desk, source: now) }
            if desk.failure(query) != nil { problem(now == "other_page" ? .hubUnreachable : .pageLoad) }
            saw(span: desk.span.rawValue)
            if let config = desk.config {
                if now == "other_page", config.refresh == nil { problem(.hubOld) }
                looks(desk, ownLogs: now == "this_mac")
                if now == "this_mac", let page = desk.page { Task { await count(toolsAt: page) { source() == "this_mac" && desk.page == page } } }
            }
        } onChange: { [weak self] in
            Task { @MainActor in self?.look(at: desk, source: source) }
        }
    }

    /// Another page may hold somebody else's numbers as well: of those only that such a page was used is noted, and none
    /// of its models, tools, machines or settings.
    func saw(_ data: Overview, of desk: Desk, source: String) {
        guard source != "example" else { return }
        let isOwn = source == "this_mac"
        note { if !isOwn || $0.source == nil { $0.source = source } } // once another page has been looked at, the day says so
        guard !data.totals.isEmpty else { return }
        step(.firstNumbers)
        if isOwn { saw(models: data.by_model.map(\.id)) }
    }

    /// The colours, light or dark, and how often this Mac's own numbers are new.
    func looks(_ desk: Desk, ownLogs: Bool) {
        let theme = Theme.picks.firstIndex(of: desk.look.theme).map { ["aurora", "blue", "teal", "orange", "pink", "graphite"][$0] } ?? "custom"
        let refresh = ownLogs ? desk.config?.refresh.map { r in r.seconds == r.usual ? "usual" : Config.Refresh.picks.contains(r.seconds) ? "\(r.seconds / 60)m" : "own" } : nil
        note { ($0.theme, $0.shade, $0.refresh) = (theme, desk.look.shade.rawValue, refresh ?? $0.refresh) }
    }

    /// How many tools there is anything of on this Mac, and not which. Once a day. An answer counts only if it is still
    /// wanted when it comes: the switch, the day, and `still`, that the numbers are from where they were.
    func count(toolsAt page: URL, still: () -> Bool = { true }) async {
        var question = ""
        note { if $0.tools == nil { question = $0.day + " " + page.absoluteString } }
        guard !question.isEmpty, question != asked else { return }
        asked = question
        let then = moment
        struct Tools: Decodable {
            struct Tool: Decodable { var used: Bool }
            var read: [Tool]
        }
        guard let (data, _) = try? await Asking.session.data(for: URLRequest(url: page.appending(path: "api/tools"), timeoutInterval: 20)),
              let tools = try? JSONDecoder().decode(Tools.self, from: data) else { return }
        guard then == moment, still() else { return asked = "" }
        let used = tools.read.count { $0.used }
        note { $0.tools = used }
        if used == 0 { step(.noTool) }
    }
}
