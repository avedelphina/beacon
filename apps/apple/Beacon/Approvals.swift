import SwiftUI

// Commands an agent's Hermes holds until its owner says yes or no (backend/hermes_approvals.py).
// Once or deny only. Approving takes Face ID for that very command.

nonisolated struct HermesApproval: Decodable, Sendable, Identifiable, Equatable {
    let id: Int
    var rowID: String { "command-\(id)" }  // shares a list with requests, which also count from 1
    let agent: String
    let command: String
    let cut: Bool          // too long to show whole: deny only
    let reason: String
    let platform: String
    let askedBy: String
    let createdAt: Double
    let expiresAt: Double
    let state: String      // pending, answering, approved, denied, expired, elsewhere

    func isPending(now: Date = .now) -> Bool { state == "pending" && now.timeIntervalSince1970 < expiresAt }

    /// "telegram · Sam": where Hermes was asked to do it.
    var origin: String { [platform, askedBy].filter { !$0.isEmpty }.joined(separator: " · ") }

    var stateText: String {
        switch state {
        case "answering": "sending your answer"
        case "approved": "approved once"
        case "elsewhere": "answered elsewhere"
        default: state
        }
    }
}

nonisolated enum Menus {
    /// Short enough to be read whole in the Mac's menu; anything longer is reviewed in the window.
    static func showsWhole(_ text: String) -> Bool {
        text.count <= 400 && text.split(separator: "\n", omittingEmptySubsequences: false).count <= 8
    }
}

extension Session {
    /// Deny needs no Face ID: it only takes something away.
    func answerApproval(_ id: Int, approve: Bool) async throws {
        guard let client, loggedIn else { throw APIError.loggedOut }
        var key: DeviceKey?
        if approve {
            guard let found = DeviceKey.load() else {
                throw APIError.unreadable("This device has no signing key any more. Log out and log in again.")
            }
            key = found
        }
        let _: Empty = try await client.send("POST", "/api/hermes-approvals/\(id)", json: ["choice": approve ? "once" : "deny"],
                                             signedBy: key, reason: "Let the agent run this command once")
        refreshes += 1
    }
}

struct ApprovalRow: View {
    let approval: HermesApproval

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                RequesterLine(id: approval.agent)
                Spacer()
                if approval.isPending() {
                    Text(Date(timeIntervalSince1970: approval.expiresAt), style: .timer)
                        .font(.caption.monospacedDigit()).foregroundStyle(.secondary).multilineTextAlignment(.trailing)
                } else {
                    Text(approval.stateText).font(.caption).foregroundStyle(.secondary)
                }
            }
            Text(verbatim: approval.command).font(.footnote.monospaced()).lineLimit(2)
        }
        .padding(.vertical, 2)
    }
}

struct ApprovalSheet: View {
    @Environment(Session.self) private var session
    @Environment(\.dismiss) private var dismiss
    let approval: HermesApproval

    @State private var working = false
    @State private var problem: String?

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    RequesterLine(id: approval.agent)
                    if !approval.origin.isEmpty { LabeledContent("Asked in", value: approval.origin) }
                    if !approval.reason.isEmpty { LabeledContent("Why Hermes asks", value: approval.reason) }
                    if approval.isPending() {
                        LabeledContent("Refused in") { Text(Date(timeIntervalSince1970: approval.expiresAt), style: .timer) }
                    } else {
                        LabeledContent("State", value: approval.stateText)
                    }
                }
                Section("Command") {
                    Text(verbatim: approval.command).font(.callout.monospaced()).textSelection(.enabled)
                    if approval.cut {
                        Text("Cut here: too long to show whole, so it can only be denied.").foregroundStyle(.red)
                    }
                }
                // After the command, so that it has been on screen.
                if approval.isPending() {
                    Section {
                        AnswerRow {
                            if !approval.cut {
                                Button("Approve once with \(Biometry.name)") { answer(true) }.primaryOnMac()
                            }
                            Button("Deny", role: .destructive) { answer(false) }
                        }
                        if let problem { Text(verbatim: problem).foregroundStyle(.red) }
                    }
                    .disabled(working)
                }
            }
            .navigationTitle("Command")
            .inlineTitle()
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Close") { dismiss() } } }
        }
        .sheetSize()
    }

    private func answer(_ approve: Bool) {
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                try await session.answerApproval(approval.id, approve: approve)
                dismiss()
            } catch APIError.loggedOut {
                session.forget()
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}
