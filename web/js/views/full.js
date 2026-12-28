/* Tally: the full pages of what the overview only names: every model, machine and tool with all its figures, and what is left of the plans. */

import { board, layout, tables } from "../board.js";
import { isUsed } from "../figures.js";
import { esc } from "../format.js";
import { t } from "../i18n.js";
import { empty, plain, row } from "../parts.js";
import { prefs } from "../prefs.js";

const MAIN = ["tokens", "cost", "speed", "first"];

/** All of them where they stand beside the names. Under the names only the main ones, and what is switched on. */
const figures = (ctx) => (layout(ctx, prefs.figures.length).cls ? prefs.figures.filter((id) => MAIN.includes(id) || prefs.figuresOn.includes(id)) : prefs.figures);

const table = (ctx, part) => (isUsed(ctx.d.totals) ? "" : empty(ctx)) + tables(ctx, "models", figures(ctx), [part]);
const door = (view, word) => plain({ id: "door", title: t(word), rows: [row({ act: "view", val: view, title: t(word), cells: [], cls: "leads" })] });

/** A machine that is not heard from is there also when nothing was used. */
export const renderMachines = (ctx) => table(ctx, "machines");
export const renderTools = (ctx) => table(ctx, "tools") + door("readable", "readable");

export function renderModels(ctx) {
  if (!isUsed(ctx.d.totals)) return empty(ctx);
  return board(ctx, "models", figures(ctx), ["chart", "models"])
    + door("names", "act.names");
}

export const renderLimits = (ctx) => tables(ctx, "models", [], ["limits"]) || `<section class="card empty" data-key="empty"><p>${esc(t("effort.none"))}</p></section>`;
