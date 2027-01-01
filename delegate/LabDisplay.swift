// Dedicated macOS Device Hub window only. No desktop or display fallback.
import AppKit
import ApplicationServices
import ScreenCaptureKit

func attr(_ e: AXUIElement, _ name: String) -> CFTypeRef? {
  var value: CFTypeRef?
  AXUIElementCopyAttributeValue(e, name as CFString, &value)
  return value
}

func bounds(_ e: AXUIElement) -> CGRect {
  var point = CGPoint.zero, size = CGSize.zero
  guard let p = attr(e, "AXPosition"), let s = attr(e, "AXSize"),
    AXValueGetValue(p as! AXValue, .cgPoint, &point),
    AXValueGetValue(s as! AXValue, .cgSize, &size) else { return .zero }
  return CGRect(origin: point, size: size)
}

func displays(_ e: AXUIElement, _ depth: Int = 0) -> [AXUIElement] {
  if depth > 8 { return [] }
  let rect = bounds(e)
  if rect.height < 600 { return [] }
  if attr(e, "AXRole") as? String == "AXGroup",
    abs(rect.width / rect.height - 0.461) < 0.003 { return [e] }
  return (attr(e, "AXChildren") as? [AXUIElement] ?? []).flatMap { displays($0, depth+1) }
}

let title = "iPhone Control Lab – iOS 27.0"
let bundle = "com.apple.dt.Devices"
let width = 438, height = 950

final class Source: NSObject, SCStreamOutput, SCStreamDelegate {
  let window: AXUIElement, display: AXUIElement, original: CGRect, originalDisplay: CGRect
  init(_ w: AXUIElement, _ d: AXUIElement) {
    window = w; display = d; original = bounds(w); originalDisplay = bounds(d)
  }
  func stream(_ stream: SCStream, didStopWithError error: Error) { exit(12) }
  func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
    guard let info = (CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
      as? [[SCStreamFrameInfo: Any]])?.first,
      info[.status] as? Int == SCFrameStatus.complete.rawValue,
      let buffer = sample.imageBuffer else { return }
    guard attr(window, "AXTitle") as? String == title, bounds(window) == original,
      bounds(display) == originalDisplay, CVPixelBufferGetWidth(buffer) == width,
      CVPixelBufferGetHeight(buffer) == height else { exit(13) }
    CVPixelBufferLockBaseAddress(buffer, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
    guard let base = CVPixelBufferGetBaseAddress(buffer) else { exit(14) }
    let stride = CVPixelBufferGetBytesPerRow(buffer)
    var timestamp = sample.presentationTimeStamp.seconds
    var data = Data(bytes: &timestamp, count: 8)
    data.reserveCapacity(8 + width*height*4)
    for y in 0..<height {
      data.append(base.advanced(by: y*stride).assumingMemoryBound(to: UInt8.self), count: width*4)
    }
    do { try FileHandle.standardOutput.write(contentsOf: data) } catch { exit(0) }
  }
}

@main struct LabDisplay {
  static func main() async {
    _ = NSApplication.shared
    guard CGPreflightScreenCaptureAccess(), AXIsProcessTrusted() else { exit(1) }
    do {
      let list = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
      let candidates = list.windows.filter { $0.title == "iPhone Control Lab" && $0.owningApplication?.bundleIdentifier == bundle && $0.windowLayer == 0 }
      guard candidates.count == 1, let target = candidates.first, let app = target.owningApplication else { exit(2) }
      let root = AXUIElementCreateApplication(app.processID)
      let wins = (attr(root,"AXWindows") as? [AXUIElement] ?? []).filter { attr($0,"AXTitle") as? String == title }
      guard wins.count == 1, let win = wins.first, bounds(win) == target.frame else { exit(3) }
      let views = displays(win)
      guard let view = views.first, views.allSatisfy({bounds($0) == bounds(view)}) else { exit(4) }
      let source = Source(win,view)
      let rect = bounds(view).offsetBy(dx: -target.frame.minX, dy: -target.frame.minY)
      guard CGRect(origin: .zero,size: target.frame.size).contains(rect) else { exit(5) }
      let config = SCStreamConfiguration()
      config.width = width; config.height = height
      config.sourceRect = rect
      config.minimumFrameInterval = CMTime(value:1,timescale:20)
      config.queueDepth = 3
      config.pixelFormat = kCVPixelFormatType_32BGRA
      config.ignoreShadowsSingleWindow = true
      config.includeChildWindows = false
      config.showsCursor = false
      config.capturesAudio = false
      let filter = SCContentFilter(desktopIndependentWindow: target)
      let stream = SCStream(filter: filter, configuration: config, delegate: source)
      try stream.addStreamOutput(source,type:.screen,sampleHandlerQueue: DispatchQueue(label:"lab.display"))
      try await stream.startCapture()
      for try await _ in FileHandle.standardInput.bytes { break }
      try await stream.stopCapture()
      withExtendedLifetime(source) {}
    } catch { exit(10) }
  }
}
