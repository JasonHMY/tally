import SwiftUI

// MARK: model IDs

/// The exact names the providers answered with, so that a trial or another model than the one asked for is seen.
struct NamesPage: View {
    var scope = Scope()
    @Environment(Desk.self) private var desk

    static func key(_ model: String, _ id: String) -> String { model + "\n" + id }

    /// What is unusual about a name. All are new on the first days of a database, so then none is said to be.
    static func tag(_ data: Names, _ x: Names.Seen, asked: [String]? = nil) -> String {
        let week = 7 * 86_400_000.0
        if !(asked ?? x.asked).isEmpty { return "swapped" }
        if ["trial", "variant"].contains(x.kind) { return x.kind }
        return data.generated_at - x.first < week && x.first - (data.since ?? x.first) > week * 3 / 7 ? "new" : ""
    }

    var body: some View {
        Screen(query: desk.names(scope), title: Page.names.name, isLong: true) { (data: Names) in
            let word = { (tag: String) in tag.isEmpty ? "" : say("names." + tag) }
            let rare = data.seen.filter { !Self.tag(data, $0).isEmpty && (scope.model.isEmpty || $0.model == scope.model) }
            if data.names.isEmpty { Empty() }
            if !rare.isEmpty {
                Section {
                    Head(title: say("names.rare")) { Text(say("names.first")) }.padding(.trailing, arrowWidth)
                    ForEach(rare, id: \.self) { x in
                        NavigationLink(value: Place.name(Self.key(x.model, x.id), scope)) {
                            Line(title: x.id, facts: [x.label], tag: word(Self.tag(data, x)), dot: x.provider, amount: Amount(text: numbers.day(x.first)))
                        }
                    }
                }
            }
            if !data.names.isEmpty {
                FigurePicks(measure: .names)
                Section {
                    Text(say("names.used")).font(.headline).accessibilityAddTraits(.isHeader).listRowSeparator(.hidden)
                    RankedRows(measure: .names, rows: data.names.map { Ranked(id: $0.key, sum: $0.sum) }) { row, how in
                        let x = data.names.first { $0.key == row.id }!, seen = data.seen.first { $0.model == x.model && $0.id == x.id }
                        let tag = word(seen.map { Self.tag(data, $0, asked: x.asked) } ?? ""), efforts = x.efforts.map(\.effort).filter { !$0.isEmpty }.prefix(3)
                        NavigationLink(value: Place.name(row.id, scope)) {
                            Rank(amount: how.some.show(x.sum), units: how.units, part: how.part, tint: desk.tint(x.provider), mark: how.some.mark(x.sum)) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(x.id) + Text(tag.isEmpty ? "" : "  " + tag).font(.footnote).foregroundStyle(Tint.word)
                                    if !efforts.isEmpty { Text(efforts.joined(separator: "   ")).font(.footnote).foregroundStyle(.secondary) }
                                }
                            }
                        }
                        .listRowSeparator(.hidden)
                    }
                }
            }
        }
    }
}

struct NamePage: View {
    var id: String, scope: Scope
    @Environment(Desk.self) private var desk

    var body: some View {
        Screen(query: desk.names(scope), title: id.split(separator: "\n").last.map(String.init) ?? id, isNamed: true) { (data: Names) in
            if let seen = data.seen.first(where: { NamesPage.key($0.model, $0.id) == id }) {
                let tag = NamesPage.tag(data, seen)
                Section {
                    Fact("names.public", words: seen.label)
                    Fact("names.company", words: seen.company == ModelName.none ? say("company.other") : seen.company)
                    Fact("names.asked", words: listed(seen.asked))
                    Fact("names.first", numbers.day(seen.first))
                    Fact("names.last", numbers.day(seen.last))
                    Fact("names.calls", numbers.whole(seen.calls))
                } footer: { if !tag.isEmpty, tag != "new" { Text(say("names.\(tag).note")) } }
                if let x = data.names.first(where: { NamesPage.key($0.model, $0.id) == id }) {
                    Section(say("names.now")) {
                        Fact("tool", words: listed(x.agents))
                        Fact("d.calls", numbers.whole(x.sum.calls))
                        Fact("fig.tokens", Figure.tokens.show(x.sum)?.whole)
                        Fact("fig.cost", money(x.sum))
                        PlusNote(sum: x.sum)
                    }
                    if x.efforts.contains(where: { !$0.effort.isEmpty }) {
                        Section {
                            ForEach(x.efforts, id: \.effort) { effort in
                                Line(title: effort.effort.isEmpty ? say("effort.none") : effort.effort, facts: [Figure.speed, .first].compactMap { $0.show(effort.sum)?.whole }, amount: Figure.calls.show(effort.sum))
                            }
                        } header: { Text(say("effort")) } footer: { if x.efforts.contains(where: { Figure.speed.mark($0.sum) == .waits }) { Text(Mark.waits.words) } }
                    }
                }
                Section {
                    var inside = scope
                    let _ = inside.model = seen.model
                    NavigationLink(say("act.calls"), value: Place.calls(inside))
                }
            } else { Empty() }
        }
    }
}

// MARK: columns

/// What a row is, and its numbers beside it: the columns of the page in the browser. The last ones only where they have room.
private struct Table<Name: View, Cell: View>: View {
    var columns: Int
    @ViewBuilder var name: Name
    @ViewBuilder var cell: (Int) -> Cell
    @Environment(\.isRoomy) private var isRoomy

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            name.frame(maxWidth: .infinity, alignment: .leading)
            ForEach(0..<(isRoomy ? columns : min(2, columns)), id: \.self) { cell($0).frame(width: $0 == 1 ? 120 : 92, alignment: .trailing) } // the second has a time under it
        }
    }
}

/// Over the rows: what they are and how they are sorted, and the names of the columns where there are any.
private struct ListHead<Name: View>: View {
    var words: [String]
    @ViewBuilder var name: Name
    @Environment(\.isWide) private var isWide
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        Group {
            if isWide, !type.isAccessibilitySize {
                Table(columns: words.count) { HStack { name } } cell: { Text(words[$0]).font(.footnote).foregroundStyle(Color.secondary).lineLimit(1).minimumScaleFactor(0.8) }
                    .padding(.trailing, arrowWidth)
            } else {
                let row = type.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading)) : AnyLayout(HStackLayout())
                row { name }.dynamicTypeSize(...DynamicTypeSize.accessibility1) // larger, a long word takes a second line, for which a menu asks for no room
            }
        }
        .textCase(nil)
    }
}

/// A row with one number at its end, or with all of them where there is room. `amounts` are in the order of the columns.
private struct Cells: View {
    var title: String, facts: [String]
    var more: [String] = [] // facts for which only a wide page has room
    var amounts: [Amount?], under: String
    var main = 1 // the one that a narrow page shows
    var waits: Int? // the one that is a speed with the waiting in it
    @Environment(\.isWide) private var isWide
    @Environment(\.dynamicTypeSize) private var type

    var body: some View {
        if isWide, !type.isAccessibilitySize {
            let facts = (facts + more).filter { !$0.isEmpty }
            Table(columns: amounts.count) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.subheadline).lineLimit(2)
                    if !facts.isEmpty { Text(facts.joined(separator: "   ")).font(.footnote).foregroundStyle(.secondary).lineLimit(1) }
                }
            } cell: { i in
                VStack(alignment: .trailing, spacing: 2) {
                    let isGrey = i == waits && amounts[i] != nil
                    Num(amount: amounts[i], shrinks: canGrow).foregroundStyle(isGrey ? .secondary : .primary)
                        .accessibilityLabel(isGrey ? listed([amounts[i]!.whole, say("times.whole")]) : amounts[i]?.whole ?? "–")
                    if i == 1 { Text(under).font(.round(.footnote, .regular)).foregroundStyle(.secondary).fixedSize() } // beside it is nothing
                }
            }
            .accessibilityElement(children: .combine)
        } else { Line(title: title, facts: facts, amount: amounts[main], under: under) }
    }
}

// MARK: sessions and projects

struct SessionsPage: View {
    @Environment(Desk.self) private var desk
    @Environment(\.isWide) private var isWide
    @State private var isProjects = false
    @State private var sort = "tokens"
    @State private var search = ""

    /// What a page sorted by money has first is the other number, as on the page in the browser.
    static func words(_ sort: String) -> [String] { sort == "cost" ? [say("fig.tokens"), say("fig.cost")] : [say("fig.cost"), say("fig.tokens")] }
    static func amounts(_ sum: Sum, _ sort: String) -> [Amount?] {
        let both = [Figure.cost.show(sum), Figure.tokens.show(sum)]
        return sort == "cost" ? both.reversed() : both
    }

    var body: some View {
        let query = desk.sessions(search: search, sort: sort)
        Screen(query: query, title: Page.sessions.name, isLong: true, search: search) { (data: Overview) in
            // While the server is still at this question, what answered an earlier one is shown as it is.
            let isPending = query.items["loose"] != nil && (desk.kept(query) as Overview?) == nil
            let words = isPending ? "" : search, order = isPending ? "" : sort
            Picks(name: say("view.sessions"), count: 2, picked: $isProjects) { Text(say("sessions")).tag(false); Text(say("projects")).tag(true) }
            Section {
                if isProjects {
                    ProjectRows(rows: data.projects(search: words, sort: order), all: data.totals.tokens, sort: sort, searching: !search.isEmpty)
                } else {
                    Capped(data: data, words: words, search: search, isOnTop: true)
                    SessionRows(rows: data.sessions(search: words, sort: order), sort: sort, searching: !search.isEmpty, list: query)
                }
            } header: {
                ListHead(words: Self.words(sort)) {
                    if !isWide { Spacer() }
                    Picker(say("sort"), selection: $sort) { ForEach(["tokens", "last", "cost"], id: \.self) { Text(say("sort." + $0)).tag($0) } }.pickerStyle(.menu).labelsHidden().controlSize(.small)
                }
            }
        }
        .modifier(Searching(search: $search))
    }
}

/// The server stops after a thousand. Over the list, as on the page in the browser, with where else to look.
private struct Capped: View {
    var data: Overview
    var words = "" // what the rows were searched for
    var search = "" // what is typed
    var isOnTop = false
    @Environment(Desk.self) private var desk
    var body: some View {
        if let note = data.capped(search: words) {
            if isOnTop {
                Text(note).font(.footnote).foregroundStyle(.secondary).listRowSeparator(.hidden)
                if let shorter = desk.span.shorter { Button(say("act.shorter", ["range": shorter.name])) { desk.span = shorter }.font(.footnote).buttonStyle(.borderless).foregroundStyle(desk.look.theme.accent ?? .accentColor) }
                NavigationLink(say("act.searchCalls"), value: Place.calls(Scope(), search)).font(.footnote)
            } else { Text(note) }
        }
    }
}

/// Once the typing stops: filtering a thousand rows, or asking the server, with every letter would hold it up.
private struct Searching: ViewModifier {
    @Binding var search: String
    @State private var typed: String

    init(search: Binding<String>) { (_search, _typed) = (search, State(initialValue: search.wrappedValue)) }

    func body(content: Content) -> some View {
        content.searches($typed).task(id: typed) {
            guard typed != search, (try? await Task.sleep(for: .milliseconds(300))) != nil else { return }
            search = typed
        }
    }
}

struct SessionRows: View {
    var rows: [Of<Overview.Session>]
    var sort = "tokens"
    var searching = false
    var list: Query? // in which they were found
    @Environment(Desk.self) private var desk
    @State private var limit = 50

    var body: some View {
        if rows.isEmpty { Empty(searching: searching) }
        // One without a name of its own has no page to ask the server for: it is looked up in the list it was found in.
        let search = list?.items.filter { ["q", "sort", "loose", "unnamed", "noproject"].contains($0.key) } ?? [:]
        ForEach(rows.prefix(limit), id: \.key) { x in
            NavigationLink(value: Place.session(x.source, x.id, x.id.isEmpty ? search : [:])) {
                Cells(title: x.label.isEmpty ? x.agent : x.label, facts: [x.project_raw == "-" ? "" : x.project, x.label.isEmpty ? "" : x.agent], more: [desk.names(x.devices)],
                      amounts: SessionsPage.amounts(x.sum, sort), under: x.id.isEmpty ? numbers.day(x.last) : numbers.clock(x.last))
            }
            .atEnd(limit < rows.count && x.key == rows[limit - 1].key) { limit += 50 }
        }
    }
}

private extension Of where Who == Overview.Session { var key: String { who.source + "\n" + who.id } }
private extension Of where Who == Names.Name { var key: String { NamesPage.key(who.model, who.id) } }

private struct ProjectRows: View {
    var rows: [Of<Overview.Project>], all: Double, sort: String, searching: Bool
    @State private var limit = 50

    var body: some View {
        if rows.isEmpty { Empty(searching: searching) }
        ForEach(rows.prefix(limit), id: \.id) { x in
            NavigationLink(value: Place.project(x.id, projectName(x.id, x.label))) {
                Cells(title: projectName(x.id, x.label), facts: [listed(Array(x.agents.prefix(3)))],
                      amounts: SessionsPage.amounts(x.sum, sort), under: numbers.share(all == 0 ? 0 : x.sum.tokens / all).whole)
            }
            .atEnd(limit < rows.count && x.id == rows[limit - 1].id) { limit += 50 }
        }
    }
}

struct ProjectPage: View {
    var id: String, name: String
    @Environment(Desk.self) private var desk
    @Environment(\.isWide) private var isWide

    var body: some View {
        Screen(query: desk.overview(Scope(project: id), lists: true), title: name, isNamed: true) { (data: Overview) in
            let measure = Measure.details(desk.shown)
            if data.totals.isEmpty { Empty() } else {
                FigurePicks(measure: measure)
                Hero(data: data, measure: measure, sum: data.totals, legend: true)
                Section { Rest(measure: measure, sum: data.totals); PlusNote(sum: data.totals, pick: .unpriced(Scope(project: id), "")) }
                Section { SessionRows(rows: data.by_session) } header: { if isWide { ListHead(words: SessionsPage.words("tokens")) { } } } footer: { Capped(data: data) }
                Section { NavigationLink(say("act.calls"), value: Place.calls(Scope(project: id))) }
            }
        }
    }
}

struct SessionPage: View {
    var source: String, id: String
    var search: [String: String] = [:] // what one without a name of its own was found by: it need not be among the largest
    @Environment(Desk.self) private var desk
    @State private var name: String? // the last one known: it stays while another stretch of time is asked for

    private func find(_ data: Overview?) -> Of<Overview.Session>? { data?.by_session.first { $0.id == id && $0.source == source } }

    var body: some View {
        // The server cannot be asked for the calls without a session: it would answer with all of them.
        let scope = id.isEmpty ? Scope() : Scope(session: id, source: source)
        let plain = desk.overview(lists: true), all = Query(path: plain.path, items: plain.items.merging(search) { $1 })
        let asked = id.isEmpty ? all : desk.overview(scope, lists: true)
        let lists: Overview? = desk.kept(all)
        let own: Overview? = desk.kept(asked)
        let known = find(own) ?? find(lists), found = [known?.label, known?.agent].compactMap(\.self).first { !$0.isEmpty }
        Screen(query: asked, title: found ?? name ?? say("d.session"), isNamed: true) { (data: Overview) in
            if let x = find(data) {
                let measure = Measure.details(desk.shown)
                FigurePicks(measure: measure)
                Hero(data: data, measure: measure, sum: x.id.isEmpty ? x.sum : data.totals, chart: !x.id.isEmpty, legend: !x.id.isEmpty)
                Section {
                    Rest(measure: measure, sum: x.sum)
                    Fact("d.time", x.id.isEmpty ? nil : numbers.clock(x.first))
                    Fact("d.span", (x.duration_ms ?? 0) > 60_000 ? numbers.length(x.duration_ms)?.whole : nil)
                    PlusNote(sum: x.sum)
                }
                Section { Parts(sum: x.sum) }
                Section {
                    Fact("d.model", words: listed(x.models.map(\.wrappedValue)))
                    Fact("tool", words: x.agent)
                    Fact("machine", words: desk.names(x.devices))
                    Fact("d.project", words: x.project_path.flatMap { $0.isEmpty ? nil : $0 } ?? projectName(x.project_raw, x.project))
                }
                if !x.id.isEmpty { Section { NavigationLink(say("act.calls"), value: Place.calls(scope)) } }
            } else { Empty() }
        }
        .onChange(of: found, initial: true) { if let found { name = found } }
    }
}

// MARK: calls

struct CallsPage: View {
    var scope: Scope
    @Environment(Desk.self) private var desk
    @Environment(\.isWide) private var isWide
    @Environment(\.isOnShow) private var isOnShow
    @State private var sort = "time"
    @State private var search: String
    @State private var limit = 50

    init(scope: Scope = Scope(), search: String = "") { (self.scope, _search) = (scope, State(initialValue: search)) }

    var body: some View {
        // As on the page in the browser, the speed is shown according to what else the model did there.
        let models: Overview? = isWide ? desk.kept(desk.overview(scope)) : nil
        Screen(query: desk.calls(scope, search: search, sort: sort, limit: limit), title: Page.calls.name, isLong: true, search: search) { (data: Calls) in
            if data.rows.isEmpty { Empty(searching: !search.isEmpty) } else {
                Section {
                    ForEach(data.rows) { call in
                        NavigationLink(value: Place.call(call, scope)) { row(call, models) }
                            .atEnd(call.id == data.rows.last?.id && data.next != nil) { if limit == data.limit, let next = data.next { limit = next } }
                    }
                } header: {
                    ListHead(words: [say("fig.cost"), say(sort == "duration" ? "d.duration" : "fig.tokens"), say("fig.speed"), say("fig.first")]) {
                        Text(countCalls(data.totals.calls)).font(.round(.subheadline, .regular)).fixedSize()
                        if !isWide { Spacer() }
                        Picker(say("sort"), selection: $sort) { ForEach(["time", "tokens", "cost", "duration"], id: \.self) { Text(say("sort." + $0)).tag($0) } }.pickerStyle(.menu).labelsHidden().controlSize(.small)
                    }
                } footer: { CallNotes(isCapped: data.isCapped, waits: data.rows.contains { $0.waits && ($0.speed(in: models) ?? 0) > 0 }) }
            }
        }
        .modifier(Searching(search: $search))
        .task(id: Need(query: desk.overview(scope), turn: desk.turn, isShown: isOnShow && isWide)) { if isOnShow, isWide { await desk.need(desk.overview(scope), as: Overview.self) } }
        .onChange(of: search) { limit = 50 }
        .onChange(of: sort) { limit = 50 }
        .onChange(of: scope) { limit = 50 }
    }

    private struct Need: Hashable { var query: Query, turn: Int, isShown: Bool }

    private func row(_ call: Calls.Call, _ models: Overview?) -> some View {
        Cells(title: call.model_label, facts: [kind(call), scope.session.isEmpty ? call.session : "", call.agent], more: [desk.names([call.device])],
              amounts: [Amount(text: callMoney(call)), sort == "duration" ? numbers.length(call.duration_ms) : numbers.count(call.tokens),
                        call.speed(in: models).flatMap { $0 > 0 ? Figure.speed.show($0) : nil }, call.ttft_ms.flatMap { $0 > 0 ? Figure.first.show($0) : nil }],
              under: callTime(call), main: sort == "cost" ? 0 : 1, waits: call.waits ? 2 : nil)
    }

    private func kind(_ call: Calls.Call) -> String {
        if call.kind == "turn" { return "" }
        let known = ["compaction", "day", "session", "memory"].contains(call.kind)
        return say("kind." + (known ? call.kind : "other")) + (call.times > 1 ? " " + countCalls(call.times) : "")
    }
}

/// Under the calls: what is not there, and what the grey ones are where the speed has a column.
private struct CallNotes: View {
    var isCapped: Bool, waits: Bool
    @Environment(\.isRoomy) private var isRoomy
    var body: some View {
        if isRoomy, waits { Text(say("speed.grey")) }
        if isCapped { Text(say("calls.capped", ["n": "500"])) }
    }
}

private func countCalls(_ n: Double) -> String { n == 1 ? say("count.call", ["n": numbers.whole(n)]) : say("count.calls", ["n": numbers.whole(n)]) }
private func callMoney(_ call: Calls.Call) -> String { !call.priced ? say("cost.none") : call.cost == 0 ? say("cost.free") : numbers.money(call.cost) }
private func callTime(_ call: Calls.Call) -> String { call.kind == "day" ? numbers.day(call.time) : numbers.clock(call.time) }

struct CallPage: View {
    var call: Calls.Call, scope: Scope
    @Environment(Desk.self) private var desk

    var body: some View {
        // Its speed is shown according to what else its model did there.
        let models = desk.overview(scope), parts = Sum(tokens: call.tokens, input: call.input, cache_read: call.cache_read, cache_write: call.cache_write, output: call.output), speed = call.speed(in: desk.kept(models))
        Form { Group {
            Section {
                Num(amount: numbers.count(call.tokens), style: .largeTitle, weight: .bold).accessibilityLabel(say("fig.tokens") + " " + numbers.count(call.tokens).whole).padding(.vertical, 2)
                Fact("fig.cost", callMoney(call))
                Fact("fig.hit", Figure.hit.show(parts)?.whole)
                Fact("d.time", callTime(call))
                Fact("d.calls", call.kind == "day" || call.times > 1 ? numbers.whole(call.times) : nil)
                Fact("d.duration", numbers.length(call.duration_ms)?.whole)
                Fact("fig.first", numbers.length(call.ttft_ms)?.whole)
                Fact("fig.speed", numbers.speed(speed))
            } footer: { if call.waits, let speed, speed > 0 { Text(Mark.waits.words) } }
            if call.tokens > 0 { Section { Parts(sum: parts) } }
            Section {
                Fact("d.answered", words: call.exact)
                Fact("effort", words: call.effort)
                Fact("tool", words: call.agent)
                Fact("machine", words: desk.names([call.device]))
                Fact("d.session", words: call.session)
                Fact("d.project", words: projectName(call.project_raw, call.project))
            }
            if !call.session_id.isEmpty { Section { NavigationLink(say("act.session"), value: Place.session(call.source, call.session_id)) } }
        }.modifier(Card()) }
        .modifier(Cards())
        .navigationTitle(call.model_label).title(isLarge: true)
        .preference(key: Title.self, value: call.model_label)
        .task(id: desk.turn) { if call.decode_tps == nil, call.tps != nil { await desk.load(models, as: Overview.self) } }
    }
}
