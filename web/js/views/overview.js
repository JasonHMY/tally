/* Tally: how much was used in all, when, and by which company. Everything else is one step further: a company opens where it
   stands, and the rows at the end lead to the full pages. */

import { board, cells, companies, figureOf, tables } from "../board.js";
import { isUsed, order, sumOf } from "../figures.js";
import { fmtInt, fmtPct } from "../format.js";
import { t } from "../i18n.js";
import { limitsShort } from "../limits.js";
import { colour, empty, isSilent, machineName, machinesOf, num, plain, row, waitsNote } from "../parts.js";
import { shown } from "../prefs.js";

const MOST = 4; // companies
const MODELS = 6; // of a company that is opened

/** The first ones, and the others behind one row, which is not worth it for a single one. */
const split = (all, most) => (all.length > most + 1 ? [all.slice(0, most), all.slice(most)] : [all, []]);

/** One number for each: the figure picked over the chart, which also says their order. */
function companiesCard(ctx, by) {
  const { open } = ctx.ui;
  const best = order(by, false);
  const line = (x) => row({ act: "fold", cells: x.sum ? cells([by], x.sum) : [], ...x });
  const model = (m) => row({ act: "model", val: m.id, title: m.label, cells: cells([by], m), cls: "under-company" });
  const company = (c) => {
    const key = "in:" + c.id;
    if (!open.has(key)) return line({ ...c, val: key, open: false });
    const [first, rest] = split(c.models.map((m) => ({ m, sum: m })).sort(best).map((x) => x.m), MODELS);
    const all = open.has("all:" + c.id);
    return line({ ...c, val: key, open: true }) + [...first, ...(all ? rest : [])].map(model).join("")
      + (rest.length ? line({ val: "all:" + c.id, title: all ? t("less") : t("models.more", { n: rest.length }), open: all, cls: "under-company fewer" }) : "");
  };
  const all = companies(ctx.d).map((c) => ({ ...c, title: c.name, dot: colour(c.id), sum: sumOf(c.models) })).sort(best);
  const [first, rest] = split(all, MOST);
  const others = rest.length ? line({ val: "others", title: t("companies.more", { n: rest.length }), dot: colour("other"), sum: sumOf(rest.flatMap((c) => c.models)), open: open.has("others") }) : "";
  return plain({ id: "companies", title: t("names.company"), rows: [...first.map(company), others, ...(open.has("others") ? rest.map(company) : [])], note: (html) => waitsNote(html, by) });
}

/** Where the full pages are, each with what can be said of it in a word. parts: what is on this page already. */
function moreCard(ctx, parts) {
  const { d } = ctx;
  const has = (part) => parts.includes(part);
  const limits = limitsShort(ctx);
  const machines = machinesOf(d).filter((m) => m.id);
  const silent = machines.find(isSilent);
  const used = isUsed(d.totals);
  const line = (view, word, value = "", cls = "") => row({ act: "view", val: view, title: t(word), cells: value ? [num(value, { cls })] : [], cls: "leads" });
  return plain({ id: "more", title: t("range.more"), rows: [
    limits && !has("limits") ? line("limits", "limits", limits.text, limits.warn ? "warn" : "") : "",
    line(has("models") ? "names" : "models", "view.names"),
    line("sessions", "view.sessions"),
    line("cache", "view.cache", used && d.totals.tokens ? fmtPct(d.totals.hit_rate, 1) : ""),
    line("calls", "view.calls", used ? fmtInt(d.totals.calls) : ""),
    machines.length > 1 && !has("machines") ? line("machines", "part.machines", silent ? machineName(silent) : "", "warn") : "",
    d.by_agent.length > 1 && !has("tools") ? line("tools", "part.tools") : "",
  ] });
}

export function renderOverview(ctx) {
  const [figures, parts] = [shown("figures"), shown("parts")];
  const more = moreCard(ctx, parts);
  if (!isUsed(ctx.d.totals)) return empty(ctx) + tables(ctx, "overview", figures, parts.filter((x) => x === "limits" || x === "machines")) + more;
  return board(ctx, figures, parts, parts.includes("models") ? "" : companiesCard(ctx, figureOf("overview", figures))) + more;
}
