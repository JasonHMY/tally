/* Tally: how full the windows of each plan are, and when they start again. */

import { esc, fmtClock, fmtPct, fmtSince, fmtSpan, spanParts } from "./format.js";
import { t } from "./i18n.js";
import { card, colour, facts, num, row } from "./parts.js";

const MINUTE = 60_000;
const AHEAD = 10; // points over an even pace before anything is said

/** even: how full it would be at an even pace. out: when it is full at this one, if that is before it starts again. Once
    that time has come nobody knows: what was read is too old. */
function pace({ minutes, used, resets }, at) {
  if (!resets) return {};
  const length = minutes * MINUTE;
  const gone = Math.min(length, Math.max(0, at - resets + length));
  const even = (gone / length) * 100;
  const ahead = used < 100 && used - even >= AHEAD;
  const out = ahead ? at + (gone * (100 - used)) / used : 0;
  return { even, ahead, out: out > Date.now() ? out : null };
}

const span = (ms) => fmtSpan(Math.max(MINUTE, ms));
const lengthOf = (w) => fmtSpan(w.minutes * MINUTE);
/** What is left, as everywhere: the numbers of the tools say what is used. */
const share = (used) => fmtPct((100 - used) / 100);

/** With what the page calls each of them: two accounts of one company differ only in their numbers. A window whose time has come is unused again. */
const plansOf = (ctx) => (ctx.d.limits || []).map((plan, i, all) => ({
  ...plan, id: plan.provider + all.slice(0, i).filter((x) => x.provider === plan.provider).length,
  windows: plan.windows.map((w) => (w.resets && w.resets <= Date.now() ? { ...w, used: 0, resets: null } : w)),
}));

/** The window that stops the work first: one that is full, or will be at this pace, or else the one with the least left. */
export const first = (plan) => plan.windows.map((w) => ({ ...w, out: w.used >= 100 ? 0 : pace(w, plan.at).out || Infinity })).sort((a, b) => a.out - b.out || b.used - a.used)[0];

/** One line for each plan. The other windows are in the sheet. */
export function limitsCard(ctx) {
  const plans = plansOf(ctx);
  if (!plans.length) return "";
  return card({
    id: "limits", title: t("limits"), heads: [t("limit.left"), t("limit.resets")], cls: "limits",
    rows: plans.map((plan) => {
      const w = first(plan);
      const out = w.out > 0 && w.out < Infinity;
      const old = Date.now() - plan.at > 60 * MINUTE ? t("limit.old", { ago: fmtSince(plan.at) }) : "";
      const [left, unit] = w.resets ? spanParts(Math.max(MINUTE, w.resets - Date.now())) : [""];
      return row({
        act: "limit", val: plan.id, title: plan.name, mark: plans.filter((x) => x.provider === plan.provider && x.name === plan.name).length > 1 ? plan.plan : "",
        warn: out, sub: facts([w.scope, out ? t("limit.out", { in: span(w.out - Date.now()) }) : old]),
        cells: [`<i class="meter" aria-hidden="true" style="--c:${colour(plan.provider)};--left:${100 - w.used}%"><i></i></i>`,
          num(share(w.used).replace(/\s?%/, ""), { name: t("limit.left"), unit: "%", cls: w.used >= 100 ? "full" : "" }), num(left, { name: t("limit.resets"), unit, cls: "left" })],
      });
    }),
  });
}

/** Everything known about one plan. */
export function limitSheet(ctx, id) {
  const plan = plansOf(ctx).find((x) => x.id === id);
  if (!plan) return null;
  const line = (name, value) => `<div><dt>${esc(t(name))}</dt><dd>${esc(value)}</dd></div>`;
  return {
    title: `${plan.name} ${plan.plan}`.trim(),
    html: plan.windows.map((w) => {
      const { even, out } = pace(w, plan.at);
      return `<h3>${esc([w.scope, lengthOf(w)].filter(Boolean).join(" · "))}</h3><dl>${line("limit.left", share(w.used))}${
        w.resets ? line("limit.even", share(even)) + (out ? line("limit.outAt", fmtClock(out)) : "") + line("limit.at", fmtClock(w.resets)) : line("limit.at", t("limit.idle"))}</dl>`;
    }).join("") + `<dl class="seen">${line("limit.seen", fmtClock(plan.at))}</dl>`,
  };
}
