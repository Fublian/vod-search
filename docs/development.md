# Development

How it works, with diagrams: [how-it-works.md](how-it-works.md). This page has what you need to change it: the layout,
the commands, the rules that are easy to break without noticing, and what was measured.

## Layout

```
setup.ps1                     installs or updates everything
extension/                    Chrome extension (Manifest V3, TypeScript, no framework)
  sidepanel.html, .css        the panel. All colours are at the top of the CSS
  src/sidepanel.ts            header, tabs, search in one video
      transcript.ts, srt.ts   the transcript, and downloading it
      library.ts              Videos > Your videos
      everywhere.ts           Videos > Search all
      channels.ts, follows.ts Videos > Channels, and importing the ones you follow
      settings.ts, ai.ts      Settings
      sites.ts                reads the address of a page and controls its player
      background.ts           badge, notifications, wakes the companion for auto sync
      api.ts                  every request to the companion, and its types
launcher/                     what Chrome starts (native messaging), and how it is registered
companion/                    Python: FastAPI and SQLite
  app/server.py               the API
      jobs.py, pipeline.py    the queue; one video from download to library
      auto.py, presence.py    auto sync; whether the user is away
      db.py, config.py        the library; the settings
      sites/                  one adapter for each platform
      transcribe/             Whisper, in its own process
      search/                 words, close spellings, related moments, all videos
      ai/                     AI search, the local AI, other companies
      chat.py                 chat as a hint
  tests/
vod.cmd                       the same from the command line
```

## Commands

```
powershell -ExecutionPolicy Bypass -File setup.ps1     install or update
cd extension; npm run build                            compile src/ to js/, then reload the extension
.venv\Scripts\python.exe -m pip install -r companion\requirements-dev.txt
cd companion; ..\.venv\Scripts\python.exe -m pytest -q

.\vod index <link>                download and transcribe (continues where it stopped; --again starts over)
.\vod search <link> "<subject>"   by words
.\vod list | remove <link> | settings [name value | reset]
```

- Always use `.venv\Scripts\python.exe`. Python must be a normal 64-bit Windows build (3.12 or 3.13), not the one from MSYS2.
- The companion keeps running old code until it is stopped. The launcher replaces it when the panel is opened after a change (`code` in `/health`). It also stops after 30 idle minutes, and about 15 seconds after the last window of Chrome is closed (`presence.ChromeWatch`, setting `keep_on`), but only if it has seen one. `background.ts` starts it once after Chrome starts if a video was unfinished. Log: `%LOCALAPPDATA%\vod-search\companion.log`.
- `VOD_SEARCH_DATA` points the companion at another data folder, for testing. API keys are then kept apart too.
- Settings are defined once, in `companion/app/config.py`, and their defaults are the recommended values. The panel draws them from the API.
- The ID of the extension comes from `key` in `extension/manifest.json` and is repeated in `server.py` and `launcher/install.ps1`.
- `requirements.txt` has fixed versions, except yt-dlp: sites change, so `setup.ps1` always gets the newest one.
- Start background Python with `python.exe` and `CREATE_NO_WINDOW`, not `pythonw.exe`: in Python 3.13.0 the venv's `pythonw.exe` opens a terminal window.
- The CUDA libraries come from the `nvidia-*` packages; their `bin` folders must be on `PATH` before faster-whisper loads.

## Rules, and why

### Security
- The companion binds to `127.0.0.1` only. Every request needs the token; check `Host` and `Origin` too.
- Accept `{site, id}`, never a URL. Validate the ID and build the URL in the companion.
- Run subprocesses with an argument list, never a shell string.
- The AI key lives in Windows Credential Manager. Never in the extension, never returned by the API.
- Transcript and chat are untrusted text. Give the AI model no tools.

### Extension

- Call the companion from the side panel page, never from a content script.
- The launcher replies to one message and exits. Only protocol bytes may go to stdout.

### Panel look

- The icons in `extension/*.png` are drawn from `#mark-own` in `sidepanel.html`: look at every size after drawing them. The one of 16 pixels has no play mark, because that blurs.
- Our own colours: aqua on blue-grey. Purple, red and green belong to Twitch, YouTube and Kick; orange means the graphics card is in use. All colours are at the top of `sidepanel.css`; the badge has its own in `background.ts`.
- Every part of a tab is a card (`section` or `.box`) with one `h2`; logo first, then the text. Menus and folding parts share one arrow (`--down`), and buttons in a card take their colour from `--button`. Under a title: the channel, then what happens as a label, then details (`byline`); also in the header. Transcribing new videos of channels is called **auto sync** everywhere.
- Starting the companion takes seconds. Never show an empty box meanwhile: show what was there the last time (`settings`, `ai`, `library`, `channels` in `chrome.storage.local`), or a placeholder (`.loading`), or say what is being waited for.
- Colour has a meaning. Solid aqua: the button to press, and switches that are on. A tint of it (`--picked`): what is selected. An underline (`#tabs`, `.pages`): another page. A framed `.switch`: a choice about how something works. A dashed edge: a platform that is filtered out.
- Three shapes: cards 12 px, controls 8 px, pills round. Two sizes of button: normal, and `.small` beside a line of text. What lies over the page is a `.menu`. Fields that shorten a list say "Filter ...".
- Of a switch, only its name and the switch itself react to a click, not the text below.
- Nothing may move or appear where another button was: room for scroll bars and the matches row is always kept.
- The header keeps its height in every state: what is said about a video has its own line (`#info .rest`), and `#keep-up-room` holds both texts of Automatic transcription, invisible. A new text there must be in it too. The line about the graphics card is always one line.
- Checked at widths of 320 to 900 px, and 420 px high. Chrome's panel is not made narrower than that; look at both ends after changing the layout.
- On pages without a video, the panel shows only the Videos and Settings tabs, and does not start the companion. The Videos tab is on every page; its list is remembered in `chrome.storage.local` (`library.ts`); only the very first time, or to delete one, the companion is started.
- A click on a transcript line starts 1 s early (`LEAD`), or the first word is cut off.
- Time left comes from the companion (`Run.seconds_left`), and is shown only once the speed is known.
- A setting for one site belongs in that site's section (`config.py`).

### Transcription

- One video at a time by default (`at_once`). Measured: 40 minutes of audio took 26 s one by one and 29 s two at once, with 4.6 and 7.5 GB of graphics memory in use in total.
- Whisper runs in its own process (`transcribe/worker.py`) that ends when the queue is empty. Unloading inside the companion left 140 MB of graphics memory in use. People play games on the same PC: the panel must always show whether the graphics card is in use.
- Batched faster-whisper needs `without_timestamps=False`, or jumps are imprecise. Keep voice detection on.
- Twitch audio files can have a clock that does not start at 0, so ffprobe's duration is too long (62 s in one test), and its `-read_intervals` sometimes returns nothing. Use `audio.seconds()`; `ffmpeg -ss` before `-i` already lands correctly.
- Do not give Whisper `hotwords`. With the channel name as a hint, one VOD silently lost 80% of its speech.
- Decode in windows of about 10 minutes, never the whole file. Commit each window so work can resume.

### AI

- The local AI (`ai/local.py`) is llama.cpp with Qwen3.5 4B, started for one search and killed right after, so graphics memory is free again. It runs in a Windows job object and cannot outlive the companion.
- Whisper and the local AI are never loaded together. A search pauses transcribing after its current part (`Jobs.graphics_card_for_ai`).
- The AI returns line numbers only. Summaries are its own words; the panel shows them next to real quotes.
- Claude uses the `anthropic` SDK. All others use `openai_compatible.py`; not every one supports `json_schema`, so it falls back and every answer is validated.
- Never start an AI search without a click: it costs money or graphics memory. Reopening the panel only shows stored answers (`cached_only`). Raise `VERSION` in `ai/searches.py` after changing prompts or selection.
- Answers are stored for each video, question, provider and model, with up to where the video was transcribed (`cache_key`). When that has grown, only the new part is read, from a minute before it, and joined to the earlier answer (`read_new`, `join`), which it then replaces. They are about 1 KB each and go away with the video.
- Graphics memory shown in the panel is measured live by Windows (`gpu.py`).

### Chat (`chat.py`, `search/chat.py`)

- TwitchDownloaderCLI, fixed version, downloaded once. Ask for text output: JSON also fetches every viewer's profile and takes 4 times as long.
- A moment needs 3 different viewers within a minute. @names and bots are removed; viewer names are never stored.
- It only adds passages for the AI to read, and a separate "Only in chat" list. Failures are shown as a note and nothing else.

- YouTube: only the chat of finished streams, through yt-dlp. Messages at 0:00 are from the waiting room and are dropped. In one 12-hour stream the chat ran hours past the end of the video, so a chat that does not fit is rejected.
- Kick: from its website (`Kick.get_chat`), in blocks of 5 seconds with at most 25 messages, counted from the clock time in the playlist. Over about 3 hours, blocks are skipped evenly. Takes 1 to 3 minutes.

### Kick (`sites/kick.py`)

- The ID is `channel.uuid`, because a VOD's address needs both. The API only answers to a browser look-alike (yt-dlp with curl_cffi).
- There is no audio-only version, so the smallest video is fetched piece by piece (`sites/hls.py`, shared with live Twitch), also for finished VODs.
- The page has several `<video>` elements; the player is `video#video-player`. It is not known if `?t=` works, so after opening a VOD the panel also sets the time itself (`openAt`).

### YouTube (`sites/youtube.py`)

- Captions first (json3, with word times): seconds, no graphics card. Whisper when there are none, or when the user asks for it under Settings > This video.
- During an advertisement the player shows the ad's time, so the panel does not jump then and says so.

### Search in all videos (`search/everywhere.py`, `everywhere.ts`)

- By words by default. The period starts at the last 24 hours, and the last choice is remembered.
- A video belongs to a period when any part of it does, so a long stream that began before it counts (`ended`; the same rule is in `isIn` in the panel). Own dates are in the user's time zone; the last day is included. Videos without a date are left out and counted.
- With AI (`Searches.start_many`): pressing Search starts it, because a second button after that was overlooked. What it will take (tokens or time) is under the filters before that (`all-cost`). Another period or channel never starts it: that only shows what is known and a button. While it reads, it shows which video is being read, how many are done and the time left. How long another company's AI takes is only known after the first time (`aiSpeeds`). One video after the other, the same search and the same stored answers as in the Search tab, so no video is read twice, also after Stop or with other filters.
- It stops when the panel has not asked for 2 minutes, and after 3 videos in a row that failed. What was found stays.
- Measured with the local 4B on 5 to 10-hour streams: 2 to 18 s a video, about 1 s for 1,000 tokens (`howLong`).
- Nothing below may move when the channel picker opens: it lies over the page.

### Channels (`auto.py`, `presence.py`, `channels.ts`, `follows.ts`)

- No channel is selected until the user does it. Importing only adds names.
- The followed page may end up at another address of the same section (`INSIDE` in `follows.ts`). Another extension's pop-up (7TV on Kick) freezes the page; that time does not count.
- Followed channels are read from the site's own page in the user's browser. Never read cookies or login tokens.
- Automatic videos wait in `Jobs.later`, make room for everything the user asks for, and by default use the graphics card only when the user is away (no input for 10 minutes, nothing full-screen). `_watch_user` frees it within about a second; keep it that way, for people who play games on the same PC. Captions need no graphics card, so those are read at any time.
- What the user asks for (also Get the newest part) stops the automatic video after its current part and goes first, with the same loaded model; that video then goes on where it was. The sync list shows it (`asked`).
- **Sync now** (`Jobs.sync`) does what waits without waiting for the user to be away, newest first, until it is done. It still pauses for anything full-screen, and does not survive a restart. The Channels part shows what is going on (`auto.describe`, `situation` in `channels.ts`).
- `auto_seen` keeps a deleted video from coming back. A failure leaves no trace in the list and is tried 5 times.
- Only finished videos, so a live stream comes after it has ended. If the user transcribed a part of it while it was live (state `live`), auto sync does the rest (`Auto._wanted`), unless the user pressed Stop.
- `background.ts` starts the companion every 30 minutes to look, unless the user closed it. It stops after 3 minutes if there is nothing to do.
- No notifications for automatic videos.

### Live streams, all sites

- New parts are added when the user presses **Get the newest part**, or by **Automatic transcription** (off by default; `keep_up` in the code). It lives in memory only (`Jobs.following`) and stops when the stream ends, after 3 failures, after `live_hours`, or when the stream is no longer open in a browser tab: `background.ts` says every 30 s that it is. Never make it survive a restart.
- yt-dlp puts the current time behind the title of a live stream; `live_title` removes it. The name of a downloaded transcript says up to where it goes (`srt.ts`).

### Live YouTube (`sites/youtube.py`)

- Audio comes in numbered pieces (`&sq=N`) through yt-dlp's `live_from_start` formats. They are not exactly as long as YouTube says, so times are read from inside the pieces. Checked: 0 ms off.
- The player goes back 12 hours at most, so that is where a longer stream starts (`starts_s`).
- In streams over 12 hours `video.currentTime` has another zero point than `movie_player.getCurrentTime()`. Only the latter is the time since the start, and only scripts in the page's own world can ask it.
- YouTube answers 401 for a moment after many requests. Wait and try again (`fetch`); do not download with more than 8 at a time.

### Live Twitch and Kick

- A live stream is searched through its unfinished VOD, about 10 s behind. `live_vod` (`/v1/channels/<site>/<name>`) asks whether the channel is live and has one; the panel says so when it does not.
- Only new pieces are fetched (`get_part`). They must be joined with the header that belongs to them.
- On a live channel page a jump must not leave the page (`goBackInPage`): it uses the page's own bar, which makes the player switch to the recording, and then sets the exact time. A live player has an infinite duration, a recording does not. Checked on the real Kick.
- Twitch shows that bar only to some logged-in viewers. It has no length in the page (the VOD's bar does), so the panel works it out (`streamLength`). Without a bar the VOD is opened, and the panel says why. Tested on a stand-in page only, built after Twitch's own code.
- The chat on a live page stays live, so there is an **Open the VOD** button.
- The test Chromium cannot play Kick, but the installed Chrome can, headless with its own empty profile.

### Search results

- Timestamps and quotes come from the database only. Reject segment IDs the model was not given.
- Always state coverage: "No match in the 92% that has been transcribed", never "not discussed".
- Chat is a hint, never proof. A chat failure never fails a job. If AI fails, show Text results.

## What was measured

On an RTX 3060 Ti (8 GB) with Windows 11 and Chrome 159, December 2026.

### Transcribing and the browser

- Native messaging starts the companion; it survives closing the panel and Chrome (`CREATE_BREAKAWAY_FROM_JOB` is allowed).
- The side panel can call `127.0.0.1:8765` directly. Chrome sends no `Origin` header, so accept a missing one, but reject a wrong one.
- Setting `video.currentTime` seeks the Twitch player, also after switching VOD without a reload.
- Transcript times were within 0.6 s of the player across a 5h 13m VOD with 18 minutes muted. No drift.
- Audio download of a 5-hour VOD: 22 s and 70 s.
- faster-whisper turbo, float16, 10-minute clip of that VOD: batch 4 / 8 / 16 = 118x / 127x / 132x, using 2.3 / 2.9 / 3.8 GB. A clip with denser speech ran at 81x with batch 8.
- About 10% of segments were over 10 s (longest 22 s) because they contain pauses. `word_timestamps=True` does not shorten them, but gives each word's time for about 5% less speed.

### AI search

Test set: 12 known places and 8 absent subjects in one 5-hour VOD.

| Local model | Found | Wrong "yes" on absent | Per search | Graphics memory |
|---|---|---|---|---|
| Qwen3.5 4B Q4 (chosen) | 11 of 12 | 0 of 8 | 4 to 9 s | 4.1 GB while searching, on top of what Windows uses |
| Qwen3.5 9B Q4 | 8 of 12 | 0 of 8 | 9 to 27 s | 6.9 of 8 GB in total |

Checking the whole 5-hour VOD with the 4B takes 28 s and found the one subject the normal search missed ("conspiracy theories").

Test set over 3 VODs (32 places, 20 absent subjects), local 4B, normal search: 29 of 32 found, 1 wrong "yes" (a word puzzle about violin parts for "learning to play the violin"). A stricter instruction did not fix that one.

Quotes of an AI result are chosen by meaning (`best_lines`), not by the AI: asking the 4B for them too made it miss 2 of 9 places.
OpenAI `gpt-6-luna`, tried on 4 subjects: 4 of 4 right, including "where to buy alcohol in Canada", which the 4B misses.

With chat hints the 4B finds 31 of 32 with the same single wrong "yes". Chat of a 5-hour VOD: 25,000 to 41,000 messages, about 1 minute.
