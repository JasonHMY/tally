/* Tally: state, address, loading, and what a tap does. */

import { inApp, inPanel, inPhone, tell } from "./app.js";
import { fetchCalls, fetchConfig, fetchNames, fetchOverview, fetchTools, modelName, saveModelPrice, saveTimezone } from "./api.js";
import { press, showBrand } from "./brand.js";
import { fold } from "./buckets.js";
import { glide, patch, spring } from "./dom.js";
import { flow } from "./flow.js";
import { esc, fmtClock, setZone, today } from "./format.js";
import { followLang, getLang, ready, setLang, startIn, t } from "./i18n.js";
import { icon } from "./icons.js";
import { isSilent, machineName, machinesOf } from "./parts.js";
import { COLOURED, forget, keep, prefs, reread } from "./prefs.js";
import { sheetContent } from "./sheets.js";
import { renderCache } from "./views/cache.js";
import { CALL_SORTS, CALLS_MAX, renderCalls } from "./views/calls.js";
import { renderLimits, renderMachines, renderModels, renderTools } from "./views/full.js";
import { renderNames } from "./views/names.js";
import { renderReadable } from "./views/readable.js";
import { renderOverview } from "./views/overview.js";
import { projectName, renderSessions, SESSION_SORTS } from "./views/sessions.js";

const $ = (id) => document.getElementById(id);
/* In the order of their keys: 1 is the overview. */
const VIEWS = {
  overview: renderOverview, models: renderModels, sessions: renderSessions, cache: renderCache, calls: renderCalls,
  limits: renderLimits, machines: renderMachines, tools: renderTools, names: renderNames,
  readable: renderReadable,
};
const NAMES = { models: "view.names", names: "names.used", limits: "limits", machines: "part.machines", tools: "part.tools", readable: "readable" };
const nameOf = (view) => t(NAMES[view] || "view." + view);
const OWN = ["sessions", "calls", "names", "readable"]; // these ask the server for more than the overview has
/* The panel keeps its controls in place and scrolls what is under them. */
const scroller = inPanel ? document.querySelector("main") : window;
const RANGES = ["today", "24h", "7d", "30d", "all", "custom"];
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const REFRESH_MS = 60_000;
const RETRY_MS = 15_000;
const QUICK = ["today", "24h", "7d", "30d"]; // ready before they are asked for

/* What the address holds. A key at its default is left out of it. pick: "m:" a model or "c:" a company, looked at alone. */
const DEFAULTS = {
  view: "overview", range: "", pick: "", from: "", to: "", device: "", agent: "", model: "", project: "", session: "", session_source: "",
  tab: "sessions", sort: "", q: "",
};
const FILTERS = ["device", "agent", "model", "project", "session", "session_source"];

let state = { ...DEFAULTS };
const ui = { bar: null, open: new Set(), shown: {}, sheet: null, formError: "", saving: false };
let config = null;
let failure = null;

/* Answers already seen, so going back to one shows it at once. */
const seen = new Map();
let latest = null; // { key, data }
let latestCalls = null; // { key, data }
let latestNames = null; // { key, data }
let knownTools = null; // the same whatever is looked at

/* ------------------------------------------------------------- address */

function readAddress() {
  const params = new URLSearchParams(location.hash.slice(1));
  const next = Object.fromEntries(Object.entries(DEFAULTS).map(([key, value]) => [key, params.get(key) || value]));
  if (!VIEWS[next.view]) next.view = "overview";
  for (const key of ["from", "to"]) if (!DATE.test(next[key])) next[key] = "";
  if (next.range === "custom" ? !next.from || !next.to : !RANGES.includes(next.range)) next.range = QUICK.includes(prefs.range) || prefs.range === "all" ? prefs.range : "24h";
  return next;
}

function hashOf(at) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(at)) if (value !== DEFAULTS[key]) params.set(key, value);
  if (at.range !== "custom") ["from", "to"].forEach((key) => params.delete(key));
  return "#" + params;
}

/* The pages that led to this one, the overview first, each as it was left. `near`: the last of them is one step back in the browser. */
const trail = () => history.state?.trail || [];
const places = new Map(); // how far down each address was, and how many rows it showed
let leaving = false;
const topOf = () => (inPanel ? scroller.scrollTop : scrollY);

function returnTo(place) {
  ui.shown = place?.shown || {};
  render();
  scroller.scrollTo(0, place?.top || 0);
}

function writeAddress(replace, way = { trail: trail(), near: false }) {
  const hash = hashOf(state);
  if (hash !== (location.hash || "#")) history[replace ? "replaceState" : "pushState"](replace ? history.state : way, "", hash);
}

/** Back to the page this one was opened from. The time, the machine and the tool stay as they are now, what was only picked for this page goes. */
function goBack(view) {
  const at = trail().findIndex((x) => x.view === view);
  const { range, from, to, device, agent } = state;
  const next = { ...(at < 0 ? { ...DEFAULTS, view } : trail()[at]), range, from, to, device, agent };
  if (history.state?.near && at === trail().length - 1 && at >= 0 && hashOf(next) === hashOf(trail()[at])) {
    if (!leaving) history.back();
    leaving = true; // pressed twice, it would lead one page too far
    return;
  }
  const place = places.get(hashOf(next));
  go(next, { way: trail().slice(0, Math.max(0, at)) });
  returnTo(place);
}
const parent = () => trail().at(-1)?.view || { names: "models", readable: "tools" }[state.view] || "overview";

function go(change, { replace = false, way } = {}) {
  const view = state.view;
  const asked = question();
  const left = { ...state };
  state = { ...state, ...change };
  if (state.view !== view) Object.assign(state, { q: change.q ?? "", sort: change.sort ?? "" });
  if (state.view !== view || FILTERS.some((key) => key in change) || "range" in change || "q" in change || "sort" in change) ui.shown = {};
  if (state.view === view) writeAddress(replace);
  else {
    const been = trail().findIndex((x) => x.view === state.view);
    writeAddress(replace, { trail: way || (state.view === "overview" ? [] : been < 0 ? [...trail(), left] : trail().slice(0, been)), near: !way && been < 0 && state.view !== "overview" });
  }
  const other = question() !== asked;
  if (other) ui.bar = null;
  render();
  if (state.view !== view) scroller.scrollTo(0, 0);
  if (other) load();
}

/** All that the server is asked for. A change of anything else is only drawn. */
const question = () => (OWN.includes(state.view) ? state.view : "") + keyOf(state.view === "calls" ? callsParams() : overviewParams());

/* ------------------------------------------------------------- loading */

function overviewParams() {
  const params = { range: state.range };
  if (state.range === "custom") Object.assign(params, { from: state.from, to: state.to });
  for (const key of FILTERS) if (state[key]) params[key] = state[key];
  return params;
}

function callsParams() {
  const params = overviewParams();
  const sort = CALL_SORTS.includes(state.sort) ? state.sort : "time";
  return { ...params, q: state.q.trim(), sort, limit: Math.min(CALLS_MAX, ui.shown.calls || 50) };
}

const keyOf = (params) => JSON.stringify(params);

let running = null;
let timer = null;

async function load() {
  running?.abort();
  const mine = (running = new AbortController());
  clearTimeout(timer);
  const params = overviewParams();
  const key = keyOf(params);
  const at = Date.now();
  const jobs = [ready];
  // More calls, or others of the same days: what stands around them is known.
  if (state.view !== "calls" || !(at - seen.get(key)?.at < REFRESH_MS)) jobs.push(fetchOverview({ ...params, lists: state.view === "sessions" ? 1 : 0 }, mine.signal).then((data) => {
    const old = seen.get(key)?.data;
    if (!data.by_session && old?.by_session) for (const list of ["by_session", "by_project", "sessions_truncated"]) data[list] = old[list];
    seen.delete(key);
    seen.set(key, (latest = { key, data, at }));
    if (seen.size > 8) seen.delete(seen.keys().next().value);
    setZone(data.timezone?.id, config);
  }));
  if (state.view === "calls") {
    const query = callsParams();
    jobs.push(fetchCalls(query, mine.signal).then((data) => { latestCalls = { key: keyOf(query), data }; }));
  }
  if (state.view === "names") jobs.push(fetchNames(params, mine.signal).then((data) => { latestNames = { key, data }; }));
  if (state.view === "readable") jobs.push(fetchTools(mine.signal).then((data) => { knownTools = data; }));
  if (!config) jobs.push(fetchConfig().then(async (data) => { await startIn(data.lang); config = data; setZone(data.timezone, data); }));
  try {
    await Promise.all(jobs);
    failure = null;
  } catch (error) {
    if (mine.signal.aborted) return;
    mine.abort();
    failure = error;
  }
  if (mine !== running) return;
  running = null;
  render();
  timer = setTimeout(() => document.hidden || load(), failure ? RETRY_MS : REFRESH_MS);
  if (!failure && !ahead) ahead = loadAhead();
}

/* A long stretch of time takes the server seconds the first time: have the others ready before they are tapped. */
let ahead = null;

async function loadAhead() {
  for (const range of QUICK) {
    const params = { ...overviewParams(), range };
    const key = keyOf(params);
    if (state.range === "custom" || seen.has(key)) continue;
    const data = await fetchOverview({ ...params, lists: 0 }).catch(() => null);
    if (!data) return;
    if (!seen.has(key)) seen.set(key, { key, data });
  }
}

/* ------------------------------------------------------------- drawing */

const skeleton = () => `<div data-key="skeleton" class="skeleton" role="status" aria-label="${esc(t("loading"))}"><i></i><i></i>${state.view === "overview" ? "<i></i>" : ""}</div>`;

function context() {
  const key = keyOf(overviewParams());
  // What was there before stays while the next answer comes. When none comes it would only pass for one.
  const answer = seen.get(key) || (failure && latest?.key !== key ? null : latest);
  const query = state.view === "calls" ? keyOf(callsParams()) : "";
  return {
    s: state, ui, config, skeleton: failure ? "" : skeleton(), width: $("view").clientWidth,
    d: answer?.data,
    exact: answer?.key === key,
    calls: failure && latestCalls?.key !== query ? null : latestCalls?.data,
    callsExact: latestCalls?.key === query,
    names: failure && latestNames?.key !== key ? null : latestNames?.data,
    namesExact: latestNames?.key === key,
    tools: knownTools,
  };
}

const options = (rows, value) => rows.map(([id, label]) => `<option value="${esc(id)}"${id === value ? " selected" : ""}>${esc(label)}</option>`).join("");

function renderBar(ctx) {
  const max = today();
  const machine = state.device && machinesOf(ctx.d).find((m) => m.id === state.device);
  const silent = machinesOf(ctx.d).some((m) => m.id && isSilent(m));
  const timed = !["limits", "readable"].includes(state.view); // these are so now, whatever time is looked at
  patch($("back"), state.view === "overview" ? "" : `<button type="button" class="pill" data-act="back" data-val="${parent()}">${icon("back")}<span>${esc(nameOf(parent()))}</span></button>`);
  patch($("filters"), `
    ${state.device ? `<button type="button" class="chip" data-act="device" data-val="${esc(state.device)}" aria-label="${esc(t("filter.clear", { name: machine ? machineName(machine) : state.device }))}"><span>${esc(machine ? machineName(machine) : state.device)}</span>${icon("close")}</button>` : ""}
    <span>${timed ? `<select class="pick" data-change="range" aria-label="${esc(t("range"))}">${options(RANGES.map((id) => [id, t("range." + id)]), state.range)}</select>` : ""}
    ${inPanel ? `<button type="button" class="gear" data-act="app" data-val="open" aria-label="${esc(t("app.open"))}">${icon("open")}</button>` : ""}
    <button type="button" class="gear${silent ? " alert" : ""}" data-act="settings" aria-haspopup="dialog" aria-label="${esc(t("settings"))}">${icon("settings")}</button></span>`);
  patch($("dates"), timed && state.range === "custom" ? `<label>${esc(t("range.from"))}<input type="date" data-change="from" max="${esc(max)}" value="${esc(state.from)}"></label><label>${esc(t("range.to"))}<input type="date" data-change="to" max="${esc(max)}" value="${esc(state.to)}"></label>` : "");
}

/* A model, tool, project or session picked further down. The machine and the time show in their own controls. */
function chips(ctx) {
  const labels = {
    agent: state.agent,
    model: ctx.d?.focus_options.models.find((m) => m.id === state.model)?.label || modelName(state.model),
    project: projectName(state.project, state.project.split(/[\\/]/).filter(Boolean).at(-1) || state.project),
    session: ctx.d?.active_filters.find((f) => f.kind === "session" && f.id === state.session)?.label
      || ctx.d?.by_session?.find((x) => x.id === state.session)?.label || state.session.slice(0, 8),
  };
  return Object.entries(labels).filter(([kind]) => state[kind]).map(([kind, label]) =>
    `<button type="button" class="chip" data-act="unfilter" data-val="${kind}" aria-label="${esc(t("filter.clear", { name: label }))}"><span>${esc(label)}</span>${icon("close")}</button>`).join("");
}

function searchRow() {
  const sorts = state.view === "calls" ? CALL_SORTS : SESSION_SORTS;
  return `<div class="search"><input type="search" data-own data-search enterkeyhint="search" autocomplete="off" spellcheck="false" placeholder="${esc(t("search.sessions"))}" aria-label="${esc(t("search.sessions"))}">
    <select class="pick" data-change="sort" aria-label="${esc(t("sort"))}">${options(sorts.map((id) => [id, t("sort." + id)]), sorts.includes(state.sort) ? state.sort : sorts[0])}</select></div>`;
}

function banner(ctx) {
  if (!failure) return inApp && config?.demo ? `<div class="banner calm"><p>${esc(t("demo"))}</p><button type="button" class="btn" data-act="app" data-val="mine">${esc(t("demo.mine"))}</button></div>` : "";
  const text = failure.status ? t("error", { msg: failure.message }) : ctx.d ? t("down.old", { time: fmtClock(ctx.d.generated_at) }) : t("down");
  return `<div class="banner" role="alert"><p>${esc(text)}</p><button type="button" class="btn" data-act="retry">${esc(t("retry"))}</button></div>`;
}

/** The companies in the colours picked for them, or else in their own. The app's widgets take the same ones. */
function paint(colours = prefs.colours) {
  for (const id of [...COLOURED, "other"]) document.documentElement.style.setProperty(`--company-${id}`, colours[id] || "");
  if (colours === prefs.colours) tell({ colours });
}

let drawn = "";

/** calm: only the chart has changed, so nothing on the page has another place. */
function render(calm = false) {
  if (!getLang()) return;
  const ctx = context();
  document.documentElement.lang = getLang();
  tell(getLang());
  document.title = state.view === "overview" ? "Tally" : `${nameOf(state.view)} – Tally`;
  $("title").textContent = nameOf(state.view);
  renderBar(ctx);
  if (inPhone) tell({ view: { models: "names", sessions: "sessions", names: "names", cache: "cache", calls: "calls" }[state.view] || "overview", names: [...$("nav").children].map((tab) => t("view." + tab.dataset.val)) });
  patch($("banner"), banner(ctx));
  patch($("chips"), chips(ctx));
  const searching = state.view === "sessions" || state.view === "calls";
  patch($("search"), searching ? searchRow() : "");
  const input = $("search").querySelector("input");
  if (input && input !== document.activeElement) input.value = state.q;
  const view = $("view");
  const waiting = !failure && (!ctx.exact || (state.view === "calls" && !ctx.callsExact) || (state.view === "names" && !ctx.namesExact) || (state.view === "readable" && !ctx.tools));
  view.setAttribute("aria-busy", waiting);
  const fresh = drawn !== state.view;
  glide(view, () => patch(view, ctx.d ? VIEWS[state.view](ctx) : ctx.skeleton), fresh || calm);
  flow(view, fresh);
  // What was pressed is gone with its page: go on at the top of this one, or where the last one was opened from.
  if (fresh && drawn && [document.body, $("title")].includes(document.activeElement)) (view.querySelector(`[data-act="view"][data-val="${drawn}"]`) || $("title")).focus({ preventScroll: true });
  drawn = state.view;
  renderSheet(ctx);
}

/* ------------------------------------------------------------- the sheet */

const sheet = $("sheet");

function renderSheet(ctx) {
  if (!ui.sheet || sheet.querySelector(".dragged")) return;
  const content = sheetContent(ctx);
  if (!content) return closeSheet();
  patch(sheet, `<header><h2 id="sheet-title" tabindex="-1" autofocus>${esc(content.title)}</h2><button type="button" class="gear" data-act="close" aria-label="${esc(t("close"))}">${icon("close")}</button></header>${content.html}`);
  sheet.classList.toggle("beside", ui.sheet.kind === "settings");
  if (!sheet.open) {
    sheet.scrollTop = 0;
    sheet.showModal();
    if (inPanel || inPhone) tell("covered");
  }
}

function openSheet(kind, val = "") {
  Object.assign(ui, { sheet: { kind, val }, formError: "", saving: false });
  sheet.replaceChildren();
  renderSheet(context());
}

function closeSheet() {
  ui.sheet = null; // now, not at the close event: a render in between would open it again
  if (sheet.open) sheet.close();
}

sheet.addEventListener("close", () => {
  if (sheet.open) return;
  ui.sheet = null;
  paint();
  if (inPanel || inPhone) tell("clear");
});
sheet.addEventListener("click", (event) => { if (event.target === sheet) closeSheet(); });

/* ------------------------------------------------------------- taps and keys */

const toggle = (key) => (val) => go({ [key]: state[key] === val ? "" : val });

const ACTIONS = {
  app: tell,
  home: () => (press($("brand")), state.view === "overview" ? ACTIONS.view("overview") : goBack("overview")),
  back: goBack,
  view: (val) => (val === state.view ? scroller.scrollTo({ top: 0 }) : go({ view: val })),
  device: toggle("device"),
  agent: toggle("agent"),
  range: (val) => (keep({ range: val }), go({ range: val })),
  pick: (val) => go({ pick: val === state.pick ? "" : val }, { replace: true }),
  by: (val) => (keep({ by: { ...prefs.by, [state.view]: val } }), render()),
  sort: (val, el) => {
    const same = el.matches(".sorted"); // the column asked for can be switched off, and the first one stand in for it
    keep({ sort: { ...prefs.sort, [state.view]: val }, flipped: { ...prefs.flipped, [state.view]: same && !prefs.flipped[state.view] } });
    render();
  },
  fold: (val) => (ui.open.delete(val) || ui.open.add(val), render()),
  grouped: (val) => (keep({ grouped: !!val }), render()),
  forget: () => (forget(), paint(), render()),
  official: () => (keep({ colours: {} }), paint(), render()),
  tab: (val) => go({ tab: val }),
  project: (val) => go({ project: val, tab: "sessions" }),
  model: (val) => openSheet("model", val),
  sessionInfo: (val) => openSheet("session", val),
  call: (val) => openSheet("call", val),
  limit: (val) => openSheet("limit", val),
  settings: () => openSheet("settings"),
  close: closeSheet,
  retry: load,
  clear: () => go(Object.fromEntries(FILTERS.map((key) => [key, ""]))),
  unfilter: (kind) => go(kind === "session" ? { session: "", session_source: "" } : { [kind]: "" }),
  readable: () => (closeSheet(), ACTIONS.view("readable")),
  name: (val) => openSheet("name", val),
  modelNames: (val) => (closeSheet(), go({ model: val, view: "names" })),
  modelCalls: (val) => (closeSheet(), go({ model: val, view: "calls" })),
  sessionCalls: (val) => {
    const [session_source, session] = val.split("\n");
    closeSheet();
    go({ session, session_source, view: "calls" });
  },
  more: (val) => {
    const [id, n] = val.split(":");
    ui.shown[id] = Number(n);
    render();
    if (id === "calls") load();
  },
};

document.addEventListener("click", (event) => {
  const el = event.target.closest("[data-act]");
  if (el) ACTIONS[el.dataset.act](el.dataset.val, el);
});

async function save(work) {
  Object.assign(ui, { saving: true, formError: "" });
  render();
  try {
    await work();
    seen.clear();
    config = null;
    return true;
  } catch (error) {
    ui.formError = t("saveFailed", { msg: error.status ? error.message : t("down") });
    return false;
  } finally {
    ui.saving = false;
    render();
    load();
  }
}

const CHANGES = {
  range: (val) => (val === "custom" ? go({ range: val, from: state.from || shift(today(), -6), to: state.to || today() }) : ACTIONS.range(val)),
  device: (val) => go({ device: val }),
  shown: (val, input) => {
    const [name, id] = val.split(":");
    keep({ [name + "On"]: input.checked ? [...prefs[name + "On"], id] : prefs[name + "On"].filter((x) => x !== id) });
    render();
  },
  colour: (val, input) => (keep({ colours: { ...prefs.colours, [input.dataset.company]: val } }), paint(), render()),
  sort: (val) => go({ sort: val }),
  lang: async (val) => { await setLang(val).catch(() => { ui.formError = t("down"); }); render(); },
  tz: (val) => save(() => saveTimezone(val)),
  from: (val) => DATE.test(val) && go({ from: val, to: val > state.to ? val : state.to }),
  to: (val) => DATE.test(val) && go({ to: val, from: val < state.from ? val : state.from }),
};

const shift = (day, n) => new Date(Date.parse(day + "T00:00Z") + n * 86400000).toISOString().slice(0, 10);

document.addEventListener("change", (event) => {
  const { change } = event.target.dataset;
  if (change) CHANGES[change](event.target.value, event.target);
});

let typing = null;
document.addEventListener("input", (event) => {
  if (event.target.type === "color") paint({ ...prefs.colours, [event.target.dataset.company]: event.target.value }); // while it is being picked
  if (!event.target.matches("[data-search]") || event.isComposing) return;
  clearTimeout(typing);
  typing = setTimeout(() => go({ q: event.target.value }, { replace: true }), state.view === "calls" ? 300 : 80);
});
document.addEventListener("focusout", (event) => event.target.type === "color" && paint()); // looked at, and not taken
document.addEventListener("compositionend", (event) => event.target.dispatchEvent(new InputEvent("input", { bubbles: true })));

document.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const fields = Object.fromEntries(new FormData(form));
  if (await save(() => saveModelPrice({ model: form.dataset.model, ...fields }))) form.closest("details").open = false;
});

/* One finger along the chart picks a bar; up and down still scrolls the page. */
function pickBar(at) {
  const { bars } = fold(context().d);
  const { key } = bars[Math.max(0, Math.min(bars.length - 1, at))];
  if (key === ui.bar) return;
  ui.bar = key;
  render(true);
}

function dropBar() {
  if (ui.bar) ui.bar = null, render(true);
}

function pointAt(event) {
  const chart = event.target.closest("[data-trend]");
  if (!chart) return event.type === "pointerdown" && dropBar();
  const box = chart.getBoundingClientRect();
  const left = Number(chart.dataset.left);
  pickBar(Math.floor(((event.clientX - box.left - left) / (box.width - left)) * (Number(chart.getAttribute("aria-valuemax")) + 1)));
}
document.addEventListener("pointerdown", pointAt);
document.addEventListener("pointermove", pointAt);
document.addEventListener("pointerout", (event) => {
  const chart = event.target.closest("[data-trend]");
  if (chart && event.pointerType === "mouse" && !chart.contains(event.relatedTarget)) dropBar();
});
document.addEventListener("focusout", (event) => event.target.matches("[data-trend]") && dropBar());

/* The handle of a choice drags its row; the others make room. The order counts when it is let go. */
const orderOf = (list) => keep({ [list.dataset.choices]: [...list.children].map((x) => x.dataset.key) });

function beside(item, below) {
  const next = below ? item.nextElementSibling : item.previousElementSibling;
  return next?.querySelector("[data-grip]") ? next : null;
}

document.addEventListener("pointerdown", (event) => {
  const grip = event.target.closest("[data-grip]");
  if (!grip || event.button) return;
  const item = grip.closest("li");
  const list = item.parentElement;
  let from = event.clientY;
  item.classList.add("dragged");
  const move = (ev) => {
    if (ev.pointerId !== event.pointerId) return;
    const next = beside(item, ev.clientY > from);
    if (next && Math.abs(ev.clientY - from) > next.offsetHeight * 0.6) {
      const step = next.offsetHeight * Math.sign(ev.clientY - from);
      // The row dragged stays in the document, so the pointer is not lost: the other one moves past it.
      glide(list, () => (step > 0 ? item.before(next) : item.after(next)));
      from += step;
    }
    item.style.transform = `translateY(${ev.clientY - from}px)`;
  };
  const drop = (ev) => {
    if (ev.pointerId !== event.pointerId) return;
    removeEventListener("pointermove", move);
    for (const type of ["pointerup", "pointercancel"]) removeEventListener(type, drop);
    item.classList.remove("dragged");
    const at = item.style.transform;
    item.style.transform = "";
    if (at && spring()) item.animate([{ transform: at }, { transform: "none" }], spring());
    if (ev.type === "pointerup") orderOf(list);
    render();
  };
  addEventListener("pointermove", move);
  for (const type of ["pointerup", "pointercancel"]) addEventListener(type, drop);
});

document.addEventListener("keydown", (event) => {
  const el = event.target;
  const step = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 }[event.key];
  if (el.matches("[data-trend]")) {
    const to = { Home: 0, End: Number(el.getAttribute("aria-valuemax")) }[event.key] ?? (step && Number(el.getAttribute("aria-valuenow")) + step);
    if (event.key === "Escape") return dropBar();
    if (to === undefined) return;
    event.preventDefault();
    return pickBar(to);
  }
  if (el.matches("[data-grip]") && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
    event.preventDefault();
    const item = el.closest("li");
    const [list, id] = [item.parentElement, item.dataset.key];
    const next = beside(item, event.key === "ArrowDown");
    if (!next) return;
    glide(list, () => (event.key === "ArrowUp" ? next.before(item) : next.after(item)));
    orderOf(list);
    render();
    return list.querySelector(`[data-key="${id}"] [data-grip]`).focus();
  }
  if (el.matches("[role=radio]") && step) {
    event.preventDefault();
    const all = [...el.parentElement.querySelectorAll("[role=radio]")];
    const next = all[(all.indexOf(el) + (event.key === "ArrowUp" || event.key === "ArrowLeft" ? -1 : 1) + all.length) % all.length];
    next.focus();
    return next.click();
  }
  if (event.isComposing || event.metaKey || event.ctrlKey || event.altKey || sheet.open) return;
  if (el.matches("input, select, textarea")) {
    if (event.key === "Escape" && el.matches("[data-search]") && el.value) {
      el.value = "";
      go({ q: "" }, { replace: true });
    }
    return;
  }
  const view = Object.keys(VIEWS)[Number(event.key) - 1];
  if (view) ACTIONS.view(view);
  if (event.key === "/") {
    event.preventDefault();
    if (!$("search").firstElementChild) go({ view: "sessions" });
    $("search").querySelector("input").focus();
  }
});

/* The way back leads to the same place of a page. */
history.scrollRestoration = "manual";
(inPanel ? scroller : document).addEventListener("scroll", () => { if (drawn === state.view) places.set(hashOf(state), { top: topOf(), shown: ui.shown }); }, { passive: true });
addEventListener("popstate", () => {
  state = readAddress();
  leaving = false;
  ui.bar = null;
  closeSheet();
  returnTo(places.get(hashOf(state)));
  load();
});
addEventListener("online", load);
addEventListener("touchstart", () => {}, { passive: true }); // without it Safari on a phone shows nothing as pressed
const follow = async () => {
  const other = reread();
  if (other) paint();
  if (await followLang() || other) render();
};
addEventListener("storage", follow);
document.addEventListener("visibilitychange", () => { if (!document.hidden) { follow(); load(); } });

let width = 0;
new ResizeObserver(([{ contentRect }]) => {
  if (contentRect.width === width) return;
  width = contentRect.width;
  render();
}).observe(document.querySelector("main"));

state = readAddress();
writeAddress(true);
paint();
showBrand($("brand"));
load();
ready.then(() => render());
