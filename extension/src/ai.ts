/** The part of the settings where the user chooses an AI. A stored key never comes back to the panel. */
import * as api from "./api.js";
import type { AI, AIProvider } from "./api.js";
import { $, element, message } from "./dom.js";

let shown = ""; // the provider being looked at, which may not be the one in use
let models: Record<string, string[]> = {};
let poll: ReturnType<typeof setTimeout> | undefined;
let changed: (ai: AI) => void = () => {};

export const inUse = (ai: AI) => ai.providers.find((p) => p.id === ai.active)!;

export function onChange(action: (ai: AI) => void) {
  changed = action;
}

let drawn = "";

/** What was shown the last time is there at once, because starting the companion can take seconds. */
export async function showAI() {
  const known = (await chrome.storage.local.get("ai")).ai as AI | undefined; // it never holds a key
  if (known && !drawn) draw(known);
  await updateAI();
}

export async function updateAI(request: () => Promise<AI> = api.getAI) {
  try {
    const ai = await request();
    void chrome.storage.local.set({ ai });
    if (request !== api.getAI) drawn = ""; // after a change, also when the answer looks the same: a pasted key must go
    draw(ai);
    changed(ai);
  } catch (e) {
    $("ai-loading").hidden = true;
    say(message(e), true);
  }
}

function say(text: string, bad = false) {
  $("ai-message").textContent = text;
  $("ai-message").className = bad ? "error" : "note";
}

const choose = $<HTMLSelectElement>("ai-choose");
choose.onchange = () => {
  shown = choose.value;
  say("");
  void updateAI();
};

function draw(ai: AI) {
  clearTimeout(poll);
  if (ai.local.state === "downloading") poll = setTimeout(() => void updateAI(), 1000);
  shown ||= ai.active;
  const now = JSON.stringify([ai, shown, models[shown]]);
  if (now === drawn && !ai.local.error) return; // what is being typed stays
  drawn = now;
  $("ai-loading").hidden = true;
  choose.hidden = false;
  const p = ai.providers.find((one) => one.id === shown)!;
  choose.replaceChildren(...ai.providers.map((one) =>
    new Option((one.id === "local" ? `Local AI on this PC (${ai.local.model})` : one.label)
      + (one.id === ai.active && one.ready ? " - selected" : one.ready ? " - ready" : ""), one.id, false, one.id === shown)));
  $("ai-privacy").textContent = p.private
    ? `${ai.local.model} is a small, open language model made by Alibaba. It runs on your graphics card with the program llama.cpp. Free, and nothing leaves this PC. Uses about 4 GB of graphics memory, only while it searches.`
    : "Parts of the transcript are sent to this company, and it may charge you for each search. Doesn't use your graphics card.";
  if (p.id === "custom") {
    $("ai-privacy").textContent = "For a program on this PC, or any service that works like OpenAI. Such a program may keep using graphics memory after a search; VOD Search cannot stop it.";
  }
  const parts = p.id === "local" ? local(ai) : external(p);
  if (p.ready && p.id !== ai.active) {
    parts.push(button("Use this AI", () => updateAI(() => api.changeAI(p.id, { activate: true })), true));
  }
  // Do not take away what is being typed when only the download progress changed.
  $("ai-setup").replaceChildren(...parts);
}

function button(text: string, work: () => Promise<void>, primary = false): HTMLButtonElement {
  const b = element("button", primary ? "primary" : "", text);
  b.onclick = async () => {
    b.disabled = true;
    await work();
    b.disabled = false;
  };
  return b;
}

function local(ai: AI): HTMLElement[] {
  const { state, progress, error, model, size_gb } = ai.local;
  if (error) say(error, true);
  if (state === "ready") {
    return [element("p", "", `Installed: ${model}`), button("Delete it", async () => {
      if (confirm(`Delete the AI on this PC and free ${size_gb} GB of disk space?`)) await updateAI(api.removeLocalAI);
    })];
  }
  if (state === "missing") {
    return [button(`Install (${size_gb} GB download)`, async () => {
      say("");
      await updateAI(api.installLocalAI);
    }, true)];
  }
  const bar = element("progress");
  bar.max = 1;
  bar.value = progress;
  bar.setAttribute("aria-label", "Download progress");
  return [element("p", "", `Downloading, ${Math.floor(progress * 100)}%`), bar,
    button("Stop", () => updateAI(api.removeLocalAI))];
}

function field(label: string, value: string, placeholder: string, save: (value: string) => Promise<void>, type = "text") {
  const box = element("label", "field");
  const input = element("input");
  input.type = type;
  input.value = value;
  input.placeholder = placeholder;
  input.autocomplete = "off";
  input.spellcheck = false;
  input.onchange = () => {
    if (input.value.trim()) void save(input.value);
  };
  box.append(element("span", "", label), input);
  return { box, input };
}

function external(p: AIProvider): HTMLElement[] {
  const parts: HTMLElement[] = [];
  const store = async (change: api.AIChange) => {
    say("Checking...");
    await updateAI(() => api.changeAI(p.id, change));
    if ($("ai-message").className !== "error") await loadModels(p.id);
  };
  if (p.id === "custom") {
    parts.push(field("Address", p.url, "http://localhost:11434/v1", (url) => store({ url })).box);
  }
  if (p.id !== "custom" || p.url) {
    const key = field(p.id === "custom" ? "Key (if it needs one)" : "Key", "",
      p.has_key ? "Saved. Paste a new one to replace it" : "Paste your key", (value) => store({ key: value }), "password");
    parts.push(key.box);
  }
  if (p.key_page && !p.has_key) {
    const link = element("a", "", "Get a key");
    link.href = p.key_page;
    link.target = "_blank";
    parts.push(link);
  }
  if (p.has_key || p.url) {
    const model = field("Model", p.model, "Choose or type a model", async (name) => {
      await updateAI(() => api.changeAI(p.id, { model: name }));
      if ($("ai-message").className !== "error") await test(p.id);
    });
    const list = element("datalist");
    list.id = "ai-models";
    list.append(...(models[p.id] ?? []).map((name) => new Option(name, name)));
    model.input.setAttribute("list", list.id);
    model.input.onfocus = () => {
      if (!models[p.id]) void loadModels(p.id);
      model.input.select();
    };
    parts.push(model.box, list, element("p", "note", "A small, fast model is enough, and costs the least."));
    if (p.model) parts.push(button("Test it", () => test(p.id)));
    parts.push(button("Remove", async () => {
      delete models[p.id];
      say("");
      await updateAI(() => api.forgetAI(p.id));
    }));
  }
  return parts;
}

async function loadModels(id: string) {
  try {
    models[id] = await api.getModels(id);
    if (shown === id) {
      const list = document.getElementById("ai-models");
      list?.replaceChildren(...models[id].map((name) => new Option(name, name)));
      say(`Connected. ${models[id].length} models to choose from.`);
    }
  } catch (e) {
    if (shown === id) say(message(e), true);
  }
}

async function test(id: string) {
  say("Testing...");
  try {
    await api.testAI(id);
    say("It works.");
  } catch (e) {
    say(message(e), true);
  }
}
