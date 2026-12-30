export function $<T extends HTMLElement = HTMLElement>(id: string): T {
  return document.getElementById(id) as T;
}

/** What people say ends up here, so text is only ever set as text, never as HTML. */
export function element<K extends keyof HTMLElementTagNameMap>(tag: K, className = "", text = "") {
  const e = document.createElement(tag);
  e.className = className;
  e.textContent = text;
  return e;
}

/** One of the drawings at the top of sidepanel.html. */
export function picture(id: string, className = ""): SVGElement {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", className);
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#${id}`);
  svg.append(use);
  return svg;
}

/** The line under a title: whose video it is, what happens with it as a label, and the rest. */
export function byline(channel: string | null, state = "", rest = "", busy = false) {
  const line = element("small", "byline");
  if (channel) line.append(element("span", "by", channel));
  if (state) line.append(element("span", busy ? "state busy" : "state", state));
  if (rest) line.append(element("span", "rest", rest));
  return line;
}

export function clock(seconds: number): string {
  const s = Math.floor(seconds);
  const two = (n: number) => String(n).padStart(2, "0");
  return `${Math.floor(s / 3600)}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}`;
}

/** From how fast it went so far. It gets a new number about once a second, so steps of 5 are calmer to look at. */
export function timeLeft(left: number | null | undefined): string {
  if (left === undefined || left === null) return "";
  if (left < 3) return ", almost done";
  return left <= 55 ? `, about ${Math.ceil(left / 5) * 5} s left` : `, about ${Math.round(left / 60)} min left`;
}

export const message = (e: unknown) => (e instanceof Error ? e.message : String(e));
