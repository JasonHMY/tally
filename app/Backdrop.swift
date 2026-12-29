import SwiftUI

/// It stays put while the page scrolls.
struct Backdrop: View {
    var sample: Look? // in the settings, or the one that is picked
    @Environment(Desk.self) private var desk
    @Environment(\.isInPanel) private var isInPanel
    @Environment(\.accessibilityReduceTransparency) private var isSolid

    var body: some View {
        let look = sample ?? desk.look
        ZStack {
            switch look.ground {
            case .plain: Color.sheet
            case .glass where !isSolid:
                #if os(macOS)
                if sample == nil {
                    if !isInPanel { Pane() } // the panel has its own, which grows with it
                    Color.sheet.opacity(isInPanel ? 0.4 : 0.5) // or grey words are lost where it is bright behind them
                    LinearGradient(colors: look.theme.wash, startPoint: .leading, endPoint: .trailing)
                        .mask(LinearGradient(colors: [.black, .black.opacity(0.35)], startPoint: .top, endPoint: .bottom)).opacity(look.theme.id.isEmpty ? 0.30 : 0.42)
                } else { wash(look.theme, Color.sheet) }
                #else
                wash(look.theme, look.theme.wash[1].opacity(0.55)) // nothing is behind an app on a phone: the glass is in the cards
                #endif
            default: wash(look.theme, Color(light: 0xF5F3FA, dark: 0x05020C))
            }
        }
        .ignoresSafeArea()
    }

    private func wash(_ theme: Theme, _ foot: Color) -> some View {
        ZStack {
            LinearGradient(colors: theme.wash, startPoint: .leading, endPoint: .trailing)
            LinearGradient(stops: [.init(color: foot.opacity(0), location: 0), .init(color: foot, location: 0.7)], startPoint: .top, endPoint: .bottom)
        }
    }
}

extension Color {
    #if os(macOS)
    static let sheet = Color(nsColor: .windowBackgroundColor)
    #else
    static let sheet = Color(uiColor: .systemGroupedBackground)
    #endif
}
