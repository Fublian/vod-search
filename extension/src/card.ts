/** One found place, with its quotes and a link to it. */
import type { Result, VideoKey } from "./api.js";
import { clock, element, picture } from "./dom.js";
import { link } from "./sites.js";

export function card(key: VideoKey, r: Result, go: (seconds: number) => void): HTMLElement {
  const early = r.start - r.seek_to;
  const box = element("div", "result"), top = element("div", "top");
  const jump = element("button", "jump");
  const tag = { ai: r.confidence === "possible" ? "less sure" : "", word: "", close_spelling: "close spelling", related: "", chat: `${r.viewers} viewers` }[r.match];
  jump.append(element("span", "", `${clock(r.start)} - ${clock(r.end)}`), element("span", "tag", tag));
  jump.title = "Jump there";
  jump.onclick = () => go(r.seek_to);
  top.append(jump, copyButton(link(key, r.seek_to)));
  box.append(top);
  if (r.summary) box.append(element("p", "summary", r.summary));
  for (const q of r.quotes) {
    const quote = element("button", "quote");
    quote.append(element("time", "", clock(q.start)), q.text);
    quote.title = "Jump there";
    quote.onclick = () => go(Math.max(0, q.start - early));
    box.append(quote);
  }
  return box;
}

function copyButton(address: string): HTMLElement {
  const button = element("button", "small-button");
  const rest = () => {
    button.replaceChildren(picture("copy"));
    button.className = "small-button";
    button.title = "Copy a link to this moment";
    button.setAttribute("aria-label", button.title);
  };
  rest();
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(address);
      button.replaceChildren(picture("tick"));
      button.classList.add("done");
      button.title = "Copied";
    } catch {
      button.title = "Chrome did not allow copying";
    }
    button.setAttribute("aria-label", button.title);
    setTimeout(rest, 1500);
  };
  return button;
}
