import type { VideoKey } from "./api.js";

const VOD = /^https:\/\/www\.twitch\.tv\/(?:videos|[^/]+\/v(?:ideo)?)\/(\d{1,20})(?:[/?#]|$)/;

export function parseUrl(url: string | undefined): VideoKey | null {
  const id = url?.match(VOD)?.[1];
  return id ? { site: "twitch", id } : null;
}

export function link({ id }: VideoKey, seconds = 0): string {
  const s = Math.floor(seconds);
  return `https://www.twitch.tv/videos/${id}?t=${Math.floor(s / 3600)}h${Math.floor(s / 60) % 60}m${s % 60}s`;
}

/** Runs inside the page, so it cannot use anything from outside this function. */
function setTime(seconds: number): boolean {
  const video = document.querySelector("video");
  if (!video || !video.duration) return false;
  video.currentTime = seconds; // a paused video stays paused
  return true;
}

function readTime(): number | null {
  return document.querySelector("video")?.currentTime ?? null;
}

export async function getTime(tabId: number): Promise<number | null> {
  const [done] = await chrome.scripting.executeScript({ target: { tabId }, func: readTime });
  return done?.result ?? null;
}

export async function seek(tabId: number, key: VideoKey, seconds: number): Promise<void> {
  const [done] = await chrome.scripting.executeScript({ target: { tabId }, func: setTime, args: [seconds] });
  if (!done?.result) await chrome.tabs.update(tabId, { url: link(key, seconds) });
}
