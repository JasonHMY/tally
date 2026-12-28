// The short film of the menu bar panel, from the real page over made-up data, picture by picture. Needs Chrome and ffmpeg.
//   TZ=America/Los_Angeles TALLY_HUB_CONFIG=/dev/null python3 server.py --demo --port 8798    (somewhere where the day is nearly over)
//   node contrib/film.mjs en film.mp4 [seconds of single pictures instead, like 0,1.5,3]
// For the README:  ffmpeg -i film.mp4 -vf fps=25,scale=720:-2 frames/%05d.png && img2webp -loop 0 -kmin 2 -kmax 4 -lossy -q 70 -m 4 -d 40 frames/*.png -o docs/screenshots/film.webp
import { spawn } from "node:child_process";
import { once } from "node:events";
import { writeFileSync } from "node:fs";
import { startChrome } from "./chrome.mjs";

const [lang = "en", out = "film.mp4", only] = process.argv.slice(2);
const PAGE = process.env.PAGE || "http://127.0.0.1:8798/";
const [W, H, FPS] = [540, 720, 60];
const WORDS = {
  en: { ask: "How much did your<br>coding agents<br>use today?", end: "Free and open source", date: "Sun Dec 27", mac: "Mac menu bar and browser" },
  zh: { ask: "AI 编程<br>今天用了多少？", end: "免费开源", date: "12月27日 周日", mac: "Mac 菜单栏和网页都能看" },
}[lang];

const STAGE = `
  * { box-sizing: border-box; margin: 0; }
  body { overflow: hidden; background: #dcd5f8; font-family: system-ui, "PingFang SC"; color: #1c1633; -webkit-font-smoothing: antialiased; }
  #world { position: absolute; inset: 0; transform-origin: 50% 0; }
  #ground { position: absolute; inset: 0; background: radial-gradient(130% 90% at 12% -12%, #f5f2ff, transparent 62%), #dcd5f8; }
  #bar { position: absolute; inset: 0 0 auto; height: 33px; background: rgb(255 255 255 / .42); font: 500 13.5px system-ui, "PingFang SC"; font-variant-numeric: tabular-nums; }
  #item { position: absolute; left: 50%; top: 4px; height: 25px; padding: 0 9px 0 31px; border-radius: 13px; transform: translateX(-50%); line-height: 25px; }
  #item::before { content: ""; position: absolute; inset: 0; border-radius: inherit; background: rgb(52 32 130 / .16); opacity: var(--on, 0); }
  #item svg { position: absolute; left: 8px; top: 3.5px; width: 18px; height: 18px; }
  svg { fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; overflow: visible; }
  #clock { position: absolute; right: 16px; line-height: 33px; }
  #words, #end { position: absolute; left: 0; right: 0; top: 150px; text-align: center; font-weight: 700; font-size: 32px; line-height: 1.24; letter-spacing: -.02em; }
  #end { opacity: 0; top: 122px; } #end img { display: block; width: 76px; margin: 0 auto 12px; } #end small { display: block; margin-top: 6px; font-size: 15px; font-weight: 500; letter-spacing: 0; color: #5b5478; }
  #panel { position: absolute; left: 50px; top: 39px; width: 440px; height: 640px; border-radius: 22px; transform-origin: 220px 0; overflow: hidden; background: #f5f3fb; }
  #shadow { position: absolute; left: 50px; top: 39px; width: 440px; height: 640px; border-radius: 22px; transform-origin: 220px 0; box-shadow: 0 0 0 .5px rgb(52 32 130 / .16), 0 3px 6px -1px rgb(52 32 130 / .08), 0 12px 24px -4px rgb(52 32 130 / .14), 0 32px 56px -10px rgb(52 32 130 / .3); }
  iframe { border: 0; width: 440px; height: 640px; display: block; }
  #strokes { position: absolute; width: 18px; height: 18px; left: 0; top: 0; transform-origin: 0 0; }
  #hand { position: absolute; left: 0; top: 0; width: 22px; height: 28px; transform-origin: 3px 2px; filter: drop-shadow(0 1.5px 2px rgb(28 22 51 / .35)); }
  #hand path { fill: #111; stroke: #fff; stroke-width: 1.5; }`;
const MARK = '<path d="M3.6 4v10M7.2 4v10M10.8 4v10M14.4 4v10M1.6 12.6L16.4 5.4"/>';

/* Runs in the page. */
function build({ STAGE, MARK, WORDS, W }) {
  document.head.innerHTML = `<style>${STAGE}</style>`;
  document.body.innerHTML = `<div id="ground"></div><div id="world">
    <div id="words">${WORDS.ask}</div><div id="end"><img src="/icon.svg">Tally<small>${WORDS.end}<br>${WORDS.mac}</small></div>
    <div id="bar"><div id="item"><svg id="slot" viewBox="0 0 18 18"></svg><span id="sum"></span></div><div id="clock"></div></div>
    <div id="shadow"></div><div id="panel"><iframe src="/#range=today"></iframe></div>
    <svg id="strokes" viewBox="0 0 18 18">${MARK}</svg>
    <svg id="hand" viewBox="0 0 22 28"><path d="M3 2v18.2l4.6-4.3 2.9 6.9 3.3-1.4-2.9-6.7h6.3z"/></svg></div>`;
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
  const spring = () => ({ value: 0, speed: 0, target: 0 });
  const tick = (s, time, rate) => { // the one of Panel.swift
    const off = s.value - s.target, push = s.speed + rate * off, left = Math.exp(-rate * time);
    s.value = s.target + (off + push * time) * left;
    s.speed = (s.speed - rate * push * time) * left;
  };
  const [card, strokes, near] = [spring(), spring(), spring()];
  near.value = near.target = 1;
  let ended = false;

  window.film = {
    ready: async () => {
      await loaded;
      while (!inside().querySelector(".figures b")) await new Promise((ok) => setTimeout(ok, 50));
      await document.fonts.ready;
      $("sum").textContent = inside().querySelector(".figures b").textContent;
      $("clock").textContent = WORDS.date + " " + window.clock;
      await settle();
    },
    /** Where the middle of something is, on the stage. */
    at: (what) => {
      if (what === "item") return [W / 2 - 14, 21];
      if (Array.isArray(what)) return what;
      const { left, top, width, height } = inside().querySelector(what).getBoundingClientRect();
      return [50 + left + width / 2, 39 + top + height * 0.6];
    },
    press: async (what) => {
      if (Array.isArray(what)) return;
      if (what === "item") { ended = card.target === 1; card.target = strokes.target = 1 - card.target; near.target = 1 - card.target; return; }
      inside().querySelector(what).click();
      await settle();
    },
    draw: (time, step, [x, y], pressed, again) => {
      now = time;
      hold();
      const open = card.target === 1;
      tick(card, step, open ? 20 : 27);
      tick(strokes, step, open ? 23 : 17);
      tick(near, step, open ? 9 : 6);
      const zoom = 1 + 0.62 * near.value;
      $("world").style.transform = `scale(${zoom})`;
      for (const id of ["panel", "shadow"]) {
        $(id).style.transform = `scale(${0.14 + 0.86 * card.value})`;
        $(id).style.opacity = Math.min(1, card.value * 2.5);
        $(id).style.visibility = card.value < 0.001 ? "hidden" : "";
      }
      const box = $("item").getBoundingClientRect(), way = strokes.value;
      const from = [box.left / zoom - (W / 2) * (1 / zoom - 1) + 8, 7.5, 18], to = [73, 50, 22];
      const [l, t, s] = from.map((v, i) => v + (to[i] - v) * way);
      $("strokes").style.transform = `translate(${l}px, ${t}px) scale(${s / 18})`;
      $("slot").innerHTML = open && way > 0.7 ? '<path d="M5 10.8L9 7l4 3.8"/>' : "";
      $("item").style.setProperty("--on", Math.min(1, Math.max(card.value, way) * 3));
      $("words").style.opacity = ended ? Math.max(0, again * 2 - 1) : Math.max(0, 1 - card.value * 2);
      $("end").style.opacity = ended ? Math.max(0, 1 - card.value * 8) * Math.max(0, 1 - again * 2) : 0;
      $("hand").style.transform = `translate(${x - 3}px, ${y - 2}px) scale(${pressed ? 0.88 : 1})`;
      return new Promise((ok) => requestAnimationFrame(() => requestAnimationFrame(ok)));
    },
  };
}

// when, and what the hand goes to and presses
const RANGE = '[data-act=range][data-val="7d"]', NAMES = "[data-act=view][data-val=names]";
const HOME = [384, 296];
const PLAN = [
  { press: 1.3, to: "item", way: 0.75 },
  { press: 3.3, to: RANGE, way: 0.7 },
  { press: 5.1, to: NAMES, way: 0.65 },
  { press: 7.8, to: "item", way: 0.7 },
  { press: 10.4, to: HOME, way: 0.9 },
];
const stills = only?.split(",").map(Number);
const LENGTH = stills ? Math.max(...stills) + 1 / FPS : 11;

const chrome = await startChrome();
const page = await chrome.open(PAGE + "manifest.webmanifest", { w: W, h: H, scale: 2, lang, panel: true, still: false });
await page.until("body");
const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: process.env.CLOCK || "America/Los_Angeles" }).format(new Date());
await page.run(`window.clock = ${JSON.stringify(clock)}; (${build})(${JSON.stringify({ STAGE, MARK, WORDS, W })}); film.ready()`);

const film = stills ? null : spawn("ffmpeg", ["-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", String(FPS), "-c:v", "mjpeg", "-i", "-",
  "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p", "-c:v", "libx264", "-preset", "slow", "-crf", "16", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-movflags", "+faststart", out], { stdio: ["pipe", "inherit", "inherit"] });
let hand = HOME, from = hand, goal = null, picture = null, quiet = 0;
for (let n = 0; n < LENGTH * FPS; n++) {
  const time = n / FPS;
  const next = PLAN.find((p) => time <= p.press + 1e-6);
  const start = next ? next.press - 0.12 - next.way : Infinity;
  if (time >= start && time < next.press) {
    if (!goal) [goal, from] = [await page.run(`film.at(${JSON.stringify(next.to)})`), hand];
    const k = Math.min(1, (time - start) / next.way), eased = k * k * k * (k * (6 * k - 15) + 10);
    hand = [from[0] + (goal[0] - from[0]) * eased, from[1] + (goal[1] - from[1]) * eased - Math.sin(Math.PI * eased) * 10];
  }
  const due = PLAN.find((p) => Math.abs(time - p.press) < 0.5 / FPS);
  if (due) { goal = null; await page.run(`film.press(${JSON.stringify(due.to)})`); }
  const down = PLAN.some((p) => p.to !== HOME && Math.abs(time - p.press) < 0.07);
  await page.run(`film.draw(${time}, ${n ? 1 / FPS : 0}, [${hand}], ${down}, ${Math.max(0, Math.min(1, (time - 10.4) / 0.5))})`);
  if (stills) {
    if (stills.some((t) => Math.abs(t - time) < 0.5 / FPS)) writeFileSync(`${out}-${time.toFixed(2)}.png`, await page.shot("png"));
    continue;
  }
  // Nothing moves for long stretches.
  const busy = PLAN.some((p) => time > p.press - 1 && time < p.press + 1.4) || !picture;
  if (busy) picture = await page.shot("jpeg", 96);
  if (!film.stdin.write(picture)) await once(film.stdin, "drain");
}
if (film) { film.stdin.end(); await once(film, "close"); }
await chrome.stop();
