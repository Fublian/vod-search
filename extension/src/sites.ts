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
  return player?.getCurrentTime?.() ?? (document.querySelector<HTMLVideoElement>("video#video-player") ?? (player ?? document).querySelector("video"))?.currentTime ?? null;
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

/** Opens the video in this tab at a moment. Kick may ignore the time in the address, so there we also set it in the player. */
export async function openAt(tabId: number, key: VideoKey, seconds: number): Promise<void> {
  const mine = ++opening;
  await chrome.tabs.update(tabId, { url: link(key, seconds) });
  if (key.site !== "kick") return;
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
