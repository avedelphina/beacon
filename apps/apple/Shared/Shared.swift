import CryptoKit
import Foundation
import Security

// What the app and its notification extension both use: the folder they share (agents' names and
// pictures), this phone's preview key, and what a chat notification says (backend/apns.py).

nonisolated enum Shared {
    /// "group.<the app's bundle id>": the extension's own id is the app's plus ".notifications".
    static var group: String {
        var id = Bundle.main.bundleIdentifier ?? ""
        if id.hasSuffix(".notifications") { id.removeLast(".notifications".count) }
        return "group." + id
    }

    /// Where names and pictures are kept (nothing secret). Without the app group, as in an unsigned
    /// build, the app's own caches.
    static var folder: URL {
        let base = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group)
            ?? FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        return base.appending(path: "agents", directoryHint: .isDirectory)
    }

    static func picture(_ id: String, in folder: URL = folder) -> URL { folder.appending(path: "\(id).img") }

    static func saveNames(_ names: [String: String], in folder: URL = folder) {
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try? JSONEncoder().encode(names).write(to: folder.appending(path: "names.json"))
    }

    static func name(_ id: String, in folder: URL = folder) -> String? {
        (try? Data(contentsOf: folder.appending(path: "names.json")))
            .flatMap { try? JSONDecoder().decode([String: String].self, from: $0)[id] }
    }
}

/// This phone's key for message previews: made when the person turns them on, given to Beacon, gone
/// at log out. In the app group's keychain so the extension can read it, also while locked.
nonisolated enum PreviewKey {
    private static var item: [CFString: Any] {
        [kSecClass: kSecClassGenericPassword, kSecUseDataProtectionKeychain: true, kSecAttrService: "beacon", kSecAttrAccount: "preview-key",
         kSecAttrAccessGroup: Shared.group]
    }

    static func load() -> Data? {
        var query = item
        query[kSecReturnData] = true
        var found: CFTypeRef?
        return SecItemCopyMatching(query as CFDictionary, &found) == errSecSuccess ? found as? Data : nil
    }

    /// False when the Keychain would not keep it.
    static func save(_ key: Data) -> Bool {
        forget()
        var attributes = item
        attributes[kSecValueData] = key
        attributes[kSecAttrAccessible] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        return SecItemAdd(attributes as CFDictionary, nil) == errSecSuccess
    }

    static func forget() { SecItemDelete(item as CFDictionary) }
}

/// A chat notification's own part.
nonisolated struct ChatNotice: Equatable {
    let thread: Int
    let writer: String   // whose words: the conversation's agent, or the one named with "@"
    let sealed: String?

    init?(_ userInfo: [AnyHashable: Any]) {
        guard let about = userInfo["beacon"] as? [String: Any], let thread = about["thread"] as? Int,
              let agent = about["agent"] as? String else { return nil }
        self.thread = thread
        writer = about["from"] as? String ?? agent
        sealed = about["preview"] as? String
    }

    /// The start of the message, if this phone's key opens it.
    func preview(_ key: Data?) -> String? {
        guard let sealed, let key, let combined = Data(base64Encoded: sealed),
              let box = try? AES.GCM.SealedBox(combined: combined),
              let plain = try? AES.GCM.open(box, using: SymmetricKey(data: key), authenticating: Data("chat:\(thread)".utf8))
        else { return nil }
        return String(data: plain, encoding: .utf8)
    }
}
