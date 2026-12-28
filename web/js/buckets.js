/* Tally: the stretches of time a chart is made of. */

/** Days are put together into weeks or months when there are more than a finger can tell apart. */
export function fold({ unit, buckets }) {
  if (unit === "hour" || buckets.length <= 62) return { unit, bars: buckets.map((b) => ({ key: b.key, last: b.key, buckets: [b] })) };
  const by = buckets.length <= 400 ? "week" : "month";
  const bars = [];
  for (const b of buckets) {
    const at = bars.at(-1);
    const fresh = !at || (by === "month" ? at.key.slice(0, 7) !== b.key.slice(0, 7) : new Date(b.key + "T00:00Z").getUTCDay() === 1);
    if (fresh) bars.push({ key: b.key, last: b.key, buckets: [b] });
    else {
      at.last = b.key;
      at.buckets.push(b);
    }
  }
  return { unit: by, bars };
}
