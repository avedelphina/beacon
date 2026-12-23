import SwiftUI
import UserNotifications

/// Who is logged in where, this person's devices, and logging out.
struct SettingsView: View {
    @Environment(Session.self) private var session
    @Environment(\.dismiss) private var dismiss
    /// Shown from the gear on a phone, which then needs a way to close it.
    var asSheet = false
    @State private var devices: [Device] = []
    @State private var version: Version?
    @State private var problem: String?
    @State private var notifications: UNAuthorizationStatus?
    @Environment(\.scenePhase) private var phase
    @Environment(\.openURL) private var openURL
    @AppStorage("appearance") private var appearance = Appearance.system

    var body: some View {
        BeaconStack {
            Form {
                Section("Logged in") {
                    LabeledContent("Beacon", value: session.server?.host() ?? "-")
                    LabeledContent("Account", value: session.email ?? "-")
                    LabeledContent("Role", value: session.role ?? "-")
                    if let version { LabeledContent("Beacon version", value: version.version) }
                    LabeledContent("App version", value: Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "-")
                }
                Section {
                    ForEach(devices) { device in
                        LabeledContent(device.current ? "\(device.name) (this one)" : device.name,
                                       value: Date(timeIntervalSince1970: device.lastSeenAt).formatted(.relative(presentation: .named)))
                    }
                } header: {
                    Text("Devices")
                } footer: {
                    Text("A device stays logged in until it has not been used for 30 days. Log out a lost one from the web page.")
                }
                Section {
                    LabeledContent("Notifications", value: Self.describe(notifications))
                    if notifications == .denied, let url = Platform.notificationSettings {
                        Button("Open notification settings") { openURL(url) }
                    }
                    if let pushProblem = session.pushProblem { Text(pushProblem).foregroundStyle(.red) }
                } footer: {
                    if notifications == .denied {
                        Text("Without them this device hears nothing about requests that wait for you.")
                    }
                }
                Section("Appearance") {
                    Picker("Appearance", selection: $appearance) {
                        ForEach(Appearance.allCases, id: \.self) { Text($0.name).tag($0) }
                    }
                    .pickerStyle(.segmented).labelsHidden()
                }
                PreviewSection()
                SoundsSection()
                Section {
                    Button("Log out", role: .destructive, action: logOut)
                }
                if let problem { Section { Text(problem).foregroundStyle(.red) } }
            }
            .navigationTitle("Settings")
            .toolbar {
                if asSheet { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
            }
            .task(id: phase) { notifications = await UNUserNotificationCenter.current().notificationSettings().authorizationStatus }
            .task {
                guard let client = session.client else { return }
                version = try? await client.get("/api/version")
                let all: [Device] = (try? await client.get("/api/app/devices")) ?? []
                devices = all.filter { $0.email == session.email }
            }
        }
    }

    static func describe(_ status: UNAuthorizationStatus?) -> String {
        switch status {
        case .authorized, .provisional, .ephemeral: "On"
        case .denied: "Off"
        case .notDetermined: "Not asked yet"
        default: "-"
        }
    }

    /// Deletes this device on Beacon, then forgets it here. If Beacon cannot be reached, the device is
    /// forgotten here anyway; the token left on Beacon expires after 30 days, or an operator removes it.
    private func logOut() {
        Task {
            if let client = session.client, let id = session.deviceId {
                do {
                    let _: Empty = try await client.send("DELETE", "/api/app/devices/\(id)", body: nil)
                } catch {
                    problem = error.localizedDescription
                }
            }
            session.forget()
        }
    }
}

/// Whether this phone's chat notifications show what was said. Off until chosen here.
struct PreviewSection: View {
    @Environment(Session.self) private var session
    @State private var on = PreviewKey.load() != nil
    @State private var working = false
    @State private var problem: String?

    var body: some View {
        Section {
            Toggle("Show message text", isOn: Binding(get: { on }, set: { change($0) })).disabled(working)
            if let problem { Text(problem).foregroundStyle(.red) }
        } header: {
            Text("Chat notifications")
        } footer: {
            Text("The start of an agent's message, encrypted for this device so that Apple cannot read it. Whether a locked screen shows it is set in the system's Settings, under Notifications, Show Previews.")
        }
    }

    private func change(_ wanted: Bool) {
        on = wanted
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                try await session.setPreviews(wanted)
            } catch APIError.loggedOut {
                session.forget()
            } catch {
                problem = error.localizedDescription
                on = PreviewKey.load() != nil
            }
        }
    }
}
