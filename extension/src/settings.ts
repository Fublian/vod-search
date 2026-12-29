import * as api from "./api.js";
import type { Setting, SettingValue } from "./api.js";
import { $, element, message } from "./dom.js";

export async function updateSettings(request: () => Promise<Setting[]> = api.getSettings) {
  try {
    show(await request());
    $("settings-error").textContent = "";
  } catch (e) {
    $("settings-error").textContent = message(e);
  }
}

$("settings-reset").onclick = () => void updateSettings(api.resetSettings);

function show(settings: Setting[]) {
  const parts: HTMLElement[] = [];
  for (const group of new Set(settings.map((s) => s.group))) {
    const section = element("section");
    section.append(element("h2", "", group), ...settings.filter((s) => s.group === group).map(row));
    parts.push(section);
  }
  $("settings-list").replaceChildren(...parts);
}

function row(s: Setting): HTMLElement {
  const label = element("label", "setting");
  const recommended = typeof s.default === "boolean" ? (s.default ? "on" : "off") : s.default;
  const change = (value: SettingValue) => void updateSettings(() => api.changeSetting(s.name, value));
  label.append(element("span", "", s.label), control(s, change),
    element("small", "", `${s.help}. Recommended: ${recommended}.`));
  return label;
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
