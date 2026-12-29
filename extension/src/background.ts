/** Shows progress on the icon and a notification at the end, also when the panel is closed. */
import { HOST, isWorking, peekVideo, type Video, type VideoKey } from "./api.js";
import { link } from "./sites.js";

const ALARM = "status"; // wakes this script if Chrome put it to sleep
const EVERY = 5000;

void chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });

async function watched(): Promise<VideoKey[]> {
  return ((await chrome.storage.local.get("watched")).watched as VideoKey[] | undefined) ?? [];
}

const same = (a: VideoKey, b: VideoKey) => a.site === b.site && a.id === b.id;

/** A percentage means the graphics card is in use. A check mark stays until the panel is opened. */
async function setBadge(working: Video[], finished: Video[]) {
  const active = working.find((v) => v.state === "transcribing") ?? working.find((v) => v.state === "downloading");
  if (active) {
    const percent = active.state === "transcribing" ? active.coverage?.percent ?? 0 : 0;
    await badge(`${percent}%`, "#6d3bd1", active.state === "transcribing"
      ? `VOD Search: transcribing, ${percent}%. Using the graphics card.` : "VOD Search: downloading audio");
  } else if (working.length) {
    await badge("...", "#6d3bd1", "VOD Search: waiting");
  } else if (finished.some((v) => v.state === "failed")) {
    await badge("!", "#b3261e", "VOD Search: transcription failed");
  } else if (finished.some((v) => v.state === "ready" || v.state === "live")) {
    await badge("\u2713", "#1e7d3c", "VOD Search: ready to search");
  } else {
    await clearBadge();
  }
}

async function badge(text: string, color: string, title: string) {
  await chrome.action.setBadgeBackgroundColor({ color });
  await chrome.action.setBadgeTextColor({ color: "#ffffff" });
  await chrome.action.setBadgeText({ text });
  await chrome.action.setTitle({ title });
}

async function clearBadge() {
  await chrome.action.setBadgeText({ text: "" });
  await chrome.action.setTitle({ title: "VOD Search" });
}

/** Directly if possible. The launcher knows for sure when there is no answer, but starts a process each time. */
async function ask(keys: VideoKey[]): Promise<{ running: boolean; videos: Video[] } | null> {
  const direct = await Promise.all(keys.map(peekVideo));
  if (direct.every((v) => v !== null)) return { running: true, videos: direct };
  const reply = await chrome.runtime.sendNativeMessage(HOST, { cmd: "status", videos: keys });
  return reply?.ok ? reply : null;
}

function notify(id: string, title: string, message: string) {
  chrome.notifications.create(id, { type: "basic", iconUrl: chrome.runtime.getURL("icon.png"), title, message });
}

let next: ReturnType<typeof setTimeout> | undefined;

async function check() {
  const keys = await watched();
  if (!keys.length) return;
  const reply = await ask(keys);
  if (!reply) return; // try again at the next alarm
  const videos = reply.videos;
  for (const v of videos) {
    const name = v.title ?? `Video ${v.id}`;
    if (v.state === "ready" || v.state === "live") notify(`${v.site}/${v.id}`, "Ready to search", name);
    if (v.state === "failed") notify(`${v.site}/${v.id}`, "Transcription failed", `${name}\n${v.error ?? ""}`);
  }
  const working = videos.filter((v) => isWorking(v.state));
  // Keep any video that was added while we were waiting for the reply.
  const added = (await watched()).filter((k) => !keys.some((old) => same(old, k)));
  const left = [...working.map(({ site, id }) => ({ site, id })), ...added];
  await chrome.storage.local.set({ watched: left });
  await setBadge(working, videos.filter((v) => !isWorking(v.state)));
  clearTimeout(next);
  if (left.length) next = setTimeout(() => void checkSoon(), EVERY);
  else await chrome.alarms.clear(ALARM);
}

// One check at a time, or a video could be announced twice.
let checking: Promise<void> = Promise.resolve();
function checkSoon() {
  checking = checking.then(check).catch((e) => console.warn("Status check failed", e));
  return checking;
}

chrome.runtime.onMessage.addListener((message: { type: string; key?: VideoKey }, _sender, reply) => {
  (async () => {
    if (message.type === "watch" && message.key) {
      const { site, id } = message.key;
      const keys = await watched();
      if (!keys.some((k) => same(k, { site, id }))) {
        await chrome.storage.local.set({ watched: [...keys, { site, id }] });
      }
      if (!(await chrome.alarms.get(ALARM))) await chrome.alarms.create(ALARM, { periodInMinutes: 0.5 });
    }
    if (message.type === "opened" && !(await watched()).length) await clearBadge();
    if (message.type === "test") {
      notify("test", "Notifications work", "You will see one like this when a video is ready.");
    }
    await checkSoon();
  })().finally(() => reply(true));
  return true; // reply comes later
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM) void checkSoon();
});

chrome.notifications.onClicked.addListener((id) => {
  chrome.notifications.clear(id);
  const [site, videoId] = id.split("/");
  if ((site === "twitch" || site === "youtube") && videoId) void chrome.tabs.create({ url: link({ site, id: videoId }) });
});
