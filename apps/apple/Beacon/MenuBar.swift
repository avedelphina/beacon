#if os(macOS)
import AppKit
import ServiceManagement
import SwiftUI

// The Mac's menu bar: what waits on this person, answered there where it can be read whole.
// The icon is always there; the app is in the Dock only while it has a window.

/// What waits, kept whether or not a window is open.
@Observable
final class MenuModel {
    var approvals: [HermesApproval] = []
    var questions: [HermesQuestion] = []
    var requests: [WorkflowRequest] = []
    var problem: String?
    private(set) var answering: Set<Int> = []  // held commands being answered

    /// Looks every so often. The counts are cheap; the lists are asked for only while something waits.
    func watch(_ session: Session) async {
        while !Task.isCancelled {
            await refresh(session)
            try? await Task.sleep(for: .seconds(15))
        }
    }

    func refresh(_ session: Session, all: Bool = false) async {
        guard session.loggedIn, let client = session.client else {
            approvals = []
            questions = []
            requests = []
            return
        }
        await session.refreshBadge()
        guard all || session.waiting.requests > 0 || !(approvals.isEmpty && questions.isEmpty && requests.isEmpty) else { return }
        do {
            let pending: [WorkflowRequest] = try await client.get("/api/workflows?state=pending")
            requests = RequestsSplitView.split(pending, me: session.email).mine
            // An older Beacon has neither (404).
            let held: [HermesApproval] = (try? await client.get("/api/hermes-approvals")) ?? []
            approvals = held.filter { $0.isPending() }
            let asked: [HermesQuestion] = (try? await client.get("/api/hermes-questions")) ?? []
            questions = asked.filter { $0.isPending() }
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            problem = error.localizedDescription
        }
    }

    /// Here, not in the panel: the Touch ID prompt may close the panel while this still runs.
    func answer(_ approval: HermesApproval, approve: Bool, _ session: Session) {
        guard answering.insert(approval.id).inserted else { return }
        problem = nil
        Task {
            defer { answering.remove(approval.id) }
            do {
                try await session.answerApproval(approval.id, approve: approve)
            } catch APIError.loggedOut {
                session.forget()
            } catch {
                problem = error.localizedDescription
            }
            await refresh(session, all: true)
        }
    }
}

struct MenuIcon: View {
    let session: Session

    var body: some View {
        let count = session.loggedIn ? session.waiting.requests + session.waiting.chats : 0
        HStack(spacing: 3) {
            // The lighthouse as a template image (Assets: MenuBarIcon): the menu bar tints it, light or dark.
            Image("MenuBarIcon").renderingMode(.template)
            if count > 0 { Text(verbatim: "\(count)") }
        }
        .accessibilityLabel(count > 0 ? "Beacon, \(count) waiting" : "Beacon")
    }
}

struct MenuPanel: View {
    @Environment(Session.self) private var session
    let menu: MenuModel
    @State private var startsAtLogin = LoginItem.isOn

    private var nothing: Bool {
        menu.approvals.isEmpty && menu.questions.isEmpty && menu.requests.isEmpty && session.waiting.chats == 0
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if !session.loggedIn {
                Text("Open Beacon to log in.").foregroundStyle(.secondary)
            } else {
                ScrollView { items }
                    .frame(maxHeight: 480)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let problem = menu.problem { Text(verbatim: problem).font(.caption).foregroundStyle(.red) }
            Divider()
            HStack {
                Button("Open Beacon") { session.showWindow?() }
                Spacer()
                Toggle("Start at login", isOn: Binding(get: { startsAtLogin }, set: { on in
                    do { try LoginItem.set(on) } catch { menu.problem = error.localizedDescription }
                    startsAtLogin = LoginItem.isOn
                }))
                .toggleStyle(.checkbox)
                Button("Quit") { NSApp.terminate(nil) }
            }
        }
        .padding(12)
        .frame(width: 380)
        .onAppear {
            startsAtLogin = LoginItem.isOn
            menu.problem = nil
            Task { await menu.refresh(session, all: true) }
        }
    }

    private var items: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(menu.approvals, id: \.rowID) { command($0) }
            ForEach(menu.questions, id: \.rowID) { question($0) }
            ForEach(menu.requests) { request in
                Button { open { session.openRequest = request.id } } label: {
                    box {
                        RequesterLine(id: request.requester)
                        Text(verbatim: request.title).lineLimit(2)
                        Text("\(request.kind.capitalized) · CL\(request.clearance)").font(.caption).foregroundStyle(.secondary)
                    }
                    .contentShape(.rect)
                }
                .buttonStyle(.plain)
            }
            if session.waiting.chats > 0 {
                Button(session.waiting.chats == 1 ? "1 conversation has news" : "\(session.waiting.chats) conversations have news",
                       systemImage: "bubble.left.and.bubble.right") { open { session.openTab = .chats } }
            }
            if nothing { Text("Nothing waits on you.").foregroundStyle(.secondary) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func command(_ approval: HermesApproval) -> some View {
        box {
            heading(approval.agent, until: approval.expiresAt)
            if !approval.origin.isEmpty || !approval.reason.isEmpty {
                Text(verbatim: [approval.origin, approval.reason].filter { !$0.isEmpty }.joined(separator: " — "))
                    .font(.caption).foregroundStyle(.secondary)
            }
            let whole = !approval.cut && Menus.showsWhole(approval.command)
            Text(verbatim: approval.command).font(.callout.monospaced()).textSelection(.enabled)
                .lineLimit(whole ? nil : 4)
                .fixedSize(horizontal: false, vertical: true)
            HStack {
                // Approving is only offered under the whole command.
                if whole {
                    Button("Approve once with \(Biometry.name)") { menu.answer(approval, approve: true, session) }
                        .buttonStyle(.borderedProminent)
                } else {
                    Button("Review…") { open { session.openApproval = approval.id } }
                }
                Button("Deny", role: .destructive) { menu.answer(approval, approve: false, session) }
            }
            .disabled(menu.answering.contains(approval.id))
        }
    }

    private func question(_ question: HermesQuestion) -> some View {
        box {
            heading(question.agent, until: question.expiresAt)
            let whole = !question.choices.isEmpty && Menus.showsWhole(question.question)
            Text(AgentText.render(question.question)).lineLimit(whole ? nil : 4)
                .fixedSize(horizontal: false, vertical: true)
            if whole {
                QuestionChoices(question: question, ownWords: false) { menu.questions.removeAll { $0.id == question.id } }
                    .id(question.id)
            }
            Button(whole ? "Another answer…" : "Answer…") { open { session.openQuestion = question.id } }
        }
    }

    private func heading(_ agent: String, until: Double) -> some View {
        HStack {
            RequesterLine(id: agent)
            Spacer()
            Text(Date(timeIntervalSince1970: until), style: .timer).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                .multilineTextAlignment(.trailing)
        }
    }

    private func box(@ViewBuilder _ content: () -> some View) -> some View {
        VStack(alignment: .leading, spacing: 6) { content() }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.quaternary.opacity(0.5), in: .rect(cornerRadius: 10))
    }

    private func open(_ target: () -> Void) {
        target()
        session.showWindow?()
    }
}

/// Keeps the way to open the window again: only a view is given one.
struct KeepsWindowOpener: ViewModifier {
    @Environment(Session.self) private var session
    @Environment(\.openWindow) private var openWindow

    func body(content: Content) -> some View {
        content.onAppear {
            session.showWindow = {
                NSApp.setActivationPolicy(.regular)
                openWindow(id: "main")
                NSApp.activate(ignoringOtherApps: true)
            }
        }
    }
}

enum DockIcon {
    private static var windows: [NSWindow] {
        NSApp.windows.filter { $0.styleMask.contains(.titled) && !($0 is NSPanel) }  // not the menu's panel
    }

    static func follow() {
        for name in [NSWindow.didBecomeKeyNotification, NSWindow.willCloseNotification] {
            NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { _ in
                // After the window has closed: while it is closing it still counts as open.
                Task { @MainActor in
                    let open = windows.contains { $0.isVisible || $0.isMiniaturized }
                    NSApp.setActivationPolicy(open ? .regular : .accessory)
                }
            }
        }
    }

    /// Started with the Mac: only the menu bar, until asked.
    static func closeIfStartedAtLogin() {
        let event = NSAppleEventManager.shared().currentAppleEvent
        guard event?.eventID == kAEOpenApplication,
              event?.paramDescriptor(forKeyword: keyAEPropData)?.enumCodeValue == keyAELaunchedAsLogInItem else { return }
        DispatchQueue.main.async { windows.forEach { $0.close() } }
    }
}

enum LoginItem {
    static var isOn: Bool { SMAppService.mainApp.status == .enabled }

    static func set(_ on: Bool) throws {
        if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
    }

    /// Once, for the installed app; turned off, it stays off. A build run from Xcode adds nothing.
    static func registerOnce() {
        guard Bundle.main.bundlePath.hasPrefix("/Applications/"), !UserDefaults.standard.bool(forKey: "loginItemOffered") else { return }
        UserDefaults.standard.set(true, forKey: "loginItemOffered")
        try? set(true)
    }
}
#endif
