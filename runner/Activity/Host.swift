import ActivityKit
import CryptoKit
import SwiftUI
import UIKit
import UserNotifications

@_silgen_name("_XCTestMain") func runTests(
  _ a: OpaquePointer?, _ b: OpaquePointer?, _ c: OpaquePointer?, _ d: OpaquePointer?)

private func stamp(_ stage: String) {
  #if targetEnvironment(simulator)
    try? String(Int(Date().timeIntervalSince1970 * 1000)).write(
      to: URL.libraryDirectory.appending(path: "stage-" + stage), atomically: true, encoding: .utf8)
  #endif
}

@MainActor final class Lifecycle: NSObject, ObservableObject, UNUserNotificationCenterDelegate {
  static let shared = Lifecycle()
  var current: Session?
  @Published var running = false
  @Published var connected = false
  @Published var cancelled = false
  private var loaded = false
  private var generation = UUID()
  private var watchdog: DispatchWorkItem?
  private var ending = false
  var attention = false
  var label: String?
  var agent: String?
  var accent: String?
  var batch: String?
  var sequence = 0
  var revision = 0

  #if NATIVE_CAPTURE
  private var capture: NativeDisplay?
  @objc func openCapture(_ note:Notification) {
    guard running, connected, !ending, !cancelled, capture == nil,
          let token = note.object as? String else { return }
    capture = NativeDisplay()
    capture?.start(token)
  }
  #endif

  func listen() {
    stamp("wake")
    UNUserNotificationCenter.current().delegate = self
    let center = NotificationCenter.default
    #if NATIVE_CAPTURE
    center.addObserver(self, selector:#selector(openCapture(_:)), name:.init("NativeCapture"), object:nil)
    #endif
    center.addObserver(self, selector: #selector(didConnect), name: .init("ControlRelayConnected"), object: nil)
    center.addObserver(
      self, selector: #selector(stop), name: .init("LocalControlStop"), object: nil)
    center.addObserver(
      self, selector: #selector(progress), name: .init("ControlProgress"), object: nil)
    center.addObserver(self, selector: #selector(finish), name: .init("ControlFinish"), object: nil)
    center.addObserver(self, selector: #selector(activate), name: UIApplication.didBecomeActiveNotification, object: nil)
    center.addObserver(self, selector: #selector(activate), name: UIApplication.protectedDataDidBecomeAvailableNotification, object: nil)
    center.addObserver(self, selector: #selector(ready), name: .init("ControlRunnerReady"), object: nil)
    for item in Session.activities { Task { await item.end(nil, dismissalPolicy: .immediate) } }
  }

  @Published private var pending: Approval?
  @Published private(set) var display = Approval.Display()
  var handoff: Approval? { approval ?? pending }
  @Published private(set) var approval: Approval?
  private var signalled = false

  nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
    didReceive response: UNNotificationResponse, withCompletionHandler completion: @escaping () -> Void) {
    let received = ProcessInfo.processInfo.systemUptime
    let request = response.notification.request
    let tapped = response.actionIdentifier == UNNotificationDefaultActionIdentifier &&
      request.trigger is UNPushNotificationTrigger
    DispatchQueue.main.async {
      // Let iOS finish the cold launch before waiting for the active scene.
      completion()
      if tapped { self.accept(request.content.userInfo, received: received) }
    }
  }

  func accept(_ info: [AnyHashable:Any], received: Double) {
    #if targetEnvironment(simulator)
    let stored = try? Data(contentsOf: URL.libraryDirectory.appending(path:"lab-key"))
    #else
    guard let relay = Pairing.current, info["callback"] as? String == relay.endpoint.absoluteString else { return }
    let stored: Data? = Data(relay.key.utf8)
    #endif
    guard !connected, !ending, approval == nil, let key = stored,
      let tap = Approval(info, key: key, now: Int(Date().timeIntervalSince1970)),
      UserDefaults.standard.string(forKey: "consumed") != tap.nonce else { return }
    #if ATTENDED_PROFILE
    try? String(received).write(to: URL.libraryDirectory.appending(path: "approval-uptime"), atomically: true, encoding: .utf8)
    #endif
    pending = tap
    if running { revoke() } else { activate() }
  }

  @objc func activate() {
    guard !running, let tap = pending, UIApplication.shared.applicationState == .active,
      UIApplication.shared.isProtectedDataAvailable else { return }
    pending = nil
    guard !running, approval == nil, tap.expires > Int(Date().timeIntervalSince1970) else { return }
    approval = tap
    UserDefaults.standard.set(tap.nonce, forKey: "consumed")
    Task {
      let response = await tap.signal("approve")
      guard approval?.nonce == tap.nonce else { return }
      guard let hints = response, !running, UIApplication.shared.applicationState == .active,
        UIApplication.shared.isProtectedDataAvailable,
        tap.expires > Int(Date().timeIntervalSince1970) else {
        approval = nil
        if response != nil { _ = await tap.signal("failed") }
        return
      }
      display = hints
      #if OUTBOUND
      if hints.outbound {
        var endpoint = URLComponents(url: tap.callback, resolvingAgainstBaseURL: false)!
        endpoint.scheme = "wss"
        endpoint.path = "/control-ws"
        setenv("CONTROL_WS", endpoint.url!.absoluteString, 1)
      }
      #endif
      setenv("CONTROL_SESSION_KEY", tap.sessionKey, 1)
      startManual()
    }
  }

  @objc func ready() {
    guard let tap = approval, running, !cancelled, !signalled else { return }
    signalled = true
    Task {
      let accepted = await tap.signal("ready")
      if accepted == nil && approval?.nonce == tap.nonce { revoke() }
    }
  }

  nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
    willPresent notification: UNNotification,
    withCompletionHandler completion: @escaping (UNNotificationPresentationOptions) -> Void) {
    DispatchQueue.main.async { completion([.banner, .sound]) }
  }

  func foreground() {
    stamp("opened")
    #if OUTBOUND_LAB && targetEnvironment(simulator)
    let alert = URL.libraryDirectory.appending(path:"lab-alert")
    if CommandLine.arguments.contains("--simulate-tap"),
       let data = try? Data(contentsOf: alert),
       let info = try? JSONSerialization.jsonObject(with: data) as? [String:Any],
       (try? FileManager.default.removeItem(at: alert)) != nil {
      accept(info, received: ProcessInfo.processInfo.systemUptime)
    }
    #endif
    activate()
    #if ATTENDED_PROFILE
    // One explicitly staged wired development launch. No UI automation of permission dialogs.
    guard !running, !loaded else { return }
    if CommandLine.arguments.contains("--attended-usb") {
      let path = URL.libraryDirectory.appendingPathComponent("usb-session")
      guard let stamp = try? String(contentsOf:path,encoding:.utf8),
        let expiry = Double(stamp), (0...30).contains(expiry-Date().timeIntervalSince1970),
        (try? FileManager.default.removeItem(at:path)) != nil else { return }
      startManual()
      return
    }
    guard CommandLine.arguments.contains("--attended-fps"),
      let data = try? Data(contentsOf: URL.libraryDirectory.appendingPathComponent("profile-session")),
      let marker = try? JSONSerialization.jsonObject(with: data) as? [String:Any],
      marker["fps"] as? Bool == true, marker["captureKey"] == nil,
      let expiry = marker["expires"] as? Double,
      (1...120).contains(expiry - Date().timeIntervalSince1970) else { return }
    startManual()
    #endif
  }

  @objc func didConnect() {
    if running && !cancelled { connected = true }
  }

  func startManual() {
    guard !running, !cancelled, !ending else { return }
    // Local standard presentation. The listener also works without Live Activities.
    let now = Int(Date().timeIntervalSince1970)
    let attr = ControlAttributes(request: approval?.nonce ?? UUID().uuidString, deadline: now + (approval == nil ? 45 : 15))
    let initial = ControlAttributes.ContentState(phase: "connecting", started: now, label: nil, agent: approval?.displayName, accent: display.accent)
    let item = try? Session.request(
      attributes: attr, content: .init(state: initial, staleDate: Date(timeIntervalSince1970: Double(attr.deadline))),
      pushType: nil)
    begin(item)
  }

  func begin(_ item: Session?) {
    generation = UUID()
    let session = generation
    unsetenv("CONTROL_CONTACT")
    unsetenv("CONTROL_REVOKED")
    running = true
    current = item
    agent = item?.content.state.agent
    accent = item?.content.state.accent
    if let item {
      // XCTest can block the main thread before it creates the listener.
      // End the activity independently if no authenticated relay request arrives.
      let timeout = max(0, Double(item.attributes.deadline) - Date().timeIntervalSince1970)
      let activityID = item.id
      let timeoutWork = DispatchWorkItem {
        guard getenv("CONTROL_CONTACT") == nil else { return }
        setenv("CONTROL_REVOKED", "1", 1)
        Task.detached {
          if let active = Session.activities.first(where: { $0.id == activityID }) {
            await active.end(nil, dismissalPolicy: .immediate)
          }
        }
      }
      watchdog = timeoutWork
      DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: timeoutWork)
      Task {
        for await state in item.activityStateUpdates {
          guard session == generation, running, !ending else { break }
          if state == .dismissed || state == .ended {
            revoke()
            break
          }
        }
      }
    }
    let deadline = item?.attributes.deadline ?? Int.max
    Timer.scheduledTimer(withTimeInterval: 0.001, repeats: false) { _ in
      MainActor.assumeIsolated {
        guard session == self.generation, self.running else { return }
        if !self.cancelled
          && deadline > Int(Date().timeIntervalSince1970)
        {
          if self.loaded {
            NotificationCenter.default.post(name: .init("ControlResume"), object: nil)
            return
          }
          self.loaded = true
          setenv(
            "XCTestBundlePath",
            Bundle.main.builtInPlugInsURL!.appending(path: "ControlTests.xctest").path, 1)
          stamp("bootstrap")
          runTests(nil, nil, nil, nil)
          self.finish()
          exit(0)
        }
        self.finish()
      }
    }
  }

  @objc func finish() {
    guard running, !ending else { return }
    ending = true
    if let tap = approval, !signalled && !cancelled { Task { _ = await tap.signal("failed") } }
    approval = nil
    display = Approval.Display()
    signalled = false
    unsetenv("CONTROL_SESSION_KEY")
    unsetenv("CONTROL_WS")
    #if NATIVE_CAPTURE
    capture?.stop()
    capture = nil
    #endif
    watchdog?.cancel()
    watchdog = nil
    defer {
      generation = UUID()
      current = nil
      agent = nil
      accent = nil
      label = nil
      batch = nil
      attention = false
      sequence = 0
      revision += 1
      connected = false
      running = false
      cancelled = false
      ending = false
      stamp("idle")
      if pending != nil { DispatchQueue.main.async { self.activate() } }
    }
    guard let item = current else { return }
    var ended = false
    let state = ControlAttributes.ContentState(
      phase: attention ? "attention" : "finishing", started: item.content.state.started,
      label: nil, agent: agent, accent: accent)
    let policy: ActivityUIDismissalPolicy = .immediate
    Task {
      await item.end(ActivityContent(state: state, staleDate: nil), dismissalPolicy: policy)
      stamp("ended")
      ended = true
    }
    let limit = Date().addingTimeInterval(0.5)
    while !ended && Date() < limit {
      RunLoop.current.run(until: Date().addingTimeInterval(0.005))
    }
  }
  func stopHandoff() {
    if let tap = pending {
      pending = nil
      Task { _ = await tap.signal("stop") }
    } else if !running, let tap = approval {
      // Ignore even a successful approval response arriving after Stop.
      approval = nil
      display = Approval.Display()
      Task { _ = await tap.signal("stop") }
    } else {
      revoke()
    }
  }

  func revoke() {
    guard running, !ending, !cancelled else { return }
    stamp("revoked")
    cancelled = true
    if let tap = approval {
      setenv("CONTROL_STOP_PENDING", "1", 1)
      Task {
        _ = await tap.signal("stop")
        unsetenv("CONTROL_STOP_PENDING")
      }
    }
    #if NATIVE_CAPTURE
    capture?.stop()
    #endif
    setenv("CONTROL_REVOKED", "1", 1)
  }
  @objc func stop(_ note: Notification) {
    if let id = note.object as? String, id == current?.attributes.request { revoke() }
  }
  @objc func progress(_ note: Notification) {
    guard let item = current, !cancelled, let data = note.object as? [String: Any],
      let phase = data["phase"] as? String
    else { return }
    if phase == "starting" {
      agent = data["agent"] as? String
      accent = data["accent"] as? String
      label = nil
    }
    if phase == "acting", let id = data["batch"] as? String, batch != id {
      batch = id
      sequence += 1
    }
    if phase == "attention" {
      attention = true
      return
    }
    if phase == "assistance" || phase == "resuming" { label = nil }
    if let text = data["label"] as? String, !text.isEmpty { label = String(text.prefix(phase == "assistance" ? 96 : 48)) }
    let state = ControlAttributes.ContentState(
      phase: phase == "resuming" ? "acting" : phase, started: item.content.state.started,
      label: label, agent: agent, accent: accent, sequence: sequence,
      assistance: data["id"] as? String, expires: data["expires"] as? Date)
    revision += 1
    let n = revision
    Task {
      if phase == "waiting" { try? await Task.sleep(for: .milliseconds(650)) }
      guard current?.id == item.id, !ending, revision == n, !cancelled, item.content.state != state else { return }
      if let end = state.expires, let handoff = state.assistance {
        let alert = AlertConfiguration(title: "Your turn", body: "Open the Live Activity to continue.", sound: .default)
        await item.update(ActivityContent(state: state, staleDate: end), alertConfiguration: alert)
        #if OUTBOUND_LAB && targetEnvironment(simulator)
        await simulateHandoff(item, handoff)
        #endif
      } else {
        await item.update(ActivityContent(state: state, staleDate: Date().addingTimeInterval(600)))
      }
    }
  }
}

@main struct Host: App {
  @UIApplicationDelegateAdaptor(Enrollment.self) private var enrollment
  @Environment(\.scenePhase) private var phase
  @ObservedObject private var session = Lifecycle.shared
  init() { Lifecycle.shared.listen() }

  var body: some Scene {
    WindowGroup {
      Group {
        if let tap = session.handoff {
          HandoffView(agent: tap.displayName, display: session.display,
                      stopping: session.cancelled, stop: session.stopHandoff)
        } else {
          management
        }
      }
      .onAppear { session.foreground() }
      .onChange(of:phase, initial:true) {
        if phase == .active && !session.running && session.handoff == nil {
          Task { await enrollment.refresh() }
        }
      }
    }
  }

  private var management: some View {
    VStack(spacing: 16) {
      Spacer()
      Image("ControlMark").resizable().scaledToFit().frame(width: 104, height: 104)
      Text("iPhone Control").font(.title.bold())
      Text(session.cancelled ? "Stopping…" :
        session.connected ? "Connected" : session.running ? "Waiting for a connection…" : "Idle")
        .font(.headline).foregroundStyle(.secondary)
      Spacer()
      if session.running {
        Button(role: .destructive) { session.revoke() } label: {
          Label("Stop Control", systemImage: "stop.fill").frame(maxWidth: .infinity)
        }.tint(.red).disabled(session.cancelled)
      } else {
        PairPanel(enrollment: enrollment) { session.accept($0, received:ProcessInfo.processInfo.systemUptime) }
        if FileManager.default.fileExists(atPath: URL.libraryDirectory.appendingPathComponent("tail-ip").path) {
        Button { session.startManual() } label: {
          Label("Start Control", systemImage: "play.fill").frame(maxWidth: .infinity)
        }.tint(.teal).disabled(session.approval != nil)
        }
      }
      Text(session.running ? "Stop to disconnect this session." :
        "Only approve requests you initiated.")
        .font(.footnote).foregroundStyle(.secondary).multilineTextAlignment(.center)
        .frame(minHeight: 44)
    }
    .buttonStyle(.borderedProminent).controlSize(.large)
    .padding(28).frame(maxWidth: 480)
  }
}

private struct HandoffView: View {
  let agent: String?
  let display: Approval.Display
  let stopping: Bool
  let stop: () -> Void
  @Environment(\.accessibilityReduceMotion) private var reduced
  @State private var spinning = false
  @ScaledMetric(relativeTo: .title) private var size: CGFloat = 72

  private var subtitle: String {
    if stopping { return "Stopping…" }
    return "Connecting…"
  }

  var body: some View {
    VStack(spacing: 0) {
      Spacer()
      VStack(spacing: 12) {
        AgentRing(accent: display.accent, angle: spinning && !reduced ? 290 : -70)
          .animation(reduced ? nil : .linear(duration: 1.55).repeatForever(autoreverses: false),
                     value: spinning)
        .frame(width: min(size, 94), height: min(size, 94))
        .padding(.bottom, 18)
        .accessibilityHidden(true)
        .onAppear { spinning = true }
        Text(agent.map { "Handing over to \($0)" } ?? "Handing over control")
          .font(.title2.weight(.semibold)).tracking(-0.5)
        Text(subtitle).font(.body).foregroundStyle(.secondary)
      }
      .multilineTextAlignment(.center)
      .accessibilityElement(children: .combine)
      Spacer()
      Button(role: .destructive, action: stop) {
        HStack(spacing: 9) {
          Image(systemName: "stop.fill").font(.caption).accessibilityHidden(true)
          Text("Stop Control").font(.callout.weight(.semibold))
        }
        .padding(.horizontal, 24).frame(minHeight: 52)
        .foregroundStyle(.red).background(.red.opacity(0.1), in: Capsule())
      }
      .buttonStyle(.plain).disabled(stopping)
      .padding(.bottom, 32)
    }
    .padding(.horizontal, 24)
    .frame(maxWidth: .infinity, maxHeight: .infinity)
    .background(Color(uiColor: .systemBackground).ignoresSafeArea())
  }
}
