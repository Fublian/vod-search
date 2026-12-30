/** Search all: one subject in all transcribed videos, or only those of some channels and a period. By words, or with AI. */
import * as api from "./api.js";
import type { Channels, Found, Item, Searched, VideoKey, Where } from "./api.js";
import { card } from "./card.js";
import { $, byline, element, message, picture, timeLeft } from "./dom.js";
import { onLibrary } from "./library.js";
import { platformFilter } from "./platforms.js";
import { openVideo } from "./sites.js";

const VIDEOS = 15, PLACES = 3, NAMES = 4; // shown at first

/** The handler jumps there and returns true if the panel already shows this video. */
let goHere: (key: VideoKey, seconds: number) => boolean = () => false;
export const onGo = (handler: typeof goHere) => { goHere = handler; };
let setUp = () => {};
export const onSetUp = (handler: typeof setUp) => { setUp = handler; };

interface Name { site: string; channel: string }
const who = ({ site, channel }: { site: string; channel: string | null }) => `${site}/${channel}`;
const many = (n: number, one: string) => `${n.toLocaleString("en")} ${one}${n === 1 ? "" : "s"}`;

// ---------- when ----------

const when = $<HTMLSelectElement>("all-when"); // hours, "any" or "dates"
const since = $<HTMLInputElement>("all-since"), until = $<HTMLInputElement>("all-until");

/** Midnight at the start of the day in this field, in this time zone. */
function day(field: HTMLInputElement, later = 0): number | null {
  if (!field.value) return null;
  const date = new Date(`${field.value}T00:00`);
  date.setDate(date.getDate() + later);
  return date.getTime() / 1000;
}

function period(): { since: number | null; until: number | null } {
  if (when.value === "dates") return { since: day(since), until: day(until, 1) };
  return { since: when.value === "any" ? null : Date.now() / 1000 - Number(when.value) * 3600, until: null };
}

/** The same rule as in the companion: a part of the video must be in this period. */
function isIn(item: Item, { since, until }: ReturnType<typeof period>): boolean {
  if (since === null && until === null) return true;
  if (!item.published) return false;
  return (since === null || (item.ended ?? item.published) >= since) && (until === null || item.published < until);
}

when.onchange = () => {
  $("all-dates").hidden = when.value !== "dates";
  void chrome.storage.local.set({ allWhen: when.value });
  changed();
};
since.onchange = until.onchange = changed;

// ---------- channels ----------

const chosen = new Map<string, Name>(); // none means all
const picker = $("all-picker"), pickButton = $("all-pick"), pickFilter = $<HTMLInputElement>("pick-filter");
let items: Item[] = [], followed: Channels["channels"] = [];

onLibrary((all: Item[]) => {
  items = all;
  void showSearchable();
});

const remembered = chrome.storage.local.get(["allWhen", "allMode"]).then(({ allWhen, allMode }) => {
  if (allWhen) when.value = allWhen as string;
  if (!when.value) when.value = "24";
  $("all-dates").hidden = when.value !== "dates";
  if (allMode === "ai") mode = "ai";
  for (const input of modes) input.checked = input.value === mode;
});

export async function showSearchable() {
  await remembered;
  followed = ((await chrome.storage.local.get("channels")).channels as Channels | undefined)?.channels ?? [];
  const known = new Set(items.filter((v) => v.percent).map(who));
  for (const name of chosen.keys()) if (!known.has(name)) chosen.delete(name);
  describe();
}

/** Which videos these choices are about, before anything is searched. */
function describe() {
  const at = period(), here = items.filter((v) => v.percent && (!chosen.size || chosen.has(who(v))) && isIn(v, at));
  const names = [...chosen.values()].map((c) => c.channel);
  $("all-pick-text").textContent = !names.length ? "All channels" : names.length < 3 ? names.join(", ") : `${names.length} channels`;
  pickButton.title = names.join(", ");
  pickButton.classList.toggle("on", names.length > 0);
  $("all-where").textContent = !items.some((v) => v.percent) ? "You can search here as soon as a video has been transcribed."
    : !here.length ? "No transcribed videos of these channels in this period."
    : `Searches ${many(here.length, "transcribed video")} of ${many(new Set(here.map(who)).size, "channel")}.`;
  void describeCost(here.length);
}

/** With AI: what pressing Search will take. It is always in view before that, because it costs time or money. */
let costOf = "";
async function describeCost(videos: number) {
  const now = JSON.stringify([mode, videos, when.value, since.value, until.value, [...chosen.keys()]]);
  if (now === costOf) return;
  costOf = now;
  const about = mode === "ai" && videos ? await api.peekCost({ channels: [...chosen.values()], ...period() }) : null;
  const text = about?.ai.ready ? await cost(about) : "";
  if (now !== costOf) return;
  $("all-cost").textContent = text;
  if (mode === "ai" && videos && !about) costOf = ""; // the companion is not running yet, so ask again later
}

async function cost({ ai, tokens, unread }: api.ManyAbout): Promise<string> {
  if (ai.private) return `The AI reads the most likely parts one by one. Takes ${howLong(6 + tokens / 1000)} and uses the graphics card.`;
  const speed = (await speeds())[ai.label];
  return `The AI reads the most likely parts one by one: about ${(Math.ceil(tokens / 1000) * 1000).toLocaleString("en")} tokens to ${ai.label}, which may charge you for it.`
    + (speed ? ` Takes ${howLong(speed * unread)}.` : "");
}

/** Those with something in this period first, then the others, then what is switched on but not transcribed yet. */
function drawPicker() {
  const at = period(), rows = new Map<string, Name & { videos: number; waiting: number; empty: boolean }>();
  for (const v of items) {
    if (!v.channel || !v.percent) continue;
    const row = rows.get(who(v)) ?? { site: v.site, channel: v.channel, videos: 0, waiting: 0, empty: false };
    if (isIn(v, at)) row.videos++;
    rows.set(who(v), row);
  }
  const names = new Map([...rows.keys()].map((name) => [name.toLowerCase(), name]));
  for (const c of followed) {
    if (!c.auto) continue;
    const row = rows.get(names.get(`${c.site}/${c.name}`.toLowerCase()) ?? "");
    if (row) row.waiting = c.waiting;
    else rows.set(`${c.site}/${c.name}`, { site: c.site, channel: c.name, videos: 0, waiting: c.waiting, empty: true });
  }
  const place = (r: { videos: number; empty: boolean }) => (r.videos ? 0 : r.empty ? 2 : 1);
  const sorted = [...rows].sort(([, a], [, b]) => place(a) - place(b) || a.channel.localeCompare(b.channel));
  $("pick-list").replaceChildren(...sorted.map(([name, r]) => {
    const row = element("label", `video channel${r.videos ? "" : " none"}`), text = element("span"), box = element("input");
    box.type = "checkbox";
    box.disabled = r.empty;
    box.checked = chosen.has(name);
    box.onchange = () => {
      if (box.checked) chosen.set(name, { site: r.site, channel: r.channel }); else chosen.delete(name);
      countPicked();
    };
    row.dataset.text = name.toLowerCase();
    text.append(element("b", "", r.channel), element("small", "", [
      r.videos ? many(r.videos, "video") : r.empty ? "nothing transcribed yet" : when.value === "any" ? "" : "none in this period",
      r.waiting ? `${r.waiting} waiting` : ""].filter(Boolean).join(", ")));
    row.append(picture(`logo-${r.site}`, `logo ${r.site}`), text, box);
    return row;
  }));
  platforms.count([...rows.values()].map((r) => r.site));
  filterPicker();
}

const platforms = platformFilter("pick-platforms", filterPicker);
const pickRows = () => [...$("pick-list").children] as HTMLElement[];
const shownBoxes = () => pickRows().filter((r) => !r.hidden).map((r) => r.querySelector("input")!).filter((b) => !b.disabled);

function filterPicker() {
  const words = pickFilter.value.toLowerCase().split(/\s+/).filter(Boolean);
  for (const row of pickRows()) row.hidden = !platforms.has(row.dataset.text!.split("/")[0]!) || !words.every((w) => row.dataset.text!.includes(w));
  $("pick-none").hidden = pickRows().some((r) => !r.hidden);
  $("pick-none").textContent = platforms.nothing(pickFilter.value.trim());
  countPicked();
}
pickFilter.oninput = filterPicker;

function countPicked() {
  const boxes = shownBoxes();
  $<HTMLButtonElement>("pick-shown").disabled = !boxes.some((b) => !b.checked);
  $("pick-shown").textContent = boxes.length && boxes.length < pickRows().filter((r) => !r.querySelector("input")!.disabled).length ? `Select these ${boxes.length}` : "Select all";
  $<HTMLButtonElement>("pick-clear").disabled = !chosen.size;
  describe();
}
$("pick-shown").onclick = () => { for (const box of shownBoxes()) if (!box.checked) box.click(); };
$("pick-clear").onclick = () => {
  chosen.clear();
  for (const row of pickRows()) row.querySelector("input")!.checked = false;
  countPicked();
};

let before = "";
function openPicker(on: boolean) {
  if (picker.hidden === !on) return;
  picker.hidden = !on;
  pickButton.setAttribute("aria-expanded", String(on));
  const now = [...chosen.keys()].sort().join();
  if (on) {
    before = now;
    pickFilter.value = "";
    drawPicker();
    // As high as fits, so its buttons are always in view.
    const list = $("pick-list"), room = $("home-view").getBoundingClientRect().bottom - list.getBoundingClientRect().top - 62;
    list.style.height = `${Math.max(140, Math.min(330, room))}px`;
    pickFilter.focus();
  } else if (now !== before) changed();
}
pickButton.onclick = () => openPicker(picker.hidden === true);
$("pick-done").onclick = () => openPicker(false);
document.addEventListener("pointerdown", (e) => {
  if (!picker.contains(e.target as Node) && !pickButton.contains(e.target as Node)) openPicker(false);
});
document.addEventListener("keydown", (e) => { // not on the picker: a button that switches off loses the focus
  if (e.key !== "Escape" || picker.hidden) return;
  openPicker(false);
  pickButton.focus();
});

/** The same question again with other choices. With AI this only shows what is known already: reading more takes a click. */
function changed() {
  describe();
  if (asked) void search(asked);
}

// ---------- searching ----------

let mode: "text" | "ai" = "text";
const modes = document.querySelectorAll<HTMLInputElement>("input[name=all-mode]");
for (const input of modes) {
  input.onchange = () => {
    mode = input.value as typeof mode;
    void chrome.storage.local.set({ allMode: mode });
    changed();
  };
}

let asked = "", searches = 0, running = "";
const field = $<HTMLInputElement>("all-query");

$("all-search").onsubmit = (event) => {
  event.preventDefault();
  const query = field.value.trim();
  if (query) void search(query, true);
};

/** The question of the Search tab, in all videos. What it costs was not in view there, so the AI does not start yet. */
export function searchFor(query: string) {
  field.value = query;
  if (query) void remembered.then(() => search(query));
}

function clear() {
  searches++;
  if (running) void api.stopAISearch(running).catch(() => {});
  running = "";
  found = [];
  blocks.clear();
  limit = VIDEOS;
  only = "";
  allNames = false;
  $("all-outcome").textContent = $("all-coverage").textContent = $("all-notice").textContent = "";
  working(false);
  $("all-ai").hidden = $("all-longer").hidden = true;
  draw();
}

/** start: the user pressed Search, so with AI the reading starts right away. */
async function search(query: string, start = false) {
  clear();
  const mine = searches;
  asked = query;
  const at = period();
  if (at.since !== null && at.until !== null && at.since >= at.until) {
    $("all-outcome").textContent = "The first date is after the second one.";
    return;
  }
  const where = { channels: [...chosen.values()], ...at };
  // The companion may still have to start, so show right away that something happens.
  if (start && mode === "ai") prepare("Starting", "One moment, the search is being prepared.");
  else $("all-outcome").textContent = "Searching...";
  $("all-outcome").classList.add("wait");
  try {
    if (mode === "ai") return await known(mine, query, where, start);
    const answer = await api.searchAll(query, where);
    if (mine !== searches) return;
    show(answer.videos);
    const n = found.length;
    $("all-outcome").textContent = !answer.searched ? NOTHING : n ? `Found in ${n} of ${many(answer.searched, "video")}`
      : `No match in ${answer.searched === 1 ? "this 1 video" : `these ${answer.searched} videos`}`;
    cover(answer, "Searched what was said, by words.");
    $("all-longer").hidden = n > 0 || when.value === "any";
  } catch (e) {
    if (mine !== searches) return;
    working(false);
    $("all-ai").hidden = true;
    $("all-outcome").textContent = message(e);
  } finally {
    if (mine === searches) $("all-outcome").classList.remove("wait");
  }
}

const NOTHING = "There are no transcribed videos of these channels in this period.";
$("all-longer").onclick = () => {
  when.value = "any";
  when.dispatchEvent(new Event("change"));
};

function cover(about: Searched, how: string) {
  $("all-coverage").textContent = [
    about.searched ? how : "",
    about.unfinished ? `${many(about.unfinished, "video")} ${about.unfinished === 1 ? "is" : "are"} still live or not completely transcribed, so only the part so far was searched.` : "",
    about.waiting ? `${many(about.waiting, "more video")} of these channels in this period ${about.waiting === 1 ? "is" : "are"} not transcribed yet.` : "",
    about.undated ? `${many(about.undated, "video")} without a known date ${about.undated === 1 ? "was" : "were"} left out.` : "",
  ].filter(Boolean).join(" ");
}

// ---------- with AI ----------

/** What the AI answered before. The other videos are read now if start is true, and otherwise after a click. */
async function known(mine: number, query: string, where: Where, start = false) {
  const about = await api.askAll(query, where, false);
  if (mine !== searches) return;
  show(about.result!.videos);
  const read = about.searched - about.unread, n = found.length;
  $("all-outcome").textContent = !about.searched ? NOTHING
    : about.unread ? (!read ? "" : n ? `Found in ${n} of the ${many(read, "video")} the AI has read` : `Nothing in the ${many(read, "video")} the AI has read`)
    : n ? `Found in ${n} of ${many(about.searched, "video")}` : `The AI found nothing in the most likely parts of ${about.searched === 1 ? "this video" : `these ${about.searched} videos`}`;
  if (read) cover(about, "The AI reads the most likely parts of each video, not everything.");
  $("all-longer").hidden = about.searched > 0 || when.value === "any";
  $("all-ai").hidden = !about.unread;
  if (!about.unread) return working(false);

  const { ready } = about.ai, button = $<HTMLButtonElement>("all-ask");
  if (start && ready) return ask(mine, query, where, about.unread);
  const text = await cost(about);
  if (mine !== searches) return;
  working(false);
  $("all-cost").hidden = true; // the card says it
  $("all-step").textContent = !ready ? "No AI yet" : read ? `${many(about.unread, "video")} not read yet` : `Search ${many(about.unread, "video")} with AI?`;
  $("all-left").textContent = "";
  $("all-ai-text").textContent = !ready ? "AI finds a subject even if the word itself is never said. Install one on this PC, or use your own key."
    : text;
  button.textContent = !ready ? "Set up AI" : read ? "Continue" : "Start AI search";
  button.onclick = () => (ready ? void ask(mine, query, where, about.unread) : setUp());
}

/** Seconds a video took the last time, for each AI that is not on this PC. For that one we measured it: a second for 1,000 tokens, and a few to start. */
const speeds = async () => ((await chrome.storage.local.get("aiSpeeds")).aiSpeeds ?? {}) as Record<string, number>;

function howLong(seconds: number): string {
  return seconds < 55 ? `about ${Math.ceil(seconds / 10) * 10} seconds` : `about ${many(Math.round(seconds / 60), "minute")}`;
}

function working(on: boolean) {
  $("all-ask").hidden = on;
  $("all-ai").classList.toggle("working", on);
  $("all-stop").hidden = $("all-progress").hidden = !on;
  $("all-cost").hidden = on;
  $<HTMLButtonElement>("all-stop").disabled = false;
}

/** Before the first video is read. text says why it takes a moment. */
function prepare(left: string, text: string, videos = 0) {
  working(true);
  $("all-ai").hidden = false;
  $("all-step").textContent = videos ? `Getting ready to read ${many(videos, "video")}` : "Getting ready";
  $("all-left").textContent = left;
  $("all-ai-text").textContent = text;
  $("all-ai-text").title = "";
}

const WHY: Record<string, string> = {
  "Starting the AI": "The AI is loading. On this PC that takes a few seconds each time, so it does not stay in memory.",
  "Pausing the transcription": "The graphics card finishes the part it is transcribing. Then this search goes first.",
  "Thinking of related words": "The AI first thinks of other words people may use for this, so it finds more.",
};

async function ask(mine: number, query: string, where: Where, videos: number) {
  prepare("Starting", "One moment, the search is being prepared.", videos);
  $("all-outcome").classList.remove("wait");
  $("all-outcome").textContent = found.length ? `Found in ${many(found.length, "video")} so far` : "Nothing found yet";
  $("all-progress").removeAttribute("value"); // moves, until the first video is done
  let notice = "";
  const began = Date.now();
  try {
    const about = await api.askAll(query, where, true);
    let search: api.ManyState = about;
    while (search.state === "working") {
      if (mine !== searches) {
        void api.stopAISearch(search.id).catch(() => {});
        return;
      }
      running = search.id;
      const part = 100 * (search.fraction ?? 0), seconds = Math.round((Date.now() - began) / 1000);
      const passed = seconds < 5 ? "" : `, ${seconds} s so far`; // something that moves
      if (search.reading) {
        $("all-step").textContent = search.step;
        $("all-left").textContent = search.done ? `${Math.floor(part)}%${timeLeft(search.left)}` : `The time left is known after this one${passed}`;
      } else {
        prepare(search.step + passed, WHY[search.step] ?? "One moment, the search is being prepared.", videos);
      }
      if (part) $<HTMLProgressElement>("all-progress").value = part;
      const { title, channel } = search.reading ?? {};
      if (title) $("all-ai-text").textContent = $("all-ai-text").title = [channel, title].filter(Boolean).join(": ");
      if (search.result) {
        show(search.result.videos);
        $("all-outcome").textContent = found.length ? `Found in ${many(found.length, "video")} so far` : "Nothing found yet";
      }
      await new Promise((r) => setTimeout(r, 700));
      search = await api.getAllSearch(search.id);
    }
    if (search.done && !about.ai.private) {
      await chrome.storage.local.set({ aiSpeeds: { ...await speeds(), [about.ai.label]: (Date.now() - began) / 1000 / search.done } });
    }
    notice = search.state === "failed" ? search.step : search.result?.notice ?? "";
  } catch (e) {
    notice = message(e);
  }
  if (mine !== searches) return;
  running = "";
  $("all-notice").textContent = notice;
  // Its answers are remembered. If it stopped early, this offers the rest.
  await known(mine, query, where).catch((e) => { $("all-notice").textContent = message(e); working(false); });
}

$("all-stop").onclick = () => {
  $<HTMLButtonElement>("all-stop").disabled = true;
  if (!running) return clear(); // it was not started yet
  $("all-step").textContent = "Stopping";
  void api.stopAISearch(running).catch(() => {});
};

// ---------- results ----------

let found: Found[] = [], limit = VIDEOS;
let only = "", allNames = false; // the channel whose results are shown, after a click on its name
const blocks = new Map<string, HTMLElement>();

function show(videos: Found[]) {
  found = videos;
  draw();
}

/** Keeps what is already there, so nothing the user opened closes when the AI finds more. */
function draw() {
  drawNames();
  const list = only ? found.filter((v) => who(v) === only) : found, box = $("all-results");
  const wanted = list.slice(0, limit).map((v) => {
    const name = `${v.site}/${v.id}`, made = blocks.get(name) ?? block(v);
    blocks.set(name, made);
    return made;
  });
  wanted.forEach((e, i) => { if (box.children[i] !== e) box.insertBefore(e, box.children[i] ?? null); });
  while (box.children.length > wanted.length) box.lastElementChild!.remove();
  const more = $("all-more");
  more.hidden = list.length <= limit;
  more.textContent = `Show more videos (${list.length - limit})`;
}
$("all-more").onclick = () => {
  limit += VIDEOS;
  draw();
};

let namesNow = "";
function drawNames() {
  const counts = new Map<string, { site: string; channel: string; videos: number }>();
  for (const v of found) {
    const c = counts.get(who(v)) ?? { site: v.site, channel: v.channel ?? "Unknown", videos: 0 };
    c.videos++;
    counts.set(who(v), c);
  }
  $("all-names").hidden = counts.size < 2;
  let names = [...counts];
  if (!running) names.sort(([, a], [, b]) => b.videos - a.videos); // in the order they come in, or they would move while you aim
  const rest = allNames || names.length <= NAMES + 1 ? 0 : names.length - NAMES;
  if (rest) names = names.filter(([name], i) => i < NAMES || name === only);
  const now = JSON.stringify([names, rest, found.length]);
  if (now !== namesNow) {
    namesNow = now;
    const chip = (name: string, label: string, n: number, site = "") => {
      const button = element("button", "chip");
      button.dataset.name = name;
      if (site) button.append(picture(`logo-${site}`, `logo ${site}`));
      button.append(element("span", "", label), element("small", "", String(n)));
      button.title = name ? `Only ${label}: ${many(n, "video")}` : "All results";
      button.onclick = () => {
        only = only === name ? "" : name;
        limit = VIDEOS;
        draw();
      };
      return button;
    };
    $("all-names").replaceChildren(chip("", "All", found.length), ...names.map(([name, c]) => chip(name, c.channel, c.videos, c.site)));
    if (rest) {
      const more = element("button", "chip", `${rest} more`);
      more.onclick = () => {
        allNames = true;
        draw();
      };
      $("all-names").append(more);
    }
  }
  for (const button of $("all-names").children as HTMLCollectionOf<HTMLElement>) {
    if (button.dataset.name !== undefined) button.setAttribute("aria-pressed", String(button.dataset.name === only));
  }
}

async function go(key: VideoKey, seconds: number) {
  $("error").textContent = "";
  try {
    if (!goHere(key, seconds)) await openVideo(key, seconds);
  } catch (e) {
    $("error").textContent = `Could not jump: ${message(e)}`;
  }
}

function block(v: Found): HTMLElement {
  const box = element("div", "found"), head = element("div", "video"), open = element("button", "open"), text = element("span");
  const date = v.published ? new Date(v.published * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "";
  const title = v.title ?? `Video ${v.id}`;
  text.append(element("b", "", title), byline(v.channel, "", [date, many(v.count, "place"),
    v.exact ? "" : "close spelling only", v.percent < 100 ? `${v.percent}% transcribed` : ""].filter(Boolean).join(", ")));
  open.append(picture(`logo-${v.site}`, `logo ${v.site}`), text);
  open.title = title;
  open.onclick = () => void go(v, v.results[0]!.seek_to);
  head.append(open);
  const cards = v.results.map((r) => card(v, r, (seconds) => void go(v, seconds)));
  box.append(head, ...cards.slice(0, PLACES));
  if (cards.length > PLACES) {
    const more = element("button", "", `Show ${cards.length - PLACES} more${v.count > cards.length ? ` of ${v.count - PLACES}` : ""}`);
    more.onclick = () => more.replaceWith(...cards.slice(PLACES));
    box.append(more);
  }
  return box;
}
