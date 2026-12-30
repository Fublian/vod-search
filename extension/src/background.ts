/** Shows progress on the icon and a notification at the end, also when the panel is closed. */
import { HOST, isWorking, launch, peekStatus, peekVideo, stillOpen, stopKeepingUp, type Video, type VideoKey } from "./api.js";
import { link, parseChannel, parseUrl } from "./sites.js";

const ALARM = "status"; // wakes this script if Chrome put it to sleep
const LIVE_ALARM = "live";
const AUTO_ALARM = "auto";
const LOOK_EVERY = 30 * 60_000; // for new videos, when the companion is not running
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
    await badge(`${percent}%`, "#0b566f", active.state === "transcribing"
      ? `VOD Search: transcribing, ${percent}%. Using the graphics card.` : "VOD Search: downloading audio");
  } else if (working.length) {
    await badge("...", "#0b566f", "VOD Search: waiting");
  } else if ((await followed()).length) {
    await restBadge();
  } else if (finished.some((v) => v.state === "failed")) {
    await badge("!", "#b3261e", "VOD Search: transcription failed");
  } else if (finished.some((v) => v.state === "ready" || v.state === "live")) {
    await badge("\u2713", "#1e7d3c", "VOD Search: ready to search");
  } else {
    await restBadge();
  }
}

async function badge(text: string, color: string, title: string) {
  await chrome.action.setBadgeBackgroundColor({ color });
  await chrome.action.setBadgeTextColor({ color: "#ffffff" });
  await chrome.action.setBadgeText({ text });
  await chrome.action.setTitle({ title });
}

/** When nothing is going on right now. */
async function restBadge() {
  if ((await followed()).length) return badge("LIVE", "#0b566f", "VOD Search: transcribing a live stream automatically");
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
  let reply = await ask(keys);
  const { begun, closed } = await chrome.storage.session.get(["begun", "closed"]);
  if (reply && !reply.running && !begun && !closed) {
    await launch(); // it stopped together with Chrome. Only once after each start of Chrome (begun)
    reply = await ask(keys);
  }
  if (!reply) return; // try again at the next alarm
  const videos = reply.videos;
  for (const v of videos) {
    if (v.keep_up || v.auto) continue; // or there would be one every few minutes, or for things nobody waits for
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

// ---------- live streams that are kept up to date ----------
// Only as long as the stream is open in a tab. The companion stops by itself when it no longer hears from us.

interface Followed extends VideoKey { login: string | null } // login: it was opened from the page of this channel

async function followed(): Promise<Followed[]> {
  return ((await chrome.storage.session.get("followed")).followed as Followed[] | undefined) ?? [];
}

async function setFollowed(list: Followed[]) {
  await chrome.storage.session.set({ followed: list });
  if (!list.length) await chrome.alarms.clear(LIVE_ALARM);
  else if (!(await chrome.alarms.get(LIVE_ALARM))) await chrome.alarms.create(LIVE_ALARM, { periodInMinutes: 0.5 });
  if (!(await watched()).length) await restBadge();
}

async function checkFollowed() {
  const urls = (await chrome.tabs.query({})).map((t) => t.url);
  for (const f of await followed()) {
    const open = urls.some((url) => {
      const key = parseUrl(url);
      return key ? same(key, f) : f.login !== null && parseChannel(url) === f.login;
    });
    const reply = open ? await stillOpen(f) : await stopKeepingUp(f);
    if (reply?.keep_up) continue;
    if (!reply && open) continue; // no answer; try again
    await setFollowed((await followed()).filter((other) => !same(other, f)));
    const v = open ? await peekVideo(f) : null; // it ended by itself
    if (v) notify(`${v.site}/${v.id}`, v.state === "ready" || !v.live ? "The stream has ended" : "Automatic transcription of this stream has stopped", v.title ?? "");
  }
}

// ---------- channels whose new videos are transcribed automatically ----------
// The companion does the work. This starts it now and then, and shows on the icon that it is busy.

async function checkAuto() {
  if (!(await chrome.storage.local.get("auto")).auto) return void await chrome.alarms.clear(AUTO_ALARM);
  const status = await peekStatus().catch(() => null);
  if (status) {
    for (const key of status.active) await watch(key);
    if (status.active.length) await checkSoon();
    return;
  }
  const { closed, looked = 0 } = await chrome.storage.session.get(["closed", "looked"]) as { closed?: boolean; looked?: number };
  if (closed || Date.now() - looked < LOOK_EVERY) return; // closed: by the user, so not started again behind their back
  await chrome.storage.session.set({ looked: Date.now() });
  await launch();
}

// Wakes this script when Chrome starts. Something may be unfinished from the last time.
chrome.runtime.onStartup.addListener(() => void checkSoon());
void checkSoon();

async function planAuto() {
  if ((await chrome.storage.local.get("auto")).auto && !(await chrome.alarms.get(AUTO_ALARM))) await chrome.alarms.create(AUTO_ALARM, { periodInMinutes: 1 });
}
void planAuto();

async function watch({ site, id }: VideoKey) {
  const keys = await watched();
  if (!keys.some((k) => same(k, { site, id }))) await chrome.storage.local.set({ watched: [...keys, { site, id }] });
  if (!(await chrome.alarms.get(ALARM))) await chrome.alarms.create(ALARM, { periodInMinutes: 0.5 });
}

chrome.runtime.onMessage.addListener((message: { type: string; key?: VideoKey; login?: string | null; on?: boolean }, _sender, reply) => {
  (async () => {
    if (message.type === "watch" && message.key) await watch(message.key);
    if (message.type === "auto") await planAuto();
    if (message.type === "opened" && !(await watched()).length) await restBadge();
    if (message.type === "keep up" && message.key) {
      await setFollowed([...(await followed()).filter((f) => !same(f, message.key!)),
        ...(message.on ? [{ site: message.key.site, id: message.key.id, login: message.login ?? null }] : [])]);
    }
    if (message.type === "test") {
      notify("test", "Notifications work", "You will see one like this when a video is ready.");
    }
    await checkSoon();
  })().finally(() => reply(true));
  return true; // reply comes later
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM) void checkSoon();
  if (alarm.name === LIVE_ALARM) void checkFollowed();
  if (alarm.name === AUTO_ALARM) void checkAuto().catch((e) => console.warn("Could not look for new videos", e));
});

chrome.notifications.onClicked.addListener((id) => {
  chrome.notifications.clear(id);
  const [site, videoId] = id.split("/");
  if ((site === "twitch" || site === "youtube" || site === "kick") && videoId) void chrome.tabs.create({ url: link({ site, id: videoId }) });
});
