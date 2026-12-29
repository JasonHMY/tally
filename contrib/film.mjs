// The short film: the dots of the app's first minutes are its icon, count what the tools have written down, fall into days and fly into the
// menu bar, where the panel opens. The dots are moved as in app/Dots.swift, the panel is the real one, all numbers are made up, and every
// picture is drawn for its moment, so the film is the same each time. Needs Chrome and ffmpeg.
//   TZ=UTC TALLY_HUB_CONFIG=/dev/null python3 server.py --demo --port 8798    (somewhere where the day is nearly over)
//   PANELS=<folder with en-overview.png, -speed.png, -limits.png: today, 440 by 720 points, four pixels to the point>
//   node contrib/film.mjs en film.mp4 [seconds of single pictures instead, like 0,1.5,3]
// For the README, with QUIET=1 (what stands still costs nothing):  ffmpeg -i film.mp4 -vf fps=16,scale=540:-2:flags=lanczos+accurate_rnd+full_chroma_int,format=rgb24 frames/%05d.png && img2webp -loop 0 -kmin 9 -kmax 30 -lossy -q 40 -m 4 -d 62 frames/*.png -o docs/screenshots/film.webp
import { spawn } from "node:child_process";
import { once } from "node:events";
import { readFileSync, writeFileSync } from "node:fs";
import { startChrome } from "./chrome.mjs";

const [lang = "en", out = "film.mp4", only] = process.argv.slice(2);
const PAGE = process.env.PAGE || "http://127.0.0.1:8798/";
const [W, H, FPS] = [540, 720, 60];
const WORDS = {
  en: {
    ask: ["How much did your", "coding agents use today?"], calls: "calls", read: "Reads the logs of 44 tools", days: "Usage of the last %@ days",
    open: "Today’s usage in the menu bar", speed: "Compare the speed of models", limits: "Plan limits and resets",
    end: "Free and open source", more: "Mac menu bar and browser, in ten languages",
  },
  zh: {
    ask: ["AI 编程，", "今天用了多少？"], calls: "次调用", read: "读取 44 种工具的日志", days: "近 %@ 天总用量",
    open: "菜单栏查看今日用量", speed: "对比模型速度", limits: "查看剩余额度与重置时间",
    end: "免费开源", more: "Mac 菜单栏与浏览器，十种语言",
  },
}[lang];

/* When things happen, in seconds. */
const T = {
  begun: 0.5, // how long the dots have been on their way in the first picture, and in the last ones already are again
  posts: [0.12, 0.28, 0.44, 0.6, 0.85], // when the four posts and the light across them are there
  ring: 2.2, tools: [2.6, 3.05, 3.5], days: 4.85, fly: 7.35, home: 8.15,
  open: 8.95, speed: 10.9, back: 12.7, limits: 13.4, close: 15.1,
  end: 15.35, icon: 16, again: 17.7, length: 18.5,
};
const HOME = [420, 660];
const PLAN = [ // what the hand goes to and presses, in points of the panel
  { press: T.open, to: "item", way: 0.75 },
  { press: T.speed, to: [150, 463], way: 0.7 },
  { press: T.back, to: [41, 22], way: 0.7 },
  { press: T.limits, to: [150, 426], way: 0.5 },
  { press: T.close, to: "item", way: 0.65 },
];

const STAGE = `
  * { box-sizing: border-box; margin: 0; }
  body { overflow: hidden; background: #fbfaff; font-family: system-ui, "PingFang SC"; color: #14121c; -webkit-font-smoothing: antialiased; }
  svg { fill: none; stroke: currentColor; stroke-linecap: round; stroke-linejoin: round; overflow: visible; }
  #sky, #sky i, .layer, #world { position: absolute; inset: 0; } #world { transform-origin: 50% 0; }
  #sky i { inset: auto; border-radius: 50%; translate: -50% -50%; }
  #dots { position: absolute; inset: 0; width: 540px; height: 720px; }
  #bar { position: absolute; inset: 0 0 auto; height: 33px; background: rgb(255 255 255 / .5); font: 500 13.5px system-ui, "PingFang SC"; font-variant-numeric: tabular-nums; }
  #item { position: absolute; left: 50%; top: 4px; height: 25px; padding: 0 9px 0 31px; border-radius: 13px; transform: translateX(-50%); line-height: 25px; }
  #item::before { content: ""; position: absolute; inset: 0; border-radius: inherit; background: rgb(52 32 130 / .14); opacity: var(--on, 0); }
  #item svg { position: absolute; left: 8px; top: 3.5px; width: 18px; height: 18px; stroke-width: 2.4; }
  #clock { position: absolute; right: 0; line-height: 33px; }
  #panel, #shadow { position: absolute; left: 50px; top: 39px; width: 440px; height: 720px; border-radius: 22px; transform-origin: 220px 0; }
  #panel { overflow: hidden; } #panel img { position: absolute; inset: 0; width: 440px; }
  #row { position: absolute; border-radius: 9px; background: rgb(28 22 51 / .1); }
  #shadow { box-shadow: 0 0 0 .5px rgb(52 32 130 / .16), 0 3px 6px -1px rgb(52 32 130 / .08), 0 12px 24px -4px rgb(52 32 130 / .14), 0 32px 56px -10px rgb(52 32 130 / .3); }
  #veil { position: absolute; inset: auto 0 0; height: 132px; background: linear-gradient(rgb(251 250 255 / 0), rgb(251 250 255 / .94) 46%, #fbfaff 70%); }
  .line { position: absolute; left: 0; right: 0; text-align: center; white-space: nowrap; font-weight: 700; letter-spacing: ${lang === "zh" ? 0 : "-.022em"}; }
  .line span { display: inline-block; white-space: pre; }
  #ask { top: ${lang === "zh" ? 92 : 100}px; font-size: ${lang === "zh" ? 50 : 41}px; line-height: 1.22; }
  .caption { bottom: 27px; font-size: ${lang === "zh" ? 29 : 28}px; }
  #count, #days { position: absolute; left: 0; right: 0; text-align: center; font: 700 66px/1 ui-rounded, system-ui; font-variant-numeric: tabular-nums; letter-spacing: -.02em; }
  #count { top: 311px; } #days { top: 124px; } #days small { font: 600 28px ui-rounded, system-ui, "PingFang SC"; letter-spacing: 0; margin-left: 5px; color: #4a4757; }
  .small { font-size: 21px; font-weight: 500; letter-spacing: 0; color: #4a4757; } #calls { top: 384px; } #title { top: 84px; }
  #tools { position: absolute; left: 0; right: 0; top: 556px; display: flex; justify-content: center; gap: 24px; font: 500 20px system-ui; white-space: nowrap; }
  #tools i { display: inline-block; width: 11px; height: 11px; margin-right: 8px; border-radius: 50%; }
  #name { top: 372px; font-size: 48px; } #free { top: 438px; font-size: 26px; font-weight: 600; } #more { top: 483px; font-size: 18px; font-weight: 500; letter-spacing: 0; color: #4a4757; } #where { top: 520px; font-size: 18px; font-weight: 500; letter-spacing: 0; color: #4a30c4; }
  #icon { position: absolute; left: 190px; top: 176px; width: 160px; height: 160px; } #icon svg { width: 100%; height: 100%; stroke: none; filter: drop-shadow(0 14px 22px rgb(52 32 130 / .28)) drop-shadow(0 2px 4px rgb(52 32 130 / .16)); }
  #hand { position: absolute; left: 0; top: 0; width: 22px; height: 28px; transform-origin: 3px 2px; filter: drop-shadow(0 1.5px 2px rgb(28 22 51 / .35)); }
  #hand path { fill: #111; stroke: #fff; stroke-width: 1.5; }`;

/* Runs in the page. */
function build({ STAGE, WORDS, T, W, H, lang, PICTURES, quiet }) {
  document.head.innerHTML = `<style>${STAGE}</style>`;
  const split = (text) => (lang === "zh" ? [...text] : text.split(/(?<= )/)).map((x) => `<span>${x}</span>`).join("");
  document.body.innerHTML = `<div id="sky"></div><div id="icon"></div>
    <div id="world"><div id="bar"><div id="item"><svg id="slot" viewBox="0 0 24 24"></svg><span id="sum"></span></div><div id="clock"></div></div>
      <div id="shadow"></div><div id="panel">${Object.entries(PICTURES).map(([id, src]) => `<img id="${id}" src="${src}">`).join("")}<div id="row"></div></div></div>
    <div id="veil"></div><canvas id="dots" width="${W * 2}" height="${H * 2}"></canvas>
    ${["open", "speed", "limits", "read"].map((x) => `<div class="line caption" id="say-${x}">${split(WORDS[x])}</div>`).join("")}
    <div class="line" id="ask">${WORDS.ask.map(split).join("<br>")}</div>
    <div id="count"></div><div class="line small" id="calls"><span>${WORDS.calls}</span></div><div id="tools"></div>
    <div class="line small" id="title"></div><div id="days"></div>
    <div class="line" id="name"><span>Tally</span></div><div class="line" id="free"><span>${WORDS.end}</span></div><div class="line" id="more"><span>${WORDS.more}</span></div><div class="line" id="where"><span>github.com/JasonHMY/tally</span></div>
    <svg id="hand" viewBox="0 0 22 28"><path d="M3 2v18.2l4.6-4.3 2.9 6.9 3.3-1.4-2.9-6.7h6.3z"/></svg>`;
  const $ = (id) => document.getElementById(id);

  /* ---------- how things move: off softly, there without a bounce, as the panel of the app */
  const go = (start, rate = 10) => { const t = now - start; return t <= 0 ? 0 : 1 - (1 + rate * t) * Math.exp(-rate * t); };
  const leave = (start, time = 0.24) => { const k = Math.min(1, Math.max(0, (now - start) / time)); return k * k * (3 - 2 * k); };
  const mix = (a, b, k) => a + (b - a) * k;
  const put = (el, { x = 0, y = 0, s = 1, o = 1 }) => { el.style.transform = `translate(${x}px, ${y}px) scale(${s})`; el.style.opacity = o; el.style.visibility = o < 0.002 ? "hidden" : ""; };
  /** Words come one after the other and go together. */
  const words = (id, from, to) => {
    const gone = leave(to), all = [...$(id).querySelectorAll("span")], gap = Math.min(0.07, 0.3 / all.length);
    all.forEach((el, i) => { const k = go(from + i * gap, 12); put(el, { y: 14 * (1 - k) - 10 * gone, o: Math.min(1, k * 1.4) * (1 - gone) }); });
  };
  const spring = (value = 0) => ({ value, speed: 0, target: value });
  const tick = (s, time, rate) => { // the one of Panel.swift
    const off = s.value - s.target, push = s.speed + rate * off, left = Math.exp(-rate * time);
    s.value = s.target + (off + push * time) * left;
    s.speed = (s.speed - rate * push * time) * left;
  };
  const [card, near] = [spring(), spring(1)];
  let now = 0;

  /* ---------- the dots: app/Dots.swift, in the same numbers */
  const POSTS = [[138, 382, 90, 382], [280, 304, 120, 540], [464, 202, 156, 742], [692, 66, 200, 900]];
  const LIGHT = { from: [83, 700, 11], to: [1109, 198, 36] };
  const FREE = 5;
  let seed = 7, sown = 0;
  const random = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
  const isIn = ([x, y], [px, py, w, h]) => { const r = w / 2, near = Math.max(py + r, Math.min(py + h - r, y)); return Math.hypot(x - px - r, y - near) <= r; };
  const fromLight = ([x, y]) => {
    const { from: a, to: b } = LIGHT, way = [b[0] - a[0], b[1] - a[1]];
    const t = Math.max(0, Math.min(1, ((x - a[0]) * way[0] + (y - a[1]) * way[1]) / (way[0] ** 2 + way[1] ** 2)));
    return Math.hypot(x - a[0] - way[0] * t, y - a[1] - way[1] * t) - a[2] - (b[2] - a[2]) * t;
  };
  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const INK = { free: rgb("#8d78f2"), top: rgb("#9680ff"), foot: rgb("#5430e8"), light: rgb("#241278"), bar: rgb("#14121c"), white: rgb("#ffffff"), slots: [] };
  const dots = [];
  for (let row = 0, y = 40; y < 990; y += 23 * 0.866, row++) for (let x = 60 + ((row % 2) * 23) / 2; x < 1125; x += 23) {
    const off = fromLight([x, y]), stroke = off < 6 ? 4 : off > 26 ? POSTS.findIndex((p) => isIn([x, y], p)) : -1;
    if (stroke >= 0) dots.push({ home: [x, y], stroke, turn: random() * 2 * Math.PI, off: random(), far: random(), stiff: 90 + random() * 70, x: 0, y: 0, vx: 0, vy: 0, size: 1, alpha: 0, colour: INK.free, kind: FREE, bar: 0, row: 0, wait: 0 });
  }
  const FRAME = { mark: { scale: 340 / 1024, x: 270 - (596 * 340) / 1024, y: 425 - (516 * 340) / 1024 }, centre: [270, 366], radius: 208, bars: { width: 460, height: 350, foot: 640 } };
  const TILE = { scale: 160 / 1024, x: 190, y: 176 };
  let shape = "mark", before = "mark", since = 0, counts = [], spot = null, tile = null;
  const change = (to) => { [before, shape, since] = [shape, to, now]; };
  /** Before the first picture: the posts will rise from below one after the other, and the light goes across them. */
  const begin = () => {
    seed = sown ||= seed; // the last pictures are the first ones again
    for (const d of dots) {
      const isLight = d.stroke === 4;
      Object.assign(d, { vx: 0, vy: 0, size: 1, alpha: 0, colour: INK.free, kind: FREE });
      [d.x, d.y] = isLight ? [-60 - random() * 160, 520] : [270 + (d.home[0] - 560) * 0.28 + (random() - 0.5) * 60, 740 + random() * 120];
      d.wait = d.stroke * 0.15 + random() * 0.12 + (isLight ? 0.12 + (d.home[0] / 1024) * 0.16 : 0);
    }
    change("mark");
  };
  /** Whole ones, as near to the shares as they come. */
  const deal = (count, shares) => {
    const whole = shares.reduce((a, b) => a + b, 0);
    if (!whole || count <= 0) return shares.map(() => 0);
    const exact = shares.map((x) => (x / whole) * count), give = exact.map(Math.floor);
    const order = exact.map((x, i) => [x - give[i], i]).sort((a, b) => b[0] - a[0] || a[1] - b[1]);
    for (const [, i] of order.slice(0, count - give.reduce((a, b) => a + b, 0))) give[i] += 1;
    return give;
  };
  const light = (shares, filled) => { // so many are each company's; one that gets a colour jumps
    const want = deal(Math.floor(dots.length * filled), shares);
    for (const d of dots) if (d.kind !== FREE) { if (want[d.kind] > 0) want[d.kind] -= 1; else d.kind = FREE; }
    const next = dots.filter((d) => d.kind === FREE).sort((a, b) => a.off - b.off);
    want.flatMap((n, kind) => Array(n).fill(kind)).forEach((kind, i) => { const d = next[i]; if (d) Object.assign(d, { kind, vx: d.vx + (d.x - FRAME.centre[0]) * 2.4, vy: d.vy + (d.y - FRAME.centre[1]) * 2.4 }); });
  };
  const stack = () => { // each to its place in a bar, and as many as can to one in the colour they have
    const places = INK.slots.map(() => []), idle = [];
    const take = (d, kind, [bar, row]) => Object.assign(d, { kind, bar, row, wait: (bar / counts.length) * 0.66 + row * 0.003 });
    counts.forEach((parts, bar) => { let row = 0; parts.forEach((n, kind) => { for (let i = 0; i < n; i++) places[kind].push([bar, row++]); }); });
    for (const d of [...dots].sort((a, b) => a.x - b.x)) { if (d.kind < FREE && places[d.kind].length) take(d, d.kind, places[d.kind].shift()); else idle.push(d); }
    const rest = places.flatMap((all, kind) => all.map((p) => [kind, p])).sort((a, b) => a[1][0] - b[1][0]);
    rest.forEach(([kind, p], i) => take(idle[i], kind, p));
    change("bars");
  };
  const fly = () => { // those that are nearest go first, and with a swing
    const end = [spot.x + spot.w / 2, spot.y + spot.w / 2], far = dots.map((d) => Math.hypot(d.x - end[0], d.y - end[1])), least = Math.min(...far), most = Math.max(...far);
    dots.forEach((d, i) => {
      const way = [(end[0] - d.x) / Math.max(1, far[i]), (end[1] - d.y) / Math.max(1, far[i])], swing = (d.far - 0.35) * 420;
      d.wait = ((far[i] - least) / most) * 0.4 + d.off * 0.1;
      d.vx += -way[1] * swing - way[0] * 130;
      d.vy += way[0] * swing - way[1] * 130;
    });
    change("spot");
  };
  const placed = () => { // how wide a bar is, and how many stand beside each other in it
    const { width, height, foot } = FRAME.bars, step = Math.min(width / counts.length, 72), left = W / 2 - (step * counts.length) / 2, broad = step - Math.max(1.5, step * 0.12);
    const most = Math.max(...counts.map((c) => c.reduce((a, b) => a + b, 0)));
    let across = 0, pitch;
    do { across += 1; pitch = Math.min(13, broad / across, (height * 0.93) / Math.ceil(most / across)); } while (pitch * across < broad * 0.6 && across < 60);
    return { step, left, across, pitch, foot };
  };
  let bars;
  const target = (d, of) => {
    const isLight = d.stroke === 4, mark = (m, breath, ink) => [m.x + d.home[0] * m.scale, m.y + d.home[1] * m.scale + Math.sin(now * 1.1 + d.home[0] / 160) * breath, m.scale * (isLight ? 9.4 : 8.8), 1, ink];
    if (of === "mark") return mark(FRAME.mark, quiet ? 0 : 2.2, isLight ? INK.light : INK.top.map((c, i) => mix(c, INK.foot[i], d.home[1] / 1024)));
    if (of === "tile") return mark(TILE, 0, INK.white);
    if (of === "spot") return [spot.x + (d.home[0] * spot.w) / 1024, spot.y + (d.home[1] * spot.w) / 1024, Math.max(0.45, (spot.w / 1024) * 14), 1, INK.bar];
    if (of === "bars") return [bars.left + d.bar * bars.step + (bars.step - bars.across * bars.pitch) / 2 + ((d.row % bars.across) + 0.5) * bars.pitch, bars.foot - (Math.floor(d.row / bars.across) + 0.5) * bars.pitch, bars.pitch * 0.43, 1, INK.slots[d.kind]];
    const isLit = d.kind !== FREE, a = d.turn + now * (0.55 + d.off * 0.5), depth = Math.sin(a), r = FRAME.radius * (0.8 + d.far * 0.32) * (isLit ? 1 : 1.1);
    return [FRAME.centre[0] + Math.cos(a) * r, FRAME.centre[1] + depth * r * (0.56 + Math.sin(now * 0.5) * 0.08) + Math.cos(a * 2 + d.off * 6) * 9,
      (1.7 + depth * 0.95 + d.off * 0.55) * (isLit ? 1.25 : 1), 0.5 + 0.5 * (depth * 0.5 + 0.5), isLit ? INK.slots[d.kind] : INK.free];
  };
  const RATE = { mark: [1, 0.7], ring: [0.35, 0.9], bars: [1, 0.68], spot: [0.8, 0.86], tile: [0.9, 0.86] };
  const pen = $("dots").getContext("2d");
  const move = (step, seen, alpha) => {
    const age = now - since, fade = 1 - Math.exp(-step * 7), [rate, damping] = RATE[shape];
    for (const d of dots) {
      const waits = age < d.wait;
      if (waits && d.alpha === 0) continue;
      const [x, y, size, a, ink] = target(d, waits ? before : shape), stiff = d.stiff * rate, brake = 2 * Math.sqrt(stiff) * damping;
      d.vx += ((x - d.x) * stiff - d.vx * brake) * step;
      d.vy += ((y - d.y) * stiff - d.vy * brake) * step;
      d.x += d.vx * step;
      d.y += d.vy * step;
      d.size += (size - d.size) * fade;
      d.alpha += (a - d.alpha) * fade;
      d.colour = d.colour.map((c, i) => c + (ink[i] - c) * fade);
    }
    if (!seen) return;
    pen.setTransform(2, 0, 0, 2, 0, 0);
    pen.clearRect(0, 0, W, H);
    pen.lineCap = "round";
    if (alpha > 0.002) for (const d of dots) {
      const speed = Math.hypot(d.vx, d.vy), long = speed > 90 ? Math.min(d.size * 2.4, (speed - 90) * 0.006) / speed : 0;
      pen.globalAlpha = Math.max(0, Math.min(1, d.alpha)) * alpha;
      pen.strokeStyle = `rgb(${d.colour.map(Math.round)})`;
      pen.lineWidth = Math.max(0.6, d.size * 2);
      pen.beginPath();
      pen.moveTo(d.x - d.vx * long, d.y - d.vy * long);
      pen.lineTo(d.x + d.vx * long + 0.001, d.y + d.vy * long);
      pen.stroke();
    }
  };

  /* ---------- the ground: a little different on every step */
  const GLOWS = [["207 192 255", 1, 1], ["255 208 226", 0.9, 0.9], ["228 220 255", 0.8, 0.8]];
  $("sky").innerHTML = GLOWS.map(([c, w, h]) => `<i style="width:${W * w}px;height:${H * h}px;background:radial-gradient(closest-side, ${Array.from({ length: 9 }, (_, i) => `rgb(${c} / ${(0.8 * Math.cos((i / 8) * (Math.PI / 2)) ** 2).toFixed(3)}) ${(i / 8) * 100}%`).join(",")})"></i>`).join("");
  const sky = spring();

  const comma = (n) => Math.round(n).toLocaleString("en-US");
  const sum = lang === "zh" ? (n) => [(n / 1e8).toFixed(1), "亿 token"] : (n) => [(n / 1e9).toFixed(1), "B tokens"];
  let tools, total, calls, days;
  const SLOT = '<mask id="cut"><path fill="#fff" stroke="none" d="M0 0h24v24H0z"/><path stroke="none" fill="#000" d="M3.17 16.18L22.63 7.55A1.8 1.8 0 0 0 21.11 4.28L1.98 13.64A1.4 1.4 0 0 0 3.17 16.18Z"/></mask><g stroke="none" fill="currentColor"><g mask="url(#cut)"><rect x="3.4" y="7.6" width="2.2" height="9.8" rx="1.1"/><rect x="6.8" y="5.9" width="2.6" height="13.1" rx="1.3"/><rect x="10.6" y="4.1" width="3.1" height="16.5" rx="1.55"/><rect x="15" y="2" width="3.8" height="20" rx="1.9"/></g><path d="M2.82 15.40L22.29 6.77A0.95 0.95 0 0 0 21.48 5.05L2.36 14.41A0.55 0.55 0 0 0 2.82 15.40Z"/></g>';
  const PRESSED = { speed: [16, 445, 408, 37], limits: [16, 408, 408, 37], back: [28, 9, 28, 27] };

  /* What happens once, in its order. */
  const once = [
    [T.ring, () => { for (const d of dots) d.wait = d.far * 0.25; change("ring"); }],
    ...T.tools.map((at, i) => [at, () => { const shares = INK.slots.map(() => 0); tools.slice(0, i + 1).forEach((x) => { shares[x.slot] += x.calls; }); light(shares, i === 2 ? 1 : 0.7); }]),
    [T.days, stack], [T.fly, fly],
    [T.end, () => { for (const d of dots) { d.wait = d.off * 0.16; [d.x, d.y, d.vx, d.vy] = [spot.x + (d.home[0] * spot.w) / 1024, spot.y + (d.home[1] * spot.w) / 1024, (d.far - 0.5) * 700, 300 + d.off * 500]; } change("tile"); }],
  ];
  once.push([T.length - T.begun, begin]);
  const zoomed = () => 1.1 + 0.52 * near.value;

  window.film = {
    ready: async () => {
      const style = getComputedStyle(document.documentElement), css = await (await fetch("/css/tokens.css")).text();
      const COMPANIES = ["anthropic", "openai", "google", "xai", "other"];
      INK.slots = COMPANIES.map((x) => rgb(new RegExp(`--company-${x}: (#\\w{6})`).exec(css)[1]));
      const slot = (p) => (COMPANIES.includes(p) ? COMPANIES.indexOf(p) : 4);
      const month = await (await fetch("/api/overview?range=30d")).json(), today = await (await fetch("/api/overview?range=today")).json();
      const of = new Map(month.by_model.map((m) => [m.id, slot(m.provider)]));
      const parts = month.buckets.map((b) => { const all = COMPANIES.map(() => 0); for (const [id, n] of Object.entries(b.by_model)) all[of.get(id) ?? 4] += n; return all; }).filter((all) => all.some(Boolean));
      const sums = parts.map((p) => p.reduce((a, b) => a + b, 0)), give = deal(dots.length - parts.length, sums);
      counts = parts.map((p, i) => deal(give[i] + 1, p));
      bars = placed();
      [total, calls, days] = [month.totals.tokens, month.totals.calls, parts.length];
      tools = month.by_agent.slice(0, 3).map((x) => ({ name: x.label, calls: x.calls, slot: { "Claude Code": 0, Codex: 1, Antigravity: 2 }[x.label] ?? 4 }));
      $("tools").innerHTML = tools.map((x) => `<span><i style="background:rgb(${INK.slots[x.slot]})"></i>${x.name}</span>`).join("");
      $("title").innerHTML = `<span>${WORDS.days.replace("%@", days)}</span>`;
      $("sum").textContent = today.totals.cost.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
      if (window.cost && $("sum").textContent !== window.cost) throw new Error("the panel says " + window.cost + ", the numbers " + $("sum").textContent);
      $("clock").textContent = window.clock;
      $("icon").innerHTML = await (await fetch("/icon.svg")).text();
      await document.fonts.ready;
      await Promise.all([...document.images].map((x) => x.decode()));
      // where the icon is in the menu bar while the panel is shut
      const zoom = zoomed(), wide = $("item").offsetWidth;
      spot = { x: W / 2 + (-wide / 2 + 8) * zoom, y: 7.5 * zoom, w: 18 * zoom };
    },
    /** Where something is, on the stage, once the camera has come to rest. */
    at: (what) => { const zoom = 1.1 + 0.52 * near.target; return what === "item" ? [W / 2 - 10 * zoom, 19 * zoom] : [W / 2 + (what[0] - 220) * zoom, (39 + what[1]) * zoom]; },
    press: (what) => { if (what === "item") { card.target = 1 - card.target; near.target = 1 - card.target; } },
    draw: (time, step, [x, y], pressed, seen) => {
      if (time === 0) { now = -T.begun; begin(); for (let i = Math.round(T.begun / step); i > 0; i--, now += step) move(step, false, 0); }
      now = time;
      while (once.length && once[0][0] <= time + 1e-6) once.shift()[1]();
      const open = card.target === 1;
      tick(card, step, open ? 20 : 27);
      tick(near, step, open ? 9 : 8);
      const back = leave(T.again, 0.3);
      move(step, seen, now < T.end ? 1 - leave(T.home + 0.12, 0.16) : now < T.length - T.begun ? 1 - leave(T.icon + 0.42, 0.26) : 1);
      if (!seen) return;

      const n = quiet ? 0 : leave(T.ring, 1.6) + leave(T.days, 1.6) + leave(T.fly, 1.6) - 3 * leave(T.end, 2.4);
      [[0.14 + 0.05 * n, 0.1 + 0.03 * n], [0.95 - 0.05 * n, 0.05 + 0.04 * n], [0.5 + 0.06 * n, 0.2]].forEach(([gx, gy], i) => { Object.assign($("sky").children[i].style, { left: gx * W + "px", top: gy * H + "px" }); });

      /* the question, which is there from the first picture on, and again in the last ones */
      if (now < T.again) words("ask", -9, T.ring - 0.1); else words("ask", T.again + 0.12, 99);

      /* counting */
      const shown = (from, to) => Math.min(1, go(from, 12) * 1.3) * (1 - leave(to));
      const sofar = tools.reduce((all, tool, i) => all + (i === 2 ? calls - tools[0].calls - tools[1].calls : tool.calls) * (1 - (1 - Math.min(1, Math.max(0, (now - T.tools[i]) / 0.7))) ** 4), 0);
      $("count").textContent = comma(sofar);
      put($("count"), { s: mix(0.9, 1, go(T.ring + 0.15, 12)), o: shown(T.ring + 0.15, T.days - 0.1) });
      words("calls", T.ring + 0.22, T.days - 0.1);
      [...$("tools").children].forEach((el, i) => { const k = go(T.tools[i] + 0.05, 12); put(el, { y: 12 * (1 - k), o: Math.min(1, k * 1.3) * (1 - leave(T.days - 0.1)) }); });
      words("say-read", T.ring + 0.3, T.days - 0.12);

      /* the days */
      const grown = 1 - (1 - Math.min(1, Math.max(0, (now - T.days - 0.15) / 1.1))) ** 4, [text, unit] = sum(total * grown);
      $("days").innerHTML = `${text}<small>${unit}</small>`;
      put($("days"), { y: 12 * (1 - go(T.days + 0.1, 12)), o: shown(T.days + 0.1, T.fly - 0.08) });
      words("title", T.days + 0.05, T.fly - 0.1);

      /* the menu bar and the panel */
      const bar = go(T.fly - 0.1, 10), off = leave(T.end + 0.06, 0.3), zoom = zoomed(), landed = leave(T.home, 0.2);
      $("world").style.transform = `translateY(${-60 * (1 - bar) - 70 * off}px) scale(${zoom})`;
      $("world").style.visibility = bar && off < 1 ? "" : "hidden";
      $("clock").style.right = `${(W - W / zoom) / 2 + 14}px`;
      $("slot").innerHTML = card.value > 0.5 ? '<path d="M6.5 14.5L12 9l5.5 5.5"/>' : SLOT;
      $("slot").style.opacity = now >= T.end ? 0 : landed;
      $("sum").style.opacity = go(T.home + 0.02, 14);
      $("item").style.setProperty("--on", Math.min(1, card.value * 3));
      for (const id of ["panel", "shadow"]) Object.assign($(id).style, { transform: `scale(${0.14 + 0.86 * card.value})`, opacity: Math.min(1, card.value * 2.5), visibility: card.value < 0.001 || off === 1 ? "hidden" : "" });
      const speed = leave(T.speed + 0.05, 0.22) * (1 - leave(T.back + 0.05, 0.22)), limits = leave(T.limits + 0.05, 0.22);
      Object.assign($("speed").style, { opacity: speed });
      Object.assign($("limits").style, { opacity: limits });
      const under = Object.keys(PRESSED).find((id) => now >= T[id] - 0.04 && now < T[id] + 0.22);
      if (under) { const [l, t, w, h] = PRESSED[under]; Object.assign($("row").style, { left: l + "px", top: t + "px", width: w + "px", height: h + "px" }); }
      $("row").style.opacity = under ? 1 - leave(T[under] + 0.04, 0.18) : 0;
      $("veil").style.opacity = Math.min(1, Math.max(0, card.value * 1.6 - 0.6));
      words("say-open", T.home + 0.25, T.speed + 0.02);
      words("say-speed", T.speed + 0.24, T.back + 0.02);
      words("say-limits", T.limits + 0.24, T.close - 0.05);

      /* the end: out of the menu bar into the icon */
      const tile = go(T.icon - 0.4, 8);
      put($("icon"), { s: mix(0.6, 1, tile), o: Math.min(1, tile * 1.5) * (1 - back) });
      $("icon").querySelectorAll(".mark").forEach((m) => { m.style.opacity = leave(T.icon + 0.34, 0.28); });
      ["name", "free", "more", "where"].forEach((id, i) => words(id, T.icon + 0.02 + i * 0.1, T.again));

      const hand = leave(T.open - 0.9, 0.2) * (1 - leave(T.close + 0.2, 0.2));
      $("hand").style.transform = `translate(${x - 3}px, ${y - 2}px) scale(${pressed ? 1.1 : 1.28})`;
      $("hand").style.opacity = hand;
      return new Promise((ok) => requestAnimationFrame(() => requestAnimationFrame(ok)));
    },
  };
}

const stills = only?.split(",").map(Number);
const LENGTH = stills ? Math.max(...stills) + 1 / FPS : T.length;
const PICTURES = Object.fromEntries(["overview", "speed", "limits"].map((id) => [id, `data:image/png;base64,${readFileSync(`${process.env.PANELS}/${lang === "zh" ? "zh-Hans" : lang}-${id}.png`).toString("base64")}`]));

const chrome = await startChrome();
const page = await chrome.open(PAGE + "manifest.webmanifest", { w: W, h: H, scale: 2, lang, panel: true, still: false });
await page.until("body");
await page.run(`window.clock = ${JSON.stringify(process.env.CLOCK || "21:41")}; window.cost = ${JSON.stringify(process.env.COST || "")}; (${build})(${JSON.stringify({ STAGE, WORDS, T, W, H, lang, PICTURES, quiet: Boolean(process.env.QUIET) })}); film.ready()`);

const film = stills ? null : spawn("ffmpeg", ["-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", String(FPS), "-c:v", "mjpeg", "-i", "-",
  "-vf", "scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd+full_chroma_int+full_chroma_inp,format=yuv420p,gradfun=1.2:24,setparams=color_primaries=bt709:color_trc=bt709", "-c:v", "libx264", "-preset", "slow", "-crf", "16", "-colorspace", "bt709", "-movflags", "+faststart", out], { stdio: ["pipe", "inherit", "inherit"] });
let hand = HOME, from = hand, goal = null;
for (let n = 0; n < LENGTH * FPS; n++) {
  const time = n / FPS;
  const next = PLAN.find((p) => time <= p.press + 1e-6);
  const start = next ? next.press - 0.12 - next.way : Infinity;
  if (time >= start && time < next.press) {
    if (!goal) [goal, from] = [await page.run(`film.at(${JSON.stringify(next.to)})`), hand];
    const k = Math.min(1, (time - start) / next.way), eased = k * k * k * (k * (6 * k - 15) + 10);
    hand = [from[0] + (goal[0] - from[0]) * eased, from[1] + (goal[1] - from[1]) * eased - Math.sin(Math.PI * eased) * Math.min(10, Math.hypot(goal[0] - from[0], goal[1] - from[1]) / 8)];
  }
  const due = PLAN.find((p) => Math.abs(time - p.press) < 0.5 / FPS);
  if (due) { goal = null; await page.run(`film.press(${JSON.stringify(due.to)})`); }
  const seen = !stills || stills.some((t) => Math.abs(t - time) < 0.5 / FPS);
  await page.run(`film.draw(${time}, ${1 / FPS}, [${hand}], ${PLAN.some((p) => Math.abs(time - p.press) < 0.07)}, ${seen})`);
  if (stills) {
    if (seen) writeFileSync(`${out}-${time.toFixed(2).padStart(5, "0")}.png`, await page.shot("png"));
    continue;
  }
  if (!film.stdin.write(await page.shot("jpeg", 96))) await once(film.stdin, "drain");
}
if (film) { film.stdin.end(); await once(film, "close"); }
await chrome.stop();
