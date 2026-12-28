/* Tally: the pieces the views share. */

import { UNNAMED } from "./api.js";
import { esc, fmtCost, fmtInt, fmtPct, fmtSince, tokenParts } from "./format.js";
import { getLang, listed, t } from "./i18n.js";
import { isUsed } from "./figures.js";
import { COLOURED } from "./prefs.js";

/* A company keeps its colour everywhere. */
export const colour = (id) => `var(--company-${COLOURED.includes(id) ? id : "other"})`;

/** Its own name is in Chinese or in English. */
export function machineName(row) {
  if (row.state === "account") return t("machine.account");
  if (!row.id) return t("machine.this");
  return (!getLang().startsWith("zh") && row.label_en) || row.label;
}
export const machinesOf = (data) => (data?.by_device || []).filter((row) => row.state !== "account");

/** Names of machine ids, for a session or a call. Nothing in single-machine mode or once one machine is picked. */
export function machineNames(ctx, ids) {
  if (ctx.s.device) return "";
  const rows = ctx.d?.by_device || [];
  return listed(ids.map((id) => rows.find((row) => row.id === id)).filter((row) => row && row.state !== "account").map(machineName));
}

export function syncText(row) {
  if (row.state === "never") return t("sync.never");
  const ago = fmtSince(row.last_sync);
  if (row.state === "stale") return t("sync.stale", { ago });
  return ago ? t("sync.ago", { ago }) : t("sync.now");
}

export const isSilent = (row) => row.state === "stale" || row.state === "never";

/** The server counts what has no price as 0 and says in `unpriced` how many tokens that were. */
export function money(x) {
  if (!isUsed(x)) return "";
  if (!x.cost) return t(x.priced === false || x.unpriced > 0 ? "cost.none" : "cost.free");
  return fmtCost(x.cost) + (x.unpriced > 0 ? "+" : "");
}

/** Some calls of a model can come with their cost while the others wait for a price. */
export const lacksPrice = (m) => !m.priced || m.unpriced > 0;
/** And somebody can set one. */
export const wantsPrice = (m) => m.id !== UNNAMED && lacksPrice(m);

export const usage = (n, more) => {
  const [text, unit] = tokenParts(n);
  return num(text, { name: t("fig.tokens"), unit, ...more });
};

export const share = (part, whole) => (whole ? fmtPct(part / whole) : "");

/** One number of a row. name: its column, for those who only hear the row. */
export const num = (text, { name = "", unit = "", under = "", cls = "" } = {}) =>
  `<span class="num ${cls}${text ? "" : " none"}">${name && `<span class="sr">${esc(name)} </span>`}<b>${text ? esc(text) + (unit ? `<small>${esc(unit)}</small>` : "") : "–"}</b>${under ? `<em>${esc(under)}</em>` : ""}</span>`;

/** A row of a table. cells: what num() gives, in the columns of the table's head. open: whether what is in it is shown. */
export function row({ key, act, val, title, mark = "", sub = "", warn, dot, cells, pressed, open, cls = "" }) {
  const tag = act ? "button" : "div";
  const attrs = act ? ` type="button" data-act="${act}" data-val="${esc(val)}"${pressed === undefined ? "" : ` aria-pressed="${pressed}"`}${open === undefined ? "" : ` aria-expanded="${open}"`}` : "";
  return `<li data-key="${esc(key ?? val)}"><${tag} class="row ${cls}"${attrs}>
    <span class="name">${dot ? `<i class="dot" style="--c:${dot}"></i>` : ""}<span><b>${esc(title)}${mark ? ` <small class="tag">${esc(mark)}</small>` : ""}</b>${sub ? `<em${warn ? ' class="warn"' : ""}>${sub}</em>` : ""}</span></span>${cells.join("")}
  </${tag}></li>`;
}

/** Facts of a row, side by side with room between them. The machine is only named where there is width for it. */
export const facts = (items, machine = "") => items.filter(Boolean).map((x) => `<span>${esc(x)}</span>`).join("") + (machine ? `<span class="wide">${esc(machine)}</span>` : "");

/** heads: words, or { word, act, val, sort } for a column that sorts the table. body: rows, or whole lists of them. */
export function card({ id, title, heads = [], cls = "", rows, body, after = "", style = "" }) {
  const head = (h) => (h.act
    ? `<button type="button" data-act="${h.act}" data-val="${esc(h.val)}"${h.sort ? ` class="sorted ${h.sort}" aria-label="${esc(`${h.word}, ${t("sorted." + h.sort)}`)}"` : ""}>${esc(h.word)}</button>`
    : `<span class="${h.cls || ""}">${esc(h.word ?? h)}</span>`);
  return `<section class="card ${cls}" data-key="${id}"${style ? ` style="${style}"` : ""}${typeof title === "string" ? ` aria-label="${esc(title)}"` : ""}>
    <header class="head">${typeof title === "string" ? `<h2>${esc(title)}</h2>` : title.html}${heads.map(head).join("")}</header>
    ${body ?? `<ul class="rows">${rows.join("")}</ul>`}${after}
  </section>`;
}

/** Only rows, without a head: what they are is clear to the eye. */
export const plain = ({ id, title, rows }) => `<section class="card plain" data-key="${id}" aria-label="${esc(title)}"><ul class="rows">${rows.join("")}</ul></section>`;

/** The first n rows, and a button for the next lot. */
export function paged(ctx, id, rows, first, step = first) {
  const asked = ctx.ui.shown[id] || first;
  // A button for one or two more rows is longer than the rows.
  const shown = rows.length - asked <= 2 ? rows.length : asked;
  const left = rows.length - shown;
  return {
    rows: rows.slice(0, shown),
    after: left > 0 ? moreButton(id, shown + step, Math.min(step, left), left) : "",
  };
}

export const moreButton = (id, next, n, left) =>
  `<button type="button" class="more" data-act="more" data-val="${id}:${next}">${esc(t(left > n ? "more" : "more.last", { n, left: fmtInt(left) }))}</button>`;

export function empty(ctx, searching = false) {
  const { s } = ctx;
  const filtered = s.device || s.agent || s.model || s.project || s.session;
  const text = searching ? "empty.search" : filtered ? "empty.filtered" : "empty";
  const action = searching ? "" : filtered
    ? `<button type="button" class="btn" data-act="clear">${esc(t("filter.clearAll"))}</button>`
    : s.range === "all" || s.range === "30d" ? "" : `<button type="button" class="btn" data-act="range" data-val="30d">${esc(t("empty.30d"))}</button>`;
  return `<section class="card empty" data-key="empty"><p>${esc(t(text))}</p>${action}</section>`;
}
