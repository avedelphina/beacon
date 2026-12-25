import SwiftUI

/// The Agents tab, with the fleet, the hosts and the schedules beside it for an operator: the same agents, as
/// their hosts last reported them, and the jobs that act on them. A phone's tab bar is full, so this is
/// a switch inside the tab, not a tab.
struct AgentsTab: View {
    enum Mode: String, CaseIterable { case agents = "Agents", fleet = "Fleet", hosts = "Hosts", schedules = "Schedules" }
    @Environment(Session.self) private var session
    @State private var mode = Mode.agents

    var body: some View {
        VStack(spacing: 0) {
            if session.role == "operator" {
                Picker("Show", selection: $mode) {
                    ForEach(Mode.allCases, id: \.self) { Text($0.rawValue).tag($0) }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .padding(.horizontal)
                .padding(.vertical, 8)
            }
            switch mode {
            case .agents: AgentsView()
            case .fleet: FleetView()
            case .hosts: HostsView()
            case .schedules: SchedulesView()
            }
        }
        .background(Color.canvas)  // behind the switch, which is outside the views' own stacks
        // A tapped "has a secret for you" notice is about an agent, not the fleet.
        .onChange(of: session.openSecrets, initial: true) { if session.openSecrets != nil { mode = .agents } }
        .onChange(of: session.openAgent, initial: true) { if session.openAgent != nil { mode = .agents } }
        // The fleet is the operator's: a member's link to it shows their agents.
        .onChange(of: session.openFleet, initial: true) {
            if session.openFleet != nil {
                if session.role == "operator" { mode = .fleet } else { session.openFleet = nil }
            }
        }
    }
}

/// What each host's sync last reported, and where that differs from the record. No SSH, and nothing
/// to change from here: the actions come later.
struct FleetView: View {
    @Environment(Session.self) private var session
    @State private var rows: [FleetRow] = []
    @State private var selected: FleetRow.ID?
    @State private var attentionOnly = false
    @State private var problem: String?
    @State private var loaded = false

    private var flagged: [FleetRow] { rows.filter { !$0.attention.isEmpty } }
    private var shown: [FleetRow] { attentionOnly ? flagged : rows }

    var body: some View {
        ListDetail {
            List(selection: $selected) { Group {
                if let problem { Text(problem).foregroundStyle(.red) }
                Section {
                    ForEach(shown) { row in FleetRowView(row: row).tag(row.id) }
                } header: {
                    Text("\(flagged.count) of \(rows.count) need attention")
                }
            }.rowSurface(sidebar: true) }
            .sizesRows(onceFilled: !rows.isEmpty)
            .overlay {
                if shown.isEmpty && problem == nil && loaded {
                    ContentUnavailableView(attentionOnly ? "Nothing needs attention" : "Nothing to show", systemImage: "waveform.path.ecg")
                }
            }
            .navigationTitle("Fleet")
            .toolbar {
                ToolbarItem { Toggle("Needs attention only", systemImage: "exclamationmark.triangle", isOn: $attentionOnly) }
                ToolbarItem { Button("Refresh", systemImage: "arrow.clockwise") { Task { await load() } }.keyboardShortcut("r") }
            }
            .refreshable { await load() }
            .keepsFresh(every: 60) { await load() }
        } detail: {
            BeaconStack {
                if let row = rows.first(where: { $0.id == selected }) {
                    FleetDetailView(row: row).id(row.id)
                } else {
                    ContentUnavailableView("No agent selected", systemImage: "waveform.path.ecg")
                }
            }
            .readableWidth()
        }
        .task { await load() }
        // A link. Cleared only after the load: a Mac replaces the view it has just made.
        .task(id: session.openFleet) {
            guard let id = session.openFleet else { return }
            await load()
            guard !Task.isCancelled else { return }
            if rows.contains(where: { $0.id == id }) {
                attentionOnly = false
                selected = id
            } else if problem == nil {
                problem = "\(id) is not in the fleet view."
            }
            session.openFleet = nil
        }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            rows = try await client.get("/api/inventory")
            problem = nil
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            problem = error.localizedDescription
        }
        loaded = true
    }
}

/// The gateway's state in a word and a colour (the word is there for those who do not see the colour).
struct ServicePill: View {
    let state: String

    var body: some View {
        Label(state, systemImage: "circle.fill").labelStyle(PillStyle(color: color))
    }

    private var color: Color {
        switch state {
        case "active": .green
        case "failed", "crashlooping": .red
        case "starting", "stopping", "unreachable": .orange
        default: .gray
        }
    }

    private struct PillStyle: LabelStyle {
        let color: Color
        func makeBody(configuration: Configuration) -> some View {
            HStack(spacing: 4) {
                configuration.icon.imageScale(.small).foregroundStyle(color)
                configuration.title.font(.caption)
            }
        }
    }
}

struct FleetRowView: View {
    @Environment(Session.self) private var session
    let row: FleetRow

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack {
                AgentFace(id: row.id, size: 28)
                Text(verbatim: Profiles.name(row.id, session.profiles)).font(.headline)
                Spacer()
                ServicePill(state: row.state)
            }
            Text(verbatim: [row.host, row.hermes.map { "Hermes \($0)" }, "reported \(FleetText.ago(row.age))"]
                .compactMap { $0 }.joined(separator: " · "))
                .font(.subheadline).foregroundStyle(.secondary)
            ForEach(row.attention, id: \.self) { why in
                Label(why, systemImage: "exclamationmark.triangle.fill").font(.caption).foregroundStyle(.orange)
            }
        }
    }
}

struct FleetDetailView: View {
    @Environment(Session.self) private var session
    let row: FleetRow
    @State private var changes: [FleetChange]?
    @State private var problem: String?

    var body: some View {
        Form {
            Section("Needs attention") {
                if row.attention.isEmpty { Text("Nothing").foregroundStyle(.secondary) }
                ForEach(row.attention, id: \.self) { Label($0, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange) }
            }
            Section("Gateway") {
                LabeledContent("State") { ServicePill(state: row.state) }
                LabeledContent("Runs as", value: row.runtime ?? "unknown")
                LabeledContent("Host sync", value: row.sync)
                if let via = row.via { Text("Served by the gateway of \(via), which reports for it.").font(.footnote).foregroundStyle(.secondary) }
            }
            Section("Hermes") {
                LabeledContent("Version", value: row.hermes ?? "unknown")
                LabeledContent("Commit") { Text(verbatim: row.commit ?? "unknown").font(.body.monospaced()).textSelection(.enabled) }
                LabeledContent("Record", value: FleetText.record(row.drift))
            }
            Section("Compared with the record") {
                Text(verbatim: FleetText.drift(row.drift)).font(.footnote.monospaced()).textSelection(.enabled)
            }
            Section("Host") {
                LabeledContent("Disk free", value: FleetText.size(row.diskFreeMb))
                LabeledContent("Memory free", value: FleetText.size(row.memFreeMb))
                LabeledContent("Local backup", value: FleetText.backup(row.backupLocalAge))
                LabeledContent("Off-host backup", value: FleetText.backup(row.backupOffhostAge))
                LabeledContent("Reported", value: "\(FleetText.ago(row.age)) (\(row.freshness))")
            }
            Section("Plugins as last reported") {
                if let plugins = row.plugins {
                    if plugins.isEmpty { Text("none installed").foregroundStyle(.secondary) }
                    ForEach(plugins, id: \.name) { p in
                        LabeledContent(p.name, value: [p.version, p.status].filter { !$0.isEmpty }.joined(separator: " · "))
                    }
                } else {
                    Text("unknown").foregroundStyle(.secondary)
                }
            }
            Section("Changes, newest first") {
                if let changes {
                    if changes.isEmpty { Text("no change seen yet").foregroundStyle(.secondary) }
                    ForEach(Array(changes.enumerated()), id: \.offset) { _, c in
                        VStack(alignment: .leading) {
                            Text(verbatim: FleetText.change(c)).font(.footnote.monospaced())
                            Text(Date(timeIntervalSince1970: c.at).formatted(.relative(presentation: .named))).font(.caption).foregroundStyle(.secondary)
                        }
                    }
                } else if let problem {
                    Text(problem).foregroundStyle(.red)
                } else {
                    ProgressView()
                }
            }
        }
        .phoneTitle(row.id)
        .macHeader {
            PaneHeader(agent: row.id, title: Profiles.name(row.id, session.profiles), subtitle: "\(row.id) · \(row.host)") {
                ServicePill(state: row.state)
            }
        }
        .task { await load() }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            // A served profile has no history of its own: its gateway's is shown.
            let id = row.via ?? row.id
            changes = try await client.get("/api/agents/\(id)/inventory/changes")
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            problem = error.localizedDescription
        }
    }
}
