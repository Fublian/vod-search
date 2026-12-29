import * as api from "./api.js";
import type { AI, Result, SearchResponse, Status, Video, VideoKey } from "./api.js";
import { inUse, onChange, updateAI } from "./ai.js";
import { $, clock, element, message } from "./dom.js";
import { updateSettings } from "./settings.js";
import { fileName, toSrt } from "./srt.js";
import * as transcript from "./transcript.js";
import { getTime, link, parseChannel, parseUrl, seek } from "./sites.js";

let tabId: number | undefined;
let current: VideoKey | null | undefined; // undefined until the first look at the tab
let video: Video | null = null;
let channel: string | null = null; // set on the live page of a channel, where the player cannot go back
let poll: ReturnType<typeof setTimeout> | undefined;
let searches = 0; // so a slow old search cannot replace a newer one
let programStopped = false; // by the user, so do not start it again behind their back

const isCurrent = (key: VideoKey) => current?.site === key.site && current.id === key.id;
const tellBackground = (body: object) => chrome.runtime.sendMessage(body).catch(() => {});
const hasText = (v: Video | null) => (v?.coverage?.transcribed_seconds ?? 0) > 0;

// ---------- tabs ----------

const TABS = ["search", "transcript", "settings"] as const;
type Tab = (typeof TABS)[number];
let tab: Tab = "search";

function openTab(name: Tab) {
  tab = name;
  for (const t of TABS) {
    $(`${t}-view`).hidden = t !== name;
    $(`tab-${t}`).setAttribute("aria-selected", String(t === name));
    $(`tab-${t}`).tabIndex = t === name ? 0 : -1;
  }
  if (name === "settings" && !programStopped) {
    void updateSettings();
    void updateAI();
  }
  if (name === "transcript") {
    transcript.scrollToCurrent();
    void loadTranscript();
  }
}

for (const t of TABS) $(`tab-${t}`).onclick = () => openTab(t);
$("tabs").onkeydown = (e) => {
  const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
  if (!step) return;
  openTab(TABS[(TABS.indexOf(tab) + step + TABS.length) % TABS.length]!);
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
  if (login ? sameChannel && current !== undefined : current !== undefined && (key ? isCurrent(key) : current === null && sameChannel)) return;
  startWith(key, login ? "Looking for the VOD of this stream..." : "Open a Twitch VOD or YouTube video to search in it.");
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
      startWith({ site: "twitch", id: found.id }, "");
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
  clearTimeout(poll);
  clearResults();
  transcript.clear();
  $<HTMLInputElement>("query").value = "";
  $("title").textContent = "VOD Search";
  $("error").textContent = "";
  $("info").textContent = key ? "Starting..." : none;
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

function show(next: Video) {
  const before = video;
  video = next;
  const working = api.isWorking(next.state);
  if (before && api.isWorking(before.state) && !working) void tellBackground({ type: "check" });

  $("title").textContent = next.title ?? "VOD Search";
  const c = next.coverage;
  const about = [next.channel, c?.duration_seconds ? clock(c.duration_seconds) : ""].filter(Boolean).join(", ");
  const percent = c?.percent ?? 0;
  const states: Record<api.State, string> = {
    not_indexed: next.site === "youtube"
      ? "Not transcribed yet. This takes seconds if the video has captions, otherwise about a minute per hour."
      : "This VOD has not been transcribed yet. It takes about 4 minutes for a 5-hour stream.",
    queued: "Waiting for another video to finish",
    downloading: `Downloading audio, ${Math.round((next.progress ?? 0) * 100)}%`,
    transcribing: next.source?.startsWith("youtube") ? `Reading captions, ${percent}%` : `Transcribing, ${percent}%`,
    ready: { "youtube:auto": "Automatic captions", "youtube:captions": "Captions" }[next.source ?? ""] ?? "Transcribed",
    live: `Live. Transcribed up to ${clock(next.until ?? 0)}`,
    failed: "Transcription failed",
    cancelled: percent ? `Stopped at ${percent}%` : "Stopped",
  };
  $("info").textContent = [about, states[next.state]].filter(Boolean).join(" - ");
  $("error").textContent = next.state === "failed" ? next.error ?? "" : "";
  showControls(next);
  clearTimeout(poll);
  const chatBusy = next.chat?.state === "downloading" || next.chat?.state === "waiting";
  if (working || chatBusy) poll = setTimeout(() => void refresh(), working ? 1000 : 3000);
  $("chat-note").textContent = !hasText(next) ? "" : next.chat?.state === "failed" ? "The chat could not be downloaded, so it is not used as a hint."
    : chatBusy ? `Downloading the chat as an extra hint, ${Math.round(next.chat!.progress * 100)}%.` : "";
  const chatArrived = before?.chat && before.chat.state !== "ready" && next.chat?.state === "ready";

  const grew = (c?.transcribed_seconds ?? 0) > (before?.coverage?.transcribed_seconds ?? 0);
  if (grew) void loadTranscript();
  if (hasText(next) && !hasText(before)) void restoreSearch(next);
  else if (grew && !working || chatArrived) void searchAgain(); // now with everything
}

function showControls(v: Video | null) {
  const working = v !== null && api.isWorking(v.state);
  $("search").hidden = !hasText(v);
  showMode();
  $("search-empty").hidden = hasText(v);
  $("transcript-empty").hidden = hasText(v);
  $<HTMLButtonElement>("remove").disabled = v === null || v.state === "not_indexed" || working;
  $("captions").hidden = v?.state !== "ready" || !v.source?.startsWith("youtube");
  const c = v?.coverage;
  $("transcript-end").textContent = !hasText(v) ? "" : v?.state === "ready" ? "End of the transcript"
    : v?.state === "live" ? "The stream goes on. Press Get the newest part to add what was said since."
    : `The rest has not been transcribed yet (${c?.percent ?? 0}% done).`;

  const progress = $<HTMLProgressElement>("progress");
  progress.hidden = !working;
  if (v?.state === "downloading") progress.value = (v.progress ?? 0) * 100;
  else if (v?.state === "transcribing") progress.value = c?.percent ?? 0;
  else progress.removeAttribute("value");

  const action = $<HTMLButtonElement>("action");
  action.hidden = v === null || v.state === "ready";
  if (!v) return;
  action.className = working ? "" : "primary";
  action.textContent = working ? "Stop"
    : v.state === "not_indexed" ? "Transcribe" : v.state === "cancelled" ? "Continue" : v.state === "live" ? "Get the newest part" : "Try again";
  action.onclick = () => void run(action, working ? stop : transcribe);
}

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
  const places = `${found.results.length} place${found.results.length === 1 ? "" : "s"}`;
  $("outcome").textContent = {
    found: `Yes: ${places}`,
    possible: found.ai ? `Possibly: ${places}, the AI is not sure` : `Possibly: ${places}, weak matches only`,
    chat_only: "Not found in what was said, but viewers wrote about it",
    not_found: found.ai && !found.whole ? `The AI found nothing in the most likely parts`
      : `No match in the ${percent}% that has been transcribed`,
  }[found.outcome];
  $("results").replaceChildren(...found.results.map((r) => card(key, r)));
  $("related-list").replaceChildren(...found.related.map((r) => card(key, r)));
  $("related").hidden = found.related.length === 0;
  const muted = muted_seconds >= 1
    ? ` ${muted_seconds < 60 ? "Less than 1" : Math.round(muted_seconds / 60)} min was muted by Twitch.` : "";
  $("coverage").textContent = (found.ai && !found.whole ? `The AI read the most likely parts, chosen from ${percent}% of the audio.`
    : `Searched ${percent}% of the audio.`) + muted;
  $("notice").textContent = found.notice ?? "";
  $("chat-only").hidden = found.chat_only.length === 0;
  $<HTMLDetailsElement>("chat-only").open = found.outcome === "chat_only";
  $("chat-only").querySelector("summary")!.textContent = `Only in chat (${found.chat_only.length})`;
  $("chat-only-list").replaceChildren(...found.chat_only.map((r) => card(key, r)));
  if (video?.chat?.state === "none") void refresh(); // this search may have started its download
  const leftOut = found.left_out ?? [];
  $("left-out").hidden = leftOut.length === 0;
  $("left-out").querySelector("summary")!.textContent = `Also said here (${leftOut.length})`;
  $("left-out-list").replaceChildren(...leftOut.map((r) => card(key, r)));
  $("whole").hidden = !found.ai || found.whole === true;
  const tokens = Math.max(1, Math.round((found.words ?? 0) * 1.5 / 1000));
  $("whole-note").textContent = "Slower, but reads everything. " + (ai && inUse(ai).private
    ? "Uses the graphics card until it is done." : `Sends the whole transcript, about ${tokens},000 tokens.`);
  $("whole-button").onclick = () => {
    clearResults();
    void runSearch(key, query, true);
  };
}

function card(key: VideoKey, r: Result): HTMLElement {
  const early = r.start - r.seek_to;
  const box = element("div", "result");
  const jump = element("button", "jump");
  const tag = { ai: r.confidence === "possible" ? "less sure" : "", word: "", close_spelling: "close spelling", related: "", chat: `${r.viewers} viewers` }[r.match];
  jump.append(element("span", "", `${clock(r.start)} - ${clock(r.end)}`), element("span", "tag", tag));
  jump.title = "Jump there";
  jump.onclick = () => void goTo(key, r.seek_to);
  box.append(jump);
  if (r.summary) box.append(element("p", "summary", r.summary));
  for (const q of r.quotes) {
    const quote = element("button", "quote");
    quote.append(element("time", "", clock(q.start)), q.text);
    quote.title = "Jump there";
    quote.onclick = () => void goTo(key, Math.max(0, q.start - early));
    box.append(quote);
  }
  return box;
}

async function goTo(key: VideoKey, seconds: number) {
  if (tabId === undefined || !isCurrent(key)) return;
  $("error").textContent = "";
  try {
    if (channel) await chrome.tabs.update(tabId, { url: link(key, seconds) }); // from the live page to its VOD
    else await seek(tabId, key, seconds);
  } catch (e) {
    const text = `Could not jump: ${message(e)}`;
    $("error").textContent = text;
    setTimeout(() => {
      if ($("error").textContent === text) $("error").textContent = "";
    }, 8000);
  }
}

// ---------- transcript ----------

transcript.onLineClick((seconds) => {
  if (!current) return;
  transcript.setTime(seconds);
  void goTo(current, seconds);
});

let loading = false;

async function loadTranscript() {
  const key = current;
  if (!key || tab !== "transcript" || !hasText(video) || loading || programStopped) return;
  if (video?.state === "ready" && transcriptDone === name(key) && !transcript.isEmpty()) return;
  loading = true;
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
  }
  if (!isCurrent(key)) void loadTranscript();
}
let transcriptDone = "";

$("download").onclick = () => void run($<HTMLButtonElement>("download"), async () => {
  const key = current, about = video;
  if (!key || !about) return;
  const file = new Blob([toSrt(await api.getTranscript(key, 0))], { type: "application/x-subrip" });
  const link = element("a");
  link.href = URL.createObjectURL(file);
  link.download = fileName(about);
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
});

async function followPlayer() {
  if (tab === "transcript" && !channel && document.visibilityState === "visible" && current && tabId !== undefined
      && !transcript.isEmpty()) {
    const key = current;
    const seconds = await getTime(tabId).catch(() => null); // the page may be loading
    if (seconds !== null && isCurrent(key)) transcript.setTime(seconds);
  }
  setTimeout(() => void followPlayer(), 300);
}

// ---------- the graphics card ----------

let watching = "";

async function showStatus() {
  const status = await api.peekStatus();
  const busy = status?.gpu_in_use === true;
  $("gpu").className = busy ? "busy" : "";
  $("gpu-text").textContent = describe(status);
  $<HTMLButtonElement>("stop-program").disabled = status === null;
  $("stop-program").textContent = status === null ? "It is closed" : "Close it now";
  // Keep the icon up to date, also for a video that continued by itself.
  const active = status?.active ? name(status.active) : "";
  if (active && active !== watching) void tellBackground({ type: "watch", key: status!.active });
  watching = active;
}

function describe(status: Status | null): string {
  if (!status) return "Graphics card: not used, program is closed";
  if (status.gpu_in_use) {
    return `Graphics card: ${status.gpu_gb ? `${status.gpu_gb.toFixed(1)} GB ` : ""}in use, ${status.used_for === "ai" ? "AI search" : "transcribing"}`;
  }
  if (status.active) return "Graphics card: not used yet, downloading";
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
  showProblem("The background program is closed.", "Start it again");
});
$("test-notification").onclick = () => void tellBackground({ type: "test" });

// ---------- start ----------

openTab("search");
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
