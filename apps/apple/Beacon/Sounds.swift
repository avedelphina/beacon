import AVFoundation
import SwiftUI
import UniformTypeIdentifiers

// Which tone this device plays for which kind of notice. iOS gives apps no access to the system's
// list of tones, so these are the app's own files (Sounds/, made by scripts/make_app_tones.py);
// Beacon names the chosen one in each notification (backend/apns.py). The choice is kept here and
// sent to Beacon again with every registration, since a new login is a new device there.

nonisolated struct SoundChoices: Codable, Sendable, Equatable {
    var requests = "default"
    var urgent = "default"
    var chat = "default"

    private static let key = "sounds"

    static func load(from defaults: UserDefaults = .standard) -> SoundChoices {
        defaults.data(forKey: key).flatMap { try? JSONDecoder().decode(SoundChoices.self, from: $0) } ?? SoundChoices()
    }

    func save(to defaults: UserDefaults = .standard) {
        defaults.set(try? JSONEncoder().encode(self), forKey: Self.key)
    }
}

nonisolated enum Tones {
    /// Beacon's names (backend/app_devices.py); apps/contract/sounds.json pins the files.
    static let files = ["chime", "ping", "knock", "rise", "bell"]
    static let all = ["default", "none"] + files
    /// A file of your own, imported on this device and kept as custom.wav.
    static let own = "custom"
    static let ownSeconds = 30.0  // iOS plays no longer notification sound

    /// Where iOS looks for a notification sound that is not part of the app.
    static var folder: URL {
        FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask)[0].appending(path: "Sounds", directoryHint: .isDirectory)
    }

    static var ownFile: URL { folder.appending(path: "custom.wav") }
    static var hasOwn: Bool { FileManager.default.fileExists(atPath: ownFile.path(percentEncoded: false)) }

    /// Keeps `source` as custom.wav: linear PCM, which notifications can play, whatever it was.
    static func importTone(from source: URL, to target: URL) throws {
        let input: AVAudioFile
        do { input = try AVAudioFile(forReading: source) } catch {
            throw APIError.unreadable("That is not a sound this phone can read. Use a .wav, .caf or .aiff file.")
        }
        let format = input.processingFormat
        let seconds = Double(input.length) / format.sampleRate
        guard input.length > 0, seconds <= ownSeconds else {
            throw APIError.unreadable("A notification tone is at most \(Int(ownSeconds)) seconds; this is \(Int(seconds.rounded())).")
        }
        guard let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(input.length)) else {
            throw APIError.unreadable("That sound could not be read.")
        }
        try input.read(into: buffer)
        try FileManager.default.createDirectory(at: target.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? FileManager.default.removeItem(at: target)
        let output = try AVAudioFile(forWriting: target, settings: [
            AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: format.sampleRate, AVNumberOfChannelsKey: format.channelCount,
            AVLinearPCMBitDepthKey: 16, AVLinearPCMIsFloatKey: false, AVLinearPCMIsBigEndianKey: false,
        ], commonFormat: format.commonFormat, interleaved: format.isInterleaved)
        try output.write(from: buffer)
    }

    static func label(_ tone: String) -> String {
        tone == "default" ? "System default" : tone == "none" ? "None" : tone == own ? "Your own" : tone.capitalized
    }

    static func url(_ tone: String) -> URL? {
        if tone == own { return hasOwn ? ownFile : nil }
        return files.contains(tone) ? Bundle.main.url(forResource: tone, withExtension: "wav") : nil
    }
}

struct SoundsSection: View {
    @Environment(Session.self) private var session
    @State private var choices = SoundChoices.load()
    @State private var player: AVAudioPlayer?
    @State private var problem: String?
    @State private var importing = false
    @State private var hasOwn = Tones.hasOwn

    var body: some View {
        Section {
            picker("Requests", $choices.requests)
            picker("Urgent", $choices.urgent)
            picker("Chat messages", $choices.chat)
            Button(hasOwn ? "Replace your own tone…" : "Import your own tone…", systemImage: "square.and.arrow.down") { importing = true }
                .fileImporter(isPresented: $importing, allowedContentTypes: [.audio]) { result in
                    guard case let .success(url) = result else { return }
                    let scoped = url.startAccessingSecurityScopedResource()
                    defer { if scoped { url.stopAccessingSecurityScopedResource() } }
                    do {
                        try Tones.importTone(from: url, to: Tones.ownFile)
                        hasOwn = true
                        problem = nil
                        play(Tones.own)
                    } catch {
                        problem = error.localizedDescription
                    }
                }
            if let problem { Text(verbatim: problem).foregroundStyle(.red) }
        } header: {
            Text("Sounds")
        } footer: {
            Text("Choosing a tone plays it, unless the phone is on silent. Focus and the silent switch apply to notifications as usual.")
        }
    }

    private func picker(_ title: String, _ choice: Binding<String>) -> some View {
        Picker(title, selection: choice) {
            ForEach(Tones.all + (hasOwn ? [Tones.own] : []), id: \.self) { Text(Tones.label($0)).tag($0) }
        }
        .onChange(of: choice.wrappedValue) {
            play(choice.wrappedValue)
            choices.save()
            Task { await send() }
        }
    }

    private func play(_ tone: String) {
        player = Tones.url(tone).flatMap { try? AVAudioPlayer(contentsOf: $0) }
        player?.play()
    }

    private func send() async {
        do {
            try await session.sendSounds()
            problem = nil
        } catch APIError.refused(404, _) {
            problem = "This Beacon cannot do this yet: until it is updated, notifications play the system's sound."
        } catch {
            problem = "Not saved on Beacon: \(error.localizedDescription)"
        }
    }
}

extension Session {
    func sendSounds() async throws {
        guard let client, loggedIn else { return }
        let _: Empty = try await client.send("PUT", "/api/app/devices/self/sounds", json: SoundChoices.load())
    }
}
