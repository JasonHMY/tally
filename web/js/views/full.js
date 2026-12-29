/* Tally: the pages in which the models, the machines and the tools are compared, by one figure at a time, and what is left of the plans. */

import { choiceOf, compared, figureOf, modelRanks, picks, trend } from "../board.js";
import { isUsed } from "../figures.js";
import { esc } from "../format.js";
import { t } from "../i18n.js";
import { limitsPage } from "../limits.js";
import { columns, doors, empty, isSilent, machineName, plusNote, syncText } from "../parts.js";
import { prefs } from "../prefs.js";

const MAIN = ["tokens", "cost", "speed", "first"];
const CACHE = ["hit", "read", "write", "fresh"];

/** All of them where they have room beside each other. On a phone only the main ones, and what is switched on. */
export const figuresOf = (ctx) => (choiceOf(ctx.s) === "cache" ? CACHE : ctx.width < 720 ? prefs.figures.filter((id) => MAIN.includes(id) || prefs.figuresOn.includes(id)) : prefs.figures);

export function renderModels(ctx) {
  if (!isUsed(ctx.d.totals)) return empty(ctx);
  const ids = figuresOf(ctx);
  const by = figureOf(choiceOf(ctx.s), ids);
  return columns(ctx, picks(ctx, ids) + modelRanks(ctx, by), trend(ctx, by, "side") + doors("doors", t("act.names"), [["view", "names", "act.names"]]));
}

function table(ctx, id, title, rows) {
  const ids = figuresOf(ctx);
  const by = figureOf(choiceOf(ctx.s), ids);
  return picks(ctx, ids) + compared(ctx, { id, title, by, rows, after: by === "cost" ? plusNote(ctx.d.totals, "") : "" });
}

/** A machine that is not heard from is there also when nothing was used. */
export function renderMachines(ctx) {
  const rows = ctx.d.by_device.filter((x) => isUsed(x) || isSilent(x)).map((x) => ({
    sum: x, val: x.id, title: machineName(x), ...(x.id && x.state !== "account" ? { act: "device", pressed: ctx.s.device === x.id } : {}),
    sub: x.state === "account" ? esc(t("account.note")) : isSilent(x) ? esc(syncText(x)) : "", warn: isSilent(x),
  }));
  return (isUsed(ctx.d.totals) ? "" : empty(ctx)) + (rows.length ? table(ctx, "machines", t("part.machines"), rows) : "");
}

export function renderTools(ctx) {
  const rows = ctx.d.by_agent.map((x) => ({ sum: x, act: "agent", val: x.id, key: x.id + x.source, title: x.label, pressed: ctx.s.agent === x.id }));
  return (isUsed(ctx.d.totals) ? "" : empty(ctx)) + (rows.length ? table(ctx, "tools", t("part.tools"), rows) : "") + doors("doors", t("readable"), [["view", "readable", "readable"]]);
}

export const renderLimits = (ctx) => limitsPage(ctx) || `<section class="card empty" data-key="empty"><p>${esc(t("effort.none"))}</p></section>`;
