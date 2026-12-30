/** Talks to the companion, and starts it when it is not running. */

export const HOST = "com.vodsearch.launcher";

export interface VideoKey { site: string; id: string }

export interface Coverage {
  transcribed_seconds: number; duration_seconds: number; muted_seconds: number; percent: number;
}

export type State =
  "not_indexed" | "waiting" | "queued" | "downloading" | "transcribing" | "ready" | "live" | "failed" | "cancelled";

export interface Video extends VideoKey {
  state: State; title?: string | null; channel?: string | null; error?: string | null;
  source?: string | null; // "whisper:turbo", "youtube:auto" or "youtube:captions"
  published?: number | null; // Unix time
  progress?: number; left?: number | null; // seconds until this state is done, once that is known
  ahead?: number; // videos that are done before this one
  auto?: boolean; // it was added because its channel is selected
  live?: boolean; keep_up?: boolean; next_update?: number | null; // seconds
  coverage?: Coverage; until?: number; // seconds transcribed so far
  said_at?: number | null; // live: the clock time (Unix) of that moment
  chat?: { state: "none" | "waiting" | "downloading" | "ready" | "failed"; progress: number };
}

export interface Quote { segment_id: number; start: number; text: string }

export interface Result {
  start: number; end: number; seek_to: number; confidence: "strong" | "possible";
  match: "word" | "close_spelling" | "related" | "ai" | "chat"; viewers?: number; summary: string | null; quotes: Quote[];
}

export interface SearchResponse {
  outcome: "found" | "possible" | "chat_only" | "not_found"; coverage: Coverage;
  results: Result[]; related: Result[]; chat_only: Result[];
  // Only for an AI search. ai is false when it failed and these are word matches instead.
  ai?: boolean; notice?: string; whole?: boolean; left_out?: Result[]; words?: number;
}

export interface AISearch {
  id: string; state: "working" | "done" | "failed" | "stopped" | "none"; step: string; result: SearchResponse | null;
}

export interface AIProvider {
  id: string; label: string; key_page: string; has_key: boolean; model: string; url: string; ready: boolean; private: boolean;
}

export interface AI {
  active: string; providers: AIProvider[];
  local: { state: "missing" | "downloading" | "ready"; progress: number; error: string | null; model: string; size_gb: number };
}

export interface AIChange { key?: string; model?: string; url?: string; activate?: boolean }

export type SettingValue = string | number | boolean;

export interface Setting {
  name: string; group: string; label: string; help: string; value: SettingValue; default: SettingValue;
  choices: (string | number)[] | null; low: number | null; high: number | null;
}

export interface Line { start: number; end: number; text: string }

export interface Transcript { lines: Line[]; muted: [number, number][]; last: number; transcribed_until: number }

export interface Status { gpu_in_use: boolean; used_for: "ai" | "transcribing" | null; gpu_gb: number | null; gpu_total_gb: number | null;
  active: VideoKey[]; automatic: number; queued: number; at_once: number }

interface Connection { port: number; token: string }

let connection: Promise<Connection> | null = null;

export async function launch(): Promise<Connection> {
  let reply;
  try {
    reply = await chrome.runtime.sendNativeMessage(HOST, { cmd: "start" });
  } catch (e) {
    throw new Error(`Chrome could not start the companion. Run launcher\\install.ps1 once. (${(e as Error).message})`);
  }
  if (!reply?.ok) throw new Error(reply?.error ?? "The companion did not answer");
  const made = { port: reply.port, token: reply.token };
  await chrome.storage.session.set({ connection: made, closed: false, begun: true }); // for the background script
  return made;
}

function connect(): Promise<Connection> {
  connection ??= launch().catch((e) => {
    connection = null;
    throw e;
  });
  return connection;
}

async function call<T>(method: string, path: string, body?: unknown, retry = true): Promise<T> {
  const { port, token } = await connect();
  let response: Response;
  try {
    response = await fetch(`http://127.0.0.1:${port}${path}`, {
      method,
      headers: { Authorization: `Bearer ${token}`, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : null,
    });
  } catch (e) {
    // It stops by itself when idle. Start it again, once.
    connection = null;
    if (retry) return call(method, path, body, false);
    throw new Error("The companion is not answering", { cause: e });
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(typeof data?.detail === "string" ? data.detail : response.status === 422 ? "The background program did not accept this request. Please report it." : `The background program answered ${response.status}`);
  }
  return data as T;
}

/** What the search in all videos found in one of them. */
export interface Found extends VideoKey {
  title: string | null; channel: string | null; published: number | null; percent: number; exact: boolean; count: number; results: Result[];
}
export interface Searched { searched: number; unfinished: number; undated: number; waiting: number }
export interface FoundAll extends Searched { videos: Found[] }
/** An AI search in many videos. It says what it found so far. */
export interface ManyState {
  id: string; state: AISearch["state"]; step: string; result: { videos: Found[]; notice: string } | null;
  done?: number; total?: number; left?: number | null; // videos, and seconds
  fraction?: number; // of everything
  reading?: { title: string | null; channel: string | null } | null;
}
/** unread: videos the AI did not read for this subject yet, tokens: about what that takes. */
export interface ManyAbout extends Searched, ManyState { unread: number; tokens: number; ai: { label: string; ready: boolean; private: boolean } }
export interface Where { channels: { site: string; channel: string }[]; since: number | null; until: number | null }

export interface Channel { site: string; login: string; name: string; auto: boolean; error: string | null; checked_at: number | null; waiting: number }
/** A video of a selected channel. Without a state it still waits. */
export interface Doing extends VideoKey { title: string | null; channel: string | null; state?: State; percent: number; left?: number | null;
  asked: boolean } // by the user, so it goes before the others
export interface Channels { when_away: boolean; keep_on: boolean; away_minutes: number; days: number; waiting: number; channels: Channel[]; added?: number;
  videos: Doing[]; left: number; // seconds of video still to do
  current: Doing | null;
  syncing: boolean; looking: boolean; full_screen: boolean; busy: boolean } // busy: with a video the user asked for

/** One line in the list of videos. */
export interface Item extends VideoKey { title: string | null; channel: string | null; state: State; live: boolean; duration: number | null; percent: number;
  published: number | null; ended: number | null } // Unix times

/** Asks without ever starting the companion. null means it is not running. */
async function peek<T>(path: string, method = "GET", body?: unknown): Promise<T | null> {
  const { connection: made } = await chrome.storage.session.get("connection") as { connection?: Connection };
  if (!made) return null;
  try {
    const response = await fetch(`http://127.0.0.1:${made.port}${path}`, {
      method,
      headers: { Authorization: `Bearer ${made.token}`, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : null,
    });
    return response.ok ? await response.json() as T : null;
  } catch {
    return null;
  }
}

const path = ({ site, id }: VideoKey) => `/v1/videos/${encodeURIComponent(site)}/${encodeURIComponent(id)}`;

/** channel: for example "twitch/name" */
export const getChannel = (channel: string) => call<{ live: boolean; id: string | null }>("GET", `/v1/channels/${channel}`);
export const searchAll = (query: string, where: Where) => call<FoundAll>("POST", "/v1/search/all", { query, ...where });
/** Without start it only says what is known, and what the rest would take. */
export const askAll = (query: string, where: Where, start: boolean) => call<ManyAbout>("POST", "/v1/ai/search/all", { query, ...where, start });
/** What a search in these videos takes, before there is a question. Never starts the companion. */
export const peekCost = (where: Where) => peek<ManyAbout>("/v1/ai/search/all", "POST", { ...where, start: false });
export const getAllSearch = (id: string) => call<ManyState>("GET", `/v1/ai/search/${id}`);
export const peekChannels = () => peek<Channels>("/v1/channels");
export const addChannel = (site: string, login: string) => call<Channels>("POST", "/v1/channels", { site, login });
export const importChannels = (channels: { site: string; login: string; name: string }[]) =>
  call<Channels>("POST", "/v1/channels/import", { channels });
/** on: transcribe its new videos automatically. */
export const selectChannel = ({ site, login }: Channel, on: boolean) => call<Channels>("PUT", "/v1/channels", { site, login, on });
/** Do everything that waits now, instead of when the user is away. */
export const sync = (on: boolean) => call<Channels>("PUT", "/v1/sync", { on });
export const forgetChannel = ({ site, login }: Channel) =>
  call<Channels>("DELETE", `/v1/channels/${encodeURIComponent(site)}/${encodeURIComponent(login)}`);
export const getLibrary = () => call<Item[]>("GET", "/v1/videos");
export const peekLibrary = () => peek<Item[]>("/v1/videos");
export const getVideo = (key: VideoKey) => call<Video>("GET", path(key));
/** again: throw the transcript away and use speech recognition instead of captions. */
export const transcribe = (key: VideoKey, again = false) =>
  call<Video>("POST", "/v1/videos", { site: key.site, id: key.id, again });
/** Brings a live stream up to date by itself, until it ends or is no longer open in a tab. */
export const keepUp = (key: VideoKey, on: boolean) => call<Video>("PUT", "/v1/live", { site: key.site, id: key.id, on });
/** For the background script, which never starts the companion. */
export const stopKeepingUp = ({ site, id }: VideoKey) => peek<Video>("/v1/live", "PUT", { site, id, on: false });
export const stillOpen = ({ site, id }: VideoKey) => peek<{ keep_up: boolean }>("/v1/live/seen", "POST", { site, id });
export const cancelOrRemove = (key: VideoKey) => call<Video>("DELETE", path(key));
export const search = (key: VideoKey, query: string) =>
  call<SearchResponse>("POST", "/v1/search", { site: key.site, id: key.id, query });
export const getTranscript = (key: VideoKey, after: number) =>
  call<Transcript>("GET", `${path(key)}/transcript?after=${after}`);
export const startAISearch = (key: VideoKey, query: string, whole: boolean, cachedOnly: boolean) =>
  call<AISearch>("POST", "/v1/ai/search", { site: key.site, id: key.id, query, whole, cached_only: cachedOnly });
export const getAISearch = (id: string) => call<AISearch>("GET", `/v1/ai/search/${id}`);
export const stopAISearch = (id: string) => call<unknown>("DELETE", `/v1/ai/search/${id}`);
export const getAI = () => call<AI>("GET", "/v1/ai");
export const changeAI = (id: string, change: AIChange) => call<AI>("PUT", `/v1/ai/${id}`, change);
export const forgetAI = (id: string) => call<AI>("DELETE", `/v1/ai/${id}`);
export const installLocalAI = () => call<AI>("POST", "/v1/ai/local");
export const removeLocalAI = () => call<AI>("DELETE", "/v1/ai/local");
export const getModels = (id: string) => call<string[]>("GET", `/v1/ai/${id}/models`);
export const testAI = (id: string) => call<unknown>("POST", `/v1/ai/${id}/test`);
export async function peekStatus(): Promise<Status | null> {
  const status = await peek<Status>("/v1/status");
  // Just after an update, the old companion may still answer until the launcher has replaced it.
  if (status && !Array.isArray(status.active)) throw new Error("The background program is being updated");
  return status;
}
export const peekVideo = (key: VideoKey) => peek<Video>(path(key));
export const stopCompanion = () => call<unknown>("POST", "/v1/stop");
export const getSettings = () => call<Setting[]>("GET", "/v1/settings");
export const changeSetting = (name: string, value: SettingValue) =>
  call<Setting[]>("PUT", "/v1/settings", { name, value });
export const resetSettings = () => call<Setting[]>("DELETE", "/v1/settings");

export const isWorking = (state: State) => state === "queued" || state === "downloading" || state === "transcribing";
