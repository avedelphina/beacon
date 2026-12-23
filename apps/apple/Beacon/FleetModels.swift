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
    let stuck: Bool?   // reminders did not move it, or only a person can; nothing changed since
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

// The fleet inventory (GET /api/inventory, backend/inventory.py): what each host's sync last
// reported, and where that differs from the record. Operators only; read only.

nonisolated struct FleetRow: Decodable, Identifiable, Sendable, Hashable {
    let id: String
    let host: String
    let via: String?            // the agent whose gateway serves this profile, which reports for it
    let hermes: String?
    let commit: String?
    let runtime: String?        // systemd, launchd, docker
    let plugins: [Plugin]?      // nil: not known (a served profile, or no report)
    let diskFreeMb: Int?
    let diskTotalMb: Int?
    let memFreeMb: Int?
    let memTotalMb: Int?
    let backupLocalAge: Int?    // seconds; nil: no evidence, which is not "never"
    let backupOffhostAge: Int?
    let age: Int?               // seconds since the last report; nil: never
    let freshness: String       // current, stale, not reporting
    let state: String           // the gateway: active, inactive, failed, ...
    let sync: String
    let drift: Drift
    let attention: [String]

    nonisolated struct Plugin: Decodable, Sendable, Hashable {
        let name: String
        let version: String
        let status: String
        let source: String
    }

    nonisolated struct Drift: Decodable, Sendable, Hashable {
        let error: String?
        let hermes: Hermes?
        let settings: [String: String]?   // setting name: match, differs, missing, unknown

        nonisolated struct Hermes: Decodable, Sendable, Hashable {
            let wanted: String
            let status: String
        }
    }
}

nonisolated struct FleetChange: Decodable, Sendable, Hashable {
    let field: String
    let old: String?
    let new: String?
    let at: Double
}

/// The words for what the inventory says, the same as the web page's.
nonisolated enum FleetText {
    static func size(_ mb: Int?) -> String {
        guard let mb else { return "unknown" }
        return mb >= 1024 ? String(format: "%.1f GB", Double(mb) / 1024) : "\(mb) MB"
    }

    static func ago(_ seconds: Int?) -> String {
        guard let s = seconds else { return "never" }
        if s < 120 { return "\(s) s ago" }
        if s < 7200 { return "\((Double(s) / 60).rounded(.toNearestOrAwayFromZero).formatted(.number.precision(.fractionLength(0)))) min ago" }
        if s < 172_800 { return "\((Double(s) / 3600).rounded(.toNearestOrAwayFromZero).formatted(.number.precision(.fractionLength(0)))) h ago" }
        return "\((Double(s) / 86400).rounded(.toNearestOrAwayFromZero).formatted(.number.precision(.fractionLength(0)))) days ago"
    }

    /// No stamp is no evidence either way: not "never".
    static func backup(_ seconds: Int?) -> String { seconds == nil ? "unknown" : ago(seconds) }

    /// What the record declares against what the host reported. "—": the record declares nothing.
    static func record(_ drift: FleetRow.Drift) -> String {
        if drift.error != nil { return "unknown" }
        let verdicts = [drift.hermes?.status].compactMap { $0 } + (drift.settings ?? [:]).values
        if verdicts.isEmpty { return "—" }
        if verdicts.contains(where: { $0 == "differs" || $0 == "missing" }) { return "differs" }
        return verdicts.contains("unknown") ? "unknown" : "matches"
    }

    static func drift(_ drift: FleetRow.Drift) -> String {
        if let error = drift.error { return error }
        var lines = drift.hermes.map { ["Hermes commit \($0.wanted): \($0.status)"] } ?? []
        lines += (drift.settings ?? [:]).sorted { $0.key < $1.key }.map { "\($0.key): \($0.value)" }
        return lines.isEmpty ? "the record declares nothing to compare" : lines.joined(separator: "\n")
    }

    static func change(_ c: FleetChange) -> String { "\(c.field): \(c.old ?? "—") → \(c.new ?? "removed")" }
}
