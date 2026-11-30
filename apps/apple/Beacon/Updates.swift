import Foundation

/// Whether this build updates itself: only one that was given an address and the key its downloads are
/// signed with, which the release workflow does (.github/workflows/mac-release.yml). Anyone else's build
/// of these sources has neither, so it never updates to ours.
nonisolated enum UpdateSettings {
    static func configured(_ info: [String: Any]) -> Bool {
        ["SUFeedURL", "SUPublicEDKey"].allSatisfy { !((info[$0] as? String) ?? "").isEmpty }
    }
}

#if os(macOS)
import AppKit
import Sparkle
import SwiftUI

/// Sparkle: it checks once a day and asks before installing. It installs only what is signed with the
/// key built into this app.
enum Updates {
    /// Nil in a build that has nowhere to update from. First read at launch, which starts the checks.
    static let controller: SPUStandardUpdaterController? = UpdateSettings.configured(Bundle.main.infoDictionary ?? [:])
        ? SPUStandardUpdaterController(startingUpdater: true, updaterDelegate: nil, userDriverDelegate: reminder) : nil
    private static let reminder = Reminder()

    /// Beacon usually has no window and no Dock icon: without this an update found by the daily check
    /// would open behind whatever the person is doing.
    private final class Reminder: NSObject, SPUStandardUserDriverDelegate {
        var supportsGentleScheduledUpdateReminders: Bool { true }

        func standardUserDriverWillHandleShowingUpdate(_ handleShowingUpdate: Bool, forUpdate update: SUAppcastItem,
                                                       state: SPUUserUpdateState) {
            NSApp.setActivationPolicy(.regular)
            NSApp.activate(ignoringOtherApps: true)
        }
    }
}

/// "Check for Updates…" under the app's name in the menu bar.
struct UpdateCommands: Commands {
    var body: some Commands {
        CommandGroup(after: .appInfo) {
            if let controller = Updates.controller {
                Button("Check for Updates…") { controller.checkForUpdates(nil) }
            }
        }
    }
}
#endif
