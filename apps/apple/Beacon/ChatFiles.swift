import PhotosUI
import QuickLook
import SwiftUI
import UniformTypeIdentifiers

// Files in chat (backend/chat.py). What you send waits on Beacon until the agent has it. What the
// agent offers stays on its host until you tap it; it is then kept in a temporary file only while the
// conversation is open.

nonisolated struct ChatFile: Decodable, Sendable, Hashable {
    let name: String
    let size: Int
    let mime: String

    var sizeLabel: String { ByteCountFormatter.string(fromByteCount: Int64(size), countStyle: .file) }
}

/// A file picked and not yet sent.
nonisolated struct Attachment: Sendable, Equatable {
    let name: String
    let data: Data
}

nonisolated enum ChatFiles {
    static let maxBytes = 10 * 1024 * 1024
    /// What can load or run something when opened: saved or shared, never previewed here.
    static let neverPreviewed: Set<String> = ["html", "htm", "xhtml", "svg", "xml", "webarchive", "mht", "mhtml", "js"]

    static func previewable(_ name: String) -> Bool {
        let ext = (name as NSString).pathExtension.lowercased()
        return !ext.isEmpty && !neverPreviewed.contains(ext)
    }

    /// Only a name: no folders, nothing hidden.
    static func safeName(_ name: String) -> String {
        let last = (name as NSString).lastPathComponent.trimmingCharacters(in: CharacterSet(charactersIn: ". /"))
        return last.isEmpty ? "file" : String(last.suffix(120))
    }

    static var folder: URL { FileManager.default.temporaryDirectory.appending(path: "beacon-files", directoryHint: .isDirectory) }

    static func keep(_ data: Data, name: String) throws -> URL {
        let place = folder.appending(path: UUID().uuidString, directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: place, withIntermediateDirectories: true)
        let url = place.appending(path: safeName(name))
        try data.write(to: url, options: [.atomic, .completeFileProtection])
        return url
    }

    static func clear() { try? FileManager.default.removeItem(at: folder) }

    /// The upload's address; the file itself is the body.
    static func uploadPath(agent: String, thread: Int?, name: String, text: String) -> String {
        var parts = URLComponents()
        parts.path = "/api/chat/files"
        parts.queryItems = [.init(name: "agent", value: agent), .init(name: "name", value: name), .init(name: "text", value: text)]
        if let thread { parts.queryItems?.append(.init(name: "thread", value: String(thread))) }
        // "+" is read as a space on the other side.
        parts.percentEncodedQuery = parts.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        return parts.string ?? parts.path
    }

    static func tooLarge(_ data: Data) -> String? {
        data.count > maxBytes ? "That is \(ByteCountFormatter.string(fromByteCount: Int64(data.count), countStyle: .file)): "
            + "chat takes files up to 10 MB." : nil
    }
}

/// The + beside the message field: a photo, the camera, or a file.
struct AttachButton: View {
    let picked: (Attachment) -> Void
    let failed: (String) -> Void

    @State private var photo: PhotosPickerItem?
    @State private var choosingPhoto = false
    @State private var choosingFile = false
    @State private var camera = false

    var body: some View {
        Menu("Attach", systemImage: "plus.circle.fill") {
            Button("Photo", systemImage: "photo") { choosingPhoto = true }
            #if os(iOS)
            if UIImagePickerController.isSourceTypeAvailable(.camera) {
                Button("Camera", systemImage: "camera") { camera = true }
            }
            #endif
            Button("File", systemImage: "doc") { choosingFile = true }
        }
        .labelStyle(.iconOnly)
        .font(.title)
        .foregroundStyle(.secondary)
        .iconMenu()
        .photosPicker(isPresented: $choosingPhoto, selection: $photo, matching: .images)
        .onChange(of: photo) {
            guard let item = photo else { return }
            photo = nil
            Task {
                guard let data = try? await item.loadTransferable(type: Data.self) else {
                    return failed("That photo could not be read.")
                }
                take(data)
            }
        }
        .fileImporter(isPresented: $choosingFile, allowedContentTypes: [.item]) { result in
            guard case let .success(url) = result else { return }
            let scoped = url.startAccessingSecurityScopedResource()
            defer { if scoped { url.stopAccessingSecurityScopedResource() } }
            guard let data = try? Data(contentsOf: url) else { return failed("That file could not be read.") }
            offer(Attachment(name: url.lastPathComponent, data: data))
        }
        #if os(iOS)
        .fullScreenCover(isPresented: $camera) {
            CameraView(taken: { image in
                if let data = image.jpegData(compressionQuality: 0.95) { take(data) } else { failed("That photo could not be read.") }
            }).ignoresSafeArea()
        }
        #endif
    }

    /// As JPEG, which every agent can look at (a phone takes HEIC).
    private func take(_ picture: Data) {
        guard let data = Pictures.jpeg(picture) else { return failed("That photo could not be read.") }
        offer(Attachment(name: "photo.jpg", data: data))
    }

    private func offer(_ attachment: Attachment) {
        if let problem = ChatFiles.tooLarge(attachment.data) { failed(problem) } else { picked(attachment) }
    }
}

#if os(iOS)
struct CameraView: UIViewControllerRepresentable {
    let taken: (UIImage) -> Void
    @Environment(\.dismiss) private var dismiss

    func makeUIViewController(context: Context) -> UIImagePickerController {
        let picker = UIImagePickerController()
        picker.sourceType = .camera
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ picker: UIImagePickerController, context: Context) {}

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    final class Coordinator: NSObject, UIImagePickerControllerDelegate, UINavigationControllerDelegate {
        let view: CameraView
        init(_ view: CameraView) { self.view = view }

        func imagePickerController(_ picker: UIImagePickerController, didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]) {
            if let image = info[.originalImage] as? UIImage { view.taken(image) }
            view.dismiss()
        }

        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) { view.dismiss() }
    }
}
#endif

/// A file in a conversation. The agent's is fetched when tapped.
struct FileCard: View {
    @Environment(Session.self) private var session
    let message: ChatMessage
    let file: ChatFile

    @State private var local: URL?
    @State private var preview: URL?
    @State private var fetching = false
    @State private var problem: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Button(action: open) {
                HStack(spacing: 10) {
                    Image(systemName: file.mime.hasPrefix("image/") ? "photo" : "doc").font(.title2)
                    VStack(alignment: .leading) {
                        Text(verbatim: file.name).lineLimit(2).truncationMode(.middle)
                        Text(verbatim: file.sizeLabel).font(.caption).foregroundStyle(.secondary)
                    }
                    if fetching { ProgressView() } else if !message.fromOwner && local == nil { Image(systemName: "arrow.down.circle") }
                }
            }
            .buttonStyle(.plain)
            // Not disabled: that would grey out your own file. It only ignores taps.
            .allowsHitTesting(!message.fromOwner && !fetching)
            if let local {
                ShareLink(item: local) { Label("Share or save", systemImage: "square.and.arrow.up") }.font(.footnote)
            }
            if let problem { Text(verbatim: problem).font(.footnote).foregroundStyle(.red) }
        }
        .quickLookPreview($preview)
    }

    private func open() {
        if let local {
            if ChatFiles.previewable(file.name) { preview = local }
            return
        }
        guard let client = session.client, !message.fromOwner else { return }
        fetching = true
        problem = nil
        Task {
            defer { fetching = false }
            do {
                let data = try await client.data("/api/chat/messages/\(message.id)/file", timeout: 90)
                let url = try ChatFiles.keep(data, name: file.name)
                local = url
                if ChatFiles.previewable(file.name) { preview = url }
            } catch APIError.loggedOut {
                session.forget()
            } catch {
                problem = error.localizedDescription
            }
        }
    }
}
