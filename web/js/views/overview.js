/* Tally: how much each model was used, what that would have cost, how fast it was. */

import { board } from "../board.js";
import { isUsed } from "../figures.js";
import { limitsCard } from "../limits.js";
import { empty } from "../parts.js";
import { shown } from "../prefs.js";

export const renderOverview = (ctx) => (isUsed(ctx.d.totals) ? board(ctx, "overview", shown("figures"), shown("parts")) : empty(ctx) + (shown("parts").includes("limits") ? limitsCard(ctx) : ""));
