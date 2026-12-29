// Takes the pictures of the README and the larger ones to tell people about it, all from made-up data. Needs Chrome.
//   TZ=America/Los_Angeles TALLY_HUB_CONFIG=/dev/null python3 server.py --demo --port 8798    (somewhere where the day is nearly over)
//   node contrib/pictures.mjs [name of one of them]
// The panel of the Mac app is not a page: MAC_PANEL=<folder with en.png and zh.png> puts pictures of it under a menu bar:
// the limits, 440 by 720 points and four pixels to the point (1760 by 2880), since it stands here larger than on a screen.
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { onStage, sleep, startChrome } from "./chrome.mjs";

const PAGE = process.env.PAGE || "http://127.0.0.1:8798/";
const only = process.argv[2];
const chrome = await startChrome();

async function shoot({ hash, w = 1280, h = 860, until = "#view .card", first, then, format, ...rest }) {
  const page = await chrome.open(PAGE + hash, { w, h, ...rest });
  await page.until(until);
  await sleep(500);
  if (first) await page.run(`(async () => { ${first} })()`);
  if (then) await page.run(then);
  await sleep(400);
  const picture = await page.shot(format);
  await page.close();
  return picture;
}

async function picture(name, options) {
  if (only && only !== name) return;
  writeFileSync(fileURLToPath(new URL(`../docs/screenshots/${name}.webp`, import.meta.url)), await shoot(options));
  console.log(name);
}

// The whole page, only as high as what is on it.
const page = { hash: "#range=7d", w: 1080, h: 806 };
const overviews = [
  picture("overview-light", page),
  picture("overview-dark", { ...page, dark: true }),
  picture("overview-zh", { ...page, lang: "zh" }),
];

/* One thing in each, large, and cut off by the lower edge where it goes on. */
await Promise.all(overviews.concat([["en", ""], ["zh", "-zh"]].map(async ([lang, end]) => {
  const wide = { w: 1200, h: 675, scale: 8 / 3, lang };
  const pick = (id) => `document.querySelector('.picks [data-val="${id}"]').click(); await new Promise((ok) => setTimeout(ok, 700));`;
  await picture(`share-models${end}`, { ...wide, hash: "#view=models&range=24h", first: pick("speed"), then: onStage(`
    #stage .picks { position: absolute; left: 35px; top: 26px; width: 635px; zoom: 1.7; }
    #stage .models { left: 35px; top: 82px; width: 635px; zoom: 1.7; }`, `
    take(".picks"); take("[data-key=models]", "models");`) });
  await picture(`share-model${end}`, { ...wide, hash: "#view=model&pick=m:claude-opus-5-6&range=24h", then: onStage(`
    #stage #title { position: absolute; left: 35px; top: 14px; margin: 0; zoom: 1.7; }
    #stage .hero { left: 35px; top: 72px; width: 635px; zoom: 1.7; }`, `
    take("#title"); take(".hero");`) });
  if (!process.env.MAC_PANEL) return;
  const panel = readFileSync(`${process.env.MAC_PANEL}/${lang}.png`).toString("base64");
  // 29%: what the menu bar says of the made-up plans, which is also in the panel
  await picture(`share-mac${end}`, { ...wide, hash: "#view=limits", then: onStage("#stage .panel { top: 54px; height: 720px; }", `panel("data:image/png;base64,${panel}", 1.5, "29%");`) });
})));
await chrome.stop();
