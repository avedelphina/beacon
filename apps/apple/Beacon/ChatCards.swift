import SwiftUI

// Chat with the board and the requests: make a card from what was said, open the card "#12" names,
// answer the agent's waiting requests, and start a conversation about either. Nothing here lets chat
// text approve anything: a request is answered with its own buttons, under its own rules.

nonisolated struct NewCard: Encodable, Sendable {
    let title: String
    let body: String
    var assignee: String?
}

nonisolated struct MadeCard: Decodable, Sendable { let id: Int }

nonisolated struct CardNumber: Identifiable, Hashable, Sendable { let id: Int }

nonisolated enum ChatCards {
    static let scheme = "beacon-card"

    /// The first line that says something, as a card's title.
    static func title(from message: String) -> String {
        let line = message.split(separator: "\n").lazy
            .map { $0.trimmingCharacters(in: CharacterSet(charactersIn: "#>*-` \t")) }
            .first { !$0.isEmpty } ?? ""
        return String(line.prefix(120))
    }

    /// "#12" becomes a link the app itself handles. Run after AgentText.render, which removed every
    /// link the agent wrote: the only links left are these, made here, to a number.
    static func linked(_ text: AttributedString) -> AttributedString {
        var out = text
        let plain = String(text.characters)
        for match in plain.matches(of: /(?:^|[\s(\[])#([0-9]{1,7})\b/) {
            guard let number = Int(match.1), let url = URL(string: "\(scheme):\(number)") else { continue }
            // From the "#" to the last digit.
            let start = plain.index(before: match.1.startIndex)
            let from = plain.distance(from: plain.startIndex, to: start)
            let length = plain.distance(from: start, to: match.1.endIndex)
            let lower = out.index(out.startIndex, offsetByCharacters: from)
            out[lower..<out.index(lower, offsetByCharacters: length)].link = url
        }
        return out
    }

    static func number(_ url: URL) -> Int? {
        url.scheme == scheme ? Int(url.absoluteString.dropFirst(scheme.count + 1)) : nil
    }

    /// What a conversation about a card or request starts with. Only its number: the agent reads the
    /// rest itself, as information. Quoting it here would pass on whatever someone wrote in it as if
    /// you had said it.
    static func draft(card: Int) -> String { "About card #\(card): " }
    static func draft(request: Int, card: Int) -> String { "About your request \(request) on card #\(card): " }
}

private struct CardLinksKey: EnvironmentKey { static let defaultValue = false }

extension EnvironmentValues {
    /// Whether "#12" in an agent's text opens that card (set where something handles it).
    var cardLinks: Bool {
        get { self[CardLinksKey.self] }
        set { self[CardLinksKey.self] = newValue }
    }
}

struct MakeCardSheet: View {
    @Environment(Session.self) private var session
    @Environment(\.dismiss) private var dismiss
    let agent: String
    let message: String

    @State private var title = ""
    @State private var assign = true
    @State private var working = false
    @State private var problem: String?

    var body: some View {
        NavigationStack {
            Form {
                Section("Title") { TextField("Title", text: $title, axis: .vertical).lineLimit(1...3) }
                Toggle("Assign to \(agent)", isOn: $assign)
                Section("Description") { Text(verbatim: message).font(.footnote).lineLimit(8) }
                if let problem { Section { Text(verbatim: problem).foregroundStyle(.red) } }
            }
            .navigationTitle("New card")
            .inlineTitle()
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Make", action: make).disabled(working || title.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
        }
        .onAppear { title = ChatCards.title(from: message) }
    }

    private func make() {
        guard let client = session.client, !working else { return }
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                let _: MadeCard = try await client.send("POST", "/api/board/cards", json: NewCard(
                    title: title.trimmingCharacters(in: .whitespaces), body: message, assignee: assign ? agent : nil))
                dismiss()
            } catch APIError.loggedOut {
                session.forget()
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}

/// The agent's requests that wait on you, above its conversation.
struct WaitingRequests: View {
    @Environment(Session.self) private var session
    let agent: String

    @State private var requests: [WorkflowRequest] = []
    @State private var open: WorkflowRequest?

    var body: some View {
        VStack(spacing: 0) {
            ForEach(requests.prefix(3)) { request in
                Button { open = request } label: {
                    HStack {
                        Image(systemName: "hand.raised.fill").foregroundStyle(.orange)
                        VStack(alignment: .leading) {
                            Text(verbatim: request.title).lineLimit(1)
                            Text("Waits for you · CL\(request.clearance)").font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Image(systemName: "chevron.right").imageScale(.small).foregroundStyle(.secondary)
                    }
                    .padding(.horizontal).padding(.vertical, 7)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                Divider()
            }
        }
        .readableWidth()
        .background(.bar)
        .task { await load() }
        .onChange(of: session.refreshes) { Task { await load() } }
        .sheet(item: $open, onDismiss: { Task { await load() } }) { request in
            NavigationStack {
                RequestDetailView(request: request, onAnswered: { open = nil })
                    .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Close") { open = nil } } }
            }
            .sheetSize()
        }
    }

    private func load() async {
        guard let client = session.client,
              let all: [WorkflowRequest] = try? await client.get("/api/workflows?state=pending") else { return }
        requests = RequestsSplitView.split(all, me: session.email).mine.filter { $0.requester == agent }
    }
}

/// On a card or a request: talk about it with the agent concerned, if it is one you chat with.
struct DiscussButton: View {
    @Environment(Session.self) private var session
    let agent: String?
    let draft: String

    var body: some View {
        if let agent, session.chatAgents.contains(agent) {
            Button("Discuss with \(agent)", systemImage: "bubble.left.and.bubble.right") {
                session.chatDraft = draft
                session.openChat = ChatTarget(agent: agent, thread: nil)
            }
        }
    }
}
