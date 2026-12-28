/* Every icon of the page, on a grid of 24 by 24, its strokes in the order they are counted. The rules they are drawn by: docs/icons.md. */

const SHAPES = {
  overview: "M5 10.2v4|M9.7 8.2v7.6|M14.3 6.2v11.6|M19 4v16",
  names: "M12 3.4l7.5 3.6v9.9L12 20.5l-7.5-3.6V7z|M4.7 7.1L12 10.6l7.3-3.5|M12 10.6v9.7",
  sessions: "M7.5 4.5h9A3.5 3.5 0 0 1 20 8v5a3.5 3.5 0 0 1-3.5 3.5h-1.3L8 20v-3.5h-.5A3.5 3.5 0 0 1 4 13V8a3.5 3.5 0 0 1 3.5-3.5z",
  cache: "M12 4.2l8 3.8-8 3.8-8-3.8z|M4 14.2l8 3.8 8-3.8",
  calls: "M4.5 6.5h.01M9.5 6.5H20|M4.5 12h.01M9.5 12H20|M4.5 17.5h.01M9.5 17.5H20",
  open: "M19.5 13.5v3a3 3 0 0 1-3 3h-9a3 3 0 0 1-3-3v-9a3 3 0 0 1 3-3h3|M12 12l7.5-7.5|M15 4.5h4.5V9",
  settings: "M7 4v7.5M7 17.5V20|M4 14.5a3 3 0 1 0 6 0 3 3 0 1 0-6 0|M17 4v2.5M17 12.5V20|M14 9.5a3 3 0 1 0 6 0 3 3 0 1 0-6 0",
  back: "M14.5 6.5L9 12l5.5 5.5",
  close: "M6.5 6.5l11 11|M17.5 6.5l-11 11",
  grip: "M5 9.5h14|M5 14.5h14",
  down: "M6.5 9.5l5.5 5.5 5.5-5.5", // in chevron.svg, for what only takes a file
};

/** Each stroke is a path of its own with the length 1, so that they can be drawn one after the other. */
export const icon = (name) => `<svg viewBox="0 0 24 24" aria-hidden="true">${SHAPES[name].split("|").map((d, i) => `<path pathLength="1" style="--i:${i}" d="${d}"/>`).join("")}</svg>`;
