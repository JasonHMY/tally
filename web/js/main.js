/* Tally: state, address, loading, and what a tap does. */

import { inApp, inPanel, inPhone, tell } from "./app.js";
import { fetchCalls, fetchConfig, fetchNames, fetchOverview, fetchTools, modelName, saveModelPrice, saveRefresh, saveTimezone } from "./api.js";
import { press, showBrand } from "./brand.js";
import { fold } from "./buckets.js";
import { glide, patch, spring } from "./dom.js";
import { fly, inRow, inTitle } from "./flight.js";
import { flow } from "./flow.js";
import { choiceOf, companies, picked } from "./board.js";
import { esc, fmtClock, setZone, today } from "./format.js";
import { followLang, getLang, ready, setLang, startIn, t } from "./i18n.js";
import { icon } from "./icons.js";
import { colour, isSilent, machineName, machinesOf, segments } from "./parts.js";
import { COLOURED, forget, keep, prefs, reread } from "./prefs.js";
import { secondsOf, sheetContent } from "./sheets.js";
import { renderCache } from "./views/cache.js";
import { CALL_SORTS, CALLS_MAX, renderCalls } from "./views/calls.js";
import { renderLimits, renderMachines, renderModels, renderTools } from "./views/full.js";
import { renderModel } from "./views/model.js";
import { renderNames } from "./views/names.js";
import { renderReadable } from "./views/readable.js";
import { renderOverview } from "./views/overview.js";
import { projectName, renderSessions, SESSION_SORTS } from "./views/sessions.js";

const $ = (id) => document.getElementById(id);
/* In the order of their keys: 1 is the overview. */
const VIEWS = {
  overview: renderOverview, models: renderModels, sessions: renderSessions, cache: renderCache, calls: renderCalls,
  limits: renderLimits, machines: renderMachines, tools: renderTools, names: renderNames,
  readable: renderReadable, model: renderModel, company: renderModel,
};
const NAMES = { models: "view.names", names: "names.used", limits: "limits", machines: "part.machines", tools: "part.tools", readable: "readable" };
const PICKS = { model: "m:", company: "c:" }; // these are about one of them
/** What a page is called: as what it is about, or else by its kind. */
function nameOf({ view, pick }, d = latest?.data) {
  if (!PICKS[view]) return t(NAMES[view] || "view." + view);
  return (d && picked(d, pick)?.name) || called.get(pick)?.name || modelName(pick.slice(2));
}
const called = new Map(); // the names seen, and whose they are: one stays while a time without it is looked at
const OWN = ["sessions", "calls", "names", "readable"]; // these ask the server for more than the overview has
/* The panel keeps its controls in place and scrolls what is under them. */
const scroller = inPanel ? document.querySelector("main") : window;
const RANGES = ["today", "24h", "7d", "30d", "all", "custom"];
const DATE = /^\d{4}-\d{2}-\d{2}$/;
/** The 31st of February is written like a day, and is none. */
const isDay = (text) => DATE.test(text) && !Number.isNaN(Date.parse(text + "T00:00Z")) && shift(text, 0) === text;
const SORTS = { sessions: SESSION_SORTS, calls: CALL_SORTS }; // the pages with a list that is searched and sorted
const REFRESH_MS = 60_000; // where the server does not say how often
const RETRY_MS = 15_000;
const QUICK = ["today", "24h", "7d", "30d"]; // ready before they are asked for

/* What the address holds. A key at its default is left out of it. pick: "m:" a model or "c:" a company, on a page of its own. of: "cache" when it is looked at from there. */
const DEFAULTS = {
  view: "overview", range: "", pick: "", of: "", from: "", to: "", device: "", agent: "", model: "", project: "", session: "", session_source: "",
  tab: "sessions", sort: "", q: "",
};
const FILTERS = ["device", "agent", "model", "project", "session", "session_source"];

/* How often the numbers are to be new. every: picked, and not yet saved. own: in seconds of one's own; typed: those that cannot be saved. */
const UNPICKED = { every: 0, own: false, typed: null, everyError: "" };

let state = { ...DEFAULTS };
const ui = { bar: null, open: new Set(), shown: {}, sheet: null, formError: "", saving: false, zone: "", ...UNPICKED }; // zone: picked, and not yet saved
let config = null;
let failure = null;

/* Answers already seen, so going back to one shows it at once. */
const seen = new Map();
let latest = null; // { key, data }
let latestCalls = null; // { key, data }
let latestNames = null; // { key, data }
let knownTools = null; // the same whatever is looked at
let version = 0; // of the prices and the time zone. An answer asked for under an earlier one is not kept
let told = 0; // how many saves have ended: the settings asked for before one are not kept either

/* ------------------------------------------------------------- address */

function readAddress() {
  const params = new URLSearchParams(location.hash.slice(1));
  const next = Object.fromEntries(Object.entries(DEFAULTS).map(([key, value]) => [key, params.get(key) || value]));
  if (!Object.hasOwn(VIEWS, next.view)) next.view = "overview";
  // Until 2.8 a model was picked on the page of all of them.
  if (["overview", "models", "cache"].includes(next.view) && /^[mc]:./.test(next.pick)) Object.assign(next, { of: next.view === "cache" ? "cache" : "", view: next.pick[0] === "m" ? "model" : "company" });
  // An address can say anything. What does not belong to its page is left out, or two parts of the page could follow different things.
  if (PICKS[next.view] && !/^[mc]:./.test(next.pick)) next.view = "models";
  if (PICKS[next.view]) next.view = next.pick[0] === "m" ? "model" : "company";
  else next.pick = next.of = "";
  if (next.of !== "cache") next.of = "";
  if (next.tab !== "projects") next.tab = DEFAULTS.tab;
  if (!SORTS[next.view]?.includes(next.sort)) next.sort = "";
  if (!SORTS[next.view]) next.q = "";
  for (const key of ["from", "to"]) if (!isDay(next[key])) next[key] = "";
  if (next.from > next.to && next.to) [next.from, next.to] = [next.to, next.from];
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
  const place = places.get(hashOf(next)) || (at >= 0 && places.get(hashOf(trail()[at]))); // with another time it is still the same page
  go(next, { way: trail().slice(0, Math.max(0, at)) });
  returnTo(place);
}
const parent = () => trail().at(-1) || { view: { names: "models", readable: "tools", company: state.of || "models", model: state.of || "models" }[state.view] || "overview" };

function go(change, { replace = false, way } = {}) {
  const view = state.view;
  const asked = question();
  const left = { ...state };
  // What is in the box goes along with whatever is picked before it is asked for. On the way to another page it is dropped.
  if (typed !== null && !("q" in change) && (change.view ?? view) === view) change = { ...change, q: typed };
  dropTyped();
  state = { ...state, ...change };
  if (state.view !== view) Object.assign(state, { q: change.q ?? "", sort: change.sort ?? "", pick: change.pick ?? "", of: change.of ?? "" }), ui.formError = "";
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

function filterParams() {
  const params = { range: state.range };
  if (state.range === "custom") Object.assign(params, { from: state.from, to: state.to });
  for (const key of FILTERS) if (state[key]) params[key] = state[key];
  return params;
}

/** Whether the server cut off the list of sessions of what is looked at, or has not said yet: then only it can search all of them. */
function isCut() {
  const whole = seen.get(keyOf(filterParams()))?.data;
  return !whole?.by_session || whole.sessions_truncated;
}

/* The words and the order go to the server only then: all of a list that came complete is searched and sorted here, at once.
   A server up to 2.9.1 takes no notice of them, and its list is searched and sorted here as well. */
function finding() {
  if (state.view !== "sessions") return null;
  const q = state.q.trim(), sort = SESSION_SORTS.includes(state.sort) ? state.sort : "tokens";
  return (q || sort !== "tokens") && isCut() ? { q, sort } : null;
}

const overviewParams = () => ({ ...filterParams(), ...finding() });

function callsParams() {
  const params = filterParams();
  const sort = CALL_SORTS.includes(state.sort) ? state.sort : "time";
  return { ...params, q: state.q.trim(), sort, limit: Math.min(CALLS_MAX, ui.shown.calls || 50) };
}

const keyOf = (params) => JSON.stringify(params);

let running = null;
let timer = null;
let loaded = 0; // when the last answers came, or did not

const pause = () => (config?.refresh ? config.refresh.page * 1000 : REFRESH_MS);

/** The next time, by what is picked now. */
function schedule() {
  clearTimeout(timer);
  if (running) return; // it comes after these answers
  const wait = failure ? Math.min(RETRY_MS, pause()) : pause();
  timer = setTimeout(() => document.hidden || load(), Math.max(0, loaded + wait - performance.now()));
}

function know(data) {
  config = data;
  setZone(data.timezone, data);
}

let learning = null;

/** The settings of the server. Another device can change them at any time. */
function learn() {
  const asked = told;
  const mine = (learning ??= fetchConfig().then(async (data) => { await startIn(data.lang); if (asked === told) know(data); }).finally(() => { if (learning === mine) learning = null; }));
  return mine;
}

/** Somebody comes back to the page. Nobody waits for this: until then the settings there are go on. */
const recheck = () => config && learn().then(() => { render(); schedule(); }, () => { /* the next time */ });

async function load() {
  running?.abort();
  const mine = (running = new AbortController());
  clearTimeout(timer);
  const params = overviewParams();
  const key = keyOf(params);
  const at = performance.now();
  const asked = version;
  const saved = told;
  const current = (put) => (data) => { if (asked === version && !mine.signal.aborted) put(data); }; // one that was called off can have been on its way already
  const jobs = [ready];
  // More calls, or others of the same days: what stands around them is known.
  if (state.view !== "calls" || !(at - seen.get(key)?.at < Math.min(REFRESH_MS, pause()))) jobs.push(fetchOverview({ ...params, lists: state.view === "sessions" ? 1 : 0 }, mine.signal).then(current((data) => {
    const old = seen.get(key)?.data;
    if (!data.by_session && old?.by_session) for (const list of ["by_session", "by_project", "sessions_truncated"]) data[list] = old[list];
    seen.delete(key);
    seen.set(key, (latest = { key, data, at }));
    if (seen.size > 8) seen.delete(seen.keys().next().value);
    // Another device may pick how often. Not by what was asked for before a choice of this page's own, or while one is on its way.
    if (data.refresh && config && saved === told && !ui.every) config = { ...config, refresh: data.refresh };
    setZone(data.timezone?.id, config);
  })));
  if (state.view === "calls") {
    const query = callsParams();
    jobs.push(fetchCalls(query, mine.signal).then(current((data) => { latestCalls = { key: keyOf(query), data }; })));
  }
  if (state.view === "names") jobs.push(fetchNames(params, mine.signal).then(current((data) => { latestNames = { key, data }; })));
  if (state.view === "readable") jobs.push(fetchTools(mine.signal).then((data) => { knownTools = data; }));
  if (!config) jobs.push(learn());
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
  loaded = performance.now();
  render();
  schedule();
  // The list of sessions turned out to be cut off, or whole again: what is asked for is another question now.
  if (!failure && keyOf(overviewParams()) !== key) return load();
  if (!failure && !ahead) ahead = loadAhead();
}

/* A long stretch of time takes the server seconds the first time: have the others ready before they are tapped. */
let ahead = null;

async function loadAhead() {
  for (const range of QUICK) {
    const params = { ...filterParams(), range };
    const key = keyOf(params);
    if (state.range === "custom" || seen.has(key)) continue;
    const asked = version;
    const data = await fetchOverview({ ...params, lists: 0 }).catch(() => null);
    if (!data) return;
    if (asked === version && !seen.has(key)) seen.set(key, { key, data });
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
    finds: !!finding(), // then what another question was answered with is not searched or sorted here meanwhile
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
  patch($("back"), state.view === "overview" ? "" : `<button type="button" class="pill" data-act="back" data-val="${esc(parent().view)}">${icon("back")}<span>${esc(nameOf(parent()))}</span></button>`);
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
  const tabs = state.view !== "sessions" ? "" : segments({ act: "tab", label: t("view.sessions"), on: state.tab === "projects" ? "projects" : "sessions", options: ["sessions", "projects"].map((id) => [id, t(id)]) });
  return `<div class="search">${tabs}<input type="search" data-own data-search enterkeyhint="search" autocomplete="off" spellcheck="false" placeholder="${esc(t("search.sessions"))}" aria-label="${esc(t("search.sessions"))}">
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
let shownPick = ""; // the id of the model or company it was about

/** calm: only the chart has changed, so nothing on the page has another place. */
function render(calm = false) {
  if (!getLang()) return;
  const ctx = context();
  document.documentElement.lang = getLang();
  tell(getLang());
  document.title = state.view === "overview" ? "Tally" : `${nameOf(state)} – Tally`;
  for (const m of ctx.d?.by_model || []) called.set("m:" + m.id, { name: m.label, company: m.provider });
  for (const c of ctx.d ? companies(ctx.d) : []) called.set("c:" + c.id, { name: c.name, company: c.id });
  const title = $("title"), fresh = drawn !== state.view || shownPick !== state.pick.slice(2);
  if (fresh && shownPick) delete ui["price:" + shownPick]; // seen, and left
  const moves = fresh && drawn && spring();
  const [was, came] = [drawn, state.view].map((view) => (view in PICKS ? view : "")); // the page about one thing that is left, and that is opened
  const pair = (row, own) => row && { ...row, dot: row.dot || (was && came && own?.dot) }; // on the page of a company the dot of its models is in the title
  const left = moves && { title: was && inTitle(title) };
  if (moves && came) left.row = pair(inRow($("view"), came, state.pick.slice(2)), left.title);
  patch(title, `${came ? `<i class="dot" style="--c:${colour(called.get(state.pick)?.company)}"></i>` : ""}<span>${esc(nameOf(state))}</span>`);
  title.className = state.view === "overview" ? "sr" : "";
  renderBar(ctx);
  if (inPhone) tell({ view: { models: "names", model: "names", company: "names", sessions: "sessions", names: "names", cache: "cache", calls: "calls" }[state.view] || "overview", names: [...$("nav").children].map((tab) => t("view." + tab.dataset.val)) });
  patch($("banner"), banner(ctx));
  patch($("chips"), chips(ctx));
  const searching = state.view === "sessions" || state.view === "calls";
  patch($("search"), searching ? searchRow() : "");
  const input = $("search").querySelector("input");
  if (input && input !== document.activeElement) input.value = typed ?? state.q;
  const view = $("view");
  const waiting = !failure && (!ctx.exact || (state.view === "calls" && !ctx.callsExact) || (state.view === "names" && !ctx.namesExact) || (state.view === "readable" && !ctx.tools));
  view.setAttribute("aria-busy", waiting);
  glide(view, () => patch(view, ctx.d ? VIEWS[state.view](ctx) : ctx.skeleton), fresh || calm);
  flow(view, fresh);
  if (moves) {
    view.animate([{ opacity: 0 }, { opacity: 1 }], { duration: moves.duration * 0.5, easing: "ease-out" }); // another page
    const back = shownPick;
    if (left.row) requestAnimationFrame(() => fly(left.row, inTitle(title), true)); // once the page has been scrolled to where it is read
    else if (left.title) requestAnimationFrame(() => fly(left.title, pair(inRow(view, was, back), came && inTitle(title)), false));
  }
  // What was pressed is gone with its page: go on at the top of this one, or where the last one was opened from.
  if (fresh && drawn && [document.body, $("title")].includes(document.activeElement)) ((view.querySelector(`[data-act="view"][data-val="${drawn}"]`) || [...view.querySelectorAll(`[data-act="${drawn}"]`)].find((x) => x.dataset.val === shownPick)) || $("title")).focus({ preventScroll: true });
  drawn = state.view;
  shownPick = state.pick.slice(2);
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
  Object.assign(ui, { sheet: { kind, val }, formError: "", saving: false, ...UNPICKED, every: ui.every });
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
sheet.addEventListener("cancel", () => { ui.sheet = null; }); // Escape: what was typed is saved while it closes, and drawing that would open it again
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
  by: (val) => {
    const view = choiceOf(state);
    keep({ by: { ...prefs.by, [view]: val }, ...(view === "overview" ? {} : { flipped: { ...prefs.flipped, [view]: false } }) });
    render();
  },
  flip: () => {
    const view = choiceOf(state);
    keep({ flipped: { ...prefs.flipped, [view]: !prefs.flipped[view] } });
    render();
  },
  sort: (val, el) => {
    const same = el.matches(".sorted"); // the column asked for can be switched off, and the first one stand in for it
    keep({ sort: { ...prefs.sort, [state.view]: val }, flipped: { ...prefs.flipped, [state.view]: same && !prefs.flipped[state.view] } });
    render();
  },
  fold: (val) => (ui.open.delete(val) || ui.open.add(val), render()),
  grouped: (val) => (keep({ grouped: !!val }), render()),
  every: (val, el) => {
    ui.own = !val;
    if (val) return void saveEvery(Number(val));
    ui.everyError = "";
    render();
    if (!el.matches(":focus-visible")) sheet.querySelector('[data-change="seconds"]')?.select(); // not on the way along the row by the arrow keys
  },
  forget: () => (forget(), paint(), render()),
  official: () => (keep({ colours: {} }), paint(), render()),
  tab: (val) => go({ tab: val }),
  project: (val) => go({ project: val, tab: "sessions", q: "" }),
  searchCalls: () => go({ view: "calls", q: typed ?? state.q }),
  model: (val) => (closeSheet(), go({ view: "model", pick: "m:" + val, of: choiceOf(state) === "cache" ? "cache" : "" })),
  company: (val) => go({ view: "company", pick: "c:" + val, of: choiceOf(state) === "cache" ? "cache" : "" }),
  unpriced: (val) => openSheet("unpriced", val),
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

let line = Promise.resolve(); // one save after the other: the server keeps what comes last

/** where: the error of what is saved. `counts`: the numbers are others afterwards. */
async function save(work, where = "formError", counts = true) {
  Object.assign(ui, { saving: true, [where]: "" });
  render();
  const mine = line.then(work);
  const last = (line = mine.catch(() => {}));
  try {
    const data = await mine;
    told++;
    learning = null;
    if (data?.zones) know(data); // the settings as they are now
    if (counts) {
      version++;
      seen.clear();
      for (const old of [latest, latestCalls, latestNames]) if (old) old.key = ""; // still drawn, but as what is being replaced
    }
    ui[where] = "";
    return true;
  } catch (error) {
    ui[where] = t("saveFailed", { msg: error.status ? error.message : t("down") });
    counts = true;
    return false;
  } finally {
    if (line === last) Object.assign(ui, { saving: false, zone: "", every: 0 });
    render();
    if (counts) load();
    else schedule();
  }
}

/** Another one picked meanwhile makes this one needless. */
async function saveEvery(seconds) {
  Object.assign(ui, { every: seconds, typed: null });
  if (await save(() => ui.every === seconds && saveRefresh(seconds), "everyError", false)) return;
  recheck(); // it may have been saved all the same
  const field = sheet.querySelector('[data-change="seconds"]');
  if (field && !ui.every) field.value = config.refresh.seconds; // it can have the focus still, and is left alone then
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
  tz: (val) => {
    ui.zone = val;
    save(() => ui.zone === val && saveTimezone(val)); // another one picked meanwhile makes this one needless
  },
  seconds: (val) => {
    const seconds = secondsOf(val, config.refresh);
    ui.own = true;
    if (seconds && seconds !== (ui.every || config.refresh.seconds)) return void saveEvery(seconds);
    Object.assign(ui, { typed: seconds ? null : val, everyError: "" });
    render();
  },
  from: (val) => DATE.test(val) && go({ from: val, to: val > state.to ? val : state.to }),
  to: (val) => DATE.test(val) && go({ to: val, from: val < state.from ? val : state.from }),
};

const shift = (day, n) => new Date(Date.parse(day + "T00:00Z") + n * 86400000).toISOString().slice(0, 10);

document.addEventListener("change", (event) => {
  const { change } = event.target.dataset;
  if (change) CHANGES[change](event.target.value, event.target);
});

let typing = null;
let typed = null; // what is in the search box and not yet asked for
function dropTyped() {
  clearTimeout(typing);
  typed = null;
}
document.addEventListener("input", (event) => {
  if (event.target.dataset.change === "seconds" && ui.typed !== null && secondsOf(event.target.value, config.refresh)) ui.typed = null, render(); // put right
  if (event.target.type === "color") paint({ ...prefs.colours, [event.target.dataset.company]: event.target.value }); // while it is being picked
  if (!event.target.matches("[data-search]") || event.isComposing) return;
  clearTimeout(typing);
  typed = event.target.value;
  // Only the question waits, longer for what the server searches than for what is searched here.
  typing = setTimeout(() => go({ q: typed }, { replace: true }), state.view === "calls" || isCut() ? 300 : 80);
});
document.addEventListener("focusin", (event) => { if (event.target.dataset?.change === "seconds") ui.own = true; }); // it stays there, whatever is picked elsewhere meanwhile
document.addEventListener("focusout", (event) => event.target.type === "color" && paint()); // looked at, and not taken
document.addEventListener("compositionend", (event) => event.target.dispatchEvent(new InputEvent("input", { bubbles: true })));

document.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const { model } = form.dataset;
  if (state.view !== "model" || state.pick !== "m:" + model) return; // never for another one than the page is about
  // All four prices go, so that a hub of before 2.8 takes none of them for 0, and `kept` names those nobody typed: left
  // as they were shown, or empty. An empty one of a model without a price goes as the input.
  const sent = {}, kept = [];
  for (const [name, value] of new FormData(form)) {
    const input = form.elements[name], typed = value !== "" && value !== input.defaultValue;
    sent[name] = typed ? value : input.dataset.was ?? sent.input;
    if (!typed) kept.push(name);
  }
  if (await save(() => saveModelPrice({ model, ...sent, kept }), "price:" + model)) {
    form.reset?.(); // shown anew from what the server says now
    form.closest("details").open = false;
  }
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
  if (event.key === "Enter" && el.dataset.change === "seconds" && !event.isComposing) return CHANGES.seconds(el.value); // also what was typed before, once more
  if (event.isComposing || event.metaKey || event.ctrlKey || event.altKey || sheet.open) return;
  if (el.matches("input, select, textarea")) {
    if (event.key === "Escape" && el.matches("[data-search]") && el.value) {
      el.value = "";
      go({ q: "" }, { replace: true });
    }
    return;
  }
  const view = Object.keys(VIEWS)[Number(event.key) - 1];
  if (view && !PICKS[view]) ACTIONS.view(view);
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
  dropTyped();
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
document.addEventListener("visibilitychange", () => { if (!document.hidden) { follow(); load(); recheck(); } });
addEventListener("focus", recheck); // two windows beside each other are never hidden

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
