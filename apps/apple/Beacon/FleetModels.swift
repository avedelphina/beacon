import Foundation

// Agents and the board (shapes pinned by apps/contract/). A member gets trimmed answers
// (backend/members.py), so what only an operator sees is optional here.

nonisolated struct Agent: Decodable, Identifiable, Sendable, Hashable {
    let id: String
    let type: String
    let host: String
    let profile: String?
    let owner: String?
    let tags: [String]
    let notes: String?
    let memberLogs: Bool?
    let reach: Reach?

    nonisolated struct Reach: Decodable, Sendable, Hashable {
        let network: String?
        let board: Bool?
        let endpoint: String?  // operators only
        // Chat settings (operators only; an older Beacon has none).
        let chat: Bool?
        let chatLocal: Bool?
        let chatIds: [String]?
        let chatApprovals: Bool?
    }
}

nonisolated struct Availability: Decodable, Sendable {
    let state: String  // online, sync-only, offline, away, no-a2a, client
    let detail: String?
    let lastPullSecondsAgo: Double?
}

nonisolated struct AgentStatus: Decodable, Sendable {
    let state: String  // active, inactive, failed, crashlooping, not-installed, unreachable, unknown
    let activeState: String?
    let subState: String?
    let since: String?
    let detail: String?
}

nonisolated struct HealthEvent: Decodable, Sendable {
    let state: String
    let detail: String?
    let at: Double
}

nonisolated struct Logs: Decodable, Sendable { let text: String }

/// Where to open a terminal on an agent's host, if anywhere (backend/terminal.py).
nonisolated struct TerminalLink: Decodable, Sendable {
    let url: String?
    /// Only a web page over https is opened.
    var page: URL? { url.flatMap(URL.init(string:)).flatMap { $0.scheme == "https" ? $0 : nil } }
}

/// What an action that needs confirmation answers first (backend/app.py, _confirm_gate).
nonisolated struct WouldRun: Decodable, Sendable {
    let wouldRun: Bool
    let clearance: String
    let detail: String
}

nonisolated struct CommandResult: Decodable, Sendable {
    let ok: Bool
    let output: String
}

nonisolated struct CardSummary: Decodable, Identifiable, Sendable, Hashable {
    let id: Int
    let title: String
    let state: String
    let assignee: String?
    let project: String?
    let blockedReason: String?
    let waitingOn: String?
    let blockedByCount: Int?
    let updatedAt: Double
    let helpBy: String?
    let stuck: Bool?   // people were told it is not moving, and nothing changed since
}

nonisolated struct CardEvent: Decodable, Identifiable, Sendable {
    let id: Int
    let author: String
    let kind: String
    let body: String?
    let createdAt: Double
}

nonisolated enum Board {
    /// The columns of the web page, in its order (backend/board.py, STATES).
    static let states = ["todo", "doing", "blocked", "review", "done"]
    /// A blocked card must say why (backend/board.py, BLOCKED_REASONS).
    static let blockedReasons = ["unclear", "waiting", "cannot"]

    /// One column's cards: what is not moving first, else as Beacon ordered them.
    static func column(_ cards: [CardSummary], _ state: String) -> [CardSummary] {
        let column = cards.filter { $0.state == state }
        return column.filter { $0.stuck == true } + column.filter { $0.stuck != true }
    }

    /// A dragged card, as text. Prefixed, so that other dragged text is not taken for one.
    static func dragged(_ id: Int) -> String { "beacon-card:\(id)" }
    static func droppedCard(_ text: String) -> Int? {
        text.hasPrefix("beacon-card:") ? Int(text.dropFirst("beacon-card:".count)) : nil
    }
}

/// A change to a card. Only what is set is sent: the rest is left as it is.
nonisolated struct CardChange: Encodable, Sendable {
    var state: String?
    var blockedReason: String?
    var waitingOn: String?

    enum CodingKeys: String, CodingKey { case state, blockedReason = "blocked_reason", waitingOn = "waiting_on" }
}
