# Building Wayfinder Aura Flatpak

This guide explains how to build and publish the Wayfinder Aura Flatpak.

## Prerequisites

Install Flatpak development tools:

```bash
# Fedora/Bazzite
sudo dnf install flatpak-builder appstream desktop-file-utils

# Install the SDK
flatpak install flathub \
  org.kde.Platform//6.11 \
  org.kde.Sdk//6.11 \
  org.freedesktop.Sdk.Extension.rust-stable//25.08 \
  com.riverbankcomputing.PyQt.BaseApp//6.11
```


## Quick Build (Local Testing)

```bash
cd flatpak/

# Build and install locally
flatpak-builder --user --install --force-clean build-dir io.wayfindercollective.WayfinderAura.yml

# Run the app
flatpak run io.wayfindercollective.WayfinderAura
```

On Bazzite systems where host `flatpak-builder` is not installed, the Flathub
Builder Flatpak can run the same build. If its host-command path cannot see the
user-installed KDE SDK/BaseApp, pass the Flatpak installation directories
explicitly:

```bash
cd /var/home/bazzite/Dev/wayfinder-aura
flatpak run --command=sh \
  --filesystem="$PWD":rw \
  --env=FLATPAK_USER_DIR="$HOME/.local/share/flatpak" \
  --env=FLATPAK_SYSTEM_DIR="$HOME/.local/share/flatpak" \
  org.flatpak.Builder \
  -c 'flatpak-builder --force-clean --repo=.tmp-flatpak-repo .tmp-flatpak-build flatpak/io.wayfindercollective.WayfinderAura.yml'
```

## Generating Python Dependencies

Before building, you need to generate the Python package sources:

```bash
# Install the generator tool
python -m pip install flatpak-pip-generator

# Generate sources
./generate-pip-sources.sh
```

This creates the SHA256-pinned `python-deps.json`,
and `python-numpy-build-tools.json` manifests.
The compiled runtime dependencies are built offline from source by the main
manifest: OpenBLAS, CFFI, Cryptography, NumPy, Pillow, Jiter, and
Pydantic Core. The Cargo source manifests vendor every locked Rust crate for
Maturin and the Rust-backed packages. PyQt6 itself is provided by
`com.riverbankcomputing.PyQt.BaseApp`.

When a pinned Rust package or Maturin changes, regenerate its Cargo source
manifest with `flatpak-cargo-generator.py` from Flathub's
`flatpak-builder-tools` using that source archive's `Cargo.lock`. Review all
generated diffs and complete a clean offline Flatpak build before committing.

## File Structure

```
flatpak/
├── io.wayfindercollective.WayfinderAura.yml      # Main Flatpak manifest
├── io.wayfindercollective.WayfinderAura.desktop  # Desktop entry
├── io.wayfindercollective.WayfinderAura.metainfo.xml  # AppStream metadata
├── wayfinder-aura-launcher.sh            # Launch script
├── flatpak-requirements.txt              # Exact Python runtime lock
├── flatpak-constraints.txt               # Exact transitive lock
├── *-build-requirements.txt              # NumPy build inputs
├── python-deps.json                      # Generated runtime sources
├── python-*-build-tools.json             # Generated PEP 517 tools
├── cargo-sources-*.json                  # Vendored locked Rust crates
├── flathub.json                          # x86_64-only Flathub config
├── prepare-release-manifest.py           # Generate submission bundle
├── generate-pip-sources.sh                # Helper script
└── BUILDING.md                            # This file
```

## App ID

The app ID is `io.wayfindercollective.WayfinderAura`, derived from the
Wayfinder Collective domain (`wayfindercollective.io`). The upstream source
still lives at `github.com/wayfindercollective/wayfinder-aura`; using the owned
domain for the app ID avoids Flathub's `io.github` repo-name coupling. If you
fork this project under a different account, rename the three
`io.wayfindercollective.WayfinderAura.*` files and update the ID inside
the manifest (app-id and install paths), the metainfo (id, launchable,
developer), the desktop file (Icon), `flatpak/resize-icons.py`, and the
`FLATPAK_ID` fallbacks in `wayfinder_main.py` / `src/wayfinder/config.py`.

## Publishing to Flathub

### 1. Prepare Your Repository

1. Push your code to the public GitHub repository
2. Create a signed release/tag for the version
3. Confirm the screenshots in `screenshots/` match the current UI
4. Confirm the production license activation URL and matching Ed25519 public key
   pass `scripts/ci/check-release-license-defaults.py`; see
   `docs/GO-LIVE-INPUTS.md`
5. Generate a release manifest from the tag:

```bash
python flatpak/prepare-release-manifest.py --tag v1.1.8
```

The helper writes `release/io.wayfindercollective.WayfinderAura.yml` and copies
the three generated Python source manifests, four Cargo source manifests, and
`flathub.json` beside it. It replaces the local `type: dir` source with the
pinned public git tag and commit that Flathub expects. It refuses to run while
the checked-in license defaults point at a known dev backend.
`--allow-dev-license` is for deliberate local dry-runs only, not submission builds.

### 2. Submit to Flathub

1. Fork https://github.com/flathub/flathub
2. Create a new repository named after your app ID
3. Copy your manifest and supporting files
4. Submit a PR to add your app

Detailed instructions: https://docs.flathub.org/docs/for-app-authors/submission

### 3. Flathub Requirements Checklist

- [x] Valid AppStream metainfo.xml
- [x] Desktop file with correct categories
- [x] Icon in PNG format at 128px and larger
- [x] Current screenshots in `screenshots/` (recaptured 2026-12-27)
- [x] OARS content rating
- [x] Passes `appstreamcli validate --no-net`
- [x] No build-time network for bundled Python dependencies
- [x] Runtime network permission is justified for cloud APIs, license activation, and model downloads
- [x] Passes official `flatpak-builder-lint manifest`
- [ ] Production license endpoint and Ed25519 public key are set
- [ ] Public GitHub tag exists and matches the release manifest commit
- [ ] Screenshot raw.githubusercontent.com URLs return HTTP 200 on the public default branch
- [ ] Flathub submission PR opened + reviewer signoff on final permissions

CI trigger and mini-inf runner details: **`docs/CI.md`**.

### 4. Validate Before Submitting

```bash
# Validate AppStream metadata
appstreamcli validate --no-net io.wayfindercollective.WayfinderAura.metainfo.xml

# Validate desktop file
desktop-file-validate io.wayfindercollective.WayfinderAura.desktop

# Validate the manifest with Flathub's linter
flatpak run --command=flatpak-builder-lint org.flatpak.Builder manifest io.wayfindercollective.WayfinderAura.yml

# After a local build, lint the actual build output and exported repo
flatpak run --command=flatpak-builder-lint \
  --filesystem="$PWD":rw org.flatpak.Builder builddir "$PWD/.tmp-flatpak-build"
flatpak run --command=flatpak-builder-lint \
  --filesystem="$PWD":rw org.flatpak.Builder repo "$PWD/.tmp-flatpak-repo"

# Test the built app
flatpak run io.wayfindercollective.WayfinderAura
```

Until the GitHub repository and screenshot URLs are public, the builddir/repo
lint can fail with `appstream-missing-screenshots` or
`appstream-screenshots-not-mirrored-in-ostree`. Treat any other error as a real
packaging issue.

## Permissions Explained

The manifest requests these permissions:

| Permission | Reason |
|------------|--------|
| `--socket=x11` | CustomTkinter UI and PyQt overlay through XWayland |
| `--socket=wayland` | Ask KDE whether a modifier is stuck before typing, and (up to KDE 6.7) read the clipboard to put a copy back. The launcher moves `WAYLAND_DISPLAY` aside and `GDK_BACKEND=x11` keeps every window on X11. Flathub's linter flags it beside `--socket=x11` (`finish-args-contains-both-x11-and-wayland`) |
| `--socket=pulseaudio` | Record audio and manager-scoped playback ducking; only Aura's short-lived `pactl` mutation process is marked `media.category=Manager` |
| `--talk-name=org.freedesktop.Notifications` | Desktop notifications |
| `--talk-name=org.kde.StatusNotifierWatcher` | KDE/StatusNotifier tray icon |
| `--filesystem=xdg-run/wayfinder-aura:create` | Host-trigger socket for shortcuts and Steam Deck R4 |
| `--device=dri` | GPU acceleration for whisper |

## Troubleshooting

### "No audio devices found"
The app needs PulseAudio socket access. Make sure `--socket=pulseaudio` is set.

### Hotkey not working
Flatpak can't access `/dev/input` directly, so the app registers its hotkeys
through the XDG GlobalShortcuts portal (the `pygobject` manifest module
bundles the binding it needs). Approve the bind prompt, or set the shortcuts
in System Settings → Shortcuts. On X11 sessions the app falls back to a
pynput global listener if the portal is unavailable, and the Unix-socket
trigger works regardless.

### Whisper model not found
Bundled models live under `/app/share/whisper-models`; user-downloaded models
live under `~/.var/app/io.wayfindercollective.WayfinderAura/data/wayfinder-aura/`
(`whisper-models/` and `llm-models/`, i.e. `$XDG_DATA_HOME` inside the sandbox).
The sandbox's `~/.local/share` is not persisted; models older builds left
there are moved on startup.

### Build fails on Python packages
Regenerate the Python source manifests from the checked-in exact requirements:
```bash
./generate-pip-sources.sh
```

Do not solve a native-package build failure by adding a manylinux or musllinux
wheel. Flathub expects source-available native dependencies to build from
source, offline, using the pinned archives and Cargo crates in this directory.

## Testing Changes

```bash
# Rebuild after changes
flatpak-builder --user --install --force-clean build-dir io.wayfindercollective.WayfinderAura.yml

# Check logs
flatpak run io.wayfindercollective.WayfinderAura 2>&1 | tee app.log
```
