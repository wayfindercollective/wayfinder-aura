# Speech prompt evaluation, 2026-12-28

v1.3.2-beta.17 on a KDE desktop turned a 15 second message into "and" with the
Coding style and into "I'm not gonna," with Text. Why, how often, and what fixes it?

Run on the Mac Studio (M3 Ultra) against the bundled whisper-server with the
app's own request (greedy, no temperature fallback). 160 recordings of real
people from LibriSpeech dev-clean (40 speakers, 4 to 29 s), plus 60 synthetic
clips with 33 coding terms. "Lost" is a result with under 60% or over 150% of the
words spoken.

## Result

Base (EN), the free model, on Linux's request form:

| Prompt | Word errors | Lost, of 160 | No end mark, of 160 | Coding terms, of 33 |
|---|---|---|---|---|
| none | 4.7% | 0 | 1 | 20 |
| Normal sentence | 4.6% | 0 | 1 | 21 |
| Email sentence | 4.6% | 0 | 1 | 22 |
| Text, as shipped (sentence + word list) | 8.3% | 1 | 29 | 19 |
| Text, sentence only | 4.6% | 0 | 1 | 22 |
| **Coding, as shipped** (sentence + word list) | **16.2%** | **13** | **37** | 20 |
| **Coding, sentence only** | **4.6%** | **0** | **1** | **24** |

- **The word lists do the damage, not the sentences**, and they did not even
  help with the coding terms they list.
- Large v3 Turbo Q5 on 60 of the recordings: the Text list 9.8% (one endless
  loop, 36 without an end mark) against 2.4% for its sentence; the Coding list
  2.3%, but 21 without an end mark, against 2.3% and 0. Coding terms: 25 with
  and without the list.
- The Mac and Windows request form, Base, 80 recordings: Coding list 5.9% and 2
  lost, Text list 5.0%; the sentences 3.9% and 4.0%, none lost.
- The user's own vocabulary is safe: 8 terms 4.5% to 5.0%, 40 terms 4.9%, none
  lost. So are the chat words of a game (4.9% to 5.2%, none lost, and the game's
  names come out better).

## What changed

1. The built-in Text and Coding lists are no longer sent to the speech model.
   They still correct a near miss in the text afterwards.
2. A safety net for every style. If a recording heard with a prompt has less than
   one word for every two seconds of speech in it, more than 6 words a second, or
   one phrase over and over for at least half of the text, it is heard once more
   without a prompt, and the second result is kept if it is clearly fuller, or no
   loop. Of the 3,580 results with a prompt in these tests it picks exactly the 22
   broken ones. 21 of them were also run without a prompt with the same settings:
   all 21 came back whole. The fastest real speech in the set is 5.2 words a second.
   Pauses in a quiet room don't count as speech, and a recording
   in which nothing was heard is left alone: in silence Whisper invents a sentence.
   "One phrase" fits 5 of the 7,243 texts stored from these tests, each a real loop.

## The first 30 seconds of a long dictation

A Windows user reported a 40 second dictation that kept only its last 12 seconds:
the first piece, exactly 30 seconds, came back as "The". On Mac and Windows, and
wherever the engine runs from the command line, Aura asked for text without
timestamps up to 30 seconds, because that is up to a fifth faster.

194 recordings of 30 seconds, cut from the same LibriSpeech readings (half read
straight through, half with pauses of 1 to 2 seconds), Base (EN), the Normal
prompt. "Lost" is a result with under 60% of the words:

| Length | Lost without timestamps | Lost with timestamps |
|---|---|---|
| 10, 15, 20 and 25 s (776 recordings) | 17 | 10 |
| 29 and 29.7 s (388) | 8 | 1 |
| **30 s** (194) | **49** | **1** |

- Without a prompt it still happens at 30 seconds (21 of 194), so the prompt is
  not the cause here.
- The engine Aura ships for Windows (whisper.cpp b4938, on the CPU) does the same:
  10 of 14 of these recordings came back with 1 to 15 words, with timestamps all
  14 whole.
- Large v3 Turbo Q5 lost none of 25 either way.
- Through the app's own code: 10 of 49 lost before, none after; with the engine run
  from the command line 7 of 25 before, none after.

Now only recordings up to 25 seconds go without timestamps. Short dictations stay
as fast as they were; a full 30 seconds takes 0.6 instead of 0.4 seconds on the
Mac Studio.

## Terminals

The same test found that an email dictated into Konsole vanished. On Wayland
Aura cannot see which window is in front, so it pastes with Ctrl+V, which a
terminal ignores. Aura now watches whether the window fetches the text.

Checked with Aura's delivery code against real Wayland windows, three emails into
each, with and without a clipboard manager running:

| Desktop | Fetched it | Ignored it |
|---|---|---|
| KDE (KWin 6.7) | KWrite, Firefox, Chromium | Konsole |
| GNOME (Shell 49) | Text Editor, Firefox, Chromium | GNOME Terminal |

- A window that takes the paste asks for the text within 60 ms of Ctrl+V. The two
  terminals never asked (12 of 12), and Aura showed the message instead.
- Firefox on GNOME did not take the very first paste after it opened, in both
  runs. Aura noticed without the clipboard manager and missed it with one, most
  likely because the manager read the text late, which looks the same.
- Aura then pressed Space and Backspace, and the user's own Ctrl+Shift+V put the
  email on one line, unharmed (12 of 12). It no longer presses them: the window
  need not be a terminal. On KWin 6.8 and 6.7 the Space clicked a focused button
  in Firefox, and in Xonotic the Backspace dropped a weapon. A shell takes the
  next key literally, so the message asks the user to press Space first; a paste
  without it shows "^[[200~" on the command line and runs nothing.
- 17,400 characters with accents and Japanese arrive unchanged through Tk 8.6, the
  version Aura ships, and the user's clipboard comes back. Tk 8.6 cannot cut a text
  of more than 2,600 bytes inside an emoji, so Aura leaves such a text to Tk and does
  not watch it.

## The clipboard in the background

A test of the built app found the old clipboard was never put back on KDE
(8 of 8), and three times an earlier dictation replaced what the user had just
copied. KWin hands Aura's X11 window the Wayland clipboard only while an X11
window is in front. From behind, Tk reads its own last text or nothing. It also
thinks it still owns the clipboard, so its ordinary write does not claim it
again and never reaches the desktop.

Aura now reads the clipboard through the compositor's data-control protocol
(KWin, wlroots) and claims it again before each write. Where it cannot read it,
on a Wayland desktop other than GNOME with no X11 window in front, it takes its
own window's reading only if another program holds the X11 clipboard: what Aura
put there itself is often the last dictation.

Checked with Aura's delivery code against real windows, another program or a
Ctrl+C in KWrite holding the clipboard before each dictation. Windows: KWrite
(Wayland and X11), Firefox, Konsole on KDE; Text Editor, Firefox and GNOME
Terminal on GNOME.

| Desktop | Dictation arrived | Clipboard as before |
|---|---|---|
| KDE, KWin 6.7 | 15 of 15 | 15 of 15 |
| KDE, KWin 6.8 | 15 of 15 | 15 of 15 |
| GNOME (Mutter 49) | 10 of 10 | 10 of 10 |
| KDE with no data-control, as in the Flatpak on 6.8, before | 13 of 15 | 9 of 15 |
| KDE with no data-control, as in the Flatpak on 6.8 | 15 of 15 | 6 of 15 |

In the Flatpak-like rows every copy made in an X11 app came back. The rest were
made in Wayland apps and cannot be read there: the new dictation stays on the
clipboard. Before the change an earlier dictation replaced the user's copy three
times, and the two long texts with an emoji pasted the user's copy instead of
the dictation (which also left that copy in place).

One case is left there: after a copy in an X11 app and a later one in a Wayland
app, the X11 window still reads the X11 copy, and that older text comes back.
The clipboard portal would close it and is not used yet.

A copy Aura has put back is trusted on the next dictation too, so it comes back
after every dictation in a row. A dictation, also one copied with the Copy
button, is never taken for the user's copy.

Tk 8.6, which the Flatpak uses, can damage one emoji of a long text it hands
out, when the emoji happens to straddle a 4,000-byte step. Such a copy is still
put back: holding it back lost the whole copy every time.

## KDE's stuck modifiers

A test keyboard grabbed KWin's keyboard, as an on-screen keyboard does, and sent
a modifier state with no key behind it. KWrite, typing through the portal.

| | KWin 6.7.6 | KWin 6.8.4 |
| --- | --- | --- |
| Nothing held: keys tapped before typing | none | none |
| Alt stuck: KWin reports it, Aura clears it, text whole | yes | yes |
| Ctrl stuck: the same | yes | yes |
| Alt stuck and nothing cleared: text | all lost | all lost |

Asked through a security context, which is how a Flatpak connects, KWin 6.7.6
and 6.8.4 both report held modifiers. 6.7.6 also lets such a client read the
clipboard, so the Flatpak there does as well as the other builds. 6.8.4 does
not, so the Flatpak's clipboard limit above holds from 6.8 on. KWin's source
shows that 6.6 is the first to answer an ordinary app about held keys; older
ones cannot be asked, and Aura taps there as before.

The on-screen keyboard can echo the tap back late and put the key on again.
Sentences that arrived whole, Alt or Ctrl stuck, on 6.7.6 and 6.8.4 together:

| Echo late by | One tap | Ask again, then tap slower |
| --- | --- | --- |
| none | all | all |
| 0.1 s | 0 of 4 | 16 of 16 |
| 0.25 s | 0 of 16 | 16 of 16 |
| 0.45 s | none | none, and Aura says nothing was typed |

At 0.1 s the one-tap runs mostly could not be set up, the key being stuck from
the run before, so only 4 count. An email paste gets the same check before its
Ctrl+V.

The table is typed sentences only. With a late echo an email's Ctrl+V can type
"v" instead of pasting, stuck key or not. That is older behaviour, not changed
here. The test keyboard delays only the modifiers, so a real one may not do it.

An echo later than the 0.3 s Aura waits for it (0.8 s in the test) still loses
the text unnoticed. The latest seen on a busy desktop was about 0.1 s.
