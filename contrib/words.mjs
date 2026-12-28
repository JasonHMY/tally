// The words of the page for the apps: app/words/*.lproj/Page.strings, made from web/js/lang.   node contrib/words.mjs [--check]
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { LANGS } from "../web/js/i18n.js";

for (const id of Object.keys(LANGS)) {
  const { default: words } = await import(`../web/js/lang/${id}.js`);
  const folder = new URL(`../app/words/${id === "zh" ? "zh-Hans" : id}.lproj/`, import.meta.url);
  const text = Object.entries(words).map(([key, word]) => `${JSON.stringify(key)} = ${JSON.stringify(word)};\n`).join("");
  if (process.argv[2] === "--check") {
    if (readFileSync(new URL("Page.strings", folder), "utf8") !== text) throw new Error(`${id} is not up to date: node contrib/words.mjs`);
    continue;
  }
  mkdirSync(folder, { recursive: true });
  writeFileSync(new URL("Page.strings", folder), text);
}
