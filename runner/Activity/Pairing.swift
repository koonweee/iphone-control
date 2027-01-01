import CryptoKit
import SwiftUI
import VisionKit
import UserNotifications

// Setup carries no task, screenshot or input. Never forward enrollment data on redirects.
private final class Direct: NSObject, URLSessionTaskDelegate {
  func urlSession(_ session: URLSession, task: URLSessionTask,
                  willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                  completionHandler: @escaping (URLRequest?) -> Void) { completionHandler(nil) }
}

struct Pairing: Codable {
  let endpoint: URL
  let key: String
  let push: Bool
  static let file = URL.libraryDirectory.appendingPathComponent("relay.json")
  static var current: Pairing? {
    guard let data = try? Data(contentsOf: file) else { return nil }
    return try? JSONDecoder().decode(Self.self, from: data)
  }

  static func post(_ endpoint: URL, _ body: [String:Any]) async throws -> [String:Any] {
    var request = URLRequest(url: endpoint, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 10)
    request.httpMethod = "POST"
    request.setValue("application/json", forHTTPHeaderField: "Content-Type")
    request.httpBody = try JSONSerialization.data(withJSONObject: body)
    let session = URLSession(configuration: .ephemeral, delegate: Direct(), delegateQueue: nil)
    defer { session.finishTasksAndInvalidate() }
    let (data, response) = try await session.data(for: request)
    guard (response as? HTTPURLResponse)?.statusCode == 200, response.url == endpoint,
          let result = try JSONSerialization.jsonObject(with: data) as? [String:Any]
    else { throw URLError(.badServerResponse) }
    return result
  }

  static func join(_ text: String) async throws -> Self {
    guard var url = URLComponents(string: text), url.scheme == "https", url.host != nil,
      url.user == nil, url.password == nil, url.query == nil, url.path == "/control-event",
      let invite = url.fragment, invite.count == 64, invite.allSatisfy({ $0.isHexDigit })
    else { throw URLError(.badURL) }
    url.fragment = nil
    guard let endpoint = url.url else { throw URLError(.badURL) }
    let response = try await post(endpoint, ["op":"pair","invite":invite])
    guard let key = response["key"] as? String, key.count == 64, key.allSatisfy({ $0.isHexDigit }),
          let push = response["push"] as? Bool else { throw URLError(.badServerResponse) }
    let record = Self(endpoint:endpoint, key:key, push:push)
    var dest = file
    try JSONEncoder().encode(record).write(to:dest,options:[.atomic,.completeFileProtection])
    var flags = URLResourceValues()
    flags.isExcludedFromBackup = true
    try dest.setResourceValues(flags)
    return record
  }

  func sync(token: String) async throws -> [String:Any]? {
    let time = Int(Date().timeIntervalSince1970)
    let proof = HMAC<SHA256>.authenticationCode(for: Data("sync-v1/\(time)/\(token)".utf8),
        using: SymmetricKey(data:Data(key.utf8))).map { String(format:"%02x",$0) }.joined()
    let reply = try await Self.post(endpoint, ["op":"sync","time":time,"token":token,"proof":proof])
    return reply["pending"] as? [String:Any]
  }
}

@MainActor final class Enrollment: NSObject, UIApplicationDelegate, ObservableObject {
  @Published var relay = Pairing.current
  @Published var request: [String:Any]?
  @Published var note = ""
  @Published var busy = false
  private var token = ""

  func connect(_ code: String) async {
    guard relay == nil, !busy else { return }
    busy = true
    defer { busy = false }
    do {
      relay = try await Pairing.join(code)
      note = "Paired"
      await refresh()
    } catch { note = "Could not pair. Check your relay and scan a fresh code." }
  }

  func refresh() async {
    guard let relay else { return }
    if relay.push && token.isEmpty {
      if (try? await UNUserNotificationCenter.current().requestAuthorization(options:[.alert,.sound])) == true {
        UIApplication.shared.registerForRemoteNotifications()
      }
    }
    await check()
  }

  func check() async {
    guard let relay else { return }
    let sent = token
    do {
      let pending = try await relay.sync(token: sent)
      guard token == sent else { return }
      request = pending
      note = sent.isEmpty ? "Check here for requests" : "Notifications connected"
    } catch {
      request = nil
      note = "Could not sync. Check your relay."
    }
  }

  func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken data: Data) {
    token = data.map { String(format:"%02x",$0) }.joined()
    Task { await check() }
  }
  func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
    note = "Push unavailable. Check here for requests."
  }
}

private struct Scanner: UIViewControllerRepresentable {
  var found: (String) -> Void
  func makeCoordinator() -> Coordinator { Coordinator(found:found) }
  func makeUIViewController(context: Context) -> DataScannerViewController {
    let scanner = DataScannerViewController(recognizedDataTypes:[.barcode(symbologies:[.qr])])
    scanner.delegate = context.coordinator
    do { try scanner.startScanning() } catch { found("") }
    return scanner
  }
  func updateUIViewController(_ controller:DataScannerViewController, context:Context) {}
  final class Coordinator: NSObject, DataScannerViewControllerDelegate {
    var found: ((String)->Void)?
    init(found:@escaping (String)->Void) { self.found = found }
    func dataScanner(_ scanner: DataScannerViewController, didAdd added: [RecognizedItem], allItems: [RecognizedItem]) {
      for case .barcode(let item) in added {
        guard let text = item.payloadStringValue else { continue }
        scanner.stopScanning()
        found?(text)
        found = nil
        return
      }
    }
  }
}

struct PairPanel: View {
  @ObservedObject var enrollment: Enrollment
  @State private var scanning = false
  @State private var scanned = ""
  @State private var confirm = false
  let approve: ([String:Any]) -> Void
  var body: some View {
    if let relay = enrollment.relay {
      Text(relay.endpoint.host ?? "").font(.subheadline)
      if let pending = enrollment.request, let agent = pending["agent"] as? String,
         let expires = pending["expires"] as? Int, expires > Int(Date().timeIntervalSince1970) {
        Button("Hand over to \(agent)") { enrollment.request = nil; approve(pending) }
      }
      Button("Check for requests") { Task { await enrollment.check() } }
    } else {
      Button("Scan pairing code") { scanning = true }
        .disabled(enrollment.busy || !DataScannerViewController.isSupported)
        .sheet(isPresented:$scanning, onDismiss: { confirm = !scanned.isEmpty }) {
          Scanner { value in
            scanned = value
            scanning = false
          }.ignoresSafeArea()
        }
        .alert("Pair with \(URLComponents(string:scanned)?.host ?? "unknown relay")?",isPresented:$confirm) {
          Button("Cancel", role:.cancel) { scanned = "" }
          Button("Pair") { Task { await enrollment.connect(scanned); scanned = "" } }
        } message: { Text("Only pair with your own relay. Each control session still requires your approval.") }
    }
    Text(enrollment.note).font(.footnote).foregroundStyle(.secondary)
  }
}
