import UIKit
import ImageIO
import XCTest

typealias Object = [String: Any]
enum Failure: Error { case invalid, changed }

@MainActor
final class Control {
  var unlocked: Bool { UIApplication.shared.isProtectedDataAvailable && ScreenUnlocked() }
  var frameMetrics: Object = [:]
  var lastOrientationUS = 0
  // The XCTest daemon synthesizes in fixed display coordinates. ImageIO
  // presents the same raster upright using the JPEG's EXIF orientation.
  var mapping: CGImagePropertyOrientation? {
    didSet {
      if oldValue != nil && oldValue != mapping && streamID != nil {
        streamID = UUID().uuidString
      }
    }
  }
  var streamID: String? { didSet { if streamID == nil { mapping = nil } } }
  var captureClock: DispatchSourceTimer? {
    didSet { oldValue?.cancel() }
  }
  var displaySize = CGSize.zero
}
