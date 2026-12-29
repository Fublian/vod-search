const HOST = "com.vodsearch.phase0";
const VOD = /^https:\/\/www\.twitch\.tv\/(?:videos|[^/]+\/v(?:ideo)?)\/(\d+)/;
const $ = (id) => document.getElementById(id);

function format(s) {
  const t = Math.round(s * 10) / 10;
  const m = String(Math.floor(t / 60) % 60).padStart(2, "0");
  return `${Math.floor(t / 3600)}:${m}:${(t % 60).toFixed(1).padStart(4, "0")}`;
}

function parseTime(text) {
  const parts = text.trim().split(":").map(Number);
  if (!text.trim() || parts.length > 3 || parts.some((n) => !Number.isFinite(n) || n < 0)) {
    throw new Error("Write the time like 1:25:20");
  }
  return parts.reduce((total, n) => total * 60 + n, 0);
}

// Every button shows its result, or the exact error, in its own box.
function button(id, out, action) {
  $(id).onclick = async () => {
    $(out).textContent = "...";
    try {
      $(out).textContent = await action();
    } catch (e) {
      $(out).textContent = `FAILED: ${e.name}: ${e.message}`;
    }
  };
}

button("start", "startOut", async () => {
  const reply = await chrome.runtime.sendNativeMessage(HOST, { cmd: "start" });
  if (!reply.ok) throw new Error(reply.error);
  const { token, ...shown } = reply;
  await chrome.storage.session.set({ token, port: reply.port });
  return JSON.stringify(shown, null, 2);
});

button("health", "healthOut", async () => {
  const { token, port } = await chrome.storage.session.get(["token", "port"]);
  if (!token) throw new Error("Press Start companion first");
  const r = await fetch(`http://127.0.0.1:${port}/health`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return `HTTP ${r.status}\n${JSON.stringify(await r.json(), null, 2)}`;
});

async function vodTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const id = tab?.url?.match(VOD)?.[1];
  if (!id) throw new Error("The active tab is not a Twitch VOD");
  return { tabId: tab.id, id };
}

// Runs inside the page. target === null only reads the time.
function inPage(target) {
  const video = document.querySelector("video");
  if (!video) return null;
  if (target !== null) video.currentTime = target;
  return { time: video.currentTime, paused: video.paused, duration: video.duration };
}

async function player(target = null) {
  const { tabId } = await vodTab();
  const [{ result }] = await chrome.scripting.executeScript({
    target: { tabId }, func: inPage, args: [target],
  });
  if (!result) throw new Error("No video player on the page yet");
  return result;
}

async function seek(target) {
  const before = await player();
  await player(target);
  await new Promise((r) => setTimeout(r, 4000));
  const after = await player();
  return `Before: ${format(before.time)}\nAsked for: ${format(target)}\n` +
    `4 s later: ${format(after.time)}${after.paused ? " (paused)" : ""}`;
}

button("seek", "playerOut", () => seek(parseTime($("time").value)));
button("early", "playerOut", () => seek(Math.max(0, parseTime($("time").value) - 10)));
button("mark", "playerOut", async () => {
  const { time } = await player();
  const difference = time - parseTime($("time").value);
  return `Marked: ${format(time)}\nDifference: ${difference >= 0 ? "+" : ""}${difference.toFixed(1)} s`;
});

setInterval(async () => {
  try {
    const { id } = await vodTab();
    $("page").textContent = `VOD ${id}`;
    $("now").textContent = format((await player()).time);
  } catch (e) {
    $("page").textContent = e.message;
    $("now").textContent = "-";
  }
}, 500);
