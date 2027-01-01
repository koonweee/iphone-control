import Foundation
import CryptoKit

// The alert carries no tool arguments, bearer capability or runner credential.
struct Approval {
  let nonce: String
  let expires: Int
  let agent: String
  let callback: URL
  private let key: SymmetricKey
  let tapped = ProcessInfo.processInfo.systemUptime

  init?(_ info: [AnyHashable: Any], key: Data, now: Int) {
    guard key.count == 64, let nonce = info["nonce"] as? String, UUID(uuidString: nonce) != nil,
      let expires = info["expires"] as? Int, expires > now, expires <= now + 120,
      let agent = info["agent"] as? String, !agent.isEmpty, agent.count <= 32,
      let url = info["callback"] as? String, let callback = URL(string: url),
      callback.scheme == "https", callback.host != nil, callback.path == "/control-event",
      let proof = info["proof"] as? String else { return nil }
    self.nonce = nonce
    self.expires = expires
    self.agent = agent
    self.callback = callback
    self.key = SymmetricKey(data: key)
    guard proof == sign("alert-v2/\(nonce)/\(expires)/\(agent)/\(url)") else { return nil }
  }

  private func sign(_ text: String) -> String {
    HMAC<SHA256>.authenticationCode(for: Data(text.utf8), using: key)
      .map { String(format: "%02x", $0) }.joined()
  }
  var sessionKey: String { sign("runner-v2/\(nonce)") }

  var displayName: String? {
    let name = agent.trimmingCharacters(in: .whitespacesAndNewlines)
    return ["", "agent", "an agent"].contains(name.lowercased()) ? nil : name
  }

  struct Display {
    var outbound = false

    var accent: String?
  }

  func signal(_ event: String) async -> Display? {
    let ms = Int((ProcessInfo.processInfo.systemUptime - tapped) * 1000)
    let message = "event-v2/\(nonce)/\(expires)/\(event)/\(ms)"
    var request = URLRequest(url: callback, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 5)
    request.httpMethod = "POST"
    request.setValue("application/json", forHTTPHeaderField: "Content-Type")
    request.httpBody = try? JSONSerialization.data(withJSONObject: [
      "nonce": nonce, "event": event, "elapsed_ms": ms, "proof": sign(message)])
    guard let (data, response) = try? await URLSession.shared.data(for: request),
      (response as? HTTPURLResponse)?.statusCode == 200, response.url == callback,
      let ack = try? JSONDecoder().decode([String:String].self, from: data)
    else { return nil }
    let proof = sign("ack-v2/\(message)")
    guard ack["proof"] == proof else { return nil }
    guard event == "approve", let accent=ack["accent"],
      ack["display_proof"] == sign("display-v2/\(proof)/\(accent)") else { return Display() }
    var display = Display(accent: accent.isEmpty ? nil : accent)
    display.outbound = ack["outbound"] == sign("outbound-v1/\(proof)")
    return display
  }
}
