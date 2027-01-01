import UIKit
import Darwin

// One connection per provisioned run. No screen, keyboard or other window capture.
@MainActor final class LabVideo {
    static let shared = LabVideo()
    private var armed = false
    func start() {
        guard !armed else { return }
        armed = true
        // Same device monotonic clock as the notification handler. Sample
        // the first display refresh with a foreground, visible key window.
        CADisplayLink(target: self, selector: #selector(firstRefresh(_:))).add(to: .main, forMode: .common)
        let url = URL.libraryDirectory.appendingPathComponent("video-session")
        guard let config = try? String(contentsOf: url, encoding: .utf8).split(separator: " "),
              config.count == 2, config[1].count == 64,
              (try? FileManager.default.removeItem(at: url)) != nil else { return }
        let ip = String(config[0]), token = Data(config[1].utf8)
        DispatchQueue.global(qos: .userInitiated).async {
            Self.stream(ip, token)
        }
    }

    @objc private func firstRefresh(_ link: CADisplayLink) {
        guard let scene = UIApplication.shared.connectedScenes.first as? UIWindowScene,
              scene.activationState == .foregroundActive, let window = scene.keyWindow,
              !window.isHidden, window.alpha > 0 else { return }
        let uptime = ProcessInfo.processInfo.systemUptime
        link.invalidate()
        try? String(uptime).write(to: URL.libraryDirectory.appending(path: "visible-uptime"),
                                  atomically: true, encoding: .utf8)
    }

    private func frame() -> (Data, Double)? {
        guard UIApplication.shared.applicationState == .active,
              let scene = UIApplication.shared.connectedScenes.first as? UIWindowScene,
              scene.activationState == .foregroundActive, scene.interfaceOrientation == .portrait,
              let window = scene.keyWindow, window.windowLevel == .normal,
              !window.isHidden, window.rootViewController?.presentedViewController == nil else { return nil }
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        let h = CGFloat(950)
        let w = (h * window.bounds.width / window.bounds.height / 2).rounded() * 2
        let rect = CGRect(x: 0, y: 0, width: w, height: h)
        var ok = false
        let image = UIGraphicsImageRenderer(size: rect.size, format: format).image { _ in
            ok = window.drawHierarchy(in: rect, afterScreenUpdates: false)
        }
        guard ok else { return nil }
        guard let jpeg = image.jpegData(compressionQuality: 0.82) else { return nil }
        return (jpeg, TouchClock.latest)
    }

    nonisolated private static func stream(_ ip: String, _ token: Data) {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return }
        defer { close(fd) }
        var on: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &on, 4)
        var address = sockaddr_in()
        address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = UInt16(18793).bigEndian
        guard inet_pton(AF_INET, ip, &address.sin_addr) == 1,
              address.sin_addr.s_addr.bigEndian >> 22 == (0x64400000 >> 22),
              withUnsafePointer(to: &address, { p in
                  p.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) }
              }) == 0, listen(fd, 1) == 0 else { return }
        var ready = pollfd(fd: fd, events: Int16(POLLIN), revents: 0)
        guard poll(&ready, 1, 45000) > 0 else { return }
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
            let end = now() + 85
            var tick = now()
            while now() < end {
                let delay = tick - now()
                if delay > 0 { Thread.sleep(forTimeInterval: delay) }
                let start = now()
                tick = max(tick + 0.05, start + 0.045)
                guard let (data, lift) = DispatchQueue.main.sync(execute: {
                    autoreleasepool { LabVideo.shared.frame() }
                }) else { return }
                var packet = Data("\(start) \(now()) \(lift) \(data.count)\n".utf8)
                packet.append(data)
                try file.write(contentsOf: packet)
            }
        } catch { return }
    }
}
