/** The list of transcribed videos. It is remembered, so showing it does not start the companion. */
import * as api from "./api.js";
import type { Item } from "./api.js";
import { $, clock, element, message } from "./dom.js";
import { link, parseUrl } from "./sites.js";

const list = $("library-list");
let openHere: (item: Item) => boolean = () => false;
/** The handler returns true if the panel already shows this video. */
export const onOpen = (handler: (item: Item) => boolean) => { openHere = handler; };

let shown = ""; // to leave the list alone when nothing has changed

export async function showLibrary() {
  const known = (await chrome.storage.local.get("library")).library as Item[] | undefined;
  if (known) draw(known);
  await updateLibrary(!known);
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
  const now = JSON.stringify(items);
  if (now === shown) return;
  shown = now;
  list.replaceChildren(...items.map(row));
}

function picture(id: string, className = ""): SVGElement {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", className);
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#${id}`);
  svg.append(use);
  return svg;
}

function about(item: Item): string {
  const working = api.isWorking(item.state);
  const state = working ? (item.state === "queued" ? "in the queue" : `${item.percent}%`)
    : item.state === "failed" ? "failed" : item.state === "cancelled" ? `stopped at ${item.percent}%` : item.live ? "live" : "";
  return [item.channel, item.duration && !item.live ? clock(item.duration) : "", state].filter(Boolean).join(", ");
}

function row(item: Item): HTMLElement {
  const box = element("div", "video");
  const open = element("button", "open");
  const text = element("span");
  const title = item.title ?? `Video ${item.id}`;
  text.append(element("b", "", title), element("small", "", about(item)));
  open.append(picture(`logo-${item.site}`, `logo ${item.site}`), text);
  open.title = title;
  open.onclick = () => void show(item);
  box.append(open);
  if (api.isWorking(item.state)) return box;
  const remove = element("button", "delete");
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

/** Goes to the tab that has it open, or opens a new one. */
async function show(item: Item) {
  if (openHere(item)) return;
  const tabs = await chrome.tabs.query({});
  const open = tabs.find((t) => {
    const key = parseUrl(t.url);
    return key?.site === item.site && key.id === item.id;
  });
  if (open?.id === undefined) return void chrome.tabs.create({ url: link(item) });
  await chrome.tabs.update(open.id, { active: true });
  await chrome.windows.update(open.windowId, { focused: true });
}
