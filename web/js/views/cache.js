/* Tally: how much of what is sent comes out of the cache. */

import { figureOf, modelRanks, picks, trend } from "../board.js";
import { FIGURES } from "../figures.js";
import { esc, join } from "../format.js";
import { t } from "../i18n.js";
import { columns, empty, lacksPrice, money, plusNote, rank, ranks } from "../parts.js";
import { figuresOf } from "./full.js";

const KINDS = [["cache_read", "read"], ["input", "fresh"], ["cache_write", "write"], ["output", "output"]];

/** What was paid for which kind of token. */
function mix({ d }) {
  const all = d.totals;
  const kinds = KINDS.filter(([key]) => all[key]).sort(([a], [b]) => all.cost_parts[b] - all.cost_parts[a] || all[b] - all[a]);
  const most = Math.max(...kinds.map(([key]) => all.cost_parts[key]));
  return ranks({
    id: "mix", title: t("cache.mix"), head: `<header class="head"><h2>${esc(t("cache.mix"))}</h2></header>`,
    rows: kinds.map(([key, id]) => rank({
      key, title: t("fig." + id), name: t("fig.cost"), part: most ? all.cost_parts[key] / most : null, sub: esc(join(...FIGURES[id].show(all[key]))),
      value: { text: money({ tokens: all[key], cost: all.cost_parts[key], unpriced: d.by_model.some((m) => m[key] && lacksPrice(m)) }) },
    })),
    after: (all.cost_parts_estimated ? `<p class="note">${esc(t("cache.estimated"))}</p>` : "") + plusNote(all, ""),
  });
}

export function renderCache(ctx) {
  if (!ctx.d.totals.tokens) return empty(ctx);
  const ids = figuresOf(ctx);
  const by = figureOf("cache", ids);
  return columns(ctx, picks(ctx, ids) + modelRanks(ctx, by), trend(ctx, by, "side") + mix(ctx));
}
