# Wayfinder Aura - Development Guide

See [ARCHITECTURE.md](ARCHITECTURE.md) for comprehensive technical documentation including architecture diagrams, module guides, and common pitfalls.

## Project Overview

Wayfinder Aura is a local voice dictation app. Linux is the production
baseline, macOS is an active port, and Windows is planned. It uses whisper.cpp
for speech-to-text and injects the transcribed text at the cursor position.

Platform contributors must read [docs/PLATFORM-DEVELOPMENT.md](docs/PLATFORM-DEVELOPMENT.md).
Aura stays in one repository; operating-system work is isolated behind the
documented adapters and protected by Linux plus native platform CI.

## Shared CI

CI runs on the owner's self-hosted hardware. Pull the latest version of your
branch before making changes; [docs/CI.md](docs/CI.md) lists runner labels,
availability, commands, and the remaining platform acceptance gates. Keep its
runner policy when merging older branches. GitHub-hosted execution is disabled
in the maintained branch workflows; waiting jobs require runner capacity.

## Development Setup

```bash
# Clone/navigate to project
cd ~/Dev/wayfinder-aura

# Install dependencies
pip install -r requirements.txt

# Run in development mode
python main.py

# Or use the package directly
PYTHONPATH=src python -m wayfinder
```

## Project Structure

The project is organized as a Python package for better maintainability:

```
wayfinder-aura/
├── src/wayfinder/          # Main package (modular, agent-friendly)
│   ├── __init__.py         # Package init
│   ├── __main__.py         # Entry point for python -m wayfinder
│   ├── app.py              # Main exports bridge
│   ├── config.py           # Configuration (defaults, load/save)
│   ├── state.py            # State machine (IDLE → RECORDING → PROCESSING)
│   ├── core/               # Core functionality
│   │   ├── recorder.py     # Audio recording (sounddevice)
│   │   ├── transcriber.py  # Speech-to-text (whisper.cpp, etc.)
│   │   ├── injector.py     # Text injection (ydotool)
│   │   ├── postprocessor.py # LLM post-processing
│   │   └── voice_profile.py  # Finds and deletes what the removed Personal style saved
│   ├── ui/                 # User interface
│   │   ├── theme.py        # Colors, fonts, styling
│   │   ├── components.py   # Reusable widgets (ToolTip, etc.)
│   │   ├── overlay.py      # Glassmorphic status overlay (PyQt6)
│   │   └── dialogs/        # Dialog windows
│   ├── hotkeys/            # Hotkey detection
│   │   ├── evdev.py        # Direct input monitoring (Linux only)
│   │   ├── socket.py       # Unix socket for KDE shortcuts
│   │   └── dbus.py         # XDG GlobalShortcuts portal
│   └── utils/              # Utilities
│       ├── gpu.py          # GPU detection
│       └── platform.py     # Platform-specific helpers
├── main.py                 # Entry point (backwards compatible)
├── wayfinder_main.py       # Legacy monolithic module (being migrated)
├── scripts/                # Utility scripts
│   ├── trigger_record.py   # External trigger for KDE shortcuts
│   └── benchmark.py        # Performance benchmarking
├── assets/                 # Icons and images
├── flatpak/                # Flatpak packaging
├── pyproject.toml          # Modern Python packaging
├── requirements.txt        # Dependencies
└── wayfinder-aura.spec    # PyInstaller spec
```

## Key Modules

### src/wayfinder/config.py
Configuration management with defaults, load/save functions.

### src/wayfinder/state.py
Application state machine: IDLE → RECORDING → PROCESSING → PASTING

### src/wayfinder/core/recorder.py
Audio recording using sounddevice with chunked recording support.

### src/wayfinder/core/transcriber.py
Multi-backend transcription (whisper.cpp, Faster-Whisper, Groq, OpenAI).

### src/wayfinder/ui/theme.py
Design system: COLORS, FONTS, SPACING, RADIUS tokens.

### src/wayfinder/hotkeys/
Hotkey detection for X11 (evdev), Wayland socket, and D-Bus portal.

### src/wayfinder/ui/overlay.py — Wayland positioning (KDE)

The glassmorphic status pill runs in a **PyQt6 subprocess**. On **KDE Wayland**,
Qt cannot set absolute window position reliably. Absolute place is done via
**KWin scripting** (`frameGeometry` through `qdbus` / `loadScript`).

**Hard rule (dogfooded 2026-07):** on Wayland, **never** call
`setGeometry` / `move` / `windowHandle().setPosition` for on-screen placement.
Those APIs flash the window to the compositor default (often **center**) for a
frame before KWin corrects it — visible as the pill **jumping when you hit
record / “Listening…”** (especially with `bottom-right` anchor).

| Session | How to place |
|---------|----------------|
| Wayland | KWin only (`_force_kde_window_position`); size via `setFixedWidth` / `setFixedSize` |
| X11 | Qt `setGeometry` / `move`; **skip** KWin loadScript spam (can freeze overlay/tray) |

**Also:** on Wayland, **snap width** on state change (`width_duration = 0`) so
READY→Listening is one size + one KWin place, not a multi-frame resize thrash.

Implementation lives in `_position_at_bottom`, `_delayed_show`, boot `show()` in
`run_overlay()`, and `set_state` width animation. See also
`docs/LAUNCH-HARDENING-PLAN.md` (Phase 2 notes) and SUPPORT.md for users.

## UI Customization

### Color Palette (COLORS dict)

```python
COLORS = {
    "bg_base": "#0D0D12",      # Background
    "bg_card": "#141419",       # Card surfaces
    "accent": "#00D4FF",        # Primary cyan
    "accent_red": "#FF4466",    # Recording state
    "accent_yellow": "#FFB830", # Processing state
    "accent_green": "#00E5A0",  # Typing state
    "text_primary": "#E8E8F0",  # Main text
    "text_secondary": "#8888A0", # Secondary text
}
```

### Fonts

```python
self.font_header = ("Exo 2", "Rajdhani", "Segoe UI")  # Headers
self.font_body = ("Inter", "DM Sans", "Segoe UI")     # Body text
self.font_mono = ("JetBrains Mono", "Fira Code")      # Log text
```

### Adding New Settings

1. Add to `DEFAULT_CONFIG` dict
2. Create UI row in `setup_ui()` using `create_setting_row()`
3. Create dialog method `open_X_settings()`
4. Save with `save_config(self.config)`

## State Machine

```
IDLE ──[hotkey]──► RECORDING
  ▲                    │
  │               [hotkey]
  │                    ▼
  │              PROCESSING
  │                    │
  │             [transcribe]
  │                    ▼
  └────[done]───── PASTING
```

Events flow through `event_queue` and are processed by `poll_events()`.

## Hotkey Detection

Platform-specific methods (used based on environment):

1. **evdev** (Linux): Monitors `/dev/input` devices
2. **Socket** (Linux/macOS): Accepts external Unix-socket triggers
3. **D-Bus** (Linux/Wayland): Uses the XDG GlobalShortcuts portal
4. **pynput** (macOS/fallback): Provides a platform-compatible global listener

## Testing Changes

```bash
# Run from dev folder
python main.py

# Run tests
pytest tests/

# Test specific component
PYTHONPATH=src python -c "from wayfinder.core import AudioRecorder; print('OK')"
```

## Deploying to Installed App

```bash
# Copy changed files to install location
cp ~/Dev/wayfinder-aura/*.py ~/.local/opt/wayfinder-aura/

# Restart the app
pkill -f "opt/wayfinder-aura"
~/.local/opt/wayfinder-aura/launch-wayfinder-aura.sh &
```

## Building Executable

```bash
./build.sh
# Creates: dist/wayfinder-aura

# Note: flexiblas issues on Fedora - use Python launcher instead
```

## Common Issues

### ImportError: No module named '_tkinter'
Your shell is using the wrong Python (e.g., linuxbrew). The launcher uses `/usr/bin/python3` explicitly.

### evdev PermissionError
Add user to input group: `sudo usermod -aG input $USER`

### Hotkey not detected on Wayland
Wayland blocks direct input monitoring. Use:
1. Socket method with KDE shortcut calling `trigger_record.py`
2. Or configure in System Settings → Shortcuts

### Overlay jumps when starting to record (KDE Wayland)
Almost always a **positioning** regression: something called `setGeometry`/`move`
on the overlay surface. Fix by routing place through KWin only (see
**overlay.py — Wayland positioning** above). Do not “fix” it by restarting the
overlay every dictation — that steals focus from the text field (ydotool types
into the wrong surface).

### AppImage records audio but playback is silent

Keep the AppImage's proven recording stack self-contained. Mixing its Ubuntu
PortAudio build with a newer host ALSA core/plugins can crash during a normal
GUI boot. Mic-test playback instead runs the host's `paplay` with a scrubbed
environment, so Bazzite/Fedora's own PipeWire/Pulse libraries talk to its audio
server. If `paplay` is absent, playback falls back to PortAudio. AppImage CI
opens this exact host-command path against a real audio server and then boots
the complete bundle.

The Flatpak is the inverse boundary: PortAudio, libasound, and the PCM plugin
all come from one pinned runtime, with `--socket=pulseaudio` providing access
to the host audio server. Flatpak CI installs the built artifact and opens the
same playback path inside its finished sandbox. Do not copy host audio
libraries into the sandbox.

### Local ASR backend auto-select (GPU)

Settings → Advanced → Processing → **Backend** offers **Auto (whisper.cpp)** | whisper.cpp |
**Faster-Whisper (experimental)** (listed only when NVIDIA is detected).

Logic: `recommend_local_transcription_backend()` / `apply_auto_transcription_backend()`
in `src/wayfinder/utils/gpu.py`.

| Mode | Backend |
|------|---------|
| **Default / Auto** (any GPU, **including NVIDIA**) | Always **`whisper_cpp`** |
| Manual whisper.cpp | `whisper_cpp` (supported) |
| Manual Faster-Whisper (experimental) | NVIDIA only; never Auto |

**Product rule:** default is always whisper.cpp. Faster-Whisper is an
**experimental** Manual option on NVIDIA only — never auto-selected.

**Hard rules**

- Faster-Whisper GPU = **CTranslate2 CUDA only**. Do **not** use
  `torch.cuda.is_available()` (ROCm can be True on AMD without CT2 GPU).
- Do **not** pass Vulkan `gpu_device` as CT2 `device_index` — use
  `faster_whisper_cuda_device` (default `auto` → 0).
- Package probe uses `find_spec` (never full-import FW on the UI thread).
- Manual Backend choice sets `transcription_backend_auto: false`.

Config keys: `transcription_backend`, `transcription_backend_auto` (default True),
`faster_whisper_cuda_device`.

## GPU Acceleration

Wayfinder Aura supports GPU acceleration for faster transcription. Two backends are available:

### Option 1: whisper.cpp with Vulkan (Recommended for AMD)

Rebuild whisper.cpp with Vulkan support for AMD GPU acceleration:

```bash
# Install Vulkan SDK (Fedora/Bazzite)
sudo dnf install vulkan-headers vulkan-loader-devel vulkan-validation-layers

# Rebuild whisper.cpp
cd ~/whisper.cpp
rm -rf build
cmake -B build -DGGML_VULKAN=ON
cmake --build build --config Release -j$(nproc)

# Verify GPU support
./build/bin/whisper-cli --help | grep -i gpu
# Should show -ngl flag
```

After rebuilding, enable GPU in Wayfinder Aura settings:
1. Open Settings → Processing Mode → GPU Acceleration
2. Enable "GPU Acceleration"
3. GPU Layers: "Auto (all)" for maximum speed

### Option 2: Faster-Whisper (experimental, NVIDIA manual only)

Labeled **experimental** in Settings. Runs through **CTranslate2**, not PyTorch.
GPU mode needs a **CUDA-capable CT2 build** and NVIDIA drivers. Not auto-selected.
ROCm/PyTorch does **not** enable FW GPU on AMD — use whisper.cpp + Vulkan.

```bash
# NVIDIA: ensure CT2 sees CUDA
python -c "import ctranslate2; print(ctranslate2.get_cuda_device_count())"
# Install Faster-Whisper if needed
pip install faster-whisper
```

Configure in Wayfinder Aura:
1. Backend → **Manual** “Faster-Whisper (experimental)” (Ultra, NVIDIA only)
2. GPU Acceleration on; model size as desired
3. Optional config `faster_whisper_cuda_device` (CUDA ordinal; default 0)

### Performance Comparison

| Backend | CPU | AMD Vulkan | NVIDIA CUDA |
|---------|-----|------------|-------------|
| whisper.cpp small | ~3-5s/10s | ~0.5-1s/10s | good (CLI CUDA/Vulkan) |
| Faster-Whisper small | ~2-3s/10s | N/A (CPU only) | competitive when CT2 works |

### Troubleshooting GPU

**Vulkan not detected:**
```bash
# Check Vulkan devices
vulkaninfo --summary
# Should show your AMD GPU
```

**Faster-Whisper stuck on “Processing…”:**
Usually running **large** models on **CPU** because CT2 has no CUDA. Switch
Backend to Auto / whisper.cpp, or fix CT2 CUDA (`get_cuda_device_count() > 0`).

**Out of VRAM:**
- Use a smaller model (tiny, base)
- Reduce GPU layers (set specific number instead of Auto)
- Use int8 compute type for Faster-Whisper

## llama.cpp Post-Processing

Wayfinder Aura uses llama.cpp for local LLM post-processing to clean up transcriptions (remove filler words, fix grammar, apply style).

### Available Models

Run the benchmark to see your available models:

```bash
python scripts/benchmark_llama_cpp.py --list
```

#### Model Tiers & Recommendations

| Tier | Params | Speed | Quality | Recommended For |
|------|--------|-------|---------|-----------------|
| 🔹 TINY | <500M | ⚡⚡⚡ | ⭐ | Minimal cleanup only |
| 🔸 SMALL | 500M-2B | ⚡⚡ | ⭐⭐⭐ | **Standard mode (recommended)** |
| 🟢 STANDARD | 2B-7B | ⚡ | ⭐⭐⭐⭐ | Every style, caricature |
| 🟣 LARGE | 7B+ | 🐢 | ⭐⭐⭐⭐⭐ | Highest quality |

#### Model Descriptions

The shipped lineup is three tiers. The app downloads these for you (Settings →
post-processing model); the commands below are only for setting one up by hand.

**Gemma 3 1B** ⭐ Recommended (Free)
- Size: 806 MB (Q4_K_M) · Params: 1B
- Best for: the default. Most consistent gentle-guide cleanup across all tones
- Download: `huggingface-cli download bartowski/google_gemma-3-1b-it-GGUF google_gemma-3-1b-it-Q4_K_M.gguf`

**Qwen 3.5 2B** (Free)
- Size: 1.3 GB (Q4_K_M) · Params: 2B
- Best for: standard mode when you want more headroom than Gemma
- Note: capable, but less consistent than Gemma 3 1B for light dictation cleanup
- Download: `huggingface-cli download unsloth/Qwen3.5-2B-GGUF Qwen3.5-2B-Q4_K_M.gguf`

**Qwen3 4B Instruct 2507** (Wayfinder Ultra — `large_cleanup_models`)
- Size: 2.5 GB (Q4_K_M) · Params: 4B
- Best for: every style and Caricature. Sharpest instruction follower in its class
- Note: an *Instruct* SKU — no reasoning latency, unlike thinking 4B models
- Download: `huggingface-cli download bartowski/Qwen_Qwen3-4B-Instruct-2507-GGUF Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf`

Phi-3 Mini, Qwen 2.5 1.5B, SmolLM2 360M, Llama 3.2 1B and LFM2.5 1.2B were
retired from the catalog in 2026-09 (LFM2.5 for its license). Files already on
disk keep working. Swapping a model is documented in
[`docs/MODEL-REFRESH-PLAYBOOK.md`](docs/MODEL-REFRESH-PLAYBOOK.md).

### llama.cpp Benchmark

Run a full benchmark to test all models:

```bash
# Full benchmark (GPU + CPU)
python scripts/benchmark_llama_cpp.py

# Quick test (first model only)
python scripts/benchmark_llama_cpp.py --quick

# GPU-only benchmark
python scripts/benchmark_llama_cpp.py --gpu

# CPU-only benchmark
python scripts/benchmark_llama_cpp.py --cpu
```

Example output:
```
══════════════════════════════════════════════════════════════════════
 📦 AVAILABLE GGUF MODELS
══════════════════════════════════════════════════════════════════════

  ┌─ Tier ─────────┬─ Model ────────────────────────────────────┐
  │ 🔸 SMALL         │ google_gemma-3-1b-it-Q4_K_M                │
  │ (500M-2B)       │   Size: 806MB                              │
  │                 │ Qwen3.5-2B-Q4_K_M                          │
  │                 │   Size: 1.3GB                              │
  ├─────────────────┼────────────────────────────────────────────┤
  │ 🟢 STANDARD      │ Qwen_Qwen3-4B-Instruct-2507-Q4_K_M         │
  │ (2B-7B)         │   Size: 2.5GB  (Ultra)                     │
  └─────────────────┴────────────────────────────────────────────┘
```

### Installing llama.cpp with Vulkan

For AMD GPU acceleration (recommended for Bazzite/Fedora):

```bash
# Install Vulkan SDK
sudo dnf install vulkan-headers vulkan-loader-devel vulkan-validation-layers

# Clone and build llama.cpp with Vulkan
git clone https://github.com/ggerganov/llama.cpp ~/llama.cpp
cd ~/llama.cpp
cmake -B build -DGGML_VULKAN=ON
cmake --build build --config Release -j$(nproc)

# Verify GPU support
./build/bin/llama-cli --help | grep -i gpu
```

### Downloading GGUF Models

```bash
# Create model directory
mkdir -p ~/.local/share/wayfinder-aura/llm-models
cd ~/.local/share/wayfinder-aura/llm-models

# Download the recommended model (Gemma 3 1B). The URL pins a revision on
# purpose: `main` moves, and the app verifies a sha256 that does not.
wget https://huggingface.co/bartowski/google_gemma-3-1b-it-GGUF/resolve/116f76234503685a98f572982177b11d44ec8ff1/google_gemma-3-1b-it-Q4_K_M.gguf
```

### Configuration

Set in Wayfinder Aura settings or `~/.config/wayfinder-aura/config.json`:

```json
{
  "post_processing_backend": "llama_cpp",
  "llama_cpp_model_path": "~/.local/share/wayfinder-aura/llm-models/google_gemma-3-1b-it-Q4_K_M.gguf",
  "llama_cpp_binary": "~/llama.cpp/build/bin/llama-cli",
  "llama_cpp_n_gpu_layers": -1,
  "llama_cpp_use_cli": true
}
```

## Future Improvements

- [ ] Complete macOS packaging, signing, notarization, and clean-machine QA
- [ ] Implement Windows input/audio adapters and signed installer
- [ ] Continue AppImage and Flatpak release hardening for Linux
- [ ] Voice activity detection (auto-stop recording)
- [ ] Multiple language support
- [ ] Custom wake word detection
