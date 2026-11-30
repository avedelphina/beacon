import SwiftUI

/// Yolo mode (backend/yolo.py): for some hours Beacon says yes for the owner, to the commands the
/// agent's Hermes holds and to its approval requests up to CL4. The owner switches it on, with Face ID
/// or Touch ID; an operator can only switch it off.
struct YoloSection: View {
    @Environment(Session.self) private var session
    let id: String
    let owner: String?

    @State private var until: Double?
    @State private var known = false  // false on a Beacon without yolo mode: nothing is shown
    @State private var asking: Int?
    @State private var working = false
    @State private var problem: String?

    private var mine: Bool { owner != nil && owner?.lowercased() == session.email?.lowercased() }

    var body: some View {
        if mine || session.role == "operator" {
            Section {
                if let until {
                    LabeledContent("On until") { Text(Date(timeIntervalSince1970: until), format: .dateTime.weekday().hour().minute()) }
                } else {
                    LabeledContent("State", value: known ? "Off" : "…")
                }
                if mine && known {
                    ForEach([1, 4, 24], id: \.self) { hours in
                        Button(until == nil ? "On for \(hours) h…" : "Reset to \(hours) h…") { asking = hours }
                    }
                }
                if until != nil { Button("Switch off", role: .destructive) { set(0) } }
                if let problem { Text(verbatim: problem).foregroundStyle(.red) }
            } header: {
                Text("Yolo mode")
            } footer: {
                Text("While it is on, Beacon approves in the owner's name the commands this agent's Hermes holds and its approval requests up to CL4, without showing them.")
            }
            .disabled(working)
            .task(id: id) { await load() }
            .confirmationDialog("Yolo mode for \(id), \(asking ?? 0) h?",
                                isPresented: Binding(get: { asking != nil }, set: { if !$0 { asking = nil } }),
                                titleVisibility: .visible, presenting: asking) { hours in
                Button("Switch on with \(Biometry.name)", role: .destructive) { set(hours) }
            } message: { _ in
                Text("You will not be asked. Anyone this agent takes instructions from can get a held command run.")
            }
        }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            let on: [String: Double] = try await client.get("/api/yolo")
            until = on[id]
            known = true
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            // An older Beacon has no yolo mode.
        }
    }

    private func set(_ hours: Int) {
        guard let client = session.client else { return }
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                var key: DeviceKey?
                if hours > 0 {
                    guard let found = DeviceKey.load() else {
                        throw APIError.unreadable("This device has no signing key any more. Log out and log in again.")
                    }
                    key = found
                }
                let answer: Switched = try await client.send("PUT", "/api/agents/\(id)/yolo", json: ["hours": hours],
                                                             signedBy: key, reason: "Switch yolo mode on")
                until = answer.until
            } catch APIError.loggedOut {
                session.forget()
            } catch {
                problem = error.localizedDescription
            }
        }
    }

    private nonisolated struct Switched: Decodable, Sendable { let until: Double? }
}
