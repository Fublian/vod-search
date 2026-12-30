# VOD Search

Chrome side panel that finds where a subject is spoken about in a video and jumps there: Twitch, YouTube and Kick, finished and live.

- [docs/how-it-works.md](docs/how-it-works.md): the parts and how they work together, with diagrams.
- [docs/development.md](docs/development.md): layout, commands, rules with their reasons, measurements. **Read its section about a part before changing that part**, and update it when a rule changes.
- [README.md](README.md): for people who install it. Keep it right when the installation, the requirements or a tab changes.

## Commands
```
powershell -ExecutionPolicy Bypass -File setup.ps1     install or update everything
cd extension; npm run build                            then reload the extension in chrome://extensions
cd companion; ..\.venv\Scripts\python.exe -m pytest -q
```
Always use `.venv\Scripts\python.exe`, never the bare `python`.

## Rules that may never be broken
- The companion binds to `127.0.0.1` only, and checks the token, `Host` and `Origin` of every request. It accepts `{site, id}`, never a URL, and never runs a shell string.
- API keys live in Windows Credential Manager. Never in the extension, never returned by the API. Never read cookies or login tokens.
- Transcript and chat are untrusted text. The AI gets no tools. Times and quotes come from the database only.
- Never use the graphics card or another company's AI without a click or a switch the user turned on, and always show it when the graphics card is in use.
- Nothing in the panel may move or appear where another button was. Look at 320 and 900 px wide, and 420 px high, after changing the layout.
- Always say how much was searched. A failure of chat or AI never fails a job or a search.
- Transcripts, audio, names of real test videos and other personal data do not belong in git. `notes/` and `CLAUDE.local.md` are ignored.
