# Wayfinder Aura — Website Copy Brief

_Source of truth for public product copy. Keep in sync with `README.md` Free vs Ultra table and in-app Ultra prompts. Last aligned: presentation launch plan v3._

## Product Summary

**Wayfinder Aura** is local-first voice dictation for Linux. Press a hotkey, speak, and your words are typed wherever your cursor is. By default, transcription runs on *your* machine with whisper.cpp — offline, in any app — and the Normal style removes um/uh instantly, with no model. Model-based cleanup styles, Ultra GPU acceleration, and cloud backends are opt-in.

## Hero statements (pick one)

1. "Your voice, your machine, your privacy."
2. "Local AI dictation that feels instant."
3. "Type with your voice. No cloud required."
4. "Press a key. Speak. Your words appear wherever your cursor is."

## Core value propositions

### 1. Local by default
- Speech-to-text runs locally out of the box; optional AI cleanup also runs locally when enabled
- No audio uploads unless you enable cloud backends and supply your own keys
- The app fetches its model list at launch and checks for a new version daily; license activation contacts the server, and again from time to time to renew

### 2. Fast where it counts
- Ultra unlocks Vulkan GPU acceleration (AMD / Intel / NVIDIA) with CPU auto-fallback
- Chunked recording (Ultra) for long dictations with live feedback

### 3. Writes like you, only cleaner
- Normal cleanup on by default: strips um/uh instantly, no model. Ultra adds local cleanup models that tidy punctuation and match a tone
- Output styles (Ultra): Normal, Professional, Casual, Dev, Personal
- Cycle styles with Ctrl+Alt+Enter

### 4. Made for Linux
- Wayland and X11, KDE and GNOME
- Steam Deck workflow (back-button trigger, Game Mode–aware hotkeys)
- System tray; a single-key hotkey (such as F3) pauses while a GameMode game is running (AppImage and source installs)

## Free vs Ultra

Public product name for the paid tier: **Ultra** only.

| | Free | Ultra (one-time: **$29.99 until 30 June 2027**, then $60) |
|---|---|---|
| Base/Base.en transcription on CPU | ✅ | ✅ |
| GPU acceleration | — | ✅ |
| Additional speech models | — | ✅ |
| Local minimal cleanup | ✅ | ✅ |
| Larger cleanup models | — | ✅ |
| Status overlay & tray | ✅ | ✅ |
| Large models (medium, large-v3-turbo) | — | ✅ |
| Faster-Whisper backend | — | ✅ |
| Cloud transcription (your keys) | — | ✅ |
| Long dictations processed in chunks while you talk | — | ✅ |
| Tone presets & voice profiles | — | ✅ |
| Custom vocabulary | — | ✅ |
| Accuracy controls & audio preprocessing | ✅ | ✅ |

Ultra is one-time — no subscription: **$29.99 until 30 June 2027, then $60 from 1 July 2027**. Activate a key in-app; works offline for a limited time between license checks.

## Defaults to advertise

- Hotkey (Linux): **Ctrl+Alt+Space** (start/stop); Right Option on macOS,
  Right Alt on Windows
- Style cycle (Linux): **Ctrl+Alt+Enter**; Fn+Enter on macOS
- Free default model (Flatpak): **base.en**
- Processing: **Local** by default
- Cleanup: **Normal** by default (instant um/uh removal, no model)
- Ultra chunk processing: **Auto** by default; Free remains one-shot
- Auto press Enter: **Off** by default

## Landing page requirements (`/aura`)

Must prove the product in ~5 seconds:

1. Hero still or GIF: record → process → text at cursor  
2. Privacy claim with honest caveats (local default; optional cloud; model list and new-version check; license activation)  
3. Price: one-time Ultra, $29.99 until 30 June 2027, then $60 from 1 July 2027  
4. Install path (Flatpak when ready), with the requirement: a processor with AVX2 (Intel Core since 2013, AMD Ryzen)  
5. Screenshots from `screenshots/` (recording + overlay preferred)

Checkout copy must not claim UI elements the storefront does not show (confirm fee treatment vs `$60` regular price).

## AppStream summary

`Local-first voice dictation — speak, text appears at your cursor`

## Key phrases

- "Local-first & private"
- "Works everywhere you type"
- "GPU-accelerated Ultra"
- "Game-aware hotkeys"
- "Steam Deck ready"
- "One-time Ultra — no subscription"

## Pain points

- Cloud dictation subscriptions and usage limits  
- Sensitive voice data leaving the machine  
- Linux / Wayland tools that feel second-class  
- Dictation UI that looks abandoned  

## Call to action

- "Download and dictate in minutes"  
- "Get Ultra — one-time license"  
- "Try Free; upgrade when you need GPU and large models"  

## Assets

See `screenshots/README.md` for the five-shot capture recipe (main-window, settings, overlay, style, welcome).
