import SwiftUI

// Chat with an agent you own (backend/chat.py, docs/chat-plan.md): plain conversations. It opens by
// itself, never with Face ID (the device's quiet key); Beacon keeps it open for 15 minutes from the
// last use. Nothing is kept on the phone, and
// nothing said here is an approval of anything.

nonisolated struct ChatAgent: Decodable, Identifiable, Sendable, Hashable {
    let id: String
    let connectedAt: Double?   // when its plugin last asked Beacon; nil: never
    var guest: Bool? = nil     // someone else's agent an operator talks with as a guest (an older Beacon: nil)
    var helpUntil: Double? = nil

    /// The plugin asks every half minute or so.
    func isConnected(now: Double = Date().timeIntervalSince1970) -> Bool {
        connectedAt.map { now - $0 < 90 } ?? false
    }
}

nonisolated struct ChatThread: Decodable, Identifiable, Sendable, Hashable {
    let id: Int
    let agent: String
    let title: String
    let origin: String         // app, home (scheduled results and what the agent sends on its own)
    let updatedAt: Double
    let unread: Int
    let last: String
    let pinned: Bool?          // an older Beacon: nil
    var guest: String? = nil   // a guest conversation: the operator's email (an older Beacon: nil)
    var helpUntil: Double? = nil  // while its owner lets the operator help: when that ends
    var match: String? = nil   // a search result: the words around the hit
}

nonisolated struct HelpHours: Encodable, Sendable { let hours: Int }
nonisolated struct HelpGranted: Decodable, Sendable { let helpUntil: Double? }

nonisolated struct ThreadChange: Encodable, Sendable {
    var title: String?
    var pinned: Bool?
}

nonisolated struct ChatMessage: Decodable, Identifiable, Sendable, Hashable {
    let id: Int
    let sender: String         // owner, agent
    let text: String
    let state: String          // queued, delivered, cancelled, expired
    let replyTo: Int?
    let createdAt: Double
    let final: Bool            // false while the answer is still being written
    let kind: String?          // "activity": the agent's tool calls, one per line (an older Beacon: nil)

    let file: ChatFile?
    /// An agent's message: who, when it is not the conversation's own agent. Yours: whom you named with "@".
    let agent: String?

    var fromOwner: Bool { sender == "owner" }
    var isActivity: Bool { kind == "activity" }
}

nonisolated struct ChatAnswer: Decodable, Sendable {
    let thread: ChatThread
    let messages: [ChatMessage]
    let rev: Int
}

nonisolated struct ChatSend: Encodable, Sendable {
    var agent: String? = nil
    let text: String
    var replyTo: Int? = nil
    enum CodingKeys: String, CodingKey { case agent, text, replyTo = "reply_to" }
}

nonisolated enum Chat {
    /// A long poll waits up to 25 s on Beacon; give it room.
    static let pollTimeout: TimeInterval = 40

    /// The search request. Encoded by hand: a "+" left in a query would arrive as a space.
    static func searchPath(_ words: String) -> String {
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-._~")
        return "/api/chat/search?guests=true&q=" + (words.addingPercentEncoding(withAllowedCharacters: allowed) ?? "")
    }

    /// The agents to offer while an "@name" is being typed at the end of `text`: by id, or by the
    /// name they go by. What gets written is the id.
    static func suggestions(_ text: String, agents: [String], profiles: [String: Profile] = [:]) -> [String] {
        guard let at = text.lastIndex(of: "@"), at == text.startIndex || text[text.index(before: at)].isWhitespace else { return [] }
        let typed = text[text.index(after: at)...]
        guard !typed.contains(where: \.isWhitespace) else { return [] }
        return agents.filter {
            ($0.lowercased().hasPrefix(typed.lowercased())
                || profiles[$0]?.name?.lowercased().hasPrefix(typed.lowercased()) == true) && $0 != String(typed)
        }
    }

    static func completing(_ text: String, with agent: String) -> String {
        guard let at = text.lastIndex(of: "@") else { return text }
        return text[...at] + agent + " "
    }

    /// Changed and new messages, in order.
    static func merge(_ known: [ChatMessage], _ changed: [ChatMessage]) -> [ChatMessage] {
        var byID = Dictionary(uniqueKeysWithValues: known.map { ($0.id, $0) })
        for message in changed { byID[message.id] = message }
        return byID.values.sorted { $0.id < $1.id }
    }

    /// Hermes asks before a dangerous command and waits. Its prompt also offers "always", which
    /// Beacon refuses, so the app offers its own two buttons while the prompt is the latest thing said.
    static func awaitsApproval(_ messages: [ChatMessage]) -> Bool {
        guard let latest = messages.last(where: { !$0.isActivity }), !latest.fromOwner else { return false }
        return latest.text.contains("requires approval") && latest.text.contains("/approve")
    }
}

/// The agent's other conversations (listed by the agent itself; Beacon keeps none of it).
nonisolated struct ChatSessions: Decodable, Sendable {
    let sessions: [ChatSession]
    let hints: [String]        // "platform:user id" of the agent's home chat there, if it is not shown
}

nonisolated struct ChatSession: Decodable, Identifiable, Sendable, Hashable {
    let id: String
    let source: String         // cli, desktop, telegram, …
    let title: String
    let preview: String
    let updatedAt: Double?

    var name: String { title.isEmpty ? (preview.isEmpty ? id : preview) : title }
    /// Where it was said, as a person names it.
    var platform: String { Self.platforms[source] ?? source.prefix(1).uppercased() + source.dropFirst() }

    static let platforms = ["cli": "Terminal", "tui": "Terminal", "local": "Terminal", "oneshot": "Terminal",
                            "desktop": "Desktop", "telegram": "Telegram", "deltachat": "Delta Chat", "discord": "Discord",
                            "slack": "Slack", "whatsapp": "WhatsApp", "signal": "Signal", "matrix": "Matrix",
                            "email": "Email", "sms": "SMS"]
}

/// One agent's answer to GET /api/chat/elsewhere: its other conversations, or why there are none to show.
nonisolated struct ElsewhereAgent: Decodable, Sendable {
    let agent: String
    let sessions: [ChatSession]
    let problem: String?

    /// Every agent's conversations by platform, the most recent platform and conversation first.
    static func groups(_ answer: [ElsewhereAgent]) -> [(platform: String, rows: [SessionTarget])] {
        let rows = answer.flatMap { a in a.sessions.map { SessionTarget(agent: a.agent, session: $0) } }
            .sorted { ($0.session.updatedAt ?? 0) > ($1.session.updatedAt ?? 0) }
        var order: [String] = [], by: [String: [SessionTarget]] = [:]
        for row in rows {
            if by[row.session.platform] == nil { order.append(row.session.platform) }
            by[row.session.platform, default: []].append(row)
        }
        return order.map { ($0, by[$0]!) }
    }
}

nonisolated struct ChatHistory: Decodable, Sendable {
    let messages: [Turn]

    nonisolated struct Turn: Decodable, Sendable, Hashable {
        let role: String       // user, assistant
        let text: String
    }
}

nonisolated struct ContinueTitle: Encodable, Sendable { let title: String }

nonisolated struct SessionsTarget: Hashable, Identifiable, Sendable { let agent: String; var id: String { agent } }
nonisolated struct SessionTarget: Hashable, Identifiable, Sendable {
    let agent: String
    let session: ChatSession
    var id: String { "\(agent)/\(session.id)" }
}

/// Opens chat for this device, without asking and never with Face ID: the quiet key says it is this
/// device, and its lock screen guards the rest. Beacon takes that key at login; a device logged in
/// before that has none, and logs in again. Face ID is for confirmations (a held command, a request).
func unlockChat(_ client: Client) async throws {
    guard let quiet = DeviceKey.load(quiet: true) else {
        throw APIError.unreadable("Chat needs this device to be set up again: log out and log in.")
    }
    do {
        let _: Empty = try await client.send("POST", "/api/chat/unlock", body: nil, signedBy: quiet)
    } catch APIError.refused(409, _) {
        throw APIError.unreadable("Beacon does not know this device's chat key: log out and log in again.")
    }
}

/// Runs a chat call; where Beacon says chat is closed, opens it and runs the call once more.
func inChat<T>(_ client: Client, _ call: () async throws -> T) async throws -> T {
    do {
        return try await call()
    } catch let closed as APIError {
        guard case .refused(423, _) = closed else { throw closed }
        do { try await unlockChat(client) } catch { throw closed }
        return try await call()
    }
}

struct ChatsView: View {
    @Environment(Session.self) private var session
    @Environment(\.scenePhase) private var phase
    @State private var threads: [ChatThread] = []
    @State private var renaming: ChatThread?
    @State private var newName = ""
    @State private var agents: [ChatAgent] = []
    @State private var path = NavigationPath()
    @State private var locked = false
    @State private var problem: String?
    @State private var search = ""
    @State private var found: [ChatThread] = []
    @State private var answered = ""   // the words `found` answers
    @State private var elsewhere: [ElsewhereAgent] = []   // asked of the agents: only when the list is opened
    #if os(macOS)
    @State private var selected: ChatTarget?
    @State private var shown = 0                    // bumped to start a conversation view afresh
    @State private var browsing: SessionsTarget?    // an agent's other conversations, in a sheet
    @State private var reading: SessionTarget?      // one of them, from Elsewhere, in a sheet
    #endif

    var body: some View {
        layout
            .task { await load(); await loadElsewhere() }
            .task(id: locked) { await reopen() }
            .onChange(of: path.isEmpty) { if path.isEmpty { Task { await load(); await loadElsewhere() } } }
            .keepsFresh(every: 10) { await load() }
            .onChange(of: session.refreshes) { Task { await load() } }
            // A tapped notification: that conversation. Taken only after the load: a Mac replaces the
            // view it has just made, and the one that stays must still find it.
            .task(id: session.openChat) {
                guard let chat = session.openChat else { return }
                await load()
                guard !Task.isCancelled else { return }
                show(chat)
                session.openChat = nil
            }
            .privacyBlank(phase != .active)
    }

    #if os(macOS)
    /// The conversations beside the open one. Not a navigation stack for that one: on a Mac what it
    /// pushes covers the list too.
    private var layout: some View {
        ListDetail {
            list
        } detail: {
            if let selected {
                conversation(selected).id(selected).id(shown)
            } else {
                ContentUnavailableView("No conversation selected", systemImage: "bubble.left.and.bubble.right")
            }
        }
        .onChange(of: selected) { Task { await load() } }
        .sheet(item: $reading) { target in
            BeaconStack {
                SessionView(target: target) { thread in show(ChatTarget(agent: thread.agent, thread: thread.id)) }
                    .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Close") { reading = nil } } }
            }
            .sheetSize()
        }
        .sheet(item: $browsing) { target in
            BeaconStack {
                destinations(SessionsView(agent: target.agent))
                    .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Close") { browsing = nil } } }
            }
            .sheetSize()
        }
    }
    #else
    private var layout: some View {
        NavigationStack(path: $path) { destinations(list.beaconSurfaces()) }
    }
    #endif

    private func show(_ target: ChatTarget) {
        #if os(macOS)
        browsing = nil
        reading = nil
        shown += 1
        selected = target
        #else
        path = NavigationPath([target])
        #endif
    }

    private func conversation(_ target: ChatTarget) -> some View {
        ChatThreadView(target: target, onChange: { Task { await load() } })
    }

    private var rows: some View {
        Group {
            if let problem { Text(verbatim: problem).foregroundStyle(.red) }
            if locked { Label("Opening chat…", systemImage: "lock").foregroundStyle(.secondary) }
            ForEach(searching ? found : threads) { thread in
                let target = ChatTarget(agent: thread.agent, thread: thread.id)
                #if os(macOS)
                ThreadRow(thread: thread).tag(target)
                    .contextMenu { threadActions(thread) }
                #else
                NavigationLink(value: target) { ThreadRow(thread: thread) }
                    .swipeActions(edge: .leading) { pinButton(thread).tint(.orange) }
                    .swipeActions { Button("Delete", role: .destructive) { delete(thread) } }
                    .contextMenu { threadActions(thread) }
                #endif
            }
            if !searching { elsewhereRows }
        }
    }

    /// The agents' other conversations (the terminal, Telegram…), as the Hermes desktop app lists them
    /// beside its own. Read here, continued as a copy: Beacon keeps none of them.
    @ViewBuilder private var elsewhereRows: some View {
        ForEach(ElsewhereAgent.groups(elsewhere), id: \.platform) { group in
            Section("Elsewhere: \(group.platform)") {
                ForEach(group.rows) { row in
                    #if os(macOS)
                    Button { reading = row } label: { ElsewhereRow(row: row).contentShape(.rect) }.rowButton()
                    #else
                    NavigationLink(value: row) { ElsewhereRow(row: row) }
                    #endif
                }
            }
        }
        let away = elsewhere.filter { $0.problem != nil }.map { Profiles.name($0.agent, session.profiles) }
        if !away.isEmpty {
            Text("Not listed while away: \(away.joined(separator: ", ")).").font(.caption).foregroundStyle(.secondary)
                .listRowBackground(Color.clear)  // a note under the list, not a row of it
        }
    }

    private func loadElsewhere() async {
        guard let client = session.client, !locked else { return }
        // An older Beacon has no such list: then there is none, and the agent's own Continue still is.
        elsewhere = (try? await client.get("/api/chat/elsewhere")) ?? elsewhere
    }

    private func pinButton(_ thread: ChatThread) -> some View {
        Button(thread.pinned == true ? "Unpin" : "Pin", systemImage: thread.pinned == true ? "pin.slash" : "pin") {
            change(thread, ThreadChange(pinned: thread.pinned != true))
        }
    }

    @ViewBuilder private func threadActions(_ thread: ChatThread) -> some View {
        pinButton(thread)
        Button("Rename…", systemImage: "pencil") { newName = thread.title; renaming = thread }
        Button("Delete", systemImage: "trash", role: .destructive) { delete(thread) }
    }

    private func change(_ thread: ChatThread, _ change: ThreadChange) {
        guard let client = session.client else { return }
        Task {
            do {
                let _: ChatThread = try await client.send("PATCH", "/api/chat/threads/\(thread.id)", json: change)
            } catch {
                problem = error.localizedDescription
            }
            await load()
        }
    }

    private var list: some View {
        Group {
            #if os(macOS)
            List(selection: $selected) { Group { rows }.rowSurface(sidebar: true) }
            #else
            List { Group { rows }.rowSurface() }
            #endif
        }
            .sizesRows(onceFilled: !threads.isEmpty)
            .searchable(text: $search, prompt: "Search conversations")
            // Waits for a pause in the typing: a new letter cancels the search before it.
            .task(id: search) {
                guard searching else { found = []; answered = ""; return }
                try? await Task.sleep(for: .milliseconds(300))
                if !Task.isCancelled { await find() }
            }
            .overlay {
                if searching && answered == search && found.isEmpty && !locked && problem == nil {
                    ContentUnavailableView("Nothing found", systemImage: "magnifyingglass",
                                           description: Text("Beacon keeps the last 30 days of chat."))
                } else if !searching && threads.isEmpty && elsewhere.allSatisfy(\.sessions.isEmpty) && !locked && problem == nil {
                    ContentUnavailableView("No conversations", systemImage: "bubble.left.and.bubble.right",
                                           description: Text(agents.isEmpty
                                               ? "An agent you own appears here once chat is turned on for it."
                                               : "Start one with the pencil."))
                }
            }
            .navigationTitle("Chats")
            .toolbar {
                ToolbarItem {
                    Menu("New conversation", systemImage: "square.and.pencil") {
                        ForEach(agents) { agent in
                            Button(Profiles.nameAndID(agent.id, session.profiles) + (agent.guest == true ? " — as a guest" : "")
                                   + (agent.isConnected() ? "" : " — away")) {
                                show(ChatTarget(agent: agent.id, thread: nil))
                            }
                        }
                        Menu("Continue another conversation") {
                            ForEach(agents.filter { $0.guest != true }) { agent in
                                // Only a connected agent can say what else it has talked about.
                                Button(Profiles.nameAndID(agent.id, session.profiles)) {
                                    #if os(macOS)
                                    browsing = SessionsTarget(agent: agent.id)
                                    #else
                                    path.append(SessionsTarget(agent: agent.id))
                                    #endif
                                }
                                    .disabled(!agent.isConnected())
                            }
                        }
                    }
                    .disabled(agents.isEmpty)
                }
            }
            .refreshable { await load() }
            .alert("Name this conversation", isPresented: Binding(get: { renaming != nil }, set: { if !$0 { renaming = nil } })) {
                TextField("Name", text: $newName)
                Button("Save") {
                    let title = newName.trimmingCharacters(in: .whitespacesAndNewlines)
                    if let renaming, !title.isEmpty { change(renaming, ThreadChange(title: title)) }
                }
                Button("Cancel", role: .cancel) {}
            }
    }

    private func destinations(_ root: some View) -> some View {
        root
            .navigationDestination(for: ChatTarget.self) { target in
                // A different conversation is a different view: SwiftUI would otherwise keep the one
                // that was open (its messages and thread) under the new title.
                conversation(target).id(target).beaconSurfaces()
            }
            .navigationDestination(for: SessionsTarget.self) { SessionsView(agent: $0.agent).beaconSurfaces() }
            .navigationDestination(for: SessionTarget.self) { target in
                SessionView(target: target) { thread in
                    show(ChatTarget(agent: thread.agent, thread: thread.id))
                }
                .beaconSurfaces()
            }
    }

    private var searching: Bool { !search.trimmingCharacters(in: .whitespaces).isEmpty }

    private func find() async {
        guard let client = session.client else { return }
        let asked = search
        do {
            let answer: [ChatThread] = try await inChat(client) { try await client.get(Chat.searchPath(asked)) }
            if asked == search { found = answer; answered = asked }
        } catch APIError.loggedOut {
            session.forget()
        } catch APIError.refused(404, _) {
            problem = "This Beacon cannot search chats yet: update it."
        } catch {
            if !Task.isCancelled { problem = error.localizedDescription }
        }
    }

    private func load() async {
        guard let client = session.client else { return }
        if searching { await find() }
        do {
            // Guest conversations too (docs/guest-help.md); an older Beacon ignores the question.
            agents = try await client.get("/api/chat/agents?guests=true")
            session.chatAgents = agents.filter { $0.guest != true }.map(\.id)  // what an @name and Discuss may use
            threads = try await inChat(client) { try await client.get("/api/chat/threads?guests=true") }
            locked = false
            problem = nil
            await session.refreshBadge()
        } catch APIError.loggedOut {
            session.forget()
        } catch APIError.refused(423, _) {
            locked = true
            threads = []
        } catch APIError.refused(404, _) {
            problem = "This Beacon has no chat yet: update it."
        } catch {
            problem = error.localizedDescription
        }
    }

    /// A chat Beacon has closed opens again by itself: tried at once, then with growing pauses while this
    /// is shown. What stops it (no chat key on this device) is shown as the problem.
    private func reopen() async {
        var wait = 2.0
        while locked, !Task.isCancelled {
            if let client = session.client {
                do {
                    try await unlockChat(client)
                    await load()
                    if !locked { return }
                } catch {
                    problem = error.localizedDescription
                }
            }
            try? await Task.sleep(for: .seconds(wait))
            wait = min(wait * 2, 30)
        }
    }

    private func delete(_ thread: ChatThread) {
        #if os(macOS)
        if selected?.thread == thread.id { selected = nil }
        #endif
        Task {
            do {
                let _: Empty = try await session.client!.send("DELETE", "/api/chat/threads/\(thread.id)", body: nil)
            } catch {
                problem = error.localizedDescription
            }
            await load()
        }
    }
}

nonisolated struct ChatTarget: Hashable, Sendable {
    let agent: String
    let thread: Int?   // nil: a conversation that starts with the first message
}

private struct ElsewhereRow: View {
    @Environment(Session.self) private var session
    let row: SessionTarget

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            AgentFace(id: row.agent, size: 40)
            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(verbatim: Profiles.name(row.agent, session.profiles)).font(.headline).fontWeight(.regular)
                    Spacer()
                    if let at = row.session.updatedAt {
                        Text(Date(timeIntervalSince1970: at), format: .relative(presentation: .named))
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
                Text(verbatim: row.session.name).font(.subheadline).lineLimit(2)
            }
        }
    }
}

struct ThreadRow: View {
    @Environment(Session.self) private var session
    let thread: ChatThread

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
        AgentFace(id: thread.agent, size: 40)
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 6) {
                // Unread stands out; what was read stays quiet.
                Text(verbatim: Profiles.name(thread.agent, session.profiles))
                    .font(.headline).fontWeight(thread.unread > 0 ? .bold : .regular)
                if thread.pinned == true {
                    Image(systemName: "pin.fill").font(.caption2).foregroundStyle(.secondary).accessibilityLabel("Pinned")
                }
                if let guest = thread.guest {
                    Text(verbatim: GuestBar.label(guest, me: session.email)).font(.caption2).foregroundStyle(.secondary)
                        .padding(.horizontal, 6).background(.quaternary, in: Capsule())
                }
                Spacer()
                Text(Date(timeIntervalSince1970: thread.updatedAt), format: .relative(presentation: .named))
                    .font(.caption).foregroundStyle(.secondary)
            }
            HStack(spacing: 6) {
                Text(verbatim: thread.title).font(.subheadline)
                    .fontWeight(thread.unread > 0 ? .semibold : .regular)
                    .foregroundStyle(thread.unread > 0 ? .primary : .secondary).lineLimit(1)
                Spacer(minLength: 0)
                if thread.unread > 0 {
                    Text("\(thread.unread)").font(.caption.bold()).padding(.horizontal, 7).padding(.vertical, 1)
                        .background(.orange, in: Capsule()).foregroundStyle(.white)
                        .accessibilityLabel("\(thread.unread) unread")
                }
            }
            Text(AgentText.render(thread.match ?? thread.last)).font(.footnote)
                .foregroundStyle(thread.unread > 0 ? .primary : .secondary).lineLimit(thread.match == nil ? 1 : 3)
        }
        }
    }
}

struct ChatThreadView: View {
    @Environment(Session.self) private var session
    @Environment(\.scenePhase) private var phase
    let target: ChatTarget
    let onChange: () -> Void

    @State private var threadID: Int?
    @State private var messages: [ChatMessage] = []
    @State private var text = ""
    @State private var attachment: Attachment?
    @State private var carding: ChatMessage?
    @State private var replying: ChatMessage?
    @State private var sending = false
    @State private var locked = false
    @State private var problem: String?
    @State private var questions: [HermesQuestion] = []
    @State private var guest: ChatThread?   // this conversation, when it is a guest's
    @State private var choosingModel = false
    @FocusState private var typing: Bool

    /// The owner reads a guest's conversation and does not write in it (docs/guest-help.md).
    private var readsOnly: Bool {
        guard let who = guest?.guest else { return false }
        return who.lowercased() != session.email?.lowercased()
    }

    var body: some View {
        ScrollViewReader { scroll in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 10) {
                    ForEach(messages) { message in
                        Group {
                            if message.isActivity {
                                ActivityRow(message: message, working: !message.final && message.id == messages.last?.id)
                            } else {
                                Bubble(message: message, newest: message.id == messages.last?.id, reply: { replying = message },
                                       cancel: { cancel(message) }, makeCard: { carding = message })
                            }
                        }
                        .id(message.id)
                    }
                    if locked {
                        Label("Opening chat…", systemImage: "lock")
                            .font(.footnote).foregroundStyle(.secondary).frame(maxWidth: .infinity)
                    }
                    if messages.isEmpty && threadID != nil && problem == nil && !locked {
                        Text("What was said before stays with the agent and is not shown here; it remembers it.")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                    if let problem { Text(verbatim: problem).foregroundStyle(.red) }
                    Color.clear.frame(height: 1).id("end")
                }
                .padding()
                .readableWidth()
            }
            .defaultScrollAnchor(.bottom)
            // The keyboard follows a drag down (also when the messages do not fill the screen), and a
            // tap on the conversation puts it away.
            .scrollDismissesKeyboard(.interactively)
            .scrollBounceBehavior(.always)
            .onTapGesture { typing = false }
            .onChange(of: messages) { scroll.scrollTo("end", anchor: .bottom) }
        }
        .onDrop(of: [.fileURL, .image], isTargeted: nil) { providers in
            Pasted.dropped(providers) { found in
                if let found { take(found) } else { problem = "That could not be read." }
            }
        }
        .safeAreaInset(edge: .bottom) { if !readsOnly { composer } }
        #if os(macOS)
        .modifier(PasteMonitor(active: typing && !sending, paste: Pasted.fromClipboard, picked: take))
        #endif
        .hidesTabBar()
        .phoneTitle(Profiles.name(target.agent, session.profiles))
        #if !os(macOS)
        .toolbar {
            ToolbarItem(placement: .principal) {
                HStack(spacing: 8) {
                    AgentFace(id: target.agent, size: 28)
                    VStack(alignment: .leading, spacing: 0) {
                        Text(verbatim: Profiles.name(target.agent, session.profiles)).font(.headline)
                        if session.profiles[target.agent]?.name != nil {
                            Text(verbatim: target.agent).font(.caption2).foregroundStyle(.secondary)
                        }
                    }
                }
            }
            ToolbarItem { stopButton }
            if ownAgent { ToolbarItem { modelButton } }
        }
        #endif
        .onAppear {
            if threadID == nil { threadID = target.thread }
            if let draft = session.chatDraft, target.thread == nil, text.isEmpty {
                text = draft
                session.chatDraft = nil
            }
        }
        .safeAreaInset(edge: .top, spacing: 0) {
            VStack(spacing: 0) {
                if let guest { GuestBar(thread: guest, agent: target.agent) { self.guest?.helpUntil = $0 } }
                WaitingRequests(agent: target.agent)
            }
        }
        .macHeader {
            PaneHeader(agent: target.agent, title: Profiles.name(target.agent, session.profiles),
                       subtitle: session.profiles[target.agent]?.name != nil ? target.agent : nil) {
                if ownAgent { modelButton }
                stopButton
            }
        }
        .sheet(isPresented: $choosingModel) {
            ModelsSheet(agent: target.agent, send: (threadID ?? target.thread) == nil ? nil : { words in send(words) })
        }
        .numberLinks(others: .discarded)  // only the links made here are followed
        .sheet(item: $carding) { message in MakeCardSheet(agent: target.agent, message: message.text).sheetSize() }
        // Asks again and again while this conversation is in front; leaving it or the app ends that.
        .task(id: poll) { await follow() }
        .task(id: poll) { await followQuestions() }
        .task(id: locked) { await reopen() }
        .onDisappear { ChatFiles.clear() }  // what was fetched to look at
        .privacyBlank(phase != .active)
    }

    /// A file or picture pasted or dropped: attached, and sent only with Send.
    private func take(_ found: Attachment) {
        if let tooLarge = ChatFiles.tooLarge(found.data) {
            problem = tooLarge
        } else {
            attachment = found
            problem = nil
        }
    }

    /// Their own agent, not one they talk with as a guest: its models are its owner's.
    private var ownAgent: Bool { guest == nil && session.chatAgents.contains(target.agent) }

    private var modelButton: some View {
        Button("Model", systemImage: "cpu") { choosingModel = true }
    }

    private var stopButton: some View {
        Button("Stop the agent", systemImage: "stop.circle") { send("/stop") }
            .disabled(threadID == nil || sending)
    }

    private struct Poll: Equatable { let thread: Int?; let active: Bool; let locked: Bool }
    private var poll: Poll { Poll(thread: threadID ?? target.thread, active: phase.shows, locked: locked) }

    private var composer: some View {
        VStack(alignment: .leading, spacing: 6) {
            // Hermes's question is a message above; these are its answers. Typing answers it too.
            if let question = HermesQuestion.waiting(in: threadID ?? target.thread, questions) {
                ScrollView {
                    QuestionChoices(question: question, ownWords: false) { questions.removeAll { $0.id == question.id } }
                        .id(question.id)
                }
                .frame(maxHeight: 260).fixedSize(horizontal: false, vertical: true)
            }
            if Chat.awaitsApproval(messages) {
                HStack {
                    Button("Approve the command") { send("/approve") }.buttonStyle(.borderedProminent)
                    Button("Deny", role: .destructive) { send("/deny") }.buttonStyle(.bordered)
                    Spacer(minLength: 0)
                }
                .disabled(sending)
            }
            if let replying {
                HStack {
                    Text(verbatim: "Replying to: \(replying.text)").font(.caption).lineLimit(1).foregroundStyle(.secondary)
                    Spacer()
                    Button("Not a reply", systemImage: "xmark.circle") { self.replying = nil }.labelStyle(.iconOnly)
                }
            }
            if let attachment {
                HStack {
                    Label {
                        Text(verbatim: "\(attachment.name) · " + ByteCountFormatter.string(fromByteCount: Int64(attachment.data.count), countStyle: .file))
                            .lineLimit(1).truncationMode(.middle)
                    } icon: { Image(systemName: "paperclip") }
                    .font(.footnote)
                    Spacer()
                    Button("Do not attach", systemImage: "xmark.circle") { self.attachment = nil }.labelStyle(.iconOnly)
                }
            }
            let named = Chat.suggestions(text, agents: session.chatAgents, profiles: session.profiles)
            if !named.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack {
                        ForEach(named, id: \.self) { agent in
                            Button { text = Chat.completing(text, with: agent) } label: {
                                Label { Text(verbatim: Profiles.nameAndID(agent, session.profiles)) } icon: { AgentFace(id: agent, size: 18) }
                            }.buttonStyle(.bordered)
                        }
                    }
                }
            }
            // One rounded field with the send button inside it.
            HStack(alignment: .bottom, spacing: 6) {
                AttachButton(picked: { attachment = $0; problem = nil }, failed: { problem = $0 })
                    .disabled(sending)
                TextField("Message \(Profiles.name(target.agent, session.profiles))", text: $text, axis: .vertical)
                    .textFieldStyle(.plain)
                    .lineLimit(1...6)
                    .padding(.vertical, 6)
                    .focused($typing)
                    .sendsOnReturn { send(text) }
                Button("Send", systemImage: "arrow.up.circle.fill") { send(text) }
                    .labelStyle(.iconOnly).font(.title)
                    .buttonStyle(.borderless)
                    .keyboardShortcut(.return, modifiers: .command)
                    .disabled(sending || (attachment == nil && text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty))
            }
            .padding(.leading, 4).padding(.trailing, 4).padding(.vertical, 3)
            .background(.background, in: RoundedRectangle(cornerRadius: 22))
            .overlay(RoundedRectangle(cornerRadius: 22).strokeBorder(.quaternary))
        }
        .padding(10)
        .readableWidth()
        .background(.bar)
    }

    /// Chat was closed by Beacon: what was loaded goes, and nothing more is shown until chat is open again.
    private func lock() {
        locked = true
        messages = []
        questions = []
        replying = nil
        attachment = nil
    }

    private func follow() async {
        guard phase.shows, !locked, let client = session.client, let thread = threadID ?? target.thread else { return }
        var revision: Int?
        while !Task.isCancelled {
            do {
                let path = "/api/chat/threads/\(thread)" + (revision.map { "?since=\($0)" } ?? "")
                let answer: ChatAnswer = try await inChat(client) {
                    try await client.send("GET", path, body: nil, timeout: Chat.pollTimeout)
                }
                messages = revision == nil ? answer.messages : Chat.merge(messages, answer.messages)
                guest = answer.thread.guest == nil ? nil : answer.thread
                revision = answer.rev
                problem = nil
            } catch APIError.loggedOut {
                session.forget()
                return
            } catch APIError.refused(423, _) {
                lock()
                return
            } catch {
                if Task.isCancelled { return }
                problem = error.localizedDescription
                try? await Task.sleep(for: .seconds(5))
            }
        }
    }

    private func followQuestions() async {
        while phase.shows && !locked && !Task.isCancelled {
            // An older Beacon has none (404).
            if let client = session.client, let now: [HermesQuestion] = try? await client.get("/api/hermes-questions") {
                questions = now
            }
            try? await Task.sleep(for: .seconds(3))
        }
    }

    /// As in the list: a closed chat opens again by itself, with growing pauses between tries.
    private func reopen() async {
        var wait = 2.0
        while locked, !Task.isCancelled {
            if let client = session.client {
                do {
                    try await unlockChat(client)
                    locked = false
                    problem = nil
                    return
                } catch {
                    problem = error.localizedDescription
                }
            }
            try? await Task.sleep(for: .seconds(wait))
            wait = min(wait * 2, 30)
        }
    }

    private func send(_ words: String) {
        let words = words.trimmingCharacters(in: .whitespacesAndNewlines)
        let command = words.hasPrefix("/")
        let file = command ? nil : attachment  // a command goes alone; the file stays picked
        guard let client = session.client, !words.isEmpty || file != nil, !sending else { return }
        sending = true
        problem = nil
        let reply = command ? nil : replying?.id
        Task {
            defer { sending = false }
            do {
                try await inChat(client) {
                    if let file {
                        let into: ChatThread = try await client.send(
                            "POST", ChatFiles.uploadPath(agent: target.agent, thread: threadID ?? target.thread, name: file.name, text: words),
                            body: file.data, contentType: "application/octet-stream", timeout: 120)
                        threadID = into.id
                        attachment = nil
                    } else if let thread = threadID ?? target.thread {
                        let _: ChatMessage = try await client.send("POST", "/api/chat/threads/\(thread)/messages",
                                                                  json: ChatSend(text: words, replyTo: reply))
                    } else {
                        let started: ChatThread = try await client.send("POST", "/api/chat/threads",
                                                                        json: ChatSend(agent: target.agent, text: words))
                        threadID = started.id
                    }
                }
                if words == text.trimmingCharacters(in: .whitespacesAndNewlines) { text = "" }
                replying = nil
                onChange()
            } catch APIError.loggedOut {
                session.forget()
            } catch APIError.refused(423, _) {
                lock()
            } catch {
                problem = error.localizedDescription
            }
        }
    }

    private func cancel(_ message: ChatMessage) {
        Task {
            do {
                let _: Empty = try await session.client!.send("DELETE", "/api/chat/messages/\(message.id)", body: nil)
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}

/// What the agent did on the way to an answer: one quiet line, opened to see each tool call.
struct ActivityRow: View {
    let message: ChatMessage
    let working: Bool
    @State private var open = false

    static func steps(_ text: String) -> [String] { text.split(separator: "\n").map(String.init) }

    /// "Working: read_file · /etc/hosts" while it runs; "3 steps" after.
    static func title(_ text: String, working: Bool) -> String {
        let steps = steps(text)
        if working { return "Working: \(steps.last ?? "…")" }
        return steps.count == 1 ? (steps.first ?? "1 step") : "\(steps.count) steps"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Button { open.toggle() } label: {
                HStack(spacing: 6) {
                    if working { ProgressView().controlSize(.mini) }
                    Text(verbatim: Self.title(message.text, working: working)).lineLimit(1).truncationMode(.middle)
                    Image(systemName: open ? "chevron.down" : "chevron.right").imageScale(.small)
                }
                .font(.footnote)
                .foregroundStyle(.secondary)
            }
            .buttonStyle(.plain)
            .accessibilityHint(open ? "Hides the steps" : "Shows the steps")
            if open {
                // Plain text: a command or an address an agent used is not something to tap or format.
                ForEach(Array(Self.steps(message.text).enumerated()), id: \.offset) { _, step in
                    Text(verbatim: step).font(.system(.caption, design: .monospaced)).foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }
                .padding(.leading, 8)
            }
        }
        .padding(.horizontal, 4)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct Bubble: View {
    @Environment(Session.self) private var session
    let message: ChatMessage
    let newest: Bool
    let reply: () -> Void
    let cancel: () -> Void
    let makeCard: () -> Void

    var body: some View {
        VStack(alignment: message.fromOwner ? .trailing : .leading, spacing: 2) {
            if let who = message.agent {
                // Another of your agents, brought into this conversation.
                HStack(spacing: 5) {
                    if !message.fromOwner { AgentFace(id: who, size: 18) }
                    Text(verbatim: message.fromOwner
                        ? "to " + who.split(separator: ",").map { Profiles.name(String($0), session.profiles) }.joined(separator: ", ")
                        : Profiles.nameAndID(who, session.profiles))
                        .font(.caption.bold()).foregroundStyle(.secondary)
                }
            }
            Group {
                // An agent's words: formatted, never a tappable link (AgentText, MarkdownText).
                if let file = message.file {
                    VStack(alignment: .leading, spacing: 6) {
                        FileCard(message: message, file: file)
                        // Your words with the file; an agent's file carries only its name.
                        if message.fromOwner && !message.text.isEmpty { Text(verbatim: message.text) }
                    }
                } else if message.fromOwner {
                    Text(verbatim: message.text)
                } else {
                    MarkdownText(message.text)
                }
            }
            .textSelection(.enabled)
            .padding(.horizontal, 13).padding(.vertical, 9)
            .background(message.fromOwner ? AnyShapeStyle(.tint.opacity(0.18)) : AnyShapeStyle(.quaternary.opacity(0.6)),
                        in: RoundedRectangle(cornerRadius: 18))
            .contextMenu {
                Button("Copy", systemImage: "doc.on.doc") { Platform.copy(message.text) }
                if message.file == nil { Button("Make a card…", systemImage: "rectangle.badge.plus", action: makeCard) }
                Button("Reply", systemImage: "arrowshape.turn.up.left", action: reply)
                if message.state == "queued" { Button("Do not send", systemImage: "trash", role: .destructive, action: cancel) }
            }
            if let note = Self.note(message, newest: newest) { Text(note).font(.caption2).foregroundStyle(.secondary) }
        }
        .frame(maxWidth: .infinity, alignment: message.fromOwner ? .trailing : .leading)
        // Room at the other side, so that who is speaking shows at a glance.
        .padding(message.fromOwner ? .leading : .trailing, 28)
        .offset(x: swipe)
        .overlay(alignment: .leading) {
            // What a swipe to the right does, shown while it is pulled.
            Image(systemName: "arrowshape.turn.up.left.fill").foregroundStyle(.secondary)
                .opacity(min(1, Double(swipe) / Double(Self.swipeToReply)))
                .offset(x: -28)
        }
        .simultaneousGesture(
            DragGesture(minimumDistance: 24, coordinateSpace: .local)
                .onChanged { value in
                    // Mostly sideways only: scrolling the conversation stays scrolling.
                    guard abs(value.translation.width) > abs(value.translation.height) * 1.5 else { return }
                    swipe = max(0, min(value.translation.width, Self.swipeToReply + 20))
                }
                .onEnded { value in
                    let engaged = value.translation.width > Self.swipeToReply
                        && abs(value.translation.width) > abs(value.translation.height) * 1.5
                    withAnimation(.spring(duration: 0.25)) { swipe = 0 }
                    if engaged {
                        #if os(iOS)
                        UIImpactFeedbackGenerator(style: .light).impactOccurred()
                        #endif
                        reply()
                    }
                }
        )
    }

    /// Swipe to the right, about a finger's width, to reply to this message.
    static let swipeToReply: CGFloat = 60
    @State private var swipe: CGFloat = 0

    /// Only the newest message can still be growing: Hermes leaves its progress lines open for good.
    static func note(_ message: ChatMessage, newest: Bool) -> String? {
        if !message.final && newest { return "writing…" }
        switch message.state {
        case "queued": return "waiting for the agent"
        case "cancelled": return "not sent: you took it back"
        case "expired": return "not delivered: the agent was away too long"
        default: return nil
        }
    }
}

struct SessionsView: View {
    @Environment(Session.self) private var session
    @Environment(\.scenePhase) private var phase
    let agent: String

    @State private var found: ChatSessions?
    @State private var problem: String?

    var body: some View {
        List { Group {
            if let problem { Text(verbatim: problem).foregroundStyle(.red) }
            if let found {
                ForEach(found.sessions) { other in
                    NavigationLink(value: SessionTarget(agent: agent, session: other)) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: other.name).lineLimit(2)
                            Text(verbatim: other.platform + (other.updatedAt.map {
                                " · " + Date(timeIntervalSince1970: $0).formatted(date: .abbreviated, time: .shortened) } ?? ""))
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
                if found.sessions.isEmpty { Text("Nothing to continue").foregroundStyle(.secondary) }
                if !found.hints.isEmpty {
                    Section {
                        ForEach(found.hints, id: \.self) { Text(verbatim: $0).font(.body.monospaced()).textSelection(.enabled) }
                    } footer: {
                        Text("Direct messages from other platforms are shown once your id there is on the agent in Beacon. "
                             + "This is the id of the agent's home chat: add it if that chat is yours.")
                    }
                }
            } else if problem == nil {
                ProgressView("Asking \(agent)…")
            }
        }.rowSurface() }
        .navigationTitle(agent)
        .task { await load() }
        .privacyBlank(phase != .active)
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            found = try await client.send("GET", "/api/chat/agents/\(agent)/sessions", body: nil, timeout: Chat.pollTimeout)
            problem = nil
        } catch {
            problem = error.localizedDescription
        }
    }
}

/// One other conversation, read only, with the way to continue it.
struct SessionView: View {
    @Environment(Session.self) private var session
    @Environment(\.scenePhase) private var phase
    let target: SessionTarget
    let continued: (ChatThread) -> Void

    @State private var history: ChatHistory?
    @State private var working = false
    @State private var problem: String?

    private var path: String { "/api/chat/agents/\(target.agent)/sessions/\(target.session.id)" }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 10) {
                if let history {
                    ForEach(Array(history.messages.enumerated()), id: \.offset) { _, turn in
                        MarkdownText(turn.text)
                            .textSelection(.enabled)
                            .padding(10)
                            .background(turn.role == "user" ? AnyShapeStyle(.tint.opacity(0.18)) : AnyShapeStyle(.quaternary),
                                        in: RoundedRectangle(cornerRadius: 14))
                            .frame(maxWidth: .infinity, alignment: turn.role == "user" ? .trailing : .leading)
                    }
                } else if problem == nil {
                    ProgressView()
                }
                if let problem { Text(verbatim: problem).foregroundStyle(.red) }
            }
            .padding()
        }
        .defaultScrollAnchor(.bottom)
        .safeAreaInset(edge: .bottom) {
            Button(action: continueIt) {
                Text(working ? "Copying…" : "Continue here").frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .disabled(working || history == nil)
            .padding(10)
            .background(.bar)
        }
        .navigationTitle(target.session.source)
        .inlineTitle()
        .hidesTabBar()
        .task {
            guard let client = session.client else { return }
            do {
                history = try await client.send("GET", path, body: nil, timeout: Chat.pollTimeout)
            } catch {
                problem = error.localizedDescription
            }
        }
        .privacyBlank(phase != .active)
    }

    private func continueIt() {
        guard let client = session.client, !working else { return }
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                let thread: ChatThread = try await client.send("POST", path + "/continue", json: ContinueTitle(title: target.session.name))
                continued(thread)
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}

extension View {
    /// Nothing of a conversation in the app switcher.
    func privacyBlank(_ hidden: Bool) -> some View {
        #if os(macOS)
        self  // no app switcher snapshot here, and an unfocused window is still being read
        #else
        overlay { if hidden { Rectangle().fill(.background).ignoresSafeArea() } }
        #endif
    }
}

/// A guest conversation (docs/guest-help.md): an operator talks with someone else's agent, which uses no
/// tool for them unless its owner lets them help. The owner reads it and decides: 1, 4 or 24 hours, or
/// stop. Letting someone drive the agent with its tools takes Face ID; stopping takes none.
struct GuestBar: View {
    @Environment(Session.self) private var session
    let thread: ChatThread
    let agent: String
    let changed: (Double?) -> Void
    @State private var working = false
    @State private var problem: String?

    static func name(_ email: String) -> String { email.split(separator: "@").first.map(String.init) ?? email }

    /// The chip in the list: what it is to the person looking.
    static func label(_ guest: String, me: String?) -> String {
        guest.lowercased() == me?.lowercased() ? "guest" : "\(name(guest)) as guest"
    }

    private var mine: Bool { thread.guest?.lowercased() == session.email?.lowercased() }
    private var until: Date? {
        thread.helpUntil.map { Date(timeIntervalSince1970: $0) }.flatMap { $0 > Date() ? $0 : nil }
    }
    private func time(_ date: Date) -> String { date.formatted(date: .omitted, time: .shortened) }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if mine {
                Text(verbatim: until.map { "You are a guest, and the owner lets you help until \(time($0)): the agent uses its tools for you." }
                     ?? "You are a guest: the agent uses no tools for you. Its owner can let you help. They can read this.")
            } else {
                Text(verbatim: "\(thread.guest.map(Self.name) ?? "An operator")'s conversation with your agent. "
                     + (until.map { "You let them help until \(time($0))." } ?? "The agent uses no tools for them. Let them help:"))
                HStack {
                    if until != nil {
                        Button("Stop helping") { help(0) }
                    } else {
                        ForEach([1, 4, 24], id: \.self) { hours in Button("\(hours) h") { help(hours) } }
                    }
                }
                .buttonStyle(.bordered).disabled(working)
            }
            if let problem { Text(verbatim: problem).foregroundStyle(.red) }
        }
        .font(.footnote)
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.bar)
    }

    private func help(_ hours: Int) {
        guard let client = session.client else { return }
        let key = hours > 0 ? DeviceKey.load() : nil
        if hours > 0 && key == nil {
            problem = "This device has no signing key any more. Log out and log in again."
            return
        }
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                let answer: HelpGranted = try await inChat(client) {
                    try await client.send("PUT", "/api/chat/agents/\(agent)/help", json: HelpHours(hours: hours), signedBy: key,
                                          reason: "Let the operator help with your agent for \(hours) h")
                }
                changed(answer.helpUntil)
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}
