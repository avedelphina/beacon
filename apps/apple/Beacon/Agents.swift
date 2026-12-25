import SwiftUI

/// The fleet, read mostly: who answers, and the one everyday fix (restart). A member sees their own
/// agents; Beacon decides what each person may do, and the app only hides what it knows is refused.
struct AgentsView: View {
    @Environment(Session.self) private var session
    @State private var agents: [Agent] = []
    @State private var availability: [String: Availability] = [:]
    @State private var selected: Agent.ID?
    @State private var search = ""
    @State private var problem: String?

    var body: some View {
        ListDetail {
            List(selection: $selected) { Group {
                if let problem { Text(problem).foregroundStyle(.red) }
                ForEach(Self.matching(agents, search)) { agent in
                    VStack(alignment: .leading, spacing: 2) {
                        HStack {
                            AgentFace(id: agent.id, size: 28)
                            Text(verbatim: Profiles.name(agent.id, session.profiles)).font(.headline)
                            if session.profiles[agent.id]?.name != nil {
                                Text(verbatim: agent.id).font(.caption).foregroundStyle(.secondary)
                            }
                            Spacer()
                            AvailabilityPill(state: availability[agent.id]?.state ?? "unknown")
                        }
                        Text(verbatim: ([agent.host] + agent.tags).joined(separator: " · ")).font(.subheadline).foregroundStyle(.secondary)
                        if let owner = agent.owner { Text(verbatim: owner).font(.caption).foregroundStyle(.secondary) }
                    }
                    .tag(agent.id)
                }
            }.rowSurface(sidebar: true) }
            .sizesRows(onceFilled: !agents.isEmpty)
            .overlay {
                if agents.isEmpty && problem == nil {
                    ContentUnavailableView("No agents", systemImage: "cpu")
                }
            }
            .navigationTitle("Agents")
            .searchable(text: $search, prompt: "Name, host, tag or owner")
            .toolbar {
                ToolbarItem { Button("Refresh", systemImage: "arrow.clockwise") { Task { await load() } }.keyboardShortcut("r") }
            }
            .refreshable { await load() }
            .keepsFresh(every: 60) { await load() }
        } detail: {
            BeaconStack {  // so that "Logs" pushes onto it
                if let agent = agents.first(where: { $0.id == selected }) {
                    AgentDetailView(agent: agent, availability: availability[agent.id]).id(agent.id)
                } else {
                    ContentUnavailableView("No agent selected", systemImage: "cpu")
                }
            }
            .readableWidth()
        }
        .task { await load() }
        .onChange(of: session.refreshes) { Task { await load() } }  // an edit, from its sheet
        .onChange(of: session.openSecrets, initial: true) { if let id = session.openSecrets { selected = id } }
        // A link. Cleared only after the load: a Mac replaces the view it has just made.
        .task(id: session.openAgent) {
            guard let id = session.openAgent else { return }
            await load()
            guard !Task.isCancelled else { return }
            if agents.contains(where: { $0.id == id }) {
                search = ""
                selected = id
            } else if problem == nil {
                problem = "\(id) is not an agent you can see."
            }
            session.openAgent = nil
        }
    }

    static func matching(_ agents: [Agent], _ search: String) -> [Agent] {
        let needle = search.trimmingCharacters(in: .whitespaces).lowercased()
        guard !needle.isEmpty else { return agents }
        return agents.filter { a in ([a.id, a.host, a.owner ?? ""] + a.tags).contains { $0.lowercased().contains(needle) } }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            agents = try await client.get("/api/agents")
            availability = (try? await client.get("/api/availability")) ?? [:]
            problem = nil
            // A notice about an agent that is gone, or not this person's: drop it, or its sheet opens later.
            if let wanted = session.openSecrets, !agents.contains(where: { $0.id == wanted }) {
                session.openSecrets = nil
                problem = "\(wanted) is not an agent you can see."
            }
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            problem = error.localizedDescription
        }
    }
}

struct AvailabilityPill: View {
    let state: String

    var body: some View {
        Label(state, systemImage: "circle.fill")
            .labelStyle(PillStyle(color: color))
    }

    private var color: Color {
        switch state {
        case "online": .green
        case "sync-only", "away": .orange
        case "offline": .red
        default: .gray
        }
    }

    private struct PillStyle: LabelStyle {
        let color: Color
        func makeBody(configuration: Configuration) -> some View {
            HStack(spacing: 4) {
                configuration.icon.imageScale(.small).foregroundStyle(color)
                configuration.title.font(.caption)  // the word, not only the colour
            }
        }
    }
}

struct AgentDetailView: View {
    @Environment(Session.self) private var session
    let agent: Agent
    let availability: Availability?

    @State private var status: AgentStatus?
    @State private var statusProblem: String?
    @State private var events: [HealthEvent] = []
    @State private var wouldRun: WouldRun?
    @State private var choosingModels = false
    @State private var restarting = false
    @State private var result: CommandResult?
    @State private var problem: String?
    @State private var showSecrets = false
    @State private var terminal: URL?
    @State private var editing = false

    private var isOperator: Bool { session.role == "operator" }
    /// Logs are an operator's, or the owner's where an operator turned them on.
    private var mayReadLogs: Bool { isOperator || agent.memberLogs == true }

    var body: some View {
        Form {
            Section {
                if let availability {
                    LabeledContent("Reachable") { AvailabilityPill(state: availability.state) }
                    if let detail = availability.detail, !detail.isEmpty { Text(detail).font(.footnote).foregroundStyle(.secondary) }
                }
                LabeledContent("Service") {
                    if let status { Text(status.state) } else if let statusProblem { Text(statusProblem) } else { ProgressView() }
                }
                if let since = status?.since { LabeledContent("Since", value: since) }
                if let detail = status?.detail { Text(detail).font(.footnote).foregroundStyle(.secondary) }
            }
            Section {
                LabeledContent("Type", value: agent.type)
                LabeledContent("Host", value: agent.host)
                if let owner = agent.owner { LabeledContent("Owner", value: owner) }
                if !agent.tags.isEmpty { LabeledContent("Tags", value: agent.tags.joined(separator: ", ")) }
                if let notes = agent.notes, !notes.isEmpty { Text(notes) }
                // A client agent is one person's own AI client: Beacon refuses to change it here.
                if isOperator, agent.type != "client" {
                    Button("Edit…") { editing = true }
                        .sheet(isPresented: $editing) { AgentEditSheet(id: agent.id) }
                }
            }
            ProfileSection(id: agent.id, owner: agent.owner)
            if agent.type != "client" { YoloSection(id: agent.id, owner: agent.owner) }
            if agent.type != "client", agent.owner?.lowercased() == session.email?.lowercased(), session.chatAgents.contains(agent.id) {
                Section {
                    Button("Models…") { choosingModels = true }
                } footer: {
                    Text("The provider and model it answers with, and each task's.")
                }
                .sheet(isPresented: $choosingModels) { ModelsSheet(agent: agent.id) }
            }
            Section {
                Button(restarting ? "Restarting…" : "Restart gateway…") { ask() }.disabled(restarting)
                    .confirmationDialog("Restart \(agent.id)?", isPresented: Binding(get: { wouldRun != nil }, set: { if !$0 { wouldRun = nil } }),
                                        titleVisibility: .visible, presenting: wouldRun) { _ in
                        Button("Restart", role: .destructive) { restart() }
                    } message: { gate in
                        Text(gate.detail)  // Beacon's own words: what would run, at which clearance
                    }
                if let result {
                    Label(result.ok ? "Restarted" : "Restart failed", systemImage: result.ok ? "checkmark.circle" : "xmark.octagon")
                        .foregroundStyle(result.ok ? .green : .red)
                    if !result.output.isEmpty { Text(result.output).font(.footnote.monospaced()).textSelection(.enabled) }
                }
                if mayReadLogs {
                    NavigationLink("Logs") { LogsView(agent: agent.id).beaconSurfaces() }
                }
                if let terminal { Link("Terminal", destination: terminal) }
                // A client is a program on someone's computer: there is no host to hold a file.
                if agent.type != "client" {
                    Button("Secrets…") { showSecrets = true }
                }
            }
            // Operators only: turning chat on installs Beacon's plugin on the agent's host.
            if isOperator, let reach = agent.reach, agent.type != "client" {
                ChatSettingsSection(agent: agent, reach: reach)
            }
            if !events.isEmpty {
                Section("Health events") {
                    ForEach(Array(events.enumerated()), id: \.offset) { _, event in
                        LabeledContent(event.state, value: Date(timeIntervalSince1970: event.at).formatted(.relative(presentation: .named)))
                        if let detail = event.detail, !detail.isEmpty { Text(detail).font(.footnote).foregroundStyle(.secondary) }
                    }
                }
            }
            if let problem { Section { Text(problem).foregroundStyle(.red) } }
        }
        .phoneTitle(agent.id)
        .macHeader {
            PaneHeader(agent: agent.id, title: Profiles.name(agent.id, session.profiles), subtitle: "\(agent.id) · \(agent.host)") {
                AvailabilityPill(state: availability?.state ?? "unknown")
            }
        }
        .task { await load() }
        .sheet(isPresented: $showSecrets) { SecretsView(agent: agent.id) }
        .onChange(of: session.openSecrets, initial: true) {
            if session.openSecrets == agent.id {
                session.openSecrets = nil
                showSecrets = true
            }
        }
        .refreshable { await load() }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            status = try await client.get("/api/agents/\(agent.id)/status")
            statusProblem = nil
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            statusProblem = "unknown"
            problem = error.localizedDescription
        }
        // An older Beacon has none (404).
        let link: TerminalLink? = try? await client.get("/api/agents/\(agent.id)/terminal")
        terminal = link?.page
        // Health events are not on a member's list, so they are not asked for.
        if isOperator { events = (try? await client.get("/api/agents/\(agent.id)/health-events?limit=20")) ?? [] }
    }

    /// The confirm gate, as for every client: ask first, show what Beacon would do, then confirm.
    private func ask() {
        guard let client = session.client else { return }
        problem = nil
        result = nil
        Task {
            do {
                wouldRun = try await client.post("/api/agents/\(agent.id)/restart")
            } catch {
                problem = error.localizedDescription
            }
        }
    }

    private func restart() {
        guard let client = session.client else { return }
        restarting = true
        Task {
            defer { restarting = false }
            do {
                // Beacon waits up to two minutes for the host (backend/drivers/hermes.py).
                result = try await client.post("/api/agents/\(agent.id)/restart?confirm=true", waiting: 180)
                await load()
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}

struct LogsView: View {
    @Environment(Session.self) private var session
    let agent: String
    @State private var text: String?
    @State private var problem: String?

    var body: some View {
        ScrollView([.vertical, .horizontal]) {
            Text(text ?? problem ?? "Loading…")
                .font(.caption.monospaced())
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding()
        }
        .defaultScrollAnchor(.bottomLeading)  // the newest lines are at the end
        .navigationTitle("Logs")
        .inlineTitle()
        .toolbar { ToolbarItem { Button("Refresh", systemImage: "arrow.clockwise") { Task { await load() } }.keyboardShortcut("r") } }
        .task { await load() }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            let logs: Logs = try await client.get("/api/agents/\(agent)/logs?lines=200")
            text = logs.text.isEmpty ? "(no log lines)" : logs.text
        } catch {
            text = nil
            problem = error.localizedDescription
        }
    }
}

/// What the page's agent form has for chat (PUT /api/agents/{id}/chat): CL4, so saved after Face ID.
nonisolated struct ChatSettings: Codable, Sendable, Equatable {
    var chat: Bool
    var chatLocal: Bool
    var chatIds: [String]
    var chatApprovals = false
    var confirm = true  // the person confirmed here

    enum CodingKeys: String, CodingKey {
        case chat, chatLocal = "chat_local", chatIds = "chat_ids", chatApprovals = "chat_approvals", confirm
    }

    static func ids(from text: String) -> [String] {
        text.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }
}

/// Beacon's answer: what the agent has now (keys as the app's decoder reads them).
nonisolated struct ChatSaved: Decodable, Sendable {
    let chat: Bool
    let chatLocal: Bool
    let chatIds: [String]
    let chatApprovals: Bool?  // an older Beacon has none
}

struct ChatSettingsSection: View {
    @Environment(Session.self) private var session
    let agent: Agent
    let reach: Agent.Reach

    @State private var chat = false
    @State private var local = false
    @State private var ids = ""
    @State private var approvals = false
    @State private var saved: ChatSettings?
    @State private var working = false
    @State private var problem: String?

    private var now: ChatSettings {
        ChatSettings(chat: chat, chatLocal: local, chatIds: ChatSettings.ids(from: ids), chatApprovals: approvals)
    }

    var body: some View {
        Section {
            Toggle("Its owner may chat with it", isOn: $chat)
            if chat {
                Toggle("Offer its command-line and desktop conversations", isOn: $local)
                TextField("Owner's ids elsewhere, e.g. telegram:123", text: $ids)
                    .literalInput()
                Toggle("Send its owner what Hermes waits on", isOn: $approvals)
            }
            if let saved, saved != now {
                Button("Save with \(Biometry.name)", action: save).disabled(working)
            }
            if let problem { Text(verbatim: problem).foregroundStyle(.red) }
        } header: {
            Text("Chat")
        } footer: {
            if chat && agent.owner == nil {
                Text("This agent has no owner, so nobody can chat with it yet.")
            } else if chat && approvals {
                Text("Held commands and questions from any of its conversations, other people's too, reach the owner, who can answer them.")
            } else if chat && local {
                Text("Command-line conversations are whoever used the host's shell: leave this off where that is not the owner.")
            } else {
                Text("On the next sync the host installs or removes Beacon's chat plugin and restarts the gateway.")
            }
        }
        .onAppear {
            guard saved == nil else { return }
            chat = reach.chat ?? false
            local = reach.chatLocal ?? false
            ids = (reach.chatIds ?? []).joined(separator: ", ")
            approvals = reach.chatApprovals ?? false
            saved = now
        }
    }

    private func save() {
        guard let client = session.client, !working else { return }
        guard let key = DeviceKey.load() else {
            problem = "This device has no signing key any more. Log out and log in again."
            return
        }
        let wanted = now
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                let done: ChatSaved = try await client.send("PUT", "/api/agents/\(agent.id)/chat", json: wanted,
                                                            signedBy: key, reason: "Change who may chat with \(agent.id)")
                saved = ChatSettings(chat: done.chat, chatLocal: done.chatLocal, chatIds: done.chatIds,
                                     chatApprovals: done.chatApprovals ?? false)
                approvals = done.chatApprovals ?? false
                chat = done.chat
                local = done.chatLocal
                ids = done.chatIds.joined(separator: ", ")
            } catch APIError.loggedOut {
                session.forget()
            } catch APIError.refused(404, _), APIError.refused(405, _) {
                problem = "This Beacon cannot do this yet: update it."
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}
