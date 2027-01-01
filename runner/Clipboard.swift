import UIKit
import XCTest

extension Control {
  // Preparation only. The agent must observe the returned editor before pasting.
  func prepareClipboard(_ text: String, stream: String) throws -> String? {
    guard let host = Bundle.main.bundleIdentifier,
          let target = ForegroundApplication() as? XCUIApplication,
          target.state == .runningForeground else { return "clipboard_target_unavailable" }

    func requireSession() throws {
      guard unlocked, streamID == stream, getenv("CONTROL_REVOKED") == nil,
            !Task.isCancelled else { throw Failure.changed }
    }

    func awaitState(_ state: UIApplication.State) throws -> Bool {
      let deadline = ProcessInfo.processInfo.systemUptime + 4
      while UIApplication.shared.applicationState != state {
        try requireSession()
        if ProcessInfo.processInfo.systemUptime >= deadline { return false }
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.02))
      }
      try requireSession()
      return true
    }

    try requireSession()
    let center = NotificationCenter.default
    center.post(name: .init("ClipboardStatus"), object: true)
    defer { center.post(name: .init("ClipboardStatus"), object: false) }
    XCUIApplication(bundleIdentifier: host).activate()
    var verified = false
    if try awaitState(.active) {
      let board = UIPasteboard.general
      let before = board.changeCount
      // Only inspect text from this write. Never save or restore a previous clipboard.
      let marker = "dev.iphonecontrol.copy-" + UUID().uuidString.lowercased()
      board.setItems([["public.utf8-plain-text": text, marker: Data([1])]],
                     options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(60)])
      verified = board.changeCount != before && board.contains(pasteboardTypes: [marker])
        && board.string == text
    }
    try requireSession()
    guard target.state != .notRunning else { return "clipboard_return_failed" }
    target.activate()
    guard try awaitState(.background), target.state == .runningForeground else {
      return "clipboard_return_failed"
    }
    return verified ? nil : "clipboard_write_failed"
  }
}
