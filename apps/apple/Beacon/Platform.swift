import ImageIO
import SwiftUI
import UniformTypeIdentifiers
#if os(macOS)
import AppKit
typealias PlatformImage = NSImage
#else
import UIKit
typealias PlatformImage = UIImage
#endif

// Where the Mac and the phone differ. Everything else in the app is the same code.

extension Image {
    init(platform image: PlatformImage) {
        #if os(macOS)
        self.init(nsImage: image)
        #else
        self.init(uiImage: image)
        #endif
    }
}

extension ScenePhase {
    /// Whether what is on screen is being looked at, so worth keeping fresh. A Mac window beside
    /// another app is not "active", and still being read.
    var shows: Bool {
        #if os(macOS)
        self != .background
        #else
        self == .active
        #endif
    }
}

extension ToolbarItemPlacement {
    static var leading: ToolbarItemPlacement {
        #if os(macOS)
        .navigation
        #else
        .topBarLeading
        #endif
    }
}

extension View {
    func inlineTitle() -> some View {
        #if os(macOS)
        self
        #else
        navigationBarTitleDisplayMode(.inline)
        #endif
    }

    /// Typed as is: ids, names of secrets, addresses.
    func literalInput() -> some View {
        #if os(macOS)
        autocorrectionDisabled()
        #else
        textInputAutocapitalization(.never).autocorrectionDisabled()
        #endif
    }

    func addressInput() -> some View {
        #if os(macOS)
        textContentType(.URL).autocorrectionDisabled()
        #else
        keyboardType(.URL).textContentType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
        #endif
    }

    /// A Mac's default form is two columns with right-aligned labels, and cuts long text to a line.
    func macForms() -> some View {
        #if os(macOS)
        formStyle(.grouped)
        #else
        self
        #endif
    }

    /// Text as wide as a big window is hard to read: kept to a column in the middle.
    func readableWidth() -> some View {
        #if os(macOS)
        frame(maxWidth: 800).frame(maxWidth: .infinity)
        #else
        self
        #endif
    }

    func hidesTabBar() -> some View {
        #if os(macOS)
        self
        #else
        toolbar(.hidden, for: .tabBar)
        #endif
    }
}

/// A named value in a form. On a Mac the value goes under its name, so a long one wraps and reads from the left.
struct Fact: View {
    let name: String
    let value: String

    init(_ name: String, _ value: String) {
        self.name = name
        self.value = value
    }

    var body: some View {
        #if os(macOS)
        VStack(alignment: .leading, spacing: 2) {
            Text(name).font(.caption).foregroundStyle(.secondary)
            Text(verbatim: value).textSelection(.enabled)
        }
        #else
        LabeledContent(name, value: value)
        #endif
    }
}

/// A list beside what is picked in it.
struct ListDetail<Sidebar: View, Detail: View>: View {
    @ViewBuilder let sidebar: Sidebar
    @ViewBuilder let detail: Detail

    var body: some View {
        #if os(macOS)
        // Not NavigationSplitView: inside the sidebar's own split view, its detail is inset by the
        // sidebar's width a second time, and its column widths are not kept to.
        HSplitView {
            sidebar.listStyle(.inset).frame(minWidth: 280, idealWidth: 340, maxWidth: 460, maxHeight: .infinity)
            detail.frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        #else
        NavigationSplitView { sidebar } detail: { detail }
        #endif
    }
}

enum Platform {
    static var deviceName: String {
        #if os(macOS)
        Host.current().localizedName ?? "Mac"
        #else
        UIDevice.current.name
        #endif
    }

    static func copy(_ text: String) {
        #if os(macOS)
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        #else
        UIPasteboard.general.string = text
        #endif
    }

    /// Not to other devices (Universal Clipboard), and not for long.
    static func copySecret(_ text: String, for seconds: TimeInterval) {
        #if os(macOS)
        let board = NSPasteboard.general
        board.prepareForNewContents(with: .currentHostOnly)
        board.setString(text, forType: .string)
        // Asks clipboard managers not to keep it.
        board.setString("", forType: NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType"))
        let ours = board.changeCount
        Task {
            try? await Task.sleep(for: .seconds(seconds))
            if board.changeCount == ours { board.clearContents() }
        }
        #else
        UIPasteboard.general.setItems([[UTType.utf8PlainText.identifier: text]],
                                      options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(seconds)])
        #endif
    }

    static func registerForRemoteNotifications() {
        #if os(macOS)
        NSApplication.shared.registerForRemoteNotifications()
        #else
        UIApplication.shared.registerForRemoteNotifications()
        #endif
    }

    static func unregisterForRemoteNotifications() {
        #if os(macOS)
        NSApplication.shared.unregisterForRemoteNotifications()
        #else
        UIApplication.shared.unregisterForRemoteNotifications()
        #endif
    }

    static var notificationSettings: URL? {
        #if os(macOS)
        URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension")
        #else
        URL(string: UIApplication.openNotificationSettingsURLString)
        #endif
    }
}

/// Pictures, as bytes in and JPEG out, the same on both.
nonisolated enum Pictures {
    /// The picture turned the way it was taken, as JPEG. `square`: its middle, at most that many
    /// pixels a side. nil: not a picture.
    static func jpeg(_ data: Data, square side: Int? = nil, quality: Double = 0.85) -> Data? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              let width = properties[kCGImagePropertyPixelWidth] as? Int,
              let height = properties[kCGImagePropertyPixelHeight] as? Int, min(width, height) > 0 else { return nil }
        let long = max(width, height), short = min(width, height)
        // For a square, scale so that the short side is what is wanted, never up.
        let size = side.map { Int((Double(min($0, short)) * Double(long) / Double(short)).rounded()) } ?? long
        guard var image = CGImageSourceCreateThumbnailAtIndex(source, 0, [
            kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: size,
        ] as CFDictionary) else { return nil }
        if side != nil {
            let cut = min(image.width, image.height)
            guard let middle = image.cropping(to: CGRect(x: (image.width - cut) / 2, y: (image.height - cut) / 2,
                                                         width: cut, height: cut)) else { return nil }
            image = middle
        }
        let out = NSMutableData()
        guard let writer = CGImageDestinationCreateWithData(out, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(writer, image, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
        return CGImageDestinationFinalize(writer) ? out as Data : nil
    }
}
