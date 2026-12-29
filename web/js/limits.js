/* Tally: how full the windows of each plan are, and when they start again. */

import { esc, fmtClock, fmtPct, fmtSince, fmtSpan, spanParts } from "./format.js";
import { t } from "./i18n.js";
import { card, colour, facts, group, num, rank, ranks, row } from "./parts.js";

const MINUTE = 60_000;
const AHEAD = 10; // points over an even pace before anything is said
const OLD = 60 * MINUTE; // what was read longer ago says when that was, and nothing of what is to come. In the apps as well

/** even: how full it would be at an even pace. out: when it is full at this one, if that is before it starts again. Once
    that time has come nobody knows: what was read is too old. */
function pace({ minutes, used, resets, at }) {
  if (!resets) return {};
  const length = minutes * MINUTE;
  const gone = Math.min(length, Math.max(0, at - resets + length));
  const even = (gone / length) * 100;
  const ahead = used < 100 && used - even >= AHEAD && !isOld(at);
  const out = ahead ? at + (gone * (100 - used)) / used : 0;
  return { even, ahead, out: out > Date.now() ? out : null };
}

const isOld = (at) => Date.now() - at > OLD;
const span = (ms) => fmtSpan(Math.max(MINUTE, ms));
const lengthOf = (w) => fmtSpan(w.minutes * MINUTE);
const named = (w) => [lengthOf(w), w.scope].filter(Boolean).join(" · ");
/** What is left, as everywhere: the numbers of the tools say what is used. */
const share = (used) => fmtPct((100 - used) / 100);

/** The windows with the time when each was read, which for some is longer ago than for the plan as a whole. */
const dated = (plan) => plan.windows.map((w) => ({ at: plan.at, ...w }));

/** With what the page calls each of them. Accounts of one tool are told apart by their plan, those with the same one by a number,
    as in the apps. A window whose time has come is unused again. */
const plansOf = (ctx) => (ctx.d.limits || []).map((plan, i, all) => {
  const accounts = all.filter((x) => x.provider === plan.provider && x.name === plan.name), alike = accounts.filter((x) => x.plan === plan.plan);
  const number = alike.length > 1 ? alike.indexOf(plan) + 1 : "", differ = accounts.length > alike.length;
  const words = (...x) => x.filter(Boolean).join(" ");
  return {
    ...plan, id: plan.provider + all.slice(0, i).filter((x) => x.provider === plan.provider).length,
    title: differ ? plan.name : words(plan.name, number), mark: differ ? words(plan.plan, number) : "", whole: words(plan.name, plan.plan, number),
    windows: dated(plan).map((w) => (w.resets && w.resets <= Date.now() ? { ...w, used: 0, resets: null } : w)),
  };
});

/** The window that stops the work first: one that is full, or will be at this pace, or else the one with the least left. */
export const first = (plan) => dated(plan).map((w) => ({ ...w, out: w.used >= 100 ? 0 : pace(w).out || Infinity })).sort((a, b) => a.out - b.out || b.used - a.used)[0];

/** What to know of all of them in a few words: the account that has run out or will first, or else the one with the least left.
    No words where all that is known is old. */
export function limitsShort(ctx) {
  const plans = plansOf(ctx).filter((plan) => plan.windows.length).map((plan) => ({ name: [plan.title, plan.mark].filter(Boolean).join(" "), ...first(plan) }));
  if (!plans.length) return null;
  const w = plans.filter((x) => !isOld(x.at)).sort((a, b) => a.out - b.out || b.used - a.used)[0];
  if (!w) return { text: "", warn: false };
  const out = w.out > 0 && w.out < Infinity;
  return { text: out ? t("limits.out", { name: w.name, in: span(w.out - Date.now()) }) : t("limits.left", { name: w.name, left: share(w.used) }), warn: out || !w.out };
}

/** One line for each plan. The other windows are in the sheet. */
export function limitsCard(ctx) {
  const plans = plansOf(ctx);
  if (!plans.length) return "";
  return card({
    id: "limits", title: t("limits"), heads: [t("limit.left"), t("limit.resets")], cls: "limits",
    rows: plans.map((plan) => {
      const w = first(plan);
      const out = w.out > 0 && w.out < Infinity;
      const old = isOld(w.at) ? t("limit.old", { ago: fmtSince(w.at) }) : "";
      const [left, unit] = w.resets ? spanParts(Math.max(MINUTE, w.resets - Date.now())) : [""];
      return row({
        act: "limit", val: plan.id, title: plan.title, mark: plan.mark,
        warn: out, sub: facts([w.scope, out ? t("limit.out", { in: span(w.out - Date.now()) }) : old]),
        cells: [`<i class="meter" aria-hidden="true" style="--c:${colour(plan.provider)};--left:${100 - w.used}%"><i></i></i>`,
          num(share(w.used).replace(/\s?%/, ""), { name: t("limit.left"), unit: "%", cls: w.used >= 100 ? "full" : "" }), num(left, { name: t("limit.resets"), unit, cls: "left" })],
      });
    }),
  });
}

/** Every window of every plan: the page has room for all of them. */
export function limitsPage(ctx) {
  const plans = plansOf(ctx).filter((plan) => plan.windows.length);
  if (!plans.length) return "";
  return ranks({
    id: "limits", title: t("limits"),
    rows: plans.flatMap((plan) => [group({ key: "in:" + plan.id, title: plan.whole, dot: colour(plan.provider), value: { text: t("limit.left"), cls: "word" } }), ...plan.windows.map((w, i) => {
      const { out } = pace(w);
      const note = out ? `<span class="warn">${esc(t("limit.out", { in: span(out - Date.now()) }))}</span>` : isOld(w.at) ? `<span>${esc(t("limit.old", { ago: fmtSince(w.at) }))}</span>` : "";
      return rank({
        key: plan.id + i, act: "limit", val: plan.id, title: named(w), colour: colour(plan.provider), part: (100 - w.used) / 100, name: t("limit.left"),
        value: { text: share(w.used).replace(/\s?%/, ""), unit: "%", cls: w.used >= 100 ? "full" : "" },
        sub: `<span>${esc(w.resets ? `${t("limit.resets")} ${span(w.resets - Date.now())}` : t("limit.idle"))}</span>${note}`,
      });
    })]),
  });
}

/** Everything known about one plan. */
export function limitSheet(ctx, id) {
  const plan = plansOf(ctx).find((x) => x.id === id);
  if (!plan) return null;
  const line = (name, value) => `<div><dt>${esc(t(name))}</dt><dd>${esc(value)}</dd></div>`;
  return {
    title: plan.whole,
    html: plan.windows.map((w) => {
      const { even, out } = pace(w);
      return `<h3>${esc(named(w))}</h3><dl>${line("limit.left", share(w.used))}${
        w.resets ? line("limit.even", share(even)) + (out ? line("limit.outAt", fmtClock(out)) : "") + line("limit.at", fmtClock(w.resets)) : line("limit.at", t("limit.idle"))}${isOld(w.at) && w.at < plan.at ? line("limit.seen", fmtClock(w.at)) : ""}</dl>`;
    }).join("") + `<dl class="seen">${line("limit.seen", fmtClock(plan.at))}</dl>`,
  };
}
