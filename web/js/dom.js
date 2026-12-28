/* Tally: change only what differs, so focus, scroll and running transitions survive a refresh. */

function patchNode(from, to) {
  if (from.nodeType !== to.nodeType || from.nodeName !== to.nodeName || from.dataset?.key !== to.dataset?.key) {
    from.replaceWith(to);
    return;
  }
  if (from.nodeType !== Node.ELEMENT_NODE) {
    if (from.nodeValue !== to.nodeValue) from.nodeValue = to.nodeValue;
    return;
  }
  for (const { name } of [...from.attributes]) {
    // An opened <details> stays open.
    if (!to.hasAttribute(name) && name !== "open") from.removeAttribute(name);
  }
  for (const { name, value } of to.attributes) if (from.getAttribute(name) !== value) from.setAttribute(name, value);
  const { value } = to; // read first: patching moves the options out of it
  patchChildren(from, to);
  if (from.matches("select") || (from.matches("input") && from !== document.activeElement && from.dataset.own === undefined)) {
    if (from.value !== value) from.value = value;
    if (from.type === "checkbox") from.checked = to.hasAttribute("checked");
  }
}

function patchChildren(from, to) {
  const next = [...to.childNodes];
  const old = [...from.childNodes];
  next.forEach((node, i) => (old[i] ? patchNode(old[i], node) : from.append(node)));
  old.slice(next.length).forEach((node) => node.remove());
}

export function patch(host, html) {
  const next = document.createElement("template");
  next.innerHTML = html;
  const focused = host.contains(document.activeElement) ? document.activeElement : null;
  patchChildren(host, next.content);
  if (!focused?.dataset.act || focused.isConnected) return;
  // Its row has moved and was drawn anew: the keyboard goes along.
  const { act, val } = focused.dataset;
  [...host.querySelectorAll("[data-act]")].find((x) => x.dataset.act === act && x.dataset.val === val)?.focus({ preventScroll: true });
}

const still = matchMedia("(prefers-reduced-motion: reduce)");

/** The design system's spring for what a script moves. Nothing when less movement is asked for. */
export function spring() {
  if (still.matches) return null;
  const style = getComputedStyle(document.documentElement);
  const easing = style.getPropertyValue("--motion-spring-standard-easing").trim();
  return {
    duration: parseFloat(style.getPropertyValue("--motion-spring-standard-ms")) * (parseFloat(style.getPropertyValue("--motion-scale")) || 1),
    easing: CSS.supports("transition-timing-function", easing) ? easing : "ease-out",
  };
}

/* What can move: cards, what stands in them, and rows. Each by itself, on top of how the one around it moves. */
const MOVES = ".card[data-key], .card > [data-key], li[data-key]:not(.dragged)";
const nameOf = (x) => [x.closest(".card")?.dataset.key, x.nodeName, x.dataset.key].join();

/** A card gets taller or lower only to the eye: a taller one is cut off at first, a lower one has more of itself under it. */
function resize(card, by, timing) {
  const { borderRadius, backgroundColor } = getComputedStyle(card);
  if (by < -1) card.animate([{ clipPath: `inset(0 0 ${-by}px 0 round ${borderRadius})` }, { clipPath: `inset(0 round ${borderRadius})` }], timing);
  if (by > 1 && by < card.offsetHeight) card.animate([{ boxShadow: `0 ${by}px 0 ${backgroundColor}` }, { boxShadow: `0 0 0 ${backgroundColor}` }], timing);
}

/** Draw, and let everything that ends up elsewhere slide there. `fresh`: another page, nothing in it has moved. */
export function glide(host, draw, fresh = false) {
  const all = () => [...host.querySelectorAll(MOVES)];
  const timing = fresh ? null : spring();
  const was = new Map(!timing ? [] : all().map((x) => [nameOf(x), x.getBoundingClientRect()]));
  draw();
  if (!was.size) return;
  const moved = new Map(all().map((x) => {
    const old = was.get(nameOf(x));
    if (!old) return [x, null];
    const { top, height } = x.getBoundingClientRect();
    if (x.matches(".card")) resize(x, old.height - height, timing);
    return [x, Math.abs(old.top - top) > innerHeight ? 0 : old.top - top];
  }));
  for (const [x, by] of moved) {
    const around = moved.get(x.parentElement?.closest(MOVES));
    if (by === null) {
      if (around !== null) x.animate([{ opacity: 0 }, { opacity: 0, offset: 0.35 }, { opacity: 1 }], { duration: timing.duration * 0.7 }); // once there is room
    } else if (Math.abs(by - (around || 0)) > 1) x.animate([{ transform: `translateY(${by - (around || 0)}px)` }, { transform: "none" }], timing);
  }
}
