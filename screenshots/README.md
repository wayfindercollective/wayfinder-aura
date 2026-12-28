# Screenshots

Screenshots for AppStream/Flathub and release listings.

**Last recapture:** 2026-12-27, Aura 1.3.1 (the public AppImage) with an isolated profile on a virtual X11 screen, 1920×1080 on brand `#0D1117`. The script below was not used: it needs a KDE Wayland session.

## Current published captures (1920×1080)

| File | Content |
|------|---------|
| `main-window.png` | Dictate mid-recording (rose waveform, Listening, demo transcript, Free) |
| `settings.png` | Settings: hotkey, microphone, speech model, cleanup (free tier) |
| `overlay.png` | The recording indicator over a sample chat window, mid-dictation |
| `style.png` | Style tab with Professional selected (Ultra, Qwen3 4B cleanup model installed) |
| `welcome.png` | First-run welcome card (microphone test) |

## Recapture

From a KDE Wayland session (portal screenshot permission already granted once):

```bash
cd /path/to/wayfinder-aura
python3 scripts/capture_store_screenshots.py
```

The script:

1. Quits any running instance (does **not** touch your real `~/.config/wayfinder-aura`)
2. Launches with an isolated free-tier profile (`base.en`, Local, no license)
3. Uses the control socket for tab/recording state
4. Captures via xdg-desktop-portal, crops the window, composites on brand `#0D1117`
5. Writes the five PNGs above

### Profile flags

| Shots | `setup_completed` | `welcome_completed` |
|-------|-------------------|---------------------|
| main-window, settings, style, overlay | `true` | `true` |
| welcome | `true` | `false` |

Force free-legal model: `~/whisper.cpp/models/ggml-base.en.bin` (or Flatpak bundled base.en).
