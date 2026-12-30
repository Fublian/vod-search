import * as api from "./api.js";
import type { Setting, SettingValue } from "./api.js";
import { $, element, message } from "./dom.js";

let shown = "";

/** Starting the companion can take seconds, so what was shown the last time is there at once. */
export async function showSettings() {
  const known = (await chrome.storage.local.get("settings")).settings as Setting[] | undefined;
  if (known && !shown) show(known);
  await updateSettings();
}

async function updateSettings(request: () => Promise<Setting[]> = api.getSettings) {
  try {
    const settings = await request();
    show(settings);
    void chrome.storage.local.set({ settings });
    $("settings-error").textContent = "";
  } catch (e) {
    $("settings-error").textContent = message(e);
  }
}

$("settings-reset").onclick = () => void updateSettings(api.resetSettings);

function show(settings: Setting[]) {
  const now = JSON.stringify(settings);
  if (now === shown && $("settings-error").textContent === "") return;
  shown = now;
  const parts: HTMLElement[] = [];
  for (const group of new Set(settings.map((s) => s.group))) {
    const rows = settings.filter((s) => s.group === group).map(row);
    if (group === "Background program") { // has a card of its own, with a button
      $("background-settings").replaceChildren(...rows);
      continue;
    }
    const section = element("section");
    section.append(element("h2", "", group), ...rows);
    parts.push(section);
  }
  $("settings-list").replaceChildren(...parts);
}

function row(s: Setting): HTMLElement {
  // Only the name and the control react to a click, not the text below: that is easily clicked by mistake.
  const box = element("div", "setting"), label = element("label", "", s.label), field = control(s, (value) => change(value));
  field.id = label.htmlFor = `setting-${s.name}`;
  const recommended = typeof s.default === "boolean" ? (s.default ? "on" : "off") : s.default;
  const change = (value: SettingValue) => void updateSettings(() => api.changeSetting(s.name, value));
  box.append(label, field, element("small", "", `${s.help}. Recommended: ${recommended}.`));
  return box;
}

function control(s: Setting, change: (value: SettingValue) => void): HTMLElement {
  if (s.choices) {
    const select = element("select");
    select.append(...s.choices.map((c) => new Option(String(c), String(c), false, c === s.value)));
    select.onchange = () => change(select.value);
    return select;
  }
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
  return field;
}
