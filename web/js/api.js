/* Tally: the requests this page makes, and words for what an answer has no name for. */

import { ready, t } from "./i18n.js";

const TIMEOUT_MS = 25000;

/** One signal for both. AbortSignal.any is missing before Safari 17.4. */
function either(a, b) {
  if (AbortSignal.any) return AbortSignal.any([a, b]);
  const both = new AbortController();
  for (const x of [a, b]) {
    if (x.aborted) both.abort(x.reason);
    x.addEventListener("abort", () => both.abort(x.reason), { once: true });
  }
  return both.signal;
}

async function request(path, { params, body, signal } = {}) {
  const url = new URL(path, location.origin);
  for (const [key, value] of Object.entries(params || {})) {
    if (value !== undefined && value !== null && value !== "") url.searchParams.set(key, String(value));
  }
  const timeout = AbortSignal.timeout(TIMEOUT_MS);
  const init = { cache: "no-cache", signal: signal ? either(signal, timeout) : timeout };
  if (body) Object.assign(init, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const response = await fetch(url, init);
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw Object.assign(new Error(detail.error || `HTTP ${response.status}`), { status: response.status });
  }
  return response.json();
}

/* Calls whose log names no model count for this one. Its id stays; what is shown for it are words. */
export const UNNAMED = "unknown";
export const modelName = (name) => (name === UNNAMED ? t("model.unnamed") : name);
const companyName = (name) => (name === UNNAMED ? t("company.other") : name);

/** The words are found when they are drawn: the language can change under an answer. */
function say(row, key, words = modelName) {
  const name = row[key];
  if (name === UNNAMED) Object.defineProperty(row, key, { get: () => words(name), enumerable: true });
}

/** No price can be set for what has no name: `nameless` is how much of `unpriced` that is. */
export function named(answer) {
  for (const m of answer.by_model || []) {
    if (m.id === UNNAMED) m.nameless = m.unpriced;
    say(m, "label");
    m.providers.forEach((_, i) => say(m.providers, i, companyName));
  }
  for (const x of answer.by_agent || []) if (x.models.every((name) => name === UNNAMED)) x.nameless = x.unpriced;
  for (const x of answer.by_session || []) x.models.forEach((_, i) => say(x.models, i));
  for (const m of answer.focus_options?.models || []) say(m, "label");
  for (const call of answer.rows || []) for (const key of ["model_label", "exact"]) say(call, key);
  for (const x of [...(answer.names || []), ...(answer.seen || [])]) {
    x.title = x.id;
    say(x, "title");
    say(x, "label");
    say(x, "company", companyName);
  }
  return answer;
}

/** With words to look for go the ones this page shows where there is no name, in its language: those are found too. */
export async function fetchOverview(params, signal) {
  if (params.q) {
    await ready; // as for the calls below
    params = { ...params, unnamed: t("model.unnamed"), noproject: t("project.none") };
  }
  return named(await request("/api/overview", { params, signal }));
}
export async function fetchCalls({ q, ...params }, signal) {
  if (q) await ready; // the first question can be put before the words are there
  return named(await request("/api/calls", { params: { ...params, q: q && q.toLowerCase() === modelName(UNNAMED).toLowerCase() ? UNNAMED : q }, signal }));
}
export const fetchNames = (params, signal) => request("/api/names", { params, signal }).then(named);
export const fetchTools = (signal) => request("/api/tools", { signal });
export const fetchConfig = () => request("/api/config");
export const saveTimezone = (timezone) => request("/api/config", { body: { timezone } });
export const saveRefresh = (refresh) => request("/api/config", { body: { refresh } });
export const saveModelPrice = (payload) => request("/api/prices", { body: payload });
