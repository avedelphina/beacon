import CryptoKit
import Security
import SwiftUI
import UserNotifications

/// Notifications from Beacon through APNs (backend/apns.py). A notification holds only the subject
/// (and, for chat on a phone that asked, a sealed start of the message, which the notification
/// extension opens); for a workflow request it also carries the request's ids and a category, which decides the actions:
///
/// - `WF_APPROVE` (approval or review, CL3 and below): Approve and Reject right on the notification.
///   They need the phone unlocked, then run in the background without opening the app.
/// - `WF_HUMAN` (CL4/CL5): only "Review…", which opens the app: Face ID cannot be asked for from a
///   notification action, and Beacon refuses those answers without its signature anyway.
/// - `WF_OPEN` (decision, question, handoff): an answer needs a choice or words, so it opens the app.
/// - `HERMES` (a command an agent's Hermes holds): Deny on the notification; approving takes Face ID, so
///   it opens the app.
/// - `HERMES_Q` (a question of an agent's Hermes): only "Open", since the options differ each time.
/// - `CHAT`: no actions. With iOS's "Show Previews: When Unlocked" a locked screen still names who
///   wrote, and says "New message" instead of the words.
///
/// The names must be the ones Beacon sends; apps/contract/apns.json pins them for the tests.
nonisolated enum Notices {
    static let approveCategory = "WF_APPROVE", humanCategory = "WF_HUMAN", openCategory = "WF_OPEN", chatCategory = "CHAT", hermesCategory = "HERMES", questionCategory = "HERMES_Q"
    static let approveAction = "APPROVE", rejectAction = "REJECT", openAction = "OPEN", denyAction = "DENY"

    static func categories() -> Set<UNNotificationCategory> {
        let open = UNNotificationAction(identifier: openAction, title: "Open", options: [.foreground])
        let approve = UNNotificationAction(identifier: approveAction, title: "Approve", options: [.authenticationRequired],
                                           icon: UNNotificationActionIcon(systemImageName: "checkmark"))
        let reject = UNNotificationAction(identifier: rejectAction, title: "Reject", options: [.authenticationRequired, .destructive],
                                          icon: UNNotificationActionIcon(systemImageName: "xmark"))
        let review = UNNotificationAction(identifier: openAction, title: "Review with \(Biometry.name)…", options: [.foreground],
                                          icon: UNNotificationActionIcon(systemImageName: Biometry.name == "Touch ID" ? "touchid" : "faceid"))
        let deny = UNNotificationAction(identifier: denyAction, title: "Deny", options: [.authenticationRequired, .destructive],
                                        icon: UNNotificationActionIcon(systemImageName: "xmark"))
        return [
            UNNotificationCategory(identifier: hermesCategory, actions: [deny, review], intentIdentifiers: []),
            UNNotificationCategory(identifier: questionCategory, actions: [open], intentIdentifiers: []),
            UNNotificationCategory(identifier: approveCategory, actions: [approve, reject, open], intentIdentifiers: []),
            UNNotificationCategory(identifier: humanCategory, actions: [review], intentIdentifiers: []),
            UNNotificationCategory(identifier: openCategory, actions: [open], intentIdentifiers: []),
            UNNotificationCategory(identifier: chatCategory, actions: [], intentIdentifiers: [],
                                   hiddenPreviewsBodyPlaceholder: "New message", options: [.hiddenPreviewsShowTitle]),
        ]
    }

    /// The workflow request a notification is about, if any.
    static func workflowID(_ userInfo: [AnyHashable: Any]) -> Int? {
        (userInfo["beacon"] as? [String: Any])?["workflow"] as? Int
    }

    /// The held command a notice is about, if it is one.
    static func approvalID(_ userInfo: [AnyHashable: Any]) -> Int? {
        (userInfo["beacon"] as? [String: Any])?["approval"] as? Int
    }

    /// The question a notice is about, if it is one.
    static func questionID(_ userInfo: [AnyHashable: Any]) -> Int? {
        (userInfo["beacon"] as? [String: Any])?["question"] as? Int
    }

    /// The agent whose secrets a notice is about, if it is one.
    static func secretsAgent(_ userInfo: [AnyHashable: Any]) -> String? {
        chat(userInfo) == nil ? (userInfo["beacon"] as? [String: Any])?["agent"] as? String : nil
    }

    /// The conversation a notice is about, if it is a chat message. Such a notice names the agent too.
    static func chat(_ userInfo: [AnyHashable: Any]) -> ChatTarget? {
        guard let about = userInfo["beacon"] as? [String: Any], let thread = about["thread"] as? Int,
              let agent = about["agent"] as? String else { return nil }
        return ChatTarget(agent: agent, thread: thread)
    }

    /// The project a notice is about, if it is one.
    static func projectID(_ userInfo: [AnyHashable: Any]) -> Int? {
        (userInfo["beacon"] as? [String: Any])?["project"] as? Int
    }

    /// The cards a "not moving" notice is about, if it is one.
    static func cardIDs(_ userInfo: [AnyHashable: Any]) -> [Int]? {
        (userInfo["beacon"] as? [String: Any])?["cards"] as? [Int]
    }

    static func tokenHex(_ token: Data) -> String { Signing.hex(token) }

    /// Which APNs Beacon must use for this build: Xcode's (debug) builds get sandbox tokens,
    /// TestFlight and App Store builds production ones. On a Mac the build says itself: a copy signed
    /// for development (also a Release one, installed by hand) holds a sandbox token whatever the
    /// configuration, and a wrong answer makes Apple refuse every notice as a bad device token.
    static var environment: String {
        #if os(macOS)
        if let task = SecTaskCreateFromSelf(nil),
           let value = SecTaskCopyValueForEntitlement(task, "com.apple.developer.aps-environment" as CFString, nil) as? String {
            return value == "development" ? "sandbox" : "production"
        }
        return "production"
        #elseif DEBUG
        "sandbox"
        #else
        "production"
        #endif
    }
}

#if os(macOS)
typealias PlatformApplicationDelegate = NSApplicationDelegate
#else
typealias PlatformApplicationDelegate = UIApplicationDelegate
#endif

final class AppDelegate: NSObject, PlatformApplicationDelegate, UNUserNotificationCenterDelegate {
    let session = Session()
    #if os(macOS)
    let menu = MenuModel()
    #endif

    private func listen() {
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.setNotificationCategories(Notices.categories())
    }

    #if os(macOS)
    // Before launching ends, or the notification that opened the app is missed.
    func applicationWillFinishLaunching(_ notification: Notification) { listen() }

    func applicationDidFinishLaunching(_ notification: Notification) {
        DockIcon.follow()
        DockIcon.closeIfStartedAtLogin()
        _ = Updates.controller
        Task { await menu.watch(session) }
    }

    // The menu bar stays when the window is closed.
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func application(_ application: NSApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        Task { await session.registerPush(deviceToken) }
    }

    func application(_ application: NSApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        session.pushProblem = error.localizedDescription
    }
    #else
    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        listen()
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        Task { await session.registerPush(deviceToken) }
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        session.pushProblem = error.localizedDescription
    }
    #endif

    /// In the foreground: show it anyway, and refresh the list, since it is news about it.
    func userNotificationCenter(_ center: UNUserNotificationCenter,
                                willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        session.refreshes += 1
        #if os(macOS)
        Task { await menu.refresh(session) }
        #endif
        return [.banner, .list, .sound]
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let content = response.notification.request.content
        #if os(macOS)
        // What is to be shown needs a window; a Deny from the notice does not.
        defer { if session.wantsWindow { session.showWindow?() } }
        #endif
        if let held = Notices.approvalID(content.userInfo) {
            guard response.actionIdentifier == Notices.denyAction else {
                session.openApproval = held
                return
            }
            let note = UNMutableNotificationContent()
            do {
                try await session.answerApproval(held, approve: false)
                note.title = "Denied"
            } catch {
                note.title = "Not denied: \(error.localizedDescription)"
            }
            try? await UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: "approval-\(held)", content: note, trigger: nil))
            return
        }
        if let asked = Notices.questionID(content.userInfo) {
            session.openQuestion = asked
            return
        }
        guard let id = Notices.workflowID(content.userInfo) else {
            // Any other notice: the app opens, at what it is about if Beacon said.
            session.openSecrets = Notices.secretsAgent(content.userInfo)
            session.openProject = Notices.projectID(content.userInfo)
            session.openChat = Notices.chat(content.userInfo)
            session.openCards = Notices.cardIDs(content.userInfo)
            return
        }
        switch response.actionIdentifier {
        case Notices.approveAction, Notices.rejectAction:
            let result = await session.answerFromNotice(id, approve: response.actionIdentifier == Notices.approveAction)
            let note = UNMutableNotificationContent()
            note.title = result
            note.threadIdentifier = content.threadIdentifier
            try? await UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: "answer-\(id)", content: note, trigger: nil))
        default:
            session.openRequest = id
        }
    }
}

/// How many things wait on this person, as Beacon counts them.
nonisolated struct Waiting: Decodable, Sendable, Equatable {
    var requests = 0
    var chats = 0
}

extension Session {
    /// The number on the app's icon. An older Beacon has no count (404): the requests list sets it then.
    func refreshBadge() async {
        guard let client, loggedIn, let now: Waiting = try? await client.get("/api/app/badge") else { return }
        waiting = now
        try? await UNUserNotificationCenter.current().setBadgeCount(now.requests + now.chats)
    }

    /// Asks once for permission, then registers with APNs each launch (Apple may change the token).
    func startNotifications() async {
        let center = UNUserNotificationCenter.current()
        let granted = (try? await center.requestAuthorization(options: [.alert, .sound, .badge])) ?? false
        if granted { Platform.registerForRemoteNotifications() }
    }

    /// Allowed in the system's Settings after the first launch: register without asking again.
    func resumeNotifications() async {
        let settings = await UNUserNotificationCenter.current().notificationSettings()
        if settings.authorizationStatus == .authorized { Platform.registerForRemoteNotifications() }
    }

    func registerPush(_ token: Data) async {
        guard let client, loggedIn else { return }
        do {
            let _: Empty = try await client.send("PUT", "/api/app/devices/self/apns",
                                                 json: ["token": Notices.tokenHex(token), "env": Notices.environment])
            pushProblem = nil
        } catch {
            pushProblem = error.localizedDescription
        }
        try? await sendSounds()  // this registration may be a new device to Beacon; an older one answers 404
        if PreviewKey.load() != nil { try? await sendPreviewKey() }
    }

    /// Message text in chat notifications, on or off: this phone's key to Beacon, or none.
    func setPreviews(_ on: Bool) async throws {
        if on {
            let key = SymmetricKey(size: .bits256).withUnsafeBytes { Data($0) }
            guard PreviewKey.save(key) else { throw APIError.unreadable("The Keychain would not keep the key.") }
            do { try await sendPreviewKey() } catch {
                PreviewKey.forget()
                throw error
            }
        } else {
            PreviewKey.forget()  // first: without the key nothing is shown, whatever Beacon does
            try await sendPreviewKey()
        }
    }

    private func sendPreviewKey() async throws {
        guard let client, loggedIn else { return }
        let _: Empty = try await client.send("PUT", "/api/app/devices/self/preview",
                                             json: ["key": PreviewKey.load()?.base64EncodedString()])
    }

    /// Approve or Reject from the notification. What is approved is the request's plan as Beacon has
    /// it now, by its current revision and hash. Only approvals and reviews up to CL3: anything else
    /// is refused here and sent to the app, even if a notification somehow offered the action.
    func answerFromNotice(_ id: Int, approve: Bool) async -> String {
        guard let client, loggedIn else { return "Log in to Beacon to answer." }
        do {
            let request: WorkflowRequest = try await client.get("/api/workflows/\(id)")
            guard request.isOpen else { return "“\(request.title)” is already \(request.state.replacingOccurrences(of: "_", with: " "))." }
            guard !request.needsFaceID, ["approval", "review"].contains(request.kind) else {
                return "“\(request.title)” needs you in the app: open Beacon to answer."
            }
            let _: Empty = try await client.send("POST", "/api/workflows/\(id)/respond",
                                                 json: WorkflowAnswer(approve ? "approved" : "rejected", to: request))
            refreshes += 1
            return "\(approve ? "Approved" : "Rejected"): “\(request.title)”"
        } catch {
            return "Not answered: \(error.localizedDescription)"
        }
    }
}
