# Wayfinder Aura on Ubuntu

For Ubuntu 22.04 and later. Debian 12 works the same way, apart from the NVIDIA
driver command. Most people want the first part. The second part is only for
running Aura from its source code.

> Free runs the Base/Base.en speech model on your processor. GPU acceleration
> and every other speech model are Ultra features.

---

## AppImage or Flatpak

Both downloads already include the speech engine, for the processor and for the
graphics card. Nothing needs compiling, and you don't need the CUDA toolkit.
The processor needs AVX2: Intel Core since 2013 and AMD Ryzen have it, many
Celeron and Pentium chips don't.

### 1. Install Aura

Get either file from
[wayfindercollective.io/aura/download](https://wayfindercollective.io/aura/download)
or the [releases page](https://github.com/wayfindercollective/wayfinder-aura/releases/latest).

**AppImage:**

```bash
# The file name carries the version
chmod +x Wayfinder_Aura-*-x86_64.AppImage
./Wayfinder_Aura-*-x86_64.AppImage
```

The welcome tour downloads the free speech model (about 150 MB).

**Flatpak** (the free speech model is included):

```bash
sudo apt install -y flatpak   # once, then log out and back in
flatpak install --user --bundle ./io.wayfindercollective.WayfinderAura.flatpak
```

### 2. AppImage on Wayland: let Aura see the shortcut

Ubuntu's normal session is Wayland. There the AppImage reads the shortcut
straight from your keyboard, so add yourself to the `input` group, then log out
and back in:

```bash
sudo usermod -aG input $USER
```

This lets every program you run read your keyboard, not only Aura. The Flatpak
does not need it: your desktop asks you to allow the shortcut instead. If it
never asks (GNOME before 48, which includes Ubuntu 24.04), add a keyboard
shortcut in your desktop settings that runs
`flatpak run io.wayfindercollective.WayfinderAura --toggle`.

### 3. Typing text at the cursor

- **Wayland session (Ubuntu's default GNOME, or KDE Plasma):** nothing to
  install. Aura types through the desktop's RemoteDesktop portal after you
  approve its prompt once (verified on KDE Plasma and on the GNOME that
  Ubuntu 24.04 ships). Ubuntu 22.04 can't remember that approval: turn on
  "Allow remote interaction" and press Share each time Aura starts, and after
  each screen lock.
- **X11 session:** the AppImage needs xdotool, which it does not include:
  `sudo apt install -y xdotool`. The Flatpak brings its own.
- **ydotool is not an option on Ubuntu 22.04/24.04:** their `ydotool` package
  is version 0.1.8, which Aura cannot use (it needs 1.x, packaged from Ubuntu
  26.04). Use the portal or xdotool instead.

### 4. Graphics driver (Ultra)

GPU acceleration uses Vulkan, which comes with your graphics driver.

```bash
# NVIDIA: install the recommended driver, then restart the computer
sudo ubuntu-drivers install

# AMD and Intel: usually there already
sudo apt install -y mesa-vulkan-drivers
```

With an Ultra key, turn on **GPU acceleration** in Settings.

### 5. Try it

Click into any text field, press **Ctrl+Alt+Space**, speak, and press it again.
Your text appears at the cursor.

---

## From source

Here you build the speech engine, whisper.cpp, yourself. You need Python 3.10
or later, which Ubuntu 22.04 and later have.

### 1. System packages

```bash
sudo apt update
sudo apt install -y git cmake build-essential \
  python3-dev python3-venv python3-tk python3-gi \
  libportaudio2 portaudio19-dev libxcb-cursor0
```

The `input` group and the typing notes above apply here too, xdotool on X11
included.

### 2. whisper.cpp and the free speech model

This builds for your processor, which is what Free uses:

```bash
git clone https://github.com/ggerganov/whisper.cpp ~/whisper.cpp
cd ~/whisper.cpp
cmake -B build
cmake --build build --config Release -j$(nproc)
./models/download-ggml-model.sh base.en
```

**GPU build (Ultra), Ubuntu 24.04 or later:**

```bash
sudo apt install -y libvulkan-dev glslc glslang-tools spirv-headers
cd ~/whisper.cpp
cmake -B build -DGGML_VULKAN=ON
cmake --build build --config Release -j$(nproc)
```

### 3. Aura

```bash
git clone https://github.com/wayfindercollective/wayfinder-aura.git ~/wayfinder-aura
cd ~/wayfinder-aura
python3 -m venv --system-site-packages .venv
. .venv/bin/activate
pip install -r requirements.txt evdev
python main.py
```

`--system-site-packages` lets Aura use Ubuntu's PyGObject (`python3-gi`), which
it needs to type into Wayland apps.

Aura finds `~/whisper.cpp/build/bin/whisper-cli` and the models in
`~/whisper.cpp/models/` on its own. If yours live elsewhere, set
`whisper_binary` and `model_path` in `~/.config/wayfinder-aura/config.json`.

Normal cleanup needs no AI model. To run the Ultra styles on your own computer,
also `pip install llama-cpp-python`, then download Qwen3 4B in the app.

---

## Troubleshooting

### The shortcut does nothing

Run `groups` and look for `input`. If it is missing after step 2, log out and
back in. The Flatpak does not use this group.

### "No audio device found"

```bash
arecord -l                       # lists your microphones
sudo apt install -y pavucontrol  # choose the default input here
```

### The AppImage doesn't start

If the message mentions FUSE, install it:

```bash
sudo apt install -y libfuse2      # Ubuntu 22.04
sudo apt install -y libfuse2t64   # Ubuntu 24.04 and later
```

If it mentions an `xcb` or `libGL` library:

```bash
sudo apt install -y libxcb-cursor0 libgl1
```

### The graphics card is not used

GPU acceleration needs Ultra and a working Vulkan driver. This lists the cards
Vulkan can see:

```bash
sudo apt install -y vulkan-tools
vulkaninfo --summary
```

If your card is missing, install its driver (step 4) and restart.

---

## Quick reference

| What | Where |
|------|-------|
| Settings (AppImage, source) | `~/.config/wayfinder-aura/config.json` |
| Settings (Flatpak) | `~/.var/app/io.wayfindercollective.WayfinderAura/config/wayfinder-aura/config.json` |
| Start or stop recording | Ctrl+Alt+Space |
| Next style (Ultra) | Ctrl+Alt+Enter |
