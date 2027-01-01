#if targetEnvironment(simulator)
import UIKit
import XCTest

extension Control {
  // Compare uncompressed frames locally. No screen samples survive the request.
  private func motionSample(_ image: UIImage) throws -> [UInt8] {
    guard let source = image.cgImage else { throw Failure.changed }
    let w = 256, h = 512
    var pixels = [UInt8](repeating: 0, count: w * h * 4)
    try pixels.withUnsafeMutableBytes { buffer in
      guard let context = CGContext(data: buffer.baseAddress, width: w, height: h,
        bitsPerComponent: 8, bytesPerRow: w * 4, space: CGColorSpaceCreateDeviceRGB(),
        bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { throw Failure.invalid }
      context.interpolationQuality = .medium
      context.draw(source, in: CGRect(x: 0, y: 0, width: w, height: h))
    }
    return pixels
  }

  func settleLab(_ initial: UIImage, screen: Object, tapped: Bool, actionEnd: UInt64)
    throws -> (UIImage, UInt64, UInt64, Int) {
    var last = try motionSample(initial)
    var captures: UInt64 = 0, checks: UInt64 = 0
    var samples = 0
    let expected = NSDictionary(dictionary: screen)
    let clock = { DispatchTime.now().uptimeNanoseconds }
    let start = clock()
    while clock() - start < 1_500_000_000 {
      let begin = clock()
      guard getenv("CONTROL_REVOKED") == nil, expected.isEqual(to: state()),
        visible(screen, safetyOnly: true)["status"] as? String == "ok",
        expected.isEqual(to: state()) else { throw Failure.changed }
      let taking = clock()
      let frame = XCUIScreen.main.screenshot().image
      let taken = clock()
      guard expected.isEqual(to: state()), getenv("CONTROL_REVOKED") == nil else {
        throw Failure.changed
      }
      let checked = clock()
      captures += taken - taking
      checks += (taking - begin) + (checked - taken)
      samples += 1
      let pixels = try motionSample(frame)
      // Allow a delayed navigation transition to start even after an unchanged tap.
      if (!tapped || taking - actionEnd >= 350_000_000) && !LabMoving(last, pixels, pixels.count) {
        return (frame, captures, checks, samples)
      }
      last = pixels
    }
    throw Failure.changed
  }
}
#endif
