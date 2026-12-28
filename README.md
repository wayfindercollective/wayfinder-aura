# Wayfinder Aura

**Press a key. Speak. Your words appear at your cursor.**

Wayfinder Aura is local-first voice dictation for **Steam Deck and Linux**, and
it runs on **Windows and macOS** too. Transcription runs on your own machine
with whisper.cpp, offline by default. On a Steam Deck, map a back button and
dictate in Game Mode or on the desktop; on any PC, press a key. Text lands in
whatever app has focus.

- **Steam Deck and Linux** are the production release. On KDE Plasma Wayland
  (GNOME 45+ is expected to work but is not yet verified) Aura types through the
  desktop's RemoteDesktop portal after a one-time approval, so native Wayland
  windows work too; X11 sessions and SteamOS Game Mode use xdotool (see
  Troubleshooting).
- **Windows** is a public release ([download](#windows)). The installer is not
  code-signed yet.
- **macOS** is a public release for Apple Silicon Macs on macOS 14 or later
  ([download](#macos)). It is signed and notarized by Apple.

Download for every platform at
**[wayfindercollective.io/aura/download](https://wayfindercollective.io/aura/download)**,
and read more at **[wayfindercollective.io/aura](https://wayfindercollective.io/aura)**.

In local mode your voice never leaves your computer; optional local cleanup,
Ultra GPU acceleration, and cloud backends are available when you choose them.

Contributors should follow the
[platform development contract](docs/PLATFORM-DEVELOPMENT.md) so platform work
does not regress the Linux app.

![Wayfinder Aura UI](assets/icon.png)

## Why Wayfinder Aura

- **Local by default.** Out of the box, speech-to-text runs locally — no audio
  uploads. Optional cleanup also runs locally when enabled. Cloud backends
  (OpenAI/Groq/Anthropic) are opt-in and off by default. The app
  fetches the model catalog at launch, checks GitHub for a new version once a
  day, and contacts the activation server for a license. Beta builds send crash
  reports unless you turn them off. [PRIVACY.md](PRIVACY.md) lists every
  connection.
- **Reliable where it counts.** Free runs the broadly compatible Base model on
  CPU. Ultra unlocks Vulkan acceleration on supported AMD, Intel, and NVIDIA
  systems plus additional, more accurate speech models.
- **Writes like you, only cleaner.** Free removes the "um"s and doubled small
  words. Ultra adds cleanup models that tidy punctuation and match a tone, from
  boardroom-professional to commit-message-dev.
- **Made for Linux, including the weird parts.** Targets Wayland and X11, KDE
  and GNOME, desktop PCs and Steam Deck workflows. On AppImage and source
  installs, a single-key shortcut (such as F3) pauses while a game is registered
  with GameMode, so it cannot collide with an in-game bind; with Gamer mode on,
  a Ctrl/Alt shortcut such as the default keeps working. The Flatpak cannot see
  GameMode.

## Features

| | |
|---|---|
| 🎙️ **Hotkey dictation** | Right Option on macOS (tap, or hold to talk), Right Alt on Windows, Ctrl+Alt+Space on Linux (configurable); text lands at your cursor |
| 🔒 **100% local pipeline** | whisper.cpp transcription plus optional llama.cpp cleanup, both on-device |
| ⚡ **GPU acceleration (Ultra)** | Vulkan on AMD/Intel/NVIDIA with per-machine CPU fallback |
| 🎨 **Writing styles (Ultra)** | Normal, Email, Text, Coding — cycle with Ctrl+Alt+Enter |
| 🎮 **Game-aware** | Single-key hotkeys pause while a GameMode game is registered (Lutris/Steam; AppImage and source installs); Gamer mode keeps Ctrl/Alt shortcuts working |
| 🖥️ **Glassmorphic overlay** | Always-visible recording status, designed for Wayland |
| 🎧 **Smart mic handling** | Picker shows exactly the mics your OS sees; selections survive device renumbering |
| 🕹️ **Steam Deck workflow** | Trigger dictation from a back button with the bundled host helper |
| 📋 **Flexible output** | Typed at your cursor at the speed you choose |

## Free vs Ultra

The free tier is a focused, usable local dictation experience — not a timed or
watermarked demo. Ultra adds speed, model choice, long-form tools, and styles.

| | Free | Ultra (one-time: **$29.99 until 30 June 2027**, then $60) |
|---|---|---|
| Base/Base.en transcription on CPU | ✅ | ✅ |
| GPU acceleration (Vulkan) | — | ✅ |
| Additional speech models | — | ✅ |
| Local minimal cleanup | ✅ | ✅ |
| Larger cleanup models | — | ✅ |
| Status overlay & tray | ✅ | ✅ |
| Large models (medium, large-v3-turbo) — GPU-accelerated too | — | ✅ |
| Faster-Whisper backend (CTranslate2) | — | ✅ |
| Cloud transcription (Groq / OpenAI, your keys) | — | ✅ |
| Long dictations processed in chunks while you talk | — | ✅ |
| Writing styles | — | ✅ |
| Custom vocabulary | — | ✅ |
| Audio preprocessing | ✅ | ✅ |

Ultra is a one-time purchase — no subscription, ever. It costs **$29.99 until
30 June 2027, then $60 from 1 July 2027**. Hit **Get Ultra** in the app, enter your license key, done.
Keys activate online. Ultra then works offline for a limited time, and Aura
renews the license when it can reach the activation server.

## Install

Every download, for each platform and for both channels, is on
**[wayfindercollective.io/aura/download](https://wayfindercollective.io/aura/download)**.
**Stable** is the default. **Beta** builds are newer, released as often as
daily, and may have bugs. Beta builds send crash reports unless you turn them
off. To switch channels, turn on **Show advanced settings**, then open Settings →
Updates & Diagnostics → Update channel. All builds are also on the
[Releases page](https://github.com/wayfindercollective/wayfinder-aura/releases)
(betas are marked Pre-release).

### Linux: download (recommended)

**[⬇ Download the latest AppImage](https://github.com/wayfindercollective/wayfinder-aura/releases/latest)** — one file with the CPU and GPU (Vulkan, Ultra) speech engines and wtype bundled. On X11 sessions, install xdotool from your distribution (the AppImage does not include it).

1. Download `Wayfinder_Aura-*-x86_64.AppImage` from the link above.
2. Make it executable: right-click → **Properties** → check **"Executable as
   Program"** (or `chmod +x Wayfinder_Aura-*.AppImage`).
3. Run it. On first launch it **adds itself to your applications menu** with an
   icon and walks you through a quick tour, whose first step downloads the free
   Base speech model (about 150 MB; the AppImage carries none). Then press
   **Ctrl+Alt+Space** and start talking.
4. On a Wayland desktop the shortcut reads your keyboard directly, so add
   yourself to the `input` group once: `sudo usermod -aG input $USER`, then log
   out and back in. Bazzite and Silverblue need a longer command; Aura shows the
   right one for your system, ready to copy. X11 sessions need nothing extra. The desktop also asks once
   whether Aura may type into every app (KDE: Remote Control); allow it.

Works on Linux distributions from 2022 onward — Ubuntu 22.04+, Debian 12+,
Fedora 35+, Bazzite, and the Steam Deck. Wayland and X11. The processor needs
AVX2: Intel Core since 2013 and AMD Ryzen have it, many Celeron and Pentium
chips don't. Each release also carries a Flatpak bundle
(`io.wayfindercollective.WayfinderAura.flatpak`). For the beta, pick the newest Pre-release on the
[Releases page](https://github.com/wayfindercollective/wayfinder-aura/releases).

### Flatpak (GitHub release bundle)

Each release also carries `io.wayfindercollective.WayfinderAura.flatpak`, which
bundles the Base speech model. Flatpak itself must be installed first (Fedora,
Bazzite, Mint and SteamOS have it; Ubuntu/Debian: `sudo apt install flatpak`,
Arch: `sudo pacman -S flatpak`, openSUSE: `sudo zypper in flatpak`, then log
out and in once). Then:

```bash
flatpak install --user --bundle ./io.wayfindercollective.WayfinderAura.flatpak
```

Flatpak fetches the KDE runtime from Flathub, offering to add the Flathub remote if it
is missing. KDE Discover, GNOME Software and Warehouse also open the file. The
desktop asks once for the global shortcut and once whether Aura may type into
every app; allow both. On desktops whose portal has no global shortcuts (GNOME
before 48, Sway), bind a keyboard shortcut in your desktop settings to
`flatpak run io.wayfindercollective.WayfinderAura --toggle`.

### Flathub (coming soon)

One-click install from KDE Discover / GNOME Software is on the way. Until
then, the AppImage above is the fastest path. (Developers can build the
Flatpak locally from `flatpak/io.wayfindercollective.WayfinderAura.yml` with
`flatpak-builder`.)

<a id="macos-public-preview"></a>

### macOS

**[⬇ Download for Mac](https://wayfindercollective.io/aura/download/mac)**
(always the newest signed Stable DMG) ·
**[Beta for Mac](https://wayfindercollective.io/aura/download/mac?channel=beta)**:
`Wayfinder_Aura-*-macOS-arm64.dmg`, for Apple Silicon Macs on macOS 14 or
later. It is signed with Developer ID and notarized by Apple, so it opens
without warnings. (The "latest AppImage" link above is the Linux app.)

1. Open the DMG, drag **Wayfinder Aura** into **Applications**, then launch
   that copy.
2. The setup checklist walks through Microphone, Accessibility and Input
   Monitoring, and downloads the Base speech model. After you allow Input
   Monitoring, macOS needs a relaunch; the app has a button for it. If Input
   Monitoring doesn't list Aura, click **+** and pick
   `/Applications/Wayfinder Aura.app`.
3. Tap **Right Option** to start and stop dictating, or hold it to talk while
   it's held. **Fn+Enter** cycles the Ultra styles. Both can be changed in
   Settings.

An Ultra key works on Mac, Windows and Linux: paste it under License at the bottom of Settings and press Activate.

### Windows

**[⬇ Download for Windows](https://github.com/wayfindercollective/wayfinder-aura/releases)**:
`WayfinderAura-Setup-<version>.exe` on the newest release. For Windows 10 and
11 on x64. It installs for your user only, without administrator rights.

1. Run the installer. It isn't code-signed yet, so SmartScreen says "Windows
   protected your PC": click **More info → Run anyway**.
2. Tap **Right Alt** (Alt Gr) to start and stop dictating, or hold it while you
   talk. You can change it in Settings.
3. Updates install from inside the app (turn on **Show advanced settings**, then
   Settings → Updates & Diagnostics).

Building the installer yourself: see
[packaging/windows/README.md](packaging/windows/README.md).

### From source

```bash
# System deps (Fedora shown; see INSTALL-UBUNTU.md for Debian/Ubuntu).
# Bazzite/Silverblue/Kinoite: rpm-ostree install python3-tkinter, then reboot
# (or use the Flatpak); Arch: pacman -S tk; openSUSE: zypper install python3-tk.
sudo dnf install python3-tkinter

# whisper.cpp
git clone https://github.com/ggerganov/whisper.cpp ~/whisper.cpp
cd ~/whisper.cpp && cmake -B build -DGGML_VULKAN=ON && cmake --build build -j
./models/download-ggml-model.sh base.en

# Wayfinder Aura
git clone https://github.com/wayfindercollective/wayfinder-aura.git
cd wayfinder-aura
pip install -r requirements.txt
python main.py
```

## Quick start

1. Launch Wayfinder Aura. It puts an icon in your system tray. On Linux, closing
   the window quits Aura, so minimize it instead.
2. Press **Ctrl+Alt+Space**, speak, press **Ctrl+Alt+Space** again. To discard a
   recording instead, press **Shift+Esc** (in the Flatpak it is a desktop
   shortcut you can rebind; AppImage and source installs also take a bare
   **Esc**); nothing is typed.
3. Your transcript is typed at the cursor. The default Normal style removes
   um/uh and doubled small words instantly, with no model.
4. With Ultra, press **Ctrl+Alt+Enter** to cycle output styles (Normal →
   Email → Text → Coding).

First run walks you through model download, microphone selection, and — where
your system allows it — sets up the background typing service with one click,
no terminal needed. The defaults (base.en + auto-detected mic) work well on
most machines. You can change the hotkeys in Settings; in the Flatpak, change
them in your desktop's keyboard shortcut settings.

### Dictation defaults and safety

- **Cleanup starts on Normal for new installs.** Normal removes um/uh and
  doubled small words instantly, with no model, so it adds no wait. Existing
  installs retain their saved cleanup choice.
- **Ultra Chunk Processing defaults to Auto.** Recordings under 30 seconds stay
  one-shot; longer recordings are chunked and fully assembled before cleanup,
  injection, or Auto-Enter. Free remains one-shot. Off and On remain available.
- **Auto press Enter starts off.** Turning it on submits after text injection,
  which can send chat messages, terminal commands, or AI prompts immediately.
  Keep it off anywhere you need to review dictated text before submission.

## Output styles (Ultra)

Normal needs no model. The other styles use a language model on your own
computer. Qwen3 4B (a 2.5 GB download) runs all of them; the smaller Qwen 3.5 2B
runs Email, Text and Coding:

- **Normal** — instantly removes um/uh and doubled small words, no model needed.
- **Email** — greeting, paragraphs, lists and sign-off laid out for you, in your
  own words.
- **Text** — short and casual, slang kept, no period at the end.
- **Coding** — for talking to an AI coding assistant: file names, paths, flags and
  identifiers written as you would type them ("dash dash force" becomes
  `--force`).

The **Caricature** switch turns whichever style you picked into a parody of
itself. It needs Qwen3 4B or a cloud model.

## Steam Deck

Wayfinder Aura runs on SteamOS with a CPU-tuned build that avoids the APU's
instruction-set pitfalls. Bind a back button (R4 works great) to toggle
dictation from Game Mode.

For a fresh Deck, use the GitHub Flatpak plus the rootless host-helper
installer from Desktop Mode:

```bash
git clone https://github.com/wayfindercollective/wayfinder-aura.git
cd wayfinder-aura
./scripts/steamdeck/install-steamdeck.sh
```

It downloads/installs the latest release Flatpak if needed and enables the
controller trigger and Desktop/Game Mode lifecycle. It never unlocks the
SteamOS root filesystem or installs pacman/Python packages. Afterwards, bind
R4 (or another back/custom button) to **Right Joystick Click** in Steam's
Desktop Layout. Dictation in Game Mode is off until you turn it on: turn on
**Show advanced settings**, then Settings → Recording Indicator → Game Mode
dictation. Game Mode uses per-game controller layouts, so repeat that
assignment in each game or apply a reusable layout template. The game may also
receive its normal right-stick-click action. See
[`scripts/steamdeck/README.md`](scripts/steamdeck/README.md) for Game Mode and
update options.

## Configuration

Settings live in the app. Linux stores them at
`~/.config/wayfinder-aura/config.json` (Flatpak:
`~/.var/app/io.wayfindercollective.WayfinderAura/config/wayfinder-aura/config.json`);
macOS uses `~/Library/Application Support/wayfinder-aura/config.json`.

| Setting | Default | Description |
|---------|---------|-------------|
| `hotkey_key` + `hotkey_modifiers` | Right Option on macOS; Right Alt on Windows; Ctrl+Alt+Space on Linux | Recording toggle |
| `style_toggle_key` + `style_toggle_modifiers` | Fn+Enter on macOS; Ctrl+Alt+Enter elsewhere | Style cycle |
| `audio_device` / `audio_device_name` | auto | Microphone (saved by name — index-proof) |
| `typing_speed` | instant | instant, fast, normal, slow, very_slow |
| `post_processing_enabled` | true | Normal cleanup (instant um/uh removal, no model); styles use the local cleanup model; existing installs keep their saved choice |
| `collapse_whisper_repetitions` | true | Remove near-duplicate recognition loops; can be switched off without disabling other cleanup |
| `raw_transcription` | false | Bypass Aura's text cleanup, substitutions and post-processing; duplicated words at overlapping chunk seams are joined automatically |
| `chunked_mode` | Auto for Ultra; Off for Free | Under 30s stays one-shot in Auto; Off and On are selectable |
| `press_enter_after_dictation` | false | Automatically submits after injection; review terminal/AI text before enabling |
| `ui_scale` | Auto: matches your display on first run | 0.7–2.5, or Ctrl +/- in app |
| `start_minimized` | false | Start hidden when enabled |

## Troubleshooting

- **"No audio detected" after recording** — your mic is muted or the wrong
  input device is selected. Pick yours in Settings → Microphone, or choose
  "Auto-detect".
- **Hotkey does nothing on Wayland** — Flatpak installs register hotkeys
  through the GlobalShortcuts portal: approve the shortcut prompt from your
  desktop, or bind it in System Settings → Shortcuts. From-source and
  AppImage installs don't use the portal — they read input devices directly
  (evdev), so see the input-devices item below instead.
- **Text doesn't appear in native Wayland apps** — on KDE Plasma (GNOME 45+ is
  expected to work, not yet verified) Aura types through the desktop's
  RemoteDesktop portal. Approve the remote-control prompt (the activity log
  says "Your desktop is asking whether Aura may type in every app"); if you
  declined, Aura says so and turns **Settings → Hotkey & System → Type into every app**
  off (turn on **Show advanced settings** to see it); turn it back on to be asked again. Text goes to whatever window has keyboard focus. X11 sessions
  and SteamOS Game Mode use xdotool; `ydotool` and `wtype` are only fallbacks
  for AppImage and from-source installs when the portal is unavailable.
- **"No input devices found" (AppImage and from-source installs)** —
  run the command Aura shows on the Dictate tab (on most systems
  `sudo usermod -aG input $USER`), then log out and back in. This is for the
  hotkey listener (evdev), not for typing.
- **UI too small on 4K** — Ctrl+Plus, or turn on **Show advanced settings** and open
  Settings → Hotkey & System → UI scale.

## For developers

- Run: `python main.py` · Test: `python3 -m pytest tests/ -v`
- Architecture and contribution notes: [ARCHITECTURE.md](ARCHITECTURE.md)
- macOS app/DMG build: [packaging/macos/README.md](packaging/macos/README.md)
- Windows installer build: [packaging/windows/README.md](packaging/windows/README.md)
- Packaging and store submission: [SHIPPING.md](SHIPPING.md) and
  [flatpak/BUILDING.md](flatpak/BUILDING.md)

## License

Wayfinder Aura is **source-available** under the
[Elastic License 2.0](LICENSE). In short: you're free to use, read, and build
the software; you may not remove or circumvent the license-key functionality,
or resell it as a hosted service. Ultra features support continued
development.

## Credits

- [whisper.cpp](https://github.com/ggerganov/whisper.cpp) — speech recognition
- [Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) by NVIDIA, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), converted to GGML and quantized by [ggml-org](https://huggingface.co/ggml-org/parakeet-GGUF): the optional Parakeet v3 speech model
- [llama.cpp](https://github.com/ggerganov/llama.cpp) — local LLM inference
- [CustomTkinter](https://github.com/TomSchimansky/CustomTkinter) — UI toolkit
- UI design inspired by Wayfinder OS
