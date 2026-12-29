/* Tally: the pieces the views share. */

import { UNNAMED } from "./api.js";
import { inPanel } from "./app.js";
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

export const link = (act, val, text) => `<button type="button" class="link" data-act="${act}" data-val="${esc(val)}">${esc(text)}</button>`;

/** What the "+" behind an amount says. pick: whose models can be looked at, "" for all of them. */
export const plusNote = (x, pick) => (x.cost && x.unpriced > 0 ? `<p class="note">${esc(t("unpriced.note"))}${pick === undefined ? "" : " " + link("unpriced", pick, t("unpriced.which"))}</p>` : "");

export const usage = (n, more) => {
  const [text, unit] = tokenParts(n);
  return num(text, { name: t("fig.tokens"), unit, ...more });
};

export const share = (part, whole) => (whole ? fmtPct(part / whole) : "");

/** One number of a row. name: its column, for those who only hear the row. */
/** For those who only hear a number: that a speed has the waiting in it is seen by its grey. */
export const heardWaits = (cls) => (/\bwaits\b/.test(cls) ? `<span class="sr">, ${esc(t("times.whole"))}</span>` : "");
/** And under the rows that have such numbers in them. by: the figure they are in the order of. Only in that of the speed do these come after the others. */
export const waitsNote = (html, by = "", cls = "") => (/class="num waits\b/.test(html) ? `<p class="note ${cls}">${esc(t(by === "speed" ? "speed.waits" : "speed.grey"))}</p>` : "");

export const num = (text, { name = "", unit = "", under = "", cls = "" } = {}) =>
  `<span class="num ${cls}${text ? "" : " none"}">${name && `<span class="sr">${esc(name)} </span>`}<b>${text ? esc(text) + (unit ? `<small>${esc(unit)}</small>` : "") : "–"}</b>${text ? heardWaits(cls) : ""}${under ? `<em>${esc(under)}</em>` : ""}</span>`;

/** One of a few, beside each other, and what is picked slides from one to the next. options: [value, word]. across: how many stand in a line. */
export function segments({ key = "segments", act, label, options, on, across = options.length, cls = "" }) {
  const at = Math.max(0, options.findIndex(([val]) => val === on));
  return `<div class="switch ${cls}" data-key="${key}" role="radiogroup" aria-label="${esc(label)}" style="--n:${across};--rows:${Math.ceil(options.length / across)};--x:${at % across};--y:${Math.floor(at / across)}"><i class="thumb"></i>${options.map(([val, word], i) =>
    `<button type="button" role="radio" aria-checked="${i === at}" tabindex="${i === at ? 0 : -1}" data-act="${act}" data-val="${esc(val)}">${esc(word)}</button>`).join("")}</div>`;
}

/** What is measured, as a bar: how much of the longest one, or of all there is. Nothing where nobody knows. */
const meter = (part, c = "var(--color-text-2)") => `<i class="meter${part === null ? " none" : ""}" aria-hidden="true" style="--c:${c};--left:${part === null ? 0 : Number((part * 100).toFixed(2))}%"><i></i></i>`;

/** A row that is compared with the others: its name, one number with the unit in a column of its own, and a bar. part: how long, from 0 to 1. sub: what else is to be said, under them. */
export function rank({ key, act, val, title, mark = "", sub = "", warn, colour: c, value: { text, unit = "", cls = "" }, name = "", part = null, pressed }) {
  const tag = act ? "button" : "div";
  return `<li data-key="${esc(key ?? val)}"><${tag} class="row rank"${act ? ` type="button" data-act="${act}" data-val="${esc(val)}"${pressed === undefined ? "" : ` aria-pressed="${pressed}"`}` : ""}>
    <span class="name"><span><b>${esc(title)}${mark ? ` <small class="tag">${esc(mark)}</small>` : ""}</b></span></span>${num(text, { name, unit, cls })}${meter(part, c)}${sub ? `<em class="sub${warn ? " warn" : ""}">${sub}</em>` : ""}
  </${tag}></li>`;
}

/** What the next rows have in common, with their sum where it says more than they do. */
export function group({ key, act, val, title, dot, value, name = "" }) {
  const tag = act ? "button" : "div";
  return `<li class="group" data-key="${esc(key)}"><${tag} class="row"${act ? ` type="button" data-act="${act}" data-val="${esc(val)}"` : ""}><span class="name">${dot ? `<i class="dot" style="--c:${dot}"></i>` : ""}<span><b>${esc(title)}</b></span></span>${value ? num(value.text, { name, ...value }) : ""}</${tag}></li>`;
}

/** Rows whose names, numbers and units stand under each other. head: what is over them. inline: the bars beside the names also on a phone. */
export const ranks = ({ id, title, rows, head = "", after = "", inline = false }) => `<section class="card ranks${inline ? " inline" : ""}" data-key="${id}" aria-label="${esc(title)}">${head}<ul class="rows">${rows.join("")}</ul>${after}</section>`;

/** What is known of one thing: names and values. Nothing where there is nothing to say. */
export const known = (...pairs) => pairs.filter(([, value]) => value).map(([word, value]) => `<div><dt>${esc(t(word))}</dt><dd>${esc(value)}</dd></div>`).join("");

/** Rows that lead to other pages. */
export const doors = (id, title, rows) => plain({ id, title, rows: rows.map(([act, val, word]) => row({ act, val, key: act, title: t(word), cells: [], cls: "leads" })) });

/** What is read first, and beside it, where there is room for two columns, what belongs to it. */
export const columns = (ctx, main, side) => `<div class="columns${isWide(ctx) ? " both" : ""}" data-key="columns"><div data-key="main">${main}</div><div data-key="side">${side}</div></div>`;
export const isWide = (ctx) => ctx.width >= 840;
const SIDE = 380; // px, as in app.css
/** How wide a chart is in one of them. */
export const roomIn = (ctx, part) => (!isWide(ctx) ? ctx.width : part === "side" ? SIDE : ctx.width - SIDE - 16) - (inPanel ? 24 : ctx.width < 688 ? 32 : 40);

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
export const plain = ({ id, title, rows, note = () => "" }) => `<section class="card plain" data-key="${id}" aria-label="${esc(title)}"><ul class="rows">${rows.join("")}</ul>${note(rows.join(""))}</section>`;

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
