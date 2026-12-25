# Support

Thanks for using Wayfinder Aura. This page explains how to get help, what to
try first, and exactly what to include when you report a bug.

## Where to file issues

Bug reports and feature requests go to the GitHub issue tracker:

**<https://github.com/wayfindercollective/wayfinder-aura/issues>**

Please search existing issues first — your question may already be answered.

## Ultra activation and device slots

One Ultra key supports up to five activated devices. **Remove from this
device** removes the license from that computer and asks the license server to
free its slot; Aura then says whether the slot was freed. If it wasn't, or Aura
reports `activation_limit` after replacing or reinstalling a computer, email **support@wayfindercoaching.net** from the address
used for the purchase and include only the last four characters of the key.
Never post your purchase email or full license key in a public GitHub issue.
Support verifies ownership before any slot-recovery action.

License responses have these meanings:

- `activation_limit`: all device slots are currently in use; contact support as
  described above.
- `revoked`: Ultra access has been disabled for that key; contact support if
  this is unexpected.
- `refunded`: the refunded license is no longer active.
- `offline`: Aura could not reach the license server. An existing verified
  license continues during its offline grace window; a new activation requires
  a connection.
- Invalid or not-found key: check the key exactly as delivered, then contact
  support if it is still rejected.

## What to include in a bug report

A good report gets a fast fix. Please include:

1. What you did, what you expected, and what actually happened.
2. Your platform: Linux distro + desktop (KDE/GNOME), **Steam Deck**
   (Desktop Mode vs Game Mode), macOS version + Mac model, or Windows version.
3. How you installed it: DMG, Windows installer, Flatpak bundle, AppImage,
   Flathub, or from source.
4. The relevant **logs** (below).

### Logs to attach

**All installs — the app's own diagnostic log:**

```
~/.cache/wayfinder-aura/activity.log
```

In the Flatpak the log (and the config) live inside the app's own folder under
`~/.var/app/`; every other `~/.cache/wayfinder-aura/` path on this page moves
there too:

```
~/.var/app/io.wayfindercollective.WayfinderAura/cache/wayfinder-aura/activity.log
~/.var/app/io.wayfindercollective.WayfinderAura/config/wayfinder-aura/config.json
```

On macOS the log is:

```
~/Library/Caches/wayfinder-aura/activity.log
```

On Windows the log is:

```
%USERPROFILE%\.cache\wayfinder-aura\activity.log
```

> Note: this log may contain snippets of your transcribed text. Skim it and
> redact anything private before attaching it to a public issue.

**Steam Deck (systemd user services)** — the host-side services log here:

```
# The dictation app itself
journalctl --user -u wayfinder-aura.service --no-pager -n 200

# The host-side trigger daemon (back button / side-grid keys)
$XDG_RUNTIME_DIR/wayfinder-aura-logs/wayfinder-trigger.log

# The Game Mode / Desktop Mode lifecycle supervisor
$XDG_RUNTIME_DIR/wayfinder-aura-logs/wayfinder-mode-supervisor.log
```

The app service also mirrors stdout/stderr to `$XDG_RUNTIME_DIR/wayfinder-aura-logs/wfa-stdout.log` and
`$XDG_RUNTIME_DIR/wayfinder-aura-logs/wfa-stderr.log`, which are worth attaching if the app crashes on launch.

To grab the trigger/supervisor logs and the recent journal in one shot:

```sh
journalctl --user -u wayfinder-aura.service --no-pager -n 200 > ~/wfa-journal.txt
cp $XDG_RUNTIME_DIR/wayfinder-aura-logs/wayfinder-trigger.log $XDG_RUNTIME_DIR/wayfinder-aura-logs/wayfinder-mode-supervisor.log ~/  2>/dev/null
```

## Troubleshooting checklist

Try these before filing an issue — they cover the most common problems.

### "No audio detected" after recording

- Your mic is muted, or the wrong input device is selected.
- Open **Settings → Microphone** and pick your microphone, or choose
  **Auto-detect**.
- The app stores your mic **by name**, so it survives PipeWire device
  renumbering. If you recently changed audio hardware, re-select it.

### "This computer's processor can't run Aura's speech engine"

The AppImage and the Flatpak need a processor with AVX2. Intel Core since 2013
and AMD Ryzen have it; many Celeron and Pentium chips don't. To check yours, run
`grep -c avx2 /proc/cpuinfo`: `0` means it is missing. In a virtual machine, set
the processor type to "host" first. Without AVX2, building Aura
[from source](README.md#from-source) may work.

### A recording typed nothing

Open `activity.log` (paths above) and find the lines for that recording:

- `⏱ Duration: 2.7s` is measured from the captured audio, so it is the real
  length of the recording. The time in front of each line is when Aura wrote
  it, which can lag by seconds on a busy computer, so don't time a recording
  from those.
- `🔇 Speech check: silence (…)` (versions after 1.3.0; `(…)` stands for the
  measured levels, e.g. `peak -68 dBFS, floor -71 dBFS, loud/floor ×1.2`): the
  mic delivered almost nothing. Check the mute switch, the gain and the
  selected device.
- `🔇 Speech check: noise (…)` (versions after 1.3.0): the loudness barely
  varied, as with a fan or a hum, or speech that is quiet under one. Aura
  still transcribes it, without its usual prompt, and keeps the result only
  if it has two or more words — or, for a script written without spaces such
  as Chinese or Japanese, enough letters — and isn't one of the stock phrases
  Whisper is known to invent from noise, such as "Thank you for watching". If
  your speech keeps landing here, move closer to the mic or away from the
  noise.
- `🔇 Chunk N: noise-like audio produced 0 usable words, dropped` (versions
  after 1.3.0; `N` is the chunk's number): in a longer dictation, one part
  sounded like noise and no usable text survived transcription and
  filtering, for example too few words or only a phrase Whisper invents from
  noise. Aura leaves that part out; the dictation's other, usable parts can
  still be typed.
- `sent no sound at all`: the device delivered exact silence, as a muted or
  switched-off headset does.
- `⚠ No speech detected` with none of the above: no usable text remained once
  cleanup ran — the same noise and hallucination filtering above can empty a
  transcript even when Whisper did produce some words.

The levels in brackets are peak and floor in dBFS, plus their loud/floor
ratio (a plain number, not dBFS) — include all of them in a bug report.

### Hotkey does nothing

- **macOS:** the default is **Right Option**: tap to start/stop, hold to talk.
  Enable the Applications copy of Aura under
  Privacy & Security → Accessibility and Input Monitoring. Input Monitoring
  may require clicking **+** and selecting
  `/Applications/Wayfinder Aura.app`; quit and reopen Aura afterward.
  - The activity log names what is missing, for example
    `macOS permissions: Accessibility on, Input Monitoring off, microphone ok, hotkey tap deaf`.
  - A self-built app (not a release download) only becomes a new app to macOS
    — making the switches that were on for the release stop applying — when
    its signing identity differs from before, or the build is unsigned or
    ad-hoc signed; an unsigned/ad-hoc build gets a new identity on every
    build, so this can repeat each time you rebuild. If it happens, turn each
    switch off and on again, or remove the app with **–** and add it with
    **+**, then choose **Quit & Reopen**.
  - `⚠ macOS Secure Input is on (held by NAME)` (the app, if macOS reports
    one) means a password field, or an app's Secure Keyboard Entry option —
    Terminal has one, in its app menu — is hiding keystrokes from every app.
    Leave the password field, or turn Secure Keyboard Entry off in Terminal
    (or whichever app is holding it), and the hotkey works again.
- **Windows:** the default is **Right Alt** (Alt Gr): tap to start/stop, hold
  to talk. If another app already owns your shortcut, pick a different one in
  Settings. Hotkeys and typing do not
  reach apps running as Administrator unless Aura is also elevated (a Windows
  security boundary).
- **Flatpak installs:** the app registers its hotkeys through the
  GlobalShortcuts portal. Approve the prompt from your desktop, or bind them
  in **System Settings → Shortcuts**. The defaults are **Ctrl+Alt+Space**
  (start/stop), **Ctrl+Alt+Enter** (cycle style) and **Shift+Esc** (cancel a
  recording; nothing is typed). AppImage and from-source installs don't use
  the portal — they read input devices directly (evdev, next item), and a bare
  **Esc** cancels a recording there.
- **"No input devices found" (AppImage and from-source installs):** add
  yourself to the `input` group, then log out and back in. This is for the
  hotkey listener, not for typing. On Bazzite and Silverblue, use the longer
  command Aura shows on the Dictate tab instead:
  ```sh
  sudo usermod -aG input $USER
  ```
- **On the Steam Deck:** dictation is triggered by a host-side daemon
  (`wayfinder-trigger-daemon.py`) that talks to the app over a Unix socket, so
  it works in both Desktop Mode and Game Mode. If the button stops firing:
  - Check the daemon is running:
    `systemctl --user status wayfinder-trigger.service`
    and read `$XDG_RUNTIME_DIR/wayfinder-aura-logs/wayfinder-trigger.log`.
  - **USB hotplug can wedge Steam Input.** Plugging in devices that expose a
    joystick HID interface (e.g. a Keychron Link dongle or Corsair Scimitar)
    can knock the Deck controller from PollState 2 → 1, silencing every Steam
    Input mapping (including a back button bound to dictation). **Fix: restart
    the Steam client.** (The Scimitar side-grid F3/F2 path does not depend on
    Steam Input, so it keeps working through this.)

### First dictation after sleep is slow

- The warm whisper-server does not survive a long suspend/overnight. On the
  next press the app re-launches its CPU whisper server — a one-time ~0.5s
  delay on that first post-suspend dictation, then it's warm again. This is
  expected, not a crash.

### Transcription is slow / GPU not being used

- Wayfinder Aura Ultra uses Vulkan GPU acceleration where available and
  **automatically falls back to CPU** when GPU inference isn't available.
  Free intentionally uses Base on CPU.
- A GPU→CPU fallback (and the reason) is recorded in
  `~/.cache/wayfinder-aura/activity.log`. Check there if transcription is
  unexpectedly slow.
- GPU acceleration and every speech model beyond Base/Base.en are Ultra
  features; the free tier runs Base/Base.en on CPU.
- **macOS:** Ultra transcribes on the GPU with Metal; the activity log shows
  `🍎 GPU: Apple M1 (Metal)` (your chip's name) at startup. On the CPU the
  same model is noticeably slower. As an example from our own testing on an
  M1 MacBook Air, a short dictation on Large v3 Turbo took about 2 seconds on
  Metal once the model was loaded; your numbers will differ. In versions
  after 1.3.0, with Large v3 Turbo and GPU acceleration on, Aura also
  compares Core ML with Metal once, in the background (the Mac app includes
  the Core ML files). The first Core ML load took about 2.5 minutes in that
  same test. If Core ML gives the same words and is clearly faster, Aura
  switches to it by itself; that test dictation then took about 0.8 seconds.
  Otherwise Aura keeps using Metal.

### UI is too small (e.g. 4K)

- Press **Ctrl + Plus**, or turn on **Show advanced settings** and open
  **Settings → Hotkey & System → UI scale**.

### Text typed into the wrong place (or nowhere) on Wayland

- **Wayland cannot retarget a window.** Aura types into whatever surface
  currently has keyboard focus: through the desktop's RemoteDesktop portal on
  KDE Plasma (GNOME 45+ is expected to work, not yet verified), or with
  ydotool/wtype, which are only fallbacks on AppImage and from-source installs
  when the portal is unavailable. Aura cannot “click back” into the field you
  were in when recording started (that only works with X11 + xdotool).
- **Approve the portal prompt.** The first time, the desktop asks whether Aura
  may type in every app (the activity log says so, then shows
  “✓ Text injection: desktop portal”). If you declined, Aura says so on the Dictate tab and
  turns **Settings → Hotkey & System → Type into every app** off (turn on **Show advanced
  settings** to see it): turn it back on to be asked again. KDE shows a
  “Remote Control” icon in the tray while Aura runs; that is the portal's own
  indicator. Without the approval the Flatpak types with xdotool, which
  reaches X11/XWayland apps and games only.
- **Keep focus in the text field** while you dictate and until text appears.
- Aura’s overlay uses a **soft update** path so leaving “Listening…” does not
  recycle the pill/tray every dictation (that used to steal KDE focus).
- If you still see systematic focus loss, check `activity.log` for
  `focus drifted` and `Overlay deferred restart`. Optional advanced config
  `desktop_paste_on_focus_drift` (default **off**) pastes via clipboard when
  drift is detected — it can still paste into the wrong app if you switched
  windows on purpose.

### Auto-Enter submitted text before I could review it

- **Auto press Enter after dictation** is off by default. When enabled, it sends
  Enter after injection and can immediately submit chat messages, terminal
  commands, or AI prompts.
- Disable it under **Settings → Hotkey & System** (turn on **Show advanced
  settings** to see it) anywhere you need to review dictated
  text before submission.

### Overlay jumps when I hit record / “Listening…”

- On **KDE Wayland**, the status pill is placed by the window manager (KWin),
  not by normal Qt window moves. A bad build can flash it toward the **center**
  (or another default) when the label grows to “Listening…”.
- **Fix:** update/restart Aura so you are on a build that places the pill via
  KWin only (and does not call Qt `setGeometry` for on-screen place). Your
  anchor/offset in Settings still apply after place.
- If it still jumps after a full app restart, note your desktop (KDE/GNOME),
  session type (`echo $XDG_SESSION_TYPE`), and overlay anchor (e.g. bottom-right)
  in a GitHub issue, and attach `~/.cache/wayfinder-aura/overlay-debug.log`.

### Overlay stuck on “Processing…” / tray frozen

- Use **tray → Reset (unstick overlay)** or the reset hotkey path.
- Missed overlay acks defer a restart until you are idle (never mid-paste).
- Attach `~/.cache/wayfinder-aura/activity.log` and
  `~/.cache/wayfinder-aura/overlay-debug.log` when reporting.

## Steam Deck setup and recovery

The Steam Deck host-side setup (systemd user services + the trigger daemon) is
documented in `scripts/steamdeck/README.md`, and can be installed/removed with
`scripts/steamdeck/install-steamdeck.sh` and
`scripts/steamdeck/uninstall-steamdeck.sh`.

## More documentation

- `README.md` — overview, install, quick start, troubleshooting.
- `PRIVACY.md` — what data the app handles and where it goes.
- `scripts/steamdeck/README.md` — Steam Deck host-side architecture.
