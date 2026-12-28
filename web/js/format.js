/* Tally: numbers, money, time. A number and its unit are joined by a no-break space. */

import { getLang, t } from "./i18n.js";

const NB = "\u00a0";
const group = (n, digits = 0, least = 0) => n.toLocaleString("en-US", { maximumFractionDigits: digits, minimumFractionDigits: least });

export const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

/** Tokens as [number, unit]: 1.2 亿, 3,450 万 in Chinese; 120M, 1.2B in English. */
export function tokenParts(value) {
  const n = Number(value) || 0;
  const steps = getLang() === "en" ? [[1e9, "B"], [1e6, "M"], [1e3, "K"]] : [[1e8, "亿"], [1e4, "万"]];
  for (const [i, [size, unit]] of steps.entries()) {
    // 99,999,999 rounds to 1 亿, not to 10,000 万.
    const limit = i ? steps[i - 1][0] / size : Infinity;
    const scaled = n / size;
    const digits = scaled < (unit === "亿" ? 1000 : 100) ? 1 : 0;
    const rounded = Number(scaled.toFixed(digits));
    if (scaled < 1) continue;
    return rounded < limit ? [group(rounded, digits, digits), unit] : ["1.0", steps[i - 1][1]];
  }
  return [group(Math.round(n)), ""];
}

export function fmtTokens(value) {
  const [n, unit] = tokenParts(value);
  return getLang() === "en" || !unit ? n + unit : n + NB + unit;
}

export const fmtInt = (n) => group(Math.round(Number(n) || 0));

export function fmtCost(value) {
  const n = Number(value) || 0;
  if (n > 0 && n < 0.01) return "<$0.01";
  return "$" + (n >= 100 ? group(n) : n.toFixed(2));
}

export function fmtPct(ratio, digits = 0) {
  const pct = (Number(ratio) || 0) * 100;
  const low = 1 / 10 ** digits;
  if (pct > 0 && pct < low) return `<${low}%`;
  // Never 100% when something is missing from it.
  if (pct < 100 && Number(pct.toFixed(digits)) === 100) return `>${group(100 - low, digits)}%`;
  return pct.toFixed(digits) + "%";
}

export const fmtSpeed = (tps) => (tps ? t("d.speedValue", { n: group(tps) }).replace(" ", NB) : "");

/** A length of time, for calls and sessions. */
export function fmtSpan(ms) {
  if (!ms || ms < 0) return "";
  const zh = getLang() !== "en";
  const unit = (n, cn, en) => `${group(n, n < 10 ? 1 : 0)}${zh ? NB + cn : en}`;
  const sec = ms / 1000;
  if (sec < 1) return unit(Math.round(ms), "毫秒", "ms");
  if (sec < 60) return unit(sec, "秒", "s");
  if (sec < 3600) return unit(Math.round(sec / 60), "分钟", "min");
  if (sec < 172800) return unit(sec / 3600, "小时", "h");
  return unit(sec / 86400, "天", "d");
}

/** How long since a machine was heard from, without 前/ago. */
export function fmtSince(ms) {
  const min = Math.floor((Date.now() - ms) / 60000);
  if (min < 1) return "";
  const [key, n] = min < 60 ? ["min", min] : min < 2880 ? ["hour", Math.floor(min / 60)] : ["day", Math.floor(min / 1440)];
  return t("ago." + key, { n: group(n) }).replace(" ", NB);
}

/* The server decides where a day starts, so clocks are shown in its zone, not the phone's. */
let zone;

export function setZone(id, offset) {
  const name = !id || id === "system" ? offset : id;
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

function shortDay(day) {
  const [y, m, d] = day.split("-").map(Number);
  const md = getLang() === "en" ? `${m}/${d}` : `${m}月${d}日`;
  return day.slice(0, 4) === today().slice(0, 4) ? md : getLang() === "en" ? `${md}/${y}` : `${y}年${md}`;
}

/** Only the day, for a record that is a whole day's total. */
export const fmtDay = (ms) => (ms ? shortDay(clock(ms).day) : "");

/** 14:20 today, 12月27日 14:20 before. */
export function fmtClock(ms) {
  if (!ms) return "";
  const { day, time } = clock(ms);
  return day === today() ? time : `${shortDay(day)}${NB}${time}`;
}

const weekday = (day) =>
  new Intl.DateTimeFormat(getLang() === "en" ? "en" : "zh-CN", { weekday: "short", timeZone: "UTC" }).format(new Date(day + "T00:00Z"));

/** Name of a bar in the trend: for the axis, or the whole of it. */
export function fmtBucket(bar, unit, full = false) {
  const day = bar.key.slice(0, 10);
  if (unit === "hour") return (full ? shortDay(day) + NB : "") + bar.key.slice(11, 13) + ":00";
  if (unit === "month") return getLang() === "en" ? day.slice(0, 7) : `${day.slice(0, 4)}年${Number(day.slice(5, 7))}月`;
  if (!full) return shortDay(day);
  if (unit === "week") return `${shortDay(day)} – ${shortDay(bar.last)}`;
  return day === today() ? t("range.today") : `${shortDay(day)}${NB}${weekday(day)}`;
}
