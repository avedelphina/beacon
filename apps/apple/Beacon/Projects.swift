import SwiftUI

// Projects (backend/projects.py): long-running work with an owner and a goal. The app reads them and
// does the two things that are handy from a phone, pausing one (the brake for agents going in circles)
// and saying where it stands. Creating projects, editing goals and milestones, and closing them stay
// in the web page.

nonisolated struct ProjectRights: Decodable, Sendable {
    let steer: Bool
    let goal: Bool?            // may change the goal and done-when
}

nonisolated struct ProjectSummary: Decodable, Identifiable, Sendable {
    let id: Int
    let name: String
    let owner: String?       // an agent, a person, or nil: the operators
    let state: String        // active, paused, done, abandoned
    let kind: String?        // project, or activity: ongoing work that is never done (an older Beacon sends none)
    let status: String?
    let cards: [String: Int]  // how many cards in each board state

    var isActivity: Bool { kind == "activity" }
}

nonisolated struct Milestone: Decodable, Identifiable, Sendable {
    let id: Int
    let title: String
    let doneWhen: String
    let due: String?
    let state: String        // open, done
    let evidence: Evidence?

    nonisolated struct Evidence: Decodable, Sendable {
        let links: [Card.Link]?
        let noneBecause: String?
    }
}

nonisolated struct ProjectEvent: Decodable, Identifiable, Sendable {
    let id: Int
    let author: String
    let kind: String
    let body: String
    let createdAt: Double
}

nonisolated struct Project: Decodable, Identifiable, Sendable {
    let id: Int
    let name: String
    let goal: String
    let doneWhen: String?
    let owner: String?
    let state: String
    let kind: String?
    let status: String?
    let statusAt: Double?
    let pausedBy: String?
    let links: [Card.Link]
    let milestones: [Milestone]
    let events: [ProjectEvent]
    let cardList: [CardSummary]
    let can: ProjectRights
    let mergedInto: Int?       // folded into that project

    var isClosed: Bool { state == "done" || state == "abandoned" }
    /// An activity never ends: it has a purpose and objectives, a weekly review, and is retired, not abandoned.
    var isActivity: Bool { kind == "activity" }
}

/// Only what is set is sent: an untouched goal would read as an attempt to set it.
nonisolated struct ProjectChange: Encodable, Sendable {
    var state: String?
    var status: String?
    var name: String?
    var goal: String?
    var doneWhen: String?
    var owner: String?         // "": the operators

    enum CodingKeys: String, CodingKey {
        case state, status, name, goal, owner
        case doneWhen = "done_when"
    }

    /// What differs from the project as it was loaded, of what was typed.
    static func edits(from old: Project, name: String, goal: String, doneWhen: String, owner: String, status: String) -> ProjectChange {
        func changed(_ typed: String, _ was: String?) -> String? {
            let typed = typed.trimmingCharacters(in: .whitespacesAndNewlines)
            return typed == (was ?? "") ? nil : typed
        }
        return ProjectChange(status: changed(status, old.status), name: changed(name, old.name), goal: changed(goal, old.goal),
                             doneWhen: changed(doneWhen, old.doneWhen), owner: changed(owner, old.owner))
    }

    var isEmpty: Bool { [state, status, name, goal, doneWhen, owner].allSatisfy { $0 == nil } }
}

nonisolated enum Projects {
    /// A state as people read it: an activity that is "abandoned" was retired.
    static func stateName(_ state: String, activity: Bool) -> String { activity && state == "abandoned" ? "retired" : state }

    /// "2 open · 3 done", from the count of cards in each state.
    static func progress(_ cards: [String: Int]) -> String {
        let done = cards["done"] ?? 0
        let open = cards.values.reduce(0, +) - done
        return open + done == 0 ? "no cards" : "\(open) open · \(done) done"
    }
}

struct ProjectsView: View {
    @Environment(Session.self) private var session
    @State private var projects: [ProjectSummary] = []
    @State private var selected: Int?
    @State private var showClosed = false
    @State private var problem: String?

    var body: some View {
        ListDetail {
            List(selection: $selected) { Group {
                if let problem { Text(verbatim: problem).foregroundStyle(.red) }
                ForEach(projects) { project in
                    VStack(alignment: .leading, spacing: 2) {
                        HStack {
                            Text(verbatim: project.name).font(.headline)
                            Spacer()
                            Text(Projects.stateName(project.state, activity: project.isActivity)).font(.caption)
                                .foregroundStyle(project.state == "paused" ? .orange : .secondary)
                        }
                        Text(verbatim: "\(project.isActivity ? "activity · " : "")\(project.owner ?? "operators") · \(Projects.progress(project.cards))")
                            .font(.subheadline).foregroundStyle(.secondary)
                        if let status = project.status { Text(verbatim: status).font(.caption).lineLimit(2) }
                    }
                    .tag(project.id)
                }
                Toggle("Show closed projects", isOn: $showClosed)
            }.rowSurface(sidebar: true) }
            .sizesRows(onceFilled: !projects.isEmpty)
            .overlay {
                if projects.isEmpty && problem == nil { ContentUnavailableView("No projects", systemImage: "flag") }
            }
            .navigationTitle("Projects")
            .toolbar {
                ToolbarItem { Button("Refresh", systemImage: "arrow.clockwise") { Task { await load() } }.keyboardShortcut("r") }
            }
            .refreshable { await load() }
        } detail: {
            BeaconStack {
                if let selected {
                    ProjectView(id: selected, onChange: { Task { await load() } }).id(selected)
                } else {
                    ContentUnavailableView("No project selected", systemImage: "flag")
                }
            }
            .readableWidth()
        }
        .task(id: showClosed) { await load() }
        .keepsFresh(every: 30) { await load() }
        // A tapped notification. The project is fetched by id, so a closed one opens too. Cleared only
        // after the load: a Mac replaces the view it has just made.
        .task(id: session.openProject) {
            guard let id = session.openProject else { return }
            await load()
            guard !Task.isCancelled else { return }
            selected = id
            session.openProject = nil
        }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            projects = try await client.get("/api/projects?include_closed=\(showClosed)")
            problem = nil
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            problem = error.localizedDescription
        }
    }
}

struct ProjectView: View {
    @Environment(Session.self) private var session
    let id: Int
    let onChange: () -> Void

    @State private var project: Project?
    @State private var status = ""
    @State private var noting = false
    @State private var editing = false
    @State private var merging = false
    @State private var confirmPause = false
    @State private var working = false
    @State private var problem: String?

    var body: some View {
        Form {
            if let project {
                Section {
                    #if !os(macOS)  // the header says it
                    Text(verbatim: project.name).font(.headline)
                    #endif
                    LabeledContent("Number") { Text(verbatim: "%\(project.id)").textSelection(.enabled) }
                    if project.isActivity { LabeledContent("Kind", value: "Activity: it never ends") }
                    LabeledContent("State", value: Projects.stateName(project.state, activity: project.isActivity))
                    LabeledContent("Owner", value: project.owner ?? "operators")
                    if project.state == "paused", let by = project.pausedBy { LabeledContent("Paused by", value: by) }
                    if project.can.steer && project.state == "active" {
                        Button("Pause project…", systemImage: "pause.circle") { confirmPause = true }.disabled(working)
                            .confirmationDialog("Pause this project?", isPresented: $confirmPause, titleVisibility: .visible) {
                                Button("Pause", role: .destructive) { change(ProjectChange(state: "paused")) }
                            } message: {
                                Text("Its agents are told to stop work on it. Only a person can restart a project a person paused.")
                            }
                    }
                    if project.can.steer && project.state == "paused" {
                        Button("Resume project", systemImage: "play.circle") { change(ProjectChange(state: "active")) }.disabled(working)
                    }
                    DiscussButton(agent: project.owner, draft: ChatCards.draft(project: project.id, activity: project.isActivity))
                    Button(project.can.steer ? "Add steering note…" : "Comment…", systemImage: "text.bubble") { noting = true }
                    if project.can.steer || project.can.goal == true {
                        Button("Edit or rename…", systemImage: "pencil") { editing = true }
                    }
                    if project.can.steer && project.mergedInto == nil {
                        Button("Merge into another project…", systemImage: "arrow.triangle.merge") { merging = true }
                    }
                    if let into = project.mergedInto {
                        Button("Merged into project %\(String(into)): open it", systemImage: "arrow.right.circle") { session.openProject = into }
                    }
                }
                Section(project.isActivity ? "Purpose" : "Goal") {
                    Text(project.goal.isEmpty ? AttributedString("None set") : ChatCards.render(project.goal)).textSelection(.enabled)
                    if !project.isActivity, let done = project.doneWhen, !done.isEmpty {
                        Fact("Done when", done)
                    }
                }
                Section {
                    if let current = project.status { Text(ChatCards.render(current)).textSelection(.enabled) }
                    if let at = project.statusAt {
                        Text(Date(timeIntervalSince1970: at).formatted(.relative(presentation: .named)))
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    if project.can.steer && !project.isClosed {
                        WritingField(project.isActivity ? "This week's review" : "New status", text: $status).lineLimit(1...5)
                        Button(project.isActivity ? "Post review" : "Post status") { change(ProjectChange(status: status.trimmingCharacters(in: .whitespacesAndNewlines))) }
                            .disabled(working || status.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                } header: {
                    Text(project.isActivity ? "Last review" : "Status")
                }
                if !project.milestones.isEmpty { milestones(project.milestones, activity: project.isActivity) }
                let links = SafeLinks.from(project.links.map { ($0.label ?? $0.url, $0.url) })
                if !links.isEmpty { Section("Links") { LinkList(links: links) } }
                if !project.cardList.isEmpty {
                    Section("Cards") {
                        ForEach(project.cardList) { card in
                            NavigationLink {
                                CardView(id: card.id, onChange: { Task { await load() } }).beaconSurfaces()
                            } label: {
                                VStack(alignment: .leading) {
                                    CardRow(card: card)
                                    Text(card.state).font(.caption2).foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                }
                Section("History") {
                    ForEach(project.events.reversed()) { event in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: "\(event.author) · \(Date(timeIntervalSince1970: event.createdAt).formatted(date: .abbreviated, time: .shortened))")
                                .font(.caption).foregroundStyle(.secondary)
                            if event.kind == "steer" { Text("Steering note").font(.caption.bold()).foregroundStyle(.orange) }
                            // A milestone line's "#1" is the milestone's number, not a card's.
                            Text(event.kind == "milestone" ? AgentText.render(event.body) : ChatCards.render(event.body)).textSelection(.enabled)
                        }
                    }
                }
            } else if problem == nil {
                ProgressView()
            }
            if let problem { Section { Text(verbatim: problem).foregroundStyle(.red) } }
        }
        .numberLinks()
        .sheet(isPresented: $noting) {
            if let project {
                ProjectNoteSheet(steering: project.can.steer) { text in
                    send(onSuccess: {}) { client in try await client.send("POST", "/api/projects/\(id)/comments", json: ["text": text]) }
                }
            }
        }
        .sheet(isPresented: $editing) {
            if let project { ProjectEditSheet(project: project) { change($0) } }
        }
        .sheet(isPresented: $merging) {
            if let project {
                ProjectMergeSheet(project: project) { into in
                    send(onSuccess: { session.openProject = into }) { client in
                        try await client.send("POST", "/api/projects/\(id)/merge", json: ["into": into])
                    }
                }
            }
        }
        .phoneTitle("Project")
        .macHeader {
            if let project {
                PaneHeader(title: project.name,
                           subtitle: "\(Projects.stateName(project.state, activity: project.isActivity)) · \(project.owner ?? "operators")")
            }
        }
        .task { await load() }
        .keepsFresh(every: 30) { await load() }
        .refreshable { await load() }
    }

    private func milestones(_ items: [Milestone], activity: Bool) -> some View {
        Section(activity ? "Objectives" : "Milestones") {
            ForEach(items) { milestone in
                VStack(alignment: .leading, spacing: 2) {
                    Label {
                        Text(verbatim: milestone.title)
                    } icon: {
                        Image(systemName: milestone.state == "done" ? "checkmark.circle.fill" : "circle")
                            .accessibilityLabel(milestone.state)
                    }
                    Text(verbatim: "\(activity ? "Met" : "Done") when: \(milestone.doneWhen)").font(.caption)
                    if let due = milestone.due { Text(verbatim: "Due \(due)").font(.caption).foregroundStyle(.secondary) }
                    if let evidence = milestone.evidence {
                        LinkList(links: SafeLinks.from((evidence.links ?? []).map { ($0.label ?? $0.url, $0.url) }))
                        if let why = evidence.noneBecause {
                            Text(verbatim: "No evidence, because: \(why)").font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            project = try await client.get("/api/projects/\(id)")
            problem = nil
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            problem = error.localizedDescription
        }
    }

    private func change(_ change: ProjectChange) {
        send(onSuccess: { status = "" }) { client in try await client.send("PATCH", "/api/projects/\(id)", json: change) }
    }

    /// Beacon answers a change with the project as it now is; who may do what is its rule, shown as it says it.
    private func send(onSuccess: @escaping () -> Void, _ request: @escaping (Client) async throws -> Project) {
        guard let client = session.client else { return }
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                project = try await request(client)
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

struct ProjectNoteSheet: View {
    @Environment(\.dismiss) private var dismiss
    let steering: Bool
    let send: (String) -> Void
    @State private var text = ""

    var body: some View {
        BeaconStack {
            Form {
                Section {
                    WritingField(steering ? "How the work should be done" : "Comment", text: $text).lineLimit(4...12)
                } footer: {
                    Text(steering ? "The project's owner and the agents with open cards in it are told, and it stays in the history."
                                  : "It goes into the history, and the owner is told.")
                }
            }
            .navigationTitle(steering ? "Steering note" : "Comment")
            .inlineTitle()
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Send") { send(text.trimmingCharacters(in: .whitespacesAndNewlines)); dismiss() }
                        .disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
        .sheetSize()
    }
}

struct ProjectEditSheet: View {
    @Environment(\.dismiss) private var dismiss
    let project: Project
    let save: (ProjectChange) -> Void
    @State private var name = ""
    @State private var goal = ""
    @State private var doneWhen = ""
    @State private var owner = ""
    @State private var status = ""
    // What the fields were filled from: if the project changes meanwhile, what you did not touch is not sent.
    @State private var original: Project?

    private var edits: ProjectChange {
        guard let original else { return ProjectChange() }
        return ProjectChange.edits(from: original, name: name, goal: goal, doneWhen: doneWhen, owner: owner, status: status)
    }

    var body: some View {
        BeaconStack {
            Form {
                Section("Name") { TextField("Name", text: $name).labelsHidden().disabled(!project.can.steer) }
                Section(project.isActivity ? "Purpose" : "Goal") {
                    WritingField(project.isActivity ? "Purpose" : "Goal", text: $goal).lineLimit(2...8).disabled(project.can.goal != true)
                }
                // An activity has none: it does not end.
                if !project.isActivity {
                    Section("Done when") { WritingField("Done when", text: $doneWhen).lineLimit(1...6).disabled(project.can.goal != true) }
                }
                Section {
                    TextField("Owner", text: $owner).labelsHidden().autocorrectionDisabled().disabled(!project.can.steer)
                } header: {
                    Text("Owner")
                } footer: {
                    Text("An agent's id or a person's email. Empty: the operators.")
                }
                Section(project.isActivity ? "Review" : "Status") { WritingField("Status", text: $status).lineLimit(1...6).disabled(!project.can.steer) }
            }
            .navigationTitle(project.isActivity ? "Edit activity" : "Edit project")
            .inlineTitle()
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") { save(edits); dismiss() }
                        .disabled(edits.isEmpty || name.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
        }
        .sheetSize()
        .onAppear {
            guard original == nil else { return }
            original = project
            name = project.name
            goal = project.goal
            doneWhen = project.doneWhen ?? ""
            owner = project.owner ?? ""
            status = project.status ?? ""
        }
    }
}

/// Which project this one is folded into. Beacon says no if you do not steer both.
struct ProjectMergeSheet: View {
    @Environment(Session.self) private var session
    @Environment(\.dismiss) private var dismiss
    let project: Project
    let merge: (Int) -> Void
    @State private var others: [ProjectSummary] = []
    @State private var chosen: ProjectSummary?
    @State private var search = ""
    @State private var problem: String?

    var body: some View {
        BeaconStack {
            List { Group {
                if let problem { Text(verbatim: problem).foregroundStyle(.red) }
                Section("The project that stays") {
                    ForEach(others.filter { search.isEmpty || $0.name.localizedCaseInsensitiveContains(search) }) { other in
                        Button { chosen = other } label: {
                            HStack {
                                Text(verbatim: other.name)
                                Spacer()
                                Text(Projects.progress(other.cards)).font(.caption).foregroundStyle(.secondary)
                            }
                            .contentShape(.rect)
                        }
                        .tint(.primary).rowButton()
                    }
                }
            }.rowSurface() }
            .searchable(text: $search)
            .navigationTitle("Merge “\(project.name)” into")
            .inlineTitle()
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } } }
            .confirmationDialog("Merge into “\(chosen?.name ?? "")”?",
                                isPresented: Binding(get: { chosen != nil }, set: { if !$0 { chosen = nil } }), titleVisibility: .visible) {
                Button("Merge", role: .destructive) {
                    if let chosen { merge(chosen.id); dismiss() }
                }
            } message: {
                Text("The cards and milestones of “\(project.name)” move there, and it is closed with its history.")
            }
        }
        .sheetSize()
        .task {
            do {
                let all: [ProjectSummary] = try await session.client?.get("/api/projects") ?? []
                others = all.filter { $0.id != project.id }.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}
