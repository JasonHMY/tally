/* Tally: the one sheet, with a model, a session, a call or the settings in it. */

import { UNNAMED } from "./api.js";
import { inApp, inPanel } from "./app.js";
import { figureName } from "./figures.js";
import { esc, fmtClock, fmtDay, fmtInt, fmtPct, fmtRate, fmtSpan, fmtSpeed, fmtTokens } from "./format.js";
import { getLang, LANGS, listed, t } from "./i18n.js";
import { icon } from "./icons.js";
import { cells } from "./board.js";
import { limitSheet } from "./limits.js";
import { isSilent, machineName, machineNames, machinesOf, money, row, syncText } from "./parts.js";
import { prefs } from "./prefs.js";
import { callMoney, callsIn, callSpeed, callTime } from "./views/calls.js";
import { nameKey, tagOf } from "./views/names.js";
import { projectName } from "./views/sessions.js";

const list = (...pairs) => `<dl>${pairs.filter(([, value]) => value).map(([name, value]) => `<div><dt>${esc(t(name))}</dt><dd>${esc(value)}</dd></div>`).join("")}</dl>`;
const actions = (...buttons) => `<div class="actions">${buttons.filter(Boolean).map(([act, val, word]) => `<button type="button" class="btn" data-act="${act}" data-val="${esc(val)}">${esc(t(word))}</button>`).join("")}</div>`;
const breakdown = (x) => [["fig.read", fmtTokens(x.cache_read)], ["fig.write", x.cache_write && fmtTokens(x.cache_write)], ["fig.fresh", fmtTokens(x.input)], ["fig.output", fmtTokens(x.output)]];

const RATES = [["input", "price.input"], ["output", "fig.output"], ["cache_read", "fig.read"], ["cache_write", "fig.write"]];

function modelSheet(ctx, id) {
  const m = ctx.d.by_model.find((x) => x.id === id);
  if (!m) return null;
  const rates = m.rates;
  const told = m.reported_cost && !m.unpriced;
  const form = id === UNNAMED ? "" : told ? `<p class="note">${esc(t("price.reported"))}</p>` : `<details class="price"${rates ? "" : " open"}>
      <summary>${esc(t(rates ? "price.edit" : "price.set"))}</summary>
      <form data-form="price" data-model="${esc(id)}">
        ${RATES.map(([name, word]) => `<label><span>${esc(t(word))}</span><input data-own name="${name}" type="number" inputmode="decimal" min="0" step="any" value="${rates ? rates[name] : ""}" required></label>`).join("")}
        <p class="error" role="alert">${esc(ctx.ui.formError)}</p>
        <button class="btn main" ${ctx.ui.saving ? "disabled" : ""}>${esc(t("price.save"))}</button>
      </form>
    </details>`;
  return {
    title: m.label,
    html: list(["fig.tokens", fmtTokens(m.tokens)], ["fig.cost", money(m)], ["fig.hit", m.hit_rate && fmtPct(m.hit_rate, 1)],
      ["fig.speed", fmtSpeed(m.decode_tps || m.tps)], ["fig.first", fmtSpan(m.avg_ttft_ms)], ["tool", listed(m.agents)],
      ["d.sessions", fmtInt(m.sessions)], ["d.calls", fmtInt(m.calls)])
      + (rates || (form && !told) ? `<h3>${esc(t("price"))}</h3>` : "") + (rates ? list(...RATES.map(([name, word]) => [word, rates[name] ? fmtRate(rates[name]) : t("cost.free")])) : "")
      + (rates?.fx ? `<p class="note">${esc(`1 USD = ${rates.fx.per_usd} ${rates.fx.currency} · ${rates.fx.date}`)}</p>` : "")
      + form + actions(["modelNames", id, "act.names"], ["modelCalls", id, "act.calls"]),
  };
}

const EFFORT_FIGURES = ["calls", "speed", "first"];

function nameSheet(ctx, val) {
  const [x, seen] = [ctx.names?.names, ctx.names?.seen].map((all) => all?.find((n) => nameKey(n) === val));
  if (!seen) return null;
  const tag = tagOf(ctx.names, seen);
  const and = (words) => words && listed(words);
  const efforts = x?.efforts.some((e) => e.effort) ? `<h3>${esc(t("effort"))}</h3><div class="efforts"><div class="head"><span></span>${EFFORT_FIGURES.map((id) => `<span>${esc(figureName(id))}</span>`).join("")}</div>
    <ul class="rows">${x.efforts.map((e) => row({ key: e.effort || "-", title: e.effort || t("effort.none"), cells: cells(EFFORT_FIGURES, e) })).join("")}</ul></div>` : "";
  return {
    title: seen.title,
    html: (tag && tag !== "new" ? `<p class="note">${esc(t(`names.${tag}.note`))}</p>` : "")
      + list(["names.public", seen.label], ["names.company", seen.company], ["names.asked", and(seen.asked)],
        ["names.first", fmtDay(seen.first)], ["names.last", fmtDay(seen.last)], ["names.calls", fmtInt(seen.calls)])
      + (x ? `<h3>${esc(t("names.now"))}</h3>` + list(["names.asked", and(x.asked)], ["tool", and(x.agents)],
        ["d.calls", fmtInt(x.calls)], ["fig.tokens", fmtTokens(x.tokens)], ["fig.cost", money(x)]) : "")
      + efforts + actions(["modelCalls", seen.model, "act.calls"]),
  };
}

function sessionSheet(ctx, val) {
  const [source, id] = val.split("\n");
  const x = ctx.d.by_session?.find((r) => r.id === id && r.source === source);
  if (!x) return null;
  return {
    title: x.label || x.agent,
    html: list(["fig.tokens", fmtTokens(x.tokens)], ["fig.cost", money(x)], ...breakdown(x), ["fig.hit", fmtPct(x.hit_rate, 1)],
      ["d.time", x.id && fmtClock(x.first)], ["d.span", x.duration_ms > 60000 && fmtSpan(x.duration_ms)], ["d.calls", fmtInt(x.calls)],
      ["machine", machineNames({ ...ctx, s: {} }, x.devices)], ["tool", x.agent], ["d.model", listed(x.models)],
      ["d.project", x.project_path || projectName(x.project_raw, x.project)])
      + (x.id ? actions(["sessionCalls", val, "act.calls"]) : ""),
  };
}

function callSheet(ctx, id) {
  const c = ctx.calls?.rows.find((r) => r.id === id);
  if (!c) return null;
  return {
    title: c.model_label,
    html: list(["d.answered", c.exact], ["effort", c.effort], ["fig.tokens", fmtTokens(c.tokens)], ["fig.cost", callMoney(c)], ...breakdown(c), ["fig.hit", fmtPct(c.hit_rate, 1)],
      ["d.time", callTime(c)], ["d.calls", (c.kind === "day" || callsIn(c) > 1) && fmtInt(callsIn(c))], ["d.duration", fmtSpan(c.duration_ms)], ["fig.first", fmtSpan(c.ttft_ms)], ["fig.speed", fmtSpeed(callSpeed(ctx, c))],
      ["machine", machineNames({ ...ctx, s: {} }, [c.device])], ["tool", c.agent], ["d.session", c.session],
      ["d.project", projectName(c.project_raw, c.project)])
      + (ctx.s.session || !c.session_id ? "" : actions(["sessionCalls", `${c.source}\n${c.session_id}`, "act.session"])),
  };
}

/** Names to switch on and off, and to drag into another order. The chart stays under the figures. */
function choices(name, word) {
  const on = prefs[name + "On"];
  return `<h3>${esc(t("shown." + name))}</h3><ul class="choices" data-choices="${name}">${prefs[name].map((id) => `<li data-key="${id}">
      ${id === "chart" ? "" : `<button type="button" class="grip" data-grip aria-label="${esc(t("shown.move", { name: word(id) }))}">${icon("grip")}</button>`}
      <label><span>${esc(word(id))}</span><input type="checkbox" role="switch" data-change="shown" value="${name}:${id}"${on.includes(id) ? " checked" : ""}${name === "figures" && on.length === 1 && on.includes(id) ? " disabled" : ""}></label>
    </li>`).join("")}</ul>`;
}

/** What stands for each company, in the page and in the widgets. */
function colours() {
  const now = getComputedStyle(document.documentElement);
  const names = { anthropic: "Anthropic", openai: "OpenAI", google: "Google", xai: "xAI", other: t("company.other") };
  return `<h3>${esc(t("shown.colours"))}</h3><ul class="choices">${Object.entries(names).map(([id, name]) => `<li data-key="${id}">
      <label><span>${esc(name)}</span><input type="color"${inPanel ? ' data-act="app" data-val="colours"' : ""} data-change="colour" data-company="${id}" value="${esc(prefs.colours[id] || now.getPropertyValue("--company-" + id).trim())}"></label>
    </li>`).join("")}</ul>${Object.keys(prefs.colours).length ? `<button type="button" class="more" data-act="official">${esc(t("shown.official"))}</button>` : ""}`;
}

/** Which machine is looked at. Those that have not been heard from say so. */
function machinePick(ctx) {
  const { device } = ctx.s;
  const rows = machinesOf(ctx.d).filter((m) => m.id);
  if (!rows.length && !device) return "";
  if (device && !rows.some((m) => m.id === device)) rows.push({ id: device, label: device, state: "ok" });
  const all = [["", t("machine.all")], ...rows.map((m) => [m.id, machineName(m) + (isSilent(m) ? ` (${syncText(m)})` : "")])];
  return `<div class="fields first"><label><span>${esc(t("machine"))}</span><select class="pick" data-change="device">${all.map(([id, label]) => `<option value="${esc(id)}"${id === device ? " selected" : ""}>${esc(label)}</option>`).join("")}</select></label></div>`;
}

function settingsSheet(ctx) {
  const { config } = ctx;
  const zone = (z) => (z.id === "system" ? t("tz.system") : getLang() === "zh" ? z.label : z.label_en);
  const known = new Set((config?.zones || []).map((z) => z.id));
  const option = (id, label) => `<option value="${esc(id)}"${id === config.timezone ? " selected" : ""}>${esc(label)}</option>`;
  const grouped = (value) => `<button type="button" role="radio" aria-checked="${prefs.grouped === value}" tabindex="${prefs.grouped === value ? 0 : -1}" data-act="grouped" data-val="${value ? 1 : ""}">${esc(t(value ? "shown.grouped" : "shown.flat"))}</button>`;
  return {
    title: t("settings"),
    html: machinePick(ctx) + choices("figures", figureName) + choices("parts", (id) => t("part." + id))
      + `<h3>${esc(t("shown.order"))}</h3><div class="switch" role="radiogroup" aria-label="${esc(t("shown.order"))}" style="--n:2;--at:${prefs.grouped ? 0 : 1}"><i class="thumb"></i>${grouped(true)}${grouped(false)}</div>${colours()}
      <div class="fields">
      <label><span>${esc(t("lang"))}</span><select class="pick" data-change="lang">${Object.entries(LANGS).map(([id, { name }]) => `<option value="${id}" lang="${id}"${id === getLang() ? " selected" : ""}>${name}</option>`).join("")}</select></label>
      ${config ? `<label><span>${esc(t("tz"))}</span><select class="pick" data-change="tz">
        ${config.zones.map((z) => option(z.id, zone(z))).join("")}
        <optgroup label="${esc(t("tz.more"))}">${known.has(config.timezone) || config.all_zones.includes(config.timezone) ? "" : option(config.timezone, config.timezone)}${config.all_zones.filter((z) => !known.has(z)).map((z) => option(z, z.replaceAll("_", " "))).join("")}</optgroup>
      </select></label>` : ""}
      <p class="error" role="alert">${esc(ctx.ui.formError)}</p>
    </div>
    <button type="button" class="more" data-act="readable">${esc(t("readable"))}</button>
    <button type="button" class="more" data-act="forget">${esc(t("shown.reset"))}</button>
    ${inApp ? `<button type="button" class="more" data-act="app" data-val="settings">${esc(t("app.settings"))}</button>` : ""}`,
  };
}

const SHEETS = { model: modelSheet, name: nameSheet, session: sessionSheet, call: callSheet, limit: limitSheet, settings: settingsSheet };

/** { title, html }, or null when what it was about is gone. */
export const sheetContent = (ctx) => (ctx.d || ctx.ui.sheet.kind === "settings" ? SHEETS[ctx.ui.sheet.kind](ctx, ctx.ui.sheet.val) : null);
