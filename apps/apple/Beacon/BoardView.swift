import SwiftUI

/// The board: read cards, comment, move them. Making and editing cards stays in the web page.
struct BoardView: View {
    @Environment(Session.self) private var session
    @State private var cards: [CardSummary] = []
    @State private var selected: CardSummary.ID?
    @State private var showDone = false
    @State private var search = ""
    @State private var problem: String?
    #if os(macOS)
    @State private var revision = 0           // the open card was changed from the columns
    @State private var blockingCard: CardSummary?
    #endif

    var body: some View {
        layout
            .task(id: showDone) { await load() }
            .keepsFresh(every: 30) { await load() }
            // A tapped "cards not moving" notice: they are at the top; a single one is opened.
            .task(id: session.openCards) {
                guard let ids = session.openCards else { return }
                search = ""
                await load()
                if ids.count == 1 { selected = ids[0] }
                session.openCards = nil
            }
    }

    #if os(macOS)
    /// Columns, as on the web page; the open card in a panel on the right.
    private var layout: some View {
        BeaconStack {
            VStack(spacing: 0) {
                if let problem {
                    Text(problem).foregroundStyle(.red).textSelection(.enabled).padding(8)
                }
                GeometryReader { space in
                    let states = Board.states.filter { showDone || $0 != "done" }
                    let width = max(220, (space.size.width - 12 * CGFloat(states.count + 1)) / CGFloat(states.count))
                    ScrollView(.horizontal) {
                        HStack(alignment: .top, spacing: 12) {
                            ForEach(states, id: \.self) { state in
                                BoardColumn(state: state, cards: Board.column(matching, state), selected: $selected,
                                            drop: { drop($0, on: state) })
                                    .frame(width: width)
                            }
                        }
                        .padding(12)
                        .frame(height: space.size.height)
                    }
                }
            }
            .navigationTitle("Board")
            .searchable(text: $search, prompt: "Title, assignee or project")
            .toolbar {
                ToolbarItem { Toggle("Show done cards", systemImage: "checkmark.circle", isOn: $showDone) }
                ToolbarItem { Button("Refresh", systemImage: "arrow.clockwise") { Task { await load() } }.keyboardShortcut("r") }
            }
        }
        .inspector(isPresented: Binding(get: { selected != nil }, set: { if !$0 { selected = nil } })) {
            Group {
                if let selected {
                    CardView(id: selected, revision: revision, onChange: { Task { await load() } },
                             onClose: { self.selected = nil }).id(selected)
                }
            }
            .inspectorColumnWidth(min: 340, ideal: 420, max: 600)
        }
        .onExitCommand { selected = nil }
        .sheet(item: $blockingCard) { card in
            BlockedSheet { reason, waitingOn in
                move(card.id, CardChange(state: "blocked", blockedReason: reason, waitingOn: waitingOn))
            }
        }
    }

    /// A card dragged to a column. Whether this person may move it is Beacon's to say.
    private func drop(_ id: Int, on state: String) -> Bool {
        guard let card = cards.first(where: { $0.id == id }), card.state != state else { return false }
        if state == "blocked" {
            blockingCard = card  // a blocked card says why
        } else {
            move(id, CardChange(state: state))
        }
        return true
    }

    private func move(_ id: Int, _ change: CardChange) {
        guard let client = session.client else { return }
        Task {
            do {
                let _: Card = try await client.send("PATCH", "/api/board/cards/\(id)", json: change)
                revision += 1
                await load()
            } catch APIError.loggedOut {
                session.forget()
            } catch {
                problem = error.localizedDescription
            }
        }
    }
    #else
    private var layout: some View {
        NavigationSplitView {
            List(selection: $selected) { Group {
                if let problem { Text(problem).foregroundStyle(.red) }
                // Not moving: first, whatever column they are in. Listed once, so selecting stays simple.
                let stuck = matching.filter { $0.stuck == true }
                if !stuck.isEmpty {
                    Section("Not moving") { ForEach(stuck) { card in CardRow(card: card, showState: true).tag(card.id) } }
                }
                ForEach(Board.states, id: \.self) { state in
                    let column = matching.filter { $0.state == state && $0.stuck != true }
                    if !column.isEmpty {
                        Section(state.capitalized) {
                            ForEach(column) { card in CardRow(card: card).tag(card.id) }
                        }
                    }
                }
                Toggle("Show done cards", isOn: $showDone)
            }.rowSurface(sidebar: true) }
            .overlay {
                if cards.isEmpty && problem == nil { ContentUnavailableView("No cards", systemImage: "rectangle.stack") }
            }
            .navigationTitle("Board")
            .searchable(text: $search, prompt: "Title, assignee or project")
            .toolbar {
                ToolbarItem { Button("Refresh", systemImage: "arrow.clockwise") { Task { await load() } }.keyboardShortcut("r") }
            }
            .refreshable { await load() }
            .beaconSurfaces()
        } detail: {
            Group {
                if let selected {
                    CardView(id: selected, onChange: { Task { await load() } }).id(selected)
                } else {
                    ContentUnavailableView("No card selected", systemImage: "rectangle.stack")
                }
            }
            .beaconSurfaces()
        }
    }
    #endif

    private var matching: [CardSummary] {
        let needle = search.trimmingCharacters(in: .whitespaces).lowercased()
        guard !needle.isEmpty else { return cards }
        return cards.filter { c in [c.title, c.assignee ?? "", c.project ?? ""].contains { $0.lowercased().contains(needle) } }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            cards = try await client.get("/api/board?include_done=\(showDone)")
            problem = nil
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            problem = error.localizedDescription
        }
    }
}

struct CardRow: View {
    let card: CardSummary
    var showState = false

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(card.title).lineLimit(2)
            if card.stuck == true { Text("STUCK").font(.caption.bold()).foregroundStyle(.red) }
            Text(["#\(card.id)", showState ? card.state : nil, card.assignee ?? "unassigned", card.project, card.blockedReason,
                  card.helpBy == nil ? nil : "help wanted",
                  card.blockedByCount.flatMap { $0 > 0 ? "after \($0) other\($0 == 1 ? "" : "s")" : nil }]
                .compactMap { $0 }.joined(separator: " · "))
                .font(.caption).foregroundStyle(.secondary)
        }
    }
}

#if os(macOS)
struct BoardColumn: View {
    let state: String
    let cards: [CardSummary]
    @Binding var selected: CardSummary.ID?
    let drop: (Int) -> Bool
    @State private var targeted = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(state.capitalized).font(.headline)
                Text(verbatim: "\(cards.count)").foregroundStyle(.secondary)
            }
            .padding(.horizontal, 4)
            ScrollView {
                LazyVStack(spacing: 8) {
                    ForEach(cards) { card in
                        Button { selected = card.id } label: { CardTile(card: card, selected: selected == card.id) }
                            .buttonStyle(.plain)
                            .draggable(Board.dragged(card.id))
                    }
                }
            }
        }
        .padding(8)
        .frame(maxHeight: .infinity, alignment: .top)
        .background(targeted ? AnyShapeStyle(.tint.opacity(0.12)) : AnyShapeStyle(.quinary), in: .rect(cornerRadius: 10))
        .dropDestination(for: String.self) { items, _ in
            guard let id = items.first.flatMap(Board.droppedCard) else { return false }
            return drop(id)
        } isTargeted: { targeted = $0 }
    }
}

struct CardTile: View {
    let card: CardSummary
    let selected: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(card.title).lineLimit(3).multilineTextAlignment(.leading)
            Text(["#\(card.id)", card.assignee ?? "unassigned", card.project].compactMap { $0 }.joined(separator: " · "))
                .font(.caption).foregroundStyle(.secondary).lineLimit(1)
            if let note { Text(note).font(.caption).foregroundStyle(.secondary).lineLimit(1) }
            // A word and a shape, not only the red edge.
            if card.stuck == true {
                Label("Not moving", systemImage: "exclamationmark.triangle.fill").font(.caption).foregroundStyle(.red)
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.background)
        .overlay(alignment: .leading) { if card.stuck == true { Rectangle().fill(.red).frame(width: 3) } }
        .clipShape(.rect(cornerRadius: 8))
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(selected ? AnyShapeStyle(.tint) : AnyShapeStyle(.separator),
                                                                lineWidth: selected ? 2 : 1))
        .contentShape(.rect)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private var note: String? {
        let parts = [card.blockedReason, card.waitingOn, card.helpBy == nil ? nil : "help wanted",
                     card.blockedByCount.flatMap { $0 > 0 ? "after \($0) other\($0 == 1 ? "" : "s")" : nil }].compactMap { $0 }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }
}
#endif

struct CardView: View {
    @Environment(Session.self) private var session
    let id: Int
    var revision = 0
    let onChange: () -> Void
    var onClose: (() -> Void)?

    @State private var card: Card?
    @State private var comment = ""
    @State private var blocking = false
    @State private var working = false
    @State private var problem: String?

    var body: some View {
        Form {
            if let onClose {
                HStack {
                    Text(verbatim: "Card #\(id)").foregroundStyle(.secondary)
                    Spacer()
                    Button("Close", systemImage: "xmark", action: onClose).labelStyle(.iconOnly).buttonStyle(.borderless)
                }
            }
            if let card {
                Section {
                    Text(card.title).font(.title3.weight(.semibold)).textSelection(.enabled)
                    if card.stuck == true {
                        Text("Stuck: reminders did not move it, or only a person can, and nothing has changed since.")
                            .font(.footnote).foregroundStyle(.red)
                    }
                    LabeledContent("Assignee", value: card.assignee ?? "unassigned")
                    if let project = card.project { LabeledContent("Project", value: project) }
                    LabeledContent("Made by", value: card.createdBy)
                    // A closure, not `set: move`: Swift 6.3 (Xcode 26, as on CI) crashes on the method reference.
                    if card.mayChange {
                        Picker("State", selection: Binding(get: { card.state }, set: { move(to: $0) })) {
                            ForEach(Board.states, id: \.self) { Text($0).tag($0) }
                        }
                        .disabled(working)
                    } else {
                        LabeledContent("State", value: card.state)
                        Text("Someone else's card in a project you take part in: you can read and comment.")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                    if let milestone = card.milestoneId { LabeledContent("Milestone", value: "#\(milestone)") }
                    if let asking = card.helpBy {
                        let roles = (card.helpRoles ?? []).joined(separator: ", ")
                        Fact("Help wanted", roles.isEmpty ? "asked by \(asking)" : "\(roles), asked by \(asking)")
                    }
                    if card.state == "blocked" {
                        Fact("Why", [card.blockedReason, card.waitingOn].compactMap { $0 }.joined(separator: ": "))
                    }
                    if let next = card.nextAction { Fact("Next action", next) }
                    if let done = card.doneWhen { Fact("Done when", done) }
                    DiscussButton(agent: card.assignee, draft: ChatCards.draft(card: card.id))
                }
                if let body = card.body, !body.isEmpty {
                    Section("Description") { Text(ChatCards.render(body)).textSelection(.enabled) }
                }
                if !card.sources.isEmpty {
                    Section("Links") { SourceLinks(card: card) }
                }
                Section("History") {
                    ForEach(card.events ?? []) { event in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: "\(event.author) · \(Date(timeIntervalSince1970: event.createdAt).formatted(date: .abbreviated, time: .shortened))")
                                .font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                            // What someone said stands out from what only happened.
                            Text(ChatCards.render(event.body ?? event.kind)).textSelection(.enabled)
                                .foregroundStyle(event.kind == "comment" || event.kind == "answer" ? .primary : .secondary)
                        }
                    }
                }
                Section {
                    WritingField("Comment", text: $comment).lineLimit(2...6)
                    Button("Add comment", action: addComment)
                        .disabled(working || comment.trimmingCharacters(in: .whitespaces).isEmpty)
                        .keyboardShortcut(.return, modifiers: .command)
                }
            } else if problem == nil {
                ProgressView()
            }
            if let problem { Section { Text(problem).foregroundStyle(.red) } }
        }
        .numberLinks()
        #if !os(macOS)  // a Mac's panel keeps the window's title, "Board"
        .navigationTitle("Card #\(id)")
        .inlineTitle()
        #endif
        .task(id: revision) { await load() }
        .keepsFresh(every: 30) { await load() }
        .refreshable { await load() }
        .sheet(isPresented: $blocking) {
            BlockedSheet { reason, waitingOn in change(CardChange(state: "blocked", blockedReason: reason, waitingOn: waitingOn)) }
        }
    }

    private func move(to state: String) {
        guard state != card?.state else { return }
        if state == "blocked" {
            blocking = true  // a blocked card says why
        } else {
            change(CardChange(state: state))
        }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            card = try await client.get("/api/board/cards/\(id)")
            problem = nil
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            problem = error.localizedDescription
        }
    }

    private func change(_ change: CardChange) {
        send { client in try await client.send("PATCH", "/api/board/cards/\(id)", json: change) }
    }

    private func addComment() {
        let text = comment.trimmingCharacters(in: .whitespacesAndNewlines)
        send(onSuccess: { comment = "" }) { client in
            try await client.send("POST", "/api/board/cards/\(id)/comments", json: ["text": text])
        }
    }

    /// Beacon answers a change with the card as it now is; its refusals (a rule of the board) show as they are.
    private func send(onSuccess: @escaping () -> Void = {}, _ request: @escaping (Client) async throws -> Card) {
        guard let client = session.client else { return }
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                card = try await request(client)
                onSuccess()
                onChange()
            } catch APIError.loggedOut {
                session.forget()
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}

struct BlockedSheet: View {
    @Environment(\.dismiss) private var dismiss
    let block: (String, String?) -> Void
    @State private var reason = "unclear"
    @State private var waitingOn = ""

    var body: some View {
        BeaconStack {
            Form {
                Picker("Why", selection: $reason) { ForEach(Board.blockedReasons, id: \.self) { Text($0).tag($0) } }
                    .pickerStyle(.segmented)
                if reason != "unclear" {
                    TextField(reason == "waiting" ? "Waiting on whom or what" : "What is missing (workflow:<id>)", text: $waitingOn)
                        .autocorrectionDisabled()
                }
            }
            .navigationTitle("Blocked")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Set") {
                        let on = waitingOn.trimmingCharacters(in: .whitespaces)
                        block(reason, reason == "unclear" || on.isEmpty ? nil : on)
                        dismiss()
                    }
                }
            }
        }
        .presentationDetents([.medium])
        #if os(macOS)
        .frame(minWidth: 420, minHeight: 200)
        #endif
    }
}
