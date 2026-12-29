/* Tally: which conversations, and which projects, used the most. */

import { isUsed } from "../figures.js";
import { esc, fmtClock, fmtDay, fmtInt } from "../format.js";
import { listed, t } from "../i18n.js";
import { card, empty, facts, link, machineNames, money, num, paged, row, share, usage } from "../parts.js";

export const projectName = (id, label) => (id === "-" ? t("project.none") : label);
export const SESSION_SORTS = ["tokens", "last", "cost"];

/* The next step where there are fewer sessions. */
const SHORTER = { all: "30d", "30d": "7d", "7d": "24h", "24h": "today" };

/** The server stops after a thousand. A server that searches says how many matched; with one up to 2.9.1 the largest
    thousand came, and what is looked for can be among the others. */
function capped({ d, s }, q) {
  if (!d.sessions_truncated) return "";
  const range = SHORTER[s.range];
  const n = fmtInt(d.by_session.length);
  return `<p class="note">${[esc(d.sessions_matched === undefined ? t(q ? "sessions.searched" : "sessions.capped", { n }) : t("sessions.first", { n, total: fmtInt(d.sessions_matched) })),
    range && link("range", range, t("act.shorter", { range: t("range." + range) })), link("searchCalls", "", t("act.searchCalls"))].filter(Boolean).join(" ")}</p>`;
}

export function renderSessions(ctx) {
  const { d, s } = ctx;
  if (!isUsed(d.totals)) return empty(ctx);
  if (!d.by_session) return ctx.skeleton; // the other views load without the lists
  const q = s.q.trim().toLowerCase();
  // Not what a server has searched and sorted, and not what answered an earlier question while it is at this one.
  const here = d.sessions_matched === undefined && (ctx.exact || !ctx.finds);
  const has = (...texts) => !here || !q || texts.join(" ").toLowerCase().includes(q);
  const by = SESSION_SORTS.includes(s.sort) ? s.sort : "tokens";
  const sorted = (rows) => (here ? [...rows].sort((a, b) => b[by] - a[by]) : rows);
  const byCost = by === "cost";
  const heads = [{ word: t(byCost ? "fig.tokens" : "fig.cost"), cls: "wide" }, t(byCost ? "fig.cost" : "fig.tokens")];
  // On a phone there is room for one number beside a title: the one the list is sorted by.
  const cells = (x, under) => {
    const cost = (more) => num(money(x), { name: t("fig.cost"), ...more });
    return byCost ? [usage(x.tokens, { cls: "wide" }), cost({ under })] : [cost({ cls: "wide" }), usage(x.tokens, { under })];
  };
  const none = (id, note = "") => card({ id, cls: "titles bare", title: t(id), body: `${note}<p class="empty">${esc(t(q ? "empty.search" : "empty"))}</p>` });

  if (s.tab === "projects") {
    const list = paged(ctx, "projects", sorted(d.by_project).filter((p) => has(projectName(p.id, p.label), p.project_path)).map((p) => row({
      act: "project", val: p.id, title: projectName(p.id, p.label), sub: facts([listed(p.agents.slice(0, 3))]),
      cells: cells(p, share(p.tokens, d.totals.tokens)),
    })), 20);
    return list.rows.length ? card({ id: "projects", cls: "titles bare", title: t("projects"), heads, ...list }) : none("projects");
  }
  const list = paged(ctx, "sessions", sorted(d.by_session).filter((x) => has(x.label, projectName(x.project_raw, x.project), x.project_path, x.agent, ...x.models)).map((x) => row({
    act: "sessionInfo", val: `${x.source}\n${x.id}`, title: x.label || x.agent,
    sub: facts([x.project_raw === "-" ? "" : x.project, s.agent || !x.label ? "" : x.agent], machineNames(ctx, x.devices)),
    cells: cells(x, (x.id ? fmtClock : fmtDay)(x.last)),
  })), 20);
  const note = capped(ctx, here ? q : "");
  if (!list.rows.length) return none("sessions", note);
  return card({ id: "sessions", cls: "titles bare", title: t("sessions"), heads, body: `${note}<ul class="rows">${list.rows.join("")}</ul>`, after: list.after });
}
