/** Buttons to show or hide the channels of a platform. All are on at first, and the choice is remembered. */
import { $, element, picture } from "./dom.js";

export const SITE_NAMES: Record<string, string> = { twitch: "Twitch", youtube: "YouTube", kick: "Kick" };

export function platformFilter(id: string, changed: () => void) {
  const off = new Set<string>(), counts = new Map<string, HTMLElement>(), shows: (() => void)[] = [];
  const remembered = `${id}-off`;
  for (const [site, label] of Object.entries(SITE_NAMES)) {
    const button = element("button", "platform"), count = element("small");
    button.append(picture(`logo-${site}`, `logo ${site}`), element("span", "", label), count);
    counts.set(site, count);
    const show = () => {
      button.setAttribute("aria-pressed", String(!off.has(site)));
      button.title = off.has(site) ? `Show ${label} again` : `Hide ${label}`;
    };
    show();
    shows.push(show);
    button.onclick = () => {
      if (!off.delete(site)) off.add(site);
      show();
      void chrome.storage.local.set({ [remembered]: [...off] });
      changed();
    };
    $(id).append(button);
  }
  void chrome.storage.local.get(remembered).then((stored) => {
    for (const site of (stored[remembered] as string[] | undefined) ?? []) off.add(site);
    if (!off.size) return;
    for (const show of shows) show();
    changed();
  });
  return {
    /** For something new in the list, which would be hidden otherwise. */
    show(site: string) {
      if (off.has(site)) (counts.get(site)!.parentElement as HTMLButtonElement).click();
    },
    has: (site: string) => !off.has(site),
    /** all: the site of every channel in the list. */
    count(all: string[]) {
      for (const [site, e] of counts) e.textContent = String(all.filter((s) => s === site).length);
    },
    /** Why the list is empty. */
    nothing(typed: string): string {
      if (off.size === counts.size) return "All platforms are switched off. Switch one on above.";
      const where = off.size ? ` on ${Object.entries(SITE_NAMES).filter(([s]) => !off.has(s)).map(([, n]) => n).join(" or ")}` : "";
      return typed ? `No channel${where} matches "${typed}".` : `There are no channels${where} in this list.`;
    },
  };
}
