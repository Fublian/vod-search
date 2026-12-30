/** The list of transcribed videos. It is remembered, so showing it does not start the companion. */
import * as api from "./api.js";
import type { Item } from "./api.js";
import { $, clock, element, message, picture } from "./dom.js";
import { openVideo } from "./sites.js";

const list = $("library-list");
let openHere: (item: Item) => boolean = () => false;
/** The handler returns true if the panel already shows this video. */
export const onOpen = (handler: (item: Item) => boolean) => { openHere = handler; };

let shown = ""; // to leave the list alone when nothing has changed

export async function showLibrary() {
  const known = (await chrome.storage.local.get("library")).library as Item[] | undefined;
  if (known) draw(known);
  await updateLibrary(!known?.every((v) => "published" in v)); // a list from before we kept the dates
}

/** start: also when the companion is not running. Otherwise the remembered list stays. */
export async function updateLibrary(start = false) {
  const items = await (start ? api.getLibrary() : api.peekLibrary()).catch(() => null);
  if (!Array.isArray(items)) return;
  await chrome.storage.local.set({ library: items });
  draw(items);
}

function draw(items: Item[]) {
  $("library").hidden = items.length === 0;
  $("how").hidden = items.length > 0;
  $("library-count").textContent = String(items.length);
  const now = JSON.stringify(items);
  if (now === shown) return;
  shown = now;
  list.replaceChildren(...items.map(row));
  filter();
  changed(items);
}

let changed: (items: Item[]) => void = () => {};
/** Called with every new version of the list. */
export const onLibrary = (handler: typeof changed) => { changed = handler; };

const box = $<HTMLInputElement>("library-filter");
box.oninput = filter;
function filter() {
  const words = box.value.toLowerCase().split(/\s+/).filter(Boolean);
  let left = 0;
  for (const line of list.children as HTMLCollectionOf<HTMLElement>) {
    line.hidden = !words.every((w) => line.dataset.text!.includes(w));
    if (!line.hidden) left++;
  }
  $("library-none").hidden = left > 0;
}

function about(item: Item): string {
  const working = api.isWorking(item.state);
  const state = item.state === "waiting" ? `${item.percent}%, goes on when you are away` : working ? (item.state === "queued" ? "in the queue" : `${item.percent}%`)
    : item.state === "failed" ? "failed" : item.state === "cancelled" ? `stopped at ${item.percent}%` : item.live ? "live" : "";
  return [item.channel, item.duration && !item.live ? clock(item.duration) : "", state].filter(Boolean).join(", ");
}

function row(item: Item): HTMLElement {
  const box = element("div", "video");
  box.dataset.text = `${item.title ?? ""} ${item.channel ?? ""} ${item.site}`.toLowerCase();
  const open = element("button", "open");
  const text = element("span");
  const title = item.title ?? `Video ${item.id}`;
  text.append(element("b", "", title), element("small", "", about(item)));
  open.append(picture(`logo-${item.site}`, `logo ${item.site}`), text);
  open.title = title;
  open.onclick = () => void show(item);
  box.append(open);
  if (api.isWorking(item.state)) return box;
  const remove = element("button", "small-button delete");
  remove.append(picture("bin"));
  remove.title = "Delete transcript";
  remove.setAttribute("aria-label", `Delete the transcript of ${title}`);
  remove.onclick = async () => {
    if (!confirm(`Delete the transcript of "${title}"? You can make it again while the video is still online.`)) return;
    remove.disabled = true;
    try {
      // It may have been started again since this list was made. Then this request would only stop it.
      if (!api.isWorking((await api.getVideo(item)).state)) await api.cancelOrRemove(item);
      await updateLibrary(true);
    } catch (e) {
      $("error").textContent = message(e);
    }
    remove.disabled = false;
  };
  box.append(remove);
  return box;
}

async function show(item: Item) {
  if (!openHere(item)) await openVideo(item);
}
