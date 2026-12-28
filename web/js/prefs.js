/* Tally: what this device shows and in what order. Kept in this browser only: a phone and a desktop want different things. */

const KEY = "tally.shown.v1";

const START = {
  range: "24h",
  figures: ["cost", "tokens", "speed", "first", "calls", "hit", "output"],
  figuresOn: ["cost", "tokens", "speed", "first"],
  parts: ["chart", "models", "machines", "tools"],
  partsOn: ["chart", "models"],
  grouped: true,
  by: { overview: "cost", cache: "hit" }, // the figure the chart draws
  sort: { overview: "cost", cache: "read" },
  flipped: { overview: false, cache: false }, // worst first instead of best first
};

const known = (list, all) => (Array.isArray(list) ? all.filter((x) => list.includes(x)) : null);

function read() {
  let kept = {};
  try {
    kept = JSON.parse(localStorage.getItem(KEY)) || {};
  } catch { /* first visit, or private mode */ }
  const prefs = structuredClone(START);
  for (const name of ["figures", "parts"]) {
    const all = START[name];
    // The chart hangs under the figures, so it has no place of its own in the order.
    const first = name === "parts" ? ["chart"] : [];
    if (Array.isArray(kept[name])) prefs[name] = [...new Set([...first, ...kept[name].filter((x) => all.includes(x)), ...all])];
    const on = known(kept[name + "On"], all);
    if (on?.length) prefs[name + "On"] = on;
  }
  if (typeof kept.range === "string") prefs.range = kept.range;
  if (typeof kept.grouped === "boolean") prefs.grouped = kept.grouped;
  for (const name of ["by", "sort", "flipped"]) Object.assign(prefs[name], kept[name]);
  return prefs;
}

export const prefs = read();

export function keep(change) {
  Object.assign(prefs, change);
  try { localStorage.setItem(KEY, JSON.stringify(prefs)); } catch { /* not remembered, still shown */ }
}

/** Back to how it came. The time picked stays. */
export const forget = () => keep({ ...structuredClone(START), range: prefs.range });

/** The names of a list that are switched on, in the order they were put in. */
export const shown = (name) => prefs[name].filter((x) => prefs[name + "On"].includes(x));
