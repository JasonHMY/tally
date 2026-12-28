/* Tally: the five strokes in the corner. They are counted when the page opens, and once more each time they are pressed. */

const still = matchMedia("(prefers-reduced-motion: reduce)");
const EASE = "cubic-bezier(.32,.72,0,1)";
const FULL = 5;
const OUT = 134;
let marks;
let count = FULL;

function mark(n, delay, fill = "both") {
  const last = n === FULL - 1;
  marks[n].animate([{ transform: last ? "scale(0)" : "scaleY(0)", opacity: 0 }, { opacity: 1, offset: 0.25 }, { transform: "none", opacity: 1 }],
    { duration: last ? 420 : 280, delay, easing: EASE, fill });
}

export function press(el) {
  if (!marks || still.matches) return;
  el.animate([{ transform: "none" }, { transform: "scale(.92)", offset: 0.3 }, { transform: "none" }], { duration: 240, easing: "ease-out" });
  if (count === FULL) {
    for (const m of marks) {
      m.getAnimations().forEach((x) => x.cancel());
      m.animate([{ opacity: 1 }, { opacity: 0 }], { duration: OUT, fill: "both" });
    }
    count = 0;
    mark(0, OUT, "forwards"); // it goes with the others before it comes back
  } else mark(count, 90);
  count += 1;
}

export async function showBrand(el) {
  const answer = await fetch("/icon.svg").catch(() => null);
  if (!answer?.ok) return;
  el.innerHTML = await answer.text();
  marks = [...el.querySelectorAll(".mark")];
  if (!still.matches) marks.forEach((_, n) => mark(n, 300 + n * 80 + (n === FULL - 1 ? 60 : 0)));
}
