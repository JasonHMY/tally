/* Tally: how much each model was used, what that would have cost, how fast it was. */

import { board } from "../board.js";
import { empty } from "../parts.js";
import { shown } from "../prefs.js";

export const renderOverview = (ctx) => (ctx.d.totals.tokens ? board(ctx, "overview", shown("figures"), shown("parts")) : empty(ctx));
