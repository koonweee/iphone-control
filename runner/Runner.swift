import XCTest
import UIKit
import Darwin

final class Runner: XCTestCase {
  private var resumeRequested = false
  @MainActor @objc private func resumeSession() { resumeRequested = true }

  @MainActor func testServe() throws {
    continueAfterFailure = true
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
    SkipAnimationWaits()
    try Outbound().serve(Control())
  }
}
