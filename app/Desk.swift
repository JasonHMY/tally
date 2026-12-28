import SwiftUI
import WidgetKit

/// A stretch of time.
enum Span: String, CaseIterable, Codable { case today, day = "24h", week = "7d", month = "30d", all, custom
    static let quick: [Span] = [.today, .day, .week, .month] // which take the server little enough to be asked for ahead
    var name: String { say("range." + rawValue) }
}

/// What the first page of this device shows and in what order.
struct Shown: Codable, Equatable {
    struct Item: Codable, Equatable, Identifiable { var id: String, on: Bool }
    var figures = ["tokens", "cost", "speed", "first", "calls", "hit", "output"].enumerated().map { Item(id: $1, on: $0 < 2) }
    var parts = ["chart", "limits", "models", "machines", "tools"].enumerated().map { Item(id: $1, on: $0 < 1) }
    var grouped = true
    var by = ["overview": "tokens", "cache": "hit"] // the figure the chart draws
    var sort = ["overview": "tokens", "cache": "read"]
    var flipped: [String: Bool] = [:]

    func has(_ part: String) -> Bool { parts.contains { $0.id == part && $0.on } }
    /// What the pages behind the first one show: these four in any case, for that is where the details are.
    var details: [Item] { figures.filter { $0.on || ["tokens", "cost", "speed", "first"].contains($0.id) } }
}

/// What is asked for and what was answered. All windows and tabs look at the same one.
@Observable final class Desk {
    static let shared = Desk()

    /// Where everything is asked for. On a Mac the app says it, since that may be its own server.
    var page = Store.address { didSet { if page != oldValue { (device, machines, config) = ("", [], nil); forget() } } }
    var span = Span(rawValue: Desk.kept.string(forKey: "span") ?? "").flatMap { $0 == .custom ? nil : $0 } ?? .day { didSet { if span != .custom { Desk.kept.set(span.rawValue, forKey: "span") } } }
    var from = ""
    var to = ""
    var device = ""
    var shown = Desk.read(Desk.kept) { didSet { if shown != oldValue { Desk.kept.set(try? JSONEncoder().encode(shown), forKey: "shown.2") } } }
    var colours = Store.colours { didSet { if colours != oldValue { Store.colours = colours; paint() } } }
    private(set) var config: Config?
    private(set) var machines: [Of<Overview.Machine>] = []
    @ObservationIgnored private var isSure = false // that these settings are still the server's
    private var failures: [Query: String] = [:]
    /// Another number: everything is asked for again.
    var turn = 0

    @ObservationIgnored private var order: [Query] = []
    @ObservationIgnored private var asked = 0 // questions so far
    @ObservationIgnored private var heard: [Query: Int] = [:] // which one was heard of last
    private struct Asked: Hashable { var query: Query, turn: Int }
    @ObservationIgnored private var asking: [Asked: Task<Void, Never>] = [:]
    @ObservationIgnored private var painting: Task<Void, Never>?
    private var answers: [Query: any Sendable] = [:]
    @ObservationIgnored private var times: [Query: Double] = [:] // when they came
    private static let kept = UserDefaults.standard

    /// Before 2.5 everything was on the first page. What was chosen for that one is not carried over, only how the models are listed.
    static func read(_ kept: UserDefaults) -> Shown {
        var start = Shown()
        let read = { (key: String) in kept.data(forKey: key).flatMap { try? JSONDecoder().decode(Shown.self, from: $0) } }
        guard var shown = read("shown.2") else {
            if let before = read("shown") { start.grouped = before.grouped }
            return start
        }
        for list in [\Shown.figures, \.parts] { // what is new since this was kept
            let known = start[keyPath: list]
            shown[keyPath: list].removeAll { item in !known.contains { $0.id == item.id } }
            shown[keyPath: list] += known.filter { item in !shown[keyPath: list].contains { $0.id == item.id } }
        }
        return shown
    }

    func tint(_ company: String) -> Color { Tint.of(company, colours) }

    /// The widgets follow once a colour is picked, and not every step on the way to it.
    private func paint() {
        painting?.cancel()
        painting = Task { if (try? await Task.sleep(for: .milliseconds(500))) != nil { WidgetCenter.shared.reloadAllTimelines() } }
    }

    // MARK: questions

    private func query(_ path: String, _ scope: Scope, _ more: [String: String] = [:]) -> Query {
        var items = scope.items.merging(["range": span.rawValue, "device": device]) { $1 }
        if span == .custom { items.merge(["from": from, "to": to]) { $1 } }
        return Query(path: path, items: items.merging(more) { $1 })
    }
    func overview(_ scope: Scope = Scope(), lists: Bool = false) -> Query { query("api/overview", scope, ["lists": lists ? "1" : "0"]) }
    func names(_ scope: Scope = Scope()) -> Query { query("api/names", scope) }
    func calls(_ scope: Scope = Scope(), search: String, sort: String, limit: Int) -> Query {
        query("api/calls", scope, ["q": ModelName.asked(search.trimmingCharacters(in: .whitespaces)), "sort": sort, "limit": String(limit)])
    }

    func kept<T: Sendable>(_ query: Query) -> T? { answers[query] as? T }
    func failure(_ query: Query) -> String? { failures[query] }

    /// What a page asks for by itself. Whoever wants the same meanwhile waits for the same answer.
    func need<T: Decodable & Sendable>(_ query: Query, as type: T.Type) async { await once(query) { await self.load(query, as: type) } }

    private func once(_ query: Query, _ ask: @escaping () async -> Void) async {
        // The task starts later. By then another address may be the server's, and the question is not for it.
        let key = Asked(query: query, turn: turn), task = asking[key] ?? Task { if key.turn == self.turn { await ask() } }
        asking[key] = task
        await task.value
        if asking[key] == task { asking[key] = nil }
    }

    /// Asks in any case, also while there is no answer to the same question yet. Says whether this answer is the one kept.
    @discardableResult func load<T: Decodable & Sendable>(_ query: Query, as type: T.Type) async -> Bool {
        let (page, turn, number) = (page, turn, count())
        async let settings: Void = learn()
        do {
            let answer = try await Self.ask(page, query, as: type)
            await settings // they say what the clocks show
            guard turn == self.turn, hear(number, query) else { return false }
            if let overview = answer as? Overview {
                Clock.set(overview.timezone?.id, config?.clock)
                machines = overview.by_device.filter { $0.state != "account" && !$0.id.isEmpty }
            }
            keep(answer, for: query)
            return true
        } catch {
            guard !Task.isCancelled, turn == self.turn, hear(number, query) else { return false }
            failures[query] = (error as? Refused)?.text ?? times[query].map { say("down.old", ["time": numbers.clock($0)]) } ?? say("down")
            return false
        }
    }

    /// The settings of the server, once.
    private func learn() async {
        guard !isSure else { return }
        let (page, turn) = (page, turn), query = Query(path: "api/config", items: [:])
        await once(query) {
            guard let found = try? await Self.ask(page, query, as: Config.self), turn == self.turn else { return }
            (self.config, self.isSure) = (found, true)
            Clock.set(found.timezone, found.clock)
        }
    }

    /// Asks once more. What was said about the last time is gone at once.
    func retry(_ query: Query) {
        failures[query] = nil
        turn += 1
    }

    private func count() -> Int {
        asked += 1
        return asked
    }

    /// Answers come back in any order: one to an earlier question than the last one heard of is of no use.
    private func hear(_ number: Int, _ query: Query) -> Bool {
        guard number > heard[query, default: 0] else { return false }
        heard[query] = number
        return true
    }

    /// A long stretch of time takes the server seconds the first time: have the others ready before they are tapped. The one
    /// that is looked at comes first.
    func loadAhead() async {
        let (page, turn, first) = (page, turn, overview())
        if answers[first] == nil { await need(first, as: Overview.self) }
        guard answers[first] != nil else { return }
        for span in Span.quick {
            var query = overview()
            guard turn == self.turn, self.span != .custom else { return }
            query.items["range"] = span.rawValue
            if answers[query] != nil || asking[Asked(query: query, turn: turn)] != nil { continue }
            let number = count()
            guard let answer = try? await Self.ask(page, query, as: Overview.self), turn == self.turn else { return }
            if hear(number, query) { keep(answer, for: query) }
        }
    }

    private func keep(_ answer: any Sendable, for query: Query) {
        (answers[query], failures[query], times[query]) = (answer, nil, Date.now.timeIntervalSince1970 * 1000)
        order.removeAll { $0 == query }
        order.append(query)
        if order.count > 16 {
            let old = order.removeFirst()
            (answers[old], times[old]) = (nil, nil)
        }
    }

    struct Refused: Error { var text: String }

    @concurrent nonisolated private static func ask<T: Decodable & Sendable>(_ page: URL?, _ query: Query, as type: T.Type) async throws -> T {
        guard let page else { throw URLError(.badURL) }
        return try JSONDecoder().decode(type, from: try await send(URLRequest(url: query.url(page), timeoutInterval: 25)))
    }

    nonisolated private static func send(_ request: URLRequest) async throws -> Data {
        let (data, answer) = try await Asking.session.data(for: request)
        let status = (answer as? HTTPURLResponse)?.statusCode ?? 0
        guard status == 200 else {
            let said = (try? JSONDecoder().decode([String: String].self, from: data))?["error"]
            throw Refused(text: say("error", ["msg": said ?? "HTTP \(status)"]))
        }
        return data
    }

    // MARK: changes on the server

    /// Nothing when it was saved, or else why it was not.
    /// `turn` is the one in which it was typed: prices and days of one server are not for another.
    func save(_ path: String, _ body: [String: any Sendable], turn asked: Int) async -> String? {
        guard asked == turn, let page, var origin = URLComponents(url: page, resolvingAgainstBaseURL: false) else { return say("down") }
        origin.path = ""
        var request = URLRequest(url: page.appending(path: path), timeoutInterval: 25)
        request.httpMethod = "POST"
        request.httpBody = try? JSONSerialization.data(withJSONObject: body)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(origin.string, forHTTPHeaderField: "Origin")
        do {
            guard try JSONSerialization.jsonObject(with: try await Self.send(request)) is [String: Any] else { throw URLError(.cannotParseResponse) }
        } catch { return say("saveFailed", ["msg": (error as? Refused)?.text ?? say("down")]) }
        forget()
        await learn()
        return nil
    }

    /// Another server, or other prices or days on this one: nothing that was answered is true any more.
    func forget() {
        (answers, order, times, failures, heard, isSure) = ([:], [], [:], [:], [:], false)
        turn += 1
    }
}
