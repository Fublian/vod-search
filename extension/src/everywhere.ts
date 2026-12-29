/** Search all: one subject in all transcribed videos, or only those of some channels and dates. */
import * as api from "./api.js";
import type { Found, FoundAll, Item, VideoKey } from "./api.js";
import { card } from "./card.js";
import { $, element, message, picture } from "./dom.js";
import { onLibrary } from "./library.js";
import { openVideo } from "./sites.js";

const VIDEOS = 15, PLACES = 3; // shown at first

/** The handler jumps there and returns true if the panel already shows this video. */
let goHere: (key: VideoKey, seconds: number) => boolean = () => false;
export const onGo = (handler: typeof goHere) => { goHere = handler; };

// ---------- where to search ----------

const chosen = new Map<string, { site: string; channel: string }>(); // none means all
const since = $<HTMLInputElement>("all-since"), until = $<HTMLInputElement>("all-until");
let known = "";

onLibrary((items: Item[]) => {
  const all = new Map<string, { site: string; channel: string }>();
  for (const { site, channel, percent } of items) if (channel && percent) all.set(`${site}/${channel}`, { site, channel });
  const names = [...all].sort(([, a], [, b]) => a.channel.localeCompare(b.channel));
  for (const name of chosen.keys()) if (!all.has(name)) chosen.delete(name);
  const now = names.map(([name]) => name).join("\n");
  if (now !== known) {
    known = now;
    $("all-channels").replaceChildren(...names.map(([name, c]) => {
      const label = element("label"), box = element("input");
      box.type = "checkbox";
      box.checked = chosen.has(name);
      box.onchange = () => {
        if (box.checked) chosen.set(name, c); else chosen.delete(name);
        changed();
      };
      label.title = c.channel;
      label.append(box, picture(`logo-${c.site}`, `logo ${c.site}`), element("span", "", c.channel));
      return label;
    }));
  }
  describe();
});

function describe() {
  $("all-where").textContent = !known ? "You can search here as soon as a video has been transcribed."
    : chosen.size ? `Only ${chosen.size === 1 ? "this channel" : `these ${chosen.size} channels`}.` : "All channels. Click names to search only those.";
}

/** Midnight at the start of the day in this field, in this time zone. */
function day(field: HTMLInputElement, later = 0): number | null {
  if (!field.value) return null;
  const date = new Date(`${field.value}T00:00`);
  date.setDate(date.getDate() + later);
  return date.getTime() / 1000;
}

/** The same question again with other channels or dates. It is quick. */
function changed() {
  describe();
  if (asked) void search(asked);
}
since.onchange = until.onchange = changed;

// ---------- searching ----------

let asked = "", searches = 0;

$("all-search").onsubmit = (event) => {
  event.preventDefault();
  const query = $<HTMLInputElement>("all-query").value.trim();
  if (query) void search(query);
};

async function search(query: string) {
  const mine = ++searches;
  asked = query;
  const from = day(since), to = day(until, 1);
  if (from !== null && to !== null && from >= to) return show(null, "The first date is after the second one.");
  $("all-outcome").textContent = "Searching...";
  try {
    const found = await api.searchAll(query, { channels: [...chosen.values()], since: from, until: to });
    if (mine === searches) show(found);
  } catch (e) {
    if (mine === searches) show(null, message(e));
  }
}

const many = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;

function show(found: FoundAll | null, problem = "") {
  const videos = found?.videos ?? [];
  $("all-outcome").textContent = !found ? problem
    : !found.searched ? "There are no transcribed videos of these channels and dates."
    : videos.length ? `Found in ${videos.length} of ${many(found.searched, "video")}` : `No match in ${found.searched === 1 ? "this 1 video" : `these ${found.searched} videos`}`;
  $("all-coverage").textContent = !found?.searched && !found?.undated ? "" : [
    found.searched ? "Searched what was said, by words." : "",
    found.unfinished ? `${many(found.unfinished, "video")} ${found.unfinished === 1 ? "is" : "are"} not completely transcribed.` : "",
    found.undated ? `${many(found.undated, "video")} without a known date ${found.undated === 1 ? "was" : "were"} left out.` : "",
  ].filter(Boolean).join(" ");
  $("all-results").replaceChildren();
  let shown = 0;
  const more = $("all-more");
  more.onclick = () => {
    $("all-results").append(...videos.slice(shown, shown + VIDEOS).map(block));
    shown += VIDEOS;
    more.hidden = shown >= videos.length;
    more.textContent = `Show more videos (${videos.length - shown})`;
  };
  more.click();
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
  text.append(element("b", "", title), element("small", "", [v.channel, date, many(v.count, "place"),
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
