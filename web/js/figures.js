/* Tally: the figures a model, a company or a stretch of time can be measured by. Everything is kept as sums until it is
   shown, so models add up to a company and hours to a day. */

import { fmtCost, fmtInt, fmtPct, group, join, tokenParts } from "./format.js";
import { t } from "./i18n.js";

const zero = () => ({ cost: 0, tokens: 0, unpriced: 0, nameless: 0, calls: 0, input: 0, cache_read: 0, cache_write: 0, output: 0, times: [0, 0, 0, 0, 0, 0] });
const PARTS = ["calls", "input", "cache_read", "cache_write", "output", "unpriced"];

function add(into, x) {
  for (const key of ["cost", "tokens", "nameless", ...PARTS]) into[key] += x[key] || 0;
  x.times?.forEach((n, i) => { into.times[i] += n; });
  return into;
}

/** A tool can bill a call without saying how many tokens it was. */
export const isUsed = (x) => x.tokens > 0 || x.cost > 0;

export const sumOf = (rows) => rows.reduce(add, zero());

/** What these models did in these buckets of time. */
export function sumOfBuckets(buckets, ids) {
  const sum = zero();
  for (const b of buckets) for (const id of ids) {
    const parts = b.parts_by_model[id];
    if (parts) add(sum, { cost: b.cost_by_model[id], tokens: b.by_model[id], times: b.times_by_model[id], ...Object.fromEntries(PARTS.map((key, i) => [key, parts[i]])) });
  }
  return sum;
}

/* times: output and ms after the first output, ms to the first output and how many calls, output and ms of whole calls */
const [OUT, OUT_MS, WAIT_MS, WAITS, ALL_OUT, ALL_MS] = [0, 1, 2, 3, 4, 5];
const ratio = (a, b) => (b ? a / b : null);
const prompt = (x) => x.input + x.cache_read + x.cache_write;

/** Speed without a known first output has the waiting in it. */
export const waitsInSpeed = (x) => !x.times[OUT_MS] && !!x.times[ALL_MS];

const tokens = (key) => ({ of: (x) => x[key], show: tokenParts });

/* of: the number, or null when nobody knows. show: [text, unit]. line: a level, not an amount, so it is never stacked.
   least: the smallest is the best. pace: said to be fast or slow, not large or small. */
export const FIGURES = {
  cost: { of: (x) => x.cost || (x.unpriced ? null : 0), show: (n) => [fmtCost(n), ""] },
  tokens: tokens("tokens"),
  speed: { line: true, pace: true, of: (x) => (ratio(x.times[OUT] * 1000, x.times[OUT_MS]) ?? ratio(x.times[ALL_OUT] * 1000, x.times[ALL_MS])) || null, show: (n) => [fmtInt(n), t("unit.speed")] },
  first: { line: true, least: true, pace: true, of: (x) => ratio(x.times[WAIT_MS], x.times[WAITS]), show: (n) => [group(n / 1000, 1, 1), t("span.s")] },
  calls: { of: (x) => x.calls, show: (n) => [fmtInt(n), ""] },
  hit: { line: true, of: (x) => ratio(x.cache_read, prompt(x)), show: (n) => [fmtPct(n, 1).replace(/\s?%/, ""), "%"] },
  output: tokens("output"),
  read: tokens("cache_read"),
  write: tokens("cache_write"),
  fresh: tokens("input"),
};

/** What these models did in each bar, and the figure for it. One line shows one kind of speed: where the first output is
    known at all, a bar without it has none. */
export function overTime(id, bars, ids) {
  const sums = bars.map((bar) => sumOfBuckets(bar.buckets, ids));
  const waits = waitsInSpeed(sumOf(sums));
  return sums.map((sum) => ({ sum, n: id === "speed" && waitsInSpeed(sum) !== waits ? null : FIGURES[id].of(sum) }));
}

/** Best or most first, or the other way round when flipped. What nobody knows comes last, and before it the speeds with the
    waiting in them: they are only compared with each other. */
export function order(id, flipped) {
  const { of, least } = FIGURES[id];
  return (a, b) => {
    const [x, y] = [of(a.sum), of(b.sum)];
    if (x === null || y === null) return (x === null) - (y === null);
    if (id === "speed" && waitsInSpeed(a.sum) !== waitsInSpeed(b.sum)) return waitsInSpeed(a.sum) - waitsInSpeed(b.sum);
    return (x - y) * (flipped === !least ? 1 : -1);
  };
}

/** How long the bar of each is: of the longest one, and a share of the whole. A long wait is a long bar. */
export function partOf(id, sums) {
  const { of } = FIGURES[id];
  const most = id === "hit" ? 1 : Math.max(0, ...sums.map((x) => of(x) ?? 0));
  return (x) => (of(x) === null || !most ? null : of(x) / most);
}

export const figureName = (id) => t("fig." + id);

/** On the cache page every figure is about the cache, so that is left out of their names. */
export const shortName = (id, view) => t((view === "cache" ? "head." : "fig.") + id);

/** As one text, for a scale or a hint. */
export const figureText = (id, n) => (id === "hit" ? fmtPct(n, 1) : join(...FIGURES[id].show(n)));

/** The size in px at which two figures fit beside each other. figures: [text, unit] of each. A digit is 0.62 of its size wide. */
export function fitting(figures, width) {
  const ems = figures.flatMap(([text]) => [...(text || "–")]).reduce((n, c) => n + (/[.,\s]/.test(c) ? 0.3 : c > "\u2e80" ? 1 : 0.62), 0);
  const units = figures.reduce((n, [, unit]) => n + [...unit].reduce((n, c) => n + (c > "\u2e80" ? 17 : 11), unit ? 2 : 0), 0);
  return Math.floor((Math.min(width - 36, 432) - units - 8) / ems);
}
