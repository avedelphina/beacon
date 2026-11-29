import Intents
import UserNotifications

/// Runs when a chat notification arrives, before it is shown: puts the agent's name and picture on it,
/// and the message's start if this phone asked for previews. It talks to nobody: all it uses is in the
/// app group and the notification itself.
final class NotificationService: UNNotificationServiceExtension {
    override func didReceive(_ request: UNNotificationRequest,
                             withContentHandler handler: @escaping (UNNotificationContent) -> Void) {
        guard let notice = ChatNotice(request.content.userInfo),
              let content = request.content.mutableCopy() as? UNMutableNotificationContent else {
            return handler(request.content)
        }
        let name = Shared.name(notice.writer) ?? notice.writer
        content.body = notice.preview(PreviewKey.load()) ?? "Sent you a message"
        content.title = name

        // As a message from someone: iOS then shows the picture where the app's icon would be.
        let picture = try? Data(contentsOf: Shared.picture(notice.writer))
        let sender = INPerson(personHandle: INPersonHandle(value: notice.writer, type: .unknown), nameComponents: nil,
                              displayName: name, image: picture.map { INImage(imageData: $0) }, contactIdentifier: nil,
                              customIdentifier: notice.writer)
        let intent = INSendMessageIntent(recipients: nil, outgoingMessageType: .outgoingMessageText, content: content.body,
                                         speakableGroupName: nil, conversationIdentifier: "chat-\(notice.thread)",
                                         serviceName: nil, sender: sender, attachments: nil)
        let interaction = INInteraction(intent: intent, response: nil)
        interaction.direction = .incoming
        interaction.donate(completion: nil)
        handler((try? content.updating(from: intent)) ?? content)
    }
}
