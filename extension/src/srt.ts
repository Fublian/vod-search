/** The transcript as a subtitle file (SubRip, .srt): plain text that video players and other programs understand. */
import type { Transcript, Video } from "./api.js";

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

/** Small letters and digits of any language. Everything else becomes one hyphen. */
const slug = (text: string) => text.normalize("NFC").toLowerCase().replace(/[^\p{L}\p{M}\p{N}_]+/gu, "-").replace(/^-+|-+$/g, "");

/**
 * channel_date_platform_id_what.srt, so a folder full of them sorts by channel and then by date:
 *   northwind_2026-12-29_twitch_2000000001_full.srt
 *   northwind_2026-12-29_twitch_2000000001_filter-kung-pao.srt
 *   harbor_2026-12-30_kick_01a2c288-28e8-7876-8daf-0b64f744e9f7_to-01h05m39s.srt      transcribed up to there
 * The ID keeps its capitals: on YouTube they are part of it.
 */
export function fileName(v: Video, words = ""): string {
  // The day in the user's own time zone, like everywhere in the panel.
  const began = v.published ? new Date(v.published * 1000) : null, two = (n: number) => String(Math.floor(n)).padStart(2, "0");
  const date = began ? `${began.getFullYear()}-${two(began.getMonth() + 1)}-${two(began.getDate())}` : "";
  const id = v.id.slice(v.id.lastIndexOf(".") + 1); // on Kick, ours starts with the channel
  const until = v.until ?? 0;
  const part = v.state === "ready" ? "" : `to-${two(until / 3600)}h${two(until / 60 % 60)}m${two(until % 60)}s`;
  const filter = words && `filter-${slug(words).slice(0, 40).replace(/-+$/, "") || "text"}`;
  return [slug(v.channel ?? "").slice(0, 60), date, v.site, id, part || (filter ? "" : "full"), filter].filter(Boolean).join("_") + ".srt";
}
