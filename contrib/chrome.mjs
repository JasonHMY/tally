/* Chrome without a window, for the pictures and the film. Node 22 or newer. */
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, readdirSync, rmSync } from "node:fs";
import { homedir, tmpdir } from "node:os";

export const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));

/** The program. The small one of Playwright where it is installed: the whole app reports to macOS each time it starts, and many starts keep that busy for hours. */
export function chromeAt() {
  const cache = homedir() + "/Library/Caches/ms-playwright";
  const shells = (existsSync(cache) ? readdirSync(cache) : []).filter((name) => name.startsWith("chromium_headless_shell-"))
    .sort((a, b) => b.localeCompare(a, "en", { numeric: true })).map((name) => `${cache}/${name}/chrome-headless-shell-mac-arm64/chrome-headless-shell`);
  return process.env.CHROME || shells.find(existsSync) || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
}

export async function startChrome() {
  const own = mkdtempSync(tmpdir() + "/tally-pictures-");
  const chrome = spawn(chromeAt(), ["--headless", "--remote-debugging-port=0", "--hide-scrollbars", `--user-data-dir=${own}`, "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
  process.on("exit", () => { chrome.kill("SIGKILL"); rmSync(own, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 }); }); // 30 MB each time, which nobody would clear away
  const address = await new Promise((ok) => { let said = ""; chrome.stderr.on("data", (d) => { said += d; const found = /ws:\/\/\S+/.exec(said); if (found) ok(found[0]); }); });
  const socket = new WebSocket(address);
  await new Promise((ok) => socket.addEventListener("open", ok));
  let id = 0;
  const waiting = new Map();
  socket.addEventListener("message", ({ data }) => { const m = JSON.parse(data); waiting.get(m.id)?.(m.result ?? m); waiting.delete(m.id); });
  const send = (method, params = {}, sessionId) => new Promise((ok) => { waiting.set(++id, ok); socket.send(JSON.stringify({ id, method, params, sessionId })); });

  /** A page of its own. panel: as the Mac app shows it in the menu bar, for every address with a #, also inside of frames. */
  async function open(url, { w, h, scale = 2, dark = false, lang = "en", panel = false, still = true }) {
    const { browserContextId } = await send("Target.createBrowserContext");
    const { targetId } = await send("Target.createTarget", { url: "about:blank", browserContextId });
    const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
    const s = (method, params) => send(method, params, sessionId);
    const run = async (expression) => { const { result, exceptionDetails } = await s("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true }); if (exceptionDetails) throw new Error(exceptionDetails.exception?.description); return result.value; };
    await s("Page.enable");
    await s("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: scale, mobile: !panel && w < 500 });
    await s("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: dark ? "dark" : "light" }, { name: "prefers-reduced-motion", value: still ? "reduce" : "no-preference" }] });
    await s("Page.addScriptToEvaluateOnNewDocument", { source: `if (location.protocol === "http:") localStorage.setItem("tally.lang.v1", "${lang}");
      addEventListener("DOMContentLoaded", () => document.head.insertAdjacentHTML("beforeend", "<style>.banner.calm { display: none !important; }</style>"));` + (panel ? `
      if (location.hash) {
        window.webkit = { messageHandlers: { tally: { postMessage() {} } } };
        const name = () => document.documentElement?.classList.add("app", "app-panel");
        name();
        new MutationObserver(name).observe(document, { childList: true });
      }` : "") });
    await s("Page.navigate", { url });
    return {
      run,
      until: async (selector) => { for (let i = 0; i < 100 && !(await run(`!!document.querySelector(${JSON.stringify(selector)})`)); i++) await sleep(100); },
      shot: async (format = "webp", quality = 90) => Buffer.from((await s("Page.captureScreenshot", { format, ...(format === "png" ? {} : { quality }) })).data, "base64"),
      close: () => send("Target.disposeBrowserContext", { browserContextId }),
    };
  }
  return { open, stop: async () => { await send("Browser.close"); chrome.stderr.destroy(); } }; // a helper of Chrome can hold on to it for minutes
}

/* One piece of the real page, large, on a quiet ground in the colour of the icon. Light comes from the top left. */
const STAGE = `
  body > *:not(#stage) { display: none !important; } body::before { display: none !important; }
  #stage { position: fixed; inset: 0; overflow: hidden; color: #1c1633; background: radial-gradient(130% 120% at 12% -12%, #f5f2ff, transparent 62%), #dcd5f8; }
  #stage :is(.card, .panel) { position: absolute; margin: 0; box-shadow: inset 0 1.5px 0 #fff, 0 0 0 .5px rgb(52 32 130 / .14), 0 1px 1px rgb(52 32 130 / .05), 0 3px 6px -1px rgb(52 32 130 / .06), 0 10px 20px -4px rgb(52 32 130 / .08), 0 28px 48px -10px rgb(52 32 130 / .13), 0 64px 96px -20px rgb(52 32 130 / .2); }
  #stage .behind { box-shadow: 0 1px 2px rgb(52 32 130 / .04), 0 8px 18px -6px rgb(52 32 130 / .08); }
  #stage .bar { position: absolute; inset: 0 0 auto; height: 44px; background: rgb(255 255 255 / .42); }
  #stage .item { position: absolute; left: 50%; top: 5px; transform: translateX(-50%); display: flex; align-items: center; gap: 8px; height: 34px; padding: 0 14px 0 11px; border-radius: 17px; background: rgb(52 32 130 / .16); font: 500 19px system-ui; font-variant-numeric: tabular-nums; }
  #stage svg.line { width: 25px; height: 25px; fill: none; stroke: currentColor; stroke-width: 2.4; stroke-linecap: round; stroke-linejoin: round; }
  #stage .panel { left: 50%; top: 52px; width: 440px; height: 640px; overflow: hidden; border-radius: 22px; transform-origin: 0 0; }
  #stage .panel img { display: block; width: 440px; }
  #stage .panel .tile { position: absolute; left: 24px; top: 10px; width: 24px; border-radius: 5.4px; }`;

/** Script for the page: `js` takes pieces of it with `take(selector, class)`, `panel(picture, zoom, figure)` puts the menu bar and the panel there. */
export const onStage = (css, js) => `(async () => {
  const stage = document.createElement("div"); stage.id = "stage";
  const take = (selector, cls = "") => { const el = document.querySelector(selector).cloneNode(true); el.classList.add(...cls.split(" ").filter(Boolean)); stage.append(el); return el; };
  const panel = (picture, zoom, figure = document.querySelector(".figures b").textContent) => stage.insertAdjacentHTML("beforeend", '<div class="bar"><div class="item"><svg class="line" viewBox="0 0 24 24"><path d="M6.5 14.5L12 9l5.5 5.5"/></svg>' + figure + '</div></div><div class="panel" style="transform:scale(' + zoom + ') translateX(-50%)"><img src="' + picture + '"><img class="tile" src="/icon-192.png"></div>');
  ${js}
  document.head.append(Object.assign(document.createElement("style"), { textContent: ${JSON.stringify(STAGE + css)} }));
  document.body.append(stage);
  await Promise.all([...stage.querySelectorAll("img")].map((x) => x.decode()));
})()`;
