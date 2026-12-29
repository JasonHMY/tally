/* Tally: one model alone, or one company with its models: a large number and how it came to be, then all the others, then what it costs. */

import { UNNAMED } from "../api.js";
import { figureOf, choiceOf, hero, modelRanks, picked, picks, valueOf } from "../board.js";
import { figureName, FIGURES, sumOf, waitsInSpeed } from "../figures.js";
import { esc, fmtInt, fmtRate, join } from "../format.js";
import { listed, t } from "../i18n.js";
import { columns, doors, empty, heardWaits, known } from "../parts.js";
import { figuresOf } from "./full.js";

/** An amount that rests on an assumed price says so. */
export const guess = (text, yes) => (text && yes ? `${text} · ${t("estimated")}` : text);
export const guessed = (m) => !!m?.rates?.assumed && !m.reported_cost;

const ALL = ["tokens", "cost", "speed", "first", "hit", "read", "write", "fresh", "output", "calls"];
const SOME = { cache: ALL, models: ALL.filter((id) => !["read", "write", "fresh"].includes(id)) };

/** All that the large number does not say already. */
function facts(ctx, by, { models, model }) {
  const sum = sumOf(models);
  const rows = SOME[choiceOf(ctx.s)].filter((id) => id !== by && FIGURES[id].of(sum) !== null || (id === "cost" && id !== by)).map((id) => {
    const { text, unit, cls } = valueOf(id, sum);
    return text ? `<div><dt>${esc(figureName(id))}</dt><dd${cls ? ` class="${cls}"` : ""}>${esc(id === "cost" ? guess(text, guessed(model)) : join(text, unit))}${heardWaits(cls)}</dd></div>` : "";
  }).join("");
  const waits = waitsInSpeed(sum) && !["speed", "first"].includes(by) ? `<p class="note">${esc(t("times.whole"))}</p>` : ""; // or else the large number says it
  const tools = [...new Set(models.flatMap((m) => m.agents))];
  return `<section class="card facts" data-key="facts"><dl>${rows}${known(["d.sessions", model && fmtInt(model.sessions)], ["tool", listed(tools)])}</dl>${waits}</section>`;
}

const RATES = [["input", "price.input"], ["output", "fig.output"], ["cache_read", "fig.read"], ["cache_write", "fig.write"]];

function price(ctx, m) {
  if (m.id === UNNAMED) return "";
  const { rates } = m;
  const typed = (name) => (rates ? +rates[name].toFixed(6) : ""); // a field left as it is is not sent, so nothing is lost
  const told = m.reported_cost && !m.unpriced;
  // Its own for every model: what is typed stays while the numbers are new, and is gone with the page of this one.
  return `<section class="card price" data-key="price:${esc(m.id)}" aria-label="${esc(t("price"))}"><header class="head"><h2>${esc(guess(t("price"), rates?.assumed))}</h2></header>
    ${rates ? `<dl class="tiles">${RATES.map(([name, word]) => `<div><dt>${esc(t(word))}</dt><dd>${esc(rates[name] ? fmtRate(rates[name]) : t("cost.free"))}</dd></div>`).join("")}</dl>` : ""}
    ${rates?.fx ? `<p class="note">${esc(`1 USD = ${rates.fx.per_usd} ${rates.fx.currency} · ${rates.fx.date}`)}</p>` : ""}
    ${told ? `<p class="note">${esc(t("price.reported"))}</p>` : `<details${rates ? "" : " open"}>
      <summary>${esc(t(rates ? "price.edit" : "price.set"))}</summary>
      <form data-form="price" data-model="${esc(m.id)}">
        ${RATES.map(([name, word]) => `<label><span>${esc(t(word))}</span><input data-own name="${name}" type="number" inputmode="decimal" min="0" step="any" value="${typed(name)}" ${rates ? `data-was="${rates[name]}"` : ""} ${name.startsWith("cache") ? `placeholder="${typed(name)}"` : "required"}></label>`).join("")}
        <p class="error" role="alert">${esc(ctx.ui["price:" + m.id] || "")}</p>
        <button class="btn main" ${ctx.ui.saving ? "disabled" : ""}>${esc(t("price.save"))}</button>
      </form>
    </details>`}</section>`;
}

export function renderModel(ctx) {
  const what = picked(ctx.d, ctx.s.pick);
  if (!what) return empty(ctx);
  const ids = figuresOf(ctx);
  const by = figureOf(choiceOf(ctx.s), ids);
  const { model, models } = what;
  return columns(ctx,
    picks(ctx, ids) + hero(ctx, by, models, ctx.s.pick) + (model ? price(ctx, model) : modelRanks(ctx, by, models)),
    facts(ctx, by, what) + (model ? doors("doors", what.name, [["modelNames", model.id, "act.names"], ["modelCalls", model.id, "act.calls"]]) : ""));
}
