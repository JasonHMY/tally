/* Tally: the chart and the figures over it move from what they showed to what they show now, so that the eye can follow:
   another time, another machine, one model alone. */

const still = matchMedia("(prefers-reduced-motion: reduce)");
const MOVE = 420;
const LATE = 120; // how much after the first bar the last one starts
const ease = (t) => 1 - (1 - Math.min(1, Math.max(0, t))) ** 4;
const mix = (a, b, k) => a + (b - a) * k;

let target = null; // what was drawn last
let from = null;
let clock = null;
let flat = false; // whether the two large figures stand beside each other. They stay so while they pass longer numbers

/* A mark is [middle, width, lower edge, upper edge], and there are as many for each bar as there are colours. */
function startOf(old, next) {
  if (old?.kind !== next.kind) return next.marks.map(([x, w]) => [x, w, next.foot, next.foot]);
  const { slots } = next;
  const count = next.marks.length / slots;
  const before = old.marks.length / slots;
  if (count === before) return old.marks;
  const step = (next.width - next.left) / count;
  return next.marks.map(([x], i) => {
    const near = Math.min(before - 1, Math.floor(((x - next.left) / (next.width - next.left)) * before));
    const [, w, low, up] = old.marks[near * slots + (i % slots)];
    return [x, Math.min(w, step), low, up];
  });
}

const progress = () => clock?.effect.getComputedTiming().progress ?? 1;

/** What can be seen right now, which is in between while something moves. */
function current() {
  const p = progress();
  if (p >= 1 || !target) return target;
  const time = p * (MOVE + LATE);
  const { plot, figures } = target;
  const last = plot ? plot.marks.length / plot.slots - 1 : 0;
  return {
    plot: plot && { ...plot, marks: plot.marks.map((mark, i) => {
      const k = ease((time - (last ? (LATE * Math.floor(i / plot.slots)) / last : 0)) / MOVE);
      return mark.map((n, j) => mix(from.marks[i][j], n, k));
    }) },
    figures: figures.map((x) => ({ ...x, n: x.n === null ? null : mix(from.figures.get(x.id) ?? x.n, x.n, ease(time / MOVE)) })),
  };
}

function put(view, { plot, figures }) {
  view.querySelectorAll(".two").forEach((x) => x.classList.toggle("flat", flat && progress() < 1));
  if (plot) view.querySelectorAll(".marks path").forEach((path, i) => path.setAttribute("d", plot.path(plot.marks, i)));
  if (plot) view.querySelectorAll(".plot circle").forEach((dot) => dot.setAttribute("cy", plot.marks[dot.dataset.mark][2]));
  view.querySelectorAll(".figures b").forEach((b, i) => {
    if (figures[i] && figures[i].n !== null) b.innerHTML = figures[i].html(figures[i].n);
  });
}

const same = (a, b) => a?.plot?.kind === b.plot?.kind && String(a?.plot?.marks) === String(b.plot?.marks) && String(a?.figures.map((x) => [x.id, x.n])) === String(b.figures.map((x) => [x.id, x.n]));

let next = null;

/** What the board draws: the chart, and the figures as { id, n, html }. */
export const shows = (board) => { next = board; };

/** After each drawing. `fresh`: another page, whose chart has nothing to do with the last one. */
export function flow(view, fresh = false) {
  const now = next;
  next = null;
  if (!now || fresh || still.matches) {
    clock?.cancel();
    clock = null;
    target = now;
    return;
  }
  if (!same(target, now)) {
    const seen = current();
    const resized = seen?.plot && now.plot && seen.plot.width !== now.plot.width;
    from = { marks: now.plot && startOf(seen?.plot, now.plot), figures: new Map(seen?.figures.map((x) => [x.id, x.n])) };
    target = now;
    clock?.cancel();
    // Only a clock. The browser keeps it, so it stands still with the page.
    clock = resized ? null : view.animate([], { duration: MOVE + LATE });
    const two = [...view.querySelectorAll(".two > *")].filter((x) => x.matches("button, div"));
    flat = two.every((x) => x.offsetTop === two[0].offsetTop);
    const mine = clock;
    if (mine) requestAnimationFrame(function step() {
      if (clock !== mine) return;
      put(view, current());
      if (progress() < 1) requestAnimationFrame(step);
    });
  } else target = now;
  if (progress() < 1) put(view, current());
}
