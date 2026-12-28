/* Tally: the requests this page makes. */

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

export const fetchOverview = (params, signal) => request("/api/overview", { params, signal });
export const fetchCalls = (params, signal) => request("/api/calls", { params, signal });
export const fetchNames = (params, signal) => request("/api/names", { params, signal });
export const fetchConfig = () => request("/api/config");
export const saveTimezone = (timezone) => request("/api/config", { body: { timezone } });
export const saveModelPrice = (payload) => request("/api/prices", { body: payload });
