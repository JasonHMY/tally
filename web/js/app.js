/* Tally: the app around this page, when there is one. On a Mac the panel in the menu bar and the window both show it, on an iPhone the app has the pages at the bottom. */

const app = globalThis.webkit?.messageHandlers?.tally;

export const inApp = Boolean(app);
export const inPanel = inApp && document.documentElement.classList.contains("app-panel");
export const inPhone = inApp && document.documentElement.classList.contains("app-phone");

/** "open" its window, its "settings", the language this page is in, or for the phone the page that is shown and what they are called. */
export const tell = (word) => app?.postMessage(word);
