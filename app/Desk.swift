import SwiftUI
import WidgetKit

/// A stretch of time.
enum Span: String, CaseIterable, Codable { case today, day = "24h", week = "7d", month = "30d", all, custom
    static let quick: [Span] = [.today, .day, .week, .month] // which take the server little enough to be asked for ahead
    var name: String { say("range." + rawValue) }
    /// The next step where there are fewer sessions.
    var shorter: Span? { [.all: .month, .month: .week, .week: .day, .day: .today][self] }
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
    var page = Store.address { didSet { if page != oldValue { (device, machines, config, every, picks) = ("", [], nil, nil, picks + 1); forget() } } }
    var span = Span(rawValue: Desk.kept.string(forKey: "span") ?? "").flatMap { $0 == .custom ? nil : $0 } ?? .day { didSet { if span != .custom { Desk.kept.set(span.rawValue, forKey: "span") } } }
    var from = ""
    var to = ""
    var device = ""
    var shown = Desk.read(Desk.kept) { didSet { if shown != oldValue { Desk.kept.set(try? JSONEncoder().encode(shown), forKey: "shown.2") } } }
    var colours = Store.colours { didSet { if colours != oldValue { Store.colours = colours; paint() } } }
    var look = Look(Desk.kept.string(forKey: "look")) { didSet { if look != oldValue { Desk.kept.set(look.kept, forKey: "look") } } }
    private(set) var config: Config?
    /// How often the numbers are to be new: picked, and not yet saved.
    private(set) var every: Int?
    /// Seconds until a page that is open asks again.
    var pause: Int { config?.refresh?.page ?? 60 }
    @ObservationIgnored private var picks = 0
    @ObservationIgnored private var saving: Task<String?, Never>?
    @ObservationIgnored private var told = 0 // how many of them were saved: what settings asked for before that say of it is out of date
    private(set) var machines: [Of<Overview.Machine>] = []
    @ObservationIgnored private var isSure = false // that these settings are still the server's
    @ObservationIgnored private var missed: ContinuousClock.Instant? // when they were last asked for and did not come
    @ObservationIgnored private var tired: ContinuousClock.Instant? // the same, of a server that does answer otherwise: it is left alone with them for a minute
    @ObservationIgnored private var doubted: String? // the zone of an answer that was not that of the settings: asked about once
    @ObservationIgnored private var stated = 0 // the last question whose answer says what the machines and the clocks are. Not by the server's clock, which can be put back
    @ObservationIgnored var now: () -> ContinuousClock.Instant = { .now } // a test puts it on
    private var failures: [Query: String] = [:]
    /// Another number: everything is asked for again.
    var turn = 0

    @ObservationIgnored private var order: [Query] = []
    @ObservationIgnored private var asked = 0 // questions so far
    @ObservationIgnored private var heard: [Query: Int] = [:] // which one was heard of last
    @ObservationIgnored private var flying: [Query: Int] = [:] // how many requests for it are on their way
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
    /// What the page of the sessions asks for. A list that came whole is searched and sorted here, at once. Of one that the
    /// server cut off, or that has not come yet, the server is asked: one up to 2.9.1 takes no notice, and then it is done here too.
    func sessions(search: String, sort: String) -> Query {
        var query = overview(lists: true)
        let search = search.trimmingCharacters(in: .whitespaces)
        if search.isEmpty && sort == "tokens" || (kept(query) as Overview?)?.sessions_truncated == false { return query }
        // `loose`: it is to compare as this app does, not minding accents.
        query.items.merge(["sort": sort, "loose": "1"]) { $1 }
        if !search.isEmpty { query.items.merge(["q": search, "unnamed": say("model.unnamed"), "noproject": say("project.none")]) { $1 } }
        return query
    }
    func names(_ scope: Scope = Scope()) -> Query { query("api/names", scope) }
    func calls(_ scope: Scope = Scope(), search: String, sort: String, limit: Int) -> Query {
        query("api/calls", scope, ["q": ModelName.asked(search.trimmingCharacters(in: .whitespaces)), "sort": sort, "limit": String(limit)])
    }

    func kept<T: Sendable>(_ query: Query) -> T? { answers[query] as? T }
    /// The questions that anything is remembered of, and with them what was searched for.
    var remembered: Set<Query> { Set(answers.keys).union(times.keys).union(failures.keys).union(heard.keys).union(flying.keys) }
    func failure(_ query: Query) -> String? { failures[query] }
    /// When its answer came.
    func time(_ query: Query) -> Double? { times[query] }

    /// What a page asks for by itself. Whoever wants the same meanwhile waits for the same answer.
    func need<T: Decodable & Sendable>(_ query: Query, as type: T.Type) async { await once(query) { await self.load(query, as: type) } }

    private func once(_ query: Query, _ ask: @escaping () async -> Void) async {
        // The task starts later. By then another address may be the server's, and the question is not for it.
        let key = Asked(query: query, turn: turn), task = asking[key] ?? Task { if key.turn == self.turn { await ask() } }
        asking[key] = task
        // Each letter typed into the sessions is another question. One that nobody waits for any more is taken back, so that
        // the server need not add it up.
        let isSearch = query.items["loose"] != nil
        await withTaskCancellationHandler { await task.value } onCancel: { if isSearch { task.cancel() } }
        if asking[key] == task { asking[key] = nil }
    }

    /// Asks in any case, also while there is no answer to the same question yet. Says whether this answer is the one kept.
    @discardableResult func load<T: Decodable & Sendable>(_ query: Query, as type: T.Type) async -> Bool {
        let (page, turn, number) = (page, turn, count())
        flying[query, default: 0] += 1
        defer { flying[query] = flying[query] == 1 ? nil : flying[query, default: 1] - 1 }
        async let settings: Void = learn()
        let saved = told
        do {
            let answer = try await Self.ask(page, query, as: type)
            await settings // they say what the clocks show
            let overview = answer as? Overview
            if turn == self.turn, isSure, number > stated, let zone = overview?.timezone?.id, let config { // not an answer that another one has overtaken
                if config.timezone == zone { doubted = nil } else if doubted != zone { // somebody has picked another one elsewhere
                    doubted = zone
                    await learnAgain()
                }
            }
            if turn == self.turn, !isSure { tired = missed }
            guard turn == self.turn, hear(number, query) else { return false }
            if let overview, number > stated { // another one may have come while the settings were asked for
                stated = number
                Clock.set(overview.timezone?.id, config?.clock)
                machines = overview.by_device.filter { $0.state != "account" && !$0.id.isEmpty }
                // Another device may pick how often. Not by what was asked for before a choice of this one's own, or while one is on its way.
                if let new = overview.refresh, saved == told, every == nil, new != config?.refresh { config?.refresh = new }
            }
            keep(answer, for: query)
            return true
        } catch {
            guard !Task.isCancelled, turn == self.turn, hear(number, query) else { return false }
            failures[query] = (error as? Refused)?.text ?? times[query].map { say("down.old", ["time": numbers.clock($0)]) } ?? say("down")
            note(query)
            return false
        }
    }

    /// The settings of the server, once. Where they did not come, once a minute.
    private func learn() async {
        guard !isSure, tired.map({ now() - $0 >= .seconds(60) }) ?? true else { return }
        await learnAgain()
    }

    /// While the app was away the server's own clock may have come to another zone, as that of a Mac on a journey does: its
    /// answers do not say so. Nobody waits for this, the settings there are go on until then.
    func recheck() async {
        guard page != nil else { return }
        tired = nil
        await learnAgain()
    }

    private func learnAgain() async {
        let (page, turn) = (page, turn), query = Query(path: "api/config", items: [:])
        await once(query) {
            let told = self.told
            var found = try? await Self.ask(page, query, as: Config.self)
            guard turn == self.turn else { return }
            if told != self.told { found?.refresh = self.config?.refresh }
            guard let found else { return (self.isSure, self.missed) = (false, self.now()) } // those there are may be out of date
            (self.config, self.isSure, self.tired) = (found, true, nil)
            Clock.set(found.timezone, found.clock)
        }
    }

    /// Asks once more, also for the settings. What was said about the last time is gone at once.
    func retry(_ query: Query) {
        (failures[query], isSure, tired, doubted) = (nil, false, nil, nil)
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
        note(query)
    }

    /// Sixteen questions are remembered, answered or not, and what was searched for goes with them. One that is still on its
    /// way stays however old it is: an earlier answer to it must not be taken for the last.
    private func note(_ query: Query) {
        order.removeAll { $0 == query }
        order.append(query)
        while order.count > 16, let old = order.firstIndex(where: { flying[$0] == nil }).map({ order.remove(at: $0) }) {
            (answers[old], times[old], failures[old], heard[old]) = (nil, nil, nil, nil)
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
        guard asked == turn, let page else { return say("down") }
        do {
            guard try JSONSerialization.jsonObject(with: try await Self.post(page, path, body)) is [String: Any] else { throw URLError(.cannotParseResponse) }
        } catch { return Self.unsaved(error) }
        // Saved, but what is shown by now is another server's. Of this one everything is asked for again also when it was left
        // and picked again meanwhile: its settings have just changed, and what came before that is not true any more.
        guard page == self.page else { return nil }
        forget()
        await learn()
        return nil
    }

    /// How often the numbers are to be new. One save after the other, and of several picked meanwhile only the last. Says why it was
    /// not saved, but nothing of one that another took the place of. The numbers there are stay.
    func refresh(every seconds: Int) async -> String? {
        guard let page else { return say("down") }
        picks += 1
        every = seconds
        let mine = picks, before = saving
        let task = Task { () -> String? in
            _ = await before?.value
            guard mine == self.picks else { return nil }
            do {
                let found = try JSONDecoder().decode(Config.self, from: try await Self.post(page, "api/config", ["refresh": seconds]))
                guard page == self.page else { return nil }
                self.told += 1
                self.config?.refresh = found.refresh
                if mine == self.picks { self.every = nil }
            } catch {
                guard mine == self.picks else { return nil }
                self.every = nil
                Task { await self.recheck() } // it may have been saved all the same
                return Self.unsaved(error)
            }
            return nil
        }
        saving = task
        return await task.value
    }

    private static func unsaved(_ error: any Error) -> String { say("saveFailed", ["msg": (error as? Refused)?.text ?? say("down")]) }

    nonisolated private static func post(_ page: URL, _ path: String, _ body: [String: any Sendable]) async throws -> Data {
        guard var origin = URLComponents(url: page, resolvingAgainstBaseURL: false) else { throw URLError(.badURL) }
        origin.path = ""
        var request = URLRequest(url: page.appending(path: path), timeoutInterval: 25)
        request.httpMethod = "POST"
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(origin.string, forHTTPHeaderField: "Origin")
        return try await send(request)
    }

    /// Another server, or other prices or days on this one: nothing that was answered is true any more.
    func forget() {
        (answers, order, times, failures, heard, isSure, tired, doubted) = ([:], [], [:], [:], [:], false, nil, nil)
        turn += 1
    }
}
