#if ATTENDED_PROFILE
  import UIKit
  import XCTest
  import ImageIO

  extension Control {
    nonisolated private static func thumbnail(_ raw: Data, expected: CGSize? = nil) -> (Data, CGImagePropertyOrientation)? {
      let options: [CFString: Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceCreateThumbnailWithTransform: true,
        kCGImageSourceThumbnailMaxPixelSize: 950,
        kCGImageSourceShouldCacheImmediately: true,
      ]
      guard let source = CGImageSourceCreateWithData(raw as CFData, nil) else { return nil }
      var orientation = CGImagePropertyOrientation.up
      if let expected {
        guard let metadata = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
          let w = metadata[kCGImagePropertyPixelWidth] as? Int,
          let h = metadata[kCGImagePropertyPixelHeight] as? Int,
          CGSize(width: w, height: h) == expected,
          let value = CGImagePropertyOrientation(rawValue: metadata[kCGImagePropertyOrientation] as? UInt32 ?? 1),
          [.up, .down, .left, .right].contains(value) else { return nil }
        orientation = value
      }
      guard let reduced = CGImageSourceCreateThumbnailAtIndex(
          source, 0, options as CFDictionary),
        let jpeg = UIImage(cgImage: reduced).jpegData(compressionQuality: 0.82)
      else { return nil }
      return (jpeg, orientation)
    }

    // Capture exactly what is displayed. The caller interprets this evidence.
    func evidence() -> (String,Data) {
      guard unlocked, getenv("CONTROL_REVOKED") == nil else {return ("locked",Data())}
      guard let raw = LabScreenshotJPEG(), let jpeg = Control.thumbnail(raw)?.0 else {
        return ("capture_failed",Data())
      }
      guard unlocked, getenv("CONTROL_REVOKED") == nil else {return ("locked",Data())}
      return ("ok",jpeg)
    }

    func endVideo() {
      captureClock = nil
      streamID = nil
      frameMetrics = [:]
    }

    func startVideo(_ request: Object, publish: @escaping (Data) -> Void) throws {
      guard streamID == nil, let token = request["stream"] as? String,
        UUID(uuidString: token) != nil,
        self.unlocked, getenv("CONTROL_REVOKED") == nil,
        let read = LabMakeReader() else { throw Failure.changed }
      let screen = UIScreen.main
      displaySize = screen.fixedCoordinateSpace.bounds.size
      let scale = screen.scale
      let pixels = CGSize(width: (displaySize.width * scale).rounded(),
                          height: (displaySize.height * scale).rounded())
      streamID = token
      let queue = DispatchQueue(label:"phone.jpeg",qos:.userInitiated)
      let clock = DispatchSource.makeTimerSource(queue:queue)
      let slot = DispatchSemaphore(value:1)
      var first = 0.0, count = 0
      clock.schedule(deadline:.now(),repeating:1.0/15)
      clock.setEventHandler { [weak self] in
        guard !clock.isCancelled, ScreenUnlocked(), getenv("CONTROL_REVOKED") == nil,
              slot.wait(timeout:.now()) == .success else { return }
        let start = ProcessInfo.processInfo.systemUptime
        let raw = read()
        let captured = ProcessInfo.processInfo.systemUptime
        let sample = autoreleasepool { raw.flatMap { Control.thumbnail($0,expected:pixels) } }
        let encoded = ProcessInfo.processInfo.systemUptime
        RunLoop.main.perform(inModes:[.common]) {
          defer { slot.signal() }
          MainActor.assumeIsolated {
            guard let self, !clock.isCancelled else { return }
            let validating = ProcessInfo.processInfo.systemUptime
            guard let (jpeg,orientation) = sample, getenv("CONTROL_REVOKED") == nil,
              self.unlocked, screen.scale == scale,
              screen.fixedCoordinateSpace.bounds.size == self.displaySize else {
              self.endVideo()
              return
            }
            self.mapping = orientation
            guard let id = self.streamID else { return }
            let checked = ProcessInfo.processInfo.systemUptime
            if count == 0 { first = start }
            count += 1
            self.frameMetrics = [
              "runner_build":45,"target_hz":15,"frames":count,"span_us":Int((start-first)*1e6),
              "geometry_us":Int((checked-validating)*1e6),
              "validation_wait_us":Int((validating-encoded)*1e6),
              "validation_us":Int((checked-validating)*1e6),"cycle_us":Int((checked-start)*1e6)]
            var packet = Data("\(id) \(start) \(captured) \(encoded) \(checked) \(jpeg.count)\n".utf8)
            packet.append(jpeg)
            publish(packet)
          }
        }
      }
      captureClock = clock
      clock.resume()
    }

    func input(_ request: Object) throws -> Object {
      let started = ProcessInfo.processInfo.systemUptime
      guard let id = streamID, captureClock != nil, let orientation = mapping,
        let action = request["action"] as? Object, let op = action["type"] as? String,
        getenv("CONTROL_REVOKED") == nil, self.unlocked,
        UIScreen.main.fixedCoordinateSpace.bounds.size == displaySize else { throw Failure.changed }
      guard request["stream"] as? String == id else {
        return ["outcome":"rejected","reason":"stream_changed"]
      }
      let w = displaySize.width, h = displaySize.height
      func point(_ prefix:String = "") throws -> CGPoint {
        guard let a = action[prefix+"x"] as? Double, let b = action[prefix+"y"] as? Double else { throw Failure.invalid }
        return try mapped(a,b)
      }
      func mapped(_ a:Double, _ b:Double) throws -> CGPoint {
        guard (0...1000).contains(a), (0...1000).contains(b) else { throw Failure.invalid }
        let x = a/1000, y = b/1000
        let u,v:Double
        switch orientation {
        case .up: (u,v) = (x,y)
        case .down: (u,v) = (1-x,1-y)
        case .left: (u,v) = (1-y,x)
        case .right: (u,v) = (y,1-x)
        default: throw Failure.changed
        }
        return CGPoint(x:min(w-1,(u*w).rounded()),y:min(h-1,(v*h).rounded()))
      }
      let begin = ProcessInfo.processInfo.systemUptime
      switch op {
      case "tap","double_tap":
        let p = try point()
        guard SendLabTaps(p.x,p.y,op == "double_tap" ? 2 : 1) else { throw Failure.invalid }
      case "stroke":
        guard let points = action["points"] as? [[Double]], let lift = action["lift_ms"] as? Double,
              lift > 0, lift <= 75000, points.first?.last == 0 else { throw Failure.invalid }
        var last = -1.0
        let path = try points.map { row -> [NSNumber] in
          guard row.count == 3, row[2] > last, row[2] <= lift else { throw Failure.invalid }
          let p = try mapped(row[0],row[1])
          last = row[2]
          return [NSNumber(value:Double(p.x)),NSNumber(value:Double(p.y)),NSNumber(value:last/1000)]
        }
        guard SendLabStroke(path,lift/1000) else { throw Failure.invalid }
      case "drag":
        let p = try point(), q = try point("to_")
        guard p != q else { return ["outcome":"rejected","reason":"unsupported_target"] }
        guard SendLabDrag(p.x,p.y,q.x,q.y,380,false,false) else { throw Failure.invalid }
      case "home": XCUIDevice.shared.press(.home)
      case "spotlight":
        guard SendCommandKey(" ") else {throw Failure.invalid}
      case "select_all", "type":
        func reject(_ reason:String) -> Object { ["outcome":"rejected","reason":reason] }
        let selecting = op == "select_all"
        let text = action["text"] as? String ?? ""
        guard selecting || !text.isEmpty, text.utf8.count <= 4096,
              text.unicodeScalars.allSatisfy({$0 == "\n" || !CharacterSet.controlCharacters.contains($0)})
        else { return reject("unsupported_target") }
        let pid = ForegroundPID()
        guard pid > 0, let apps = InputApplications() as? [XCUIApplication], !apps.isEmpty
        else {return reject("unknown_foreground")}
        // A system overlay may expose no focus. Never emit a newline
        // without positive evidence of a single multiline editor.
        let multiline = text.contains("\n")
        var focused = false
        for app in apps {
          guard let root = try? app.snapshot() else {return reject("ax_unavailable")}
          var pending = [root]
          while let node = pending.popLast() {
            if KeyboardFocus(node) {
              if node.elementType == .secureTextField {return reject("secure_field")}
              if multiline && (focused || node.elementType != .textView) {
                return reject("unsupported_target")
              }
              focused = true
            }
            pending.append(contentsOf:node.children)
          }
        }
        if multiline && !focused {return reject("unsupported_target")}
        guard ForegroundPID() == pid, unlocked, mapping == orientation,
          getenv("CONTROL_REVOKED") == nil, streamID == id else { throw Failure.changed }
        guard (selecting ? SendCommandKey("a") : SendControlText(text)) else {throw Failure.invalid}
      default: throw Failure.invalid
      }
      return ["outcome":"executed","input_start":begin,"guard_us":Int((begin-started)*1e6),
              "perform_us":Int((ProcessInfo.processInfo.systemUptime-begin)*1e6),"capture_metrics":frameMetrics]
    }
  }
#endif
