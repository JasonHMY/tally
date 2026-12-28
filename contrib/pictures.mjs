// Takes the pictures of the README and three larger ones to tell people about it, all from made-up data. Needs Chrome.
//   TZ=America/Los_Angeles TALLY_HUB_CONFIG=/dev/null python3 server.py --demo --port 8798    (somewhere where the day is nearly over)
//   node contrib/pictures.mjs [name of one of them]
import { writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { onStage, sleep, startChrome } from "./chrome.mjs";

const PAGE = process.env.PAGE || "http://127.0.0.1:8798/";
const only = process.argv[2];
const chrome = await startChrome();

async function shoot({ hash, w = 1280, h = 860, until = "#view .card", then, format, ...rest }) {
  const page = await chrome.open(PAGE + hash, { w, h, ...rest });
  await page.until(until);
  await sleep(500);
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

const overviews = [
  picture("overview-light", { hash: "#range=7d" }),
  picture("overview-dark", { hash: "#range=7d", dark: true }),
  picture("overview-zh", { hash: "#range=7d", lang: "zh" }),
];

await Promise.all(overviews.concat([["en", ""], ["zh", "-zh"]].map(async ([lang, end]) => {
  const wide = { w: 1200, h: 675, scale: 8 / 3, lang };
  await picture(`share-overview${end}`, { ...wide, hash: "#range=7d", then: onStage(`
    #stage .top-card { left: 56px; top: 52px; width: 760px; zoom: 1.5; }
    #stage .behind { left: 84px; top: 520px; width: 1140px; }`, `
    take("[data-key=models]", "behind"); take(".top-card");`) });
  await picture(`share-models${end}`, { ...wide, hash: "#view=names&range=30d", until: "[data-key=rare]", then: onStage(`
    #stage .used { left: 70px; top: 46px; width: 1000px; opacity: .62; }
    #stage .rare { left: 60px; top: 110px; width: 590px; zoom: 1.75; }`, `
    take("[data-key=names]", "used behind"); take("[data-key=rare]", "rare");`) });
  if (only && only !== `share-mac${end}`) return;
  const panel = await shoot({ hash: "#range=today", w: 440, h: 640, scale: 4, lang, panel: true, format: "png" });
  await picture(`share-mac${end}`, { ...wide, hash: "#range=today", then: onStage("", `panel("data:image/png;base64,${panel.toString("base64")}", 1.4);`) });
})));
await chrome.stop();
