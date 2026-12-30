# VOD Search

A Chrome side panel that finds where something is talked about in a video, and jumps there.
It works on **Twitch**, **YouTube** and **Kick**, for finished videos and for live streams.

![The panel: search in one video, the transcript, and a search in all videos](docs/panel.png)

- **Search what was said**, by words or by meaning (AI), and click a result to jump to that moment.
- **Read along** in a transcript that follows the video. Click a line to go there, or download it as subtitles (`.srt`).
- **Search all your videos at once**, by channel and period: "who talked about the new patch in the last two days?"
- **Auto sync** the channels you choose: their new videos are transcribed while Chrome is open and you are away from the PC.

Speech is turned into text on your own PC. There is no account and no server.
How it all fits together: [docs/how-it-works.md](docs/how-it-works.md).

## What you need

| | |
|---|---|
| Windows 11, 64-bit | Windows 10 may work but was not tested. Mac and Linux do not |
| Google Chrome 116 or newer | |
| An NVIDIA graphics card | Transcribing uses about 3 GB of its memory. Tested on an RTX 3060 Ti with 8 GB. Without one, only YouTube videos with captions work |
| About 5 GB of disk space | 3 GB more for the optional local AI |
| [Git](https://git-scm.com), [Python](https://www.python.org) 3.12 or 3.13, [Node.js](https://nodejs.org), [ffmpeg](https://ffmpeg.org) | See step 1 |

## Install

1. **Get the programs it needs.** Skip what you already have. In PowerShell:

   ```powershell
   winget install Git.Git
   winget install Python.Python.3.13
   winget install OpenJS.NodeJS.LTS
   winget install Gyan.FFmpeg
   ```

   Then **restart Chrome** and open a new PowerShell window, so both can find them.

2. **Download VOD Search and set it up.** Choose a folder where it can stay:

   ```powershell
   git clone https://github.com/Fublian/vod-search.git
   cd vod-search
   powershell -ExecutionPolicy Bypass -File setup.ps1
   ```

   This says what is missing, if anything. The first time it downloads about 2 GB.

3. **Add it to Chrome.** Open `chrome://extensions`, switch on **Developer mode** (top right), press **Load unpacked**
   and choose the `extension` folder inside `vod-search`.

4. **Try it.** Open a video on Twitch, YouTube or Kick, click the VOD Search icon and press **Transcribe**.
   The first time, the speech model is downloaded too (1.6 GB).

## Using it

| You want to | Do this |
|---|---|
| Find something in this video | **Transcribe**, then the **Search** tab. You can search as soon as the first part is done |
| Search by meaning | Choose an AI under **Settings > AI search**. See below |
| Search a stream that is still live | Open the channel, press **Transcribe**, and later **Get the newest part**. Or switch on **Automatic transcription** |
| Search all videos | **Videos > Search all** |
| Have new videos transcribed for you | **Videos > Channels**: add channels and switch on the ones you want |
| Keep a transcript | **Transcript > Download** |

A live stream on Twitch or Kick can only be searched when the channel saves its VODs.

Downloaded transcripts are named so that a folder full of them sorts by channel and date:

```
channel_date_platform_video-id_what.srt

northwindplays_2026-12-29_twitch_2000000001_full.srt
northwindplays_2026-12-29_twitch_2000000001_filter-patch.srt      only the lines with "patch"
quietquarry_2026-12-30_kick_01a2c288-28e8-..._to-01h05m39s.srt    transcribed up to there
```

### Which AI?

AI search is optional. Searching by words always works without it.

| | Cost | Where your transcript goes |
|---|---|---|
| **Local AI** (Qwen3.5 4B, 2.8 GB download) | Free. Uses about 4 GB of graphics memory, only while it searches | It stays on your PC |
| **OpenAI, Anthropic, Google and others**, with your own API key | You pay that company for each search | Parts of it are sent to that company |

## Privacy

- Transcripts, settings and models stay on your PC, in `%LOCALAPPDATA%\vod-search`. The speech model is in `%USERPROFILE%\.cache\huggingface`.
- An API key is kept in Windows Credential Manager, never in the extension.
- Nothing is sent to an AI company unless you set one up and start a search with it.
- The background program only listens to your own PC, and only answers the extension.
- Importing the channels you follow reads the names from the page. Your login is never read.

## Update

```powershell
git pull
powershell -ExecutionPolicy Bypass -File setup.ps1
```

Then press the reload arrow of VOD Search in `chrome://extensions`, and close and open the panel.

## If something does not work

| Problem | Try this |
|---|---|
| A download fails, though it worked before | Run `setup.ps1` again. Sites change often, and this gets the newest version of yt-dlp |
| "The companion did not start" | Run `setup.ps1` again, also after moving the folder. The reason is in `%LOCALAPPDATA%\vod-search\companion.log` |
| Transcribing says ffmpeg cannot be found | Restart Chrome: it only sees programs that were installed before it started |
| "Transcribing needs an NVIDIA graphics card" | Update the driver of the card |
| Out of memory while transcribing | **Settings > Transcribing**: set the batch size to 4 |
| Is anything still running? | It stops within seconds after you close Chrome, unless you switched on **Settings > Background program > Keep working when Chrome is closed**. In Task Manager it is called `python.exe` |
| No notifications | Turn on Google Chrome in Windows Settings > System > Notifications |

## Uninstall

1. Remove VOD Search in `chrome://extensions`.
2. Run `powershell -ExecutionPolicy Bypass -File launcher\uninstall.ps1`.
3. Delete the `vod-search` folder, and `%LOCALAPPDATA%\vod-search` if you do not want to keep the transcripts.
4. If you entered an API key: remove the entries with `vod-search` in Windows Credential Manager.

## For developers

[docs/development.md](docs/development.md) has the project layout, the commands, the rules and what was measured.

Built with [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [yt-dlp](https://github.com/yt-dlp/yt-dlp),
[llama.cpp](https://github.com/ggml-org/llama.cpp), [fastembed](https://github.com/qdrant/fastembed) and
[TwitchDownloader](https://github.com/lay295/TwitchDownloader). Logos from [Simple Icons](https://simpleicons.org).
Twitch, YouTube and Kick are trademarks of their owners; this project is not connected to them.

## Licence

[MIT](LICENSE). The programs and models that `setup.ps1` and the panel download have their own licences.
