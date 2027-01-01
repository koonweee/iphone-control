import ActivityKit
import AppIntents
import Foundation

struct ControlAttributes: ActivityAttributes {
  struct ContentState: Codable, Hashable {
    var phase: String
    let started: Int
    var label: String?
    var agent: String? = nil
    var accent: String? = nil
    var sequence: Int? = nil
    var assistance: String? = nil
    var expires: Date? = nil
    var heading: String {
      let name = agent?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
      return name.isEmpty ? "iPhone Control" : String(name.prefix(32))
    }
  }
  let request: String
  let deadline: Int
}
typealias Session = Activity<ControlAttributes>

struct StopControl: LiveActivityIntent {
  static var title: LocalizedStringResource = "Stop iPhone Control"
  @Parameter(title: "Request") var request: String
  init() {}
  init(_ request: String) { self.request = request }
  @MainActor func perform() async throws -> some IntentResult {
    guard let item = Session.activities.first(where: { $0.attributes.request == request }) else {
      return .result()
    }
    NotificationCenter.default.post(name: .init("LocalControlStop"), object: request)
    await item.end(nil, dismissalPolicy: .immediate)
    return .result()
  }
}

struct ContinueControl: LiveActivityIntent {
  static var title: LocalizedStringResource = "Continue iPhone Control"
  static var authenticationPolicy: IntentAuthenticationPolicy { .requiresAuthentication }
  @Parameter(title: "Request") var request: String
  @Parameter(title: "Handoff") var handoff: String
  init() {}
  init(_ request: String, _ handoff: String) {
    self.request = request
    self.handoff = handoff
  }
  @MainActor func perform() async throws -> some IntentResult {
    guard let item = Session.activities.first(where: { $0.attributes.request == request }),
      item.content.state.assistance == handoff, let end = item.content.state.expires,
      end > Date() else { return .result() }
    NotificationCenter.default.post(name: .init("LocalControlContinue"), object: handoff)
    return .result()
  }
}
