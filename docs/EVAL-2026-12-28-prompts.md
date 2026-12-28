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
2. A safety net for every style. If a recording heard with a prompt has far too
   few words for its length, or more than 6 a second, it is heard once more
   without a prompt, and the second result is kept if it is clearly fuller, or no
   loop. On the results above it fired on exactly the 20 broken real recordings,
   recovered all 20, and never fired on a good one. The fastest real speech in
   the set is 5.2 words a second.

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
- The user's own Ctrl+Shift+V then puts the email on one line, unharmed (12 of
  12). Without the space and Backspace Aura presses first, the shell takes the
  next paste literally ("^[[200~").
- 18,600 characters with accents, emoji and Japanese arrive unchanged (KWrite).
