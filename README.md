# voxprompt

**English** · [Deutsch](README.de.md)

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-blue.svg)](https://www.python.org/)
[![macOS 13+](https://img.shields.io/badge/macOS-13%2B-black.svg)](https://www.apple.com/macos/)

Local push-to-talk dictation tool for macOS. German-primary with English
code-switching: local speech recognition (NVIDIA Parakeet, via parakeet-mlx) and local LLM post-processing
that decides by itself whether a dictation is text to clean up or a prompt for an AI.

## Install

You need a Mac with Apple Silicon (M1 or newer), macOS 13 or later, about 10 GB of free disk space and
preferably 16 GB RAM. There are no prebuilt downloads on GitHub: build the app yourself (a few commands),
or use a DMG someone gave you.

### Build it yourself

1. Install [Homebrew](https://brew.sh) if you do not have it, then uv: `brew install uv`
2. Get the code and build the app (uv fetches Python and all libraries by itself):

   ```bash
   git clone https://github.com/MainzelMennchen/voxprompt.git
   cd voxprompt
   ./scripts/build_app.sh
   ```

3. Move `dist/voxprompt.app` into the Applications folder: `cp -R dist/voxprompt.app /Applications/`
4. Open voxprompt and continue with [First steps](#first-steps).

### From a DMG

1. Open the DMG and drag **voxprompt.app** into the Applications folder.
2. Open voxprompt. The app is not notarized by Apple, so macOS blocks it the first time. Close the message, go to
   *System Settings → Privacy & Security*, scroll down and click **Open Anyway** next to "voxprompt".
3. Continue with [First steps](#first-steps).

### First steps

1. **Load the models:** on first launch the app downloads its models by itself (just under 8 GB, once). The
   progress is shown in the menu bar; wait for "Models Ready".
2. **Grant permissions** for voxprompt under *System Settings → Privacy & Security*: Microphone, Input Monitoring
   and Accessibility ([what they are for](#macos-permissions-required-otherwise-nothing-happens)).
   Then quit voxprompt in the menu bar and open it again.
3. **Dictate:** click into a text field, hold the **right option key (⌥)**, speak, let go. The result appears in
   a small window; **↩** pastes it.

The microphone icon in the menu bar holds the menu: language (DE/EN), custom words, start at login, **Quit**.

## Push-to-talk

Default key: **right option key (right ⌥ / `<alt_r>`)**. Hold to record,
release to stop. The menu bar icon and the notch show the status (ready, recording, processing).
Key and behavior (`hold`/`toggle`) are configurable in [config.toml](config.toml) under
`[hotkeys]`.

After releasing, the recording is transcribed (Parakeet, detects German and English by itself), post-processed
depending on the mode, and the result is placed **on the clipboard**. Then the review window
appears (↩ pastes, see below); without it, paste with ⌘V (or via auto-paste).

> On the **first** run, voxprompt downloads the speech recognition model
> `mlx-community/parakeet-tdt-0.6b-v3` (~2.5 GB) from Hugging Face into its own model folder
> (see below). This takes a few minutes once. The model is set in [config.toml](config.toml)
> (`[transcription] model`).

### macOS permissions (required, otherwise nothing happens)

On the first run macOS does not always ask by itself. Grant the permissions manually under
*System Settings → Privacy & Security*:

- **Input Monitoring:** for the global push-to-talk key (pynput).
  Without this, the console reports "This process is not trusted!" and the key
  does not fire.
- **Microphone:** for recording (otherwise the app only records silence).
- **Accessibility:** for pasting (simulating ⌘V) and for editing (reading the selected
  text).

You must grant these to the app that starts it: **voxprompt** for the built app, your terminal when running
from source (as a service: see the note under "Run as a service"). Restart the app after granting.

## Run from source (development)

```bash
uv run --directory packaging voxprompt   # with the settings and models of the distributed app
uv run voxprompt                         # with config.toml in the project folder
```

The `config.toml` in the project folder is the author's development config. It points to model folders on the
author's Mac, so adjust the paths first (`cleanup_model`, `prompt_model`, `[laya] model_dir`) or use the first command.

## Build the .app (py2app)

```bash
./scripts/build_app.sh        # -> dist/voxprompt.app (~360 MB, without models)
```

The `.app` is self-contained (its own Python + all native MLX libs) and needs neither a
uv environment nor a running server; it uses the `inprocess` backend. It downloads models
on first launch. A double-click starts the menu bar app. If the keychain holds a self-signed certificate named
"voxprompt Lokal", `build_app.sh` signs with it, so macOS permissions survive new builds (otherwise
ad hoc, and permissions must be granted again after every build). Signing and notarization for
distribution to other Macs are still missing.

### Distributable DMG

```bash
brew install create-dmg     # once
./scripts/make_dmg.sh        # -> dist/voxprompt.dmg (drag-to-Applications)
```

Open the DMG, **drag voxprompt.app into the Applications folder**, done. (Note: create-dmg
drives the Finder via AppleScript for the window layout; on an `AppleEvent timed out`
just run the script again.)

## Replace the app icon

The bundled `assets/icon.png` is only a **placeholder**. Just put your own icon (1024×1024 PNG)
at `assets/icon.png` and regenerate:

```bash
./scripts/make_icons.sh   # rebuilds assets/voxprompt.icns + menu bar template
```

The menu bar icon is a monochrome **template** (adapts to a light/dark menu bar);
the app icon (`.icns`) goes into the `.app` bundle at build time.

**Notch indicator:** since the menu bar is hidden in full-screen apps (e.g. Terminal),
voxprompt also shows its status at the notch, using the same symbols. It expands
briefly when you press the key ("Aufnahme"), then shows the duration, three pulsing dots
while processing and finally a check mark with "Text bereit · ⌘V". Pressing ⌘V (or auto-paste)
retracts it. Without a notch it appears at the top center. Turn it off with
`[output] notch = false`. Preview without dictating: `uv run python scripts/notch_demo.py`.

## First launch: downloading models

On the very first launch, voxprompt downloads the required models (speech recognition, Laya and,
with `inprocess`, the language model with its adapters; just under 8 GB together) from Hugging Face. A dialog
explains this, progress appears as `⬇ %` in the menu bar icon, and afterwards a
notification says "Models ready". The app launch itself stays fast: the models are loaded
**lazily** into memory on the first dictation and unloaded again after 10 minutes without a
dictation (`[memory] unload_after_minutes`).

The models live in the app's own folder, `~/Library/Application Support/voxprompt/Modelle`
(one subfolder per model and commit). To remove them, delete that folder after quitting
the app; it reloads them on the next launch.

- **Already in the Hugging Face cache?** Files that are already in `~/.cache/huggingface`
  with the same checksum are taken over as an APFS clone: no download, no extra disk space,
  no dialog. The Hugging Face cache is only read, never changed.
- **Interrupted download:** continues where it stopped, also after a restart of the app;
  if the connection hangs, voxprompt retries automatically (`↓ % ⏸` in the menu bar).
- **Integrity:** every file is checked against its checksum; a model only counts as
  installed when all files are verified.
- **Shutdown, crash, power loss:** files only get their final name once verified and
  written to disk, the "installed" marker comes last. After a restart voxprompt simply
  continues; if an installed model fails to load, it re-checks the checksums and repairs
  only the damaged files.
- **Fixed model versions:** the bundled config pins each model to a commit
  (`org/name@commit`), so an app version always uses the model it was tested with.

## LLM backend: endpoint vs. inprocess

`[llm] llm_backend` in [config.toml](config.toml):
- **`endpoint`** (default, development): HTTP against a local MLX server
  (`llm_endpoint`). Can start the server automatically (see below).
- **`inprocess`** (for the distributable app): loads the model via `mlx_lm` directly into the
  process. **No server, no port** needed. The model is loaded on first use
  and unloaded again when idle. Editing and the separate prompt adapter (adapter swap) only work here.

With `endpoint` for prompt mode, set `prompt_adapter = ""` and choose `system_prompts` to match the server's model.

## Start/stop the LLM server automatically

With `[llm] manage_server = true` (off by default), voxprompt starts the local
LLM server itself on launch and shuts it down again on exit (the loaded model is
unloaded in the process). The start command is in `[llm] server_command` ({host}/{port} come
from `llm_endpoint`). If a server is already running at `llm_endpoint` on launch (e.g. started
manually), it is **adopted and not** stopped on exit.

So this is enough:

```bash
uv run voxprompt          # also starts the mlx_lm.server
# … dictate …
# Quit in the menu (or Ctrl-C / kill the process) -> server is stopped, model unloaded
```

Server log: `/tmp/voxprompt-mlx.log`.

> Note: If you run voxprompt as an always-on **LaunchAgent** (see below), the
> server is effectively always on (KeepAlive restarts the app after Quit). The automatic
> stop on exit mainly matters in standalone operation (`uv run voxprompt`). For pure
> on-demand operation, unload the LaunchAgent.

## Run as a service (LaunchAgent, autostart at login)

The built app starts by itself via the menu item **Start at Login**. For development
(`uv run`) there is another way: voxprompt runs as a **LaunchAgent** (not as a system LaunchDaemon; a menu bar app
with global hotkeys needs the logged-in GUI session). This way it starts automatically at
login, is restarted after a crash/exit, and survives logout/login and reboot.

```bash
# 1) copy the plist into the LaunchAgents folder
cp ~/dev/voxprompt/scripts/com.erik.voxprompt.plist ~/Library/LaunchAgents/

# 2) load it (starts the app immediately; RunAtLoad=true)
launchctl load ~/Library/LaunchAgents/com.erik.voxprompt.plist

# status / logs
launchctl list | grep voxprompt
tail -f /tmp/voxprompt.err.log   # incl. the pynput permission message

# stop / unload (needed, because KeepAlive otherwise restarts it)
launchctl unload ~/Library/LaunchAgents/com.erik.voxprompt.plist

# After a plist change: first unload, then load
```

**Important, permissions for the service:** Microphone, Input Monitoring and (for
auto-paste) Accessibility must be granted to the process that now starts; that is
no longer your terminal, but the Python process started via launchd
(`…/voxprompt/.venv/bin/python3`). macOS asks on the first keypress/first microphone access;
if not, add the entries manually under *System Settings → Privacy & Security*
(list via "+" and the Python path). After granting, run
`launchctl unload`/`load` once.

> KeepAlive=true means: "Quit" in the menu immediately restarts the service. To really exit,
> use `launchctl unload`. Adjust the paths in the plist (uv at `~/.local/bin/uv`,
> project `~/dev/voxprompt`) if you move the project.

## Status

Built strictly step by step, **all 8 steps done** (scaffold → audio/hotkey →
STT+clipboard → LLM client → mode 2 → mode 3+switching → hardening → LaunchAgent).
Recording → transcription (Parakeet) → mode post-processing via the local LLM →
clipboard/auto-paste, with VAD, hallucination guard and error notifications. Added since:
Laya (mode decision), Parakeet instead of Whisper, notch indicator, review window with live text,
custom words and editing. With the `endpoint` backend the server must be running
(`[llm] llm_endpoint` in [config.toml](config.toml)); the built app does everything in-process.

### Auto-paste (optional)

`[output] auto_paste = true` in [config.toml](config.toml) pastes the result right after
copying via ⌘V into the focused field. Additionally needs the macOS permission
**Accessibility** for the starting process.

### Review window and live text

While you speak, the notch expands and shows the last words recognized so far (`[output] live_text`).
Parakeet recognizes the last 20 seconds about every 0.7 s on the side; this is display only, the result
is recognized again from the whole recording as before.

After every dictation a small review window appears below the notch (`[output] review`). The result is
already in the clipboard. **↩** pastes the (corrected) version into the app you dictated into,
**⇧↩** starts a new line, **esc** closes it and leaves the original in the clipboard (⌘V). A new recording
closes an open window like esc. If you changed a name, the window offers it as a custom word below
("Claude", "DeepSeek"); checked words go into the list on ↩. Words that look like names (DeepSeek, E4B, MLX)
are checked by default, ordinary words are not. With the dictation log on, the corrected version is saved
as correct (`type: review`), for the next training round. If Laya picked the wrong mode, **⌘K** (or the
button at the bottom right) regenerates the dictation in the other mode ("As prompt" or "Clean up only") right
in the window. With the log on, this is saved as a correction for Laya (`type: correction`, `via: review`).
Nothing is watched outside the window.
Pasting with ↩ needs the **Accessibility** permission, like auto-paste; without it the text stays in the clipboard.

## Personal settings

The built app reads its config from the bundle; changes there would be gone after the
next build. Put your own settings in `~/Library/Application Support/voxprompt/config.toml`
instead. It only needs what should differ and is laid over the app config at startup
(also for `uv run`). It survives every build and update and never goes into the repo.
If it is broken, the app says so and uses the app config.

Example: turn on the dictation log (off in the distributed app) for yourself:

```toml
[logging]
dictation_log = "~/voxprompt_data/dictations.jsonl"
save_audio = true   # recordings as WAV in ~/voxprompt_data/audio/
```

## Custom words

Names and technical terms that speech recognition often gets wrong ("Deep Seq", "Cloud" for Claude)
go into your own list: the **Custom Words …** menu item opens a small window, one word per line. It saves
automatically as you type, and the next dictation uses the new list. The list is the plain text file
`~/Library/Application Support/voxprompt/Fachwoerter.txt`.

- Speech recognition knows the list: once Parakeet starts writing a listed word, it prefers to finish it
  ("DeepSeag" → DeepSeek, "Cloed" → Claude). Like Handy's engine (transcribe.cpp), only the choice between word
  pieces is biased, never whether something is written at all, and the first piece gets no bonus, so listed
  words do not appear in silence or inside ordinary words. It costs no time.
- Nearly identical spellings are fixed right after transcription ("Deepseq" → DeepSeek,
  "Open Router" → OpenRouter), modelled on Handy but stricter: ordinary words like "Cloud" stay.
- The language model receives the listed words that may occur in the dictation and decides from context whether "Cloud" means Claude.
  E4B is trained for this from V3c2 on (prompt sets `e4b-v3c` and `e4b-v4`).

Turn it off or tune it in the `[glossary]` section of the config (`enabled`, `speech_recognition`, `fuzzy`, `threshold`, `file`).

## Modes

There is nothing to choose: for every dictation a small classifier (Laya) decides from
the text, the app in front (e.g. Mail, Slack, Cursor, claude.ai) and the language which
of the two results you get:

| Result | what it does |
|--------|--------------|
| **Cleaned** | clean up the transcript (punctuation, filler words, correct English spelling) |
| **Prompt** | turn a spoken thought-dump into a ready-to-use prompt: the task first, then background and requirements (does NOT answer it) |

The notification shows which one was chosen. If the classifier is not available,
every dictation is cleaned up. The menu only offers the language (DE/EN, also via
⌃⌥D / ⌃⌥E, configurable in [config.toml](config.toml) under `[hotkeys]`). It applies
to dictation and interface: with EN, the menu, notifications, dialogs and the notch
indicator are in English too.

**Check for Updates …** says honestly what is going on: new version, up to date, no
version published yet, or no connection. The app never replaces itself. Self-built apps
check the newest version tag (`v0.3.0`) in this repo; a new version then means "rebuild
with `git pull` and `scripts/build_app.sh`". There are deliberately no prebuilt downloads on
GitHub. For a signed build, `[updates] feed_url` points to a small JSON file
(`{"version": "0.3.0", "url": "https://…"}`), which takes precedence.

### Edit: rewrite selected text

Select text, **hold the right ⌘ key on its own**, say what should happen ("make this more formal",
"shorten it to two sentences", "turn this into bullet points", "translate this into German") and let
go. The rewritten text goes to the review window (or the clipboard); ↩ or ⌘V replaces the selection.
Shortcuts with the right ⌘ (⌘C, ⌘V …) stay shortcuts: recording only starts after the key has been
held on its own for 0.35 s. If nothing is selected, a notification says so.

Behind it is a separate LoRA adapter for the same language model (`4bit/edit_adapter` in
`MainzelMennchen/voxprompt-e4b`); prompt mode has its own as well (`4bit/prompt_adapter`). The app only swaps the adapter weights inside the loaded model
(~1 ms); no second model is loaded. The selection comes from Accessibility, or via ⌘C in apps that do not
report it (browsers, Word, Electron apps). Terminal programs that handle the mouse themselves (Claude
Code in fullscreen, herdr, tmux) copy what you select; voxprompt then takes that copy if it is less than
a minute old. There, the result is pasted at the cursor and does not replace the old text. Configure with `[hotkeys] edit_key` and `edit_hold_seconds`; turn it off with
`edit_key = ""`.

Two more shortcuts help improve the models with real use:

- **⌃⌥K** – wrong decision: redo the last dictation in the other mode (Cleaned ↔ Prompt).
- **⌃⌥F** – the last result was bad: mark it for the next training round.

With `[logging] dictation_log` set, every dictation (transcript, target app, decision,
result, timings) plus corrections and marks is written to a local JSONL file, optionally
with the audio. It never leaves the machine; `scripts/dictation_report.py` summarizes it.
The distributed app ships with this log switched off.

## Requirements

- Mac with Apple Silicon (MLX), macOS 13 or later, 16 GB RAM recommended
- To build it yourself: Python 3.12, [uv](https://docs.astral.sh/uv/)
- Only for the `endpoint` backend: a local OpenAI-compatible LLM server, e.g.
  `uv run mlx_lm.server --model <model> --port 8080`

## License

© 2026 Erik ([github.com/MainzelMennchen](https://github.com/MainzelMennchen)).

The source code is licensed under the **GNU General Public License v3.0**
([GPL-3.0-only](https://www.gnu.org/licenses/gpl-3.0)). See [LICENSE](LICENSE).

In short: you may use, study, modify and redistribute voxprompt, also
commercially. If you distribute it or a modified version, you must do so under
the same license and publish the source code.

**Name and logo:** the GPL covers the code only. The name "VoxPrompt" and the app
icon are not licensed for use by forks; please publish modified versions under
a different name and icon.

**Third-party code:** `src/voxprompt/laya.py` contains code ported from
[Laya](https://github.com/NandhaKishorM/laya) by Convai Innovations, licensed under the
Apache License 2.0 ([LICENSES/Apache-2.0.txt](LICENSES/Apache-2.0.txt)). The licenses of all
libraries bundled with the app are shown in the app menu under "Lizenzen …".

**Models:** the models are downloaded separately and have their own licenses.
The VoxPrompt models (the fine-tuned Gemma 4 E4B and the Laya decision model)
and their training data are licensed under
[CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/): you may
use, study and fine-tune them further, but not commercially, and derived models
must keep the same license. Commercial licenses on request. The base models keep their
original licenses. Speech recognition uses [NVIDIA Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) by NVIDIA, licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), in the MLX conversion by mlx-community.

**Additional permission for app users:** using the VoxPrompt models inside the official
VoxPrompt app, or inside a non-commercial fork of it, is allowed for any purpose, including
at work (for example dictating business emails or prompts). This does not allow selling the
models, sublicensing them, or building them into other commercial products or services.
