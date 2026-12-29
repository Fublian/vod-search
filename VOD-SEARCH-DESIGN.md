# VOD Search: design and build plan

Chrome side panel that answers "is this subject talked about in this video, and where?" and jumps the player to each spot.
Twitch VODs first, then YouTube, then Kick.

Written 2026-12-29. Items marked **[verified]** were checked against current docs, issue trackers or installed library source on that date. Items marked **[prove]** are assumptions that Phase 0 must confirm.

---

## 1. Summary of decisions

| Question | Decision | Why |
|---|---|---|
| Extension only, or extension plus something? | Chrome extension **that starts a small background app** ("companion") on the same PC. You only ever use the browser. | An extension cannot run yt-dlp or use CUDA. Twitch has no transcript to read, so audio must be downloaded and transcribed somewhere. |
| Where does transcription run? | Locally, on the RTX 3060 Ti | Already proven at 43x real time. No per-hour API cost. |
| First site | Twitch VODs | Most stable to download from. Has no native transcript, so it needs the full pipeline, which the other sites then reuse. |
| Search type | Two modes: **Text** (free, offline, instant) and **AI** (your choice of model) | The tool is fully usable without AI. AI adds topics where the words themselves are never said. |
| Chat | Optional hint, never proof | Viewers discuss things the streamer never mentions. |
| Database | One SQLite file (FTS5) | No server. A VOD has only about 600 searchable chunks, so no vector database is needed. |

## 2. What the user sees

1. Open a Twitch VOD and click the extension icon. The side panel opens. If the companion is not running, the extension starts it silently.
2. VOD not indexed yet: press **Transcribe**. Download and transcription run in the background. You can close the panel, switch tabs or keep watching.
3. The extension icon shows the percentage. A Chrome notification appears when it is done.
4. Search directly in the panel. The first part is searchable after about 2 minutes; results state how much has been covered.
5. Click a result and the player jumps there.
6. Next visit to the same VOD: search is instant, nothing is processed again.

```
+-------------------------------------------+
| VOD Search                       o ready  |
| "Example broadcast"  5h 13m  Transcribed  |
| [ gpu prices                    ] [Search]|
| ( Text )  (*) AI: my-model                |
|-------------------------------------------|
| Yes: 3 discussions                        |
|                                           |
| > 1:25:20 - 1:31:05            strong     |
|   Complains about new card prices         |
|   "...they want nine hundred for that..." |
| > 3:02:10 - 3:03:00            strong     |
|   "...wait for the next generation..."    |
| > 4:40:15 - 4:40:50            possible   |
|   "...my card is dying..."                |
|                                           |
| Chat only (not confirmed as spoken)   [2] |
| [ Check the whole video with AI ]         |
|-------------------------------------------|
| Searched 100% of audio. 4 min was muted.  |
+-------------------------------------------+
```

**The answer must be honest.** Four distinct outcomes:

- `found`: spoken, with timestamps
- `possible`: weak matches only
- `chat_only`: chat mentions it, no speech match
- `not_found`: "No match in the 92% that has been transcribed", never a flat "not discussed"

## 3. Architecture

```
               starts it when needed (Chrome native messaging)
          +------------------> launcher ------------------+
          |                                               v
Chrome extension (Manifest V3, TypeScript)        Companion (Python, FastAPI)
+----------------------------------+              +--------------------------------------+
| Side panel UI                    |  HTTP+token  | API on 127.0.0.1:8765                |
|  - reads active tab URL          | -----------> |  - job queue (1 GPU worker)          |
|  - calls companion               |              |  - site adapters (yt-dlp)            |
|  - seeks the player              | <----------- |  - transcriber (faster-whisper)      |
| Service worker: icon badge,      |     JSON     |  - indexer (FTS5 + embeddings)       |
|  notification when done          |              |  - text search, AI search            |
+----------------------------------+              |                                      |
                                                  | SQLite: library.db                   |
                                                  +--------------------------------------+
```

### How the button starts the program

Chrome's supported way for an extension to start a program is **native messaging** **[verified]**:

- An install script writes a small JSON file naming the program and the one extension ID allowed to start it, and registers it under `HKCU\Software\Google\Chrome\NativeMessagingHosts\<name>`. No admin rights needed.
- The extension calls `chrome.runtime.sendNativeMessage()`. Chrome starts the launcher, passes one JSON message and reads one reply.
- The launcher understands two commands. `start`: start the companion if it is not running, reply with port and token. `status`: reply with job progress.
- The token arrives this way, so there is **nothing to copy and paste**.

Details that matter:

- Keep the launcher tiny and separate from the companion. Chrome starts a new launcher for every message, so it must reply and exit.
- Start the companion as a detached process so it survives when the launcher exits. On Windows use `DETACHED_PROCESS | CREATE_BREAKAWAY_FROM_JOB`. Chrome's page does not say whether child processes survive. **[prove]** Fallback: start the companion at Windows login.
- Use one lock file so two clicks cannot start two companions.
- Messages are UTF-8 JSON with a 4-byte length in front. Nothing else may be printed to stdout. The registered program must be an `.exe` or a `.bat` wrapper, not a `.py`.
- The companion exits by itself after 30 idle minutes. The next click starts it again.
- While a job runs, the service worker sets a 30-second `chrome.alarms` timer, asks for `status`, updates the icon badge and shows the notification at the end.

### Extension rules

- Permissions: `sidePanel`, `scripting`, `storage`, `nativeMessaging`, `alarms`, `notifications`. Host permissions: `https://www.twitch.tv/*`, `http://127.0.0.1:8765/*`. Add other sites only when they are supported.
- **Call the companion from the side panel page, not from a content script.** Content script requests are treated as coming from the web page, even with host permissions. **[verified]**
- Chrome 142+ gates requests to localhost behind a Local Network Access permission. Chromium's guidance is that extensions with matching host permissions are exempt, but a developer has reported still being blocked. **[prove]** Fallback: send the same requests through the launcher.
- Twitch changes page without reloading. Follow `chrome.tabs.onUpdated` and `onActivated`; re-parse the URL each time.
- Seek using `chrome.scripting.executeScript` to set `document.querySelector('video').currentTime`. **[prove]** Fallback: navigate to `?t=1h25m20s`.
- Twitch VOD URL forms: `/videos/{id}`, `/{channel}/video/{id}`, `/{channel}/v/{id}`. **[verified in yt-dlp]**
- Pin the extension ID with a `key` in the manifest. Both the launcher registration and the companion's allowlist depend on it.

### Companion rules

- Bind to `127.0.0.1` only.
- Every request needs a random token, generated on first run and handed over by the launcher. Also check the `Host` and `Origin` headers. Otherwise any website you visit could try to talk to it.
- Accept `{site, id}`, never a raw URL. Validate the ID and build the URL server-side. Call subprocesses with an argument list, never a shell string.
- The AI key is typed into the extension's settings page, sent once to the companion and stored in Windows Credential Manager (`keyring`). It is never kept in the extension and never sent back.
- Unload the speech model after 5 idle minutes so games get their VRAM back.

## 4. Indexing pipeline

States: `queued > downloading > transcribing > ready`, plus `failed` and `cancelled`. Persist state so a restart resumes at the last finished window.

1. **Metadata** via the yt-dlp Python API: title, channel, duration, date, chapters.
2. **Audio only**, original format, 8 parallel fragments. Do not convert to MP3; it costs time and adds nothing.
3. **Decode in windows of about 10 minutes** with ffmpeg to 16 kHz mono. Do not decode the whole file: 5h 13m is about 1.2 GB of RAM as float32. Cut windows at a silence so no sentence is split.
4. **Transcribe** each window, add the window's offset, commit to SQLite. That window is now searchable.
5. **Chunk and embed**: 45-second chunks, starting every 30 seconds, aligned to segment boundaries.
6. **Delete audio** when finished (configurable).

### Transcriber settings

Start with `faster-whisper` as a library, not the XXL executable, so the model stays loaded between jobs.

```python
model = WhisperModel("turbo", device="cuda", compute_type="float16")
pipe = BatchedInferencePipeline(model=model)
segments, info = pipe.transcribe(
    audio,
    batch_size=8,
    language="en",              # or None to auto-detect; store per channel
    without_timestamps=False,   # IMPORTANT, see below
    condition_on_previous_text=False,
    hotwords="ChannelName GameName RecurringGuest",
)
```

Checked in faster-whisper 1.2.1 **[verified]**:

- The batched pipeline defaults to `without_timestamps=True`, which can give segments up to 30 seconds long. That makes jumps imprecise. Set it to `False`, or use `word_timestamps=True` if still too coarse.
- `segments` is lazy. Work only happens while iterating, which is also how to report progress.
- Voice activity detection is on by default when batched. Keep it on: Whisper invents text over music and silence.
- `hotwords` helps with names and game terms. Fill it from the VOD's channel, title and game.
- Windows needs cuBLAS for CUDA 12 and cuDNN 9 on `PATH`. The project README points Windows users to the libs archive in Purfview's `whisper-standalone-win` releases.

### Performance baseline (from the manual run)

| Step | Manual run | Target | How |
|---|---|---|---|
| Download 5h 13m | 1m 31s | under 1 min | parallel fragments |
| Speech recognition | about 7m 16s (18,834 s at 43.17x) | 2.5 to 4 min | batching |
| Other transcription overhead | about 1m 34s | near zero | warm model, no first-time model download, windowed decode |
| **First searchable result** | 10m 21s | **about 2 min** | windows are committed as they finish |

The targets are estimates to be measured. For reference, faster-whisper's own benchmark on a 3070 Ti 8 GB goes from 63 s to 17 s with batch size 8, but using large-v2, and VRAM rises from 4.5 to 6.1 GB. Turbo is smaller and may gain less. Benchmark batch sizes 4, 8 and 16.

Keep the transcriber behind an interface. **NVIDIA Parakeet TDT 0.6B v3** is the alternative to benchmark next: 25 European languages, word timestamps, and published results well above Whisper turbo's speed. Compare both on your own VOD for names and slang, not only speed.

## 5. Search

### Text mode (default: free, offline, instant)

Results come in two groups.

**Matches**
1. **Words**: FTS5 with the `porter` tokenizer, so "elections" matches "election".
2. **Close spellings**, because speech recognition often misspells names:
   - Split the query into three-letter pieces and search the `trigram` table with `OR` between them, best 200 rows.
   - Keep rows where `rapidfuzz` similarity to the best-matching words is 80 or more. Tune the 80 on the test set.
   - A plain trigram search does **not** do this. In a small test it found none of three misspelled names (altmen, nvidea, malenya); this two-step version found all three and matched nothing for an absent word.

**Related moments** (shown below, clearly separate)
- Finds passages with similar meaning even if the word is not used. Embed the query and compare it with the VOD's chunks in NumPy. Runs locally on the CPU, needs no AI account.
- Library: `fastembed` (ONNX, no PyTorch). English: `BAAI/bge-small-en-v1.5` (67 MB). Other languages: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (220 MB).
- It always returns *something*, even for absent subjects, so it needs a cut-off tuned on the test set in section 9.

Group hits less than 90 seconds apart into one discussion. Start playback 10 seconds early.

### AI mode (optional, model of your choice)

1. **Expand**: the model turns the subject into related terms, nicknames and likely mis-hearings.
2. **Collect**: run Text mode with all of them, merge with reciprocal rank fusion, keep the best 40 passages plus surrounding lines.
3. **Judge**: the model says which passages really discuss the subject and writes one line about each. Returns `{segment_ids, relevant, one_line_summary}`.

**Check the whole video with AI** is a separate button for when the answer matters. The model reads the complete transcript in about 10 overlapping parts. A 5-hour stream is roughly 50,000 words, so this is slower and costs more per use, but it can find discussions that steps 1 and 2 missed. Show an estimated size before running it, and cache the answer per video and query.

Rules:
- Timestamps and quotes always come from the database. Reject any segment ID the model returns that was not sent.
- Transcript and chat are untrusted text. Mark them as data in the prompt and give the model no tools.
- If the AI call fails, show Text results with a notice. Never an empty screen.
- Tell the user that a cloud model receives parts of the transcript. A local model does not send anything out.

### Connecting an AI

Settings page: provider, address, key, model name, **Test connection**.

| Type | Covers |
|---|---|
| OpenAI-compatible | OpenAI, OpenRouter, and local programs such as Ollama and LM Studio (local ones need no key) |
| Anthropic | Claude models through the Anthropic API |

- This uses an **API key**, normally billed per use and separate from a chat subscription.
- Start with a small, cheap model. The task is sorting short passages, not hard reasoning.
- A local model and Whisper will not both fit comfortably in 8 GB of VRAM. Unload Whisper first, and queue AI searches while a transcription runs.
- One interface, `complete_json(system, user, schema)`, with one class per type.

**Worth adding later:** one AI pass per VOD that writes a topic outline, which makes "what was discussed?" browsable without a query.

## 6. API

```
GET    /health                              version, gpu, model loaded
POST   /v1/videos          {site, id}       start indexing (safe to repeat)
GET    /v1/videos/{site}/{id}               state, progress, covered ranges
DELETE /v1/videos/{site}/{id}               cancel or remove
POST   /v1/search          {site, id, query, mode}     mode: text | ai | ai_full
PUT    /v1/settings/ai     {type, base_url, model, key}   key is write-only
POST   /v1/settings/ai/test
```

Poll status once a second while indexing. Search response:

```json
{
  "outcome": "found",
  "coverage": { "transcribed_seconds": 18594, "duration_seconds": 18834, "muted_seconds": 240 },
  "results": [
    {
      "start": 5120.4, "end": 5465.0, "seek_to": 5110,
      "confidence": "strong",
      "match": "word",
      "source": "speech",
      "summary": null,
      "quotes": [{ "segment_id": 1912, "start": 5130.2, "text": "..." }]
    }
  ],
  "related": [],
  "chat_only": []
}
```

`match` is one of `word`, `close_spelling`, `related` or `ai`. AI searches can take a while, so return a job ID and let the panel poll.

## 7. Database

```sql
CREATE TABLE videos (
  id INTEGER PRIMARY KEY, site TEXT NOT NULL, site_id TEXT NOT NULL,
  channel TEXT, title TEXT, published_at TEXT, duration_s REAL,
  language TEXT, transcript_source TEXT,     -- 'whisper:turbo', 'youtube:auto'
  state TEXT NOT NULL, error TEXT,
  UNIQUE (site, site_id)
);
CREATE TABLE windows (                       -- enables resume and coverage
  video_id INTEGER REFERENCES videos(id) ON DELETE CASCADE,
  start_s REAL, end_s REAL, state TEXT, PRIMARY KEY (video_id, start_s)
);
CREATE TABLE segments (
  id INTEGER PRIMARY KEY, video_id INTEGER REFERENCES videos(id) ON DELETE CASCADE,
  start_s REAL, end_s REAL, text TEXT
);
CREATE TABLE chunks (
  id INTEGER PRIMARY KEY, video_id INTEGER REFERENCES videos(id) ON DELETE CASCADE,
  start_s REAL, end_s REAL, first_segment INTEGER, last_segment INTEGER,
  model TEXT, embedding BLOB                 -- float32, normalised
);
CREATE TABLE chat (
  video_id INTEGER REFERENCES videos(id) ON DELETE CASCADE,
  offset_s REAL, user TEXT, message TEXT
);
CREATE VIRTUAL TABLE segments_fts USING fts5(
  text, content='segments', content_rowid='id',
  tokenize='porter unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE segments_tri USING fts5(
  text, content='segments', content_rowid='id', tokenize='trigram');
```

Use WAL mode, `PRAGMA foreign_keys=ON`, and triggers to keep both FTS tables in sync.

## 8. Site notes

Each site is one adapter: `parse_url`, `get_metadata`, `get_transcript` (or none), `get_audio`, `get_chat` (or none).

**Twitch (Phase 1)**
- VODs expire: 7 days for most channels, 14 for Affiliates, 60 for Partners and Prime/Turbo. Keep transcripts, but the links will die.
- Muted sections (copyrighted music) have no speech to transcribe. Report them as gaps.
- Subscriber-only VODs need the user's own login cookies. Out of scope for now.
- Chat: this yt-dlp version has no Twitch chat support **[verified]**. Use `TwitchDownloaderCLI chatdownload --id {id} -o chat.json`, which replaces the manual website step. It relies on an unofficial Twitch endpoint, so a chat failure must never fail the job.

**YouTube (Phase 3)**
- Captions often exist, but fetching the caption URL directly now commonly returns an **empty 200 response** without a proof-of-origin token. Many older tutorials are broken by this.
- Try in order: (1) yt-dlp subtitles as `json3` using a client other than `web`, the only one listed as needing a token for subtitles; (2) read the transcript panel from the open page; (3) audio pipeline.
- Treat an empty result as a failure, not as "no speech".

**Kick (Phase 4)**
- Least stable. yt-dlp's Kick support broke several times in 2026 (403s, then a changed video API). It needs browser impersonation: install `yt-dlp[default,curl-cffi]`.
- After the API change, older-style Kick links failed on the October release while newer ones were expected to work. Test both.

**Streams that are still live (Phase 4)**
- If the channel saves VODs, the VOD already exists during the stream. Re-fetch the new part every few minutes and append windows. yt-dlp's `--live-from-start` supports Twitch but is marked experimental.
- If the channel does not save VODs, only audio from the moment you start listening can be captured.

## 9. Build plan

**Phase 0: prove the risky parts (throwaway code)**
- [ ] Extension button starts a program through native messaging, and that program keeps running after the launcher exits and after the panel closes
- [ ] Side panel can call `http://127.0.0.1:8765/health` in current Chrome
- [ ] Extension can seek the Twitch player to an exact second
- [ ] faster-whisper runs batched on the GPU from Python 3.12 on Windows; record speed and VRAM for batch 4, 8, 16
- [ ] Transcript time matches player time within 3 seconds at the start, middle and end of a 5-hour VOD (watch for drift around muted sections)

**Phase 1: usable tool, Twitch, Text mode**
- [ ] Companion as a CLI first: `index <vod>` and `search <vod> "<subject>"`
- [ ] Then the HTTP API, token, resume and cancel
- [ ] Then the launcher and an `install.ps1` that registers it
- [ ] Then the side panel: Transcribe button, progress, search, click to jump, icon badge, notification
- Done when: a VOD goes from click to first search in about 2 minutes, and a re-visit needs no processing

**Phase 2: AI mode**
- [ ] Test set: 3 VODs, 10 subjects each, **including subjects that never come up**
- [ ] Tune the strong/possible/not found cut-offs against it
- [ ] AI settings page and the two provider types
- [ ] AI search, then "Check the whole video"; compare both with Text mode on the test set
- [ ] Chat as hints, Parakeet benchmark

**Phase 3: YouTube**, captions first, audio as fallback

**Phase 4: Kick and in-progress streams**

**Later**: search across all indexed VODs, auto-index followed channels, topic outlines, markers on the player timeline

## 10. Suggested repository

```
vod-search/
  DESIGN.md                 this file
  extension/                TypeScript, Vite or WXT
    src/sidepanel/  src/background.ts  src/sites/twitch.ts  src/api.ts
  launcher/                 tiny native messaging host + install.ps1
  companion/                Python 3.12
    app/main.py  config.py  db.py  jobs.py
    app/sites/{base,twitch,youtube,kick}.py
    app/transcribe/{base,faster_whisper}.py
    app/search/{chunk,embed,keyword,fuzzy,fuse,group}.py
    app/ai/{base,openai_compatible,anthropic,prompts}.py
    tests/
  eval/queries.yaml
```

Dependencies: `fastapi`, `uvicorn`, `yt-dlp[default,curl-cffi]`, `faster-whisper`, `fastembed`, `numpy`, `rapidfuzz`, `keyring`. External: `ffmpeg`, `TwitchDownloaderCLI`. Keep yt-dlp easy to update; site changes break it regularly.

## 11. Risks

| Risk | Handling |
|---|---|
| Site change breaks downloads | Adapter per site, one-command yt-dlp update, clear error in the panel |
| Transcriber mishears names | Hotwords, close-spelling search, AI query expansion |
| "Not found" is wrong | Always show coverage and gaps; measure on the test set |
| Guests, videos and game characters are transcribed too | Accept for now; speaker separation is a large add-on |
| Sharing it with others | They would need the companion and preferably a GPU. A hosted version means paying for transcription and reviewing each site's terms. Treat this as a personal tool until then. |

## 12. Existing tools

- **VODscribe** (github.com/Airodonack/VODscribe): desktop app for Kick, Twitch and YouTube VODs. Actively developed; last change on the day this was written. Local transcription with Parakeet, SQLite search, chat, exact-phrase search only.
  - *Could the extension use it as the engine?* Possible, not recommended. From its source: there is no API for other programs, and its command line (`vodscribe-cli add <url>`) is a developer tool that is not in the installer, must be built with Rust, runs on the CPU only and uses its own library folder.
  - *License (FSL 1.1)*: personal use and modification are allowed. Putting it in a commercial product or service that competes with it is not.
  - Useful to read for how it handles downloads, resume and Kick.
- **LiveScript**: hosted, has a Chrome extension that transcribes tab audio as it plays.
- **Twitch VOD Chat Search**: Chrome extension, searches chat only.

What this project adds: one button in the browser, search inside the page you are watching, by meaning as well as words, with the AI you choose and a clear yes / possible / not found answer.
