/* Tally: which tools can be read, which only in part, and which not at all, said openly. The list comes from the server. */

import { esc } from "../format.js";
import { getLang, t } from "../i18n.js";

/** What is missing. A sentence that nobody has put into words for the page is only there in English. */
const missing = (x) => (x.why ? t("partly." + x.why) : getLang() === "en" ? x.partly : "");

/** Names under what is true of all of them, which is said once. */
const block = (caption, tools) => (!tools.length ? "" : `${caption ? `<p>${esc(caption)}</p>` : ""}<ul>${tools.map((x) => `<li>${esc(x.name)}${x.partly ? `<em>${esc(missing(x))}</em>` : ""}</li>`).join("")}</ul>`);

const group = (id, blocks, least) => (blocks ? `<section class="card known" data-key="${id}" style="--least:${least}px"><h2>${esc(t("readable." + id))}</h2>${blocks}</section>` : "");

export function renderReadable({ tools, skeleton }) {
  if (!tools) return skeleton;
  const both = (rows) => block("", rows.filter((x) => x.checked)) + block(t("readable.unchecked"), rows.filter((x) => !x.checked));
  const reasons = [...new Set(tools.unread.map((x) => x.why))];
  return group("all", both(tools.read.filter((x) => !x.partly)), 140)
    + group("part", both(tools.read.filter((x) => x.partly)), 250)
    + group("none", reasons.map((why) => block(t("unread." + why), tools.unread.filter((x) => x.why === why))).join(""), 140);
}
