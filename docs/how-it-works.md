# How VOD Search works

An extension cannot download audio or use the graphics card. So there are two parts: the **panel** in Chrome, and a
**companion**, a small program on your PC that does the work. Chrome starts it when it is needed, and it stops when you
close Chrome (you can change that under Settings).

## The parts

```mermaid
flowchart LR
    subgraph chrome [Chrome]
        page["Video page<br>Twitch, YouTube, Kick"]
        panel["Side panel"]
        background["Background script<br>icon, notifications"]
    end
    subgraph pc [Your PC]
        launcher["Launcher<br>starts the companion"]
        companion["Companion<br>127.0.0.1:8765"]
        whisper["Whisper<br>speech to text"]
        localai["Local AI<br>optional"]
        library[("Library<br>SQLite")]
    end
    sites["Twitch, YouTube, Kick"]
    cloud["AI of another company<br>optional"]

    panel -- "jump to a moment" --> page
    panel -- "start, get the token" --> launcher
    background -- "how far is it?" --> launcher
    launcher --> companion
    panel -- "transcribe, search" --> companion
    companion -- "audio, captions, chat" --> sites
    companion --> whisper
    companion --> localai
    companion --> library
    companion -. "only if you set it up" .-> cloud
```

| Part | What it does | Where |
|---|---|---|
| Side panel | Everything you see. Knows which video is open and moves the player | [extension/](../extension) |
| Launcher | Chrome starts it for each message. It starts the companion, replies and ends | [launcher/](../launcher) |
| Companion | Downloads, transcribes, searches and keeps the library. Closes when Chrome is closed, and after 30 minutes without use | [companion/](../companion) |
| Whisper | Runs in its own process, so the graphics memory is free again when the queue is empty | [companion/app/transcribe/](../companion/app/transcribe) |

## From a video to a transcript

```mermaid
flowchart TD
    start(["You press Transcribe"]) --> queue["Wait in the queue<br>one video at a time"]
    queue --> about["Ask the site for the title, length and date"]
    about --> captions{"YouTube video<br>with captions?"}
    captions -- yes --> read["Save the captions"] --> ready(["Ready, within seconds"])
    captions -- no --> audio["Get only the audio"]
    audio --> cut["Take the next 10 minutes,<br>cut at a quiet moment"]
    cut --> whisper["Whisper turns it into text<br>with a time for every word"]
    whisper --> save["Save it in the library.<br>This part can be searched now"]
    save --> more{"More to come?"}
    more -- yes --> cut
    more -- no --> done(["Ready. The audio is deleted"])
```

Because every part is saved as soon as it is done, you can search before the video is finished, and it continues where
it was after Stop or a restart.

On an RTX 3060 Ti, 5 hours of video take about 4 minutes, with the download. Captions take seconds.

**Live streams** go the same way through the unfinished VOD. *Get the newest part* fetches only what is new.
*Automatic transcription* does that every few minutes, until the stream ends or you close its tab.

## Searching

```mermaid
flowchart TD
    question(["Your subject"]) --> how{"By words<br>or by meaning?"}
    how -- "by words" --> words["The words themselves,<br>also as election / elections"]
    words --> close["Close spellings:<br>names are often misheard"]
    close --> group["Put matches close together<br>into one place"]
    group --> result
    how -- "by meaning" --> known{"Asked before?"}
    known -- yes --> result
    known -- no --> expand["The AI thinks of related words"]
    expand --> collect["Collect the most likely passages:<br>words, similar meaning, chat"]
    collect --> judge["The AI reads them and gives<br>the numbers of the lines that are about it"]
    judge --> check["Look those lines up in the library.<br>Unknown numbers are thrown away"]
    check --> result(["Places to jump to, with quotes"])
```

- **Times and quotes always come from the library**, never from the AI. It can only point to lines it was given.
- **The answer says how much was searched**: "No match in the 92% that has been transcribed", never "not discussed".
- **Chat is a hint, not proof.** It helps the AI to find passages. What only viewers wrote is in a separate list.
- **Nothing is read twice.** Answers are kept for each video, question and AI, so a search over a whole week only reads the
  videos that this AI has not read for that question. Of a live stream that has grown, it only reads the new part.
- *Check the whole video with AI* reads the whole transcript instead of the likely parts: slower, but it misses less.
- *Search all* does the same for many videos, one after the other, and shows results as they are found.

## Auto sync

```mermaid
flowchart TD
    look(["Every 30 minutes"]) --> new{"New finished video of a<br>channel you switched on?"}
    new -- no --> look
    new -- yes --> list["It joins the waiting list"]
    list --> card{"Does it have captions?<br>Those need no graphics card"}
    card -- yes --> done
    card -- no --> away{"Are you away?<br>No mouse or keyboard for 10 minutes,<br>nothing full-screen"}
    away -- no --> wait["Wait, or press Sync now"] --> away
    away -- yes --> run["Transcribe it"]
    run --> back{"Are you back?"}
    back -- "yes: free the graphics card<br>within about a second" --> wait
    back -- no --> done(["Transcribed, in your library"])
```

What you ask for yourself always goes first. The video that auto sync was working on continues afterwards.
A live stream is picked up after it has ended.

## Why it is safe to run

```mermaid
sequenceDiagram
    participant P as Side panel
    participant L as Launcher
    participant C as Companion
    P->>L: start
    Note over P,L: Chrome only lets this extension do that
    L->>C: start, if it is not running
    L-->>P: port and secret token
    P->>C: request with the token
    C->>C: check the token, Host and Origin
    C-->>P: answer
```

- The companion only listens on `127.0.0.1`, so nothing outside your PC can reach it. A website that tries does not have the token.
- It accepts a platform and a video ID, never an address, and builds the address itself.
- Transcripts and chat are treated as untrusted text. The AI has no tools, so a sentence in a video cannot make it do anything.
- API keys are in Windows Credential Manager. The companion never gives them back.

## What is stored

Everything is in `%LOCALAPPDATA%\vod-search`:

| File | What |
|---|---|
| `library.db` | Videos, transcripts, chat without names of viewers, your channels, answers of the AI |
| `settings.json`, `ai.json` | Your settings, without keys |
| `models`, `local-ai`, `chat` | Downloaded models and tools |
| `audio` | Only while it is needed, unless you switch on **Keep audio** |
| `companion.log`, `token.txt` | The log, and the token between the panel and the companion |
