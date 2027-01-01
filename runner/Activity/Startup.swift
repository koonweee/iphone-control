import Foundation

// XCTest can block the main thread. Serialize the off-main timeout with
// connection and teardown so an old session cannot revoke its successor.
final class StartupWatchdog: @unchecked Sendable {
  let deadline: DispatchTime
  private let lock = NSLock()
  private var pending = true

  init(start: DispatchTime = .now()) {
    deadline = start + .seconds(15)
  }

  func cancel() {
    lock.withLock { pending = false }
  }

  func expire(_ revoke: () -> Void) {
    lock.withLock {
      guard pending else { return }
      pending = false
      revoke()
    }
  }
}
