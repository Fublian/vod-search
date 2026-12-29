/** Shows progress on the icon and a notification at the end, also when the panel is closed. */
import { HOST, isWorking, type Video, type VideoKey } from "./api.js";
import { link } from "./twitch.js";

const ALARM = "status";

void chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });

async function watched(): Promise<VideoKey[]> {
  return ((await chrome.storage.local.get("watched")).watched as VideoKey[] | undefined) ?? [];
}

const same = (a: VideoKey, b: VideoKey) => a.site === b.site && a.id === b.id;

async function setBadge(videos: Video[]) {
  const active = videos.find((v) => v.state === "transcribing" || v.state === "downloading");
  const text = active ? `${active.state === "transcribing" ? active.coverage?.percent ?? 0 : 0}%` : videos.length ? "..." : "";
  await chrome.action.setBadgeBackgroundColor({ color: "#6d3bd1" });
  await chrome.action.setBadgeText({ text });
}

function notify(id: string, title: string, message: string) {
  chrome.notifications.create(id, { type: "basic", iconUrl: chrome.runtime.getURL("icon.png"), title, message });
}

async function check() {
  const keys = await watched();
  let videos: Video[] = [];
  if (keys.length) {
    const reply = await chrome.runtime.sendNativeMessage(HOST, { cmd: "status", videos: keys });
    if (!reply?.ok) return; // try again at the next alarm
    if (!reply.running) {
      notify("stopped", "Transcription stopped", "Open the VOD Search panel to continue.");
    }
    videos = reply.videos;
  }
  for (const v of videos) {
    const name = v.title ?? `VOD ${v.id}`;
    if (v.state === "ready") notify(`${v.site}/${v.id}`, "Ready to search", name);
    if (v.state === "failed") notify(`${v.site}/${v.id}`, "Transcription failed", `${name}\n${v.error ?? ""}`);
  }
  const working = videos.filter((v) => isWorking(v.state));
  // Keep any video that was added while we were waiting for the reply.
  const added = (await watched()).filter((k) => !keys.some((old) => same(old, k)));
  const left = [...working.map(({ site, id }) => ({ site, id })), ...added];
  await chrome.storage.local.set({ watched: left });
  await setBadge(working);
  if (!left.length) await chrome.alarms.clear(ALARM);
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
  if (site === "twitch" && videoId) void chrome.tabs.create({ url: link({ site, id: videoId }) });
});
