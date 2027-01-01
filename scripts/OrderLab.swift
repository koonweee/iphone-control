import SwiftUI

// Offline test store. Keep order data, ordering and layout identical between runs.
private struct Purchase: Identifiable {
    let id: Int
    let title: String
    let variant: String
    let icon: String
    let cents: Int
    let quantity: Int
    var status: String { id < 2 ? "In transit" : "Delivered" }
    var reference: String { "Order #\(8416 - id)" }
    var date: String { "Dec \(28 - id), 2026" }
    var total: String { String(format: "$%.2f", Double(cents * quantity) / 100) }
    var tint: Color { [.indigo, .teal, .orange, .purple, .blue][id % 5] }

    static let orders: [Purchase] = {
        let items: [(String, String, String, Int, Int)] = [
            ("Canvas tote", "Natural", "bag", 2490, 1),
            ("Trail bottle", "Sage · 500 ml", "waterbottle", 2100, 1),
            ("Travel adapter", "EU · White", "powerplug", 1290, 2),
            ("Trail bottle", "Ocean · 750 ml", "waterbottle", 2800, 1),
            ("Pocket notebook", "Grid · A6", "book.closed", 650, 3),
            ("Desk lamp", "Graphite", "lamp.desk", 5400, 1),
            ("Packing cubes", "Slate · Set of 3", "suitcase", 3900, 1),
            ("Ceramic mug", "Sage · 350 ml", "mug", 1750, 2),
            ("Trail bottle", "Sage · 1 L", "waterbottle", 3200, 1),
            ("USB-C cable", "Braided · 2 m", "cable.connector", 999, 2),
            ("Running cap", "Olive · Medium", "figure.run", 2290, 1),
            ("Travel wallet", "Chestnut", "wallet.bifold", 4800, 1),
            ("Trail bottle", "Sage · 750 ml", "waterbottle", 2740, 2),
            ("Canvas tote", "Midnight", "bag", 2490, 1),
            ("Travel adapter", "UK · Black", "powerplug", 1390, 1),
            ("Trail bottle", "Graphite · 750 ml", "waterbottle", 2800, 1),
            ("Desk lamp", "Cream", "lamp.desk", 5400, 1),
            ("Travel wallet", "Navy", "wallet.bifold", 4500, 1),
            ("Packing cubes", "Coral · Set of 3", "suitcase", 3900, 1),
            ("Pocket notebook", "Lined · A5", "book.closed", 890, 1)
        ]
        return items.enumerated().map { i, item in
            Purchase(id: i, title: item.0, variant: item.1, icon: item.2, cents: item.3, quantity: item.4)
        }
    }()
}

private struct Product: View {
    let order: Purchase
    var body: some View {
        HStack(spacing: 14) {
            Image(systemName: order.icon).font(.title).foregroundStyle(order.tint)
                .frame(width: 62, height: 66)
                .background(order.tint.opacity(0.12), in: RoundedRectangle(cornerRadius: 13))
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 5) {
                Text(order.title).font(.headline)
                Text(order.variant).font(.subheadline).foregroundStyle(.secondary)
            }
        }
    }
}

struct OrderLab: View {
    let reset: () -> Void
    @State private var run = UUID()
    var body: some View {
        List {
            Section {
                ForEach(Purchase.orders) { order in
                    NavigationLink(value: order.id) {
                        OrderRow(order: order)
                    }
                    .accessibilityLabel("\(order.title), \(order.variant), \(order.reference), \(order.status), \(order.date)")
                }
            } header: { Text("20 orders · Newest first") }
        }
        #if targetEnvironment(simulator)
        .onAppear {
            if ProcessInfo.processInfo.arguments.contains("--profile-motion") {
                MotionProbe.shared.start()
            }
        }
        #endif
        #if OUTBOUND_PIPELINE
        .onAppear { FixtureAudit.record("list") }
        #endif
        .navigationDestination(for: Int.self) { index in
            let order = Purchase.orders[index]
            List {
                Section {
                    Product(order: order).padding(.vertical, 8)
                    LabeledContent("Quantity", value: String(order.quantity))
                    LabeledContent("Status", value: order.status)
                    LabeledContent("Ordered", value: order.date)
                } header: { Text(order.reference) }
                Section("Payment") {
                    LabeledContent("Items", value: order.total)
                    LabeledContent("Shipping", value: "Free")
                    LabeledContent("Total paid", value: order.total).font(.headline)
                }
                Section("Phone Lab") {
                    LabeledContent("Run code", value: String(run.uuidString.prefix(6)) + "-" + String(order.id + 1)).monospacedDigit()
                }
            }
            #if OUTBOUND_PIPELINE
            .onAppear {
                FixtureAudit.record(order.id == 12 ? "target" : "other")
                let code = String(run.uuidString.prefix(6)) + "-" + String(order.id + 1)
                try? code.write(to: URL.libraryDirectory.appending(path: "pipeline-code"), atomically: true, encoding: .utf8)
            }
            #endif
            .toolbar { ToolbarItem(placement: .topBarTrailing) { Button("Reset lab") {
                #if OUTBOUND_PIPELINE
                FixtureAudit.record("reset")
                #endif
                reset()
            } } }
            .navigationTitle("Order details").navigationBarTitleDisplayMode(.inline)
        }
        .navigationTitle("My orders")
        .navigationBarTitleDisplayMode(.inline)
    }
}

private struct OrderRow: View {
    let order: Purchase
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(order.reference)
                Spacer()
                Text(order.status).foregroundStyle(.teal)
            }.font(.subheadline.weight(.medium))
            Product(order: order)
            Text(order.date).font(.caption).foregroundStyle(.secondary)
        }.padding(.vertical, 10)
    }
}

#if targetEnvironment(simulator)
// Numeric display-frame telemetry for the disposable simulator fixture only.
@MainActor private final class MotionProbe: NSObject {
    static let shared = MotionProbe()
    private weak var list: UIScrollView?
    private var link: CADisplayLink?
    private var file: FileHandle?
    private var previous = ""
    func start() {
        guard link == nil else { return }
        let url = URL.temporaryDirectory.appendingPathComponent("lab-motion.csv")
        try? Data().write(to: url)
        file = try? FileHandle(forWritingTo: url)
        link = CADisplayLink(target:self, selector:#selector(sample))
        link?.add(to:.main, forMode:.common)
    }
    func find(_ view:UIView) -> UIScrollView? {
        if let scroll = view as? UIScrollView, scroll.bounds.height > 400, scroll.contentSize.height > scroll.bounds.height + 100 { return scroll }
        for child in view.subviews {
            if let scroll = find(child) { return scroll }
        }
        return nil
    }
    @objc func sample() {
        if list?.window == nil {
            guard let window = (UIApplication.shared.connectedScenes.first as? UIWindowScene)?.keyWindow else { return }
            list = find(window)
        }
        guard let list else { return }
        let info = "\(list.contentOffset.y),\(list.isDragging ? 1 : 0),\(list.isDecelerating ? 1 : 0),\(list.bounds.height - list.adjustedContentInset.top - list.adjustedContentInset.bottom)"
        guard previous != info else { return }
        previous = info
        try? file?.write(contentsOf: Data("\(ProcessInfo.processInfo.systemUptime),\(info)\n".utf8))
    }
}
#endif
