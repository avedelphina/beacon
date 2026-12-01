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

/// Keeps a screen current. A Mac app stays open for days, has no pull-to-refresh, and its scene stays
/// "active" behind other apps: so this listens for the app coming forward itself, and while the app is in
/// front looks again every `every` seconds.
struct KeepsFresh: ViewModifier {
    let seconds: Int?
    let load: () async -> Void
    @Environment(\.scenePhase) private var phase

    static var inFront: Bool {
        #if os(macOS)
        NSApp.isActive
        #else
        UIApplication.shared.applicationState == .active
        #endif
    }

    func body(content: Content) -> some View {
        content
            #if os(macOS)
            .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                Task { await load() }
            }
            #else
            .onChange(of: phase) { if phase == .active { Task { await load() } } }
            #endif
            .task {
                guard let seconds else { return }
                while !Task.isCancelled {
                    try? await Task.sleep(for: .seconds(seconds))
                    if Self.inFront && !Task.isCancelled { await load() }
                }
            }
    }
}

extension View {
    func keepsFresh(every seconds: Int? = nil, _ load: @escaping () async -> Void) -> some View {
        modifier(KeepsFresh(seconds: seconds, load: load))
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

    /// Who or what a pane is about, above it. A phone has its navigation bar for that.
    func macHeader(@ViewBuilder _ header: () -> some View) -> some View {
        #if os(macOS)
        safeAreaInset(edge: .top, spacing: 0) {
            VStack(spacing: 0) {
                header().padding(.horizontal, 20).padding(.vertical, 10).readableWidth()
                Divider()
            }
            .background(.bar)
        }
        #else
        self
        #endif
    }

    /// The title a phone's navigation bar shows. A Mac shows it in the pane's own header.
    func phoneTitle(_ title: String) -> some View {
        #if os(macOS)
        self
        #else
        navigationTitle(title).navigationBarTitleDisplayMode(.inline)
        #endif
    }

    /// An answer offered, as a card that shows its whole text.
    func choiceStyle() -> some View {
        #if os(macOS)
        buttonStyle(ChoiceStyle())
        #else
        buttonStyle(.bordered)
        #endif
    }

    /// The one answer among several that goes forward.
    func primaryOnMac() -> some View {
        #if os(macOS)
        buttonStyle(.borderedProminent)
        #else
        self
        #endif
    }

    /// For a list filled after it appears. Inside the sidebar-style tabs a Mac gives a list that began
    /// empty one-line rows and cuts the rest off; made anew when its first rows arrive, it measures them.
    func sizesRows(onceFilled: Bool) -> some View {
        #if os(macOS)
        id(onceFilled)
        #else
        self
        #endif
    }

    /// A button that is a row of a list, without a Mac's button around it.
    func rowButton() -> some View {
        #if os(macOS)
        buttonStyle(.plain)
        #else
        self
        #endif
    }

    /// A menu that is only its icon.
    func iconMenu() -> some View {
        #if os(macOS)
        menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
            .padding(.leading, 6).padding(.bottom, 7)  // level with the field's one line
        #else
        self
        #endif
    }

    /// Return sends, as in a Mac's other chats (Option-Return makes a new line).
    func sendsOnReturn(_ send: @escaping () -> Void) -> some View {
        #if os(macOS)
        onSubmit(send)
        #else
        self
        #endif
    }

    /// A Mac's sheet is only as big as its content asks for, and a form asks for very little.
    func sheetSize() -> some View {
        #if os(macOS)
        frame(minWidth: 560, minHeight: 480)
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

    #if os(macOS)
    /// One width for every list, kept across views and launches.
    @AppStorage("listWidth") private var width = ListWidth.initial
    @State private var widthBefore: Double?  // while the divider is dragged
    #endif

    var body: some View {
        #if os(macOS)
        // Not NavigationSplitView: inside the sidebar's own split view, its detail is inset by the
        // sidebar's width a second time. Not HSplitView: it starts over whenever the view is shown again.
        HStack(spacing: 0) {
            sidebar.listStyle(.inset).frame(width: ListWidth.within(width)).frame(maxHeight: .infinity)
            divider.zIndex(1)  // its grip reaches over the detail
            detail.frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        #else
        NavigationSplitView { sidebar } detail: { detail }
        #endif
    }

    #if os(macOS)
    private var divider: some View {
        Divider().overlay {
            Color.clear.frame(width: 9).contentShape(.rect)
                .pointerStyle(.columnResize)
                // Global: the grip itself moves with what it resizes.
                .gesture(DragGesture(minimumDistance: 1, coordinateSpace: .global)
                    .onChanged { drag in
                        let start = widthBefore ?? ListWidth.within(width)
                        widthBefore = start
                        width = ListWidth.within(start + drag.translation.width)
                    }
                    .onEnded { _ in widthBefore = nil })
                .accessibilityLabel("List width")
                .accessibilityAdjustableAction { direction in
                    width = ListWidth.within(width + (direction == .increment ? 20 : -20))
                }
        }
    }
    #endif
}

nonisolated enum ListWidth {
    static let initial = 340.0, narrowest = 280.0, widest = 460.0
    /// A saved or dragged width, kept to what the list reads well at.
    static func within(_ width: Double) -> Double { min(max(width, narrowest), widest) }
}

#if os(macOS)
private struct ChoiceStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .padding(.horizontal, 12).padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.tint.opacity(configuration.isPressed ? 0.2 : 0.07), in: .rect(cornerRadius: 10))
            .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(.tint.opacity(0.35)))
            .contentShape(.rect)
    }
}
#endif

struct PaneHeader<Trailing: View>: View {
    var agent: String?
    let title: String
    var subtitle: String?
    @ViewBuilder let trailing: Trailing

    var body: some View {
        HStack(spacing: 12) {
            if let agent { AgentFace(id: agent, size: 36) }
            VStack(alignment: .leading, spacing: 1) {
                Text(verbatim: title).font(.title3.weight(.semibold)).lineLimit(2).textSelection(.enabled)
                if let subtitle { Text(verbatim: subtitle).font(.caption).foregroundStyle(.secondary).lineLimit(1) }
            }
            Spacer(minLength: 12)
            trailing
        }
    }
}

extension PaneHeader where Trailing == EmptyView {
    init(agent: String? = nil, title: String, subtitle: String? = nil) {
        self.init(agent: agent, title: title, subtitle: subtitle) { EmptyView() }
    }
}

/// A field for writing more than a word. In a Mac's form a plain one is a label with the text pushed
/// to the right of it.
struct WritingField: View {
    let name: String
    @Binding var text: String

    init(_ name: String, text: Binding<String>) {
        self.name = name
        _text = text
    }

    var body: some View {
        #if os(macOS)
        TextField(name, text: $text, prompt: Text(name), axis: .vertical)
            .labelsHidden()
            .textFieldStyle(.roundedBorder)
        #else
        TextField(name, text: $text, axis: .vertical)
        #endif
    }
}

/// Several answers: side by side on a Mac, a row each on a phone.
struct AnswerRow<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        #if os(macOS)
        HStack(spacing: 10) {
            content
            Spacer(minLength: 0)
        }
        .controlSize(.large)
        #else
        content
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
