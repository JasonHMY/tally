import Charts
import SwiftUI

// What the two systems have different names or habits for.

private struct InPanel: EnvironmentKey { static let defaultValue = false }
private struct OnShow: EnvironmentKey { static let defaultValue = true }
private struct Roomy: EnvironmentKey { static let defaultValue = true }

extension EnvironmentValues {
    /// The panel under the Mac's menu bar has the colours and the controls at its own head.
    var isInPanel: Bool { get { self[InPanel.self] } set { self[InPanel.self] = newValue } }
    /// Nobody is asked for numbers that nobody sees.
    var isOnShow: Bool { get { self[OnShow.self] } set { self[OnShow.self] = newValue } }
    /// Whether the numbers of a row have room beside its name.
    var isWide: Bool {
        #if os(macOS)
        !isInPanel
        #else
        horizontalSizeClass == .regular
        #endif
    }
    /// Whether all the columns of a wide list have room. Said once for the page: a Mac lays out a whole list, and to try it in every row takes seconds.
    var isRoomy: Bool { get { self[Roomy.self] } set { self[Roomy.self] = newValue } }
    /// Whether the type is too large for what stands side by side otherwise.
    var isStacked: Bool { dynamicTypeSize.isAccessibilitySize || (!isWide && dynamicTypeSize >= .xxLarge) }
}

#if os(macOS)
let arrowWidth = 17.0 // of a row that leads somewhere, with the room before it
let canGrow = false // the type, by the settings of the system
let iconSize = 18.0
let edge = 2.0 // from the figures to where the names of the other rows begin
#else
let arrowWidth = 21.0
let canGrow = true
let iconSize = 24.0
let edge = 8.0
#endif

extension Color {
    #if os(macOS)
    static let line = Color(nsColor: .separatorColor)
    #else
    static let line = Color(uiColor: .separator)
    #endif
}

#if os(iOS)
/// By itself the system shows a bar only while a finger rests on it. After a tap it stays, until the next one.
private struct Taps: ViewModifier {
    @Binding var place: Double?
    @State private var tapped: CGPoint?

    func body(content: Content) -> some View {
        content.chartXSelection(value: $place)
            .chartOverlay { chart in
                GeometryReader { room in
                    Color.clear.allowsHitTesting(false).onChange(of: tapped) {
                        guard let point = tapped, let plot = chart.plotFrame.map({ room[$0] }) else { return }
                        tapped = nil
                        let there = plot.contains(point) ? chart.value(atX: point.x - plot.minX, as: Double.self) : nil
                        place = there?.rounded(.down) == place?.rounded(.down) ? nil : there
                    }
                }
            }
            .simultaneousGesture(SpatialTapGesture().onEnded { tapped = $0.location })
    }
}
#endif

extension View {
    /// A button that is a whole row. A Mac would draw the button around it.
    @ViewBuilder func wholeRow() -> some View {
        #if os(macOS)
        buttonStyle(.plain)
        #else
        tint(.primary)
        #endif
    }

    /// Which bar of a chart is looked at: the one under the finger, or under the pointer without pressing.
    func looks(at place: Binding<Double?>) -> some View {
        #if os(macOS)
        chartOverlay { chart in
            GeometryReader { room in
                Color.clear.contentShape(.rect).onContinuousHover { phase in
                    guard case .active(let point) = phase, let plot = chart.plotFrame.map({ room[$0] }), plot.contains(point) else { return place.wrappedValue = nil }
                    place.wrappedValue = chart.value(atX: point.x - plot.minX, as: Double.self)
                }
            }
        }
        #else
        modifier(Taps(place: place))
        #endif
    }

    @ViewBuilder func title(isLarge: Bool) -> some View {
        #if os(macOS)
        self
        #else
        navigationBarTitleDisplayMode(isLarge ? .large : .inline)
        #endif
    }

    /// The way back from a page. In a window that is not SwiftUI's own the system leaves its button out.
    @ViewBuilder func leadsBack() -> some View {
        #if os(macOS)
        modifier(Back())
        #else
        self
        #endif
    }

    /// The last row of a long list brings the next ones when it is seen. A Mac makes all rows at once, so it is not enough that it is there.
    @ViewBuilder func atEnd(_ isLast: Bool, _ more: @escaping () -> Void) -> some View {
        if isLast { onScrollVisibilityChange(threshold: 0.01) { if $0 { more() } } } else { self }
    }

    /// In the bar of the window, or in the panel over the rows.
    @ViewBuilder func searches(_ text: Binding<String>) -> some View {
        #if os(macOS)
        modifier(Finder(text: text))
        #else
        searchable(text: text, prompt: say("search.sessions"))
        #endif
    }
}

#if os(iOS)
/// What has gone under the bar cannot be read through it. At rest there is no line across the colours.
struct Edge: ViewModifier {
    @State private var isOver = false

    func body(content: Content) -> some View {
        if #available(iOS 26, *) {
            content.scrollEdgeEffectStyle(isOver ? .hard : .soft, for: .top)
                .onScrollGeometryChange(for: Bool.self) { $0.contentOffset.y + $0.contentInsets.top > 8 } action: { isOver = $1 }
        } else { content }
    }
}
#endif

/// A row that opens in place, with its arrow where the others have theirs. By itself a Mac would put it before the name, and a phone would draw it black.
struct Fold: DisclosureGroupStyle {
    func makeBody(configuration: Configuration) -> some View {
        Button { withAnimation(Motion.standard) { configuration.isExpanded.toggle() } } label: {
            HStack(spacing: 10) {
                configuration.label.frame(maxWidth: .infinity, alignment: .leading)
                Image(systemName: "chevron.down").imageScale(.small).fontWeight(.semibold).foregroundStyle(.tertiary).rotationEffect(.degrees(configuration.isExpanded ? 180 : 0)).frame(width: arrowWidth - 10)
            }
            .contentShape(.rect)
        }
        .buttonStyle(.plain).accessibilityAddTraits(.isToggle)
        if configuration.isExpanded { configuration.content }
    }
}

#if os(macOS)
private struct Back: ViewModifier {
    @Environment(\.isInPanel) private var isInPanel
    @Environment(\.dismiss) private var dismiss

    func body(content: Content) -> some View {
        content.navigationBarBackButtonHidden().toolbar {
            if !isInPanel {
                ToolbarItem(placement: .navigation) { Button { dismiss() } label: { Label(t("Back"), systemImage: "chevron.left") }.keyboardShortcut("[") }
            }
        }
    }
}

private struct Finder: ViewModifier {
    @Binding var text: String
    @Environment(\.isInPanel) private var isInPanel

    func body(content: Content) -> some View {
        if isInPanel {
            VStack(spacing: 0) { SearchField(text: $text).padding(.horizontal, 20).padding(.vertical, 6); content } // not over the rows, which would be read through it
        } else { content.searchable(text: $text, prompt: say("search.sessions")) }
    }
}

/// The system's own, which SwiftUI only puts into the bar of a window.
private struct SearchField: NSViewRepresentable {
    @Binding var text: String

    func makeNSView(context: Context) -> NSSearchField {
        let field = NSSearchField()
        field.placeholderString = say("search.sessions")
        field.controlSize = .large
        field.delegate = context.coordinator
        return field
    }
    func updateNSView(_ field: NSSearchField, context: Context) { if field.stringValue != text { field.stringValue = text } }
    func makeCoordinator() -> Coordinator { Coordinator(text: $text) }

    final class Coordinator: NSObject, NSSearchFieldDelegate {
        @Binding var text: String
        init(text: Binding<String>) { _text = text }
        func controlTextDidChange(_ note: Notification) { text = (note.object as? NSSearchField)?.stringValue ?? "" }
    }
}
#endif

#if os(macOS)
/// The system's own bar turns grey in a window behind others. The company's colour says whose bar it is, so it stays.
struct LeftGauge: GaugeStyle {
    func makeBody(configuration: Configuration) -> some View {
        Capsule().fill(Tint.track).frame(height: 6).overlay(alignment: .leading) {
            GeometryReader { room in Capsule().fill(.tint).frame(width: configuration.value > 0 ? max(room.size.height, room.size.width * configuration.value) : 0) }
        }
    }
}
extension GaugeStyle where Self == LeftGauge { static var left: LeftGauge { LeftGauge() } }
#else
extension GaugeStyle where Self == AccessoryLinearCapacityGaugeStyle { static var left: Self { .accessoryLinearCapacity } }
#endif
