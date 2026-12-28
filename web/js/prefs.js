/* Tally: what this device shows and in what order. Kept in this browser only: a phone and a desktop want different things. */

const KEY = "tally.shown.v1";

const START = {
  range: "24h",
  figures: ["cost", "tokens", "speed", "first", "calls", "hit", "output"],
  figuresOn: ["cost", "tokens", "speed", "first"],
  parts: ["chart", "limits", "models", "machines", "tools"],
  partsOn: ["chart", "limits", "models"],
  grouped: true,
  by: { overview: "cost", cache: "hit" }, // the figure the chart draws
  sort: { overview: "cost", cache: "read" },
  flipped: { overview: false, cache: false }, // worst first instead of best first
  colours: {}, // of the companies that are not to have their own
};

/** The companies with a colour. Those without one share a grey. */
export const COLOURED = ["anthropic", "openai", "google", "xai"];

const known = (list, all) => (Array.isArray(list) ? all.filter((x) => list.includes(x)) : null);

function read() {
  let kept = {};
  try {
    kept = JSON.parse(localStorage.getItem(KEY)) || {};
  } catch { /* first visit, or private mode */ }
  const prefs = structuredClone(START);
  for (const name of ["figures", "parts"]) {
    const all = START[name];
    const old = known(kept[name], all);
    if (!old) continue;
    // What did not exist yet when this was kept comes in where it starts, and switched on if it starts so.
    const order = kept[name].filter((x) => all.includes(x));
    const fresh = all.filter((x) => !old.includes(x));
    for (const x of fresh) order.splice(all.indexOf(x), 0, x);
    // The chart hangs under the figures, so it has no place of its own in the order.
    prefs[name] = [...new Set([...(name === "parts" ? ["chart"] : []), ...order])];
    const on = known(kept[name + "On"], all);
    if (on?.length) prefs[name + "On"] = [...on, ...fresh.filter((x) => START[name + "On"].includes(x))];
  }
  if (typeof kept.range === "string") prefs.range = kept.range;
  if (typeof kept.grouped === "boolean") prefs.grouped = kept.grouped;
  for (const name of ["by", "sort", "flipped"]) Object.assign(prefs[name], kept[name]);
  for (const id of [...COLOURED, "other"]) if (/^#[0-9a-f]{6}$/i.test(kept.colours?.[id])) prefs.colours[id] = kept.colours[id];
  return prefs;
}

export const prefs = read();

export function keep(change) {
  Object.assign(prefs, change);
  try { localStorage.setItem(KEY, JSON.stringify(prefs)); } catch { /* not remembered, still shown */ }
}

/** What was picked in another window of the same browser. Says whether that was anything new. */
export function reread() {
  try {
    if ((localStorage.getItem(KEY) ?? JSON.stringify(prefs)) === JSON.stringify(prefs)) return false;
  } catch { return false; }
  Object.assign(prefs, read());
  return true;
}

/** Back to how it came. The time picked stays. */
export const forget = () => keep({ ...structuredClone(START), range: prefs.range });

/** The names of a list that are switched on, in the order they were put in. */
export const shown = (name) => prefs[name].filter((x) => prefs[name + "On"].includes(x));
