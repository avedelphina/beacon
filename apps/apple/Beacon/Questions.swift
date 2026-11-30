import SwiftUI

// Questions an agent's Hermes asks with its `clarify` tool and waits on (backend/hermes_approvals.py).
// Answering is speaking to the agent, so it takes the chat's Face ID unlock. Options are answered by
// number: the agent's host knows Hermes's own words for them.

nonisolated struct HermesQuestion: Decodable, Sendable, Identifiable, Equatable {
    let id: Int
    var rowID: String { "question-\(id)" }  // shares a list with requests, which also count from 1
    let agent: String
    let question: String
    let choices: [String]
    let multi: Bool
    let platform: String
    let askedBy: String
    let threadId: Int?     // the Beacon conversation it was asked in, if one
    let createdAt: Double
    let expiresAt: Double
    let state: String      // pending, answering, answered, expired, elsewhere

    func isPending(now: Date = .now) -> Bool { state == "pending" && now.timeIntervalSince1970 < expiresAt }

    var origin: String { [platform, askedBy].filter { !$0.isEmpty }.joined(separator: " · ") }

    var stateText: String {
        switch state {
        case "answering": "sending your answer"
        case "elsewhere": "answered elsewhere"
        default: state
        }
    }

    /// The pending one asked in this conversation, if any.
    static func waiting(in thread: Int?, _ all: [HermesQuestion], now: Date = .now) -> HermesQuestion? {
        guard let thread else { return nil }
        return all.last { $0.threadId == thread && $0.isPending(now: now) }
    }
}

nonisolated struct QuestionReply: Encodable, Sendable, Equatable {
    var picked: [Int] = []
    var text = ""
    var skip = false
}

extension Session {
    /// Sends the answer; where chat is locked for this device, Face ID first, then again.
    func answerQuestion(_ id: Int, _ reply: QuestionReply) async throws {
        guard let client, loggedIn else { throw APIError.loggedOut }
        func send() async throws {
            let _: Empty = try await client.send("POST", "/api/hermes-questions/\(id)", json: reply)
        }
        do {
            try await send()
        } catch APIError.refused(423, _) {
            try await unlockChat(client)
            try await send()
        }
        refreshes += 1
    }
}

/// The options as buttons, each shown whole. With `ownWords`, also a field for another answer (in a
/// conversation that is the message field itself).
struct QuestionChoices: View {
    @Environment(Session.self) private var session
    let question: HermesQuestion
    let ownWords: Bool
    var answered: () -> Void = {}

    @State private var picked: Set<Int> = []
    @State private var text = ""
    @State private var working = false
    @State private var problem: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(question.choices.enumerated()), id: \.offset) { index, choice in
                Button {
                    if question.multi {
                        picked.formSymmetricDifference([index])
                    } else {
                        answer(QuestionReply(picked: [index]))
                    }
                } label: {
                    HStack(alignment: .firstTextBaseline) {
                        if question.multi { Image(systemName: picked.contains(index) ? "checkmark.square.fill" : "square") }
                        Text(verbatim: choice).multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 0)
                    }
                }
                .buttonStyle(.bordered)
            }
            if ownWords {
                HStack(alignment: .bottom) {
                    TextField(question.choices.isEmpty ? "Your answer" : "Other…", text: $text, axis: .vertical)
                        .textFieldStyle(.roundedBorder).lineLimit(1...5)
                    Button("Send", systemImage: "arrow.up.circle.fill") { answer(QuestionReply(text: text)) }
                        .labelStyle(.iconOnly).font(.title2).buttonStyle(.borderless)
                        .disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            HStack {
                if question.multi {
                    Button("Send selected") { answer(QuestionReply(picked: picked.sorted())) }
                        .buttonStyle(.borderedProminent).disabled(picked.isEmpty)
                }
                Button("Skip") { answer(QuestionReply(skip: true)) }.buttonStyle(.borderless)
            }
            if let problem { Text(verbatim: problem).foregroundStyle(.red) }
        }
        .disabled(working)
    }

    private func answer(_ reply: QuestionReply) {
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                try await session.answerQuestion(question.id, reply)
                answered()
            } catch APIError.loggedOut {
                session.forget()
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}

struct QuestionRow: View {
    let question: HermesQuestion

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                RequesterLine(id: question.agent)
                Spacer()
                if question.isPending() {
                    Text(Date(timeIntervalSince1970: question.expiresAt), style: .timer)
                        .font(.caption.monospacedDigit()).foregroundStyle(.secondary).multilineTextAlignment(.trailing)
                } else {
                    Text(question.stateText).font(.caption).foregroundStyle(.secondary)
                }
            }
            Text(AgentText.render(question.question)).font(.subheadline).lineLimit(2)
        }
        .padding(.vertical, 2)
    }
}

struct QuestionSheet: View {
    @Environment(\.dismiss) private var dismiss
    let question: HermesQuestion

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    RequesterLine(id: question.agent)
                    if !question.origin.isEmpty { LabeledContent("Asked in", value: question.origin) }
                    if question.isPending() {
                        LabeledContent("Waits for") { Text(Date(timeIntervalSince1970: question.expiresAt), style: .timer) }
                    } else {
                        LabeledContent("State", value: question.stateText)
                    }
                }
                Section("Question") {
                    Text(AgentText.render(question.question)).textSelection(.enabled)
                }
                if question.isPending() {
                    Section { QuestionChoices(question: question, ownWords: true) { dismiss() } }
                }
            }
            .navigationTitle("Question")
            .inlineTitle()
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Close") { dismiss() } } }
        }
    }
}
