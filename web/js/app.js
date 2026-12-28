/* Tally: the Mac app around this page, when there is one. The panel in the menu bar and the window both show this page. */

const app = window.webkit?.messageHandlers?.tally;

export const inApp = Boolean(app);
export const inPanel = inApp && document.documentElement.classList.contains("app-panel");

/** "open" its window, its "settings", or the language this page is in. */
export const tell = (word) => app?.postMessage(word);
