/** Reads which channels the user follows from the site's own page, in their own browser. Never touches passwords or login tokens. */

const PAGES: Record<string, string> = {
  twitch: "https://www.twitch.tv/directory/following/channels",
  youtube: "https://www.youtube.com/feed/channels",
  kick: "https://kick.com/following",
};
/** The page may have another address in the end, such as /following/channels. Anywhere else means: not logged in. */
const INSIDE: Record<string, string> = { twitch: "/directory/following", youtube: "/feed/channels", kick: "/following" };

export interface Follow { login: string; name: string }

/** Runs inside the page. Scrolls on until no more channels appear. */
async function read(site: string, inside: string): Promise<Follow[] | "login"> {
  const found = new Map<string, string>();
  const notChannels = ["directory", "videos", "settings", "subscriptions", "search", "downloads", "following", "browse", "categories", "category", "clips", "login", "signup", "wallet", "drops", "events", "leaderboards"];
  let began = Date.now(), looked = began;
  let last = Date.now();
  while (Date.now() - began < 90_000 && Date.now() - last < (found.size ? 3500 : 12_000)) {
    // A message on the page, for example of another extension, stops everything until it is closed. That time does not count.
    const stood = Date.now() - looked;
    if (stood > 3000) {
      began += stood;
      last += stood;
    }
    looked = Date.now();
    if (!location.pathname.startsWith(inside)) return "login"; // sent away, because this page is only for who is logged in
    let links = [...document.querySelectorAll<HTMLAnchorElement>(site === "youtube" ? "ytd-channel-renderer a[href]" : "main a[href]")];
    if (site === "youtube" && !links.length) links = [...document.querySelectorAll<HTMLAnchorElement>("#page-manager a[href^='/@']")];
    for (const a of links) {
      if (new URL(a.href).origin !== location.origin) continue;
      const path = decodeURIComponent(new URL(a.href).pathname).replace(/\/$/, "");
      const login = path.match(site === "youtube" ? /^\/(?:channel\/)?(@[^/]+|UC[\w-]{22})$/ : /^\/([A-Za-z0-9_-]{1,40})$/)?.[1];
      if (!login || notChannels.includes(login.toLowerCase())) continue;
      // Not #channel-title around it: that holds the name twice, with a lot of space.
      const own = a.closest("ytd-channel-renderer")?.querySelector("ytd-channel-name #text")?.textContent?.trim().replace(/\s+/g, " ").slice(0, 100);
      const text = a.textContent?.trim() ?? "";
      // Behind the name there may be more, such as the number of followers.
      const name = own || (text.toLowerCase().startsWith(login.toLowerCase()) ? text.slice(0, login.length) : "");
      if (!found.has(login)) last = Date.now();
      if (name || !found.has(login)) found.set(login, name || found.get(login) || login);
    }
    // To the very end, in whichever part of the page scrolls. First a bit up, because some pages only notice a change.
    for (let e: Element | null = links.at(-1) ?? null; e; e = e.parentElement) {
      if (e.scrollHeight <= e.clientHeight + 1) continue;
      e.scrollTop = Math.max(0, e.scrollTop - 200);
      e.scrollTop = e.scrollHeight;
    }
    await new Promise((r) => setTimeout(r, 400));
  }
  return [...found].map(([login, name]) => ({ login, name }));
}

/** Opens the page in front, because sites do not load the rest of a list in a hidden tab, and closes it again. */
export async function readFollows(site: string): Promise<Follow[] | "login"> {
  const [before] = await chrome.tabs.query({ active: true, currentWindow: true });
  const tab = await chrome.tabs.create({ url: PAGES[site]!, ...(before?.id === undefined ? {} : { openerTabId: before.id }) });
  const id = tab.id!;
  let done: Follow[] | "login" = "login";
  try {
    for (let i = 0; i < 100 && (await chrome.tabs.get(id)).status !== "complete"; i++) await new Promise((r) => setTimeout(r, 200));
    const url = new URL((await chrome.tabs.get(id)).url || "about:blank");
    if (url.origin === new URL(PAGES[site]!).origin && url.pathname.startsWith(INSIDE[site]!)) {
      const [answer] = await chrome.scripting.executeScript({ target: { tabId: id }, func: read, args: [site, INSIDE[site]!] });
      done = (answer?.result as Follow[] | "login" | undefined) ?? "login";
    }
  } catch (e) {
    if (!(await chrome.tabs.get(id).catch(() => null))) throw new Error("The page was closed before all channels were read.", { cause: e });
    throw e;
  }
  if (done !== "login" && done.length) {
    await chrome.tabs.remove(id);
    if (before?.id !== undefined) await chrome.tabs.update(before.id, { active: true }).catch(() => {});
  } // otherwise it stays, so the user can log in there
  return done;
}
