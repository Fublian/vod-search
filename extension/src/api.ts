/** Talks to the companion, and starts it when it is not running. */

export const HOST = "com.vodsearch.launcher";

export interface VideoKey { site: string; id: string }

export interface Coverage {
  transcribed_seconds: number; duration_seconds: number; muted_seconds: number; percent: number;
}

export type State =
  "not_indexed" | "queued" | "downloading" | "transcribing" | "ready" | "failed" | "cancelled";

export interface Video extends VideoKey {
  state: State; title?: string | null; channel?: string | null; error?: string | null;
  progress?: number; stopping?: boolean; coverage?: Coverage;
}

export interface Quote { segment_id: number; start: number; text: string }

export interface Result {
  start: number; end: number; seek_to: number; confidence: "strong" | "possible";
  match: "word" | "close_spelling" | "related"; quotes: Quote[];
}

export interface SearchResponse {
  outcome: "found" | "possible" | "not_found"; coverage: Coverage; results: Result[]; related: Result[];
}

export type SettingValue = string | number | boolean;

export interface Setting {
  name: string; label: string; help: string; value: SettingValue; default: SettingValue;
  choices: (string | number)[] | null; low: number | null; high: number | null;
}

interface Connection { port: number; token: string }

let connection: Promise<Connection> | null = null;

async function launch(): Promise<Connection> {
  let reply;
  try {
    reply = await chrome.runtime.sendNativeMessage(HOST, { cmd: "start" });
  } catch (e) {
    throw new Error(`Chrome could not start the companion. Run launcher\\install.ps1 once. (${(e as Error).message})`);
  }
  if (!reply?.ok) throw new Error(reply?.error ?? "The companion did not answer");
  return { port: reply.port, token: reply.token };
}

export function connect(): Promise<Connection> {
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
    throw new Error(typeof data?.detail === "string" ? data.detail : `The companion answered ${response.status}`);
  }
  return data as T;
}

const path = ({ site, id }: VideoKey) => `/v1/videos/${encodeURIComponent(site)}/${encodeURIComponent(id)}`;

export const getVideo = (key: VideoKey) => call<Video>("GET", path(key));
export const transcribe = (key: VideoKey) => call<Video>("POST", "/v1/videos", { site: key.site, id: key.id });
export const cancelOrRemove = (key: VideoKey) => call<Video>("DELETE", path(key));
export const search = (key: VideoKey, query: string) =>
  call<SearchResponse>("POST", "/v1/search", { site: key.site, id: key.id, query, mode: "text" });
export const getSettings = () => call<Setting[]>("GET", "/v1/settings");
export const changeSetting = (name: string, value: SettingValue) =>
  call<Setting[]>("PUT", "/v1/settings", { name, value });
export const resetSettings = () => call<Setting[]>("DELETE", "/v1/settings");

export const isWorking = (state: State) => state === "queued" || state === "downloading" || state === "transcribing";
