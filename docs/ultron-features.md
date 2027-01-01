# New ARIA capabilities: feature guide

This guide covers the capabilities added in the "desktop assistant" upgrade. For each one you'll find what it does, how to use it, any setup it needs, how approval works, and its limits.

**Approval tiers**
- **Tier 0:** read-only. Runs straight away.
- **Tier 1:** a small change that can be undone. Runs straight away, and you can say "undo that".
- **Tier 2:** shows an approval card. You confirm by voice ("yes") or with the button.
- **Tier 3:** a high-impact action. It always asks first, and the card explains what will happen.

Tools that run inside background tasks and routines never approve themselves. Any tier 2 or tier 3 step there waits for you.

> **About the reference project.** ULTRON (licensed CC BY-NC 4.0) was used only as a list of feature ideas. ARIA has its own design and its own code. No code, prompts, text or assets were copied from it.

---

## 1. PC control

### Apps and windows
- **What it does:** opens apps, lists running apps, closes apps, and moves, minimises, snaps or focuses windows.
- **Try:** "open Spotify", "what's running?", "close Notepad", "minimise everything", "snap Chrome to the left", "undo that".
- **Tiers:**
  - `apps.open` and `windows.control`: tier 1. Window moves can be undone.
  - `apps.running` and `windows.list`: tier 0.
  - `apps.close`: tier 2. The card reads "Close X (like clicking its X — unsaved work will prompt)".
- **Limits:**
  - Windows only.
  - ARIA refuses to close itself. If a name matches ARIA's own process best (for example "close python"), it declines rather than closing something else.
  - Window titles are treated as untrusted text.

### Volume and media
- **What it does:** sets the system volume and mute, controls media (play/pause, next, previous), and tells you what's playing.
- **Try:** "volume 30", "mute", "next track", "what's playing?". "Play some music" goes to YouTube (see section 5), not to play/pause.
- **Setup (optional):**
  - Install `pycaw` (the `winaudio` extra) for exact volume levels.
  - Install `winsdk` to have media actions confirmed and to read the now-playing info.
- **Tiers:** `system.volume` and `media.control` are tier 1 (volume can be undone). `media.now_playing` is tier 0.
- **Limits:** without pycaw, ARIA steps the volume with volume keys and can't read the mute state. So "unmute" while you're already unmuted can mute instead, and the reply says it couldn't confirm. Without winsdk, media replies say "sent, unverified".

### Power, display and theme
- **What it does:**
  - Brightness, light/dark theme and network status.
  - Lock or sign out (`system.session`).
  - Sleep, shut down or restart, with a cancel option.
- **Try:** "brightness 60", "switch to dark mode", "am I online?", "lock the PC", "shut down in 10 minutes", "cancel the shutdown".
- **Tiers:**
  - Brightness, theme and session: tier 1.
  - `network.status`: tier 0.
  - `system.sleep` and `system.power`: tier 3, always confirmed.
  - `system.power_cancel`: tier 1.
- **Limits:**
  - Brightness works only on built-in or DDC-capable screens. Otherwise ARIA says it's unsupported.
  - Lock, display-off and sleep run 1.5 s after ARIA replies. If one of them fails, the failure only goes to the log.
  - The real Windows calls have not yet been tried on a live machine.

### PC health
- **What it does:** shows CPU, RAM, disk, battery, network rates, top apps and GPU (when available). It can also alert you when a level crosses a limit.
- **Try:** "how's my PC doing?". In the UI it's the Host metrics panel on the Deck and Ambient screens.
- **Setup:**
  - Install `psutil` (the `host` extra) for network rates and top apps.
  - Turn alerts on in **Settings → Notifications → PC-health alerts**. They are off by default. There you can also set the CPU, RAM, disk (`hostDiskAlertPct`) and battery limits (battery default 15 %).
- **Tier:** `system.health` is tier 0.

### Global push-to-talk hotkey
- **What it does:** a key chord that works anywhere in Windows and talks to ARIA while you hold it.
- **Where:** **Settings → General → Push-to-talk hotkey**.
- **Limits:** works only on the machine running the server. Any signed-in user can change it (fine in single-user mode).

---

## 2. Files and folders

### Everyday file actions
- **What it does:** find, list, read, copy, move, rename, create folders, open folders, and send files to the Recycle Bin. Each change is journalled so it can be undone.
- **Try:** "find my tax PDF", "move report.docx to Documents", "rename draft.txt to final.txt", "put the old screenshots in the bin", "undo that".
- **Tiers:**
  - Find, list and read: tier 0.
  - Copy and create folder: tier 1.
  - Move, rename, trash and write: tier 2.
  - Bulk trash and delete: tier 3.
  - `files.undo` is tier 1. If you've edited the file since, it stops and offers `files.undo_force` (tier 2), which warns that your later edits will be lost.
- **UI:** a "File changes" result card with an **Undo** button and a diff.
- **Limits:**
  - Your main folders (home, Desktop, Documents, Downloads and so on) can't be moved, renamed or trashed.
  - Folder copies skip shortcuts and junctions.
  - Recycle Bin calls have only been tested with mocks.

### File intelligence
- **What it does:** reads and summarises PDFs, Word, Excel and PowerPoint files, CSVs and images, and gives folder statistics with charts.
- **Try:** "what's in budget.xlsx?", "summarise this PDF", "what's taking up space in Downloads?".
- **Setup (optional):** the `docs` extra (python-docx, openpyxl, python-pptx). Without it, ARIA uses a built-in Office reader, and creating xlsx/docx files fails with a clear error.
- **Tier:** `files.inspect` and `files.stats` are tier 0.
- **Limits:**
  - Very large or malformed Office files are refused.
  - Long documents are indexed for search under the file's name, so two files with the same name share one index entry.

### File transforms and organising
- **What it does:**
  - Converts images and tables (resize, CSV↔XLSX, to PDF and so on).
  - Zips, unzips and lists archives.
  - Plans and then applies a tidy-up of a messy folder, which can be undone.
- **Try:** "convert these PNGs to JPG", "zip the project folder", "what's in this zip?", "organise my Downloads", "undo the organise".
- **Tiers:**
  - Convert and archive: tier 1. New files can be removed with "undo that".
  - `folders.organize_plan`: tier 0 (preview only).
  - `folders.organize_apply` and `folders.undo_organize`: tier 2.
- **Limits:** archives with unsafe names (`..`, CON, NUL, trailing dots) are refused. Extraction is capped at 2 GB, and an organise run at 2,000 files.

### Code edit and run
- **What it does:** applies a precise patch to a code or text file (you'll see the diff first) and runs a script file.
- **Try:** "change the port in config.py to 9000", "run build.py".
- **Tiers:** `files.patch`, `code.run` and `code.run_file` are tier 2. The approval card shows the diff.
- **Limits:** the diff is computed when ARIA asks for approval. If the file changes before you approve, the patch is checked again but not re-shown.

---

## 3. Background work

### Background tasks and the deep-research pipeline
- **What it does:** long jobs run in the background while you keep talking:
  - agent tasks;
  - deep web research with a cited report (`research_web`);
  - research on internal documents.
- **Try:** "research the best budget e-bikes in India and give me a report", "how's that task going?", "pause / stop / steer it to focus on battery range", "show me the result".
- **UI:** the task drawer, which has a research report view with numbered sources.
- **Tiers:**
  - `tasks.list`, `tasks.status` and `tasks.result`: tier 0.
  - `tasks.control` and `tasks.schedule`: tier 1.
- **Safety:** unattended tasks that can read the web can't also auto-read your local files. Approval-gated steps wait for you.
- **Config:** `ARIA_TASKS_MAX_PARALLEL` (default 2).

### Scheduled tasks
- **What it does:** starts a background task at a set time or on a repeat.
- **Try:** "every Monday at 9 research AI news and give me a summary".
- **UI:** the Scheduled tasks list on the Deck and Ambient screens, with a Cancel button.
- **Limits:** only known task kinds are accepted (`research`, `ticket_analysis`, `agent`, `research_web`).

### Routines
- **What it does:** named automations that run on a schedule, when you start ARIA, or when you've been idle. Each one can say a line, ask ARIA something, or add to your brief.
- **Try:** "every weekday at 8 tell me my calendar", "when I start up, read me the weather", "run my morning routine now".
- **UI:** **Skills → Automations**.
- **Tiers:** `routines.list` is tier 0. Create, update, delete and run-now are tier 1.
- **Limits:**
  - If no one is listening when a spoken routine fires, it goes into the brief instead.
  - Monthly or windowed rules made by voice can be edited in the UI, but the schedule picker can't show them.

### Reminders with repeats
- **What it does:** one-off or repeating reminders and timers, with snooze, list, update and cancel.
- **Try:** "remind me to take my pills every day at 9 pm", "snooze that 10 minutes", "what reminders do I have?", "cancel the gym reminder".
- **UI:** desktop notifications appear when the tab is hidden. Turn them on with the button in **Settings → Notifications**.
- **Tiers:** list is tier 0. Set, update, snooze and cancel are tier 1.

### Topic watchers
- **What it does:** keeps an eye on a news topic and tells you when new stories appear.
- **Try:** "watch for news about the RBI interest rate", "what am I watching?", "stop watching that".
- **UI:** topic badges on watchers in the Deck and in Settings.
- **Tiers:** create and delete are tier 1. List is tier 0.
- **Limits:** checks every 60 minutes at the most often (6 hours by default). A watcher created while offline only starts tracking on its next check.

---

## 4. Proactive assistant and memory

### Daily brief and check-ins
- **What it does:**
  - Plays an automatic daily brief when you first open ARIA. It includes a "Missed while away" section.
  - Gives gentle check-ins after you've been idle. These respect quiet hours and a daily limit.
- **Try:** "quiet hours from 11 pm to 7 am" (`prefs.quiet_hours`, tier 1).
- **Settings:** **Settings → Notifications → Brief & check-ins**, plus the proactive and daily-cap switches.
- **Limits:** the browser doesn't yet tell the server whether the ARIA tab is visible, so check-ins rely on idle time only.

### Memory and profile
- **What it does:**
  - Remembers facts about you automatically.
  - Lets you see what it knows and forget items.
  - Gives a short recap of your last session.
- **Try:** "remember that my sister's name is Priya", "what do you know about me?", "forget that".
- **UI:**
  - The "last session" chip on the welcome screen.
  - The memory overview card.
  - Memory import/export (import is capped at 5,000 rows).
- **Tiers:** remember and recall are tier 0. `memory.forget` is tier 1, and the confirmation says what will be forgotten.
- **Cost note:** the default extractor (`ARIA_MEMORY_EXTRACTOR=hybrid`) makes an extra Claude call about every 3 turns. Set it to `rule` to avoid that.

---

## 5. Web, video and context

### Quick web answers
- **Try:** "who won the match last night?" (`web.answer`, tier 0). For anything longer, ask for a research task.

### YouTube play and video summaries
- **What it does:** plays a YouTube video, gives video details, and summarises a video from its captions. It remembers the last video it played, so "summarise that" works.
- **Try:** "play lo-fi beats on YouTube", "summarise this video", "summarise https://youtu.be/…".
- **Setup:**
  - `YOUTUBE_API_KEY` is optional and gives better search and details.
  - The `youtube` extra (youtube-transcript-api) is needed for transcripts.
- **Tiers:** `media.youtube` is tier 1. Info and summary are tier 0.
- **Limits:**
  - Only works on videos that have captions.
  - Instructions hidden in captions are removed and flagged.
  - "Read aloud" on the summary card reads the outline, not the full summary.

### Clipboard, screen and camera
- **What it does:**
  - Reads and writes the clipboard, and can suggest clipboard actions.
  - Takes a screenshot so ARIA can see your screen.
  - Lets ARIA look through your camera.
- **Try:**
  - "what's on my clipboard?", "copy that to the clipboard".
  - "look at my screen".
  - Say "look at this" to open the camera, or use the camera and screen buttons in the composer.
- **Settings:** clipboard suggestions can be switched off in **Settings → Privacy**.
- **Tiers:** clipboard read and write are tier 1 (a write can be undone). `screen.capture` is tier 2 and always asks.
- **Limits:**
  - Screen capture needs Pillow.
  - Blur boxes may be offset on mixed-DPI multi-monitor setups.
  - OpenAI-compatible models that can't see images get a text note in place of the image.

---

## 6. Voice and speech

- **Speech language:** in **Settings → General → Language**. Replies in Hindi, Tamil and other scripts use a matching voice, both on the server and in the browser. The default voice is still the female Gemini "Aoede", with the female Piper "Jenny" as fallback.
- **Pronunciation:** say "pronounce Nguyen as 'win'" (`speech.set_pronunciation`, tier 0), or use **Settings → General → Pronunciation**.
- **Audio devices:** pick your mic and speaker in **Settings → General → Audio devices**. Live voice uses them and follows the speaker if it's unplugged and plugged back in.
- **Live voice resumption:** if the Gemini Live connection drops, ARIA resumes the session and shows "Reconnecting voice…". If it can't resume, it falls back to classic voice.
- **Echo guard:** ARIA stops talking only when it hears real user speech, not its own echo.
- **Latency waterfall:** **Settings → Usage** shows how long each stage of a voice reply took.
- **Limits:** resumption and failover have only been tested with simulated connections, not the real Gemini service.

---

## 7. AI provider choice and failover

- **What it does:**
  - Lets you pick a model provider from presets (Ollama, LM Studio, Groq, OpenRouter, custom and others), with a **Test** button.
  - Sets up a failover ladder: if the main Claude model is busy or failing, ARIA tries a faster model, then your fallbacks.
  - Caps how many tool rounds one turn can use, then wraps up with a summary.
- **Where:** **Settings → Your AI key** (provider picker and ladder).
- **Keys:** `ARIA_LLM_PRESET`, `ARIA_LLM_API_KEY`, `ARIA_LLM_BASE_URL`, `ARIA_LLM_MODEL`, `ARIA_LLM_FALLBACKS`, `ARIA_LLM_FALLBACK_MODEL`, `ARIA_LLM_STRIP_REASONING`, `ARIA_LLM_MAX_TOOL_ROUNDS` (default 6). All are documented in `.env.example`.
- **Safety:** a saved key is never sent to a different host. Switching to a new endpoint clears the old key.

---

## Optional installs summary

| Extra | Packages | Unlocks |
|---|---|---|
| `host` | psutil | network rates and top apps in PC health |
| `winaudio` | pycaw (+ winsdk) | exact volume and mute; confirmed media control and now-playing info |
| `docs` | python-docx, openpyxl, python-pptx | full Office reading, and xlsx/docx output |
| `youtube` | youtube-transcript-api | video summaries |

Install one with `pip install -e ".[host,winaudio,docs,youtube]"` inside `services/orchestrator/.venv`.

## Known gaps

- The browser doesn't yet send a "tab visible" signal to the server for check-ins.
- Voice-intent classification doesn't use the shared one-shot helper yet. The browser also ignores the `route` hint it returns.
- Undo for "watchers.create" made by voice isn't available (delete the watcher instead).
- Windows host actions (power, brightness, Recycle Bin, screen capture) are tested with mocks only.
