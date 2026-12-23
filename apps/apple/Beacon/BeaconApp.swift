import SwiftUI
import UserNotifications

@main
struct BeaconApp: App {
    // The delegate owns the session: notifications arrive there, before or without any view.
    #if os(macOS)
    @NSApplicationDelegateAdaptor private var delegate: AppDelegate
    #else
    @UIApplicationDelegateAdaptor private var delegate: AppDelegate
    #endif

    init() { Platform.styleTitles() }

    var body: some Scene {
        #if os(macOS)
        // One window, which the menu bar can bring back after it is closed.
        Window("Beacon", id: "main") {
            RootView().modifier(KeepsWindowOpener()).environment(delegate.session).macForms()
        }
        .defaultSize(width: 1100, height: 760)
        // Also after quitting with it closed: opening the app shows it. A start at login closes it again.
        .defaultLaunchBehavior(.presented)
        .commands { UpdateCommands() }
        MenuBarExtra {
            MenuPanel(menu: delegate.menu).environment(delegate.session).beaconLook()
        } label: {
            MenuIcon(session: delegate.session)
        }
        .menuBarExtraStyle(.window)
        #else
        WindowGroup {
            RootView().environment(delegate.session)
        }
        #endif
    }
}

/// Who is logged in, to which Beacon. The token is in the Keychain; the rest is not secret.
@Observable
final class Session {
    var server: URL? { didSet { UserDefaults.standard.set(server?.absoluteString, forKey: "server") } }
    var email: String? { didSet { UserDefaults.standard.set(email, forKey: "email") } }
    var role: String? { didSet { UserDefaults.standard.set(role, forKey: "role") } }
    var deviceId: String? { didSet { UserDefaults.standard.set(deviceId, forKey: "deviceId") } }
    private(set) var token: String?
    /// Set when this Beacon speaks an API the app does not know: nothing else is shown then.
    var incompatible: String?
    /// A request to show, from a tapped notification.
    var openRequest: Int?
    /// A held command to show, from a tapped notification.
    var openApproval: Int?
    /// A question to show, from a tapped notification.
    var openQuestion: Int?
    /// An agent whose secrets to show, from a tapped notification ("alpha has a secret for you").
    var openSecrets: String?
    /// A project to show, from a tapped notification.
    var openProject: Int?
    /// An agent, or its row in the fleet, to show, from a link (AppLinks.swift).
    var openAgent: String?
    var openFleet: String?
    /// A tab to show, from the Mac's menu bar.
    var openTab: MainView.Tabs?
    #if os(macOS)
    /// Opens the window, or brings it forward (set by the window's first view).
    @ObservationIgnored var showWindow: (() -> Void)?
    /// Something to show that only a window can.
    var wantsWindow: Bool {
        openRequest != nil || openApproval != nil || openQuestion != nil || openSecrets != nil
            || openProject != nil || openChat != nil || openCards != nil
            || openAgent != nil || openFleet != nil
    }
    #endif
    /// A conversation to show, from a tapped notification ("alpha sent you a message").
    var openChat: ChatTarget?
    /// Cards to show, from a tapped notification ("2 board cards not moving").
    var openCards: [Int]?
    /// What a conversation started from a card or request begins with.
    var chatDraft: String?
    /// Which agents this person can chat with, as the Chats tab last heard (names only).
    var chatAgents: [String] = UserDefaults.standard.stringArray(forKey: "chatAgents") ?? [] {
        didSet { UserDefaults.standard.set(chatAgents, forKey: "chatAgents") }
    }
    /// What waits on this person (GET /api/app/badge): the app icon's number and the tabs'.
    var waiting = Waiting()
    /// Agents' names and pictures (GET /api/profiles).
    var profiles: [String: Profile] = [:]
    /// Bumped when something changed the requests (a notice arrived, an answer from a notification).
    var refreshes = 0
    var pushProblem: String?

    init() {
        ChatFiles.clear()  // nothing fetched to look at outlives the app's last run
        let defaults = UserDefaults.standard
        server = defaults.string(forKey: "server").flatMap(URL.init(string:))
        email = defaults.string(forKey: "email")
        role = defaults.string(forKey: "role")
        deviceId = defaults.string(forKey: "deviceId")
        token = Keychain.get("token").flatMap { String(data: $0, encoding: .utf8) }
    }

    var loggedIn: Bool { server != nil && token != nil }
    var client: Client? { server.map { Client(server: $0, token: token) } }

    func loggedIn(_ result: LoginResult, at server: URL) throws {
        try Keychain.set(Data(result.token.utf8), for: "token")
        token = result.token
        self.server = server
        email = result.email
        role = result.role
        deviceId = result.deviceId
    }

    /// Forget the login here. The server side (the device row) is deleted by Settings' log out, or
    /// expires on its own; a 401 means it is gone already.
    func forget() {
        Keychain.delete("token")
        DeviceKey.forget()
        token = nil
        deviceId = nil
        role = nil
        // A logged-out phone shows nothing of Beacon's: no more notices, none left on the lock screen.
        Platform.unregisterForRemoteNotifications()
        UNUserNotificationCenter.current().removeAllDeliveredNotifications()
        UNUserNotificationCenter.current().setBadgeCount(0)
        waiting = Waiting()
        chatAgents = []
        profiles = [:]
        try? FileManager.default.removeItem(at: Shared.folder)
        PreviewKey.forget()
    }

    /// Checks that this Beacon's `api` is one the app understands. Called after login and at launch.
    func checkVersion() async {
        guard let client else { return }
        do {
            let version: Version = try await client.get("/api/version")
            incompatible = (version.api ?? 0) == supportedAPI ? nil
                : (version.api ?? 0) > supportedAPI ? "This Beacon (\(version.version)) is newer than the app understands. Update the app."
                : "This Beacon (\(version.version)) is too old for the app. Update Beacon."
        } catch APIError.loggedOut {
            forget()
        } catch {
            // Offline or unreachable: the screens say so when they load.
        }
    }
}

struct RootView: View {
    @Environment(Session.self) private var session

    var body: some View {
        content.onOpenURL { url in if let link = AppLink(url) { session.open(link) } }.beaconLook()
    }

    @ViewBuilder private var content: some View {
        if let problem = session.incompatible {
            ContentUnavailableView("Update needed", systemImage: "arrow.triangle.2.circlepath", description: Text(problem))
        } else if session.loggedIn {
            MainView().task {
                await session.checkVersion()
                await session.startNotifications()
                #if os(macOS)
                LoginItem.registerOnce()
                #endif
            }
        } else {
            LoginView()
        }
    }
}

/// A tab bar on iPhone; on iPad the same tabs can be a sidebar.
struct MainView: View {
    @Environment(Session.self) private var session
    @Environment(\.scenePhase) private var phase
    @Environment(\.horizontalSizeClass) private var width
    @State private var tab = Tabs.requests

    enum Tabs: Hashable { case requests, chats, agents, board, projects, settings }

    var body: some View {
        TabView(selection: $tab) {
            Tab("Requests", systemImage: "tray", value: Tabs.requests) { RequestsSplitView() }
                .badge(session.waiting.requests)
            Tab("Chats", systemImage: "bubble.left.and.bubble.right", value: Tabs.chats) { ChatsView() }
                .badge(session.waiting.chats)
            Tab("Agents", systemImage: "cpu", value: Tabs.agents) { AgentsTab() }
            Tab("Board", systemImage: "rectangle.stack", value: Tabs.board) { BoardView() }
            Tab("Projects", systemImage: "flag", value: Tabs.projects) { ProjectsView() }
            // A phone's tab bar holds five: there Settings is the gear on Requests.
            if width != .compact {
                Tab("Settings", systemImage: "gearshape", value: Tabs.settings) { SettingsView().readableWidth() }
            }
        }
        .tabViewStyle(.sidebarAdaptable)
        .beaconSurfaces()
        // Every form with a text field: drag down to put the keyboard away.
        .scrollDismissesKeyboard(.interactively)
        .onChange(of: phase) {
            if phase == .active { Task { await session.resumeNotifications() } }
            Task { await session.refreshBadge() }
        }
        // At launch, after a notice, and when moving between tabs (something may have been read or answered).
        .task(id: "\(session.refreshes)-\(tab)") {
            await session.refreshBadge()
            await session.refreshProfiles()
        }
        // A tapped notification is about a request, whichever tab was open.
        .onChange(of: session.openRequest, initial: true) { if session.openRequest != nil { tab = .requests } }
        .onChange(of: session.openApproval, initial: true) { if session.openApproval != nil { tab = .requests } }
        .onChange(of: session.openQuestion, initial: true) { if session.openQuestion != nil { tab = .requests } }
        .onChange(of: session.openSecrets, initial: true) { if session.openSecrets != nil { tab = .agents } }
        .onChange(of: session.openProject, initial: true) { if session.openProject != nil { tab = .projects } }
        .onChange(of: session.openAgent, initial: true) { if session.openAgent != nil { tab = .agents } }
        .onChange(of: session.openFleet, initial: true) { if session.openFleet != nil { tab = .agents } }
        .onChange(of: session.openChat, initial: true) { if session.openChat != nil { tab = .chats } }
        .onChange(of: session.openCards, initial: true) { if session.openCards != nil { tab = .board } }
        .onChange(of: session.openTab, initial: true) {
            if let asked = session.openTab {
                tab = asked
                session.openTab = nil
            }
        }
    }
}
