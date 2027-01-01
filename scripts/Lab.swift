import SwiftUI

@main
struct Lab: App {
    var body: some Scene {
        WindowGroup {
            TestScreen()
        }
    }
}

struct TestScreen: View {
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
            .sheet(isPresented: $showWeb) { WebFixture() }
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
