import * as api from "./api.js";
import type { Result, SearchResponse, Setting, SettingValue, Video, VideoKey } from "./api.js";
import { parseUrl, seek } from "./twitch.js";

function $<T extends HTMLElement = HTMLElement>(id: string): T {
  return document.getElementById(id) as T;
}

/** What people say ends up here, so text is only ever set as text, never as HTML. */
function element<K extends keyof HTMLElementTagNameMap>(tag: K, className = "", text = "") {
  const e = document.createElement(tag);
  e.className = className;
  e.textContent = text;
  return e;
}

function clock(seconds: number): string {
  const s = Math.floor(seconds);
  const two = (n: number) => String(n).padStart(2, "0");
  return `${Math.floor(s / 3600)}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}`;
}

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

let tabId: number | undefined;
let current: VideoKey | null = null;
let video: Video | null = null;
let poll: ReturnType<typeof setTimeout> | undefined;
let searches = 0; // so a slow old search cannot replace a newer one

const isCurrent = (key: VideoKey) => current?.site === key.site && current.id === key.id;
const tellBackground = (body: object) => chrome.runtime.sendMessage(body).catch(() => {});

// ---------- the video in the active tab ----------

async function followTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const key = parseUrl(tab?.url);
  tabId = tab?.id;
  if (key ? isCurrent(key) : current === null && video === null && $("info").textContent) return;
  current = key;
  video = null;
  clearResults();
  $<HTMLInputElement>("query").value = "";
  clearTimeout(poll);
  if (key) {
    $("title").textContent = "VOD Search";
    $("info").textContent = "Starting...";
    showControls(null);
    await refresh();
  } else {
    $("title").textContent = "VOD Search";
    $("info").textContent = "Open a Twitch VOD to search in it.";
    $("error").textContent = "";
    showControls(null);
  }
}

async function refresh() {
  const key = current;
  if (!key) return;
  clearTimeout(poll);
  try {
    const next = await api.getVideo(key);
    if (isCurrent(key)) show(next);
  } catch (e) {
    if (isCurrent(key)) showProblem(e);
  }
}

function showProblem(e: unknown) {
  $("info").textContent = "";
  $("error").textContent = message(e);
  showControls(null);
  const action = $<HTMLButtonElement>("action");
  action.textContent = "Try again";
  action.hidden = false;
  action.onclick = () => void run(action, refresh);
}

function show(next: Video) {
  const before = video?.state;
  video = next;
  const working = api.isWorking(next.state);
  if (before && api.isWorking(before) && !working) void tellBackground({ type: "check" });

  $("title").textContent = next.title ?? "VOD Search";
  const c = next.coverage;
  const about = [next.channel, c?.duration_seconds ? clock(c.duration_seconds) : ""].filter(Boolean).join(", ");
  const percent = c?.percent ?? 0;
  const states: Record<api.State, string> = {
    not_indexed: "This VOD has not been transcribed yet. It takes about 4 minutes for a 5-hour stream.",
    queued: "Waiting for another video to finish",
    downloading: `Downloading audio, ${Math.round((next.progress ?? 0) * 100)}%`,
    transcribing: percent ? `Transcribing, ${percent}%. You can already search that part.` : "Transcribing, 0%",
    ready: "Transcribed",
    failed: "Transcription failed",
    cancelled: percent ? `Stopped at ${percent}%` : "Stopped",
  };
  $("info").textContent = [about, next.stopping ? "Stopping after the current part..." : states[next.state]].filter(Boolean).join(" - ");
  $("error").textContent = next.state === "failed" ? next.error ?? "" : "";
  showControls(next);
  clearTimeout(poll);
  if (working) poll = setTimeout(() => void refresh(), 1000);
}

function showControls(v: Video | null) {
  const working = v !== null && api.isWorking(v.state);
  const searchable = (v?.coverage?.transcribed_seconds ?? 0) > 0;
  $("search").hidden = !searchable;
  $("remove").hidden = v === null || v.state === "not_indexed" || working;

  const progress = $<HTMLProgressElement>("progress");
  progress.hidden = !working;
  if (v?.state === "downloading") progress.value = (v.progress ?? 0) * 100;
  else if (v?.state === "transcribing") progress.value = v.coverage?.percent ?? 0;
  else progress.removeAttribute("value");

  const action = $<HTMLButtonElement>("action");
  action.hidden = v === null || v.state === "ready" || v.stopping === true;
  action.className = working ? "" : "primary";
  if (!v) return;
  action.textContent = working ? "Cancel"
    : v.state === "not_indexed" ? "Transcribe" : v.state === "cancelled" ? "Continue" : "Try again";
  action.onclick = () => void run(action, working ? cancel : transcribe);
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
  }
}

async function transcribe() {
  const key = current;
  if (!key) return;
  const next = await api.transcribe(key);
  void tellBackground({ type: "watch", key });
  if (isCurrent(key)) show(next);
}

async function cancel() {
  const key = current;
  if (!key) return;
  const now = await api.getVideo(key); // if it finished a moment ago, "cancel" would delete it
  const next = api.isWorking(now.state) ? await api.cancelOrRemove(key) : now;
  if (isCurrent(key)) show(next);
  void tellBackground({ type: "check" });
}

$("remove").onclick = () => {
  if (!confirm("Delete this transcript? You can transcribe the VOD again while Twitch still has it.")) return;
  void run($<HTMLButtonElement>("remove"), async () => {
    const key = current;
    if (!key) return;
    const next = await api.cancelOrRemove(key);
    if (isCurrent(key)) {
      clearResults();
      show(next);
    }
  });
};

// ---------- search ----------

function clearResults() {
  searches++;
  $("outcome").textContent = "";
  $("coverage").textContent = "";
  $("results").replaceChildren();
  $("related-list").replaceChildren();
  $("related").hidden = true;
}

$("search").onsubmit = async (event) => {
  event.preventDefault();
  const key = current;
  const query = $<HTMLInputElement>("query").value.trim();
  if (!key || !query) return;
  clearResults();
  const mine = searches;
  $("error").textContent = "";
  $("outcome").textContent = "Searching...";
  try {
    const found = await api.search(key, query);
    if (mine === searches) showResults(key, found);
  } catch (e) {
    if (mine !== searches) return;
    $("outcome").textContent = "";
    $("error").textContent = message(e);
  }
};

function showResults(key: VideoKey, found: SearchResponse) {
  const { percent, muted_seconds } = found.coverage;
  const places = `${found.results.length} place${found.results.length === 1 ? "" : "s"}`;
  $("outcome").textContent = {
    found: `Yes: ${places}`,
    possible: `Possibly: ${places}, weak matches only`,
    not_found: `No match in the ${percent}% that has been transcribed`,
  }[found.outcome];
  $("results").replaceChildren(...found.results.map((r) => card(key, r)));
  $("related-list").replaceChildren(...found.related.map((r) => card(key, r)));
  $("related").hidden = found.related.length === 0;
  const muted = muted_seconds >= 1
    ? ` ${muted_seconds < 60 ? "Less than 1" : Math.round(muted_seconds / 60)} min was muted by Twitch.` : "";
  $("coverage").textContent = `Searched ${percent}% of the audio.${muted}`;
}

function card(key: VideoKey, r: Result): HTMLElement {
  const early = r.start - r.seek_to;
  const box = element("div", "result");
  const jump = element("button", "jump");
  const tag = { word: "", close_spelling: "close spelling", related: "" }[r.match];
  jump.append(element("span", "", `${clock(r.start)} - ${clock(r.end)}`), element("span", "tag", tag));
  jump.title = "Jump there";
  jump.onclick = () => void goTo(key, r.seek_to);
  box.append(jump);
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
    await seek(tabId, key, seconds);
  } catch (e) {
    $("error").textContent = `Could not jump: ${message(e)}`;
  }
}

// ---------- settings ----------

$("settings-button").onclick = async () => {
  const open = $("settings").hidden;
  $("settings").hidden = !open;
  $("settings-button").setAttribute("aria-expanded", String(open));
  if (open) await updateSettings(api.getSettings);
};
$("settings-reset").onclick = () => void updateSettings(api.resetSettings);

async function updateSettings(request: () => Promise<Setting[]>) {
  try {
    showSettings(await request());
    $("settings-error").textContent = "";
  } catch (e) {
    $("settings-error").textContent = message(e);
  }
}

function showSettings(settings: Setting[]) {
  $("settings-list").replaceChildren(...settings.map((s) => {
    const row = element("label", "setting");
    const change = (value: SettingValue) => void updateSettings(() => api.changeSetting(s.name, value));
    let input: HTMLInputElement | HTMLSelectElement;
    if (s.choices) {
      const select = element("select");
      select.append(...s.choices.map((c) => new Option(String(c), String(c), false, c === s.value)));
      select.onchange = () => change(select.value);
      input = select;
    } else {
      const field = element("input");
      if (typeof s.value === "boolean") {
        field.type = "checkbox";
        field.checked = s.value;
        field.onchange = () => change(field.checked);
      } else {
        field.type = "number";
        field.min = String(s.low);
        field.max = String(s.high);
        field.value = String(s.value);
        field.onchange = () => change(field.value);
      }
      input = field;
    }
    const recommended = typeof s.default === "boolean" ? (s.default ? "on" : "off") : s.default;
    row.append(element("span", "", s.label), input, element("small", "", `${s.help}. Recommended: ${recommended}.`));
    return row;
  }));
}

// ---------- start ----------

chrome.tabs.onActivated.addListener(() => void followTab());
chrome.tabs.onUpdated.addListener((id, change) => {
  if (id === tabId && (change.url || change.status)) void followTab();
});
void followTab();
