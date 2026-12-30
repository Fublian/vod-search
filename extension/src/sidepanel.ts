import * as api from "./api.js";
import type { AI, SearchResponse, Status, Video, VideoKey } from "./api.js";
import { inUse, onChange, showAI } from "./ai.js";
import { card } from "./card.js";
import { showChannels, updateChannels } from "./channels.js";
import { $, byline, clock, element, message, picture, timeLeft } from "./dom.js";
import { onGo, onSetUp, searchFor, showSearchable } from "./everywhere.js";
import { showSettings } from "./settings.js";
import { fileName, toSrt } from "./srt.js";
import * as transcript from "./transcript.js";
import { onOpen, showLibrary, updateLibrary } from "./library.js";
import { getTime, goBack, openAt, parseChannel, parseUrl, seek, siteName } from "./sites.js";

let tabId: number | undefined;
let current: VideoKey | null | undefined; // undefined until the first look at the tab
let video: Video | null = null;
let channel: string | null = null; // set on the live page of a channel
let poll: ReturnType<typeof setTimeout> | undefined;
let searches = 0; // so a slow old search cannot replace a newer one
let programStopped = false; // by the user, so do not start it again behind their back

const isCurrent = (key: VideoKey) => current?.site === key.site && current.id === key.id;
const tellBackground = (body: object) => chrome.runtime.sendMessage(body).catch(() => {});
const hasText = (v: Video | null) => (v?.coverage?.transcribed_seconds ?? 0) > 0;

// ---------- tabs ----------

const TABS = ["search", "transcript", "home", "settings"] as const;
type Tab = (typeof TABS)[number];
let tab: Tab = "search";
let previous: Tab = "search"; // the list of videos took its place
const openTabs = () => TABS.filter((t) => !$(`tab-${t}`).hidden);

function openTab(name: Tab) {
  tab = name;
  for (const t of TABS) {
    $(`${t}-view`).hidden = t !== name;
    $(`tab-${t}`).setAttribute("aria-selected", String(t === name));
    $(`tab-${t}`).tabIndex = t === name ? 0 : -1;
  }
  $("tabs").style.setProperty("--tab", String(openTabs().indexOf(name)));
  $("tabs").style.setProperty("--tabs", String(openTabs().length));
  if (name === "settings" && !programStopped) {
    void showSettings();
    void showAI();
  }
  if (name === "home") openPart(part);
  if (name === "transcript") {
    transcript.scrollToCurrent();
    void loadTranscript();
  }
}

// The three parts of the Videos tab.
const PARTS = ["videos", "all", "channels"] as const;
let part: (typeof PARTS)[number] = "videos";

function openPart(name: typeof part) {
  part = name;
  for (const p of PARTS) $(`part-${p}`).hidden = p !== name;
  if (name === "channels") void showChannels();
  else void showLibrary();
  if (name === "all") void showSearchable();
}
for (const input of document.querySelectorAll<HTMLInputElement>("input[name=part]")) {
  input.onchange = () => {
    openPart(input.value as typeof part);
    $("home-view").scrollTop = 0;
  };
}

/** From the Search tab, with the same question. */
$("scope-all").onclick = () => {
  part = "all";
  document.querySelector<HTMLInputElement>("input[name=part][value=all]")!.checked = true;
  openTab("home");
  $("home-view").scrollTop = 0;
  searchFor($<HTMLInputElement>("query").value.trim());
};
onSetUp(() => openTab("settings"));

/** Without a video there is nothing to search: show what can be opened instead. Settings stay. */
function showHome(url: string | undefined, on: boolean) {
  $("tab-search").hidden = $("tab-transcript").hidden = on;
  $("sites").hidden = !on;
  $("this-video").hidden = on;
  const site = siteName(url);
  $("home-title").textContent = site ? `Open a video on ${site}` : "This page has no video to search";
  $("home-text").textContent = site ? "Choose a video or a live stream, and it appears here." : "VOD Search works on these sites:";
  if (on && tab !== "settings" && tab !== "home") previous = tab;
  const stay = tab === "settings" || tab === "home" && part !== "videos"; // going through results in all videos, for example
  openTab(stay ? tab : on ? "home" : tab === "home" ? previous : tab);
}

onOpen((item) => {
  if (!isCurrent(item)) return false;
  openTab("search");
  return true;
});

onGo((key, seconds) => {
  if (!isCurrent(key)) return false;
  void goTo(key, seconds);
  return true;
});

for (const t of TABS) $(`tab-${t}`).onclick = () => openTab(t);
$("tabs").onkeydown = (e) => {
  const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
  if (!step) return;
  const tabs = openTabs();
  openTab(tabs[(tabs.indexOf(tab) + step + tabs.length) % tabs.length]!);
  $(`tab-${tab}`).focus();
};

// ---------- the video in the active browser tab ----------

async function followBrowser() {
  const [active] = await chrome.tabs.query({ active: true, currentWindow: true });
  const key = parseUrl(active?.url);
  const login = parseChannel(active?.url);
  tabId = active?.id;
  const sameChannel = login === channel;
  channel = login;
  $("open-vod").hidden = video === null || channel === null; // the same video can be on both pages
  if (!key && !login) showHome(active?.url, true);
  if (login ? sameChannel && current !== undefined : current !== undefined && (key ? isCurrent(key) : current === null && sameChannel)) return;
  if (key || login) showHome(active?.url, false);
  startWith(key, login ? "Looking for the VOD of this stream" : "");
  if (login) await findLive(login);
  else if (key) await refresh();
}

/** On a channel page: a stream can be searched while it is live, if the streamer keeps VODs. */
async function findLive(login: string) {
  if (programStopped) return showProblem("The background program is closed.", "Start it again");
  const again = "Check again";
  const problem = (text: string, bad = false) => {
    showProblem("", again);
    $(bad ? "error" : "info").textContent = text;
    $("action").onclick = () => void run($<HTMLButtonElement>("action"), () => findLive(login));
  };
  try {
    const found = await api.getChannel(login);
    if (channel !== login) return;
    if (found.id) {
      startWith({ site: login.split("/")[0]!, id: found.id }, "");
      await refresh();
    } else if (found.live) {
      problem("This stream is live, but it has no VOD that can be opened. The streamer has probably turned VODs off, so there is nothing to search. "
        + "If it only just started, check again in a minute.");
    } else {
      problem("This channel is not live. Open one of its VODs to search in it.");
    }
  } catch (e) {
    if (channel === login) problem(message(e), true);
  }
}

/** Starts clean with another video, or with none. */
function startWith(key: VideoKey | null, none: string) {
  current = key;
  video = null;
  clicked = null;
  clearTimeout(poll);
  clearResults();
  transcript.clear();
  $<HTMLInputElement>("query").value = "";
  $("title").textContent = "VOD Search";
  $("error").textContent = "";
  if (key || none) $("info").replaceChildren(byline(null, none || "Loading", "", true));
  else $("info").textContent = "Find the moment it was said";
  const site = key?.site ?? channel?.split("/")[0];
  $("mark").replaceChildren(site ? picture(`logo-${site}`, `logo ${site}`) : picture("mark-own"));
  showControls(null);
}

async function refresh() {
  const key = current;
  if (!key || programStopped) return;
  clearTimeout(poll);
  try {
    const next = await api.getVideo(key);
    if (isCurrent(key)) show(next);
  } catch (e) {
    if (isCurrent(key)) showProblem(message(e), "Try again");
  }
}

function showProblem(text: string, button: string) {
  $("info").textContent = "";
  $("error").textContent = text;
  showControls(null);
  const action = $<HTMLButtonElement>("action");
  action.textContent = button;
  action.className = "primary";
  action.hidden = false;
  action.onclick = () => void run(action, async () => {
    programStopped = false;
    $("error").textContent = "";
    if (channel && !current) await findLive(channel);
    else await refresh();
  });
}

/** How long ago the last transcribed moment of a live stream was said. */
function ago({ said_at }: Video): string {
  if (!said_at) return "";
  const seconds = Math.max(0, Date.now() / 1000 - said_at), all = Math.floor(seconds / 60), hours = Math.floor(all / 60);
  if (all < 1) return ` (${Math.max(10, Math.floor(seconds / 10) * 10)} s ago)`;
  return ` (${hours ? `${hours} h ` : ""}${all % 60} min ago)`;
}

function showInfo(next: Video) {
  const working = api.isWorking(next.state);
  const c = next.coverage;
  const live = next.live || next.state === "live"; // it has no length yet
  const length = c?.duration_seconds && !live ? clock(c.duration_seconds) : "";
  const percent = c?.percent ?? 0, captions = next.source?.startsWith("youtube");
  const upTo = `Transcribed up to ${clock(next.until ?? 0)}${ago(next)}`;
  // What happens with it, and the details.
  const states: Record<api.State, [string, string]> = {
    waiting: [percent ? `Waiting at ${percent}%` : "Waiting", "Auto sync does this one while you are away."],
    not_indexed: ["Not transcribed yet", next.site === "youtube"
      ? "Seconds with captions, else a minute per hour" : "About 4 minutes for a 5-hour stream"],
    queued: next.ahead ? ["In the queue", `${next.ahead} video${next.ahead === 1 ? "" : "s"} before this one`] : ["Starting", ""],
    downloading: ["Downloading", `${Math.round((next.progress ?? 0) * 100)}%${timeLeft(next.left)}`],
    transcribing: [captions ? "Reading captions" : "Transcribing", `${percent}%${captions ? "" : timeLeft(next.left)}`],
    ready: [{ "youtube:auto": "Automatic captions", "youtube:captions": "Captions" }[next.source ?? ""] ?? "Transcribed", length],
    live: next.live ? ["Live", upTo] : ["Ended", `YouTube is still working on it. ${upTo}`],
    failed: ["Failed", ""],
    cancelled: [percent ? `Stopped at ${percent}%` : "Stopped", length],
  };
  const updating = live && working && hasText(next); // say the same as between two updates, so nothing moves
  const [state, rest] = updating ? ["Updating", upTo] : states[next.state];
  $("info").replaceChildren(byline(next.channel ?? null, state, rest, working && next.state !== "queued"));
}

setInterval(() => {
  if (video?.said_at) showInfo(video);
}, 10_000);

function show(next: Video) {
  const old = video;
  video = next;
  const working = api.isWorking(next.state);
  if (old?.state !== next.state) void updateLibrary();
  if (old && api.isWorking(old.state) && !working) void tellBackground({ type: "check" });

  $("title").textContent = next.title ?? "VOD Search";
  showInfo(next);
  const c = next.coverage;
  $("error").textContent = next.state === "failed" ? next.error ?? "" : "";
  showControls(next);
  clearTimeout(poll);
  const chatBusy = next.chat?.state === "downloading" || next.chat?.state === "waiting";
  if (working || chatBusy || next.keep_up || next.state === "waiting") poll = setTimeout(() => void refresh(), working ? 1000 : 3000);
  $("chat-note").textContent = !hasText(next) ? "" : next.chat?.state === "failed" ? "The chat could not be downloaded, so it is not used as a hint."
    : chatBusy ? `Downloading the chat as an extra hint${next.chat!.progress ? `, ${Math.round(next.chat!.progress * 100)}%` : ""}.` : "";
  const chatArrived = old?.chat && old.chat.state !== "ready" && next.chat?.state === "ready";

  const grew = (c?.transcribed_seconds ?? 0) > (old?.coverage?.transcribed_seconds ?? 0);
  if (grew) void loadTranscript();
  if (hasText(next) && !hasText(old)) void restoreSearch(next);
  else if (grew && !working || chatArrived) void searchAgain(); // now with everything
}

const KEEP_UP_OFF = "Uses your graphics card for a moment every few minutes, as long as this stream is open.";
const keepUpOn = (now: string) => `${now}. Stops when the stream ends or you leave it.`;
// Both texts, invisible: they keep room for the longest one, so nothing moves when it is switched on or off.
$("keep-up-room").replaceChildren(element("span", "", KEEP_UP_OFF), element("span", "", keepUpOn("Next update in less than a minute")));
const minutes = (seconds: number) => (seconds < 60 ? "less than a minute" : `${Math.round(seconds / 60)} min`);

function showControls(v: Video | null) {
  const working = v !== null && api.isWorking(v.state);
  $("search").hidden = $("scope").hidden = !hasText(v);
  if (v) {
    $("scope-what").textContent = `Searches the ${v.live ? "live stream" : v.site === "youtube" ? "video" : "VOD"} on your screen`;
  }
  showMode();
  $("search-empty").hidden = hasText(v);
  const loading = !v && current && !$("error").textContent;
  $("search-empty").textContent = loading ? "Loading..." : "You can search as soon as the first part of a video is transcribed.";
  $("transcript-empty").textContent = loading ? "Loading..." : "The transcript appears here as soon as the first part is transcribed.";
  $("transcript-empty").hidden = hasText(v);
  $<HTMLButtonElement>("remove").disabled = v === null || v.state === "not_indexed" || working;
  $("keep-up").hidden = !v?.live || !hasText(v);
  $("keep-up").querySelector("input")!.checked = v?.keep_up === true;
  $("keep-up-note").textContent = !v?.keep_up ? KEEP_UP_OFF : keepUpOn(working ? "Updating now" : `Next update in ${minutes(v.next_update ?? 0)}`);
  $("captions").hidden = v?.state !== "ready" || !v.source?.startsWith("youtube");
  const c = v?.coverage;
  $("transcript-end").textContent = !hasText(v) ? "" : v?.state === "ready" ? "End of the transcript"
    : v?.keep_up ? "The stream goes on. What is said next is added automatically."
    : v?.state === "live" ? "The stream goes on. Press Get the newest part to add what was said since."
    : `The rest has not been transcribed yet (${c?.percent ?? 0}% done).`;

  const progress = $<HTMLProgressElement>("progress");
  progress.hidden = !working;
  if (v?.state === "downloading") progress.value = (v.progress ?? 0) * 100;
  else if (v?.state === "transcribing") progress.value = c?.percent ?? 0;
  else progress.removeAttribute("value");

  $("open-vod").hidden = v === null || channel === null;
  const action = $<HTMLButtonElement>("action");
  action.hidden = v === null || v.state === "ready";
  if (!v) return;
  action.className = working ? "" : "primary";
  action.textContent = working ? "Stop"
    : v.state === "not_indexed" ? transcribeLabel() : v.state === "waiting" ? "Transcribe now" : v.state === "cancelled" ? "Continue" : v.state === "live" ? "Get the newest part" : "Try again";
  action.onclick = () => void run(action, working ? stop : transcribe);
}

/** Others that are being transcribed do not stop when you look at another tab. This one then waits for its turn. */
let status: Status | null = null;
const transcribeLabel = () => (status && status.active.length - status.automatic + status.queued >= status.at_once ? "Add to the queue" : "Transcribe");

$("keep-up").querySelector("input")!.onchange = (event) => {
  const box = event.target as HTMLInputElement, key = current, login = channel;
  if (!key) return;
  void (async () => {
    try {
      const next = await api.keepUp(key, box.checked);
      void tellBackground({ type: "keep up", key, login, on: box.checked });
      if (isCurrent(key)) show(next);
    } catch (e) {
      box.checked = !box.checked;
      $("error").textContent = message(e);
    }
  })();
};

/** Runs what a button does, with the button switched off until it is done. */
async function run(button: HTMLButtonElement, work: () => Promise<void>) {
  button.disabled = true;
  try {
    await work();
  } catch (e) {
    $("error").textContent = message(e);
  } finally {
    button.disabled = false;
    void showStatus();
  }
}

async function transcribe() {
  const key = current;
  if (!key) return;
  const next = await api.transcribe(key);
  void tellBackground({ type: "watch", key });
  if (isCurrent(key)) show(next);
}

$("again").onclick = () => void run($<HTMLButtonElement>("again"), async () => {
  const key = current;
  if (!key) return;
  const next = await api.transcribe(key, true);
  void tellBackground({ type: "watch", key });
  if (!isCurrent(key)) return;
  clearResults();
  transcript.clear();
  video = null;
  show(next);
});

async function stop() {
  const key = current;
  if (!key) return;
  const now = await api.getVideo(key); // if it finished a moment ago, this request would delete it
  const next = api.isWorking(now.state) ? await api.cancelOrRemove(key) : now;
  if (isCurrent(key)) show(next);
  void tellBackground({ type: "check" });
}

$("remove").onclick = () => {
  if (!confirm("Delete this transcript? You can make it again while the video is still online.")) return;
  void run($<HTMLButtonElement>("remove"), async () => {
    const key = current;
    if (!key) return;
    const next = await api.cancelOrRemove(key);
    if (!isCurrent(key)) return;
    clearResults();
    transcript.clear();
    show(next);
  }).then(() => showControls(video));
};

// ---------- search ----------

function clearResults() {
  searches++;
  $("outcome").textContent = "";
  $("coverage").textContent = "";
  $("results").replaceChildren();
  $("related-list").replaceChildren();
  $("related").hidden = true;
  $("notice").textContent = "";
  $("left-out").hidden = true;
  $("chat-only").hidden = true;
  $("whole").hidden = true;
  $("searching").hidden = true;
  if (aiSearch) void api.stopAISearch(aiSearch).catch(() => {});
  aiSearch = "";
}

// ---------- which way to search ----------

type Mode = "ai" | "text";
let ai: AI | null = null;
let chosen: Mode | undefined; // by the user; until then AI is used once it is set up
let aiSearch = ""; // the id of the one that is running

const mode = (): Mode => chosen ?? (ai && inUse(ai).ready ? "ai" : "text");
const modeInputs = document.querySelectorAll<HTMLInputElement>("input[name=mode]");

function showMode() {
  const usable = hasText(video) && ai !== null;
  $("modes").hidden = !usable;
  for (const input of modeInputs) input.checked = input.value === mode();
  const wanted = usable && mode() === "ai";
  const active = ai && inUse(ai);
  $("ai-setup-link").hidden = !wanted || active!.ready;
  $<HTMLButtonElement>("search-button").disabled = wanted && !active!.ready;
  $("ai-note").textContent = !wanted ? "" : !active!.ready
    ? "AI finds a subject even if the word itself is never said. Install one on this PC, or use your own key."
    : active!.private ? "" : `Sends parts of the transcript to ${active!.label}.`;
  $("find-none-note").textContent = "AI also finds a subject when other words were used. " + (!active?.ready ? "You can set one up first."
    : active.private ? "Uses the graphics card for a few seconds." : `Sends parts of the transcript to ${active.label}.`);
}

for (const input of modeInputs) {
  input.onchange = () => {
    chosen = input.value as Mode;
    void chrome.storage.local.set({ mode: chosen });
    showMode();
    // The same question the other way. AI only shows an earlier answer; a new one takes a press on Search.
    const query = $<HTMLInputElement>("query").value.trim();
    clearResults();
    if (current && query) void runSearch(current, query, false, true);
  };
}
transcript.onAsk((query) => {
  chosen = "ai"; // for now: the choice that is remembered stays
  $<HTMLInputElement>("query").value = query;
  openTab("search");
  clearResults();
  showMode();
  if (ai && inUse(ai).ready) $<HTMLFormElement>("search").requestSubmit();
});
$("ai-setup-link").onclick = () => openTab("settings");
onChange((next) => {
  ai = next;
  showMode();
});

/** Only once there is something to search, because asking starts the companion. */
async function loadMode() {
  chosen = (await chrome.storage.local.get("mode")).mode as Mode | undefined;
  ai = await api.getAI().catch(() => null);
  showMode();
}
let modeLoaded: Promise<void> | undefined;

$("search").onsubmit = (event) => {
  event.preventDefault();
  const query = $<HTMLInputElement>("query").value.trim();
  if (!current || !query) return;
  clearResults();
  $("outcome").textContent = "Searching...";
  void saveSearch(current, query);
  void runSearch(current, query);
};

/** earlierOnly: with AI, only show an answer from before instead of starting it. */
async function runSearch(key: VideoKey, query: string, whole = false, earlierOnly = false) {
  const mine = ++searches;
  $("error").textContent = "";
  try {
    const found = mode() === "ai" ? await askAI(mine, key, query, whole, earlierOnly) : await api.search(key, query);
    if (mine === searches && found) showResults(key, found, query);
  } catch (e) {
    if (mine !== searches) return;
    $("outcome").textContent = "";
    $("error").textContent = message(e);
  } finally {
    if (mine === searches) $("searching").hidden = true;
  }
}

async function askAI(mine: number, key: VideoKey, query: string, whole: boolean, earlierOnly: boolean) {
  let search = await api.startAISearch(key, query, whole, earlierOnly);
  while (search.state === "working") {
    if (mine !== searches) {
      void api.stopAISearch(search.id).catch(() => {});
      return null;
    }
    aiSearch = search.id;
    $("outcome").textContent = "";
    $("searching").hidden = false;
    $("step").textContent = search.step;
    await new Promise((r) => setTimeout(r, 400));
    search = await api.getAISearch(search.id);
  }
  if (mine !== searches) return null;
  aiSearch = "";
  if (search.state === "failed") throw new Error(search.step);
  if (search.state === "stopped") $("outcome").textContent = "Stopped";
  return search.result;
}

$("stop-search").onclick = () => {
  if (aiSearch) void api.stopAISearch(aiSearch).catch(() => {});
};

// The last search of each video is remembered, and done again when the panel opens.
type Saved = Record<string, string>;
const name = (key: VideoKey) => `${key.site}/${key.id}`;
const savedSearches = async () => ((await chrome.storage.local.get("searches")).searches as Saved | undefined) ?? {};

async function saveSearch(key: VideoKey, query: string) {
  const { [name(key)]: _, ...others } = await savedSearches();
  const newest = Object.entries(others).slice(-29);
  await chrome.storage.local.set({ searches: { ...Object.fromEntries(newest), [name(key)]: query } });
}

async function restoreSearch(key: VideoKey) {
  await (modeLoaded ??= loadMode());
  const query = (await savedSearches())[name(key)];
  const input = $<HTMLInputElement>("query");
  if (!query || !isCurrent(key) || input.value) return;
  input.value = query;
  await runSearch(key, query, false, true);
}

async function searchAgain() {
  const key = current;
  if (!key || !$("outcome").textContent) return;
  const query = (await savedSearches())[name(key)];
  if (query && isCurrent(key) && mode() === "text") await runSearch(key, query);
}

function showResults(key: VideoKey, found: SearchResponse, query: string) {
  const { percent, muted_seconds } = found.coverage;
  const place = (r: SearchResponse["results"][number]) => card(key, r, (seconds) => void goTo(key, seconds));
  const places = `${found.results.length} place${found.results.length === 1 ? "" : "s"}`;
  $("outcome").textContent = {
    found: `Yes: ${places}`,
    possible: found.ai ? `Possibly: ${places}, the AI is not sure` : `Possibly: ${places}, weak matches only`,
    chat_only: "Not found in what was said, but viewers wrote about it",
    not_found: found.ai && !found.whole ? `The AI found nothing in the most likely parts`
      : `No match in the ${percent}% that has been transcribed`,
  }[found.outcome];
  $("results").replaceChildren(...found.results.map(place));
  $("related-list").replaceChildren(...found.related.map(place));
  $("related").hidden = found.related.length === 0;
  const muted = muted_seconds >= 1
    ? ` ${muted_seconds < 60 ? "Less than 1" : Math.round(muted_seconds / 60)} min was muted by Twitch.` : "";
  $("coverage").textContent = (found.ai && !found.whole ? `The AI read the most likely parts, chosen from ${percent}% of the audio.`
    : `Searched ${percent}% of the audio.`) + muted;
  $("notice").textContent = found.notice ?? "";
  $("chat-only").hidden = found.chat_only.length === 0;
  $<HTMLDetailsElement>("chat-only").open = found.outcome === "chat_only";
  $("chat-only").querySelector("summary")!.textContent = `Only in chat (${found.chat_only.length})`;
  $("chat-only-list").replaceChildren(...found.chat_only.map(place));
  if (video?.chat?.state === "none") void refresh(); // this search may have started its download
  const leftOut = found.left_out ?? [];
  $("left-out").hidden = leftOut.length === 0;
  $("left-out").querySelector("summary")!.textContent = `Also said here (${leftOut.length})`;
  $("left-out-list").replaceChildren(...leftOut.map(place));
  $("whole").hidden = !found.ai || found.whole === true;
  const tokens = Math.max(1, Math.round((found.words ?? 0) * 1.5 / 1000));
  $("whole-note").textContent = "Slower, but reads everything. " + (ai && inUse(ai).private
    ? "Uses the graphics card until it is done." : `Sends the whole transcript, about ${tokens},000 tokens.`);
  $("whole-button").onclick = () => {
    clearResults();
    void runSearch(key, query, true);
  };
}

async function goTo(key: VideoKey, seconds: number) {
  if (tabId === undefined || !isCurrent(key)) return;
  $("error").textContent = "";
  try {
    if (!channel) await seek(tabId, key, seconds);
    else {
      const went = await goBack(tabId, seconds, streamLength());
      if (went === "yes") return;
      note(went === "no bar" ? "This live page has no time bar to go back with, so its VOD was opened."
        : "The player on the live page did not go back, so its VOD was opened.");
      await openAt(tabId, key, seconds);
    }
  } catch (e) {
    note(`Could not jump: ${message(e)}`);
  }
}

function note(text: string) {
  $("error").textContent = text;
  setTimeout(() => {
    if ($("error").textContent === text) $("error").textContent = "";
  }, 10_000);
}

/** About how long the live stream is by now. 0 if we cannot know. */
const streamLength = () => (video?.said_at ? Date.now() / 1000 - video.said_at + (video.until ?? 0) : video?.coverage?.duration_seconds ?? 0);

// The chat on a live page stays live. On the VOD's page it follows the video.
$("open-vod").onclick = () => void run($<HTMLButtonElement>("open-vod"), async () => {
  const key = current;
  if (!key || tabId === undefined) return;
  const at = await getTime(tabId, key).catch(() => null); // nothing while it plays live
  await openAt(tabId, key, Math.max(0, at ?? streamLength() - 30));
});

// ---------- transcript ----------

const LEAD = 1; // start this long before a line, or its first word is cut off
let clicked: number | null = null; // the start of the line that was clicked, until it has played

transcript.onLineClick((seconds) => {
  if (!current) return;
  clicked = seconds;
  transcript.setTime(seconds);
  void goTo(current, Math.max(0, seconds - LEAD));
});

let loading = false;

async function loadTranscript() {
  const key = current;
  if (!key || tab !== "transcript" || !hasText(video) || loading || programStopped) return;
  if (video?.state === "ready" && transcriptDone === name(key) && !transcript.isEmpty()) return;
  loading = true;
  if (transcript.isEmpty()) {
    $("transcript-empty").textContent = "Loading the transcript...";
    $("transcript-empty").hidden = false;
  }
  try {
    const complete = video?.state === "ready";
    const part = await api.getTranscript(key, transcript.last);
    if (!isCurrent(key)) return;
    transcript.add(part);
    transcriptDone = complete ? name(key) : "";
  } catch (e) {
    if (isCurrent(key)) $("error").textContent = message(e);
  } finally {
    loading = false;
    $("transcript-empty").hidden = hasText(video);
  }
  if (!isCurrent(key)) void loadTranscript();
}
let transcriptDone = "";

/** With words in the filter there is a choice: everything, or only the lines with those words. */
const choice = $("download-choice");
function openChoice(on: boolean) {
  choice.hidden = !on;
  $("download").setAttribute("aria-expanded", String(on));
}
$("download").onclick = () => {
  const { lines, matching } = transcript.counts();
  if (!matching || !choice.hidden) return matching ? openChoice(false) : download(false);
  $("download-all").querySelector("small")!.textContent = `${lines.toLocaleString("en")} lines`;
  $("download-found").querySelector("small")!.textContent = `${matching.toLocaleString("en")} line${matching === 1 ? "" : "s"} with "${transcript.wanted()}"`;
  openChoice(true);
  $("download-all").focus();
};
$("download-all").onclick = () => download(false);
$("download-found").onclick = () => download(true);
document.addEventListener("pointerdown", (e) => {
  if (!choice.contains(e.target as Node) && e.target !== $("download")) openChoice(false);
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || choice.hidden) return;
  openChoice(false);
  $("download").focus();
});

const download = (onlyFound: boolean) => void run($<HTMLButtonElement>("download"), async () => {
  const key = current, about = video;
  openChoice(false);
  if (!key || !about) return;
  const isFound = transcript.isFound(), words = transcript.wanted();
  const everything = await api.getTranscript(key, 0);
  const wanted = onlyFound ? { ...everything, lines: everything.lines.filter(isFound), muted: [] } : everything;
  const file = new Blob([toSrt(wanted)], { type: "application/x-subrip" });
  const link = element("a");
  link.href = URL.createObjectURL(file);
  link.download = fileName(about, onlyFound ? words : "");
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
});

async function followPlayer() {
  if (tab === "transcript" && document.visibilityState === "visible" && current && tabId !== undefined
      && !transcript.isEmpty()) {
    const key = current;
    const seconds = await getTime(tabId, key).catch(() => null); // the page may be loading
    if (seconds !== null && isCurrent(key)) {
      if (clicked !== null && seconds >= clicked && seconds < clicked + 5) clicked = null;
      // During the lead the clicked line stays marked, not the one before it.
      transcript.setTime(clicked !== null && seconds < clicked && seconds >= clicked - LEAD - 0.5 ? clicked : seconds);
    }
  }
  setTimeout(() => void followPlayer(), 300);
}

// ---------- the graphics card ----------

let watching = new Set<string>();

async function showStatus() {
  try {
    status = await api.peekStatus();
  } catch (e) {
    $("gpu-text").textContent = message(e);
    return; // asked again soon
  }
  const busy = status?.gpu_in_use === true;
  $("gpu").className = busy ? "busy" : "";
  $("gpu-text").textContent = $("gpu-text").title = describe(status);
  $<HTMLButtonElement>("stop-program").disabled = status === null;
  $("stop-program").textContent = status === null ? "It is closed" : "Close it now";
  // Keep the icon up to date, also for a video that continued by itself.
  const active = status?.active ?? [];
  for (const key of active) if (!watching.has(name(key))) void tellBackground({ type: "watch", key });
  watching = new Set(active.map(name));
  if (tab === "home" && status && part !== "channels" && (active.length || status.queued)) void updateLibrary();
  if (tab === "home" && part === "channels") void updateChannels();
  if (video?.state === "not_indexed") $("action").textContent = transcribeLabel();
}

function describe(status: Status | null): string {
  if (!status) return "Graphics card: not used, program is closed";
  if (status.gpu_in_use) {
    const { gpu_gb: used, gpu_total_gb: total } = status;
    const amount = !used ? "in use" : total ? `${used.toFixed(1)} of ${total.toFixed(0)} GB (${Math.round(100 * used / total)}%)` : `${used.toFixed(1)} GB in use`;
    const other = status.active.length > 0 && !status.active.some((key) => isCurrent(key));
    return `Graphics card: ${amount}, ${status.used_for === "ai" ? "AI search" : other && !status.automatic ? "transcribing another video" : "transcribing"}`;
  }
  if (status.active.length) return "Graphics card: not used yet, downloading";
  return "Graphics card: not used by VOD Search";
}

async function followStatus() {
  if (document.visibilityState === "visible") await showStatus();
  setTimeout(() => void followStatus(), 1500);
}

$("stop-program").onclick = () => void run($<HTMLButtonElement>("stop-program"), async () => {
  clearTimeout(poll);
  programStopped = true;
  await api.stopCompanion();
  await chrome.storage.session.set({ closed: true }); // so automatic transcribing does not start it again
  showProblem("The background program is closed.", "Start it again");
});
$("test-notification").onclick = () => void tellBackground({ type: "test" });

// ---------- start ----------

chrome.tabs.onActivated.addListener(() => void followBrowser());
chrome.tabs.onUpdated.addListener((id, change) => {
  if (id === tabId && (change.url || change.status)) void followBrowser();
});
// Seen: the check mark on the icon can go.
void tellBackground({ type: "opened" });
document.addEventListener("pointerdown", () => void tellBackground({ type: "opened" }));
void followBrowser();
void followPlayer();
void followStatus();
