/* Tally: the name in a row becomes the title of its page, and goes back to the row on the way back. */

import { spring } from "./dom.js";

/** Where a name of one line stands, and what it looks like. Nothing where it goes over several, or cannot be seen. */
function piece(el, box) {
  if (!el || box.bottom < 0 || box.top > innerHeight || !box.width) return null;
  const { font, letterSpacing, color, backgroundColor, borderRadius } = getComputedStyle(el);
  return { el, box, font, letterSpacing, color, backgroundColor, borderRadius };
}

function name(el) {
  const text = el?.firstChild;
  if (text?.nodeType !== 3) return null;
  const range = document.createRange();
  range.selectNodeContents(text);
  return range.getClientRects().length === 1 ? piece(el, range.getBoundingClientRect()) : null;
}

/** The name, and the dot in its colour where there is one: beside it, or before the company it is listed under. */
function parts(text, dot) {
  const said = name(text);
  return said && { text: text.firstChild.data.trim(), name: said, dot: dot ? piece(dot, dot.getBoundingClientRect()) : null };
}

export const inTitle = (title) => parts(title.querySelector("span"), title.querySelector(".dot"));

export function inRow(view, act, val) {
  const row = [...view.querySelectorAll(`.row[data-act="${act}"]`)].find((x) => x.dataset.val === val);
  let over = row?.closest("li");
  while (over && !over.matches(".group")) over = over.previousElementSibling;
  return row ? parts(row.querySelector(".name b"), row.querySelector(".dot") || over?.querySelector(".dot")) : null;
}

let landed = null;

/** From one place to the other, as a copy that looks as in the title: the letters are drawn once, at their largest. up: into the title. */
export function fly(from, to, up) {
  landed?.();
  const timing = spring();
  if (!timing || !from || from.text !== to?.text) return;
  if (!up) timing.duration *= 0.67; // what goes is quicker than what comes
  const copies = [], runs = [];
  const move = (a, b, text) => {
    if (!b) return;
    // What stands there comes when the copy has arrived: at once where it is the same to the eye, or else while the copy goes.
    const swap = up ? 0.99 : 0.75;
    if (!a) return runs.push(b.el.animate([{ opacity: 0 }, { opacity: 1 }], timing));
    const look = up ? b : a, copy = document.createElement("i");
    copy.setAttribute("aria-hidden", "true");
    copy.className = "flying";
    copy.textContent = text;
    const { left, top, width, height } = look.box;
    Object.assign(copy.style, { left: left + "px", top: top + "px", width: width + "px", height: height + "px" }, text
      ? { font: look.font, lineHeight: height + "px", letterSpacing: look.letterSpacing }
      : { background: look.backgroundColor, borderRadius: look.borderRadius });
    const at = ({ box, color }) => {
      const scale = box.width / width;
      return { transform: `translate(${box.left - left}px, ${box.top + (box.height - height * scale) / 2 - top}px) scale(${scale})`, color };
    };
    document.body.append(copy);
    copies.push(copy);
    runs.push(copy.animate([at(a), at(b)], { ...timing, fill: "both" }), copy.animate([{ opacity: 1 }, { opacity: 1, offset: swap }, { opacity: 0 }], { duration: timing.duration, fill: "both" }));
    runs.push(b.el.animate([{ opacity: 0 }, { opacity: 0, offset: swap }, { opacity: 1 }], timing.duration));
  };
  move(from.dot, to.dot, "");
  move(from.name, to.name, from.text);
  const land = landed = () => {
    if (landed === land) landed = null;
    runs.forEach((run) => run.cancel());
    copies.forEach((copy) => copy.remove());
  };
  runs.at(-1).finished.then(land, () => {});
}
