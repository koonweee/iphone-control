import SwiftUI

struct AgentRing: View {
  let accent: String?
  private let weight: CGFloat = 12
  var angle: Double? = nil

  private var ink: Color {
    guard let hex = accent, hex.count == 7, hex.first == "#",
      let rgb = UInt32(hex.dropFirst(), radix: 16) else { return .blue }
    return Color(red: Double(rgb >> 16) / 255, green: Double(rgb >> 8 & 255) / 255,
                 blue: Double(rgb & 255) / 255)
  }

  var body: some View {
    ZStack {
      if let angle {
        Circle().fill(ink.opacity(0.1)).blur(radius: 24)
        Circle().stroke(ink.opacity(0.12), lineWidth: weight)
        Circle().trim(from: 0, to: 0.74)
          .stroke(ink, style: StrokeStyle(lineWidth: weight, lineCap: .round))
          .rotationEffect(.degrees(angle))
      } else {
        Circle().stroke(ink, lineWidth: weight)
      }
    }
  }
}
