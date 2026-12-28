# Privacy

Wayfinder Aura is built to keep your voice on your own machine. This notice
describes exactly what the app does and does not do with your data. It reflects
the actual behavior of the code — not aspirations.

## Local by default

Out of the box, Wayfinder Aura runs the entire dictation pipeline on your
device:

- **Transcription** runs locally with [whisper.cpp](https://github.com/ggerganov/whisper.cpp).
- **Cleanup** runs locally. The default Normal style removes um/uh and
  doubled small words with simple rules; the other styles (grammar,
  punctuation, tone) use a small [llama.cpp](https://github.com/ggerganov/llama.cpp)
  model on your device.

In this default mode (`processing_mode: "local"`, `post_processing_backend:
"llama_cpp"`), your audio and its transcript never leave your computer.

## Recordings are temporary and are deleted

When you dictate, the recorded audio is written to a temporary WAV file
(`tempfile.NamedTemporaryFile(suffix=".wav")`) only so the transcriber can read
it. As soon as transcription finishes, that temporary file is deleted
(`Recorder.cleanup()` / `ChunkedRecorder.cleanup()` unlink it).

There is **no "save audio" option**. Wayfinder Aura does not keep a library of
your recordings.

## Cloud backends are opt-in and off by default

Wayfinder Aura can optionally use cloud services for transcription or text
cleanup — **Groq** and **OpenAI** for transcription; **Groq**, **OpenAI** and
**Anthropic** for cleanup. These are **turned off by default** and are only
used if you explicitly enable them and supply your **own API key**:

- The default processing mode is `local`, and every cloud API key
  (`groq_api_key`, `openai_api_key`, `anthropic_api_key`) is empty until you
  set it.
- When you enable a cloud backend, the audio or transcript for that dictation
  is sent to the provider you chose, using your key, subject to that provider's
  own privacy policy.
- Your custom vocabulary goes with it, so names are spelled right.

If you never turn these on, no audio or text is ever sent to a cloud
transcription or cleanup service.

## Secrets stored on your machine

Your settings live in
`~/.config/wayfinder-aura/config.json` on Linux (in the Flatpak:
`~/.var/app/io.wayfindercollective.WayfinderAura/config/wayfinder-aura/config.json`),
`~/Library/Application Support/wayfinder-aura/config.json` on macOS, or
`%APPDATA%\wayfinder-aura\config.json` on Windows. Your license token (if you
buy Ultra) lives beside it as `license.json`. On Wayland desktops, the one-time
approval for typing into every app is remembered as a restore token in
`portal-keyboard.json`, also beside it.

Cloud API keys are kept in the Keychain on a Mac and in Credential Manager on
Windows. They stay in `config.json` only on Linux, or if that store is
unavailable.

These files are stored **in plaintext**. On Linux and Mac all are written with
file permissions `0600` (`os.chmod(..., 0o600)`), meaning only your user account
can read them. The same owner-only mode is applied to `voice_profile.json`,
structured app logs under the cache directory, and config backups matching
`config.json*`. Windows has no such mode: there the files are protected by your
user folder, which other standard accounts cannot open. They are
not encrypted; anyone with access to your logged-in account can read them, so
treat them like any other local credential file.

Older versions had a Personal style that kept your last 100 dictations made with
it, in full, in `voice_profile.json` (a damaged copy is named
`voice_profile.json.corrupt`). Aura no longer has that style, no longer learns
from your dictations, and never sends those files anywhere. It also does not
delete them without asking: while they are there, the Style tab and Vocabulary (in
advanced settings) show a **Delete** button that removes them.

The Dictate tab keeps your last five dictations so you can copy one that did not
land. This list is kept in memory only and is gone when you quit Aura. The
activity log separately holds the first words of each dictation (see
[Local diagnostic logs](#local-diagnostic-logs)).

## License activation

Activating an Ultra license contacts the licensing server. When it does, the
app sends **only three fields**: your license `key`, a `machineId`, and whether
this is a new activation or a renewal (`mode`).

The `machineId` is **not** your raw machine identity. It is a SHA-256 hash of a
combination of local identifiers, truncated to the first 16 characters. On
Linux these are your `/etc/machine-id`, the DMI product UUID if Aura can read
it, your hostname and your processor type. On a Mac they are the hardware UUID
and processor type, and on Windows the computer name and processor type. None
of them is ever sent as it is.

After activation, the app stores a signed token and can validate it **offline**
for a grace window, so an activated install keeps working without contacting
the server on every launch. It only re-contacts the server to refresh the token
or catch a refund/revocation.

Removing a license also contacts the server, with your key, the same
`machineId` and your signed license token, to free this computer's place.

## Crash reports (Beta: on; Stable: off)

When Aura crashes or hits an error it didn't expect, it can send a crash
report to Wayfinder so the bug gets fixed. **Beta** builds and installs set to
Beta updates send them unless you turn them off; **Stable** sends nothing
unless you turn them on. The switch is **Settings → Updates & Diagnostics → Send
crash reports** (`crash_reports: "on"` / `"off"`); turn on **Show advanced
settings** to see it.

A report holds the kind of error (for example `KeyError`) and where in Aura's
own code it happened: file names, function names and line numbers, with your
home folder and user name removed from any path. It also holds the app version
and update channel, the Python version inside Aura, your operating system's
name, version and processor type, how Aura was installed, the time of the
error, how long Aura had been running, and a random ID made on your machine
(not linked to you or your license) so we can tell one machine's repeat from
many. On the Mac, a crash logged by macOS for Aura is summarised the same way:
the error kind and the functions it crashed in.

A report never contains the error's message or any source code, and never
audio, dictated or transcribed text, the clipboard, your settings, license
keys or API keys. Builds run from source code never send reports,
and neither does the Flatpak today.

Reports go to Wayfinder's own backend, which runs on Convex (a hosted
database service), and are used only to find and fix bugs. When a new kind of
crash arrives, a short summary (the error kind, app and system versions, and
the first few code locations) is posted to the Wayfinder team's Slack.

The same bug is sent at most once a day, and no more than 20 reports a day.
Reports wait on your computer when you're offline and are deleted after 14
days, or right away when you turn reports off.

## Local diagnostic logs

For troubleshooting, the app keeps a local activity log at
`~/.cache/wayfinder-aura/activity.log` on Linux (in the Flatpak:
`~/.var/app/io.wayfindercollective.WayfinderAura/cache/wayfinder-aura/activity.log`),
`~/Library/Caches/wayfinder-aura/activity.log` on macOS, or
`%USERPROFILE%\.cache\wayfinder-aura\activity.log` on Windows. Be aware:

- It **holds the first words of each dictation, and of each part of a long
  one**, so treat it as sensitive.
- It is **local only** — it is never uploaded anywhere.
- On Linux and Mac it is written with permissions `0600` (owner-only); on
  Windows your user folder protects it. It is **size-capped**: once it is
  past ~5 MB, Aura empties it at the next start.

**Clear** in History empties it. You can also delete it at any time; the app
recreates it as needed.

The Mac app and the installed Windows app also keep a second log of technical
messages, `app.log`, in `~/Library/Logs/Wayfinder Aura/` on a Mac and
`%LOCALAPPDATA%\wayfinder-aura\logs\` on Windows. It can now and then include
words from your vocabulary or a dictation. It is never uploaded, and once it
passes 5 MB Aura starts a new one and keeps only the one before it.

## Clipboard (Mac and Windows)

Aura pastes your dictation through the clipboard, then puts back what was
there. The dictation is marked so clipboard history and other devices skip it.
If a paste can't finish, your text stays on the clipboard and Aura tells you.

## Clipboard (Linux)

Aura normally types your dictation as keystrokes. When it types through the
desktop portal and your keyboard layout has no key for a character (for example
é on a US layout, or an emoji), it pastes the dictation through the clipboard
instead, then puts the text that was on your clipboard back afterwards. Gamer
mode pastes your dictation into a game's chat through the clipboard too, but
does not restore it, so the dictation stays on the clipboard. Aura also pastes
as a fallback when typing fails in SteamOS Game Mode, and in an off-by-default
advanced option (`desktop_paste_on_focus_drift`); both restore the clipboard on
a best-effort basis. Clipboard managers (Klipper, CopyQ, and similar) may record
what Aura puts there.

## Window detection (Linux)

Gamer mode (on by default) reads the active X11 window's class, title, and
`STEAM_GAME` property at each dictation to tell whether a game is in front.
This stays on your machine: nothing is sent, and the only trace is an
activity-log line naming the game when one is recognized.

## No analytics, no telemetry

Wayfinder Aura contains no analytics or usage telemetry. It does not track how
you use the app. The network activity is exactly the following; none of it
carries your audio or transcripts unless you enable a cloud backend (item 5):

1. **Model catalog, at every launch.** Aura fetches the list of downloadable
   models from the Wayfinder Models CDN and keeps a copy for 6 hours. The
   request carries no license data, audio, or text. There is no Settings
   switch for it.
2. **App-release check, daily** (GitHub Releases API), which shows an "Update
   available" banner. Off with `check_for_app_updates: false` in `config.json`.
   Pressing **Install Update** (or **Get Update**) downloads the new version
   from this repository's GitHub releases. On the Mac, Windows and the AppImage
   Aura checks it, installs it and restarts; otherwise (the Flatpak, or a
   failed check) it opens the downloaded file or the download link for you.
3. **Model downloads, when you ask for them, and once at Ultra setup.** When
   Ultra is first set up with GPU acceleration on and the free Base model
   still selected, Aura downloads the Ultra speech model (Large v3 Turbo Q5)
   by itself. Models come from Hugging Face or the Wayfinder Models CDN,
   depending on the model. Ultra models are served only by the CDN, and those
   requests carry your signed license token as a `Bearer` header. The token is
   never sent to Hugging Face.
4. **The feedback form, only when you press Send feedback.** It sends your
   message, your email address if you typed one, the app version, your plan
   (free or ultra), and your operating system description to the Wayfinder
   feedback service. Delivery is not guaranteed; if the form cannot send, it
   says so.
5. **Cloud transcription/cleanup backends** (off by default; your own keys).
6. **License activation** (only if you activate an Ultra license), as
   described above.
7. **Crash reports** (on for Beta, off for Stable; Settings → Updates & Diagnostics →
   Send crash reports), as described above. They never carry audio or text.

## Questions

If anything here is unclear, or you believe the app's behavior differs from
this notice, please open an issue at
<https://github.com/wayfindercollective/wayfinder-aura/issues>.
