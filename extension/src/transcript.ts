/** The transcript next to the video: the spoken line is marked and kept in view, a click jumps there. */
import type { Transcript } from "./api.js";
import { $, clock, element } from "./dom.js";

interface Row { start: number; text: string; button: HTMLButtonElement }

const view = $("line-area");
const list = $("lines");
const followButton = $("follow");

let rows: Row[] = [];
let muted = new Set<number>(); // start times already shown
let current = -1;
let following = true;
let onJump: (seconds: number) => void = () => {};

let ask: (query: string) => void = () => {};
/** For a subject that is not in the transcript with these words. */
export const onAsk = (action: typeof ask) => { ask = action; };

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
  findText.value = "";
  find("");
  setFollowing(true);
}

function makeRow(start: number, text: string, className = "line"): Row {
  const button = element("button", className);
  button.append(element("time", "", clock(start)), element("span", "", text));
  button.onclick = () => {
    if (filtering) showMatches(false); // back to the whole transcript, at this spot
    setFollowing(true);
    onJump(start);
    scrollToCurrent();
  };
  return { start, text, button };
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
  $("find").hidden = false;
  if (words.length) find(findText.value);
  else countLines();
}

/** For the download: how many lines there are, and how many the filter finds. */
export const counts = () => ({ lines: rows.length, matching: matches.size });
export const wanted = () => findText.value.trim();
/** Remembers what is found now, so typing on does not change it. */
export function isFound() {
  const found = new Set([...matches].map((i) => `${rows[i]!.start} ${rows[i]!.text}`));
  return (line: { start: number; text: string }) => found.has(`${line.start} ${line.text}`);
}

export const isEmpty = () => rows.length === 0;

function setFollowing(on: boolean) {
  following = on;
  followButton.hidden = on || current < 0 || filtering;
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
  if (!button || !following || filtering) return;
  const top = button.offsetTop - view.clientHeight / 3;
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  view.scrollTo({ top, behavior: smooth && !calm ? "smooth" : "instant" });
}

// ---------- find ----------

const findText = $<HTMLInputElement>("find-text");
const toggle = $("find-toggle");
let words: string[] = [];
let matches: Set<number> = new Set(); // indexes of rows
let filtering = false; // only the matching lines are visible

const plain = (text: string) => text.toLowerCase().replace(/[\u2018\u2019]/g, "'").replace(/\s+/g, " ").trim();

const countLines = () => { $("find-count").textContent = `${rows.length.toLocaleString("en")} lines`; };

/** Lines with all the words, and places where the words run on into the next line. */
function find(text: string) {
  const wanted = plain(text);
  for (const i of matches) highlight(rows[i], []);
  words = wanted ? wanted.split(" ") : [];
  matches = new Set();
  let count = 0;
  if (words.length) {
    const texts = rows.map((r) => plain(r.text));
    texts.forEach((line, i) => {
      if (words.every((w) => line.includes(w))) {
        matches.add(i);
        count++;
        return;
      }
      const next = texts[i + 1];
      if (next === undefined) return;
      const at = `${line} ${next}`.lastIndexOf(wanted, line.length - 1);
      if (at < 0 || at + wanted.length <= line.length + 1) return;
      matches.add(i).add(i + 1);
      count++;
    });
    for (const i of matches) highlight(rows[i], words);
  }
  if (words.length) $("find-count").textContent = count === 1 ? "1 match" : `${count} matches`;
  else countLines();
  $("find-none").hidden = !words.length || count > 0 || !rows.length;
  $("find-none-text").textContent = `Nobody says "${text.trim()}" in these words.`;
  showMatches(words.length > 0);
}
$("find-ask").onclick = () => ask(findText.value.trim());

function highlight(row: Row | undefined, marked: string[]) {
  const span = row?.button.lastElementChild;
  if (!row || !span) return;
  if (!marked.length) {
    span.textContent = row.text;
    return;
  }
  const safe = [...marked].sort((a, b) => b.length - a.length)
    .map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/'/g, "['\u2018\u2019]"));
  // With one group, split gives the parts between and the matches in turn.
  span.replaceChildren(...row.text.split(new RegExp(`(${safe.join("|")})`, "gi"))
    .map((part, i) => (i % 2 ? element("mark", "", part) : part)));
}

function showMatches(on: boolean) {
  filtering = on;
  rows.forEach((r, i) => { r.button.hidden = on && !matches.has(i); });
  toggle.hidden = !words.length;
  toggle.textContent = on ? "Show all" : "Show matches";
  $("transcript-end").hidden = on;
  setFollowing(following);
  if (on) view.scrollTo({ top: 0 });
  else scrollToCurrent();
}

let typing: ReturnType<typeof setTimeout> | undefined;
findText.oninput = () => {
  clearTimeout(typing);
  typing = setTimeout(() => find(findText.value), 120);
};
toggle.onclick = () => showMatches(!filtering);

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
