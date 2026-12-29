/** Channels: those the user follows or added. New videos of the selected ones are transcribed automatically. */
import * as api from "./api.js";
import type { Channel, Channels } from "./api.js";
import { $, element, message, picture } from "./dom.js";
import { readFollows } from "./follows.js";

const SITE_NAMES: Record<string, string> = { twitch: "Twitch", youtube: "YouTube", kick: "Kick" };
const list = $("channels-list");
const idOf = (c: { site: string; login: string }) => `${c.site}/${c.login}`;
let order: string[] = []; // stays the same while the list is open, so nothing moves under the pointer
let shown = "";

/** Remembered, so looking at the list does not start the companion. */
export async function showChannels() {
  order = [];
  const known = (await chrome.storage.local.get("channels")).channels as Channels | undefined;
  draw(known ?? null);
  $<HTMLDetailsElement>("channels-add").open = !known?.channels.length; // the list is what you come for
  await updateChannels();
}

export async function updateChannels() {
  const next = await api.peekChannels();
  if (next && Array.isArray(next.channels)) await keep(next);
}

async function keep(next: Channels) {
  await chrome.storage.local.set({ channels: next, auto: next.channels.some((c) => c.auto) });
  draw(next);
}

function draw(next: Channels | null) {
  const all = next?.channels ?? [];
  $("channels-note").textContent = "New videos of the channels you switch on are transcribed by themselves, "
    + (next?.when_away === false ? "at any time" : `while you have been away from the PC for ${next?.away_minutes ?? 10} minutes`) + ". You can change this under Settings.";
  $("channels").hidden = !all.length;
  const on = all.filter((c) => c.auto).length;
  $("channels-state").textContent = !on ? "None is switched on yet."
    : `${on} channel${on === 1 ? "" : "s"} switched on.${next!.waiting ? ` ${next!.waiting} video${next!.waiting === 1 ? "" : "s"} waiting${next!.when_away ? " until you are away" : ""}.` : ""}`;
  const as = JSON.stringify([all.map((c) => ({ ...c, checked_at: c.checked_at && Math.floor((Date.now() / 1000 - c.checked_at) / 60) })), order.length]);
  if (as === shown) return;
  shown = as;
  if (!order.length) order = [...all].sort((a, b) => Number(b.auto) - Number(a.auto)).map(idOf);
  const added = all.map(idOf).filter((id) => !order.includes(id));
  order = [...added, ...order];
  const byId = new Map(all.map((c) => [idOf(c), c]));
  const focused = (document.activeElement as HTMLElement | null)?.closest<HTMLElement>(".channel")?.dataset.id;
  list.replaceChildren(...order.flatMap((id) => (byId.has(id) ? [row(byId.get(id)!)] : [])));
  if (focused) list.querySelector<HTMLElement>(`[data-id="${CSS.escape(focused)}"] input`)?.focus({ preventScroll: true });
  filter();
}

function about(c: Channel): string {
  if (!c.auto) return SITE_NAMES[c.site] ?? c.site;
  if (c.error) return c.error;
  if (c.waiting) return `${c.waiting} new video${c.waiting === 1 ? "" : "s"} to transcribe`;
  if (!c.checked_at) return "Looking for new videos...";
  const minutes = Math.floor((Date.now() / 1000 - c.checked_at) / 60);
  return `No new videos, looked ${minutes < 1 ? "just now" : minutes < 60 ? `${minutes} min ago` : `${Math.floor(minutes / 60)} h ago`}`;
}

function row(c: Channel): HTMLElement {
  const box = element("div", "video channel"), label = element("span"), on = element("input"), remove = element("button", "small-button delete");
  box.dataset.id = idOf(c);
  label.append(element("b", "", c.name), element("small", c.auto && c.error ? "error" : "", about(c)));
  label.title = c.name;
  on.type = "checkbox";
  on.checked = c.auto;
  on.title = "Transcribe new videos automatically";
  on.setAttribute("aria-label", `Transcribe new videos of ${c.name} automatically`);
  on.onchange = () => void change(on, () => api.selectChannel(c, on.checked)).then((worked) => {
    if (!worked) on.checked = c.auto;
    void chrome.runtime.sendMessage({ type: "auto" }).catch(() => {});
  });
  remove.append(picture("bin"));
  remove.title = "Remove from this list";
  remove.setAttribute("aria-label", `Remove ${c.name} from this list`);
  remove.onclick = () => void change(remove, () => api.forgetChannel(c));
  box.append(picture(`logo-${c.site}`, `logo ${c.site}`), label, on, remove);
  return box;
}

const say = (text: string, bad = false) => {
  $("channels-message").textContent = text;
  $("channels-message").className = bad ? "note error" : "note";
};

/** Does it with the button switched off. */
async function change(button: HTMLButtonElement | HTMLInputElement, work: () => Promise<Channels | null>): Promise<boolean> {
  button.disabled = true;
  say("");
  try {
    const next = await work();
    if (next) await keep(next);
    return true;
  } catch (e) {
    say(message(e), true);
    return false;
  } finally {
    button.disabled = false;
  }
}

const box = $<HTMLInputElement>("channels-filter");
box.oninput = filter;
function filter() {
  const text = box.value.trim().toLowerCase();
  for (const line of list.children as HTMLCollectionOf<HTMLElement>) {
    line.hidden = !`${line.dataset.id} ${line.querySelector("b")!.textContent}`.toLowerCase().includes(text);
  }
}

// ---------- adding ----------

/** What somebody may type or paste: a name, @name or the address of the channel. */
export function loginFrom(site: string, typed: string): string {
  const text = decodeURIComponent(typed.trim().replace(/%(?![0-9a-f]{2})/gi, "%25")).replace(/^(?:https?:\/\/)?(?:www\.|m\.)?(?:twitch\.tv|youtube\.com|kick\.com)\/(?:channel\/|c\/)?/i, "")
    .replace(/[/?#].*$/, "").replace(/\s+/g, "");
  if (site !== "youtube") return text.replace(/^@/, "").toLowerCase();
  return /^(@|UC[\w-]{22}$)/.test(text) ? text : `@${text}`;
}

$("channel-add").onsubmit = (event) => {
  event.preventDefault();
  const field = $<HTMLInputElement>("channel-name"), site = $<HTMLSelectElement>("channel-site").value;
  if (!field.value.trim()) return;
  void change($<HTMLButtonElement>("channel-button"), async () => {
    say(`Asking ${SITE_NAMES[site]}...`);
    const next = await api.addChannel(site, loginFrom(site, field.value));
    field.value = "";
    say("Added at the top of the list. Switch it on to transcribe its new videos.");
    box.value = "";
    return next;
  });
};

for (const button of $("follows").querySelectorAll("button")) {
  button.onclick = () => void change(button, async () => {
    const site = button.dataset.site!, called = SITE_NAMES[site]!;
    say(`Reading the channels you follow on ${called}...`);
    const found = await readFollows(site);
    if (found === "login") throw new Error(`${called} did not show the channels you follow. Log in there, then try again.`);
    if (!found.length) throw new Error(`No channels were found on that page. Are you logged in to ${called}, and do you follow anyone?`);
    const next = await api.importChannels(found.map((f) => ({ site, ...f })));
    say(`Found ${found.length} channel${found.length === 1 ? "" : "s"} you follow, ${next.added ? `${next.added} new` : "all already in the list"}. Switch on the ones you want.`);
    return next;
  });
}
