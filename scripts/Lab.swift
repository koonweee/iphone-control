import SwiftUI

@main
struct Lab: App {
    #if ATTENDED_PROFILE
    init() { TouchClock.install() }
    #elseif targetEnvironment(simulator)
    init() {
        if ProcessInfo.processInfo.environment["LAB_LIFT"] == "1" {
            TouchClock.install()
        }
    }
    #endif
    var body: some Scene {
        WindowGroup {
            TestScreen()
            #if OUTBOUND_PIPELINE
              .overlay { FrameMarker() }
            #endif
        }
    }
}

struct TestScreen: View {
    #if ATTENDED_PROFILE
    private let fpsMode: Bool = {
        let file = URL.libraryDirectory.appendingPathComponent("fps-probe")
        guard let data = try? String(contentsOf:file,encoding:.utf8), let deadline = Double(data) else {return false}
        try? FileManager.default.removeItem(at:file)
        return (0...120).contains(deadline - Date().timeIntervalSince1970)
    }()
    #endif
    @State private var count = 0
    @State private var path = NavigationPath()
    #if targetEnvironment(simulator)
    @State private var showWeb = ProcessInfo.processInfo.environment["LAB_WEB"] == "1"
    #endif
    @State private var text = ""
    var body: some View {
        NavigationStack(path: $path) {
            Form {
                Section("Visual target") {
                    Button("Add one") { count += 1 }
                    Text("Count \(count)")
                    Button("Reset") { count = 0 }
                }
                Section("Text input") {
                    TextField("Enter sample", text: $text)
                    Text("Echo \(text)")
                }
                Section("Scroll test") {
                    ForEach(1...40, id: \.self) { n in Text("Row \(n)") }
                }
            }.navigationTitle("Phone Lab")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    NavigationLink("Orders", value: "orders")
                }
            }
            .navigationDestination(for: String.self) { _ in
                OrderLab { path = NavigationPath() }
            }
            #if targetEnvironment(simulator)
            .onAppear { if ProcessInfo.processInfo.environment["LAB_STREAM"] == "1" { StreamGuard.shared.start() } }
            .sheet(isPresented: $showWeb) { WebFixture() }
            #elseif ATTENDED_PROFILE
            .onAppear { LabVideo.shared.start() }
            .overlay(alignment:.bottom) {
                if fpsMode {
                    TimelineView(.animation) { tick in
                        let n = Int(tick.date.timeIntervalSince1970 * 60)
                        HStack(spacing:0) {
                            ForEach(0..<12,id: \.self) { bit in
                                Rectangle().fill((n >> bit) & 1 == 1 ? Color.white : Color.black)
                            }
                        }.frame(height:30).overlay(Rectangle().strokeBorder(Color.green,lineWidth:3))
                    }.allowsHitTesting(false).accessibilityHidden(true)
                }
            }
            #endif
        }
    }
}

#if targetEnvironment(simulator)
import SafariServices

// Isolated loopback webpage for cross-process UI tests.
private struct WebFixture: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> SFSafariViewController {
        SFSafariViewController(url: URL(string: "http://127.0.0.1:18781/")!)
    }
    func updateUIViewController(_ controller: SFSafariViewController, context: Context) {}
}
#endif

#if targetEnvironment(simulator)
// Only an uptime heartbeat, never view content. Independent of XCTest execution.
@MainActor private final class StreamGuard: NSObject {
    static let shared = StreamGuard()
    private var file: FileHandle?
    private var keyboard = false
    func start() {
        guard file == nil else { return }
        let url = URL.temporaryDirectory.appendingPathComponent("lab-active")
        try? Data().write(to: url)
        file = try? FileHandle(forWritingTo: url)
        for name in [UIApplication.willResignActiveNotification, UIApplication.didEnterBackgroundNotification,
                     UIResponder.keyboardWillShowNotification] {
            NotificationCenter.default.addObserver(self, selector: #selector(revoke), name:name, object:nil)
        }
        CADisplayLink(target:self, selector:#selector(sample)).add(to:.main, forMode:.common)
    }
    @objc func revoke() {
        keyboard = true
        write(0)
    }
    func write(_ value: UInt64) {
        guard let file else { return }
        var stamp = value
        withUnsafeBytes(of:&stamp) { bytes in
            _ = pwrite(file.fileDescriptor,bytes.baseAddress,bytes.count,0)
        }
    }
    @objc func sample() {
        guard !keyboard, UIApplication.shared.applicationState == .active,
           let scene = UIApplication.shared.connectedScenes.first as? UIWindowScene,
           scene.activationState == .foregroundActive, let window = scene.keyWindow,
           window.rootViewController?.presentedViewController == nil,
           !window.isHidden, window.windowLevel == .normal else { write(0); return }
        write(DispatchTime.now().uptimeNanoseconds)
    }
}
#endif

#if targetEnvironment(simulator) || ATTENDED_PROFILE
// Synthetic fixture instrumentation only. No coordinates, UI contents or action decisions.
@MainActor enum TouchClock {
    static var latest: Double = 0
    static var file: FileHandle?
    static func install() {
        let url = URL.temporaryDirectory.appendingPathComponent("lab-lift")
        guard let original = class_getInstanceMethod(UIWindow.self, #selector(UIWindow.sendEvent(_:))),
              let instrumented = class_getInstanceMethod(UIWindow.self, #selector(UIWindow.labTouchEvent(_:))),
              (try? Data().write(to: url)) != nil else { return }
        file = try? FileHandle(forWritingTo: url)
        method_exchangeImplementations(original, instrumented)
    }
}

extension UIWindow {
    @objc fileprivate func labTouchEvent(_ event: UIEvent) {
        labTouchEvent(event)
        guard event.type == .touches, let touches = event.allTouches, touches.count == 1,
              let touch = touches.first, touch.window === self, let file = TouchClock.file else { return }
        var value: UInt64 = touch.phase == .ended ? DispatchTime.now().uptimeNanoseconds : 0
        if value != 0 { TouchClock.latest = Double(value) / 1e9 }
        withUnsafeBytes(of: &value) { bytes in
            _ = pwrite(file.fileDescriptor, bytes.baseAddress, bytes.count, 0)
        }
    }
}
#endif
