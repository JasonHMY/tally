/* Tally: numbers, money, time, each as the language and the region write them. */

import { getLang, getLocale, LANGS, t } from "./i18n.js";

const NB = "\u00a0";
/** least: decimals shown even when they are 0. */
export const group = (n, digits = 0, least = 0, more) => n.toLocaleString(getLocale(), { maximumFractionDigits: digits, minimumFractionDigits: least, ...more });

/** A number and its unit, which never part: 1.2 亿, 1,3 s. No room in 1.2B, 40/s and 1.2억, and in English nowhere. */
export const join = (n, unit) => n + (unit && !/^([%/]|[KMB]$)/.test(unit) && !["en", "ja", "ko"].includes(getLang()) ? NB : "") + unit;

export const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

/** Tokens as [number, unit]: 1.2 亿, 3,450 万 in Chinese; 120M, 1.2B in English. East Asia counts in 10,000s. */
export function tokenParts(value) {
  const n = Number(value) || 0;
  const { units } = LANGS[getLang()];
  const steps = units ? [[1e8, units[0]], [1e4, units[1]]] : [[1e9, "B"], [1e6, "M"], [1e3, "K"]];
  for (const [i, [size, unit]] of steps.entries()) {
    // 99,999,999 rounds to 1 亿, not to 10,000 万.
    const limit = i ? steps[i - 1][0] / size : Infinity;
    const scaled = n / size;
    const digits = Number(scaled.toFixed(1)) < (size === 1e8 ? 1000 : 100) ? 1 : 0;
    const rounded = Number(scaled.toFixed(digits));
    if (scaled < 1) continue;
    return rounded < limit ? [group(rounded, digits, digits), unit] : [group(1, 1, 1), steps[i - 1][1]];
  }
  return [group(Math.round(n)), ""];
}

export const fmtTokens = (value) => join(...tokenParts(value));

export const fmtInt = (n) => group(Math.round(Number(n) || 0));

const dollars = (n, digits, least) => group(n, digits, least, { style: "currency", currency: "USD", currencyDisplay: "narrowSymbol" });
const percent = (ratio, digits) => group(ratio, digits, digits, { style: "percent" });

export function fmtCost(value) {
  const n = Number(value) || 0;
  if (n > 0 && n < 0.01) return "<" + dollars(0.01, 2, 2);
  return n >= 100 ? dollars(n, 0, 0) : dollars(n, 2, 2);
}

/** What a million tokens cost: $4, $0.20 and $0.075, never $0.2. */
export const fmtRate = (n) => dollars(n, 6, Number.isInteger(+(+n).toFixed(6)) ? 0 : 2);

export function fmtPct(value, digits = 0) {
  const ratio = Number(value) || 0;
  const least = 1 / 10 ** (digits + 2);
  if (ratio > 0 && ratio < least) return "<" + percent(least, digits);
  // Never 100% when something is missing from it.
  if (ratio < 1 && Number((ratio * 100).toFixed(digits)) === 100) return ">" + percent(1 - least, digits);
  return percent(ratio, digits);
}

/** For a scale: $2,000 and 1.5 B stay, $2.00 is $2 and 1.0 B is 1 B. */
export function fmtRound(text) {
  const { value } = new Intl.NumberFormat(getLocale()).formatToParts(1.1).find((x) => x.type === "decimal");
  return text.replace(new RegExp(`[${value}]0+(?!\\d)`), "");
}

export const fmtSpeed = (tps) => (tps ? t("d.speedValue", { n: group(tps) }).replace(" ", NB) : "");

/** A length of time as [number, unit]. */
export function spanParts(ms) {
  if (!ms || ms < 0) return ["", ""];
  const span = (n, unit) => [group(n, n < 10 ? 1 : 0), t("span." + unit)];
  const sec = ms / 1000;
  if (sec < 1) return span(Math.round(ms), "ms");
  if (sec < 60) return span(sec, "s");
  if (sec < 3600) return span(Math.round(sec / 60), "min");
  if (sec < 172800) return span(sec / 3600, "h");
  return span(sec / 86400, "d");
}

export const fmtSpan = (ms) => join(...spanParts(ms));

/** How long since a machine was heard from, without 前/ago. */
export function fmtSince(ms) {
  const min = Math.floor((Date.now() - ms) / 60000);
  if (min < 1) return "";
  const [key, n] = min < 60 ? ["min", min] : min < 2880 ? ["hour", Math.floor(min / 60)] : ["day", Math.floor(min / 1440)];
  return t("ago." + key, { n: group(n) }).replace(" ", NB);
}

/* The server decides where a day starts, so clocks are shown in its zone, not the phone's. */
let zone;

/** at: the settings of the server. An offset alone is the one of today, an hour off in the other half of the year. */
export function setZone(id, at) {
  const name = !id || id === "system" ? at?.zone || at?.offset : id;
  const fixed = /^(?:UTC|GMT)?([+-]\d{2}:\d{2})$/.exec(name || "");
  zone = fixed ? fixed[1] : name || undefined;
  try {
    new Intl.DateTimeFormat("en", { timeZone: zone });
  } catch {
    zone = undefined;
  }
}

function clock(ms) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(new Date(ms));
  const p = Object.fromEntries(parts.map((x) => [x.type, x.value]));
  return { day: `${p.year}-${p.month}-${p.day}`, time: `${p.hour}:${p.minute}` };
}

export const today = () => clock(Date.now()).day;

/* 12/27, 27.12., 12月27日 */
function dateText(day, more) {
  const write = { month: LANGS[getLang()].units ? "long" : "numeric", day: "numeric", ...(day.slice(0, 4) === today().slice(0, 4) ? {} : { year: "numeric" }), ...more };
  return new Intl.DateTimeFormat(getLocale(), { timeZone: "UTC", ...write }).format(new Date(day + "T00:00Z")).replaceAll(" ", NB);
}

/** Only the day, for a record that is a whole day's total. */
export const fmtDay = (ms) => (ms ? dateText(clock(ms).day) : "");

/** 14:20 today, 12月27日 14:20 before. */
export function fmtClock(ms) {
  if (!ms) return "";
  const { day, time } = clock(ms);
  return day === today() ? time : `${dateText(day)}${NB}${time}`;
}

/** Name of a bar in the trend: for the axis, or the whole of it. */
export function fmtBucket(bar, unit, full = false) {
  const day = bar.key.slice(0, 10);
  if (unit === "hour") return (full ? dateText(day) + NB : "") + bar.key.slice(11, 13) + ":00";
  if (unit === "month") return dateText(day, { year: "numeric", month: "short", day: undefined });
  if (!full) return dateText(day);
  if (unit === "week") return `${dateText(day)} – ${dateText(bar.last)}`;
  return day === today() ? t("range.today") : dateText(day, { weekday: "short" });
}
