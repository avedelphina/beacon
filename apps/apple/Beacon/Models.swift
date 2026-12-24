import SwiftUI

// An agent's models, picked by its owner (backend/agent_models.py): the provider and default model,
// each task's, and in a conversation a model for that conversation only. The list is the agent's own,
// asked of it live, so it holds only what the agent has a key or a login for. A model typed by hand is
// taken too: a provider's list here is its curated one, not all it serves. Nothing is kept here.

nonisolated struct AgentModels: Decodable, Sendable {
    let provider: String
    let model: String
    let providers: [Provider]
    let tasks: [Job]
    let warning: String

    nonisolated struct Provider: Decodable, Sendable, Hashable, Identifiable {
        let slug: String
        let name: String
        let models: [String]
        let total: Int
        let login: Bool   // its login ran out: it is shown, not offered
        let tasks: Bool   // offered for a task too
        let chat: Bool    // its name fits in a `/model` message
        var id: String { slug }
    }

    /// An auxiliary task (or delegation) with a model of its own.
    nonisolated struct Job: Decodable, Sendable, Hashable, Identifiable {
        let task: String
        let name: String
        let about: String
        let provider: String
        let model: String
        let custom: Bool  // a custom endpoint, set on the host
        var id: String { task }
    }
}

nonisolated struct ModelChoice: Encodable, Sendable {
    let task: String
    let provider: String
    let model: String
    var confirm = true  // Save is the confirmation
}

nonisolated enum Models {
    static let reset = "/model reset"

    /// As Beacon checks it: the name goes into a command, so it never starts a flag or holds a space.
    static func isModel(_ name: String) -> Bool {
        name.wholeMatch(of: #/[A-Za-z0-9][A-Za-z0-9._:@/+-]{0,199}/#) != nil
    }

    /// For this conversation only: never --global, which is what the settings are for.
    static func command(model: String, provider: String) -> String {
        "/model \(model) --provider \(provider) --session"
    }

    static func path(_ agent: String) -> String {
        "/api/chat/agents/\(agent.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? agent)/models"
    }
}

/// A provider and a model of it. The model is typed, or picked from the provider's list.
private struct ProviderModel: View {
    let providers: [AgentModels.Provider]
    @Binding var provider: String
    @Binding var model: String
    let auto: Bool

    private var chosen: AgentModels.Provider? { providers.first { $0.slug == provider } }

    var body: some View {
        Picker("Provider", selection: $provider) {
            if auto { Text("Auto (Hermes picks)").tag("auto") }
            ForEach(providers) { p in
                Text(verbatim: p.login ? "\(p.name) (log in again on the host)" : p.name).tag(p.slug).disabled(p.login)
            }
            if !provider.isEmpty && provider != "auto" && chosen == nil {
                Text(verbatim: "\(provider) (no key or login now)").tag(provider)
            }
        }
        .onChange(of: provider) { old, _ in if !old.isEmpty { model = "" } }
        if provider != "auto" {
            HStack {
                TextField("Model", text: $model).literalInput()
                if let chosen, !chosen.models.isEmpty {
                    Menu {
                        ForEach(chosen.models, id: \.self) { name in Button(name) { model = name } }
                    } label: {
                        Label("Pick", systemImage: "list.bullet")
                    }
                    .fixedSize()
                }
            }
            if let chosen, chosen.total > chosen.models.count {
                Text("\(chosen.models.count) of \(chosen.total) listed; type another by its name.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }
}

/// One choice with its Save.
private struct ChoiceRow: View {
    let label: String
    let about: String
    let providers: [AgentModels.Provider]
    let auto: Bool
    let save: (String, String) -> Void

    @State private var provider: String
    @State private var model: String

    init(label: String, about: String, providers: [AgentModels.Provider], provider: String, model: String,
         auto: Bool, save: @escaping (String, String) -> Void) {
        self.label = label
        self.about = about
        self.providers = providers
        self.auto = auto
        self.save = save
        _provider = State(initialValue: provider)
        _model = State(initialValue: model)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                Text(verbatim: label).font(.headline)
                if !about.isEmpty { Text(verbatim: about).font(.caption).foregroundStyle(.secondary) }
            }
            ProviderModel(providers: providers, provider: $provider, model: $model, auto: auto)
            Button("Save") { save(provider, provider == "auto" ? "" : model.trimmingCharacters(in: .whitespaces)) }
                .disabled(provider.isEmpty || (provider != "auto" && !Models.isModel(model.trimmingCharacters(in: .whitespaces))))
        }
        .padding(.vertical, 4)
    }
}

/// The agent's models. With `send` (from a conversation) it also offers a model for that conversation.
struct ModelsSheet: View {
    @Environment(Session.self) private var session
    @Environment(\.dismiss) private var dismiss
    let agent: String
    var send: ((String) -> Void)? = nil

    @State private var list: AgentModels?
    @State private var problem: String?
    @State private var saved: String?
    @State private var working = false
    @State private var chatProvider = ""
    @State private var chatModel = ""

    var body: some View {
        NavigationStack {
            Form {
                if let problem { Text(verbatim: problem).foregroundStyle(.red) }
                if let saved { Text(verbatim: saved).foregroundStyle(.secondary) }
                if let list {
                    if let send {
                        Section {
                            ProviderModel(providers: list.providers.filter(\.chat), provider: $chatProvider, model: $chatModel, auto: false)
                            Button("Use here") {
                                send(Models.command(model: chatModel.trimmingCharacters(in: .whitespaces), provider: chatProvider))
                                dismiss()
                            }
                            .disabled(chatProvider.isEmpty || !Models.isModel(chatModel.trimmingCharacters(in: .whitespaces)))
                            Button("Back to the default") { send(Models.reset); dismiss() }
                        } header: {
                            Text("This conversation")
                        } footer: {
                            Text("Only this conversation; the agent's default stays as it is.")
                        }
                    }
                    Section {
                        ChoiceRow(label: "Main model", about: "What every new conversation starts with.", providers: list.providers,
                                  provider: list.provider, model: list.model, auto: false) { save("default", $0, $1) }
                    } header: {
                        Text("Default")
                    }
                    if !list.tasks.isEmpty {
                        Section {
                            ForEach(list.tasks) { job in
                                if job.custom {
                                    LabeledContent(job.name, value: "A custom endpoint, set on the host")
                                } else {
                                    ChoiceRow(label: job.name, about: job.about, providers: list.providers.filter(\.tasks),
                                              provider: job.provider, model: job.model, auto: true) { save(job.task, $0, $1) }
                                }
                            }
                        } header: {
                            Text("Tasks")
                        } footer: {
                            Text("Auto: Hermes picks, usually the main model or a cheap one of its provider.")
                        }
                    }
                } else if problem == nil {
                    ProgressView("Asking \(agent)…")
                }
            }
            .formStyle(.grouped)
            .disabled(working)
            .navigationTitle("Models")
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } } }
        }
        .sheetSize()
        .task { await load() }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            let found: AgentModels = try await inChat(client) { try await client.get(Models.path(agent)) }
            list = found
            chatProvider = found.providers.contains { $0.slug == found.provider && $0.chat } ? found.provider : ""
            chatModel = chatProvider.isEmpty ? "" : found.model
            problem = nil
        } catch {
            problem = error.localizedDescription
        }
    }

    private func save(_ task: String, _ provider: String, _ model: String) {
        guard let client = session.client else { return }
        working = true
        Task {
            defer { working = false }
            do {
                let found: AgentModels = try await inChat(client) {
                    try await client.send("PUT", Models.path(agent), json: ModelChoice(task: task, provider: provider, model: model))
                }
                list = found
                saved = found.warning.isEmpty ? (task == "default" ? "Saved: new conversations use it." : "Saved.") : found.warning
                problem = nil
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}
