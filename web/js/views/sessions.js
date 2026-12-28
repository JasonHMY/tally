/* Tally: which conversations, and which projects, used the most. */

import { esc, fmtClock, fmtDay } from "../format.js";
import { t } from "../i18n.js";
import { card, empty, facts, machineNames, money, num, paged, row, share, usage } from "../parts.js";

export const projectName = (id, label) => (id === "-" ? t("project.none") : label);
export const SESSION_SORTS = ["tokens", "last", "cost"];

function tabs(ctx) {
  return { html: `<div class="tabs" role="radiogroup" aria-label="${esc(t("view.sessions"))}">${["sessions", "projects"].map((id) => {
    const on = ctx.s.tab === id;
    return `<button type="button" role="radio" aria-checked="${on}" tabindex="${on ? 0 : -1}" data-act="tab" data-val="${id}">${esc(t(id))}</button>`;
  }).join("")}</div>` };
}

export function renderSessions(ctx) {
  const { d, s } = ctx;
  if (!d.totals.tokens) return empty(ctx);
  if (!d.by_session) return ctx.skeleton; // the other views load without the lists
  const q = s.q.trim().toLowerCase();
  const has = (...texts) => !q || texts.join(" ").toLowerCase().includes(q);
  const by = SESSION_SORTS.includes(s.sort) ? s.sort : "tokens";
  const sorted = (rows) => [...rows].sort((a, b) => b[by] - a[by]);
  const byCost = by === "cost";
  const heads = [{ word: t(byCost ? "fig.tokens" : "fig.cost"), cls: "wide" }, t(byCost ? "fig.cost" : "fig.tokens")];
  // On a phone there is room for one number beside a title: the one the list is sorted by.
  const cells = (x, models, under) => {
    const cost = (more) => num(money(ctx, x, models), more);
    return byCost ? [usage(x.tokens, { cls: "wide" }), cost({ under })] : [cost({ cls: "wide" }), usage(x.tokens, { under })];
  };

  if (s.tab === "projects") {
    const models = (p) => [...new Set(d.by_agent.filter((a) => p.agents.includes(a.id)).flatMap((a) => a.models))];
    const list = paged(ctx, "projects", sorted(d.by_project).filter((p) => has(projectName(p.id, p.label), p.project_path)).map((p) => row({
      act: "project", val: p.id, title: projectName(p.id, p.label), sub: facts([p.agents.slice(0, 3).join(", ")]),
      cells: cells(p, models(p), share(p.tokens, d.totals.tokens)),
    })), 20);
    return list.rows.length || !q ? card({ id: "projects", cls: "titles", title: tabs(ctx), heads, ...list }) : empty(ctx, true);
  }
  const list = paged(ctx, "sessions", sorted(d.by_session).filter((x) => has(x.label, x.project, x.agent, ...x.models)).map((x) => row({
    act: "sessionInfo", val: `${x.source}\n${x.id}`, title: x.label || x.agent,
    sub: facts([x.project_raw === "-" ? "" : x.project, s.agent || !x.label ? "" : x.agent], machineNames(ctx, x.devices)),
    cells: cells(x, x.models, (x.id ? fmtClock : fmtDay)(x.last)),
  })), 20);
  const capped = d.sessions_truncated && list.after === "" ? `<p class="note">${esc(t("sessions.capped", { n: d.by_session.length.toLocaleString("en-US") }))}</p>` : "";
  if (!list.rows.length) return empty(ctx, true);
  return card({ id: "sessions", cls: "titles", title: tabs(ctx), heads, rows: list.rows, after: list.after + capped });
}
