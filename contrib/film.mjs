// The short film: three machines, one count, the panel in the menu bar. The page in it is the real one over made-up data,
// and every picture is drawn for its moment, so the film is the same each time. Needs Chrome and ffmpeg.
//   TZ=America/Los_Angeles TALLY_HUB_CONFIG=/dev/null python3 server.py --demo --port 8798    (somewhere where the day is nearly over)
//   node contrib/film.mjs en film.mp4 [seconds of single pictures instead, like 0,1.5,3]
// For the README:  ffmpeg -i film.mp4 -vf fps=25,scale=720:-2:flags=lanczos+accurate_rnd+full_chroma_int,format=rgb24 frames/%05d.png && img2webp -loop 0 -kmin 2 -kmax 4 -lossy -q 70 -m 4 -d 40 frames/*.png -o docs/screenshots/film.webp
import { spawn } from "node:child_process";
import { once } from "node:events";
import { writeFileSync } from "node:fs";
import { startChrome } from "./chrome.mjs";

const [lang = "en", out = "film.mp4", only] = process.argv.slice(2);
const PAGE = process.env.PAGE || "http://127.0.0.1:8798/";
const [W, H, FPS] = [540, 720, 60];
const WORDS = {
  en: {
    ask: ["Coding agents", "on three machines.", "How much today?"], sum: "Three machines, one count",
    all: "Every machine on one page", one: "Or just one of them", time: "Any stretch of time",
    end: "Free and open source", more: "Mac menu bar, browser and phone, in ten languages",
  },
  zh: {
    ask: ["三台电脑都在跑 AI，", "今天一共用了多少？"], sum: "三台电脑，一个总数",
    all: "所有电脑，一页看完", one: "也能只看一台", time: "哪段时间都行",
    end: "免费开源", more: "Mac 菜单栏、浏览器、手机，十种语言",
  },
}[lang];

/* When things happen, in seconds. */
const T = {
  strokes: [2.75, 2.87, 3.2, 3.32, 3.7], // two from the first machine, two from the second, the last one closes the five
  home: 5.5, // mark and sum go into the menu bar
  open: 6.35, server: 8.7, back: 10.5, week: 11.6, close: 13.5,
  icon: 13.9, again: 17.5, length: 18.75,
};
const HOME = [400, 640];
const PLAN = [ // what the hand goes to and presses
  { press: T.open, to: "item", way: 0.8 },
  { press: T.server, to: "[data-key=machines] [data-val=server]", way: 0.75 },
  { press: T.back, to: "[data-key=machines] [data-val=server]", way: 0.3 },
  { press: T.week, to: '[data-act=range][data-val="7d"]', way: 0.75 },
  { press: T.close, to: "item", way: 0.75 },
];

const STAGE = `
  * { box-sizing: border-box; margin: 0; }
  body { overflow: hidden; background: #dcd5f8; font-family: system-ui, "PingFang SC"; color: #1c1633; -webkit-font-smoothing: antialiased; }
  svg { fill: none; stroke: currentColor; stroke-linecap: round; stroke-linejoin: round; overflow: visible; }
  #ground { position: absolute; inset: 0; background: radial-gradient(130% 90% at 12% -12%, #f5f2ff, transparent 62%), #dcd5f8; }
  #world, .layer { position: absolute; inset: 0; } #world { transform-origin: 50% 0; }
  #bar { position: absolute; inset: 0 0 auto; height: 33px; background: rgb(255 255 255 / .42); font: 500 13.5px system-ui, "PingFang SC"; font-variant-numeric: tabular-nums; }
  #item { position: absolute; left: 50%; top: 4px; height: 25px; padding: 0 9px 0 31px; border-radius: 13px; transform: translateX(-50%); line-height: 25px; }
  #item::before { content: ""; position: absolute; inset: 0; border-radius: inherit; background: rgb(52 32 130 / .16); opacity: var(--on, 0); }
  #item svg { position: absolute; left: 8px; top: 3.5px; width: 18px; height: 18px; stroke-width: 2.4; }
  #clock { position: absolute; right: 0; line-height: 33px; }
  #panel, #shadow { position: absolute; left: 50px; top: 39px; width: 440px; height: 640px; border-radius: 22px; transform-origin: 220px 0; }
  #panel { overflow: hidden; background: #f5f3fb; }
  #shadow { box-shadow: 0 0 0 .5px rgb(52 32 130 / .16), 0 3px 6px -1px rgb(52 32 130 / .08), 0 12px 24px -4px rgb(52 32 130 / .14), 0 32px 56px -10px rgb(52 32 130 / .3); }
  iframe { border: 0; width: 440px; height: 640px; display: block; }
  #veil { position: absolute; inset: auto 0 0; height: 168px; background: linear-gradient(rgb(220 213 248 / 0), #dcd5f8 50%); }
  .line { position: absolute; left: 0; right: 0; text-align: center; white-space: nowrap; font-weight: 700; letter-spacing: -.02em; }
  .line span { display: inline-block; white-space: pre; }
  #ask { top: ${lang === "zh" ? 136 : 112}px; font-size: 44px; line-height: 1.2; }
  #sumline { top: 178px; font-size: 23px; font-weight: 600; letter-spacing: -.01em; color: #5b5478; }
  #total { position: absolute; left: 0; top: 0; font: 600 68px/1 system-ui; letter-spacing: -.03em; font-variant-numeric: tabular-nums; white-space: nowrap; transform-origin: 0 0; }
  .caption { bottom: 32px; font-size: 30px; }
  #end { top: 345px; font-size: 46px; } #free { top: 408px; font-size: 25px; font-weight: 600; letter-spacing: -.01em; } #more { top: 449px; font-size: 16px; font-weight: 500; letter-spacing: 0; color: #5b5478; } #where { top: 486px; font-size: 17px; font-weight: 500; letter-spacing: 0; color: #4a30c4; }
  #icon { position: absolute; left: 197px; top: 172px; width: 146px; height: 146px; } #icon svg { width: 100%; height: 100%; stroke: none; filter: drop-shadow(0 14px 22px rgb(52 32 130 / .28)) drop-shadow(0 2px 4px rgb(52 32 130 / .16)); }
  #strokes { position: absolute; inset: 0; width: 540px; height: 720px; }
  #tile { position: absolute; left: 0; top: 0; width: 96px; border-radius: 21.6px; transform-origin: 0 0; }
  #hand { position: absolute; left: 0; top: 0; width: 22px; height: 28px; transform-origin: 3px 2px; filter: drop-shadow(0 1.5px 2px rgb(28 22 51 / .35)); }
  #hand path { fill: #111; stroke: #fff; stroke-width: 1.5; }
  .machine { position: absolute; top: 442px; width: 150px; text-align: center; }
  .machine svg { position: absolute; left: 0; top: 0; width: 150px; height: 120px; stroke-width: 2.6; filter: drop-shadow(0 12px 16px rgb(52 32 130 / .13)); }
  .machine .face { fill: #fff; } .machine .light { stroke-width: 4; stroke: #c9c2e6; } .machine .light.on { stroke: #6a48f0; }
  .machine b { position: absolute; left: 0; right: 0; top: 24px; font: 600 28px/34px system-ui; letter-spacing: -.02em; font-variant-numeric: tabular-nums; }
  .machine .share { position: absolute; left: 34px; right: 34px; top: 66px; height: 5px; display: flex; gap: 1.5px; } .machine .share i { border-radius: 2px; }
  .machine em { position: absolute; left: 0; right: 0; top: 131px; font: 500 16px/22px system-ui, "PingFang SC"; color: #5b5478; }`;

/* 150 by 120. The screen is the same in all of them, so that the numbers stand in one row. */
const SHAPES = {
  laptop: '<rect class="face" x="14" y="8" width="122" height="84" rx="11"/><path class="face" d="M3 101.5h144c0 6-4 9.5-10 9.5H13c-6 0-10-3.5-10-9.5z"/>',
  desktop: '<rect class="face" x="9" y="4" width="132" height="88" rx="11"/><path d="M75 92v18M50 111h50"/>',
  server: '<rect class="face" x="18" y="-14" width="114" height="125" rx="13"/><path d="M18 14h114M18 83h114"/><path class="light" d="M34 0h.01M46 0h.01M34 97h.01M46 97h.01"/>',
};

/* Runs in the page. */
function build({ STAGE, SHAPES, WORDS, T, W, lang }) {
  document.head.innerHTML = `<style>${STAGE}</style>`;
  localStorage.setItem("tally.shown.v1", JSON.stringify({ parts: ["chart", "machines", "models", "tools"], partsOn: ["chart", "models", "machines"] }));
  const split = (text) => (lang === "zh" ? [...text] : text.split(/(?<= )/)).map((x) => `<span>${x}</span>`).join("");
  document.body.innerHTML = `<div id="ground"></div>
    <div id="world"><div id="bar"><div id="item"><svg id="slot" viewBox="0 0 24 24"></svg><span id="sum"></span></div><div id="clock"></div></div>
      <div id="shadow"></div><div id="panel"><iframe src="/#range=today"></iframe></div></div>
    <div id="veil"></div>
    ${["all", "one", "time"].map((x) => `<div class="line caption" id="${x}">${split(WORDS[x])}</div>`).join("")}
    <div id="machines" class="layer"></div>
    <div class="line" id="ask">${WORDS.ask.map(split).join("<br>")}</div><div class="line" id="sumline">${split(WORDS.sum)}</div>
    <div id="icon"></div><div class="line" id="end"><span>Tally</span></div><div class="line" id="free"><span>${WORDS.end}</span></div><div class="line" id="more"><span>${WORDS.more}</span></div><div class="line" id="where"><span>github.com/JasonHMY/tally</span></div>
    <div id="total"></div><img id="tile" src="/icon-192.png"><svg id="strokes"></svg>
    <svg id="hand" viewBox="0 0 22 28"><path d="M3 2v18.2l4.6-4.3 2.9 6.9 3.3-1.4-2.9-6.7h6.3z"/></svg>`;
  const $ = (id) => document.getElementById(id);
  const frame = document.querySelector("iframe");
  const inside = () => frame.contentDocument;
  const loaded = new Promise((ok) => frame.addEventListener("load", ok)); // looked into before that, it is not told that it is the panel
  const seen = new Map();
  let now = 0;
  // What moves inside of the page goes by the clock of the film.
  const hold = () => {
    for (const a of inside().getAnimations({ subtree: true })) {
      if (!seen.has(a)) { seen.set(a, now); a.pause(); }
      a.currentTime = (now - seen.get(a)) * 1000;
      if (a.currentTime >= a.effect.getComputedTiming().endTime) a.finish();
    }
  };
  const settle = async () => {
    for (let calm = 0; calm < 8;) {
      hold();
      calm = inside().querySelector("#view[aria-busy=true]") ? 0 : calm + 1;
      await new Promise((ok) => setTimeout(ok, 12));
    }
  };

  /* ---------- how things move. Everything goes the way of the panel of the app: off softly, there without a bounce. */
  const go = (start, rate = 10) => { const t = now - start; return t <= 0 ? 0 : 1 - (1 + rate * t) * Math.exp(-rate * t); };
  const leave = (start, time = 0.24) => { const k = Math.min(1, Math.max(0, (now - start) / time)); return k * k * (3 - 2 * k); };
  const mix = (a, b, k) => a + (b - a) * k;
  const put = (el, { x = 0, y = 0, s = 1, o = 1 }) => { el.style.transform = `translate(${x}px, ${y}px) scale(${s})`; el.style.opacity = o; el.style.visibility = o < 0.002 ? "hidden" : ""; };
  /** Words come one after the other and go together. */
  const words = (id, from, to) => {
    const gone = leave(to), all = [...$(id).querySelectorAll("span")], gap = Math.min(0.07, 0.32 / all.length);
    all.forEach((el, i) => { const k = go(from + i * gap, 12); put(el, { y: 16 * (1 - k) - 10 * gone, o: Math.min(1, k * 1.4) * (1 - gone) }); });
  };
  const spring = () => ({ value: 0, speed: 0, target: 0 });
  const tick = (s, time, rate) => { // the one of Panel.swift
    const off = s.value - s.target, push = s.speed + rate * off, left = Math.exp(-rate * time);
    s.value = s.target + (off + push * time) * left;
    s.speed = (s.speed - rate * push * time) * left;
  };
  const [card, strokes, near] = [spring(), spring(), spring()];
  near.value = near.target = 1;

  /* ---------- the five strokes: middle, angle, length and width, wherever they are */
  const POSTS = [[4.5, 12.5, 9.8, 2.2], [8.1, 12.45, 13.1, 2.6], [12.15, 12.35, 16.5, 3.1], [16.9, 12, 20, 3.8]]; // as in small.svg
  const inMark = (x, y, size) => {
    const u = size / 24, at = (px, py) => ({ x: x + (px - 12) * u, y: y + (py - 12) * u });
    return POSTS.map(([px, py, h, w]) => ({ ...at(px, py), a: -Math.PI / 2, l: (h - w) * u, w: w * u, cut: 0 }))
      .concat({ ...at(12.25, 10.4), a: Math.atan2(-9, 19.3), l: 21.3 * u, w: 1.5 * u, cut: 0.85 * u });
  };
  const inIcon = (() => { // as in icon.svg
    const u = 146 / 1024, at = (x, y) => [197 + x * u, 172 + y * u];
    const posts = [[183, 573, 382, 90], [340, 574, 540, 120], [542, 573, 742, 156], [792, 540, 948, 200]].map(([x, y, h, w]) => { const [px, py] = at(x, y); return { x: px, y: py, a: -Math.PI / 2, l: (h - w) * u, w: w * u, cut: 0 }; });
    const [x, y] = at(536, 477);
    return posts.concat({ x, y, a: Math.atan2(-486, 1040), l: 960 * u, w: 62 * u, cut: 34 * u });
  })();
  const between = (p, q, k, arc = 0) => ({ x: mix(p.x, q.x, k) + arc * Math.sin(Math.PI * k), y: mix(p.y, q.y, k), a: mix(p.a, q.a, k), l: mix(p.l, q.l, k), w: mix(p.w, q.w, k), cut: mix(p.cut, q.cut, k) });
  const draw = (all, colour) => {
    const line = (s, more = 0) => { const [dx, dy] = [(Math.cos(s.a) * s.l) / 2, (Math.sin(s.a) * s.l) / 2]; return s.l < 0.3 ? "" : `<path d="M${s.x - dx} ${s.y - dy}L${s.x + dx} ${s.y + dy}" stroke-width="${s.w + more}"/>`; };
    const light = all[4];
    $("strokes").innerHTML = light ? `<mask id="cut" maskUnits="userSpaceOnUse" x="0" y="0" width="${W}" height="720"><rect width="${W}" height="720" fill="#fff" stroke="none"/><g stroke="#000">${line(light, 2 * light.cut)}</g></mask><g mask="url(#cut)">${all.slice(0, 4).map((s) => line(s)).join("")}</g>${line(light)}` : "";
    $("strokes").style.color = colour;
  };

  const MACHINES = [["laptop", 20], ["desktop", 195], ["server", 370]];
  const FROM = [0, 0, 1, 1, 2]; // which machine a stroke comes from
  const LAND = 0.42; // how long a stroke is on its way until it counts
  let costs, money;

  window.film = {
    ready: async () => {
      await loaded;
      const ask = async (more = "") => (await fetch("/api/overview?range=today" + more)).json();
      const all = await ask();
      money = (n) => n.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
      costs = [];
      for (const [id, x] of MACHINES) {
        const { by_model: models } = await ask("&device=" + id);
        const it = all.by_device.find((d) => d.id === id);
        costs.push(it.cost);
        const shares = ["anthropic", "openai", "google"].map((p) => [p, models.filter((m) => m.provider === p).reduce((n, m) => n + m.cost, 0)]).filter(([, n]) => n);
        const colour = { anthropic: "#ff8d28", openai: "#00c8b3", google: "#6155f5" };
        $("machines").insertAdjacentHTML("beforeend", `<div class="machine" style="left:${x}px"><svg viewBox="0 0 150 120">${SHAPES[id]}</svg><b></b><div class="share">${shares.map(([p, n]) => `<i style="flex:${n};background:${colour[p]}"></i>`).join("")}</div><em>${lang === "zh" ? it.label : it.label_en}</em></div>`);
      }
      $("icon").innerHTML = await (await fetch("/icon.svg")).text();
      while (!inside().querySelector(".figures b")) await new Promise((ok) => setTimeout(ok, 50));
      await document.fonts.ready;
      $("sum").textContent = inside().querySelector(".figures b").textContent;
      if ($("sum").textContent !== money(costs.reduce((a, b) => a + b))) throw new Error("the machines do not add up to " + $("sum").textContent);
      $("clock").textContent = window.clock;
      await settle();
    },
    /** Where the middle of something is, on the stage. */
    at: (what) => {
      const zoom = 1.15 + 0.47 * near.target; // where it will be once the camera has come to rest
      const on = (x, y) => [W / 2 + (x - W / 2) * zoom, y * zoom];
      if (what === "item") return on(W / 2 - 14, 21);
      if (Array.isArray(what)) return what;
      const { left, top, width, height } = inside().querySelector(what).getBoundingClientRect();
      return on(50 + left + Math.min(width / 2, 120), 39 + top + height * 0.6);
    },
    press: async (what) => {
      if (what === "item") { card.target = strokes.target = 1 - card.target; near.target = 1 - card.target; return; }
      inside().querySelector(what).click();
      await settle();
    },
    draw: (time, step, [x, y], pressed, seen) => {
      now = time;
      hold();
      const open = card.target === 1;
      tick(card, step, open ? 20 : 27);
      tick(strokes, step, open ? 23 : 17);
      tick(near, step, open ? 9 : 6);

      /* the machines: they work at first, give their strokes, and make room */
      const back = now - T.again;
      const early = back > 0 ? now - T.length : now; // the end is the beginning
      costs.forEach((cost, i) => {
        const el = document.querySelectorAll(".machine")[i];
        const ticks = [[0.35, 0.8, 1.25, 1.95], [0.15, 0.65, 1.5, 2.1], [0.5, 1.05, 1.7]][i];
        const done = ticks.reduce((n, at) => n + (early < at ? 0 : 1 - (1 - Math.min(1, (early - at) / 0.3)) ** 4), 0) / ticks.length;
        el.querySelector("b").textContent = money(cost * (0.72 + 0.28 * done));
        el.querySelector(".share").style.transform = `scaleX(${0.72 + 0.28 * done})`;
        el.querySelectorAll(".light").forEach((l) => l.classList.toggle("on", ticks.some((at) => early >= at && early < at + 0.28)));
        const out = leave(T.home + i * 0.05, 0.34), come = go(T.again + 0.16 + i * 0.07, 11);
        const given = FROM.reduce((n, from, j) => (from === i ? n + Math.max(0, 1 - Math.abs(now - T.strokes[j] - 0.06) / 0.14) : n), 0);
        put(el, back > 0 ? { y: 40 * (1 - come), o: Math.min(1, come * 1.3) } : { y: 46 * out - 3 * Math.min(1, given), o: 1 - out });
      });
      if (back > 0) words("ask", T.again + 0.2, 99);
      else words("ask", -9, T.strokes[0] - 0.05);
      words("sumline", T.strokes[4] + 0.35, T.home - 0.22);

      /* the menu bar and the panel */
      const bar = go(T.home, 11), off = leave(T.icon + 0.02, 0.3);
      const zoom = 1.15 + 0.47 * near.value;
      $("world").style.transform = `translateY(${-60 * (1 - bar) - 60 * off}px) scale(${zoom})`;
      $("clock").style.right = `${(W - W / zoom) / 2 + 14}px`;
      $("world").style.visibility = bar && off < 1 ? "" : "hidden";
      for (const id of ["panel", "shadow"]) {
        $(id).style.transform = `scale(${0.14 + 0.86 * card.value})`;
        $(id).style.opacity = Math.min(1, card.value * 2.5);
        $(id).style.visibility = card.value < 0.001 || off === 1 || !bar ? "hidden" : "";
      }
      $("veil").style.opacity = Math.min(1, Math.max(0, card.value * 1.6 - 0.6));
      words("all", T.open + 0.35, T.server - 0.06);
      words("one", T.server + 0.2, T.back - 0.06);
      words("time", T.back + 0.2, T.close - 0.05);

      /* the strokes: from the machines into the mark, into the menu bar, into the panel and back, into the icon */
      const box = $("item").getBoundingClientRect(), way = strokes.value;
      const from = [box.left / zoom - (W / 2) * (1 / zoom - 1) + 8, 7.5, 18], to = [73.33, 48.08, 27.56]; // where the icon lies around them, see Marks.swift
      const [l, t, s] = from.map((v, i) => v + (to[i] - v) * way);
      const atHome = inMark(W / 2 + (l + s / 2 - W / 2) * zoom, (t + s / 2) * zoom - 60 * off, s * zoom);
      const big = inMark(W / 2, 298, 150);
      const moved = go(T.home, 9);
      const all = big.map((target, i) => {
        const start = T.strokes[i], machine = MACHINES[FROM[i]][1] + 75 + (FROM[i] < 2 ? (i % 2 ? 9 : -9) : 0);
        const grown = Math.min(1, Math.max(0, (now - start) / 0.12));
        const rest = { x: machine, y: (FROM[i] === 2 ? 424 : 440) - 17 * grown, a: -Math.PI / 2, l: 26 * grown, w: 8, cut: 0 };
        const k = go(start + 0.08, 9.5);
        const s1 = between(rest, target, k, [-26, -14, 10, 20, 34][i]);
        const s2 = between(s1, atHome[i], moved);
        const into = go(T.icon + i * 0.045, 9);
        return now < T.icon ? s2 : between(atHome[i], inIcon[i], into, [-10, -4, 4, 10, 0][i]);
      });
      const into = go(T.icon, 9), white = Math.min(1, into * 1.5), gone = leave(T.again);
      if (now >= T.strokes[0] && now < T.icon + 1.2) draw(all, `rgb(${mix(28, 255, white)} ${mix(22, 253, white)} ${mix(51, 255, white)})`);
      else draw([], "");
      $("strokes").style.opacity = now > T.icon ? 1 - leave(T.icon + 0.8, 0.24) : 1 - Math.min(1, Math.max(0, (way - 0.3) * 2.2));
      put($("tile"), { x: W / 2 + (l + (s * 0.58) / 24 - W / 2) * zoom, y: (t + (s * 0.8) / 24) * zoom, s: (s * zoom * 20.9) / 24 / 96, o: now > T.icon ? 0 : Math.min(1, way * 2.2) });
      $("slot").innerHTML = open && way > 0.7 ? '<path d="M6.5 14.5L12 9l5.5 5.5"/>' : "";
      $("item").style.setProperty("--on", Math.min(1, Math.max(card.value, way) * 3));

      /* the sum: it grows with each machine and ends as the figure in the menu bar */
      const landed = [1, 3, 4].map((last, i) => { const k = Math.min(1, Math.max(0, (now - T.strokes[last] - LAND) / 0.45)); return costs[i] * (1 - (1 - k) ** 4); });
      $("total").textContent = money(landed.reduce((a, b) => a + b));
      const label = $("sum").getBoundingClientRect(), wide = $("total").offsetWidth;
      const size = mix(1, (13.5 * zoom) / 68, moved);
      const come = go(T.strokes[0] + 0.3, 12);
      put($("total"), { x: mix(W / 2 - wide / 2, label.left, moved), y: mix(104 + 12 * (1 - come), label.top + (label.height - 13.5 * zoom) / 2, moved), s: size, o: now < T.home + 0.9 ? Math.min(1, come * 1.3) : 0 });
      $("sum").style.opacity = now < T.home + 0.9 ? 0 : 1;

      /* the end */
      const tile = go(T.icon + 0.05, 9);
      put($("icon"), { s: mix(0.72, 1, tile) - 0.06 * gone, o: Math.min(1, tile * 1.6) * (1 - gone) });
      $("icon").querySelectorAll(".mark").forEach((m) => { m.style.opacity = leave(T.icon + 0.72, 0.24); });
      ["end", "free", "more", "where"].forEach((id, i) => words(id, T.icon + 0.5 + i * 0.11, T.again));

      const shown = leave(T.open - 1, 0.2) * (1 - leave(T.close + 0.25, 0.2));
      $("hand").style.transform = `translate(${x - 3}px, ${y - 2}px) scale(${pressed ? 1.05 : 1.2})`;
      $("hand").style.opacity = shown;
      return seen && new Promise((ok) => requestAnimationFrame(() => requestAnimationFrame(ok)));
    },
  };
}

const stills = only?.split(",").map(Number);
const LENGTH = stills ? Math.max(...stills) + 1 / FPS : T.length;

const chrome = await startChrome();
const page = await chrome.open(PAGE + "manifest.webmanifest", { w: W, h: H, scale: 2, lang, panel: true, still: false });
await page.until("body");
const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: process.env.CLOCK || "America/Los_Angeles" }).format(new Date());
await page.run(`window.clock = ${JSON.stringify(clock)}; (${build})(${JSON.stringify({ STAGE, SHAPES, WORDS, T, W, lang })}); film.ready()`);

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
  await page.run(`film.draw(${time}, ${n ? 1 / FPS : 0}, [${hand}], ${PLAN.some((p) => Math.abs(time - p.press) < 0.07)}, ${seen})`);
  if (stills) {
    if (seen) writeFileSync(`${out}-${time.toFixed(2).padStart(5, "0")}.png`, await page.shot("png"));
    continue;
  }
  if (!film.stdin.write(await page.shot("jpeg", 96))) await once(film.stdin, "drain");
}
if (film) { film.stdin.end(); await once(film, "close"); }
await chrome.stop();
