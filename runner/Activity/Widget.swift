import ActivityKit
import SwiftUI
import WidgetKit

extension ControlAttributes.ContentState {
  func ink(_ scheme: ColorScheme, stale: Bool) -> Color {
    if assistance != nil { return .orange }
    let neutral: Color = scheme == .dark ? Color(white: 0.89) : Color(white: 0.24)
    guard !stale, phase != "uncertain", let accent, accent.first == "#", accent.count == 7,
      accent.dropFirst().allSatisfy({ $0.isHexDigit }), let rgb = Int(accent.dropFirst(), radix: 16)
    else { return neutral }
    var c = [16, 8, 0].map { Double((rgb >> $0) & 255) / 255 }
    func luminance() -> Double {
      let v = c.map { $0 <= 0.04045 ? $0 / 12.92 : pow(($0 + 0.055) / 1.055, 2.4) }
      return v[0] * 0.2126 + v[1] * 0.7152 + v[2] * 0.0722
    }
    // Ensure a readable tint for dark Island and adaptive Lock Screen surfaces.
    for _ in 0..<12 {
      if scheme == .dark ? luminance() >= 0.30 : luminance() <= 0.15 { break }
      c = c.map { scheme == .dark ? $0 * 0.85 + 0.15 : $0 * 0.85 }
    }
    return Color(red: c[0], green: c[1], blue: c[2])
  }
  var title: String {
    switch phase {
    case "acting", "starting": return "Active"
    case "finishing": return "Finishing…"
    case "uncertain": return "Connection uncertain"
    case "waiting": return "Waiting for next action"
    case "assistance": return "Your turn"
    case "attention": return "Needs you"
    default: return "Connecting…"
    }
  }
}

struct AgentRing: View {
  let state: ControlAttributes.ContentState
  let stale: Bool
  let ink: Color
  @Environment(\.accessibilityReduceMotion) var reduced
  var body: some View {
    let phase = stale ? "uncertain" : state.phase
    let quiet = phase == "waiting"
    let broken = phase == "uncertain"
    let help = phase == "attention" || phase == "assistance"
    let pulse = phase == "acting" || help
    let ending = phase == "finishing"
    let duration =
      broken
      ? 0.70 : quiet ? 0.65 : help ? 0.96 : ending ? 0.42 : phase == "connecting" ? 0.78 : 0.56
    let identity = phase + String(state.sequence ?? 0)
    let spring = Animation.easeInOut(duration: help ? 0.24 : 0.28).repeatCount(
      help ? 4 : 2, autoreverses: true)
    ZStack {
      Circle().trim(from: 0, to: phase == "connecting" ? 0.74 : 1)
        .stroke(
          ink,
          style: StrokeStyle(
            lineWidth: quiet || broken ? 2.4 : 3.4, lineCap: .round, dash: broken ? [7, 5.56] : [])
        )
        .rotationEffect(.degrees(broken ? 14 : -90))
        .scaleEffect(quiet ? 0.88 : ending ? 0.35 : 1).opacity(quiet ? 0.65 : ending ? 0.25 : 1)
        .animation(reduced ? nil : .easeInOut(duration: duration), value: identity)
      if help {
        Circle().stroke(ink, lineWidth: 1).scaleEffect(1.32)
      }
      if pulse && !reduced {
        Circle().stroke(ink.opacity(0.42), lineWidth: 1.3).scaleEffect(1.12)
          .id(identity)
          .transition(
            .asymmetric(
              insertion: .scale(scale: 1.34).combined(with: .opacity).animation(spring),
              removal: .opacity))
      }
    }.frame(width: 16, height: 16).frame(width: 22, height: 22)
      .accessibilityElement(children: .ignore)
      .accessibilityLabel(state.heading + ", " + (broken ? "Connection uncertain" : state.title))
  }
}
struct Elapsed: View {
  let ink: Color
  let start: Int
  var expires: Date? = nil
  var body: some View {
    if let end = expires {
      Text(timerInterval: end.addingTimeInterval(-30)...end, countsDown: true)
        .monospacedDigit().foregroundStyle(.orange).frame(width: 48)
    } else {
    Text(Date(timeIntervalSince1970: Double(start)), style: .timer)
      .monospacedDigit().foregroundStyle(ink).frame(width: 62)
    }
  }
}
struct Controls: View {
  let context: ActivityViewContext<ControlAttributes>
  let expanded: Bool
  @Environment(\.colorScheme) var scheme
  var body: some View {
    let state = context.state
    let ink = state.ink(expanded ? .dark : scheme, stale: context.isStale)
    VStack(spacing: 10) {
      HStack {
        AgentRing(state: state, stale: context.isStale, ink: ink)
        Text(state.heading).foregroundStyle(ink).lineLimit(1).font(.subheadline.bold())
        Spacer()
        if !context.isStale { Elapsed(ink: ink, start: state.started, expires: state.expires) }
      }
      if let id = state.assistance, !context.isStale {
        Text(state.label ?? "User input required.").font(.subheadline.weight(.medium))
          .lineLimit(2).minimumScaleFactor(0.78).privacySensitive()
          .frame(maxWidth: .infinity, alignment: .leading)
        HStack {
          Button("Stop", intent: StopControl(context.attributes.request))
            .buttonStyle(.bordered).tint(.red)
          Spacer()
          Button("Continue", intent: ContinueControl(context.attributes.request, id))
            .buttonStyle(.borderedProminent).tint(.orange).foregroundStyle(.black)
        }.buttonBorderShape(.capsule)
      } else {
      HStack {
        VStack(alignment: .leading, spacing: 3) {
          Text(context.isStale ? "Connection timed out" : state.title).font(.headline)
          if expanded, let label = state.label, !context.isStale {
            Text(label).privacySensitive().font(.subheadline).foregroundStyle(.secondary).lineLimit(
              2)
          }
        }
        Spacer()
        if state.phase != "attention" {
          Button(intent: StopControl(context.attributes.request)) {
            Label("Stop", systemImage: "stop.fill").font(.subheadline.bold()).frame(minHeight: 32)
          }.buttonStyle(.bordered).tint(.red).buttonBorderShape(.capsule)
        }
      }
      }
    }.padding(expanded ? 5 : 16)
  }
}
@main struct ActivityWidget: Widget {
  var body: some WidgetConfiguration {
    ActivityConfiguration(for: ControlAttributes.self) { ctx in
      Controls(context: ctx, expanded: false)
    } dynamicIsland: { ctx in
      DynamicIsland {
        DynamicIslandExpandedRegion(.center) { Controls(context: ctx, expanded: true) }
      } compactLeading: {
        AgentRing(
          state: ctx.state, stale: ctx.isStale, ink: ctx.state.ink(.dark, stale: ctx.isStale))
      } compactTrailing: {
        if ctx.isStale {
          Image(systemName: "exclamationmark.circle").foregroundStyle(.orange)
        } else {
          Elapsed(ink: ctx.state.ink(.dark, stale: false), start: ctx.state.started, expires: ctx.state.expires)
        }
      } minimal: {
        AgentRing(
          state: ctx.state, stale: ctx.isStale, ink: ctx.state.ink(.dark, stale: ctx.isStale))
      }
    }
  }
}
