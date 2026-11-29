import PhotosUI
import SwiftUI

// Agents' names and pictures (backend/profiles.py). Presentation only: the id stays what everything
// goes by, and is shown beside the name wherever you decide something.

nonisolated struct Profile: Decodable, Sendable, Equatable {
    let name: String?
    let avatar: Int?       // the picture's version, nil: none
    let setHere: Bool?     // a person set it; otherwise it is the agent's own
}

nonisolated enum Profiles {
    static let side: CGFloat = 256

    static func name(_ id: String, _ profiles: [String: Profile]) -> String { profiles[id]?.name ?? id }

    /// "Name (id)", or just the id.
    static func nameAndID(_ id: String, _ profiles: [String: Profile]) -> String {
        profiles[id]?.name.map { "\($0) (\(id))" } ?? id
    }

    /// A colour for an agent without a picture: the same every time.
    static func hue(_ id: String) -> Double { Double(id.unicodeScalars.reduce(UInt32(7)) { $0 &* 31 &+ $1.value } % 360) / 360 }

    /// The picked picture as a small square JPEG.
    static func square(_ image: UIImage) -> Data? {
        let short = min(image.size.width, image.size.height)
        guard short > 0 else { return nil }
        let target = min(side, short * image.scale)
        let format = UIGraphicsImageRendererFormat.default()
        format.scale = 1
        let drawn = UIGraphicsImageRenderer(size: CGSize(width: target, height: target), format: format).image { _ in
            let ratio = target / short
            let size = CGSize(width: image.size.width * ratio, height: image.size.height * ratio)
            image.draw(in: CGRect(x: (target - size.width) / 2, y: (target - size.height) / 2, width: size.width, height: size.height))
        }
        return drawn.jpegData(compressionQuality: 0.85)
    }

    /// Where pictures are kept between launches (nothing secret); the notification extension reads it.
    static func file(_ id: String, in folder: URL) -> URL { folder.appending(path: "\(id).img") }

    static var folder: URL {
        FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0].appending(path: "agent-pictures", directoryHint: .isDirectory)
    }
}

extension Session {
    /// Names, and any picture that changed.
    func refreshProfiles() async {
        guard let client, loggedIn, let found: [String: Profile] = try? await client.get("/api/profiles") else { return }
        let folder = Profiles.folder
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        for (id, profile) in found {
            let key = "picture-\(id)", file = Profiles.file(id, in: folder)
            guard let version = profile.avatar else {
                try? FileManager.default.removeItem(at: file)
                UserDefaults.standard.removeObject(forKey: key)
                continue
            }
            if UserDefaults.standard.integer(forKey: key) != version || !FileManager.default.fileExists(atPath: file.path()),
               let data = try? await client.data("/api/profiles/\(id)/avatar?v=\(version)"), (try? data.write(to: file)) != nil {
                UserDefaults.standard.set(version, forKey: key)
            }
        }
        profiles = found
    }
}

struct AgentFace: View {
    @Environment(Session.self) private var session
    let id: String
    var size: CGFloat = 32

    var body: some View {
        Group {
            if session.profiles[id]?.avatar != nil,
               let image = UIImage(contentsOfFile: Profiles.file(id, in: Profiles.folder).path()) {
                Image(uiImage: image).resizable().scaledToFill()
            } else {
                Color(hue: Profiles.hue(id), saturation: 0.45, brightness: 0.75)
                    .overlay(Text(verbatim: String(Profiles.name(id, session.profiles).prefix(1)).uppercased())
                        .font(.system(size: size * 0.45, weight: .semibold)).foregroundStyle(.white))
            }
        }
        .frame(width: size, height: size)
        .clipShape(Circle())
        .accessibilityHidden(true)
    }
}

/// On an agent's screen: what it is called and looks like, and a way to set both.
struct ProfileSection: View {
    @Environment(Session.self) private var session
    let id: String
    let owner: String?

    /// An operator, or the agent's owner: Beacon refuses anyone else.
    private var mayEdit: Bool {
        session.role == "operator" || (owner != nil && owner?.lowercased() == session.email?.lowercased())
    }

    @State private var name = ""
    @State private var picked: PhotosPickerItem?
    @State private var working = false
    @State private var problem: String?

    private var profile: Profile? { session.profiles[id] }

    var body: some View {
        Section {
            HStack(spacing: 12) {
                AgentFace(id: id, size: 56)
                VStack(alignment: .leading) {
                    Text(verbatim: Profiles.name(id, session.profiles)).font(.headline)
                    Text(verbatim: id).font(.caption).foregroundStyle(.secondary)
                }
            }
            if mayEdit {
            TextField(profile?.setHere == true ? "Name" : "Set a name (now the agent's own)", text: $name)
            Button("Save name") { send { try await $0.send("PUT", "/api/profiles/\(id)", json: ["name": name]) } }
                .disabled(working || name.trimmingCharacters(in: .whitespaces).isEmpty)
            PhotosPicker("Choose a picture…", selection: $picked, matching: .images)
            if profile?.setHere == true {
                Button("Use the agent's own") {
                    send { client in
                        let _: Empty = try await client.send("DELETE", "/api/profiles/\(id)/avatar", body: nil)
                        return try await client.send("PUT", "/api/profiles/\(id)", json: ["name": String?.none])
                    }
                }
            }
            }
            if let problem { Text(verbatim: problem).foregroundStyle(.red) }
        } header: {
            Text("Name and picture")
        }
        .onChange(of: picked) {
            guard let item = picked else { return }
            picked = nil
            send { client in
                guard let data = try await item.loadTransferable(type: Data.self), let image = UIImage(data: data),
                      let small = Profiles.square(image) else {
                    throw APIError.unreadable("That picture could not be read.")
                }
                return try await client.send("PUT", "/api/profiles/\(id)/avatar", body: small, contentType: "application/octet-stream")
            }
        }
    }

    private func send(_ work: @escaping (Client) async throws -> Empty) {
        guard let client = session.client, !working else { return }
        working = true
        problem = nil
        Task {
            defer { working = false }
            do {
                _ = try await work(client)
                name = ""
                await session.refreshProfiles()
            } catch APIError.loggedOut {
                session.forget()
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}
