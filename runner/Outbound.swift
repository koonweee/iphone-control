#if OUTBOUND && ATTENDED_PROFILE
import Foundation
import UIKit

@MainActor
final class Outbound {
  private var handoff: String?
  private var continued = false
  private var expires = 0.0

  @objc private func resumeRequest(_ note: Notification) {
    guard let id = note.object as? String, id == handoff, !continued, !finished,
      getenv("CONTROL_REVOKED") == nil, UIApplication.shared.isProtectedDataAvailable,
      ProcessInfo.processInfo.systemUptime < expires else { return }
    continued = true
    Task {
      do { try await socket.send(.data(Data(("C" + id).utf8))) }
      catch { finished = true }
    }
  }
  private var finished = false
  private let sender = SampleSender()
  private let socket: URLSessionWebSocketTask
  private let session = URLSession(configuration: .ephemeral)
  private let key: String

  init() throws {
    guard let endpoint = getenv("CONTROL_WS"), let secret = getenv("CONTROL_SESSION_KEY"),
      let url = URL(string: String(cString: endpoint)), url.scheme == "wss"
    else { throw Failure.invalid }
    key = String(cString: secret)
    var request = URLRequest(url: url, timeoutInterval: 15)
    request.setValue("Bearer " + key, forHTTPHeaderField: "Authorization")
    socket = session.webSocketTask(with: request)
    socket.maximumMessageSize = 65536
  }

  func serve(_ control: Control) {
    let center = NotificationCenter.default
    center.addObserver(self, selector: #selector(resumeRequest), name: .init("LocalControlContinue"), object: nil)
    defer { center.removeObserver(self) }
    var deadline = ProcessInfo.processInfo.systemUptime + 90
    var endReason = "runner_receive_failed"
    socket.resume()
    let task = Task { [self] in
      defer { finished = true }
      guard case .string("connected") = try await socket.receive(), !finished else { return }
      NotificationCenter.default.post(name: .init("ControlRunnerReady"), object: nil)
      while !finished {
        endReason = "runner_receive_failed"
        guard case .data(let data) = try await socket.receive(),
          !finished, getenv("CONTROL_REVOKED") == nil,
          let command = try JSONSerialization.jsonObject(with: data) as? Object,
          command["key"] as? String == key, let op = command["op"] as? String
        else { return }
        endReason = "runner_command_failed"
        if getenv("CONTROL_CONTACT") == nil {
          setenv("CONTROL_CONTACT", "1", 1)
          NotificationCenter.default.post(name: .init("ControlRelayConnected"), object: nil)
        }
        guard handoff == nil || op == "stop" || op == "resume" else { return }
        if let progress = command["progress"] as? Object {
          NotificationCenter.default.post(name: .init("ControlProgress"), object: progress)
        }
        var reply = Data([82]) // R
        switch op {
        case "apps":
          guard control.unlocked, control.streamID == nil else { return }
          let apps = InstalledApplications()
          reply.append(try JSONSerialization.data(withJSONObject: ["apps": apps]))
          reply.append(10)
        case "assist":
          guard let id = command["id"] as? String, UUID(uuidString: id) != nil,
            let message = command["instruction"] as? String, control.streamID != nil else { return }
          handoff = id
          continued = false
          let now = ProcessInfo.processInfo.systemUptime
          expires = now + 30
          control.endVideo()
          while sender.busy && !finished { await Task.yield() }
          guard !finished, getenv("CONTROL_REVOKED") == nil else { return }
          center.post(name: .init("ControlProgress"), object: [
            "phase":"assistance", "id":id, "label":message,
            "expires":Date().addingTimeInterval(expires - ProcessInfo.processInfo.systemUptime)
          ] as Object)
          reply.append(Data("paused".utf8))
        case "resume":
          let now = ProcessInfo.processInfo.systemUptime
          guard let id = handoff, continued, command["id"] as? String == id, now < expires,
            control.unlocked else { return }
          deadline += now - (expires - 30)
          handoff = nil
          center.post(name: .init("ControlProgress"), object: ["phase":"resuming"])
          reply.append(Data("resumed".utf8))
        case "skydive_video":
          try control.startVideo(command) { [weak self] packet in self?.publish(packet) }
          let size = control.displaySize
          reply.append(Data("live \(Int(size.width)) \(Int(size.height))\n".utf8))
        case "stop":
          control.endVideo()
          reply.append(Data("{}\n".utf8))
        case "input":
          guard !Task.isCancelled, handoff == nil else { return }
          endReason = "gesture_failed"
          let ack = try control.input(command)
          reply.append(try JSONSerialization.data(withJSONObject: ack))
          reply.append(10)
        case "evidence":
          guard control.streamID != nil else {return}
          control.endVideo()
          let (status, jpeg) = autoreleasepool { control.evidence() }
          reply.append(try JSONSerialization.data(withJSONObject:["status":status]))
          reply.append(10)
          reply.append(jpeg)
        case "execute":
          // Post-evidence return. Acknowledge the request, never infer visibility.
          guard control.unlocked, control.streamID == nil,
            let actions = command["commands"] as? [Object], actions.count == 1,
            actions[0]["op"] as? String == "activate_app" else { return }
          try control.perform(actions[0], on: [:])
          reply.append(Data("{}\n".utf8))
        default: return
        }
        endReason = "reply_send_failed"
        try await socket.send(.data(reply))
        if op == "stop" { endReason = "stopped"; return }
      }
    }
    while !finished && getenv("CONTROL_REVOKED") == nil &&
      ProcessInfo.processInfo.systemUptime < (handoff != nil ? expires : deadline) {
      #if ACTIVITY_SIM
      if handoff != nil {
        precondition(control.captureClock == nil && control.streamID == nil)
      }
      #endif
      RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.005))
    }
    if getenv("CONTROL_REVOKED") != nil { endReason = "revoked" }
    else if !finished { endReason = handoff == nil ? "runner_deadline" : "assistance_timeout" }
    finished = true
    control.endVideo()
    // Input and capture are stopped. Let the signed local Stop reach the
    // relay before a socket close can be mistaken for a transport failure.
    let cutoff = ProcessInfo.processInfo.systemUptime + 1
    while getenv("CONTROL_STOP_PENDING") != nil && ProcessInfo.processInfo.systemUptime < cutoff {
      RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.005))
    }
    task.cancel()
    socket.cancel(with: .normalClosure, reason: Data(endReason.utf8))
    session.invalidateAndCancel()
  }

  private func publish(_ packet: Data) {
    guard handoff == nil, !finished, getenv("CONTROL_REVOKED") == nil,
      ScreenUnlocked(), UIApplication.shared.isProtectedDataAvailable else { return }
    sender.push(packet, socket)
  }
}

// URLSession completes the send independently of the main actor running
// XCTest. Only the busy bit crosses queues. Never enqueue waiting frames.
private final class SampleSender: @unchecked Sendable {
  private let lock = NSLock()
  private var active = false
  var busy: Bool { lock.withLock { active } }

  func push(_ packet: Data, _ socket: URLSessionWebSocketTask) {
    guard !busy else { return }
    lock.withLock { active = true }
    socket.send(.data(Data([86]) + packet)) { [self] error in
      if error != nil { socket.cancel(with: .goingAway, reason: Data("video_send_failed".utf8)) }
      lock.withLock { active = false }
    }
  }
}
#endif
