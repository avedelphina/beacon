import SwiftUI

/// Why a form's input cannot be sent: said in the form, in words.
struct EditError: LocalizedError {
    let text: String
    init(_ text: String) { self.text = text }
    var errorDescription: String? { text }
}

extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
    /// "a, b" as ["a", "b"]: the way a form takes tags and template names.
    var commaList: [String] { split(separator: ",").map { String($0).trimmed }.filter { !$0.isEmpty } }
    /// An empty field clears an optional value on Beacon's side: null, not "".
    var orNull: Any { trimmed.isEmpty ? NSNull() : trimmed }
}

/// What the agent form edits, and how it goes back into the record. The record stays a dictionary,
/// as on the web page: what this app does not show (chat and board switches, capabilities, what a
/// newer Beacon adds) is sent back as it was read, never dropped.
struct AgentEdits {
    var host = ""
    var profile = ""
    var owner = ""
    var notes = ""
    var tags = ""
    var templates = ""
    var endpoint = ""
    var network = ""
    var bind = ""
    var memberLogs = false
    var desired = "{}"

    init() {}

    init(_ record: [String: Any]) {
        host = record["host"] as? String ?? ""
        profile = record["profile"] as? String ?? ""
        owner = record["owner"] as? String ?? ""
        notes = record["notes"] as? String ?? ""
        tags = (record["tags"] as? [String] ?? []).joined(separator: ", ")
        templates = (record["templates"] as? [String] ?? []).joined(separator: ", ")
        if let reach = record["reach"] as? [String: Any] {
            endpoint = reach["endpoint"] as? String ?? ""
            network = reach["network"] as? String ?? ""
            bind = reach["bind"] as? String ?? ""
        }
        memberLogs = record["member_logs"] as? Bool ?? false
        let wanted = record["desired"] as? [String: Any] ?? [:]
        if let data = try? JSONSerialization.data(withJSONObject: wanted, options: [.prettyPrinted, .sortedKeys]) {
            desired = String(decoding: data, as: UTF8.self)
        }
    }

    /// An empty endpoint takes the agent out of the mesh, as on the web page: the reach record goes with it.
    var leavesMesh: Bool { endpoint.trimmed.isEmpty }

    func record(applying original: [String: Any]) throws -> [String: Any] {
        guard !host.trimmed.isEmpty else { throw EditError("The host is needed: pick the one the agent runs on.") }
        guard let wanted = try? JSONSerialization.jsonObject(with: Data(desired.utf8)) as? [String: Any] else {
            throw EditError("The desired config must be a JSON object, like {\"model\": {…}}.")
        }
        var out = original
        out["host"] = host.trimmed
        out["profile"] = profile.orNull
        out["owner"] = owner.orNull
        out["notes"] = notes.orNull
        out["tags"] = tags.commaList
        out["templates"] = templates.commaList
        out["desired"] = wanted
        // Only when changed: an agent with none stays as it was, not "off".
        if memberLogs != (original["member_logs"] as? Bool ?? false) { out["member_logs"] = memberLogs }
        let had = original["reach"] as? [String: Any]
        if leavesMesh {
            if had != nil { out["reach"] = NSNull() }
        } else {
            var reach = had ?? [:]
            reach["endpoint"] = endpoint.trimmed
            reach["network"] = network.orNull
            reach["bind"] = bind.orNull
            out["reach"] = reach
        }
        return out
    }
}

/// An operator's edit of one agent's record: where it runs and how it is reached. The web page's form,
/// for a migration or a new address. Beacon asks for Face ID or Touch ID only when who may reach the
/// agent changes (owner, tags); the app first tries without, as the web page does.
struct AgentEditSheet: View {
    @Environment(Session.self) private var session
    @Environment(\.dismiss) private var dismiss
    let id: String

    @State private var original: [String: Any]?
    @State private var hosts: [String] = []
    @State private var edits = AgentEdits()
    @State private var problem: String?
    @State private var working = false

    var body: some View {
        NavigationStack {
            Form {
                if let problem { Text(verbatim: problem).foregroundStyle(.red) }
                if original != nil {
                    Section {
                        LabeledContent("Agent", value: id)
                        if hosts.isEmpty {
                            TextField("Host", text: $edits.host).literalInput()
                        } else {
                            Picker("Host", selection: $edits.host) {
                                ForEach(hosts.contains(edits.host) ? hosts : [edits.host] + hosts, id: \.self) { Text(verbatim: $0).tag($0) }
                            }
                        }
                        TextField("Profile", text: $edits.profile).literalInput()
                    } header: {
                        Text("Where it runs")
                    } footer: {
                        Text("The host is one Beacon knows (the Hosts list). Moving an agent here changes the record; the new host runs it after you enroll it there.")
                    }
                    Section {
                        TextField("Endpoint", text: $edits.endpoint).addressInput()
                        TextField("Network", text: $edits.network).literalInput()
                        TextField("Listens on", text: $edits.bind).literalInput()
                    } header: {
                        Text("Reach")
                    } footer: {
                        if edits.leavesMesh, original?["reach"] is [String: Any] {
                            Text("Empty endpoint: the agent leaves the mesh, and its chat and board settings go with it.")
                                .foregroundStyle(.orange)
                        } else {
                            Text("Where other agents and Beacon call it (its A2A address). Network groups agents that call each other directly; listens on is host:port.")
                        }
                    }
                    Section("Details") {
                        TextField("Owner (an email)", text: $edits.owner).literalInput()
                        TextField("Tags, separated by commas", text: $edits.tags).literalInput()
                        TextField("Templates, separated by commas", text: $edits.templates).literalInput()
                        Toggle("Its owner may read its logs", isOn: $edits.memberLogs)
                        TextField("Notes", text: $edits.notes, axis: .vertical)
                    }
                    Section {
                        TextEditor(text: $edits.desired)
                            .font(.system(.footnote, design: .monospaced))
                            .literalInput()
                            .frame(minHeight: 160)
                    } header: {
                        Text("Desired config (JSON)")
                    } footer: {
                        Text("What the agent should be, on top of its templates. Changing it does not reach the host until a config push.")
                    }
                } else if problem == nil {
                    ProgressView()
                }
            }
            .formStyle(.grouped)
            .navigationTitle("Edit \(id)")
            .inlineTitle()
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(working ? "Saving…" : "Save") { save() }.disabled(original == nil || working)
                }
            }
        }
        .sheetSize()
        .task { await load() }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            // The list, not the agent's own route: that one resolves its templates, and fails for a deleted one.
            let list = try JSONSerialization.jsonObject(with: try await client.data("/api/agents")) as? [[String: Any]] ?? []
            guard let record = list.first(where: { $0["id"] as? String == id }) else {
                problem = "Beacon does not list \(id) any more."
                return
            }
            original = record
            edits = AgentEdits(record)
            let found = (try? JSONSerialization.jsonObject(with: try await client.data("/api/hosts"))) as? [[String: Any]] ?? []
            hosts = found.compactMap { $0["id"] as? String }
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            problem = error.localizedDescription
        }
    }

    private func save() {
        guard let client = session.client, let original, !working else { return }
        let body: Data
        do {
            body = try JSONSerialization.data(withJSONObject: try edits.record(applying: original))
        } catch {
            problem = error.localizedDescription
            return
        }
        let path = "/api/agents/\(id)"
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                do {
                    let _: Empty = try await client.send("PUT", path, body: body)
                } catch APIError.refused(403, let why) where why.localizedCaseInsensitiveContains("ID") {
                    // Who may reach the agent changed: Beacon wants the device key, behind Face ID or Touch ID.
                    guard let key = DeviceKey.load() else {
                        problem = "This device has no signing key any more. Log out and log in again."
                        return
                    }
                    let _: Empty = try await client.send("PUT", path, body: body, signedBy: key, reason: "Change who may reach \(id)")
                }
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
