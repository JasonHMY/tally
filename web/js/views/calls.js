/* Tally: the single calls, newest first. */

import { FIGURES, waitsInSpeed } from "../figures.js";
import { esc, fmtClock, fmtCost, fmtDay, fmtInt, spanParts } from "../format.js";
import { t } from "../i18n.js";
import { card, empty, facts, machineNames, moreButton, num, row, usage, waitsNote } from "../parts.js";

export const CALL_SORTS = ["time", "tokens", "cost", "duration"];
export const CALLS_MAX = 500;

export function callMoney(call) {
  return !call.priced ? t("cost.none") : call.cost ? fmtCost(call.cost) : t("cost.free");
}

/** With the waiting in it only for models that never say when the first output came: it is not to be compared with the others. */
export function callSpeed(ctx, call) {
  const model = ctx.d?.by_model.find((m) => m.id === call.model);
  return call.decode_tps || (model && !waitsInSpeed(model) ? 0 : call.tps);
}

export const callWaits = (ctx, call) => !call.decode_tps && !!callSpeed(ctx, call);

/** How many calls one record stands for: a server tool sends a day as one. */
export const callsIn = (call) => call.calls ?? 1;
export const callTime = (call) => (call.kind === "day" ? fmtDay : fmtClock)(call.time);

const KINDS = ["compaction", "day", "session", "memory"];
const kindText = (c) => (c.kind === "turn" ? "" : t(KINDS.includes(c.kind) ? "kind." + c.kind : "kind.other") + (callsIn(c) > 1 ? ` ${t("count.calls", { n: fmtInt(callsIn(c)) })}` : ""));

function took(c) {
  const [text, unit] = spanParts(c.duration_ms);
  return num(text, { name: t("d.duration"), unit, under: callTime(c) });
}

export function renderCalls(ctx) {
  const { calls, s } = ctx;
  if (!calls) return ctx.skeleton;
  if (!calls.rows.length) return empty(ctx, !!s.q.trim());
  // On a phone there is room for one number beside a title: the one the list is sorted by.
  const byCost = s.sort === "cost";
  const cost = (c, more) => num(callMoney(c), { name: t("fig.cost"), ...more });
  const rows = calls.rows.map((c) => row({
    key: c.id, act: "call", val: c.id, title: c.model_label,
    sub: facts([kindText(c), s.session ? "" : c.session, s.agent ? "" : c.agent], machineNames(ctx, [c.device])),
    cells: [
      ...(byCost ? [usage(c.tokens, { cls: "wide" }), cost(c, { under: callTime(c) })] : [cost(c, { cls: "wide" }), s.sort === "duration" ? took(c) : usage(c.tokens, { under: callTime(c) })]),
      ...[["speed", callSpeed(ctx, c)], ["first", c.ttft_ms]].map(([id, n]) => {
        const [text, unit] = n ? FIGURES[id].show(n) : ["", ""];
        return num(text, { name: t("fig." + id), unit, cls: id === "speed" && callWaits(ctx, c) ? "waits wider" : "wider" });
      }),
    ],
  }));
  const left = calls.total - rows.length;
  const after = left <= 0 ? "" : rows.length >= CALLS_MAX
    ? `<p class="note">${esc(t("calls.capped", { n: CALLS_MAX }))}</p>`
    : moreButton("calls", rows.length + 50, Math.min(50, left), left);
  const waits = waitsNote(rows.join(""), "", "wider"); // with the column it is about
  return card({
    id: "calls", cls: "calls titles", title: t(calls.totals.calls === 1 ? "count.call" : "count.calls", { n: fmtInt(calls.totals.calls) }), rows, after: waits + after,
    heads: [{ word: t(byCost ? "fig.tokens" : "fig.cost"), cls: "wide" }, t(byCost ? "fig.cost" : s.sort === "duration" ? "d.duration" : "fig.tokens"),
      ...["fig.speed", "fig.first"].map((word) => ({ word: t(word), cls: "wider" }))],
  });
}
