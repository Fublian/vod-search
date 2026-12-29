/** The transcript next to the video: the spoken line is marked and kept in view, a click jumps there. */
import type { Transcript } from "./api.js";
import { $, clock, element } from "./dom.js";

interface Row { start: number; button: HTMLButtonElement }

const view = $("transcript-view");
const list = $("lines");
const followButton = $("follow");

let rows: Row[] = [];
let muted = new Set<number>(); // start times already shown
let current = -1;
let following = true;
let onJump: (seconds: number) => void = () => {};

export let last = 0; // the newest segment we have, to ask only for what is new

export function onLineClick(action: (seconds: number) => void) {
  onJump = action;
}

export function clear() {
  rows = [];
  muted = new Set();
  current = -1;
  last = 0;
  list.replaceChildren();
  $("transcript-end").textContent = "";
  setFollowing(true);
}

function makeRow(start: number, text: string, className = "line"): Row {
  const button = element("button", className);
  button.append(element("time", "", clock(start)), element("span", "", text));
  button.onclick = () => {
    setFollowing(true);
    onJump(start);
  };
  return { start, button };
}

export function add(t: Transcript) {
  const added = t.lines.map((line) => makeRow(line.start, line.text));
  for (const [start, end] of t.muted) {
    if (muted.has(start) || start >= t.transcribed_until) continue;
    muted.add(start);
    added.push(makeRow(start, `Muted by Twitch until ${clock(end)}`, "line muted"));
  }
  last = t.last;
  if (!added.length) return;
  added.sort((a, b) => a.start - b.start);
  const inOrder = !rows.length || added[0]!.start >= rows[rows.length - 1]!.start;
  rows.push(...added);
  if (inOrder) {
    list.append(...added.map((r) => r.button));
  } else {
    rows.sort((a, b) => a.start - b.start);
    list.replaceChildren(...rows.map((r) => r.button));
    current = -1;
  }
}

export const isEmpty = () => rows.length === 0;

function setFollowing(on: boolean) {
  following = on;
  followButton.hidden = on || current < 0;
}

/** Index of the last row that started at this time. */
function rowAt(seconds: number): number {
  let low = 0, high = rows.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (rows[middle]!.start <= seconds) low = middle + 1;
    else high = middle;
  }
  return low - 1;
}

export function setTime(seconds: number) {
  const now = rowAt(seconds + 0.2);
  if (now === current) return;
  const jumped = Math.abs(now - current) > 5;
  mark(current, false);
  current = now;
  mark(now, true);
  if (following) scrollToCurrent(!jumped);
}

function mark(index: number, on: boolean) {
  const button = rows[index]?.button;
  button?.classList.toggle("now", on);
  if (on) button?.setAttribute("aria-current", "true");
  else button?.removeAttribute("aria-current");
}

/** A third from the top, so what comes next is visible too. */
export function scrollToCurrent(smooth = false) {
  const button = rows[current]?.button;
  if (!button || !following) return;
  const top = button.offsetTop - view.offsetTop - view.clientHeight / 3;
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  view.scrollTo({ top, behavior: smooth && !calm ? "smooth" : "instant" });
}

// Reading elsewhere: stop following until asked. These events only come from the user, never from scrollTo.
for (const event of ["wheel", "touchmove"]) {
  view.addEventListener(event, () => setFollowing(false), { passive: true });
}
view.addEventListener("pointerdown", (e) => {
  if (e.target === view) setFollowing(false); // the scroll bar
});
view.addEventListener("keydown", (e) => {
  if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", "Tab"].includes(e.key)) setFollowing(false);
});
followButton.onclick = () => {
  setFollowing(true);
  scrollToCurrent();
};
