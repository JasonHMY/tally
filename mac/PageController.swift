import AppKit
import WebKit

/// The page, and what stands in for it while there is none.
final class PageController: NSViewController, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    enum Kind: String { case panel, window }

    private let kind: Kind
    private let source: Source
    var act: (String) -> Void = { _ in }

    private lazy var web = makeWeb()
    private let icon = NSImageView(image: NSApp.applicationIconImage)
    private let headline = NSTextField(wrappingLabelWithString: "")
    private let word = NSTextField(wrappingLabelWithString: "")
    private let spinner = NSProgressIndicator()
    private lazy var again = NSButton(title: "", target: self, action: #selector(retry))
    private lazy var other = NSButton(title: "", target: self, action: #selector(goElsewhere))
    private var page: URL?
    private var loading: WKNavigation?

    init(_ kind: Kind, source: Source) {
        (self.kind, self.source) = (kind, source)
        super.init(nibName: nil, bundle: nil)
    }
    @available(*, unavailable) required init?(coder: NSCoder) { fatalError() }

    private func makeWeb() -> WKWebView {
        let setup = WKWebViewConfiguration()
        setup.userContentController.addUserScript(WKUserScript(
            source: "document.documentElement.classList.add('app', 'app-\(kind.rawValue)')", injectionTime: .atDocumentStart, forMainFrameOnly: true))
        setup.userContentController.add(Weak(self), name: "tally")
        let web = WKWebView(frame: .zero, configuration: setup)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.isInspectable = ProcessInfo.processInfo.environment["TALLY_INSPECT"] != nil
        return web
    }

    override func loadView() {
        let large = kind == .window
        spinner.style = .spinning
        spinner.controlSize = .small
        icon.setAccessibilityElement(false)
        headline.font = .systemFont(ofSize: large ? 28 : 20, weight: .semibold)
        word.font = .systemFont(ofSize: large ? 15 : 13)
        word.textColor = .secondaryLabelColor
        (headline.alignment, word.alignment) = (.center, .center)
        again.controlSize = .large
        other.isBordered = false
        other.contentTintColor = .secondaryLabelColor
        let notice = NSStackView(views: [icon, headline, word, spinner, again, other])
        notice.orientation = .vertical
        notice.spacing = 12
        notice.setCustomSpacing(large ? 20 : 12, after: icon)
        notice.setCustomSpacing(large ? 28 : 20, after: word)
        view = NSView()
        for child in [notice, web] {
            child.translatesAutoresizingMaskIntoConstraints = false
            view.addSubview(child)
        }
        NSLayoutConstraint.activate([
            web.leadingAnchor.constraint(equalTo: view.leadingAnchor), web.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            web.topAnchor.constraint(equalTo: view.topAnchor), web.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            notice.centerXAnchor.constraint(equalTo: view.centerXAnchor), notice.centerYAnchor.constraint(equalTo: view.centerYAnchor),
            icon.widthAnchor.constraint(equalToConstant: large ? 112 : 72), icon.heightAnchor.constraint(equalTo: icon.widthAnchor),
            headline.widthAnchor.constraint(lessThanOrEqualToConstant: large ? 520 : 340),
            word.widthAnchor.constraint(lessThanOrEqualToConstant: large ? 420 : 340),
        ])
        if kind == .window {
            let strip = DragStrip()
            strip.translatesAutoresizingMaskIntoConstraints = false
            view.addSubview(strip)
            NSLayoutConstraint.activate([
                strip.leadingAnchor.constraint(equalTo: view.leadingAnchor), strip.trailingAnchor.constraint(equalTo: view.trailingAnchor),
                strip.topAnchor.constraint(equalTo: view.topAnchor), strip.heightAnchor.constraint(equalToConstant: 28),
            ])
        }
        update()
    }

    func update() {
        guard isViewLoaded else { return }
        switch source.state {
        case .asking:
            leave()
            say(t("Your coding tools keep their logs in your home folder. Tally only reads them, and nothing leaves this Mac."), asks: t("Every token, counted"))
        case .starting:
            leave()
            say(t("Reading the logs on this Mac. The first time takes a few minutes."), busy: true)
        case .ready(let address):
            if page != address { load(address) }
        case .failed(let why):
            leave()
            say(why)
        }
    }

    func reload() {
        if page != nil, !web.isHidden { loading = web.reload() } else { retry() }
    }

    private func load(_ address: URL) {
        page = address
        say("", busy: true)
        loading = web.load(blank)
    }

    /// The page of before does not go on out of sight. An empty one always comes first, `didCommit` asks for the next.
    private func leave() {
        page = nil
        loading = web.load(blank)
    }

    private let blank = URLRequest(url: URL(string: "about:blank")!)

    /// `asks` is the headline of the very first screen, where the one thing to do comes before everything else.
    private func say(_ text: String, busy: Bool = false, asks: String? = nil) {
        web.isHidden = true
        (headline.stringValue, headline.isHidden) = (asks ?? "", asks == nil)
        (word.stringValue, word.isHidden, icon.isHidden) = (text, text.isEmpty, text.isEmpty) // only a moment without words
        busy ? spinner.startAnimation(nil) : spinner.stopAnimation(nil)
        spinner.isHidden = !busy
        again.title = asks != nil ? t("Allow Access…") : t("Try Again")
        other.title = asks != nil ? t("Look at example data first") : t("Settings…")
        (again.isHidden, other.isHidden) = (busy, busy)
        again.keyEquivalent = asks != nil ? "\r" : ""
    }

    @objc private func retry() {
        switch source.state {
        case .ready(let address): load(address)
        case .asking: source.ask()
        default: source.start()
        }
    }

    #if DEBUG
    func run(_ script: String) { web.evaluateJavaScript(script) }
    #endif

    @objc private func goElsewhere() { act(source.state == .asking ? "example" : "settings") }

    // MARK: the page

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        if let word = message.body as? String { act(word) }
    }

    func webView(_ web: WKWebView, didCommit navigation: WKNavigation!) {
        guard let page, navigation === loading else { return }
        if web.url == blank.url { loading = web.load(URLRequest(url: page)); return }
        spinner.stopAnimation(nil)
        web.isHidden = false
        view.window?.makeFirstResponder(web) // left to itself, the window would put the keys, and a ring, on the first control
    }

    func webView(_ web: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        guard navigation === loading, let host = page?.host() else { return }
        leave()
        say(String(format: t("Cannot open %@."), host) + "\n" + error.localizedDescription)
    }

    func webViewWebContentProcessDidTerminate(_ web: WKWebView) { loading = web.reload() }

    /// Only the page itself is shown here. A link to anywhere else opens in the browser.
    func webView(_ web: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard let url = action.request.url else { return .cancel }
        if url.absoluteString == "about:blank" { return .allow }
        guard let page else { return .cancel }
        if url.scheme == page.scheme, url.host() == page.host(), url.port == page.port { return .allow }
        if action.navigationType == .linkActivated, ["http", "https"].contains(url.scheme) { NSWorkspace.shared.open(url) }
        return .cancel
    }

    func webView(_ web: WKWebView, createWebViewWith setup: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url, ["http", "https"].contains(url.scheme) { NSWorkspace.shared.open(url) }
        return nil
    }
}

/// The web view would keep its controller for ever otherwise.
private final class Weak: NSObject, WKScriptMessageHandler {
    private weak var target: WKScriptMessageHandler?
    init(_ target: WKScriptMessageHandler) { self.target = target }
    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(controller, didReceive: message)
    }
}

/// The window is moved by its top edge, where a title bar would be.
private final class DragStrip: NSView {
    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 { window?.performZoom(nil) } else { window?.performDrag(with: event) }
    }
}
