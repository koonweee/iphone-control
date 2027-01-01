#if NATIVE_CAPTURE
  import UIKit
  import ScreenCaptureKit
  import CoreImage

  // Development-only, one instance per authenticated physical lease.
  final class NativeDisplay: NSObject, SCStreamOutput, SCStreamDelegate,
    SCContentSharingPickerObserver, @unchecked Sendable
  {
    private let output = DispatchQueue(label: "control.video", qos: .userInitiated)
    private let context = CIContext(options: [.cacheIntermediates: false])
    private let lock = NSLock()
    private var latest: (Double, Data)?
    private var stage = "connecting"
    private var closed = false
    private var next = 0.0
    @MainActor private var active: SCStream?
    @MainActor private var watching = false

    @MainActor func start(_ token: String) {
      guard token.count == 64,
        let ip = try? String(
          contentsOf: URL.libraryDirectory.appendingPathComponent("tail-ip"), encoding: .utf8)
      else { return }
      DispatchQueue.global(qos: .userInitiated).async { [self] in
        defer { Task { @MainActor in self.stop() } }
        serve(ip, Data(token.utf8))
      }
    }

    @MainActor private func present() {
      guard !lock.withLock({ closed }), !watching else { return }
      let picker = SCContentSharingPicker.shared
      guard picker.isAvailable else {
        stop("unavailable")
        return
      }
      var config = SCContentSharingPickerConfiguration()
      config.showsMicrophoneControl = false
      config.showsCameraControl = false
      picker.defaultConfiguration = config
      picker.add(self)
      picker.isActive = true
      watching = true
      let foreground = UIApplication.shared.applicationState == .active
      lock.withLock { stage = foreground ? "picker-active" : "picker-background" }
      picker.present()
    }

    func contentSharingPicker(_ picker: SCContentSharingPicker, didCancelFor stream: SCStream?) {
      Task { @MainActor in self.stop("cancelled") }
    }
    func contentSharingPickerStartDidFailWithError(_ error: Error) {
      Task { @MainActor in self.stop("picker-error-\((error as NSError).code)") }
    }
    func contentSharingPicker(
      _ picker: SCContentSharingPicker, didUpdateWith filter: SCContentFilter, for stream: SCStream?
    ) {
      Task { @MainActor in
        guard self.watching, self.active == nil, stream == nil, filter.style == .display else {
          self.stop("unexpected-filter")
          return
        }
        let config = SCStreamConfiguration()
        config.capturesAudio = false
        let rect = UIScreen.main.bounds
        config.width = Int((950 * rect.width / rect.height / 2).rounded()) * 2
        config.height = 950
        let session = SCStream(filter: filter, configuration: config, delegate: self)
        self.active = session
        self.lock.withLock { self.stage = "selected" }
        do {
          try session.addStreamOutput(self, type: .screen, sampleHandlerQueue: self.output)
          try await session.startCapture()
          if self.active !== session { try? await session.stopCapture() }
        } catch { self.stop("capture-error-\((error as NSError).code)") }
      }
    }

    @MainActor func stop(_ reason: String = "stopped") {
      lock.withLock {
        if !closed { stage = reason }
        closed = true
        latest = nil
      }
      if watching {
        watching = false
        let picker = SCContentSharingPicker.shared
        picker.remove(self)
        picker.isActive = false
      }
      if let stream = active {
        active = nil
        stream.stopCapture { _ in }
      }
    }
    func stream(_ stream: SCStream, didStopWithError error: Error) {
      Task { @MainActor in self.stop("ended-\((error as NSError).code)") }
    }
    func stream(
      _ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType
    ) {
      let now = ProcessInfo.processInfo.systemUptime
      guard type == .screen, now >= next, !lock.withLock({ closed }),
        sample.isValid, let buffer = sample.imageBuffer
      else { return }
      next = now + 0.043
      let pixels = CIImage(cvPixelBuffer: buffer)
      guard
        let data = context.jpegRepresentation(
          of: pixels, colorSpace: CGColorSpaceCreateDeviceRGB(),
          options: [
            CIImageRepresentationOption(
              rawValue: kCGImageDestinationLossyCompressionQuality as String): 0.82
          ])
      else { return }
      lock.withLock {
        if !closed {
          latest = (now, data)
          stage = "live"
        }
      }
    }

    private func serve(_ ip: String, _ token: Data) {
      let fd = socket(AF_INET, SOCK_STREAM, 0)
      guard fd >= 0 else { return }
      defer { close(fd) }
      var on: Int32 = 1
      setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &on, 4)
      var address = sockaddr_in()
      address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
      address.sin_family = sa_family_t(AF_INET)
      address.sin_port = UInt16(18794).bigEndian
      guard inet_pton(AF_INET, ip, &address.sin_addr) == 1,
        address.sin_addr.s_addr.bigEndian >> 22 == (0x6440_0000 >> 22),
        withUnsafePointer(
          to: &address,
          { p in
            p.withMemoryRebound(to: sockaddr.self, capacity: 1) {
              bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
          }) == 0, listen(fd, 1) == 0
      else { return }
      var ready = pollfd(fd: fd, events: Int16(POLLIN), revents: 0)
      guard poll(&ready, 1, 20000) > 0, !lock.withLock({ closed }) else { return }
      let peer = accept(fd, nil, nil)
      guard peer >= 0 else { return }
      let file = FileHandle(fileDescriptor: peer, closeOnDealloc: false)
      defer { close(peer) }
      var limit = timeval(tv_sec: 1, tv_usec: 0)
      for opt in [SO_RCVTIMEO, SO_SNDTIMEO] {
        setsockopt(peer, SOL_SOCKET, opt, &limit, socklen_t(MemoryLayout.size(ofValue: limit)))
      }
      setsockopt(peer, SOL_SOCKET, SO_NOSIGPIPE, &on, 4)
      setsockopt(peer, IPPROTO_TCP, TCP_NODELAY, &on, 4)
      var incoming = [UInt8](repeating: 0, count: 64)
      guard recv(peer, &incoming, 64, MSG_WAITALL) == 64, Data(incoming) == token else { return }
      let now = { ProcessInfo.processInfo.systemUptime }
      do {
        for _ in 0..<5 {
          var byte: UInt8 = 0
          guard recv(peer, &byte, 1, 0) == 1 else { return }
          try file.write(contentsOf: Data("\(now())\n".utf8))
        }
        Task { @MainActor in self.present() }
        let end = now() + 120
        var sent = 0.0
        var lastStatus = ""
        while now() < end && getenv("CONTROL_REVOKED") == nil {
          let (current, status, done) = lock.withLock { (latest, stage, closed) }
          if status != lastStatus {
            try file.write(contentsOf: Data("status \(status)\n".utf8))
            lastStatus = status
          }
          if done { return }
          var check = pollfd(fd: peer, events: Int16(POLLIN), revents: 0)
          if poll(&check, 1, 5) != 0 { return }
          if let (stamp, data) = current, stamp > sent {
            guard !lock.withLock({ closed }), getenv("CONTROL_REVOKED") == nil else { return }
            var packet = Data("\(stamp) \(now()) 0 \(data.count)\n".utf8)
            packet.append(data)
            try file.write(contentsOf: packet)
            sent = stamp
          }
        }
      } catch { return }
    }
  }
#endif
