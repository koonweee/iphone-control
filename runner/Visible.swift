import UIKit
import XCTest

extension Control {
  var unlocked: Bool { UIApplication.shared.isProtectedDataAvailable && ScreenUnlocked() }

  // Labels only. Do not export field values, identifiers or the raw XCTest tree.
  func visible(_ screen: Object, safetyOnly: Bool = false, delegated: Bool = false) -> Object {
    guard let id = screen["app"] as? String, !id.isEmpty, id != home || delegated,
      let width = screen["width"] as? Int, let height = screen["height"] as? Int,
      let root = try? XCUIApplication(bundleIdentifier: id).snapshot()
    else { return ["status": "unavailable", "items": []] }
    let bounds = CGRect(x: 0, y: 0, width: width, height: height)
    func box(_ rect: CGRect) -> [Int] {
      [rect.minX / bounds.width, rect.minY / bounds.height,
       rect.maxX / bounds.width, rect.maxY / bounds.height].map { Int(($0 * 1000).rounded()) }
    }
    var items = [Object](), visited = 0, budget = 2800
    var region = CGRect.zero, blocked = false, truncated = false
    func visit(_ node: XCUIElementSnapshot, _ clip: CGRect, _ depth: Int) {
      guard !blocked else { return }
      visited += 1
      guard visited <= 1600, depth <= 50 else { blocked = true; return }
      let kind = node.elementType
      let rect = clip.intersection(node.frame)
      guard !rect.isEmpty || depth < 2 else { return }
      if kind == .secureTextField || (!delegated && [.alert, .sheet, .dialog, .keyboard].contains(kind)) {
        blocked = true
        return
      }

      let scroll = [.table, .collectionView, .scrollView, .webView].contains(kind)
      // Check the same visible nodes and clipping rules without reading labels.
      if safetyOnly || delegated {
        for child in node.children { visit(child, scroll ? rect : clip, depth + 1) }
        return
      }
      if scroll && rect.width >= bounds.width * 0.5 && rect.height >= bounds.height * 0.35
          && rect.height * rect.width > region.height * region.width {
        region = rect
      }
      if !rect.isEmpty && !scroll && ![.application, .window, .textView, .textField].contains(kind) {
        let label = node.label.trimmingCharacters(in: .whitespacesAndNewlines)
        if !label.isEmpty {
          if items.count < 48 && budget > 0 {
            let text = String(label.prefix(min(180, budget)))
            budget -= text.count
            let role = kind == .button ? "button" : kind == .link ? "link" : kind == .cell ? "cell" : "label"
            items.append(["label": text, "bounds": box(rect), "role": role])
            if text.count < label.count { truncated = true }
          } else { truncated = true }
        }
      }
      for child in node.children { visit(child, scroll ? rect : clip, depth + 1) }
    }
    visit(root, bounds, 0)
    if id == home && !unlocked {
      return ["status":"blocked","items":[]]
    }
    if blocked { return ["status": "blocked", "items": []] }
    if safetyOnly || delegated { return ["status": "ok", "safety_only": true] }
    var result: Object = ["status": "ok", "items": items, "truncated": truncated]
    if !region.isEmpty { result["viewport"] = box(region) }
    return result
  }

  // Scrolling may continue after the drag returns. Never hand out coordinates
  // from the moving list or queue another swipe while it is still settling.
  func settledVisible(_ screen: Object) throws -> Object {
    var previous = visible(screen)
    for _ in 0..<7 {
      RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.13))
      guard getenv("CONTROL_REVOKED") == nil,
        NSDictionary(dictionary: screen).isEqual(to: state()) else { throw Failure.changed }
      let next = visible(screen)
      if NSDictionary(dictionary: next).isEqual(to: previous) { return next }
      previous = next
    }
    return ["status": "moving", "items": []]
  }

  func scrollPage(_ args: Object, expected: Object, scanning: Bool) throws {
    guard let id = expected["app"] as? String,
      let direction = args["direction"] as? String, ["up","down"].contains(direction),
      let region = visible(expected)["viewport"] as? [Int], region.count == 4,
      !scanning || args["viewport"] as? [Int] == region,
      NSDictionary(dictionary: expected).isEqual(to: state()), getenv("CONTROL_REVOKED") == nil
    else { throw Failure.changed }
    let app = XCUIApplication(bundleIdentifier: id)
    let x = CGFloat(region[0] + region[2]) / 2000
    func point(_ fraction: CGFloat) -> XCUICoordinate {
      let y = (CGFloat(region[1]) + CGFloat(region[3] - region[1]) * fraction) / 1000
      return app.coordinate(withNormalizedOffset: CGVector(dx: x, dy: y))
    }
    let down = direction == "down"
    point(down ? 0.74 : 0.26).press(forDuration: 0.08, thenDragTo: point(down ? 0.26 : 0.74),
      withVelocity: XCUIGestureVelocity(rawValue: 450), thenHoldForDuration: 0.35)
    RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.23))
  }
}
