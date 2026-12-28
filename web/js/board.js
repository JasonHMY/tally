/* Tally: figures over a chart, and a table of the models under them. The overview and the cache page are both this. */

import { inPanel } from "./app.js";
import { fold } from "./buckets.js";
import { esc, fmtBucket } from "./format.js";
import { FIGURES, figureName, figureText, order, overTime, sumOf, waitsInSpeed } from "./figures.js";
import { t } from "./i18n.js";
import { card, isSilent, machineName, money, num, row, syncText } from "./parts.js";
import { prefs } from "./prefs.js";

/* A company keeps its colour everywhere. Those without one share a grey. */
const COLOURED = ["anthropic", "openai", "google", "xai"];
export const colour = (id) => `var(--company-${COLOURED.includes(id) ? id : "other"})`;
const companyName = (m) => (m.provider === "other" ? t("company.other") : m.providers[0] || m.provider);
const SMALL = 0.01;

function companies(d) {
  const found = new Map();
  for (const m of d.by_model) {
    if (!found.has(m.provider)) found.set(m.provider, { id: m.provider, name: companyName(m), models: [] });
    found.get(m.provider).models.push(m);
  }
  return [...found.values()];
}

/** What the chart draws: a series for each company with a colour, and one for all the others. */
function seriesOf(models) {
  return [...COLOURED, "other"].map((id) => {
    const own = models.filter((m) => (COLOURED.includes(m.provider) ? m.provider : "other") === id);
    const names = [...new Set(own.map(companyName))];
    return { colour: colour(id), name: names.length > 1 ? t("company.other") : names[0], ids: own.map((m) => m.id) };
  }).filter((x) => x.ids.length);
}

/** The model or the company picked, when it is there at all in this stretch of time. */
export function picked(ctx) {
  const [kind, id] = [ctx.s.pick.slice(0, 1), ctx.s.pick.slice(2)];
  if (kind === "m") {
    const m = ctx.d.by_model.find((x) => x.id === id);
    return m && { key: ctx.s.pick, name: m.label, models: [m], model: m };
  }
  const c = kind === "c" && companies(ctx.d).find((x) => x.id === id);
  return c ? { key: ctx.s.pick, name: c.name, models: c.models } : null;
}

function figure(ctx, id, x) {
  if (id === "cost") return [money(ctx, x), ""];
  const n = FIGURES[id].of(x);
  return n === null ? ["", ""] : FIGURES[id].show(n);
}

export const cells = (ctx, ids, x) => ids.map((id) => {
  const [text, unit] = figure(ctx, id, x);
  return num(text, { unit, cls: id === "cost" && x.unpriced && !x.cost ? "warn" : "" });
});

/* ------------------------------------------------------------- figures and chart */

function nice(n) {
  const size = 10 ** Math.floor(Math.log10(n));
  return [1, 1.6, 2, 3, 4, 5, 6, 8, 10].map((x) => x * size).find((x) => x >= n * 0.999);
}

const wide = (text) => [...text].reduce((n, c) => n + (c > "\u2e80" ? 11 : 6.6), 0);
const fix = (n) => Number(n.toFixed(1));

function chart(ctx, id, models, width) {
  const { d, ui } = ctx;
  const { line } = FIGURES[id];
  const { unit, bars } = fold(d);
  const series = seriesOf(models);
  for (const x of series) {
    x.sums = overTime(id, bars, x.ids);
    x.at = x.sums.map(({ n }) => n);
  }
  const height = width < 560 ? 170 : 210;
  const [top, foot] = [12, 22];
  const totals = bars.map((_, i) => series.reduce((n, x) => n + (x.at[i] || 0), 0));
  const most = id === "hit" ? Number(series.some((x) => x.at.some((n) => n !== null))) : line ? Math.max(0, ...series.flatMap((x) => x.at)) : Math.max(...totals);
  if (!most) return "";
  const high = nice(most);
  const ticks = [high / 2, high].map((n) => [n, figureText(id, n).replace(/\.0+(?=\D|$)/, "")]);
  const left = Math.ceil(Math.max(...ticks.map(([, text]) => wide(text)))) + 8;
  const step = (width - left) / bars.length;
  const x = (i) => fix(left + step * (i + 0.5));
  const y = (n) => fix(height - foot - (n / high) * (height - foot - top));
  const at = ui.bar ? bars.findIndex((b) => b.key === ui.bar) : -1;
  const now = at < 0 ? bars.length - 1 : at;

  let marks = "";
  if (line) for (const s of series) {
    let path = "";
    s.at.forEach((n, i) => {
      if (n === null) return;
      const joined = i && s.at[i - 1] !== null;
      path += `${joined ? "L" : "M"}${x(i)},${y(n)}`;
      if (!joined && (s.at[i + 1] ?? null) === null) marks += `<circle cx="${x(i)}" cy="${y(n)}" r="2.5" style="fill:${s.colour}"/>`;
    });
    marks += `<path class="line" d="${path}" style="stroke:${s.colour}"/>`;
  } else for (const [i] of bars.entries()) {
    const w = fix(Math.max(2, Math.min(24, step - Math.min(3, step / 4))));
    const l = fix(x(i) - w / 2);
    const stack = series.filter((s) => s.at[i] > 0);
    let base = 0;
    stack.forEach((s, j) => {
      const [low, up] = [y(base) - (j ? 1.5 : 0), y((base += s.at[i]))];
      const h = Math.max(0.8, low - up);
      const r = j === stack.length - 1 ? Math.min(4, h, w / 2) : 0;
      marks += `<path class="bar${at >= 0 && at !== i ? " dim" : ""}" d="M${l},${fix(low)}V${fix(low - h + r)}q0,${-r} ${r},${-r}h${fix(w - 2 * r)}q${r},0 ${r},${r}V${fix(low)}z" style="fill:${s.colour}"/>`;
    });
  }
  const names = [];
  let free = 0; // where the next name may start
  const every = Math.ceil(bars.length / Math.max(2, Math.floor((width - left) / 76)));
  for (let i = 0; i < bars.length; i += every) {
    const text = fmtBucket(bars[i], unit);
    const half = wide(text) / 2;
    const middle = Math.min(Math.max(x(i), half), width - half);
    if (middle - half < free) continue;
    free = middle + half + 8;
    names.push(`<text x="${fix(middle)}" y="${height - 5}" text-anchor="middle">${esc(text)}</text>`);
  }
  const text = ({ sum, n }) => (id === "cost" ? money(ctx, sum) : n === null ? "–" : figureText(id, n));
  const used = series.map((s) => ({ ...s, ...s.sums[now] })).filter((s) => s.sum.tokens);
  const total = line || used.length < 2 ? "" : text({ sum: sumOf(used.map((s) => s.sum)), n: totals[now] });
  const when = fmtBucket(bars[now], unit, true);
  const spoken = [...used.map((s) => `${s.name} ${text(s)}`), total && `${t("total")} ${total}`].filter(Boolean).join(", ") || t("chart.none");
  const side = x(now) > width / 2 ? `right:${fix(width - x(now) + 12)}px` : `left:${fix(x(now) + 12)}px`;
  return `<div class="plot" data-trend data-left="${left}" tabindex="0" role="slider" aria-label="${esc(figureName(id))}" aria-valuemin="0" aria-valuemax="${bars.length - 1}" aria-valuenow="${now}" aria-valuetext="${esc(`${when} ${spoken}`)}">
    <svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" aria-hidden="true">
      ${ticks.map(([n, text]) => `<line x1="${left}" x2="${width}" y1="${y(n)}" y2="${y(n)}"/><text x="0" y="${y(n) + 4}">${esc(text)}</text>`).join("")}
      <line x1="${left}" x2="${width}" y1="${height - foot}" y2="${height - foot}"/>
      ${names.join("")}${marks}${at >= 0 && line ? `<line class="cursor" x1="${x(at)}" x2="${x(at)}" y1="${top}" y2="${height - foot}"/>` : ""}
    </svg>
    ${at >= 0 ? `<div class="tip" style="${side}"><p>${esc(when)}</p>${used.map((s) => `<p><i class="dot" style="--c:${s.colour}"></i>${esc(s.name)}<b>${esc(text(s))}</b></p>`).join("") || `<p>${esc(t("chart.none"))}</p>`}${total && `<p>${esc(t("total"))}<b>${esc(total)}</b></p>`}</div>` : ""}
  </div>`;
}

const cross = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg>';

function head(ctx, ids, by, pick, withChart, withKey) {
  const models = pick ? pick.models : ctx.d.by_model;
  const sum = pick ? sumOf(models) : ctx.d.totals;
  const across = Math.min(ids.length, Math.max(4, Math.floor(ctx.width / 150)));
  const at = ids.indexOf(by);
  const choice = withChart && ids.length > 1;
  const lack = pick && ids.some((id) => id === "speed" || id === "first") && !sum.times[3] && sum.tokens
    ? `<p class="note">${esc(t(waitsInSpeed(sum) ? "times.whole" : "times.none"))}</p>` : "";
  const key = withKey ? `<p class="key">${seriesOf(models).map((x) => `<span><i class="dot" style="--c:${x.colour}"></i>${esc(x.name)}</span>`).join("")}</p>` : "";
  return `<section class="card top-card" data-key="figures">
    ${pick ? `<div class="only" data-key="only"><h2>${esc(pick.name)}</h2>${pick.model ? `<button type="button" class="link" data-act="model" data-val="${esc(pick.model.id)}">${esc(t("act.details"))}</button>` : ""}<button type="button" class="gear" data-act="pick" data-val="" aria-label="${esc(t("filter.clear", { name: pick.name }))}">${cross}</button></div>` : ""}
    <div class="figures" data-key="row"${choice ? ` role="radiogroup" aria-label="${esc(t("figures"))}"` : ""} style="--n:${across};--rows:${Math.ceil(ids.length / across)};--x:${at % across};--y:${Math.floor(at / across)}">${choice ? '<i class="mark"></i>' : ""}${ids.map((id) => {
      const [text, unit] = figure(ctx, id, sum);
      const short = id === "speed" && unit ? `<i>${esc(t("unit.tokens"))}</i>` : "";
      const inner = `<span>${esc(figureName(id))}</span><b${text.length > 7 ? ' class="long"' : ""}>${esc(text || "–")}${unit ? `<small>${short}${esc(unit)}</small>` : ""}</b>`;
      return choice ? `<button type="button" role="radio" aria-checked="${id === by}" tabindex="${id === by ? 0 : -1}" data-act="by" data-val="${id}">${inner}</button>` : `<div>${inner}</div>`;
    }).join("")}</div>
    ${withChart ? chart(ctx, by, models, ctx.width - (ctx.width < 560 ? 24 : 32)) + key : ""}${lack}
  </section>`;
}

/* ------------------------------------------------------------- tables */

/** Columns beside the names while there is room, under them when there is not. */
export function layout(ctx, n) {
  const room = ctx.width - (inPanel ? 24 : ctx.width < 560 ? 32 : 40);
  const tall = room < (inPanel ? 128 + n * 62 : 150 + n * 86);
  return { cls: tall ? "tall" : "", style: `--n:${tall ? Math.min(n, Math.max(4, Math.floor(room / 86))) : n}` };
}

function modelTable(ctx, ids, view) {
  const { d, ui } = ctx;
  const by = ids.includes(prefs.sort[view]) ? prefs.sort[view] : ids[0];
  const best = order(by, prefs.flipped[view]);
  const pick = picked(ctx)?.key;
  const line = (m, dot) => row({ act: "pick", val: "m:" + m.id, title: m.label, dot: dot && colour(m.provider), pressed: pick === "m:" + m.id, cells: cells(ctx, ids, m), cls: dot ? "" : "under-company" });
  const list = (key, models, dot) => {
    const rows = models.map((m) => ({ m, sum: m })).sort(best).map((x) => x.m);
    const small = rows.filter((m) => m.cost < SMALL * d.totals.cost && m.tokens < SMALL * d.totals.tokens && pick !== "m:" + m.id && m.priced);
    const some = rows.length > 3 && small.length > 1;
    const open = ui.open.has(key);
    const more = some ? `<li data-key="more:${esc(key)}"><button type="button" class="row fewer ${dot ? "" : "under-company"}" data-act="fold" data-val="${esc(key)}" aria-expanded="${open}">${esc(open ? t("less") : t("models.more", { n: small.length }))}</button></li>` : "";
    return (some && !open ? rows.filter((m) => !small.includes(m)) : rows).map((m) => line(m, dot)).join("") + more;
  };
  const body = prefs.grouped
    ? companies(d).map((c) => ({ ...c, sum: sumOf(c.models) })).sort(best).map((c) => `<ul class="rows" data-key="c:${esc(c.id)}">${c.models.length === 1 ? line(c.models[0], true)
      : row({ act: "pick", val: "c:" + c.id, title: c.name, dot: colour(c.id), pressed: pick === "c:" + c.id, cells: cells(ctx, ids, c.sum), cls: "company" }) + list(c.id, c.models, false)}</ul>`).join("")
    : `<ul class="rows" data-key="all">${list("all", d.by_model, true)}</ul>`;
  const missing = ids.includes("cost") ? d.by_model.filter((m) => !m.priced) : [];
  const note = missing.length ? `<p class="note">${esc(t("price.missing"))} ${missing.map((m) => `<button type="button" class="link" data-act="model" data-val="${esc(m.id)}">${esc(m.label)}</button>`).join(" ")}</p>` : "";
  return card({
    id: "models", title: t("by.model"), ...layout(ctx, ids.length), body, after: note,
    heads: ids.map((id) => ({ word: inPanel && view === "cache" ? t("head." + id) : figureName(id), act: "sort", val: id, sort: id === by && (prefs.flipped[view] === !FIGURES[id].least ? "up" : "down") })),
  });
}

function machineTable(ctx, ids) {
  return card({
    id: "machines", title: t("machine"), heads: ids.map(figureName), ...layout(ctx, ids.length),
    rows: ctx.d.by_device.filter((x) => x.tokens || isSilent(x)).map((x) => row({
      ...(x.id && x.state !== "account" ? { act: "device", pressed: ctx.s.device === x.id } : {}), val: x.id, title: machineName(x),
      sub: x.state === "account" ? esc(t("account.note")) : isSilent(x) ? esc(syncText(x)) : "", warn: isSilent(x), cells: cells(ctx, ids, x),
    })),
  });
}

function toolTable(ctx, ids) {
  return card({
    id: "tools", title: t("tool"), heads: ids.map(figureName), ...layout(ctx, ids.length),
    rows: ctx.d.by_agent.map((x) => row({ act: "agent", val: x.id, key: x.id + x.source, title: x.label, pressed: ctx.s.agent === x.id, cells: cells(ctx, ids, x) })),
  });
}

const TABLES = { models: modelTable, machines: machineTable, tools: toolTable };

/** view: whose choice of figure and order this is. ids: figures, in order. parts: what stands on the page, in order. */
export function board(ctx, view, ids, parts) {
  const pick = picked(ctx);
  const by = ids.includes(prefs.by[view]) ? prefs.by[view] : ids[0];
  const key = parts.includes("chart") && !(parts.includes("models") && prefs.grouped);
  return head(ctx, ids, by, pick, parts.includes("chart"), key) + parts.filter((x) => TABLES[x]).map((x) => TABLES[x](ctx, ids, view)).join("");
}
