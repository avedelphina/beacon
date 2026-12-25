import SwiftUI

/// What the host form edits. As with an agent, the record stays a dictionary: what a newer Beacon
/// adds to a host is sent back as read.
struct HostEdits {
    var id = ""
    var address = ""
    var tags = ""
    var terminalNode = ""
    var ssh = true
    var user = ""
    var port = "22"
    /// ssh needs exactly one of a key or an ssh_config file (Teleport's tbot writes one).
    var usesConfigFile = false
    var key = ""
    var configFile = ""

    init() {}

    init(_ record: [String: Any]) {
        id = record["id"] as? String ?? ""
        address = record["address"] as? String ?? ""
        tags = (record["tags"] as? [String] ?? []).joined(separator: ", ")
        terminalNode = record["terminal_node"] as? String ?? ""
        if let found = record["ssh"] as? [String: Any] {
            user = found["user"] as? String ?? ""
            port = String(found["port"] as? Int ?? 22)
            key = found["key"] as? String ?? ""
            configFile = found["config_file"] as? String ?? ""
            usesConfigFile = !configFile.isEmpty
        } else {
            ssh = false
        }
    }

    func record(applying original: [String: Any]) throws -> [String: Any] {
        guard !id.trimmed.isEmpty else { throw EditError("The host needs an id.") }
        guard !address.trimmed.isEmpty else { throw EditError("The host needs an address.") }
        var out = original
        out["id"] = id.trimmed
        out["address"] = address.trimmed
        out["tags"] = tags.commaList
        out["terminal_node"] = terminalNode.orNull
        if ssh {
            guard !user.trimmed.isEmpty else { throw EditError("Beacon needs the user to log in as, or turn SSH off.") }
            guard let number = Int(port.trimmed), (1...65535).contains(number) else { throw EditError("The SSH port is a number.") }
            let chosen = (usesConfigFile ? configFile : key).trimmed
            guard !chosen.isEmpty else { throw EditError(usesConfigFile ? "Name the ssh_config file." : "Name the key file.") }
            var found = original["ssh"] as? [String: Any] ?? [:]
            found["user"] = user.trimmed
            found["port"] = number
            found["key"] = usesConfigFile ? NSNull() : chosen
            found["config_file"] = usesConfigFile ? chosen : NSNull()
            out["ssh"] = found
        } else {
            out["ssh"] = NSNull()
        }
        return out
    }
}

/// The hosts Beacon knows, for an operator: where agents run, and how Beacon reaches the machine.
/// An agent that moved needs its new host here before its record can name it.
struct HostsView: View {
    @Environment(Session.self) private var session
    @State private var hosts: [[String: Any]] = []
    @State private var agentCounts: [String: Int] = [:]
    @State private var problem: String?
    @State private var loaded = false
    @State private var editing: HostTarget?

    struct HostTarget: Identifiable {
        let id: String
        let record: [String: Any]?
    }

    var body: some View {
        BeaconStack {
            List { Group {
                if let problem { Text(verbatim: problem).foregroundStyle(.red) }
                ForEach(hosts, id: \.id) { host in
                    Button { editing = HostTarget(id: host.id, record: host) } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            HStack {
                                Text(verbatim: host.id).font(.headline)
                                Spacer()
                                Text(host["ssh"] is [String: Any] ? "SSH" : "A2A only").font(.caption).foregroundStyle(.secondary)
                            }
                            Text(verbatim: host["address"] as? String ?? "").font(.subheadline).foregroundStyle(.secondary)
                            let tags = host["tags"] as? [String] ?? []
                            let count = agentCounts[host.id] ?? 0
                            Text(verbatim: ([count == 1 ? "1 agent" : "\(count) agents"] + tags).joined(separator: " · "))
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                    .buttonStyle(.plain)
                }
            }.rowSurface() }
            .overlay {
                if hosts.isEmpty && problem == nil && loaded {
                    ContentUnavailableView("No hosts yet", systemImage: "server.rack",
                                           description: Text("Add the machines agents run on."))
                }
            }
            .navigationTitle("Hosts")
            .inlineTitle()
            .toolbar {
                ToolbarItem { Button("Add host", systemImage: "plus") { editing = HostTarget(id: "new", record: nil) } }
                ToolbarItem { Button("Refresh", systemImage: "arrow.clockwise") { Task { await load() } }.keyboardShortcut("r") }
            }
            .refreshable { await load() }
            .keepsFresh(every: 60) { await load() }
            .task { await load() }
            .onChange(of: session.refreshes) { Task { await load() } }
            .sheet(item: $editing) { target in HostSheet(record: target.record) }
        }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            let found = try JSONSerialization.jsonObject(with: try await client.data("/api/hosts")) as? [[String: Any]] ?? []
            hosts = found.sorted { ($0["id"] as? String ?? "") < ($1["id"] as? String ?? "") }
            let agents: [Agent] = try await client.get("/api/agents")
            agentCounts = Dictionary(grouping: agents, by: \.host).mapValues(\.count)
            problem = nil
            loaded = true
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            problem = error.localizedDescription
            loaded = true
        }
    }
}

private extension Dictionary where Key == String, Value == Any {
    var id: String { self["id"] as? String ?? "" }
}

/// One host's form. A new host names its id here; an existing one keeps it.
struct HostSheet: View {
    @Environment(Session.self) private var session
    @Environment(\.dismiss) private var dismiss
    let record: [String: Any]?

    @State private var edits = HostEdits()
    @State private var started = false
    @State private var problem: String?
    @State private var working = false
    @State private var asking = false

    private var isNew: Bool { record == nil }

    var body: some View {
        NavigationStack {
            Form {
                if let problem { Text(verbatim: problem).foregroundStyle(.red) }
                Section {
                    if isNew { TextField("Id", text: $edits.id).literalInput() } else { LabeledContent("Id", value: edits.id) }
                    TextField("Address", text: $edits.address).addressInput()
                    TextField("Tags, separated by commas", text: $edits.tags).literalInput()
                    TextField("Terminal node", text: $edits.terminalNode).literalInput()
                } footer: {
                    Text("The address is what Beacon connects to: a name or an IP. The terminal node is the host's id in the browser terminal, if it has one.")
                }
                Section {
                    Toggle("Beacon logs in over SSH", isOn: $edits.ssh)
                    if edits.ssh {
                        TextField("User", text: $edits.user).literalInput()
                        TextField("Port", text: $edits.port)
                        Picker("Login with", selection: $edits.usesConfigFile) {
                            Text("Key file").tag(false)
                            Text("ssh_config file").tag(true)
                        }
                        if edits.usesConfigFile {
                            TextField("ssh_config path", text: $edits.configFile).literalInput()
                        } else {
                            TextField("Key path", text: $edits.key).literalInput()
                        }
                    }
                } header: {
                    Text("SSH")
                } footer: {
                    Text(edits.ssh ? "Paths are on the machine Beacon runs on. Host keys are checked strictly."
                         : "Without SSH Beacon only talks to this host's agents over A2A; restart, logs and deploy are refused.")
                }
                if !isNew {
                    Section {
                        Button("Delete host…", role: .destructive) { asking = true }
                    }
                }
            }
            .formStyle(.grouped)
            .navigationTitle(isNew ? "New host" : edits.id)
            .inlineTitle()
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(working ? "Saving…" : "Save") { save() }.disabled(working)
                }
            }
            .confirmationDialog("Delete \(edits.id)?", isPresented: $asking, titleVisibility: .visible) {
                Button("Delete", role: .destructive) { delete() }
            } message: {
                Text("Only the record goes; the machine is not touched. Beacon refuses while an agent still names it.")
            }
        }
        .sheetSize()
        .onAppear {
            guard !started else { return }
            started = true
            if let record { edits = HostEdits(record) }
        }
    }

    private func save() {
        guard let client = session.client, !working else { return }
        let body: Data
        do {
            body = try JSONSerialization.data(withJSONObject: try edits.record(applying: record ?? [:]))
        } catch {
            problem = error.localizedDescription
            return
        }
        run { let _: Empty = try await client.send("PUT", "/api/hosts/\(edits.id.trimmed)", body: body) }
    }

    private func delete() {
        guard let client = session.client, !working else { return }
        run { let _: Empty = try await client.send("DELETE", "/api/hosts/\(edits.id)", body: nil) }
    }

    private func run(_ action: @escaping () async throws -> Void) {
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                try await action()
                session.refreshes += 1
                dismiss()
            } catch APIError.loggedOut {
                session.forget()
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}
