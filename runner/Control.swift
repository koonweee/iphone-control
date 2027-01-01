import UIKit
import ImageIO
import XCTest

typealias Object = [String: Any]
enum Failure: Error { case invalid, changed }

@MainActor
final class Control {
  let home = "com.apple.springboard"

  let apps: [[String: String]]
  var known = [pid_t: String]()
  var target = ""
  #if ATTENDED_PROFILE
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
  private var synthDrag: Bool { profileBundle != nil }
  var profileBundle: String?
  var captureClock: DispatchSourceTimer? {
    didSet { oldValue?.cancel() }
  }
  var displaySize = CGSize.zero
  private let spacedDrag = false, asyncDrag = false, dragMs = 380
  private var dragTimes: [UInt64] = []
  #elseif targetEnvironment(simulator)
  private let synthDrag = ProcessInfo.processInfo.arguments.contains("--lab-synth-drag")
  private let spacedDrag = ProcessInfo.processInfo.arguments.contains("--lab-spaced-drag")
  private let asyncDrag = ProcessInfo.processInfo.arguments.contains("--lab-async-drag")
  private let dragMs = [120, 180, 250].first { ProcessInfo.processInfo.arguments.contains("--lab-drag-\($0)") } ?? 380
  private var dragTimes: [UInt64] = []
  #endif

  init() throws {
    // The relay owns the optional shortcut list. Only manual sessions need this file.
    if getenv("CONTROL_WS") != nil { apps = []; return }
    let path = URL.libraryDirectory.appendingPathComponent("lab-apps.json")
    apps = try JSONDecoder().decode([[String: String]].self, from: Data(contentsOf: path))
  }

  func foreground(_ pid: pid_t = ForegroundPID()) -> String {
    guard pid > 0 else { return "" }
    if let id = known[pid] { return id }
    let candidates = [target, home] + apps.compactMap { $0["bundle_id"] }
    for id in candidates where !id.isEmpty && BundlePID(id) == pid {
      known[pid] = id
      return id
    }
    return ""
  }

  func state() -> Object { stateWithPID().info }

  func stateWithPID() -> (pid: pid_t, info: Object) {
    let screen = UIScreen.main
    let size = screen.bounds.size
    #if ATTENDED_PROFILE
    let wide: Bool
    if getenv("CONTROL_WS") != nil {
      wide = mapping == .left || mapping == .right
      lastOrientationUS = 0
    } else {
      let start = DispatchTime.now().uptimeNanoseconds
      wide = XCUIDevice.shared.orientation.isLandscape
      lastOrientationUS = Int((DispatchTime.now().uptimeNanoseconds - start) / 1000)
    }
    #else
    let wide = XCUIDevice.shared.orientation.isLandscape
    #endif
    let short = min(size.width, size.height)
    let long = max(size.width, size.height)
    let pid = ForegroundPID()
    return (pid, [
      "app": foreground(pid), "width": Int(wide ? long : short),
      "height": Int(wide ? short : long), "scale": screen.scale,
    ])
  }

  func perform(_ command: Object, on screen: Object) throws {
    let bundle = screen["app"] as? String ?? ""
    guard let op = command["op"] as? String else { throw Failure.invalid }
    if op == "wait", let ms = command["args"] as? Int, (0...10000).contains(ms) {
      let end = Date(timeIntervalSinceNow: Double(ms) / 1000)
      while Date() < end {
        guard getenv("CONTROL_REVOKED") == nil else { throw Failure.invalid }
        RunLoop.current.run(until: min(end,Date(timeIntervalSinceNow:0.05)))
      }
      return
    }
    guard let args = command["args"] as? Object else { throw Failure.invalid }
    if let id = args["bundle_id"] as? String {
      let target = XCUIApplication(bundleIdentifier: id)
      switch op {
      case "activate_app":
        self.target = id
        target.activate()
      case "terminate_app":
        guard id == bundle, id != home else { throw Failure.changed }
        target.terminate()
      default: throw Failure.invalid
      }
      return
    }
    let app = XCUIApplication(bundleIdentifier: bundle)
    func point(_ prefix: String = "") throws -> XCUICoordinate {
      guard let x = args[prefix + "x"] as? Double, let y = args[prefix + "y"] as? Double else {
        throw Failure.invalid
      }
      return app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: x, dy: y))
    }
    switch op {
    case "tap":
      if args["fast"] as? Bool == false || XCUIDevice.shared.orientation != .portrait {
        try point().tap()
      } else {
        guard let x = args["x"] as? Double, let y = args["y"] as? Double,
          SendTap(x, y)
        else { throw Failure.invalid }
      }
    case "double_tap": try point().doubleTap()
    case "long_press": try point().press(forDuration: 0.65)
    case "drag":
      #if targetEnvironment(simulator) || ATTENDED_PROFILE
      let start = DispatchTime.now().uptimeNanoseconds
      if synthDrag {
        let duration = args["lab_ms"] as? Int ?? dragMs
        let spaced = args["lab_spaced"] as? Bool ?? spacedDrag
        let callback = args["lab_async"] as? Bool ?? asyncDrag
        guard [120, 180, 250, 380].contains(duration), !XCUIDevice.shared.orientation.isLandscape,
          let x = args["from_x"] as? Double, let y = args["from_y"] as? Double,
          let endX = args["to_x"] as? Double, let endY = args["to_y"] as? Double,
          SendLabDrag(x, y, endX, endY, Int32(duration), callback, spaced)
        else { throw Failure.invalid }
      } else {
        try point("from_").press(forDuration: 0.3, thenDragTo: point("to_"))
      }
      if dragTimes.count < 128 {
        dragTimes.append((DispatchTime.now().uptimeNanoseconds - start) / 1000)
      }
      #else
      try point("from_").press(forDuration: 0.3, thenDragTo: point("to_"))
      #endif
    case "home":
      XCUIDevice.shared.press(.home)
      let deadline = Date(timeIntervalSinceNow: 2)
      while foreground() != home && Date() < deadline {
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.04))
      }
      guard foreground() == home else { throw Failure.changed }
    case "type":
      guard let text = args["text"] as? String else { throw Failure.invalid }
      app.typeText(text)
    case "page":
      try scrollPage(args, expected: screen, scanning: false)
    case "swipe":
      switch args["direction"] as? String {
      case "up": app.swipeUp()
      case "down": app.swipeDown()
      case "left": app.swipeLeft()
      case "right": app.swipeRight()
      default: throw Failure.invalid
      }
    default: throw Failure.invalid
    }
  }

  func handle(_ request: Object) throws -> (Object, Data) {
    #if targetEnvironment(simulator)
    if request["op"] as? String == "drag_metrics" {
      return (["synth": synthDrag, "ms": dragMs, "spaced": spacedDrag, "async": asyncDrag, "durations_us": dragTimes], Data())
    }
    #endif
    if request["op"] as? String == "push" { return (Notifications.info(), Data()) }
    if request["op"] as? String == "apps" { return (["apps": apps], Data()) }
    let started = DispatchTime.now().uptimeNanoseconds
    let initial = state()
    let checked = DispatchTime.now().uptimeNanoseconds
    switch request["op"] as? String {
    case "state": return (initial, Data())
    case "tree":
      guard let id = initial["app"] as? String, !id.isEmpty else { throw Failure.changed }
      let app = XCUIApplication(bundleIdentifier: id)
      return (["tree": String(app.debugDescription.prefix(64000))], Data())
    #if targetEnvironment(simulator) || ATTENDED_PROFILE
    case "lab_input":
      // Standalone simulator/manual profiling only.
      guard let actions = request["commands"] as? [Object], actions.count == 1,
        let expected = request["expected"] as? Object,
        NSDictionary(dictionary: initial).isEqual(to: expected),
        visible(initial, safetyOnly: true)["status"] as? String == "ok",
        NSDictionary(dictionary: initial).isEqual(to: state()),
        getenv("CONTROL_REVOKED") == nil else { return (["outcome":"rejected"],Data()) }
      #if ATTENDED_PROFILE
      guard let bundle = profileBundle, initial["app"] as? String == bundle else { throw Failure.changed }
      #endif
      try perform(actions[0],on:initial)
      return (["outcome":"executed"],Data())
    #endif
    case "execute", "frame": break
    default: throw Failure.invalid
    }
    let commands = request["commands"] as? [Object] ?? []
    guard commands.count <= 10 else { throw Failure.invalid }
    if commands.count > 1 && commands.contains(where: {
      ($0["args"] as? Object)?["fast"] as? Bool == false ||
        ["scan_page", "activate_app", "terminate_app", "home"].contains($0["op"] as? String ?? "")
    }) { throw Failure.invalid }
    var current = initial
    var actionNs: UInt64 = 0
    for (index, command) in commands.enumerated() {
      #if !targetEnvironment(simulator)
      RunLoop.current.run(until:Date(timeIntervalSinceNow:0.001))
      guard getenv("CONTROL_REVOKED") == nil else { throw Failure.invalid }
      #endif
      if index > 0 { current = state() }
      if let expected = request["expected"] as? Object,
        !NSDictionary(dictionary: current).isEqual(to: expected)
      {
        throw Failure.changed
      }
      let start = DispatchTime.now().uptimeNanoseconds
      if command["op"] as? String == "scan_page" {
        guard commands.count == 1, request["op"] as? String == "frame",
          let expected = request["expected"] as? Object,
          let args = command["args"] as? Object else { throw Failure.invalid }
        try scrollPage(args, expected: expected, scanning: true)
      } else {
        try perform(command, on: current)
      }
      actionNs += DispatchTime.now().uptimeNanoseconds - start
    }
    guard request["op"] as? String == "frame" else { return ([:], Data()) }
    let actionEnd = DispatchTime.now().uptimeNanoseconds
    var before = commands.isEmpty ? initial : state()
    if let command = commands.first, command["op"] as? String == "activate_app",
      let args = command["args"] as? Object, let id = args["bundle_id"] as? String,
      before["app"] as? String != id { throw Failure.changed }
    guard getenv("CONTROL_REVOKED") == nil else { throw Failure.invalid }
    var labels: Object?
    if request["visible"] as? Bool == true {
      let page = ["scan_page", "page"].contains(commands.last?["op"] as? String ?? "")
      let safetyOnly = request["safety_only"] as? Bool == true
      labels = page ? try settledVisible(before) : visible(before, safetyOnly: safetyOnly, delegated: request["delegated"] as? Bool == true)
    }
    guard getenv("CONTROL_REVOKED") == nil, NSDictionary(dictionary: before).isEqual(to: state())
    else { throw Failure.changed }
    let capturing = DispatchTime.now().uptimeNanoseconds
    var image = XCUIScreen.main.screenshot().image
    let captured = DispatchTime.now().uptimeNanoseconds
    guard NSDictionary(dictionary: before).isEqual(to: state()) else { throw Failure.changed }
    let validated = DispatchTime.now().uptimeNanoseconds
    var extraCapture: UInt64 = 0, extraChecks: UInt64 = 0, samples = 0
    #if targetEnvironment(simulator)
    if request["lab_settle"] as? Bool == true {
      guard commands.count == 1, let op = commands[0]["op"] as? String,
        ["tap", "drag"].contains(op), request["safety_only"] as? Bool == true,
        labels?["status"] as? String == "ok", let expected = request["expected"] as? Object,
        NSDictionary(dictionary: before).isEqual(to: expected) else { throw Failure.changed }
      (image, extraCapture, extraChecks, samples) = try settleLab(
        image, screen: before, tapped: op == "tap", actionEnd: actionEnd)
      before["lab_samples"] = samples
    }
    #endif
    let rendering = DispatchTime.now().uptimeNanoseconds
    if let labels { before["visible"] = labels }
    let edge = request["edge"] as? Int ?? 950
    if edge == 0, let png = image.pngData() { return (before, png) }
    guard (1...4096).contains(edge) else { throw Failure.invalid }
    let k = min(image.scale, CGFloat(edge) / max(image.size.width, image.size.height))
    let size = CGSize(
      width: (image.size.width * k).rounded(), height: (image.size.height * k).rounded())
    let format = UIGraphicsImageRendererFormat()
    format.scale = 1
    let data = UIGraphicsImageRenderer(size: size, format: format).jpegData(
      withCompressionQuality: 0.93
    ) { _ in
      image.draw(in: CGRect(origin: .zero, size: size))
    }
    guard request["profile"] as? Bool == true else { return (before, data) }
    var result = before
    result["profile_us"] = [
      "initial": (checked - started) / 1000,
      "perform": actionNs / 1000,
      "guards": (capturing - checked - actionNs + validated - captured + extraChecks) / 1000,
      "capture": (captured - capturing + extraCapture) / 1000,
      "settle": (rendering - validated) / 1000,
      "motion": (rendering - validated - extraCapture - extraChecks) / 1000,
      "jpeg": (DispatchTime.now().uptimeNanoseconds - rendering) / 1000,
    ]
    return (result, data)
  }
}
