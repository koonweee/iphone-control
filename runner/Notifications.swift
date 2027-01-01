import UIKit
import UserNotifications

// Apple's XCTRunner supplies the application delegate. Add only missing selectors.
@MainActor
enum Notifications {
  static var token: Data?
  static var status = "pending"

  static func register() {
    guard status == "pending" else { return }
    guard let delegate = UIApplication.shared.delegate else {
      status = "missing_delegate"
      return
    }
    let cls: AnyClass = type(of: delegate)
    let success: @convention(block) (AnyObject, UIApplication, Data) -> Void = { _, _, data in
      token = data
      status = "registered"
    }
    let failure: @convention(block) (AnyObject, UIApplication, NSError) -> Void = { _, _, error in
      status = "registration_failed_\(error.code)"
    }
    let installed = class_addMethod(
      cls, NSSelectorFromString("application:didRegisterForRemoteNotificationsWithDeviceToken:"),
      imp_implementationWithBlock(success), "v@:@@")
    class_addMethod(
      cls, NSSelectorFromString("application:didFailToRegisterForRemoteNotificationsWithError:"),
      imp_implementationWithBlock(failure), "v@:@@")
    UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) {
      allowed, _ in
      Task { @MainActor in
        guard allowed else {
          status = "denied"
          return
        }
        guard installed else {
          status = "delegate_conflict"
          return
        }
        status = "authorized"
        UIApplication.shared.registerForRemoteNotifications()
      }
    }
  }

  static func info() -> Object {
    var result: Object = ["status": status]
    if let token { result["token"] = token.map { String(format: "%02x", $0) }.joined() }
    return result
  }
}
