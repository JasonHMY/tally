/* Tally: how much of what is sent comes out of the cache. */

import { board } from "../board.js";
import { t } from "../i18n.js";
import { card, empty, lacksPrice, money, num, row, usage } from "../parts.js";

const KINDS = [["cache_read", "fig.read"], ["input", "fig.fresh"], ["cache_write", "fig.write"], ["output", "fig.output"]];

export function renderCache(ctx) {
  const { d } = ctx;
  const all = d.totals;
  if (!all.tokens) return empty(ctx);
  const kinds = KINDS.filter(([key]) => all[key]).sort((a, b) => all.cost_parts[b[0]] - all.cost_parts[a[0]] || all[b[0]] - all[a[0]]);
  return board(ctx, "cache", ["hit", "read", "write", "fresh"], ["chart", "models"]) + card({
    id: "mix", cls: "mix", title: t("cache.mix"), heads: [t("fig.cost"), t("fig.tokens")],
    rows: kinds.map(([key, word]) => row({
      key, title: t(word),
      cells: [num(money({ tokens: all[key], cost: all.cost_parts[key], unpriced: d.by_model.some((m) => m[key] && lacksPrice(m)) }), { name: t("fig.cost") }), usage(all[key])],
    })),
  });
}
