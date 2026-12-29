// node contrib/icon/render.mjs: makes web/icon.svg, the PNGs and the layers of the Mac icon from icon.svg. Needs Chrome.
import { spawn } from "node:child_process";
import { chromeAt } from "../chrome.mjs";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";

const at = (path) => fileURLToPath(new URL(path, import.meta.url));
const source = readFileSync(at("icon.svg"), "utf8").replace(/\n?\s*<!--.*?-->/s, "");
const small = source.replace(/>\s+</g, "><");
// A browser tab and a header show the icon as it is, so it brings its own corners.
const rounded = small.replace(/<defs>/, '<defs><clipPath id="corners"><rect width="1024" height="1024" rx="230"/></clipPath>').replace("</defs>", '</defs><g clip-path="url(#corners)">').replace(/<\/svg>\s*$/, "</g></svg>\n");
writeFileSync(at("../../web/icon.svg"), rounded);

const own = mkdtempSync(tmpdir() + "/tally-icon-");
const chrome = spawn(chromeAt(), ["--headless", "--remote-debugging-port=0", "--hide-scrollbars", `--user-data-dir=${own}`, "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
process.on("exit", () => { chrome.kill("SIGKILL"); rmSync(own, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 }); }); // 30 MB each time, which nobody would clear away
const address = await new Promise((ok) => { let said = ""; chrome.stderr.on("data", (d) => { said += d; const found = /ws:\/\/\S+/.exec(said); if (found) ok(found[0]); }); });
const socket = new WebSocket(address);
await new Promise((ok) => socket.addEventListener("open", ok));
let id = 0;
const waiting = new Map();
socket.addEventListener("message", ({ data }) => { const m = JSON.parse(data); waiting.get(m.id)?.(m.result); });
const send = (method, params = {}, sessionId) => new Promise((ok) => { waiting.set(++id, ok); socket.send(JSON.stringify({ id, method, params, sessionId })); });
const { targetId } = await send("Target.createTarget", { url: "about:blank" });
const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });

/** hidden: ids left out, for a layer. */
async function png(file, size, hidden = []) {
  await send("Emulation.setDeviceMetricsOverride", { width: size, height: size, deviceScaleFactor: 1, mobile: false }, sessionId);
  await send("Emulation.setDefaultBackgroundColorOverride", { color: { r: 0, g: 0, b: 0, a: 0 } }, sessionId);
  const page = `<style>body{margin:0}svg{display:block;width:100vw}${hidden.map((x) => "#" + x).join()}{visibility:hidden}</style>${small}`;
  await send("Runtime.evaluate", { expression: `document.documentElement.innerHTML=${JSON.stringify(page)};new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))`, awaitPromise: true }, sessionId);
  const { data } = await send("Page.captureScreenshot", { format: "png" }, sessionId);
  writeFileSync(at(file), Buffer.from(data, "base64"));
}

for (const size of [180, 192, 512]) await png(`../../web/icon-${size}.png`, size);
const layers = { sky: ["posts", "light"], posts: ["sky", "light"], light: ["sky", "posts"] };
mkdirSync(at("Tally.icon/Assets"), { recursive: true });
for (const [name, hidden] of Object.entries(layers)) await png(`Tally.icon/Assets/${name}.png`, 1024, hidden);
await send("Browser.close");
