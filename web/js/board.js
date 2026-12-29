/* Tally: what the pages are made of. On the overview figures over a chart, and tables. On the others one figure at a time, by which the models, machines and tools are compared. */

import { inPanel } from "./app.js";
import { fold } from "./buckets.js";
import { esc, fmtBucket, fmtRound } from "./format.js";
import { shows } from "./flow.js";
import { limitsCard } from "./limits.js";
import { FIGURES, figureName, figureText, fitting, isUsed, order, overTime, partOf, shortName, sumOf, waitsInSpeed } from "./figures.js";
import { t } from "./i18n.js";
import { card, colour, group, heardWaits, isSilent, link, machineName, money, num, paged, plusNote, rank, ranks, roomIn, row, segments, syncText, waitsNote, wantsPrice } from "./parts.js";
import { COLOURED, prefs } from "./prefs.js";

/* Where a colour stands in a bar, from the bottom. */
const SLOTS = [...COLOURED, "other"];
const companyName = (m) => (m.provider === "other" ? t("company.other") : m.providers[0] || m.provider);
const SMALL = 0.01;

export function companies(d) {
  const found = new Map();
  for (const m of d.by_model) {
    if (!found.has(m.provider)) found.set(m.provider, { id: m.provider, name: companyName(m), models: [] });
    found.get(m.provider).models.push(m);
  }
  return [...found.values()];
}

/** What the chart draws: a series for each company with a colour, and one for all the others. */
function seriesOf(models) {
  return SLOTS.map((id) => {
    const own = models.filter((m) => (COLOURED.includes(m.provider) ? m.provider : "other") === id);
    const names = [...new Set(own.map(companyName))];
    return { slot: id, colour: colour(id), name: names.length > 1 ? t("company.other") : names[0], ids: own.map((m) => m.id) };
  }).filter((x) => x.ids.length);
}

/** The model ("m:") or the company ("c:") of a page, when it is there at all in this stretch of time. */
export function picked(d, pick) {
  const [kind, id] = [pick.slice(0, 1), pick.slice(2)];
  const m = kind === "m" && d.by_model.find((x) => x.id === id);
  if (m) return { name: m.label, models: [m], model: m };
  const c = kind === "c" && companies(d).find((x) => x.id === id);
  return c ? { name: c.name, models: c.models } : null;
}

function figure(id, x) {
  if (id === "cost") return [money(x), ""];
  const n = FIGURES[id].of(x);
  return n === null ? ["", ""] : FIGURES[id].show(n);
}

/** One figure of one thing, and how it is to be seen. */
export function valueOf(id, x) {
  const [text, unit] = figure(id, x);
  const lacks = id === "cost" && x.unpriced && !x.cost;
  return { text, unit, cls: lacks ? (x.unpriced > (x.nameless || 0) ? "warn" : "quiet") : id === "speed" && waitsInSpeed(x) ? "waits" : "" };
}
export const cells = (ids, x) => ids.map((id) => {
  const { text, ...more } = valueOf(id, x);
  return num(text, { name: figureName(id), ...more });
});

/** More than four in a row of a small phone run into each other. */
const least = (ctx, n) => (n > 4 && ctx.width < 400 ? 3 : 4);

/* ------------------------------------------------------------- figures and chart */

function nice(n) {
  const size = 10 ** Math.floor(Math.log10(n));
  return [1, 1.6, 2, 3, 4, 5, 6, 8, 10].map((x) => x * size).find((x) => x >= n * 0.999);
}

const wide = (text) => [...text].reduce((n, c) => n + (c > "\u2e80" ? 12 : 6.6), 0);
const fix = (n) => Number(n.toFixed(1));

/** quiet: only the bars and a few dates. */
function chart(ctx, id, models, width, quiet) {
  const { d, ui } = ctx;
  const { line } = FIGURES[id];
  const { unit, bars } = fold(d);
  const series = seriesOf(models);
  for (const x of series) {
    x.sums = overTime(id, bars, x.ids);
    x.at = x.sums.map(({ n }) => n);
  }
  const height = width < 560 ? 170 : 210;
  const [top, foot] = [quiet ? 4 : 12, 22];
  const totals = bars.map((_, i) => series.reduce((n, x) => n + (x.at[i] || 0), 0));
  const most = id === "hit" ? Number(series.some((x) => x.at.some((n) => n !== null))) : line ? Math.max(0, ...series.flatMap((x) => x.at)) : Math.max(...totals);
  if (!most) return { html: "" };
  const high = quiet ? most : nice(most);
  const ticks = quiet ? [] : [high / 2, high].map((n) => [n, fmtRound(figureText(id, n))]);
  const left = quiet ? 0 : Math.ceil(Math.max(...ticks.map(([, text]) => wide(text)))) + 8;
  const step = (width - left) / bars.length;
  const x = (i) => fix(left + step * (i + 0.5));
  const y = (n) => fix(height - foot - (n / high) * (height - foot - top));
  const at = ui.bar ? bars.findIndex((b) => b.key === ui.bar) : -1;
  const now = at < 0 ? bars.length - 1 : at;

  /* [middle, width, lower edge, upper edge] for each colour of each bar, also where it has none, so that every one of
     them can move from what was there before. */
  const w = fix(Math.max(2, Math.min(24, step - Math.min(3, step / 4)), quiet ? Math.min(40, step * 0.4) : 0));
  const own = SLOTS.map((slot) => series.find((s) => s.slot === slot)?.at);
  const marks = [];
  const ends = []; // the colour on top of each bar
  for (const i of bars.keys()) {
    let base = 0;
    own.forEach((ns, slot) => {
      const n = ns?.[i] ?? null;
      if (line) {
        const level = n === null ? marks.at(-SLOTS.length)?.[2] ?? height - foot : y(n);
        return marks.push([x(i), 0, level, level]);
      }
      const low = y(base) - (base && n ? 1.5 : 0);
      base += n;
      if (n) ends[i] = slot;
      marks.push([x(i), w, low, n ? Math.min(low - 0.8, y(base)) : low]);
    });
  }
  const bar = (all, k) => {
    const [middle, wide, low, up] = all[k];
    const h = low - up;
    const r = k % SLOTS.length === ends[Math.floor(k / SLOTS.length)] ? Math.min(4, h, wide / 2) : 0;
    return h < 0.1 ? "" : `M${fix(middle - wide / 2)},${fix(low)}V${fix(up + r)}q0,${fix(-r)} ${fix(r)},${fix(-r)}h${fix(wide - 2 * r)}q${fix(r)},0 ${fix(r)},${fix(r)}V${fix(low)}z`;
  };
  const curve = (all, slot) => (own[slot] || []).map((n, i, ns) => (n === null ? "" : `${i && ns[i - 1] !== null ? "L" : "M"}${all[i * SLOTS.length + slot].filter((_, j) => j % 2 === 0).map(fix)}`)).join("");
  const plot = { kind: line ? "line" : "bar", left, width, foot: height - foot, slots: SLOTS.length, marks, path: line ? curve : bar };
  const alone = (ns, i) => ns[i] !== null && (ns[i - 1] ?? null) === null && (ns[i + 1] ?? null) === null;
  const dot = (i, k, n, r) => `<circle data-mark="${i * SLOTS.length + k}" cx="${x(i)}" cy="${y(n)}" r="${r}" style="fill:${colour(SLOTS[k])}"/>`;
  const drawn = line
    ? SLOTS.map((slot, k) => `<path class="line" d="${curve(marks, k)}" style="stroke:${colour(slot)}"/>`).join("") + own.map((ns, k) => (ns || []).map((n, i) => (alone(ns, i) ? dot(i, k, n, 2.5) : "")).join("")).join("")
    : marks.map((_, k) => `<path class="bar${at >= 0 && at !== Math.floor(k / SLOTS.length) ? " dim" : ""}" d="${bar(marks, k)}" style="fill:${colour(SLOTS[k % SLOTS.length])}"/>`).join("");
  const names = [];
  let free = 0; // where the next name may start
  const every = Math.ceil(bars.length / Math.max(2, Math.floor((width - left) / 76)));
  const last = bars.length - 1;
  const named = quiet ? [...new Set([0, Math.round(last / 2), last])] : [...bars.keys()].filter((i) => i % every === 0);
  for (const i of named) {
    const text = fmtBucket(bars[i], unit);
    const half = wide(text) / 2;
    const middle = Math.min(Math.max(x(i), half), width - half);
    if (middle - half < free || (quiet && i && i < last && middle + half + 8 > width - wide(fmtBucket(bars[last], unit)))) continue;
    free = middle + half + 8;
    names.push(`<text x="${fix(middle)}" y="${height - 5}" text-anchor="middle">${esc(text)}</text>`);
  }
  const text = ({ sum, n }) => (id === "cost" ? money(sum) : n === null ? "–" : figureText(id, n));
  const used = series.map((s) => ({ ...s, ...s.sums[now] })).filter((s) => isUsed(s.sum));
  const total = line || used.length < 2 ? "" : text({ sum: sumOf(used.map((s) => s.sum)), n: totals[now] });
  const when = fmtBucket(bars[now], unit, true);
  const spoken = [...used.map((s) => `${s.name} ${text(s)}`), total && `${t("total")} ${total}`].filter(Boolean).join(", ") || t("chart.none");
  const side = x(now) > width / 2 ? `right:${fix(width - x(now) + 12)}px` : `left:${fix(x(now) + 12)}px`;
  return { plot, html: `<div class="plot" data-key="plot" data-trend data-left="${left}" tabindex="0" role="slider" aria-label="${esc(figureName(id))}" aria-valuemin="0" aria-valuemax="${bars.length - 1}" aria-valuenow="${now}" aria-valuetext="${esc(`${when} ${spoken}`)}">
    <svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" aria-hidden="true">
      ${ticks.map(([n, text]) => `<line x1="${left}" x2="${width}" y1="${y(n)}" y2="${y(n)}"/><text x="0" y="${y(n) + 4}">${esc(text)}</text>`).join("")}
      ${quiet ? "" : `<line x1="${left}" x2="${width}" y1="${height - foot}" y2="${height - foot}"/>`}
      ${names.join("")}<g class="marks">${drawn}</g>${at >= 0 && line ? `<line class="cursor" x1="${x(at)}" x2="${x(at)}" y1="${top}" y2="${height - foot}"/><g class="at">${own.map((ns, k) => ((ns?.[at] ?? null) === null ? "" : dot(at, k, ns[at], 4))).join("")}</g>` : ""}
    </svg>
    ${at >= 0 ? `<div class="tip" style="${side}"><p>${esc(when)}</p>${used.map((s) => `<p><i class="dot" style="--c:${s.colour}"></i>${esc(s.name)}<b>${esc(text(s))}</b></p>`).join("") || `<p>${esc(t("chart.none"))}</p>`}${total && `<p>${esc(t("total"))}<b>${esc(total)}</b></p>`}</div>` : ""}
  </div>` };
}

/** What stands in the large figure. On its way to another one its unit can come and go: 100 K, 500. */
export const inside = (id, [text, unit]) => esc(text || "–") + (unit ? `<small>${id === "speed" ? `<i>${esc(t("unit.tokens"))}</i>` : ""}${esc(unit)}</small>` : "");

/** What moves from one drawing to the next: the figures as they are written, and the chart under them. */
const moving = (plot, ids, sum) => shows({ plot, figures: ids.map((id) => ({
  id, n: !isUsed(sum) || (id === "cost" && !sum.cost) ? null : FIGURES[id].of(sum),
  html: (n) => inside(id, id === "cost" ? [money({ ...sum, cost: n }), ""] : FIGURES[id].show(n)),
})) });
const keyOf = (models) => `<p class="key">${seriesOf(models).map((x) => `<span><i class="dot" style="--c:${x.colour}"></i>${esc(x.name)}</span>`).join("")}</p>`;

/** The figures of the overview, and the chart of the one that is picked. */
function head(ctx, ids, by, withChart, withKey, follows) {
  const sum = ctx.d.totals;
  const across = Math.min(ids.length, Math.max(least(ctx, ids.length), Math.floor(ctx.width / 150)));
  const at = ids.indexOf(by);
  const choice = (withChart || follows) && ids.length > 1;
  const { html, plot } = withChart ? chart(ctx, by, ctx.d.by_model, ctx.width - (ctx.width < 560 ? 24 : 32), true) : { html: "" };
  moving(plot, ids, sum);
  const all = ids.map((id) => figure(id, sum));
  const two = ids.length < 3;
  return `<section class="card top-card" data-key="figures">
    <div class="figures${two ? " two" : ""}" data-key="row"${choice ? ` role="radiogroup" aria-label="${esc(t("figures"))}"` : ""} style="--n:${across};--rows:${Math.ceil(ids.length / across)};--x:${at % across};--y:${Math.floor(at / across)}${two ? `;--fit:${fitting(all, ctx.width)}px` : ""}">${choice ? '<i class="mark"></i>' : ""}${ids.map((id, i) => {
      const parts = all[i];
      const inner = `<span>${esc(figureName(id))}</span><b${!two && parts[0].length > 7 ? ' class="long"' : ""}>${inside(id, parts)}</b>${heardWaits(valueOf(id, sum).cls)}`;
      return choice ? `<button type="button" role="radio" aria-checked="${id === by}" tabindex="${id === by ? 0 : -1}" data-act="by" data-val="${id}">${inner}</button>` : `<div>${inner}</div>`;
    }).join("")}</div>
    ${withChart ? html + (withKey ? keyOf(ctx.d.by_model) : "") : ""}${ids.includes("cost") ? plusNote(sum, "") : ""}${ids.includes("speed") && waitsInSpeed(sum) ? `<p class="note">${esc(t("times.whole"))}</p>` : ""}
  </section>`;
}

/* ------------------------------------------------------------- one figure at a time */

/** Whose choice of figure and order a page follows. */
export const choiceOf = (s) => (s.view === "cache" || (s.of === "cache" && ["model", "company"].includes(s.view)) ? "cache" : ["overview", "names"].includes(s.view) ? s.view : "models");

/** Which figure. No more than four in a line of a phone, or their names have no room. */
export const picks = (ctx, ids) => (ids.length < 2 ? "" : segments({
  act: "by", label: t("figures"), on: figureOf(choiceOf(ctx.s), ids), across: ctx.width < 720 && ids.length > 4 ? 4 : ids.length, cls: "picks",
  options: ids.map((id) => [id, shortName(id, choiceOf(ctx.s))]),
}));

/** Over the rows: which of them come first. A tap turns them round. */
function orderHead(view, by) {
  const up = prefs.flipped[view] === !FIGURES[by].least;
  const word = FIGURES[by].pace ? (prefs.flipped[view] ? "sorted.slow" : "sorted.fast") : up ? "sorted.up" : "sorted.down";
  return `<header class="head"><button type="button" class="order${prefs.flipped[view] ? " up" : ""}" data-act="flip">${esc(t(word))}</button></header>`;
}

/** The rows of a page by one figure: name, number, unit and bar, the best first. most: how many of them at first, and step: how many more each time. */
export function compared(ctx, { id, title, by, rows, after = "", most = rows.length, step }) {
  const view = choiceOf(ctx.s);
  const best = order(by, prefs.flipped[view]);
  const all = rows.map((x) => ({ ...x, sum: x.sum || x })).sort(best);
  const part = partOf(by, all.map((x) => x.sum));
  const body = paged(ctx, id, all.map(({ sum, ...x }) => rank({ value: valueOf(by, sum), name: figureName(by), part: part(sum), ...x })), most, step);
  return ranks({ id, title, rows: body.rows, head: rows.length > 1 ? orderHead(view, by) : "", after: body.after + waitsNote(body.rows.join(""), by) + after });
}

/** The models by one figure, under their companies or all in one list, as the settings say. models: only these. */
export function modelRanks(ctx, by, models = ctx.d.by_model) {
  const { d, ui } = ctx;
  const view = choiceOf(ctx.s);
  const best = order(by, prefs.flipped[view]);
  const part = partOf(by, models);
  const line = (m) => rank({ act: "model", val: m.id, title: m.label, colour: colour(m.provider), value: valueOf(by, m), name: figureName(by), part: part(m) });
  const list = (key, all) => {
    const rows = all.map((m) => ({ m, sum: m })).sort(best).map((x) => x.m);
    const small = rows.filter((m) => m.cost < SMALL * d.totals.cost && m.tokens < SMALL * d.totals.tokens && !wantsPrice(m));
    const some = rows.length > 3 && small.length > 1;
    const open = ui.open.has(key);
    return (some && !open ? rows.filter((m) => !small.includes(m)) : rows).map(line).join("")
      + (some ? `<li data-key="more:${esc(key)}"><button type="button" class="row fewer" data-act="fold" data-val="${esc(key)}" aria-expanded="${open}">${esc(open ? t("less") : t("models.more", { n: small.length }))}</button></li>` : "");
  };
  const grouped = prefs.grouped && models === d.by_model;
  const rows = !grouped ? [list("all", models)] : companies(d).map((c) => ({ ...c, sum: sumOf(c.models) })).sort(best).map((c) => group({
    key: "c:" + c.id, title: c.name, dot: colour(c.id), ...(c.models.length > 1 ? { act: "company", val: c.id, value: FIGURES[by].of(c.sum) === null ? null : valueOf(by, c.sum), name: figureName(by) } : {}),
  }) + list(c.id, c.models));
  const missing = by === "cost" ? models.filter(wantsPrice) : [];
  const note = missing.length ? `<p class="note">${esc(t("price.missing"))} ${missing.map((m) => link("model", m.id, m.label)).join(" ")}</p>` : "";
  return ranks({
    id: "models", title: t("by.model"), rows, head: models.length > 1 ? orderHead(view, by) : "",
    after: waitsNote(rows.join(""), by) + (by === "cost" && models === d.by_model ? plusNote(d.totals, "") : "") + note,
  });
}

/** The same figure of all of them together, and how it went. */
export function trend(ctx, by, part) {
  const { by_model: models, totals } = ctx.d;
  const { html, plot } = chart(ctx, by, models, roomIn(ctx, part), false);
  moving(plot, [by], totals);
  return `<section class="card trend" data-key="figures"><header class="head"><h2>${esc(t("part.chart"))}</h2><p class="figures"><span class="sr">${esc(figureName(by))}</span><b>${inside(by, figure(by, totals))}</b>${heardWaits(valueOf(by, totals).cls)}</p></header>${html}${prefs.grouped ? "" : keyOf(models)}</section>`;
}

/** What a page about one model or company is about: a large number, and how it came to be. pick: whose, for what lacks a price. note: what has to be said of the number. */
export function hero(ctx, by, models, pick) {
  const sum = sumOf(models);
  const { html, plot } = chart(ctx, by, models, roomIn(ctx, "main"), false);
  moving(plot, [by], sum);
  const { cls } = valueOf(by, sum);
  const lack = ["speed", "first"].includes(by) && !sum.times[3] ? t(waitsInSpeed(sum) ? "times.whole" : "times.none") : "";
  return `<section class="card hero" data-key="figures"><p class="figures ${cls}"><span class="sr">${esc(figureName(by))}</span><b>${inside(by, figure(by, sum))}</b></p>${lack ? `<p class="note">${esc(lack)}</p>` : ""}${html}${by === "cost" ? plusNote(sum, models.length > 1 ? pick : undefined) : ""}</section>`;
}

/* ------------------------------------------------------------- tables */

/** Columns beside the names while there is room, under them when there is not. */
export function layout(ctx, n) {
  const room = ctx.width - (inPanel ? 24 : ctx.width < 560 ? 32 : 40);
  const tall = room < (inPanel ? 128 + n * 62 : 150 + n * 86);
  return { cls: tall ? "tall" : "", style: `--n:${tall ? Math.min(n, Math.max(least(ctx, n), Math.floor(room / 86))) : n}` };
}

function modelTable(ctx, ids, view) {
  const { d, ui } = ctx;
  const by = ids.includes(prefs.sort[view]) ? prefs.sort[view] : ids[0];
  const best = order(by, prefs.flipped[view]);
  const line = (m, dot) => row({ act: "model", val: m.id, title: m.label, dot: dot && colour(m.provider), cells: cells(ids, m), cls: dot ? "" : "under-company" });
  const list = (key, models, dot) => {
    const rows = models.map((m) => ({ m, sum: m })).sort(best).map((x) => x.m);
    const small = rows.filter((m) => m.cost < SMALL * d.totals.cost && m.tokens < SMALL * d.totals.tokens && !wantsPrice(m));
    const some = rows.length > 3 && small.length > 1;
    const open = ui.open.has(key);
    const more = some ? `<li data-key="more:${esc(key)}"><button type="button" class="row fewer ${dot ? "" : "under-company"}" data-act="fold" data-val="${esc(key)}" aria-expanded="${open}">${esc(open ? t("less") : t("models.more", { n: small.length }))}</button></li>` : "";
    return (some && !open ? rows.filter((m) => !small.includes(m)) : rows).map((m) => line(m, dot)).join("") + more;
  };
  const body = prefs.grouped
    ? companies(d).map((c) => ({ ...c, sum: sumOf(c.models) })).sort(best).map((c) => `<ul class="rows" data-key="c:${esc(c.id)}">${c.models.length === 1 ? line(c.models[0], true)
      : row({ act: "company", val: c.id, title: c.name, dot: colour(c.id), cells: cells(ids, c.sum), cls: "company" }) + list(c.id, c.models, false)}</ul>`).join("")
    : `<ul class="rows" data-key="all">${list("all", d.by_model, true)}</ul>`;
  const missing = ids.includes("cost") ? d.by_model.filter(wantsPrice) : [];
  const note = missing.length ? `<p class="note">${esc(t("price.missing"))} ${missing.map((m) => link("model", m.id, m.label)).join(" ")}</p>` : "";
  return card({
    id: "models", title: t("by.model"), ...layout(ctx, ids.length), body, after: waitsNote(body, by) + note,
    heads: ids.map((id) => ({ word: figureName(id), act: "sort", val: id, sort: id === by && (prefs.flipped[view] === !FIGURES[id].least ? "up" : "down") })),
  });
}

function machineTable(ctx, ids) {
  const machines = ctx.d.by_device.filter((x) => isUsed(x) || isSilent(x));
  const rows = machines.map((x) => row({
    ...(x.id && x.state !== "account" ? { act: "device", pressed: ctx.s.device === x.id } : {}), val: x.id, title: machineName(x),
    sub: x.state === "account" ? esc(t("account.note")) : isSilent(x) ? esc(syncText(x)) : "", warn: isSilent(x), cells: cells(ids, x),
  }));
  return !rows.length ? "" : card({ id: "machines", title: t("part.machines"), heads: ids.map(figureName), ...layout(ctx, ids.length), rows, after: waitsNote(rows.join("")) });
}

function toolTable(ctx, ids) {
  const rows = ctx.d.by_agent.map((x) => row({ act: "agent", val: x.id, key: x.id + x.source, title: x.label, pressed: ctx.s.agent === x.id, cells: cells(ids, x) }));
  return !rows.length ? "" : card({ id: "tools", title: t("part.tools"), heads: ids.map(figureName), ...layout(ctx, ids.length), rows, after: waitsNote(rows.join("")) });
}

const TABLES = { limits: limitsCard, models: modelTable, machines: machineTable, tools: toolTable };

/** The figure that is picked, for the chart and what stands under it. */
export const figureOf = (view, ids) => (ids.includes(prefs.by[view]) ? prefs.by[view] : ids[0]);

/** The overview. ids: figures, in order. parts: what stands on the page, in order. between: under the chart, and in the figure picked there. */
export function board(ctx, ids, parts, between = "") {
  const key = parts.includes("chart") && parts.includes("models") && !prefs.grouped;
  return head(ctx, ids, figureOf("overview", ids), parts.includes("chart"), key, !!between) + between + tables(ctx, "overview", ids, parts);
}

export const tables = (ctx, view, ids, parts) => parts.filter((x) => TABLES[x]).map((x) => TABLES[x](ctx, ids, view)).join("");
