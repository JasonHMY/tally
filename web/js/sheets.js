/* Tally: the one sheet, with a model, a session, a call or the settings in it. */

import { inApp, inPanel } from "./app.js";
import { figureName } from "./figures.js";
import { esc, fmtClock, fmtDay, fmtInt, fmtPct, fmtSpan, fmtSpeed, fmtTokens, tokenParts } from "./format.js";
import { getLang, LANGS, listed, t } from "./i18n.js";
import { icon } from "./icons.js";
import { cells, picked } from "./board.js";
import { limitSheet } from "./limits.js";
import { isSilent, known, lacksPrice, machineName, machineNames, machinesOf, money, plusNote, rank, ranks, row, segments, syncText, waitsNote } from "./parts.js";
import { prefs } from "./prefs.js";
import { callMoney, callsIn, callSpeed, callTime, callWaits } from "./views/calls.js";
import { guess, guessed } from "./views/model.js";
import { nameKey, tagOf } from "./views/names.js";
import { projectName } from "./views/sessions.js";

const list = (...pairs) => { const rows = known(...pairs); return rows && `<dl>${rows}</dl>`; };
const actions = (...buttons) => `<div class="actions">${buttons.filter(Boolean).map(([act, val, word]) => `<button type="button" class="btn" data-act="${act}" data-val="${esc(val)}">${esc(t(word))}</button>`).join("")}</div>`;
/** The number it is about. */
const large = (x) => { const [text, unit] = tokenParts(x.tokens); return `<p class="figures large"><span class="sr">${esc(t("fig.tokens"))}</span><b>${esc(text)}<small>${esc(unit)}</small></b></p>`; };
const KINDS = [["cache_read", "read"], ["cache_write", "write"], ["input", "fresh"], ["output", "output"]];
/** What the tokens were, each as a share of all of them. */
const breakdown = (x) => {
  const kinds = KINDS.filter(([key]) => x[key]), all = kinds.reduce((n, [key]) => n + x[key], 0);
  return !all ? "" : ranks({ id: "parts", title: t("fig.tokens"), rows: kinds.map(([key, id]) => {
    const [text, unit] = tokenParts(x[key]);
    return rank({ key, title: t("fig." + id), value: { text, unit }, part: x[key] / all });
  }) });
};

const EFFORT_FIGURES = ["calls", "speed", "first"];

function nameSheet(ctx, val) {
  const [x, seen] = [ctx.names?.names, ctx.names?.seen].map((all) => all?.find((n) => nameKey(n) === val));
  if (!seen) return null;
  const tag = tagOf(ctx.names, seen);
  const and = (words) => words && listed(words);
  const levels = (x?.efforts || []).map((e) => row({ key: e.effort || "-", title: e.effort || t("effort.none"), cells: cells(EFFORT_FIGURES, e) })).join("");
  const efforts = x?.efforts.some((e) => e.effort) ? `<h3>${esc(t("effort"))}</h3><div class="efforts"><div class="head"><span></span>${EFFORT_FIGURES.map((id) => `<span>${esc(figureName(id))}</span>`).join("")}</div>
    <ul class="rows">${levels}</ul></div>${waitsNote(levels)}` : "";
  return {
    title: seen.title,
    html: (tag && tag !== "new" ? `<p class="note">${esc(t(`names.${tag}.note`))}</p>` : "")
      + list(["names.public", seen.label], ["names.company", seen.company], ["names.asked", and(seen.asked)],
        ["names.first", fmtDay(seen.first)], ["names.last", fmtDay(seen.last)], ["names.calls", fmtInt(seen.calls)])
      + (x ? `<h3>${esc(t("names.now"))}</h3>` + list(["names.asked", and(x.asked)], ["tool", and(x.agents)],
        ["d.calls", fmtInt(x.calls)], ["fig.tokens", fmtTokens(x.tokens)], ["fig.cost", guess(money(x), guessed(ctx.d.by_model.find((m) => m.id === seen.model)))]) + plusNote(x) : "")
      + efforts + actions(["modelCalls", seen.model, "act.calls"]),
  };
}

function sessionSheet(ctx, val) {
  const [source, id] = val.split("\n");
  const x = ctx.d.by_session?.find((r) => r.id === id && r.source === source);
  if (!x) return null;
  return {
    title: x.label || x.agent,
    html: large(x) + list(["fig.cost", money(x)], ["fig.hit", fmtPct(x.hit_rate, 1)], ["d.calls", fmtInt(x.calls)],
      ["d.time", x.id && fmtClock(x.first)], ["d.span", x.duration_ms > 60000 && fmtSpan(x.duration_ms)]) + plusNote(x) + breakdown(x)
      + list(["d.model", listed(x.models)], ["tool", x.agent], ["machine", machineNames({ ...ctx, s: {} }, x.devices)], ["d.project", x.project_path || projectName(x.project_raw, x.project)])
      + (x.id ? actions(["sessionCalls", val, "act.calls"]) : ""),
  };
}

function callSheet(ctx, id) {
  const c = ctx.calls?.rows.find((r) => r.id === id);
  if (!c) return null;
  return {
    title: c.model_label,
    html: large(c) + list(["fig.cost", guess(callMoney(c), c.estimated)], ["fig.hit", fmtPct(c.hit_rate, 1)], ["d.calls", (c.kind === "day" || callsIn(c) > 1) && fmtInt(callsIn(c))],
      ["d.time", callTime(c)], ["d.duration", fmtSpan(c.duration_ms)], ["fig.first", fmtSpan(c.ttft_ms)], ["fig.speed", fmtSpeed(callSpeed(ctx, c))]) + (callWaits(ctx, c) ? `<p class="note">${esc(t("times.whole"))}</p>` : "") + breakdown(c)
      + list(["d.answered", c.exact], ["effort", c.effort], ["tool", c.agent], ["machine", machineNames({ ...ctx, s: {} }, [c.device])], ["d.session", c.session],
        ["d.project", projectName(c.project_raw, c.project)])
      + (ctx.s.session || !c.session_id ? "" : actions(["sessionCalls", `${c.source}\n${c.session_id}`, "act.session"])),
  };
}

/** What a sum leaves out. A price can be set one step further. */
function unpricedSheet(ctx, pick) {
  const models = (picked(ctx.d, pick)?.models || ctx.d.by_model).filter(lacksPrice);
  return models.length ? {
    title: t("cost.none"),
    html: ranks({ id: "unpriced", title: t("cost.none"), rows: models.map((m) => { const [text, unit] = tokenParts(m.unpriced); return rank({ act: "model", val: m.id, title: m.label, value: { text, unit }, name: t("fig.tokens") }); }) }),
  } : null;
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

const EVERY = [60, 180, 300, 600];

/** What was typed as whole seconds within the bounds of the server, or 0. */
export function secondsOf(text, { least, most }) {
  const typed = text.normalize("NFKC").trim();
  const n = /^\d+$/.test(typed) ? Number(typed) : 0;
  return n >= least && n <= most ? n : 0;
}

/** How often the numbers are to be new. The server keeps it, for everybody who looks. */
function refresh({ config, ui }) {
  if (!config?.refresh) return ""; // a server that does not know of it
  const { seconds, least, most } = config.refresh;
  const now = ui.every || seconds;
  const own = ui.own || !EVERY.includes(now);
  const bounds = { least, most };
  const wrong = ui.everyError || (ui.typed === null ? "" : t("refresh.wrong", bounds));
  return `<div data-key="refresh"><h3>${esc(t("refresh"))}</h3>
      ${segments({ act: "every", label: t("refresh"), cls: "many", on: own ? "" : String(now), options: [...EVERY.map((n) => [String(n), t("ago.min", { n: n / 60 }).replace(" ", "\u00a0")]), ["", t("refresh.own")]] })}
      ${own ? `<label class="seconds"><input data-change="seconds" inputmode="numeric" pattern="[0-9]*" autocomplete="off" enterkeyhint="done" aria-label="${esc(t("refresh"))}" aria-invalid="${!!wrong}" value="${esc(ui.typed ?? now)}"><span>${esc(t("refresh.unit"))}</span></label>` : ""}
      <p class="${wrong ? "error" : "note"}" data-every aria-live="polite">${esc(wrong || (own ? t("refresh.bounds", bounds) : t("refresh.note")))}</p></div>`;
}

function settingsSheet(ctx) {
  const { config } = ctx;
  const zone = (z) => (z.id === "system" ? t("tz.system") : getLang() === "zh" ? z.label : z.label_en);
  const known = new Set((config?.zones || []).map((z) => z.id));
  const zoned = ctx.ui.zone || config?.timezone;
  const option = (id, label) => `<option value="${esc(id)}"${id === zoned ? " selected" : ""}>${esc(label)}</option>`;
  return {
    title: t("settings"),
    html: machinePick(ctx) + choices("figures", figureName) + choices("parts", (id) => t("part." + id))
      + `<h3>${esc(t("shown.order"))}</h3>${segments({ act: "grouped", label: t("shown.order"), on: prefs.grouped ? "1" : "", options: [["1", t("shown.grouped")], ["", t("shown.flat")]] })}${colours()}${refresh(ctx)}
      <div class="fields">
      <label><span>${esc(t("lang"))}</span><select class="pick" data-change="lang">${Object.entries(LANGS).map(([id, { name }]) => `<option value="${id}" lang="${id}"${id === getLang() ? " selected" : ""}>${name}</option>`).join("")}</select></label>
      ${config ? `<label><span>${esc(t("tz"))}</span><select class="pick" data-change="tz">
        ${config.zones.map((z) => option(z.id, zone(z))).join("")}
        <optgroup label="${esc(t("tz.more"))}">${known.has(zoned) || config.all_zones.includes(zoned) ? "" : option(zoned, zoned)}${config.all_zones.filter((z) => !known.has(z)).map((z) => option(z, z.replaceAll("_", " "))).join("")}</optgroup>
      </select></label>` : ""}
      <p class="error" role="alert">${esc(ctx.ui.formError)}</p>
    </div>
    <button type="button" class="more" data-act="readable">${esc(t("readable"))}</button>
    <button type="button" class="more" data-act="forget">${esc(t("shown.reset"))}</button>
    ${inApp ? `<button type="button" class="more" data-act="app" data-val="settings">${esc(t("app.settings"))}</button>` : ""}`,
  };
}

const SHEETS = { name: nameSheet, session: sessionSheet, call: callSheet, limit: limitSheet, unpriced: unpricedSheet, settings: settingsSheet };

/** { title, html }, or null when what it was about is gone. */
export const sheetContent = (ctx) => (ctx.d || ctx.ui.sheet.kind === "settings" ? SHEETS[ctx.ui.sheet.kind](ctx, ctx.ui.sheet.val) : null);
