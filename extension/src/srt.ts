/** The transcript as a subtitle file (SubRip, .srt): plain text that video players and other programs understand. */
import type { Transcript, Video } from "./api.js";
import { clock } from "./dom.js";

function stamp(seconds: number): string {
  const ms = Math.round(seconds * 1000);
  const two = (n: number) => String(Math.floor(n)).padStart(2, "0");
  return `${two(ms / 3600000)}:${two(ms / 60000 % 60)}:${two(ms / 1000 % 60)},${String(ms % 1000).padStart(3, "0")}`;
}

export function toSrt(t: Transcript): string {
  const cues = [
    ...t.lines,
    ...t.muted.filter(([start]) => start < t.transcribed_until)
      .map(([start, end]) => ({ start, end, text: "[Muted by Twitch]" })),
  ].sort((a, b) => a.start - b.start);
  let last = 0;
  return cues.map((cue, i) => {
    // Subtitles may not overlap, and need some time on the screen.
    const start = Math.max(cue.start, last);
    const end = last = Math.max(start + 0.05, Math.min(cue.end, cues[i + 1]?.start ?? Infinity));
    return `${i + 1}\r\n${stamp(start)} --> ${stamp(end)}\r\n${cue.text}\r\n`;
  }).join("\r\n");
}

/** A name Windows accepts. */
export function fileName(v: Video, words = ""): string {
  const name = [words && `Lines with ${words.slice(0, 40)}`, v.channel, v.title].filter(Boolean).join(" - ")
    .replace(/[<>:"/\\|?*\u0000-\u001f]/g, " ").replace(/\s+/g, " ").trim().slice(0, 120);
  const part = v.state === "ready" ? "" : v.live || v.state === "live" ? `, up to ${clock(v.until ?? 0).replace(/:/g, ".")}` : `, first ${v.coverage?.percent ?? 0} percent`;
  return `${name || "Transcript"} (${v.id}${part}).srt`;
}
