/* Tally: the exact names the providers answered with, so that a trial or another model than the one asked for is seen. */

import { cells, layout } from "../board.js";
import { figureName } from "../figures.js";
import { fmtDay, fmtInt } from "../format.js";
import { t } from "../i18n.js";
import { card, colour, empty, facts, num, paged, row } from "../parts.js";

const DAY = 86_400_000;
const FIGURES = ["calls", "speed", "first"];

export const nameKey = (n) => `${n.model}\n${n.id}`;

/** What is unusual about a name. All are new on the first days of a database, so then none is said to be. */
export function tagOf(names, n) {
  if (n.asked.length) return "swapped";
  if (n.kind === "trial" || n.kind === "variant") return n.kind;
  return names.generated_at - n.first < 7 * DAY && n.first - names.since > 3 * DAY ? "new" : "";
}

/** How hard it thought, most used first. */
const efforts = (n) => n.efforts.filter((e) => e.effort).slice(0, 3).map((e) => e.effort);

export function renderNames(ctx) {
  const { names, s } = ctx;
  if (!names) return ctx.skeleton;
  if (!names.names.length) return empty(ctx);
  const seen = new Map(names.seen.map((n) => [nameKey(n), n]));
  const word = (n) => { const tag = tagOf(names, n); return tag && t("names." + tag); };
  const rare = names.seen.filter((n) => tagOf(names, n) && (!s.model || n.model === s.model));
  const heads = [t("names.first"), t("names.last"), t("fig.calls")];
  const list = paged(ctx, "rare", rare.map((n) => row({
    act: "name", val: nameKey(n), title: n.title, mark: word(n), dot: colour(n.provider), sub: facts([n.label]),
    cells: [fmtDay(n.first), fmtDay(n.last), fmtInt(n.calls)].map((text, i) => num(text, { name: heads[i] })),
  })), 6, 20);
  const used = paged(ctx, "names", names.names.map((n) => row({
    act: "name", val: nameKey(n), title: n.title, mark: word({ ...seen.get(nameKey(n)), asked: n.asked }), dot: colour(n.provider), sub: facts(efforts(n)), cells: cells(FIGURES, n),
  })), 15, 30);
  return (rare.length ? card({
    id: "rare", title: t("names.rare"), ...layout(ctx, 3), ...list, heads,
  }) : "") + card({
    id: "names", title: t("names.used"), ...layout(ctx, 3), ...used, heads: FIGURES.map(figureName),
  });
}
