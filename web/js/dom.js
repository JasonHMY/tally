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
  if (from.matches("input, select") && from !== document.activeElement && from.dataset.own === undefined) {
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

/** Draw, and let every keyed row that ends up elsewhere slide there. `fresh`: another page, nothing in it has moved. */
export function glide(host, draw, fresh = false) {
  const rows = () => [...host.querySelectorAll("li[data-key]:not(.dragged)")];
  const style = getComputedStyle(document.documentElement);
  const was = new Map(fresh || still.matches ? [] : rows().map((x) => [x.dataset.key, x.getBoundingClientRect().top]));
  draw();
  if (!was.size) return;
  const duration = parseFloat(style.getPropertyValue("--motion-spring-standard-ms")) * (parseFloat(style.getPropertyValue("--motion-scale")) || 1);
  const easing = style.getPropertyValue("--motion-spring-standard-easing").trim();
  for (const x of rows()) {
    const by = was.get(x.dataset.key) - x.getBoundingClientRect().top;
    if (Math.abs(by) > 1 && Math.abs(by) < innerHeight) x.animate([{ transform: `translateY(${by}px)` }, { transform: "none" }], { duration, easing: CSS.supports("transition-timing-function", easing) ? easing : "ease-out" });
    else if (!was.has(x.dataset.key)) x.animate([{ opacity: 0 }, { opacity: 1 }], { duration: duration / 2 });
  }
}
