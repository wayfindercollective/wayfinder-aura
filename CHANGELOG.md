# Changelog

All notable changes to Wayfinder Aura are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project aims to follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- **Your last five dictations stay on the Dictate tab.** The last one
  is shown as before. The four before it are closed cards with only the time and
  the number of words, each with Expand and Copy, so a dictation that did not
  land is not lost when you make another. The list is kept in memory only and is
  gone when you quit Aura.

### Changed

- **Professional, Casual and Dev are now Email, Text and Coding, and they do
  their job.** Email puts your greeting, paragraphs, lists and sign-off on their
  own lines, in your own words. Text stays short and casual with no period at
  the end. Coding writes file names, paths, flags and identifiers the way you
  would type them. When you correct yourself ("Thursday, no wait, Friday"), only
  the corrected version is typed. Your saved style carries over. An email is
  pasted, so its line breaks never press Enter; a terminal or a game gets it on
  one line.
- **Email, Text and Coding also run on Qwen 3.5 2B.** They needed the larger
  Qwen3 4B before, and quietly did nothing without it.

### Removed

- **The Personal style and the Strong switch are gone.** If you used Personal, you
  are now on Normal. Aura no longer learns from your dictations. What Personal
  saved stays on your computer until you press Delete, on the Style tab or under
  Vocabulary in the advanced settings. Your own vocabulary is not touched, and
  Caricature works as before.

### Fixed

- **Windows: dictating no longer throws away what you had copied.** A picture
  or files on the clipboard were replaced by the dictated words, and copied text
  lost its formatting. Aura now puts them back after it pastes. When copied
  files or a picture cannot be kept, it types instead; a game, which cannot be
  typed into, is still pasted into.
- **KDE: dictating no longer taps Alt, or signs you out of Slack.** Before
  typing, Aura tapped Ctrl, Alt and Meta to clear a stuck key. Slack and other
  Electron apps took the Alt tap as "open the menu bar", so the first letters
  picked a menu item, sometimes Sign Out. On KDE Plasma 6.6 and newer, Aura
  now asks whether a key is stuck and presses nothing unless it is. Older KDE
  cannot say (SteamOS 3.8 is one), so there Aura still taps, in an order that
  opens no menu. If a stuck key does not let go, Aura says so instead of typing
  into it. The Flatpak gets the Wayland socket to be able to ask; its windows
  stay on X11.
- **The Text and Coding styles no longer lose your message.** Aura sent the
  speech engine a long word list with these two styles. Now and then the engine
  then stopped after one word of a whole message, or repeated one phrase to the
  end, and Text often came without punctuation. The lists are no longer sent;
  they still correct a near miss afterwards. In every style, a recording of up
  to 30 seconds is now heard a second time if only a word or two came back for a
  whole message, or one phrase over and over.
- **Long dictations no longer lose their first 30 seconds.** With the Base speech
  model on Mac and Windows, the first 30 seconds of a long dictation could come
  back as a single word, "The" for instance: in testing, one recording in four.
  Aura now asks the engine for timestamps from 25 seconds on, and then nearly all
  of them come back whole.
- **Japanese and Chinese: no stray space between two sentences.** Linux put one in
  wherever the speech engine began a new line. Raw Transcript no longer
  gets double spaces from it either.
- **Linux on Wayland: a terminal no longer swallows your text without a word.**
  Aura can't see there which window is in front. If the window takes no paste,
  Aura now says so, in a desktop notification too, and leaves the text on the
  clipboard, on one line, for you to paste (in a terminal, press Space before
  anything else, then Ctrl+Shift+V). Aura presses no key of its own there, since the window may
  just as well be a game or a dialog.
- **Linux on Wayland: what you copied comes back after a paste.** Aura's window
  was behind yours and saw an old clipboard: your copy was not put back, an
  earlier dictation could take its place, and a long dictation with an emoji
  could paste your copy instead of what you said. KDE and other desktops that
  let an app read the clipboard now get the right one back. In the Flatpak on
  KDE Plasma 6.8 and newer Aura cannot read a copy made in a Wayland app, so
  after pasting into one your dictation stays on the clipboard; a copy made in
  an X11 app comes back. (If you copied in a Wayland app since, that older X11
  copy can come back instead, as before.)
- **KDE: a copied picture or copied files are still there after Aura pastes.**
  When Aura had to paste a dictation (game chat, or letters your keyboard cannot
  type), only copied text came back. On Wayland and X11 the picture or files now
  come back too, until you copy something else or quit Aura. A picture copied
  along with text and no file (spreadsheet cells, say) comes back as the text only, as
  before. Steam Game Mode, and pasting with wtype or ydotool through wl-copy,
  behave as they did.
- **Steam Deck Game Mode: dictation into a game works more than once.** Aura left
  the Ctrl key down in the game after the first paste, and then refused every
  dictation because "a key is still held". Plain X11 desktops had it too.
- **Linux: games made for Linux get the paste they need.** Counter-Strike 2,
  Dota 2, Team Fortress 2, Terraria and other games made for Linux were not
  recognised as games, so Aura typed letter by letter, and with the chat box
  closed those letters are game keys.
- **Steam Deck Game Mode: "Mañana" no longer arrives as "Maana".** In chats that take
  no paste, a letter your keyboard layout lacks now comes out plain instead of
  going missing.
- **Linux on X11: accented letters arrive.** On a keyboard layout without them,
  German, French or Spanish text lost some ("bis spter"), and on Ubuntu and
  Debian "Österreich" came out as "österreich".
- **Linux: a paste no longer waits 5 seconds and gives up.** Aura waited for the
  clipboard tool to finish, which it only does when something else is copied.
  Pasting also works now with no clipboard tool installed.
- **Linux: typing works on systems without the "which" command.** Aura said no
  typing tool was installed when only that small helper was missing.
- **Linux and Mac: the activity log stays private after you delete it.** It holds
  the first words of your dictations. Deleted while Aura was running, it came
  back without its owner-only permission until the next start, so on some
  computers other accounts could read it.
- **"Hi Sarah, um, thanks" keeps the comma after the name.** Removing the "um"
  took it along.
- **Long dictations no longer lose whole passages.** Aura sent the speech engine
  a short hint with every recording. On recordings longer than 30 seconds that
  hint now and then made the engine skip half a minute of speech without a word.
  Aura no longer sends it there.
- **Linux: Aura now tells you when the shortcut cannot work yet.** On many
  desktops a new user pressed the shortcut and nothing happened, with no word
  why. The welcome tour and the Dictate tab now name the reason and the one
  step that fixes it on your desktop, with the command ready to copy. They
  also stop showing a key that your desktop never gave to Aura.
- **Mac and Windows: words are no longer lost while the menu of Aura's icon is
  open.** The paste went into the menu and Aura said "Text inserted". The text
  now stays on the clipboard and Aura says so.
- **Windows: the shortcut works every time while Aura's own window is in
  front.** Now and then a tap of Right Alt did nothing until another key was
  pressed, often in the welcome tour.
- **The first words after opening Aura are no longer cut off.** With "Show
  advanced settings" on, Aura could be busy for about 4 seconds right after
  opening, and a key press waited that long.
- **"Tell us the rest" stays "Tell us the rest".** Everyday words such as us,
  rest and led were typed in capitals, as if they were short forms.
- **Linux: the screen no longer locks in the middle of a long dictation.** Nobody
  touches the keyboard while speaking, so the desktop locked after five minutes.
  The text was then typed into the password field of the lock screen (KDE), or
  not at all (GNOME). The screen now stays unlocked until the text has arrived.
- **GNOME on Wayland: Aura still types after the screen was locked.** GNOME ends
  Aura's permission to type at every lock, and until a restart no dictation was
  typed: Ubuntu 24.04 showed "Couldn't type the text", 22.04 said nothing. Aura
  now takes it up again when you unlock (22.04 asks you once more). If you stop
  it yourself in the top bar, it stays stopped.
- **Linux on KDE: Insert, Delete, Home, End, Page Up and Page Down are shown as
  your shortcut.** If you chose one of them in KDE's settings, Aura went on
  showing its own default, which did nothing.
- **AppImage on Ubuntu 24.04: the microphone works.** Aura asked the system's
  recorder for an option that this older version doesn't have, so on a normal
  Ubuntu 24.04 it could not record at all.
- **AppImage on X11: the shortcut works.** A part of the package was missing, so
  on X11 the AppImage only had a shortcut for accounts in the `input` group.
- **AppImage on X11: the recording indicator shows up.** A library was missing
  from the package, so on Ubuntu the indicator never appeared, and Aura was so
  busy restarting it that the first words of a dictation could be lost.
- **Linux on X11: the shortcut works in two more cases.** A plugged-in game
  controller no longer makes Aura listen in the wrong place, and running Aura
  from source without the evdev package no longer leaves you without a
  shortcut.
- **Flatpak: Settings no longer offers shortcut changes that do nothing.** Your
  desktop owns the shortcut there, so Settings says where to change it.
- **Steam Deck: the back-button help is back.** The card is in Settings again,
  its text is no longer cut off, and the installer names the Game Mode switch
  that lasts.
- **Error messages name the real problem.** A microphone or speech engine
  failure on your computer was sometimes reported as no internet, a busy cloud
  service or a missing model.
- **Linux: the welcome tour ends honestly.** If you close it before the speech
  model is downloaded, the Dictate tab shows a Finish Setup button that takes
  you back to the download. On X11 without xdotool, the last step tells you to
  install it.
- **Directions to a setting lead somewhere.** Messages used the names of an
  older Settings page. They now match the page you see.
- **Long dictations get the time they need.** On a slower computer, a dictation
  of several minutes could run into a fixed time limit and be lost. The limit
  now grows with the length of the recording.
- **What Aura already heard is kept.** If one part of a long dictation gets
  stuck, the parts that were done are now on the Dictate tab. If a part
  couldn't be transcribed, Aura says so instead of leaving a silent gap.
- **Aura notices when your only microphone goes away.** If it dies while you
  dictate, Aura stops after a few seconds, types what it heard and tells you.
  Before, a Linux PC went on with the sound of its own speakers. If there is a
  second microphone, Linux switches to it and Aura records on. A Mac takes
  about 10 seconds to tell, and there a microphone muted by its own button for
  that long ends the dictation too.
- **A full disk is named.** Aura used to say "No speech detected". Now it says
  the disk is full, and it warns you before a dictation when space is low.
- **Linux: typing stops when you switch windows.** The rest of a long dictation
  no longer lands in another chat or terminal. The full text is on the Dictate
  tab. This does not work yet with "Type into every app" on Wayland, or with
  Wayland apps where Aura can't see which window is in front. There it types
  on as before.
- **Messages point to the right place for your text.** They said "History",
  which holds only the first few words. The full text is on the Dictate tab.
- **Cleanup no longer deletes real words.** "I went to the ER." was typed as
  "I went to the.", and with an Ultra style "Turn right." became "Turn ." Aura now
  removes a sound like "um" or "er" only where it is a filler, and leaves words
  such as "the ER" and "6 mm" alone.
- **Sentences that repeat a pattern are typed whole.** "We need to go to the
  store and to the bank and to the post office" came out as "We need store and
  to the post office", and lists and phone numbers could lose words the same
  way. Aura took them for a stuck speech engine. Now only the same words five
  times in a row count as stuck. To keep even those, switch off "Remove
  repetition loops" in Settings.
- **Aura listens in the language you chose.** With a multilingual speech model,
  Aura still listened in English, so German came out as English. Now it uses
  your language, or detects it if you chose that. "Multilingual" in the welcome
  tour now does the same.
- **Names keep their capitals.** "iPhone", "McDonald" and "O'Brien" are typed the
  way they are written, also at the start of a sentence.
- **Your Ultra settings survive a license check without an answer.** When Aura
  couldn't reach the license server, it could put your settings back to Free. Now
  they stay as you left them, and Aura dictates with the Base model until it can
  check again.
- **Aura says when a processor is too old.** The AppImage and the Flatpak need
  AVX2. Without it, dictation failed with an empty message.
- **The price and store links are always current.** An updated Aura could go on
  showing an old saved price.
- **Mac and Windows: text Aura leaves on the clipboard stays private.** When a
  paste can't finish, or on Windows when Aura itself is in front, your text no
  longer shows up in clipboard history or on your other devices.
- **Windows: a dictation stopped from the tray is no longer lost.** With Aura's
  icon behind the taskbar's arrow, the text went into that little window while
  Aura said it was inserted. Now it stays on the clipboard, and Aura says so.
- **Linux on KDE: a dictation no longer runs as keyboard shortcuts.** On a busy
  computer KDE could go on counting Alt or Ctrl as held after you pressed
  Aura's shortcut. The words then opened KDE's search and other windows instead
  of being typed. Aura now takes those keys off before it types.
- **Clear in History also empties the log file.** It used to clear only the
  screen.
- **Mac and Windows: dictations longer than 30 seconds no longer lose
  words.** With Chunk Processing off (always the case on the free tier), a
  long dictation goes to Whisper in one piece. Whisper hears it 30 seconds
  at a time and could skip whatever it had not finished in each stretch: in
  testing, 14 of 196 words at one minute and about half the words at two
  minutes. Aura now keeps Whisper's timestamps for these, which lost no words in
  the same test.
- **Linux: Whisper's line breaks no longer put spaces inside words.** A
  dictation could arrive with a space inside a word, like "dict ation" or
  "ins pected". On Linux, Whisper's server breaks its text into short lines,
  which Aura joins with spaces, and it could break a line inside a word. Aura
  now asks it to break lines only between words.
- **Linux on KDE: much less chance of a dictation turning into capitals
  partway through.** Now and then a dictation arrived like "OkaY< WHAT IS THE
  CURRENT STATUS?": Shift switched on after a capital letter and stayed on
  until the next one. KDE's virtual keyboard, which is on by default on Fedora
  KDE and Bazzite, could put Shift back down just after Aura let go of it. Aura
  now pauses briefly after each Shift press and release, which stopped it in
  testing. If it still happens, setting System Settings → Keyboard → Virtual
  Keyboard to None removes the cause.
- **Closing Aura no longer throws away a model download.** Upgrading to Ultra
  downloads Large v3 Turbo Q5 in the background, and it was easy to close the
  app without noticing. That lost all the progress and, because the Ultra setup
  only runs once, nothing ever fetched the model again. Now a download that gets
  cut off keeps what it already has and asks only for the rest next time (a
  server that can't send just the rest starts it over), and the Ultra download
  tries again by itself the next time you open Aura. The banner says it's in the
  background and safe to close. Every finished model is still
  checked against its known checksum before it can load. Pressing Cancel still
  deletes the partial file. If the disk fills up, Aura frees the partial and asks
  you to make room. If the Ultra download keeps failing, it stops after five
  tries and says so. Unfinished downloads nobody picks back up are cleared after
  30 days, and the models panel can discard one sooner.
- **Your custom vocabulary no longer gets typed in place of silence.** On a
  quiet stretch, Whisper sometimes wrote back the vocabulary list Aura gives
  it ("and Aura, Wayfinder, r.") instead of what you said, and Aura typed it
  into your window. When a transcript looks like your vocabulary list, Aura
  now listens to that audio again without the list. If your terms don't come
  back, it keeps that second result, which is usually nothing. If you really
  did say them, they are still typed, in your spelling when the second
  listen hears every term the same.
- **Corrections no longer change part of a contraction.** A correction like
  "Don → Daan" turned every "don't" into "Daan't". Corrections now only
  replace whole words, and "don't" counts as one word. A name's possessive
  still changes: "Don's" becomes "Daan's".
- **Cleanup no longer types the model's own notes.** A small cleanup model
  sometimes added "Explanation: …" or "Note: …" about its answer, and Aura
  typed that too. Now, when the answer carries a note or label, Aura types
  your words instead.

### Changed

- **One less connection.** Aura no longer contacts Hugging Face every week to
  look for model updates.
- **Plainer words about what leaves your computer.** The Beta choice says it
  sends crash reports, and the Groq panel says your recordings go to Groq. The
  privacy page, support page and README now match what the app does, and the
  Ubuntu guide is shorter.
- **Gemma 3 1B cleans up faster and more often.** Aura now talks to Gemma in
  the chat format it was trained on. In testing, typical cleanup time fell
  from 1.8 s to 1.2 s, and it fixed more dictations instead of handing them
  back unchanged.

## [1.3.1] — 2026-10-23

### Fixed

- **Mac: the first dictation after a relaunch no longer waits for Core ML.**
  Core ML takes about 10 seconds to load on an M1, and the first dictation
  waited for it. Aura now dictates on Metal until Core ML has loaded, then
  switches over by itself. The one-time Core ML preparation (about 3 minutes
  on an M1 Air) now has time to finish instead of failing at 2 minutes, and a
  Mac where it keeps failing stays on Metal instead of retrying at every
  launch.
- **Mac: Force Quit and crashes no longer leave Aura's helpers running.**
  Whisper and the AI cleanup now run in Aura's own process group with a
  watcher, so they stop with the app, and the next launch clears any that a
  crash left behind.
- **Quitting or switching modes during a dictation is safe.** Quit and
  changes to CPU/GPU, model, cleanup style, Save memory or license no longer
  wait on, kill or strand a server, and Quit leaves no helper running. A
  dictation cancelled or cut short before it types is not typed, and one
  cancelled while typing stops instead of typing the rest.
- **Windows: accents and curly quotes are typed correctly when Aura falls back
  to its command-line transcriber.** That path read Whisper's output in the
  wrong encoding, so "it’s café" came out as "itâ€™s cafÃ©", and a few
  characters made it drop the whole dictation.
- **Windows: Aura holds on to your copied text when it can't put it back
  right away.** Aura pastes through the clipboard and puts your copy back
  afterwards. A copy made during a dictation could be lost, and a restore
  that failed or found the clipboard busy gave up on your copy. Aura now
  keeps it and tries again before the next paste.
- **Windows: the dictation pill stays on top.** It could stay marked "on top"
  while other windows covered it. Aura now notices and puts it back on top
  without taking focus. The activity log now also records hotkey freezes as
  short as five seconds, with what Aura was doing as the freeze began.
- **Basic Settings shows your hardware again.** In 1.3.0 its hardware readout
  stayed on "Detecting…", and the Advanced Settings provider panes stopped
  building halfway.
- **Turning GPU off and on again keeps the GPU you chose.** It could switch to
  the integrated GPU.
- **A GPU check that was cut short no longer turns GPU acceleration off.**
  Time spent waiting to start counted against a GPU check or the engine speed
  test, so a check left with too little time could disable GPU acceleration
  or pick the speed test's winner. Waiting no longer counts, and a check cut
  well short decides nothing.
- **Dictations no longer vanish as "No speech detected" when the mic picks up
  steady background noise.** A recording whose loudness barely varied was
  thrown away before transcription, even when it held real speech (six
  dictations in one afternoon on a MacBook Air). Such recordings are now
  transcribed without the dictation prompt, which kept Whisper from inventing
  sentences out of fan, hum or hiss noise in testing; the result is used only
  if Whisper hears at least two words. Only near-silent recordings are still
  rejected, and the activity log records the levels behind every rejection.
- **A chunk no longer repeats the same sentence over and over.** In Auto mode,
  a chunk prompted with the previous chunk's text could get stuck echoing one
  sentence or phrase many times instead of hearing the rest of the speech.
  Five or more word-for-word copies in a row of a sentence or phrase of 5 to
  40 words now count as a loop: that chunk is heard again without the
  prompt, and the loop is collapsed to one copy if the retry doesn't help.
- **Linux: a typing tool that stops partway no longer gets the dictation typed
  twice.** When xdotool, wtype or ydotool timed out or failed in an unknown
  way after typing part of a dictation, a fallback could type all of it
  again. Aura now falls back only when it knows no key was typed.
- **Linux: wtype types dictations that start with a dash.** It read a
  dictation such as "-5 degrees" as one of its own options.

### Changed

- **Linux: faster startup in CPU mode.** Aura no longer loads a Whisper model
  at startup to check the GPU while GPU acceleration is off.
- **Turning GPU on starts loading the model onto the GPU right away.** On
  Linux and Windows, loading now starts in the background once the GPU is
  chosen, instead of at the next dictation.
- **Flatpak: the interface matches the other packages.** The Flatpak carried
  an older CustomTkinter (5.2.2), so some interface fixes worked only in the
  other packages. Every package now uses 6.0.0.
- **Aura no longer bundles SciPy.** Its audio filters now use NumPy alone.

## [1.3.0] — 2026-10-20

### Added

- **A simple workspace, on by default.** Dictate and Settings share one clean
  panel. Basic settings cover the hotkey, microphone, English or multilingual
  speech, Premium model, GPU acceleration, Raw Transcript, and an Always on /
  Disappearing / Off indicator control. Show advanced settings restores the
  complete workspace; both views edit the same saved preferences and retain
  the existing Free/Ultra gates and one-time Ultra defaults. Free users have a
  persistent Upgrade to Ultra button with purchase and key activation; Ultra
  adds a Style tab when Raw Transcript is off. Raw Transcript remains off by
  default; turning it on skips filler-word cleanup and AI rewriting.

- **Windows: Aura offers a restart when it stops answering the hotkey.** If
  Aura stops handling key presses (seen once after the laptop woke from sleep),
  it logs when it happened and why, and a press now brings up a Restart
  dialog instead of doing nothing. The dialog closes by itself if Aura
  recovers.
- **Windows: diagnostics for the dictation pill and for sleep.** The activity
  log records where the pill is, which screen it is on and whether it is
  drawing, plus display on, off and dimmed, sleep and wake, so a pill that
  goes missing can be explained.

### Changed

- **The Disappearing indicator now uses the glassmorphic pill on every platform.**
  Choosing **Disappearing** in Settings shows the same glassmorphic pill (`Raw`,
  live waveform, `Shift+Esc` cancel hint, and `Processing…`) during dictation
  and hides it completely when idle, with live switching in Settings.
- **Consistent panels across Linux, Windows, and macOS.** Outer panes share a
  surface and rim; inset cards use one smaller radius and hairline. The native
  glass backdrop and live audio rendering are unchanged. The recording area
  keeps its status and a compact hotkey chip without an instructional footer;
  the basic Dictate view opens its microphone test only when requested. The
  recording controls and tab positions stay fixed between pages; unboxed
  content has one side inset. First-time advanced settings show a loading
  view while controls are built in responsive batches. The advanced-mode
  simple footer keeps the advanced toggle and version/tier; advanced mode
  keeps its toggle inside Settings without a duplicated footer. Scrollbars
  throughout the app share a visible resting thumb and brighter hover, and
  hide the thumb when the content fits.

- **Settings shows only what most people need.** Microphone, audio ducking,
  speech model, GPU, language, cleanup, hotkey and the overlay switch stay up
  front. Backend, Chunk Processing, hotkey devices, UI scale, update channel,
  overlay tuning and the benchmark moved into a collapsed **Advanced** section,
  and each part of it opens on its own. Nothing was removed and every setting
  keeps its value.
- **The Mic Test moved to the Dictate tab,** next to the dictation it checks.
  It stops by itself when you leave the tab or start dictating.

### Fixed

- **Windows: the dictation pill no longer disappears behind other windows.**
  Windows sometimes ranked the always-on-top pill below the app you were in,
  hiding it. The pill now puts itself back on top within about two seconds,
  without taking focus, and the activity log notes each time it happened.
- **Windows: hotkey freezes are logged with their cause.** A press that
  keeps Aura busy for 5 seconds or more is recorded with what Aura was doing
  from the start, not only at the end.
- **Linux Flatpak updates install in place and Settings includes a Check for Updates button.**
  Standalone GitHub Release Flatpak installs now download, verify, and install
  updates directly inside Aura (**Install Update**) instead of handing the
  bundle to external software centers, and **Check for Updates** is available
  in **Settings → Advanced → System** as well as the Linux tray menu.
- **Vocabulary editors no longer trap page scrolling.** Text fields hand
  vertical scrolling to the containing page when their contents fit or they
  reach the top/bottom; longer lists and horizontal text scrolling still work.
- **The macOS mic button stays sharp on Retina screens.** A native image
  layer presents the shared button artwork at the display's backing resolution;
  the Tk canvas remains its click target. The extra inner highlight arc is gone.
- **Mic Test and Gamer Mode card borders stay continuous.** Bottom spacing no
  longer uses transparent spacer widgets that paint over the card's hairline.
- **Advanced panes keep their rounded edges and matching background.** The
  cached simple page is retired only after its replacement is mapped, so it
  cannot cover the panel's corners. Secondary pane curves fit the existing
  page inset without adding side padding.
- **macOS waveform placement follows the layout.** Height-only window resizes
  and moved containers no longer leave the native wave over the record button.
  Layout events update its bounds without adding an idle polling loop.
- **Simple settings use the app's shared state.** Removing the legacy duplicate
  state definition keeps model and microphone controls available while idle
  and correctly defers their changes during a dictation.
- **macOS permissions and Ultra setup flow.** Activating Ultra now shows live
  download progress for the recommended Large v3 Turbo Q5 speech model, skips
  the permissions checklist when hotkeys are already live, auto-closes the
  post-activation permissions card once missing permissions are granted, and
  re-runs the one-time Ultra setup if a license is removed and re-activated.
- **Periodic update checks while running.** Long-running Aura sessions now
  re-check for app updates every 6 hours in the background instead of only at
  startup.
- **The desktop asks one question at a time on first run, and the tour says
  what is coming.** The Flatpak's shortcut request is answered first; the
  question whether Aura may type in every app waits for it (up to a minute).
  The tour's first card names the questions still to come.
- **Typing into every app recovers by itself.** When the desktop's
  remote-control session fails to start, or a restarting portal drops it, Aura
  tries again after 5, 30 and 120 seconds before asking you to switch it off
  and on.
- **The AppImage tells the desktop who is asking.** It registers as Wayfinder
  Aura with the desktop portal (xdg-desktop-portal 1.19 or newer), even when
  started from a file manager.

## [1.2.0] — 2026-10-05

Linux: dictation for gamers on every desktop.

### Added

- **Windows downloads.** Every release now carries the Windows installer
  (`WayfinderAura-Setup-<version>.exe`, Windows 10 and 11, x64). It isn't
  code-signed yet, so SmartScreen asks once: **More info → Run anyway**.
- **Choose Stable or Beta updates** (Settings → System → Updates). Beta
  offers the newest build of Aura, as often as daily; Stable offers tested
  releases every few weeks.
- **Install Update installs it for you.** On the Mac the new version is
  checked (same developer, notarized by Apple), swapped in and reopened, so
  there's no dragging into Applications; Windows and the AppImage update in
  place too. Aura waits for a dictation to finish first, puts the previous
  version back if the new one doesn't start, and falls back to the download
  when it can't install itself (Flatpak, no write access).
- **Crash reports from Beta.** When a beta crashes or hits an error, it
  tells Wayfinder the kind of error and where in Aura's code it happened,
  so it gets fixed: never the error message, audio, dictated text or
  settings (see PRIVACY.md). On by default for Beta, off for Stable;
  Settings → System → Send crash reports.
- **Aura types into every app on Wayland desktops.** On KDE Plasma (GNOME 45+
  is expected to work but is not yet verified) the desktop's remote-control
  (RemoteDesktop) portal delivers the keys, so native Wayland apps receive
  dictation too, not only X11/XWayland windows. The desktop asks once;
  Settings → System → "Type into every app" turns it off; a decline (Esc
  included) is shown on the Dictate tab and turns the switch off, so turning it
  back on asks again. X11 sessions and SteamOS Game Mode keep
  xdotool; ydotool and wtype remain fallbacks for AppImage and source installs
  when the portal is unavailable.
- **Gamer mode on Linux.** The Games tab and game-chat dictation now run on
  Linux: games are recognised by their window (Wine/Lutris exe names, Proton
  `steam_app_<id>`, SteamOS Game Mode). Dark Age of Camelot (Eden) is typed
  into the chat box you opened and sent with Enter.
- **Cancel a recording from any app** (default Shift+Esc; Esc where Aura sees
  keys) while it is still recording: the audio is discarded and nothing is
  typed.
- **Vocabulary card (Ultra).** Settings has a card for your names and terms
  (comma-separated or one per line) and for Heard / Write-as corrections, which
  apply in a single pass.

- **Vocabulary fixes near-misses of your words (Ultra).** The speech model
  rarely misspells a rare name the same way twice (Large v3 Turbo Q5 wrote
  "Aeron" and "Arrhawn" for "Arawn"), so a word that sounds like one of your
  vocabulary words and looks close is written your way, after transcription
  and again after cleanup. Real English words (the 60,000 most common) are
  never changed: a name heard as one ("Iran") still needs a correction, and
  two of your words that sound alike are never swapped. A lowercased name
  gets its spelling back ("pytorch" → PyTorch). The Dev and Casual styles do
  the same for their built-in lists, and Dev now knows AI model and tool
  names (Qwen, Ollama, DeepSeek, Grok and Groq, kubectl, …).
- **Ultra switches on its recommended setup once.** The first time an install
  becomes Ultra, GPU acceleration turns on (Apple silicon, NVIDIA, AMD),
  Chunk Processing goes to Auto, text cleanup turns on, and with the GPU on
  Large v3 Turbo Q5 becomes the speech model (downloaded if needed, then
  switched to). It never runs again, so later choices stick; installs that
  were Ultra before keep their settings.
- **Setup recommends Large v3 Turbo Q5 for Ultra on a GPU** (574 MB, the
  same accuracy as the 1.6 GB Turbo), matching the app's Ultra setup. Setup
  now fetches every Ultra speech model like the in-app model manager: from
  the Models CDN with your licence, never from a public mirror.
- **Free removes um/uh out of the box.** Text cleanup is on for new installs;
  with the Normal style it removes filler sounds instantly and runs no model.
  Cleanup models are for the Ultra writing styles, so Free no longer shows a
  model manager or loads one.

### Changed

- **The macOS design on Linux:** the Mac's shader ribbon and glass palette
  (the previous ribbon remains with `WAYFINDER_LINUX_MAC_LOOK=0`), header brand
  mark, a quiet hairline mic button, labels that fit at any zoom, a smoother
  benchmark bar. The recording ribbon runs at 30 fps on desktops (15 fps on
  Steam hardware). Zoom defaults to the desktop's own scale and rescales in one
  frame; the idle ribbon drifts slowly while another app has focus and stops
  when hidden.
- **Get Update on the Linux Flatpak downloads the new bundle;** open the file
  to install it (an AppImage that cannot replace itself downloads the new
  AppImage). The banner no longer points at a software center that cannot
  update a GitHub install.

- **Minimal is now Normal.** Normal removes um/uh and doubled small words
  instantly and needs no model; your saved style carries over. Styles the
  selected cleanup model cannot do are greyed out, with the reason.
- **A model you download becomes the active model at once** (queued until
  idle if you are mid-dictation).
- **The Accuracy Mode control is gone.** whisper.cpp decodes greedily
  everywhere: beam search never beat greedy in testing and only added time.
  "[sound of wind]"-style annotations are stripped from transcripts.
- **The cleanup model stays loaded only when the style needs it.** On Normal
  no cleanup model is held in memory; picking a style warms it in the
  background.

### Fixed

- **Mac: Aura idles at about 0.5% CPU on every tab.** On Settings, History
  and Style the waveform was redrawn in Python, about 37% of a core on a Mac
  Studio. It now uses the Mac's own renderer there too, and steps aside only
  while a dropdown list or notice is drawn over it. Nothing is redrawn behind
  the Ultra panel, which covers the whole window.
- **Windows: pasting into VS Code and other Electron apps pastes the
  dictation, not your old clipboard.** Aura now puts your clipboard back
  0.8 s after Ctrl+V, as on the Mac, instead of 80 ms later. A paste that
  starts sooner waits for that, and quitting Aura gives the clipboard back
  first. If you copied something new in the meantime, it's kept.
- **Windows: a slow microphone release no longer forces a restart.** Closing
  a mic stream can take a moment on Windows. Aura now waits up to 5 s and
  carries on once it finishes, instead of asking you to restart Aura.
- **A muted or switched-off mic is named as the problem.** When the mic sends
  pure digital silence (a muted USB headset, a wireless headset turned off
  with its dongle still plugged in), Aura now says "Your mic … sent no sound
  at all — it may be muted or switched off" instead of asking you to speak
  closer. Quiet audio from a live mic keeps the no-speech message, and a mic
  name containing words like "Type-C" no longer reads as a paste failure.
- **Aura uses about a sixth of the CPU while it waits.** A CustomTkinter
  theme check ran 33 times a second although Aura is always dark, and each
  text box checked its scrollbars 5 times a second. On the Mac, menu-bar
  actions now wake the app themselves, so its idle check runs once a second.
  Main process on a Mac Studio: ~2.7% → ~0.5% of a core, window shown or
  hidden.
- **Mac: the hotkey works as soon as macOS allows it, and Aura says when it
  can't.** On a new Mac, Right Option could stay dead after every permission
  was allowed, and the banner's buttons seemed to do nothing:
  - Aura now checks that keys actually reach it. When macOS hasn't applied a
    permission yet, the banner says so and offers **Relaunch Aura**.
  - Aura retries by itself every few seconds, so allowing Accessibility in
    System Settings takes effect without a restart.
  - A second "allow" no longer clears a switch you just turned on.
  - **Recheck** answers "Still off" when nothing changed, and
    **Permissions…** always opens the checklist.
  - If macOS pauses Aura's keyboard listener, Aura replaces it at once.
  - The activity log records each permission change and the macOS version,
    so a report shows what happened.
- **Long chunked dictations keep their words at the chunk boundaries.** The
  prompt for each piece no longer ends on the half-heard word at the cut, the
  join matches the overlap even when that word came out wrong, and a piece
  that comes back nearly empty is heard again without the prompt. Auto on
  Large v3 Turbo Q5: 8.2% → 5.7% word errors on 2-minute dictations, where a
  single pass lost up to half the words (docs/EVAL-2026-09-30-chunking.md).
- **Flatpak model downloads persist across restarts.** Earlier builds saved
  them where the sandbox discards them, so every start fell back to the bundled
  Base.en and the models had to be downloaded again. Models an earlier build
  kept in a persisted location are moved over automatically.
- **Audio ducking is more reliable in the Flatpak,** and the duck amount now
  accepts 0 to 100.
- **XWayland dictation no longer comes out in ALL CAPS or loses its first
  letter,** and the typing speed you choose is honoured instead of always
  "instant".
- **Typing stops with a clear message when a modifier key is still held**
  ("A Shift, Ctrl, Alt, or Super key is still held. Release it, then dictate
  again; the transcript was not typed.") instead of typing a corrupted
  transcript.
- **A dead portal session no longer swallows dictation.** If the desktop's
  portal stops accepting keys (a portal backend restart), Aura logs it and uses
  the normal typing tools instead of reporting "Text inserted" with nothing
  typed.
- **The portal paste restores your clipboard.** Characters the keyboard layout
  has no key for (é on a US layout, emoji) are pasted, and the text that was on
  the clipboard is put back afterwards; it used to be left holding the
  dictation.
- **Setup recognises the portal** as a working typing backend (it reported "No
  text injection backend" once the portal was approved), and **Aura retries the
  portal for about 20 seconds** if the desktop is still starting it,
  before settling for xdotool.
- **Gamer mode pastes into Steam games it does not list.** Unlisted Steam
  games (Proton `steam_app_*`) and not-recommended ones used to fall through to
  keystroke typing, where letters are keybinds; they now get the clipboard paste
  the listed games use, and stop if the game leaves the front first. Other Wine
  windows (Notepad, launchers) keep normal typing. The Games tab tells Dark Age
  of Camelot players to press Enter to open chat first.
- **Gamer mode's xdotool typing is hardened** (X11 sessions, SteamOS Game Mode,
  or a declined portal): a warm-up key and Shift release under XWayland, a
  timeout that scales with the message instead of cutting off long ones, Return
  and Ctrl+V always released, and errors that no longer carry the dictated text.
- **Gamer mode works while a GameMode game runs.** On AppImage and source
  installs the GameMode pause (Lutris and Proton register games automatically)
  swallowed the record shortcut in exactly the games Gamer mode is for. With
  Gamer mode on, a Ctrl/Alt shortcut (the default Ctrl+Alt+Space) now goes
  through; single-key shortcuts such as F3 still pause, and the first ignored
  press logs why.
- **The AppImage tour downloads the free Base model first.** The AppImage
  carries no speech model, so a clean install's test dictation failed; the
  tour now offers the download, as on macOS and Windows.
- **The Style tab icon follows a license change** (the padlock stayed after
  activating Ultra until a restart), **the recording hint promises Esc only
  when something listens for it**, and **the pill no longer clips its right end**
  after switching to the wider Normal badge.
- **The cancel shortcut never grabs a bare Escape.** A config with no cancel
  modifiers leaves the portal trigger empty for the desktop's shortcut editor
  instead of binding Escape in every app.
- **Get Update links are pinned to this repository** (a download or release
  page outside `github.com/wayfindercollective/wayfinder-aura/releases/` is
  refused), and **a failed update check is retried** instead of being cached
  for a day, so being offline at login no longer hides an update.
- **Linux cloud cleanup uses current models.** Anthropic cleanup defaults to
  `claude-haiku-4-5-20251001` (Claude 3 Haiku was retired and every request
  failed), the OpenAI and Anthropic menus list current models, and retired model
  IDs saved in your config are migrated to their replacement.
- **Loopback requests to Aura's own servers bypass HTTP proxies.** With a proxy
  configured, dictation audio and cleanup text went through it, and dictation
  broke when the proxy could not reach your loopback.
- **The resident cleanup server (llama-server) is keyed per launch and hides
  `/slots` on Linux,** so a web page cannot reach it over loopback (macOS
  already did this).
- **Keys typed into games through Wine arrive intact:** Shift is pressed as
  on a keyboard (KWin 6.4 dropped it for XWayland windows), and ( and ) use
  the main keys Wine understands.
- **Wine focus left on a launcher window after Alt+Tab** is handed back to
  the game before Gamer mode types (Dark Age of Camelot; the Games tab names
  Wine's UseTakeFocus=N as the permanent fix).
- **A stale Alt/Shift state from XWayland no longer blocks or shifts a
  dictation** ("…BUGS>" instead of "…bugs.").

## [1.1.8] — 2026-08-26

Faster local dictation, dependable sandbox integration, and clearer update
behavior.

### Added

- **Local cleanup models can stay loaded between dictations,** substantially
  reducing repeated cleanup latency, while a save-memory option is retained.
- **Flatpak hotkeys use the desktop's GlobalShortcuts portal,** show the
  compositor's live bindings, and open the desktop shortcut editor instead of
  presenting settings that cannot take effect.
- **Installed users are notified when a newer applicable GitHub release is
  available,** while Flathub installs follow Flathub's managed update channel.

### Changed

- **Downloaded speech and cleanup models are verified against pinned
  fingerprints,** size-bounded, and kept on secure connections across
  redirects.
- **CPU-versus-GPU benchmarks warm models first,** separate one-time loading
  from processing, and retire stale results when a model is unavailable.

### Fixed

- **Flatpak audio feedback is isolated from microphone capture teardown** for
  more reliable repeated dictation.

## [1.1.8-beta.1] — 2026-08-04

### Added

- **Chunk Processing now supports Off, Auto, and On.** Auto is the first-run
  Ultra default: recordings under 30 seconds remain one Whisper request, while
  longer sessions begin with a 30-second segment and continue in the tested
  15-second/2-second-overlap profile. Existing Off/On preferences are preserved.

### Changed

- **New installs start with LLM post-processing disabled.** Raw Whisper output
  is the fastest and least surprising first experience; cleanup and Style
  transformations remain opt-in. Existing installs retain their saved choice.

### Fixed

- **Packaged Vulkan inference no longer inherits PyInstaller's private library
  directory.** On AMD this reduced Turbo Q5 transcription from roughly eight
  seconds to under half a second and also accelerated local Gemma cleanup.
- **Whisper server recovery can no longer starve its CLI salvage path.** A
  failed restart gets a fresh bounded fallback window instead of returning an
  empty transcription after the server deadline expires.
- **AppImage inference paths follow the current mount.** Saved paths from a
  disconnected prior AppImage no longer break downloads, benchmarks, Whisper,
  or local cleanup with `Transport endpoint is not connected`.
- **Opening and closing inline Settings panels no longer multiplies row
  spacing at HiDPI scales.** CustomTkinter pack padding is restored in logical
  units instead of being scaled twice.
- **The overlay remains above the Plasma panel at low screen positions.** KDE
  Wayland placement now explicitly restacks Aura after positioning, while the
  Flatpak's XWayland path restacks after native geometry changes.
- **The overlay position control reaches the physical screen bottom.** Its
  transparent glow may extend off-screen so the visible pill no longer stops
  short of the selected edge.
- **Custom vocabulary survives cleanup in every writing style.** Minimal,
  Professional, Casual, Dev, and Personal now protect user-provided spelling
  through both full prompts and the packaged `llama-simple` cleanup path.

## [1.1.7] — 2026-08-01

### Fixed

- **Model downloads now verify HTTPS correctly in portable Linux packages.**
  AppImage and Flatpak builds explicitly bundle and select a current CA trust
  store before license, catalog, cloud, or model-download traffic begins. This
  fixes `CERTIFICATE_VERIFY_FAILED` on Bazzite/Fedora and SteamOS without
  weakening TLS verification.
- **AppImage startup no longer depends on tmpfs capacity.** The large
  PyInstaller payload extracts into Wayfinder Aura's private, disk-backed user
  cache, avoiding failures when `/tmp` is a small RAM-backed filesystem.
- **Release artifacts prove real certificate trust before publishing.** CI now
  performs a verified production-CDN handshake from the finished AppImage and
  installed Flatpak, and rejects AppImages missing their CA bundle.

## [1.1.6] — 2026-07-31

### Fixed

- **AppImage dictation now records through the desktop PipeWire graph.** Frozen
  builds prefer the host's killable `pw-record` client instead of opening a raw
  ALSA device already owned by PipeWire, which previously produced silent
  recordings or wedged the microphone on Bazzite/SteamOS. Host `parec` remains
  a fallback for PulseAudio systems; ALSA-only distributions retain their
  PortAudio fallback.
- **Flatpak microphone capture uses its pinned Pulse/PipeWire boundary.** Both
  package formats now run release-blocking input smoke tests against the same
  capture helpers used by dictation and Mic Test.
- **Manual microphone choices survive device refreshes.** Friendly desktop
  source names are no longer overwritten with transient PortAudio names, and
  Auto-detect remains Auto-detect across restarts.

## [1.1.5] — 2026-07-31

Rendering + host-integration fixes from the first real customer-path install
of 1.1.4 (download from the site → run) on a 200%-scale KDE desktop.

### Fixed

- **Mic-test playback was silent in the AppImage on Bazzite/Fedora.** AppImage
  playback now uses the host's Pulse/PipeWire client with bundle library paths
  scrubbed, while its proven recording stack remains self-contained. Flatpak
  stays entirely within its pinned runtime. The completed AppImage and Flatpak
  both exercise their exact playback paths before publishing.
- **CPU-only now means CPU-only in packaged builds.** Free installs and Ultra
  users with GPU acceleration disabled invoke independently linked CPU Whisper
  and llama.cpp binaries. They never initialize Vulkan first, so a broken or
  unsupported GPU cannot crash the supposedly CPU path. The Steam Deck's Zen 2
  instruction baseline is also explicit instead of inherited from the build
  machine.
- **Free-tier restrictions are enforced at runtime, not just hidden in the
  interface.** Free is Base/Base.en transcription on CPU with local cleanup;
  GPU acceleration, other speech models, large cleanup models, Style/voice
  profiles, custom vocabulary, cloud/Faster-Whisper backends, and chunked
  recording require Ultra. Stale or hand-edited settings are repaired before
  any backend starts.
- **Benchmark results now expose the upgrade tradeoff.** Base transcription
  timing is always shown, and supported machines compare the current CPU path
  with an explicitly labeled Ultra GPU preview rather than showing cleanup
  timing alone.
- **Audio-processing modes are now meaningfully distinct and package-tested.**
  Light safely normalizes, Medium also filters low-frequency rumble, and Heavy
  adds conservative noise gating. Stationary noise is no longer amplified into
  likely Whisper hallucinations, and the settings tooltips describe when each
  mode is useful.
- **Chunking defaults favor accuracy.** One-shot transcription is now the
  default. Ultra users can opt into chunked processing for long recordings;
  its tested default is 15-second chunks with 2 seconds of overlap to reduce
  boundary word loss and duplication.
- **Steam Deck setup is rootless and hardware-aware.** Desktop Mode now shows
  Deck-specific back-button guidance, while the optional helper installs from
  the GitHub Flatpak release and manages Desktop/Game Mode without unlocking
  SteamOS or installing system Python packages.
- **Text rendered 2× too large on HiDPI desktops (AppImage).** The bundled
  Tk 8.6.12 converts pixel font sizes through the screen DPI while Xft
  renders them at the `Xft.dpi` resource (192 on 200% desktops) — every
  widget font inflated 2× while widget dimensions stayed put (verified with
  widget-level probes; Tk 8.6.13+ renders pixel-exact, which is why
  from-source builds always looked right). The app now sets Tk's
  pixels-per-point from `Xft.dpi` at startup, making the AppImage render
  identically to the approved from-source look on every machine. Font size
  tokens are unchanged.
- **Overlay stuck mid-screen; placement/position controls did nothing
  (AppImage on KDE).** KWin placement shelled out to `qdbus`, which is named
  `qdbus-qt6` on Fedora and — worse — died loading the bundle's older
  libstdc++ from the inherited `LD_LIBRARY_PATH`. Placement now talks to
  KWin's scripting API in-process via Qt D-Bus (no host binary at all), with
  a host-clean `qdbus`/`qdbus6`/`qdbus-qt6` fallback.
- **Host tools launched with the bundle's libraries.** Every host-binary
  spawn (ydotool, xdotool, systemctl/pkexec, pactl/paplay, xrandr,
  kscreen-doctor, xdg-open for the Get Ultra checkout link, desktop-database
  refreshers) now runs with a scrubbed environment that strips
  bundle-owned path entries — the class of failure behind "browser doesn't
  open" / "mic list empty" reports on newer distros.

### Added

- **The product typeface ships with the app.** The UI font is now DejaVu Sans
  by decision — the typeface the product was actually designed and approved
  against (the nominal Inter/JetBrains Mono families were never installed
  anywhere, so fontconfig had silently substituted DejaVu all along). It is
  bundled (with JetBrains Mono for the status overlay) and exposed to
  fontconfig on top of the host's fonts, so the same build no longer looks
  different on every distro (1.1.4 rendered Noto on Fedora).
- **Coarser UI-scale stepping.** The header −/+ buttons now step 25% per
  click (the Settings slider remains the fine control) — dropping from 200%
  no longer takes a dozen full-relayout clicks.

## [1.1.4] — 2026-07-30

### Added

- **AppImage self-integration:** first launch adds a menu entry + icon
  pointing at the AppImage's current location; idempotent and self-repointing
  when the file moves. ("I don't see an icon or install" — fixed.)

### Fixed (release pipeline)

- The v1.1.3 release surfaced and closed four silent release-killers, now
  permanently gated in CI: Vulkan-less inference binaries (jammy needed modern
  Vulkan-Headers), strip-corrupted numpy openblas (strip=False; jammy binutils
  mangles 64KB-aligned libs), a PortAudio native crash on zero-audio machines
  (CI gate runs a null-sink audio server; app-side guard tracked), and — the
  gate that catches them all — every release AppImage must now literally BOOT
  under xvfb before anything publishes.

## [1.1.3] — 2026-07-30

Field-driven reliability release: a full "act as a customer" session on a
Fedora Atomic (Bazzite) machine surfaced and fixed every barrier between
downloading the app and dictating with it. Reviewed and live-verified end to end. 1461 tests.

### Fixed

- **Startup crash on newer distros:** gi/GLib import failures (AssertionError
  on GLib 2.88 hosts) no longer kill the app; CI now bundles matched
  PyGObject + GI typelibs so portal shortcuts genuinely work.
- **Icons in frozen builds:** asset resolution is `sys._MEIPASS`-aware.
- **Immutable-distro setup:** Atomic hosts (`/run/ostree-booted`) never get
  `dnf` attempts; bundled runs no longer demand build tools or a system
  ydotool; guidance uses `rpm-ostree` wording.
- **Silent no-op typing:** the bundled ydotool client is gone (host-client-only
  policy — a mismatched client "types" into a device nothing reads and exits
  0); ydotool readiness and socket selection are connect-probed (DGRAM-aware);
  "backend unavailable" is surfaced as uncertain delivery instead of success,
  and Game Mode's paste retry is suppressed for it to prevent duplicates.
- **wtype refusals:** compositor refusal (GNOME always; KWin can revoke) now
  falls back to ydotool at injection time, with a session cache and a clear
  enable-hint when no fallback exists.
- **Model selection:** license-aware everywhere — Setup can't count an
  Ultra-gated weight for a free install, the wizard recommends free models to
  unlicensed users, the best installed usable model is auto-selected on load
  (stale AppImage-mount paths self-repair), and recording with no usable model
  is refused with a download CTA instead of typing nothing.
- **Overlay in packaged builds:** the app binary doubles as the overlay via an
  `--overlay-subprocess` sentinel (shipped builds previously had NO overlay);
  the forced CTk fallback (hard black edges on Wayland) is gone; the KWin
  placement script is position-only; persistent mode uses static window
  geometry with the pill painted centered (no more clipped edges); boot maps
  invisible until placement lands.
- **Mic test playback:** retries at the output device's native rate.
- **Whisper noise annotations:** "[audience noise]", "(clapping)" and the whole
  bracketed/parenthesized family are stripped; dictated brackets survive.
- **GPU detection:** the device probe finds the bundled/configured whisper-cli
  (AppImages on discrete-GPU machines reported "No discrete GPU").

### Added

- **One-click typing setup:** the Setup wizard self-provisions a user-level
  ydotoold service (host binary + `/dev/uinput` ACL + systemd --user; no
  root), reusing an existing user unit when present and verifying delivery by
  connecting to the exact socket it owns.
- **Auto press Enter after dictation** (opt-in, Settings → System): dictate →
  text lands → Enter fires — chat messages send hands-free.
- **New-install hotkey defaults:** Ctrl+Alt+Space (record) / Ctrl+Alt+Enter
  (style), with Super rendered as "⊞ Win"; Space and Enter join the hotkey
  dropdown. Existing configs keep their saved chords.
- **Overlay field debugging:** `WAYFINDER_OVERLAY_DEBUG=1` geometry traces and
  `WAYFINDER_OVERLAY_DEBUG_GRAB` buffer dumps.
- **Release guardrails in CI:** the AppImage job fails loudly if Vulkan
  silently fell back to CPU (spirv-headers now installed), if gi/dbus or GI
  typelibs are missing from the bundle, or if a ydotool client sneaks back in.
- **Vulkan GPU inference in the Flatpak:** the long-standing "toolchain bug"
  (undefined matmul_id_subgroup_* at link) was actually fork-ENOMEM during
  shader generation on CI runners; with always-overcommit + swap headroom in
  CI, the primary whisper/llama modules build GGML_VULKAN=ON — the free-tier
  GPU-on-Tiny/Base promise now holds on Flathub. CPU fallback binaries remain
  for machines with broken Vulkan.

## 1.1.0 verification pass (shipped in v1.1.0)

Ship-readiness verification pass — defects found by a code audit + model review
and fixed test-first, plus test infrastructure to guard the fixes. The full
gating suite is green.

### Fixed

- **Wedged-chunk salvage:** a wedged transcription chunk now salvages against a
  correctly resolved whisper-cli binary (a real in-module resolver, not a blind
  string replace), so a server-only install recovers the chunk instead of
  silently dropping its words.
- **Chunk-drop traceability:** a failed chunk save is now counted and surfaced
  as an activity-log warning, so an intermittent missing section in a long
  dictation is traceable instead of an invisible hole.
- **GPU state race:** the GPU retry/CPU-fallback state shared between the chunk
  workers and the GPU-probe thread is now serialized under a lock, and the retry
  backoff exponent is clamped (fixes a crash on a pathologically flapping GPU).

### Changed

- **GPU upsell nudge:** the free-tier "try GPU" nudge after a long CPU dictation
  is now gated on cached GPU detection — suppressed on GPU-less machines, still
  offered on the Steam Deck's integrated GPU.

### Added

- **Golden-audio ASR harness:** a deterministic, synthetic (license-clean)
  golden-audio corpus + generator and an opt-in accuracy test that transcribes
  it with the real whisper-cli and asserts per-clip Word Error Rate ceilings and
  key-phrase survival.
- **Soak / leak-detection harness:** a standalone tool that hammers the real
  transcription → post-processing pipeline for many iterations and watches for
  whisper-server / llama subprocess leaks and orphaned processes.
- Characterization tests pinning the adaptive request-timeout behavior, and a
  `perf` test marker so load-sensitive wall-clock tests run locally/nightly
  instead of flaking the gating run.

## [1.1.0] - 2026-06-10

First public release of Wayfinder Aura.

### Added

- Local voice dictation with whisper.cpp — hotkey-triggered, on Wayland and X11.
- Steam Deck support: SIGILL-safe CPU build, R4 trigger socket, system tray,
  and font/scaling fixes.
- Stable microphone selection by device name — survives PipeWire device
  renumbering.
- Game-aware hotkeys: dictation keys pause while a Game Mode game is running.
- Default hotkeys **Super+F2 / Super+F3** to avoid in-game F-key collisions.
- Tone-aware local post-processing with Gemma 3 1B as the default model.
- System tray integration and configurable typing speeds.

[Unreleased]: https://github.com/wayfindercollective/wayfinder-aura/compare/v1.1.8...HEAD
[1.1.8]: https://github.com/wayfindercollective/wayfinder-aura/releases/tag/v1.1.8
[1.1.0]: https://github.com/wayfindercollective/wayfinder-aura/releases/tag/v1.1.0
