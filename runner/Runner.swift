import XCTest
import UIKit
import Darwin

// Default is one request and a raw image to EOF. Profiling can negotiate
// bounded, sequential length-framed replies. Each request authenticates independently.
final class Runner: XCTestCase {
  private var resumeRequested = false
  @MainActor @objc private func resumeSession() { resumeRequested = true }

  @MainActor func testServe() throws {
    continueAfterFailure = true
    #if PUSH_DRIVER
      try exerciseManualControls()
    #else
      #if !targetEnvironment(simulator) || ACTIVITY_SIM
      // Returning from the test can terminate the host. Keep only the foreground
      // UI alive between sessions. serve() has already closed all sockets.
      let center = NotificationCenter.default
      center.addObserver(self, selector: #selector(resumeSession), name: .init("ControlResume"), object: nil)
      defer { center.removeObserver(self) }
      repeat {
        resumeRequested = false
        do { try serve() } catch { milestone("failed") }
        center.post(name: .init("ControlFinish"), object: nil)
        while !resumeRequested && UIApplication.shared.applicationState != .background {
          RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.1))
        }
      } while resumeRequested
      #else
      try serve()
      #endif
    #endif
  }

  private func milestone(_ value: String) {
    #if ACTIVITY_SIM
    try? String(Int(Date().timeIntervalSince1970*1000)).write(to: URL.libraryDirectory.appending(path:"stage-"+value),atomically:true,encoding:.utf8)
    #elseif !targetEnvironment(simulator)
    try? value.write(to: URL.libraryDirectory.appendingPathComponent("startup-status"), atomically: true, encoding: .utf8)
    #endif
  }

  @MainActor private func serve() throws {
    milestone("starting")
    #if OUTBOUND
    if getenv("CONTROL_WS") != nil {
      SkipAnimationWaits()
      try Outbound().serve(Control())
      return
    }
    #endif
    #if !OUTBOUND || !targetEnvironment(simulator)
    Notifications.register()
    #if PUSH_PERMISSION_TEST
      let board = XCUIApplication(bundleIdentifier: "com.apple.springboard")
      let prompt = board.alerts.containing(
        NSPredicate(format: "label CONTAINS[c] 'notifications'")
      ).firstMatch
      if prompt.waitForExistence(timeout: 5), prompt.buttons["Allow"].exists {
        prompt.buttons["Allow"].tap()
      }
    #endif
    let baseKey = try String(
      contentsOf: URL.libraryDirectory.appendingPathComponent("lab-key"), encoding: .utf8)
    let key = getenv("CONTROL_SESSION_KEY").map { String(cString: $0) } ?? baseKey
    guard key.count == 64 else { throw Failure.invalid }
    milestone("key-loaded")
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    defer { close(fd) }
    var reuse: Int32 = 1
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &reuse, 4)
    var addr = sockaddr_in()
    addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    addr.sin_family = sa_family_t(AF_INET)
    addr.sin_port = UInt16(18791).bigEndian
    #if targetEnvironment(simulator)
    addr.sin_addr.s_addr = inet_addr("127.0.0.1")
    #else
    let ip = try String(contentsOf: URL.libraryDirectory.appendingPathComponent("tail-ip"), encoding: .utf8)
    guard inet_pton(AF_INET, ip, &addr.sin_addr) == 1,
      addr.sin_addr.s_addr.bigEndian >> 22 == (0x64400000 >> 22) else { throw Failure.invalid }
    #endif
    #if ATTENDED_PROFILE
    // A one-use development fixture marker changes only the next authorized session.
    let marker = URL.libraryDirectory.appendingPathComponent("profile-session")
    var profileBundle: String?
    var captureKey: String?
    if let data = try? Data(contentsOf: marker) {
      try FileManager.default.removeItem(at: marker)
      if let record = try JSONSerialization.jsonObject(with: data) as? Object,
         let expiry = record["expires"] as? Double,
         (0...120).contains(expiry - Date().timeIntervalSince1970),
         let bundle = record["app"] as? String, !bundle.isEmpty {
        profileBundle = bundle
        captureKey = record["captureKey"] as? String
        addr.sin_port = UInt16(18792).bigEndian
      }
    }
    #endif
    let result = withUnsafePointer(to: &addr) {
      $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
        bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
      }
    }
    guard result == 0, listen(fd, 4) == 0 else {
      milestone("bind-\(errno)")
      throw Failure.invalid
    }
    milestone("bound")
    let control = try Control()
    #if ATTENDED_PROFILE
    control.profileBundle = profileBundle
    #endif
    SkipAnimationWaits()
    milestone("ready")
    NotificationCenter.default.post(name: .init("ControlRunnerReady"), object: nil)
    var poller = pollfd(fd: fd, events: Int16(POLLIN), revents: 0)
    var running = true
    var connected = false
    #if !targetEnvironment(simulator) || ACTIVITY_SIM
    var idle = Date().addingTimeInterval(getenv("CONTROL_SESSION_KEY") == nil ? 45 : 15)
    #endif
    while running {
      #if !targetEnvironment(simulator) || ACTIVITY_SIM
      if Date() >= idle || getenv("CONTROL_REVOKED") != nil { break }
      #endif
      if poll(&poller, 1, 50) <= 0 {
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.005))
        continue
      }
      let client = accept(fd, nil, nil)
      guard client >= 0 else { break }
      defer { close(client) }
      var limit = timeval(tv_sec: 5, tv_usec: 0)
      for opt in [SO_RCVTIMEO, SO_SNDTIMEO] {
        setsockopt(client, SOL_SOCKET, opt, &limit, socklen_t(MemoryLayout.size(ofValue: limit)))
      }
      setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &reuse, 4)
      var remaining = 32
      var again = false
      repeat {
        remaining -= 1
        again = false
        autoreleasepool {
          let file = FileHandle(fileDescriptor: client, closeOnDealloc: false)
          var input = Data()
          do {
            // FileHandle may wait for the entire requested length or EOF.
            // recv returns available bytes without requiring a TCP half-close.
            var chunk = [UInt8](repeating: 0, count: 8192)
            let readDeadline = ProcessInfo.processInfo.systemUptime + 5
            while input.last != 10 {
              guard input.count < 65536, ProcessInfo.processInfo.systemUptime < readDeadline,
                getenv("CONTROL_REVOKED") == nil else { return }
              var readable = pollfd(fd: client, events: Int16(POLLIN), revents: 0)
              if poll(&readable, 1, 50) == 0 {
                RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.005))
                continue
              }
              let n = recv(client, &chunk, chunk.count, 0)
              guard n > 0 else { return }
              input.append(contentsOf: chunk.prefix(n))
            }
            guard input.count <= 65536, let request = try JSONSerialization.jsonObject(with: input) as? Object,
              request["key"] as? String == key
            else { return }
            let stop = request["op"] as? String == "stop"
            #if !targetEnvironment(simulator) || ACTIVITY_SIM
            if getenv("CONTROL_REVOKED") != nil { running=false; return }
            setenv("CONTROL_CONTACT","1",1)
            idle = Date().addingTimeInterval(600)
            if let progress=request["progress"] as? Object {
              NotificationCenter.default.post(name:.init("ControlProgress"),object:progress)
            }
            defer {
              if !stop {
                NotificationCenter.default.post(name:.init("ControlProgress"),object:["phase":"waiting"])
              }
            }
            #endif
            if !connected { milestone("authenticated") }
            if !connected, !stop, request["op"] as? String != "push" {
              connected = true
              NotificationCenter.default.post(name: .init("ControlRelayConnected"), object: nil)
              #if ATTENDED_PROFILE
              if let captureKey {
                NotificationCenter.default.post(name:.init("NativeCapture"), object:captureKey)
              }
              #endif
            }
            let (header, image) = try stop ? (Object(), Data()) : control.handle(request)
            if stop { running = false }
            let keep = !stop && request["profile"] as? Bool == true
              && request["reuse"] as? Bool == true && remaining > 0
            var reply = header
            if request["profile"] as? Bool == true {
              reply["body_bytes"] = image.count
              reply["reuse"] = keep
            }
            try file.write(contentsOf: JSONSerialization.data(withJSONObject: reply) + Data([10]))
            if !image.isEmpty { try file.write(contentsOf: image) }
            again = keep
          } catch {
            let reason = (error as? Failure) == .changed ? "changed" : "failed"
            try? file.write(contentsOf: Data("{\"error\":\"\(reason)\"}\n".utf8))
          }
        }
        if again {
          // Pump the main run loop while waiting so local Stop still wins.
          var next = pollfd(fd: client, events: Int16(POLLIN), revents: 0)
          let deadline = ProcessInfo.processInfo.systemUptime + 3
          while poll(&next, 1, 25) == 0 {
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.005))
            if getenv("CONTROL_REVOKED") != nil || ProcessInfo.processInfo.systemUptime >= deadline {
              again = false
              break
            }
          }
        }
      } while running && again && getenv("CONTROL_REVOKED") == nil
    }
    #endif
  }
}
