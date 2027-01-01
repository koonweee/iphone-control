// swiftc runner/Activity/Startup.swift tests/phone/StartupTests.swift -o .refs/test-startup && .refs/test-startup
import Foundation

@main
struct StartupTests {
  static func main() {
    let start = DispatchTime(uptimeNanoseconds: 1_992_000_000)
    let connected = StartupWatchdog(start: start)
    precondition(connected.deadline.uptimeNanoseconds == 16_992_000_000)
    // Authenticated socket, no worker command yet. The scheduled work still fires.
    connected.cancel()
    connected.expire { fatalError("revoked an established session") }

    let stalled = StartupWatchdog()
    var revocations = 0
    stalled.expire { revocations += 1 }
    stalled.cancel()
    stalled.expire { revocations += 1 }
    precondition(revocations == 1)
    print("Startup watchdog passed")
  }
}
