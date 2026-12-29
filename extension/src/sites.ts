/** The video sites: which video a page shows, links to a moment, and the player in the page. */
import type { VideoKey } from "./api.js";

const TWITCH = /^https:\/\/www\.twitch\.tv\/(?:videos|[^/]+\/v(?:ideo)?)\/(\d{1,20})(?:[/?#]|$)/;
const YOUTUBE_ID = /^[A-Za-z0-9_-]{11}$/;

export function parseUrl(url: string | undefined): VideoKey | null {
  const twitch = url?.match(TWITCH)?.[1];
  if (twitch) return { site: "twitch", id: twitch };
  if (!url?.startsWith("https://www.youtube.com/")) return null;
  const { pathname, searchParams } = new URL(url);
  const id = pathname === "/watch" ? searchParams.get("v") : pathname.match(/^\/live\/([^/]+)/)?.[1];
  return id && YOUTUBE_ID.test(id) ? { site: "youtube", id } : null;
}

/** The site of a page, if we support it. */
export function siteName(url: string | undefined): "Twitch" | "YouTube" | null {
  if (url?.startsWith("https://www.twitch.tv/")) return "Twitch";
  return url?.startsWith("https://www.youtube.com/") ? "YouTube" : null;
}

const NOT_CHANNELS = new Set(["directory", "videos", "settings", "subscriptions", "search", "downloads", "jobs", "turbo", "drops",
  "wallet", "inventory", "friends", "p", "store", "login", "signup", "following", "privacy", "prime", "popout", "moderator", "u"]);

/** The name of the channel if this is its live page. */
export function parseChannel(url: string | undefined): string | null {
  const name = url?.match(/^https:\/\/www\.twitch\.tv\/([A-Za-z0-9_]{1,25})\/?(?:[?#]|$)/)?.[1]?.toLowerCase();
  return name && !NOT_CHANNELS.has(name) ? name : null;
}

export function link({ site, id }: VideoKey, seconds = 0): string {
  const s = Math.floor(seconds);
  if (site === "youtube") return `https://www.youtube.com/watch?v=${id}&t=${s}s`;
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
  const video = (player ?? document).querySelector("video");
  if (!video || !video.duration) return "no player";
  if (seconds < (player?.getProgressState?.()?.seekableStart ?? 0) - 30) return "too early";
  const ahead = (player?.getCurrentTime?.() ?? video.currentTime) - video.currentTime;
  video.currentTime = seconds - (Math.abs(ahead) > 60 ? ahead : 0); // a paused video stays paused
  return "done";
}

function readTime(): number | null {
  const player = document.querySelector<Player>("#movie_player");
  if (player?.classList.contains("ad-showing")) return null;
  return player?.getCurrentTime?.() ?? (player ?? document).querySelector("video")?.currentTime ?? null;
}

const world = (key: VideoKey) => (key.site === "youtube" ? "MAIN" : "ISOLATED");

export async function getTime(tabId: number, key: VideoKey): Promise<number | null> {
  const [done] = await chrome.scripting.executeScript({ target: { tabId }, world: world(key), func: readTime });
  return typeof done?.result === "number" ? done.result : null;
}

export async function seek(tabId: number, key: VideoKey, seconds: number): Promise<void> {
  const [done] = await chrome.scripting.executeScript({ target: { tabId }, world: world(key), func: setTime, args: [seconds] });
  if (done?.result === "ad") throw new Error("an advertisement is playing. Try again when it is over.");
  if (done?.result === "too early") throw new Error("YouTube does not let you go back that far in this stream.");
  if (done?.result !== "done") await chrome.tabs.update(tabId, { url: link(key, seconds) });
}
