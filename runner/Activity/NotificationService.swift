import Intents
import SwiftUI
import UserNotifications

final class NotificationService: UNNotificationServiceExtension {
  override func didReceive(_ request: UNNotificationRequest,
                           withContentHandler deliver: @escaping (UNNotificationContent) -> Void) {
    let original = request.content
    guard let agent = original.userInfo["agent"] as? String, !agent.isEmpty,
          agent != "An agent", agent.count <= 32 else { return deliver(original) }

    Task { @MainActor in
      let ring = AgentRing(accent: original.userInfo["accent"] as? String)
        .frame(width: 72, height: 72).padding(9)
      let renderer = ImageRenderer(content: ring)
      renderer.isOpaque = false
      renderer.scale = 3
      guard let png = renderer.uiImage?.pngData() else { return deliver(original) }
      let id = "iphone-control.agent." + agent
      let sender = INPerson(personHandle: INPersonHandle(value: id, type: .unknown),
                            nameComponents: nil, displayName: agent, image: INImage(imageData: png),
                            contactIdentifier: nil, customIdentifier: id)
      let intent = INSendMessageIntent(recipients: nil, outgoingMessageType: .outgoingMessageText,
        content: original.body, speakableGroupName: nil, conversationIdentifier: id,
        serviceName: nil, sender: sender, attachments: nil)
      let interaction = INInteraction(intent: intent, response: nil)
      interaction.direction = .incoming
      try? await interaction.donate()
      deliver((try? original.updating(from: intent)) ?? original)
    }
  }
}
