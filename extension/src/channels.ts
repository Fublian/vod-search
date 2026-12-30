/** Channels: those the user follows or added. New videos of the selected ones are transcribed automatically. */
import * as api from "./api.js";
import type { Channel, Channels, Doing } from "./api.js";
import { $, byline, element, message, picture, timeLeft } from "./dom.js";
import { readFollows } from "./follows.js";
import { platformFilter, SITE_NAMES } from "./platforms.js";
import { channelLink, openVideo } from "./sites.js";

const list = $("channels-list");
const idOf = (c: { site: string; login: string }) => `${c.site}/${c.login}`;
let order: string[] = []; // stays the same while the list is open, so nothing moves under the pointer
let shown = "";

/** Remembered, so looking at the list does not start the companion. */
export async function showChannels() {
  order = [];
  const known = (await chrome.storage.local.get("channels")).channels as Channels | undefined;
  draw(known ? asleep(known) : null);
  $<HTMLDetailsElement>("channels-add").open = !known?.channels.length; // the list is what you come for
  await updateChannels();
}

export async function updateChannels() {
  const next = await api.peekChannels();
  if (next && Array.isArray(next.channels)) return keep(next);
  const known = (await chrome.storage.local.get("channels")).channels as Channels | undefined;
  if (!next && known) draw(asleep(known));
}

/** What is known, when the companion is not running. */
const asleep = (known: Channels): Channels => ({ ...known, current: null, syncing: false, looking: false, full_screen: false, busy: false });

async function keep(next: Channels) {
  await chrome.storage.local.set({ channels: next, auto: next.channels.some((c) => c.auto) });
  draw(next);
}

function draw(next: Channels | null) {
  const all = next?.channels ?? [];
  $("channels-note").textContent = "Switch on a channel to transcribe its new videos "
    + (next?.when_away === false ? "automatically." : `while ${next?.keep_on ? "" : "Chrome is open and "}you are away (${next?.away_minutes ?? 10} minutes without mouse or keyboard).`);
  $("channels").hidden = !all.length;
  $("channels-intro").hidden = all.length > 0;
  $("channels-count").textContent = `${all.filter((c) => c.auto).length}/${all.length} synced`;
  drawSync(next, all.filter((c) => c.auto));
  const as = JSON.stringify([all.map((c) => ({ ...c, checked_at: c.checked_at && Math.floor((Date.now() / 1000 - c.checked_at) / 60) })), order.length]);
  if (as === shown) return;
  shown = as;
  if (!order.length) order = [...all].sort((a, b) => Number(b.auto) - Number(a.auto)).map(idOf);
  const added = all.map(idOf).filter((id) => !order.includes(id));
  order = [...added, ...order];
  platforms.count(all.map((c) => c.site));
  const byId = new Map(all.map((c) => [idOf(c), c]));
  const focused = (document.activeElement as HTMLElement | null)?.closest<HTMLElement>(".channel")?.dataset.id;
  list.replaceChildren(...order.flatMap((id) => (byId.has(id) ? [row(byId.get(id)!)] : [])));
  if (focused) list.querySelector<HTMLElement>(`[data-id="${CSS.escape(focused)}"] input`)?.focus({ preventScroll: true });
  filter();
}

const videos = (n: number) => `${n} video${n === 1 ? "" : "s"}`;

/** Roughly. Measured: 5 hours of video take about 4 minutes, with the download. */
function work(seconds: number): string {
  const minutes = Math.max(1, Math.round(seconds / 75 / 60));
  return minutes < 60 ? `about ${minutes} min` : `about ${Math.floor(minutes / 60)} h ${minutes % 60 ? `${minutes % 60} min` : ""}`.trim();
}

/** What is going on, in words. */
function situation(now: Channels, on: Channel[]): [title: string, text: string] {
  const { current, waiting } = now;
  const all = `${videos(waiting)} waiting`, inTotal = `This takes ${work(now.left)} in total.`;
  if (current?.asked) return [`${videos(waiting + 1)} to do`, "What you asked for goes first. After that, the others go on where they were."];
  if (current) return [`${videos(waiting + 1)} to do`, waiting ? `Takes ${work(now.left)} in total.` : "This is the last one."];
  if (now.full_screen) return ["Paused", `Something is full-screen, maybe a game, so the graphics card is left alone. It goes on after that. ${all}.`];
  if (waiting && now.busy) return [all, "The video you asked for goes first."];
  if (waiting && now.syncing) return ["Starting...", `${all}. ${inTotal}`];
  if (now.looking && (now.syncing || on.some((c) => !c.checked_at))) return ["Looking for new videos...", `On ${on.length === 1 ? "1 channel" : `${on.length} channels`}.`];
  if (waiting) return [all, `${now.when_away ? "They start by themselves when you are away. Press Sync now to start right away." : "They start in a moment."} ${inTotal}`];
  if (!on.length) return ["No channel is switched on", "Switch on the channels you want in the list below."];
  const looked = Math.min(...on.map((c) => c.checked_at ?? 0));
  return ["Everything is up to date", `${on.length} channel${on.length === 1 ? " is" : "s are"} switched on.${looked ? ` Looked for new videos ${ago(looked)}.` : ""}`];
}

function drawSync(next: Channels | null, on: Channel[]) {
  $("sync").hidden = !next?.channels.length;
  if (!next) return;
  const [title, text] = situation(next, on);
  $("sync-title").textContent = $("sync-title").title = title;
  $("sync-text").textContent = text;
  const button = $<HTMLButtonElement>("sync-button");
  button.textContent = next.syncing ? "Stop" : "Sync now";
  button.className = next.syncing ? "" : "primary";
  if (!changing) button.disabled = !on.length && !next.syncing;
  button.onclick = () => void change(button, () => api.sync(!next.syncing));
  const bar = $<HTMLProgressElement>("sync-progress");
  bar.hidden = !next.current && !(next.syncing && !next.full_screen);
  if (next.current) bar.value = next.current.percent;
  else bar.removeAttribute("value");
  // The one being done is always in view. Between two videos the next one is there already, so nothing moves.
  const [first, ...rest] = [...(next.current ? [next.current] : []), ...(next.videos ?? [])];
  const more = next.waiting - (next.current ? 0 : 1);
  $("sync-now").hidden = !first;
  if (first) fill($("sync-now"), [first]);
  $("sync-waiting").hidden = !rest.length;
  $("sync-waiting").querySelector("summary")!.textContent = `Show ${more} more`;
  fill($("sync-list"), rest);
}

/** Rows stay the same elements while a video is in the list, so the rings move smoothly. */
function fill(box: HTMLElement, wanted: Doing[]) {
  const old = new Map([...box.children].map((e) => [(e as HTMLElement).dataset.id, e as HTMLElement]));
  const rows = wanted.map((v) => {
    const made = old.get(`${v.site}/${v.id}`) ?? doingRow(v);
    showProgress(made, v);
    return made;
  });
  rows.forEach((e, i) => { if (box.children[i] !== e) box.insertBefore(e, box.children[i] ?? null); });
  while (box.children.length > rows.length) box.lastElementChild!.remove();
}

function doingRow(v: Doing): HTMLElement {
  const open = element("button", "open doing"), text = element("span"), ring = element("i", "ring");
  open.dataset.id = `${v.site}/${v.id}`;
  text.append(element("b", "", v.title ?? v.id), element("small"));
  ring.append(picture(`logo-${v.site}`, `logo ${v.site}`));
  open.append(ring, text, element("span", "percent"));
  open.title = `Open "${v.title ?? v.id}"`;
  open.onclick = () => void openVideo(v);
  return open;
}

function showProgress(row: HTMLElement, v: Doing) {
  const doing = v.state === "downloading" ? "downloading" : v.state === "transcribing" ? "transcribing" : "";
  row.className = `open doing ${doing}`;
  const state = doing ? doing[0]!.toUpperCase() + doing.slice(1) : v.asked ? "Next" : v.percent ? `Paused at ${v.percent}%` : "Waiting";
  row.querySelector("small")!.replaceWith(byline(v.channel, state, doing ? timeLeft(v.left).slice(2) : "", doing !== ""));
  row.querySelector(".percent")!.textContent = doing ? `${v.percent}%` : "";
  row.querySelector<HTMLElement>(".ring")!.style.setProperty("--done", String(v.percent));
}

function ago(time: number): string {
  const minutes = Math.floor((Date.now() / 1000 - time) / 60);
  return minutes < 1 ? "just now" : minutes < 60 ? `${minutes} min ago` : `${Math.floor(minutes / 60)} h ago`;
}

function about(c: Channel): string {
  if (!c.auto) return SITE_NAMES[c.site] ?? c.site;
  if (c.error) return c.error;
  if (c.waiting) return `${c.waiting} new video${c.waiting === 1 ? "" : "s"} to transcribe`;
  if (!c.checked_at) return "Looking for new videos...";
  return `Up to date, looked ${ago(c.checked_at)}`;
}

function row(c: Channel): HTMLElement {
  const box = element("div", "video channel"), open = element("a", "open"), label = element("span"), name = element("b", "", c.name), on = element("input"), remove = element("button", "small-button delete");
  box.dataset.id = idOf(c);
  name.append(picture("away", "away"));
  label.append(name, element("small", c.auto && c.error ? "error" : "", about(c)));
  open.href = channelLink(c);
  open.target = "_blank";
  open.rel = "noreferrer";
  open.title = `Open ${c.name} on ${SITE_NAMES[c.site] ?? c.site}`;
  open.append(picture(`logo-${c.site}`, `logo ${c.site}`), label);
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
  box.append(open, on, remove);
  return box;
}

const say = (text: string, bad = false) => {
  $("channels-message").textContent = text;
  $("channels-message").className = bad ? "note error" : "note";
};

let changing = false;

/** Does it with the button switched off. */
async function change(button: HTMLButtonElement | HTMLInputElement, work: () => Promise<Channels | null>): Promise<boolean> {
  button.disabled = changing = true;
  say("");
  try {
    const next = await work();
    if (next) await keep(next);
    return true;
  } catch (e) {
    say(message(e), true);
    return false;
  } finally {
    button.disabled = changing = false;
  }
}

const box = $<HTMLInputElement>("channels-filter");
box.oninput = filter;
const platforms = platformFilter("channels-platforms", filter);
function filter() {
  const text = box.value.trim().toLowerCase();
  let left = 0;
  for (const line of list.children as HTMLCollectionOf<HTMLElement>) {
    line.hidden = !platforms.has(line.dataset.id!.split("/")[0]!)
      || !`${line.dataset.id} ${line.querySelector("b")!.textContent}`.toLowerCase().includes(text);
    if (!line.hidden) left++;
  }
  $("channels-none").hidden = left > 0;
  $("channels-none").textContent = platforms.nothing(box.value.trim());
}

// ---------- adding ----------

/** What somebody may type or paste: a name, @name or the address of the channel. */
function loginFrom(site: string, typed: string): string {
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
    platforms.show(site);
    say("Added at the top of the list. Switch it on to transcribe its new videos.");
    box.value = "";
    return next;
  });
};

for (const button of $("follows").querySelectorAll("button")) {
  button.onclick = () => void change(button, async () => {
    const site = button.dataset.site!, called = SITE_NAMES[site]!;
    say(`Reading the channels you follow on ${called}... If that page shows a message, close it first.`);
    const found = await readFollows(site);
    if (found === "login") throw new Error(`${called} did not show the channels you follow. Log in there, then try again.`);
    if (!found.length) throw new Error(`No channels were found on that page. Are you logged in to ${called}, and do you follow anyone?`);
    const next = await api.importChannels(found.map((f) => ({ site, ...f })));
    platforms.show(site);
    say(`Found ${found.length} channel${found.length === 1 ? "" : "s"} you follow, ${next.added ? `${next.added} new` : "all already in the list"}. Switch on the ones you want.`);
    return next;
  });
}
