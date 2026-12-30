/** The video sites: which video a page shows, links to a moment, and the player in the page. */
import type { VideoKey } from "./api.js";

const TWITCH = /^https:\/\/www\.twitch\.tv\/(?:videos|[^/]+\/v(?:ideo)?)\/(\d{1,20})(?:[/?#]|$)/;
const YOUTUBE_ID = /^[A-Za-z0-9_-]{11}$/;
const KICK = /^https:\/\/kick\.com\/([a-z0-9_-]{1,40})\/videos\/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?:[/?#]|$)/i;

export function parseUrl(url: string | undefined): VideoKey | null {
  const twitch = url?.match(TWITCH)?.[1];
  if (twitch) return { site: "twitch", id: twitch };
  const kick = url?.match(KICK);
  if (kick) return { site: "kick", id: `${kick[1]}.${kick[2]}`.toLowerCase() };
  if (!url?.startsWith("https://www.youtube.com/")) return null;
  const { pathname, searchParams } = new URL(url);
  const id = pathname === "/watch" ? searchParams.get("v") : pathname.match(/^\/live\/([^/]+)/)?.[1];
  return id && YOUTUBE_ID.test(id) ? { site: "youtube", id } : null;
}

/** The site of a page, if we support it. */
export function siteName(url: string | undefined): "Twitch" | "YouTube" | "Kick" | null {
  if (url?.startsWith("https://www.twitch.tv/")) return "Twitch";
  if (url?.startsWith("https://kick.com/")) return "Kick";
  return url?.startsWith("https://www.youtube.com/") ? "YouTube" : null;
}

const NOT_CHANNELS = new Set(["directory", "videos", "settings", "subscriptions", "search", "downloads", "jobs", "turbo", "drops",
  "wallet", "inventory", "friends", "p", "store", "login", "signup", "following", "privacy", "prime", "popout", "moderator", "u", "browse", "categories", "category", "clips",
  "auth", "dashboard", "video", "community-guidelines", "terms-of-service", "privacy-policy", "dmca-policy"]);

/** The channel if this is its live page, for example "twitch/name". */
export function parseChannel(url: string | undefined): string | null {
  const found = url?.match(/^https:\/\/(www\.twitch\.tv|kick\.com)\/([A-Za-z0-9_-]{1,40})\/?(?:[?#]|$)/);
  const name = found?.[2]?.toLowerCase();
  return name && !NOT_CHANNELS.has(name) ? `${found![1] === "kick.com" ? "kick" : "twitch"}/${name}` : null;
}

export function channelLink({ site, login }: { site: string; login: string }): string {
  const name = encodeURIComponent(login).replace("%40", "@");
  if (site === "youtube") return `https://www.youtube.com/${name.startsWith("@") ? "" : "channel/"}${name}`;
  return `https://${site === "kick" ? "kick.com" : "www.twitch.tv"}/${name}`;
}

export function link({ site, id }: VideoKey, seconds = 0): string {
  const s = Math.floor(seconds);
  if (site === "youtube") return `https://www.youtube.com/watch?v=${id}&t=${s}s`;
  if (site === "kick") return `https://kick.com/${id.replace(".", "/videos/")}?t=${s}`;
  return `https://www.twitch.tv/videos/${id}?t=${Math.floor(s / 3600)}h${Math.floor(s / 60) % 60}m${s % 60}s`;
}

// These two run inside the page, so they cannot use anything from outside themselves.
// YouTube plays advertisements in the same player: their time is not that of the video.
// In a stream of more than 12 hours, the video element counts from the earliest moment you can go back to. Only
// YouTube's own player knows the time since the start, and only scripts in the page's own world can ask it.

interface Player extends Element {
  getCurrentTime?: () => number;
  getProgressState?: () => { seekableStart?: number } | undefined;
}

function setTime(seconds: number): "done" | "ad" | "too early" | "no player" {
  const player = document.querySelector<Player>("#movie_player");
  if (player?.classList.contains("ad-showing")) return "ad";
  const video = (player ?? document).querySelector<HTMLVideoElement>("video#video-player") ?? (player ?? document).querySelector("video");
  if (!video || !video.duration) return "no player";
  if (seconds < (player?.getProgressState?.()?.seekableStart ?? 0) - 30) return "too early";
  const ahead = (player?.getCurrentTime?.() ?? video.currentTime) - video.currentTime;
  video.currentTime = seconds - (Math.abs(ahead) > 60 ? ahead : 0); // a paused video stays paused
  return "done";
}

function readTime(): number | null {
  const player = document.querySelector<Player>("#movie_player");
  if (player?.classList.contains("ad-showing")) return null;
  if (player?.getCurrentTime) return player.getCurrentTime();
  const video = document.querySelector<HTMLVideoElement>("video#video-player") ?? (player ?? document).querySelector("video");
  return video && Number.isFinite(video.duration) ? video.currentTime : null; // a live player counts from when it was opened
}

export type WentBack = "yes" | "no bar" | "bar did nothing";

/** On the live page of a channel. Using the page's own bar makes it play the recording, and then we can set the exact time.
 *  Twitch only gives this bar to some viewers, and does not say how long the stream is: that is what length is for. */
async function goBackInPage(seconds: number, length: number): Promise<WentBack> {
  const page = globalThis as { vodSearchJump?: number };
  const mine = page.vodSearchJump = (page.vodSearchJump ?? 0) + 1; // a newer click wins
  const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
  const player = () => document.querySelector<HTMLVideoElement>("video#video-player") ?? document.querySelector("video");
  const recording = () => { const d = player()?.duration ?? 0; return Number.isFinite(d) && d > 0; };
  const send = (to: Element, types: string[], x: number, y: number) => {
    for (const type of types) {
      const about = { bubbles: true, cancelable: true, composed: true, view: window, clientX: x, clientY: y, buttons: /down/.test(type) ? 1 : 0 };
      to.dispatchEvent(type.startsWith("pointer") ? new PointerEvent(type, { ...about, pointerId: 1, pointerType: "mouse", isPrimary: true })
        : new MouseEvent(type, about));
    }
  };
  let used = false;
  for (let i = 0; i < 8 && !recording(); i++) {
    const video = player();
    if (!video) return "no bar";
    const box = video.getBoundingClientRect();
    send(video, ["pointerover", "mouseover", "pointermove", "mousemove"], box.left + box.width / 2, box.top + box.height / 2); // shows the bar
    await wait(200);
    const twitch = document.querySelector("[data-a-target=player-seekbar]");
    const kick = [...document.querySelectorAll("[role=slider]")].find((e) => Number(e.getAttribute("aria-valuemax")) > 60_000); // in ms
    const bar = twitch ?? kick?.closest("[aria-disabled]");
    if (!bar) continue;
    if (!twitch) length = Number(kick!.getAttribute("aria-valuemax")) / 1000;
    used = true;
    const at = bar.getBoundingClientRect();
    // Roughly is enough. Too close to the end means live.
    const x = at.left + at.width * (length > 100 ? Math.max(1, Math.min(seconds, length - 90)) / length : 0.5);
    send(bar, twitch ? ["mousedown", "mouseup", "click"] : ["pointerdown", "pointerup"], x, at.top + at.height / 2);
    for (let j = 0; j < 30 && !recording(); j++) await wait(200);
    break;
  }
  if (page.vodSearchJump !== mine) return "yes";
  const video = player();
  if (!video || !recording() || seconds > video.duration + 15) return used || recording() ? "bar did nothing" : "no bar";
  for (let i = 0; i < 6 && page.vodSearchJump === mine; i++) { // it may still go to where the bar was used
    if (i === 0 || Math.abs(video.currentTime - seconds) > 10) video.currentTime = seconds;
    await wait(300);
  }
  return "yes";
}

let opening = 0; // so that an older jump does not move the player again

const world = (key: VideoKey) => (key.site === "youtube" ? "MAIN" : "ISOLATED");

export async function getTime(tabId: number, key: VideoKey): Promise<number | null> {
  const [done] = await chrome.scripting.executeScript({ target: { tabId }, world: world(key), func: readTime });
  return typeof done?.result === "number" ? done.result : null;
}

export async function seek(tabId: number, key: VideoKey, seconds: number): Promise<void> {
  const [done] = await chrome.scripting.executeScript({ target: { tabId }, world: world(key), func: setTime, args: [seconds] });
  if (done?.result === "ad") throw new Error("an advertisement is playing. Try again when it is over.");
  if (done?.result === "too early") throw new Error("YouTube does not let you go back that far in this stream.");
  if (done?.result !== "done") await openAt(tabId, key, seconds);
  else opening++;
}

/** Goes back without leaving the live page, if that page can. length: about how long the stream is now, or 0. */
export async function goBack(tabId: number, seconds: number, length: number): Promise<WentBack> {
  const [done] = await chrome.scripting.executeScript({ target: { tabId }, func: goBackInPage, args: [seconds, length] });
  return done?.result ?? "no bar";
}

/** Opens the video in this tab at a moment. Kick may ignore the time in the address, so there we also set it in the player. */
export async function openAt(tabId: number, key: VideoKey, seconds: number): Promise<void> {
  const mine = ++opening;
  await chrome.tabs.update(tabId, { url: link(key, seconds) });
  if (key.site === "kick") await settle(tabId, key, seconds, mine);
}

/** Goes to the browser tab that has this video open, or opens a new one. seconds: also jump there. */
export async function openVideo(key: VideoKey, seconds?: number): Promise<void> {
  const same = (url?: string) => { const k = parseUrl(url); return k?.site === key.site && k.id === key.id; };
  const open = (await chrome.tabs.query({})).find((t) => same(t.url));
  if (open?.id !== undefined) {
    await chrome.tabs.update(open.id, { active: true });
    await chrome.windows.update(open.windowId, { focused: true });
    if (seconds !== undefined) await seek(open.id, key, seconds);
    return;
  }
  const mine = ++opening;
  const made = await chrome.tabs.create({ url: link(key, seconds) });
  if (seconds && key.site === "kick" && made.id !== undefined) await settle(made.id, key, seconds, mine);
}

/** Sets the time in a page that is still loading, until it stays. */
async function settle(tabId: number, key: VideoKey, seconds: number, mine: number): Promise<void> {
  for (let i = 0, good = 0; i < 60 && good < 3; i++) { // good: the player may still go elsewhere while it starts
    await new Promise((r) => setTimeout(r, 500));
    const now = parseUrl((await chrome.tabs.get(tabId)).url);
    if (mine !== opening) return;
    if (now?.id !== key.id) continue;
    const at = await getTime(tabId, key).catch(() => null); // the page may be loading
    if (at !== null && Math.abs(at - seconds) < 15) good++;
    else await chrome.scripting.executeScript({ target: { tabId }, func: setTime, args: [seconds] }).catch(() => {});
  }
}
