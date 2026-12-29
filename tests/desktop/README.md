# Desktop check

Runs Aura's own delivery code into real windows on real KDE desktops, in
containers. Run it before cutting a beta. Needs podman.

    python3 tests/desktop/run.py                  # this checkout
    python3 tests/desktop/run.py --rev 4e9acf5    # any other commit
    python3 tests/desktop/run.py --case konsole --desktop kwin-6.8

Exit 0: everything held. 1: a check failed. 2: the check itself did not run.
The first run builds two images (Fedora 43 and 45, for KWin 6.7 and 6.8),
which takes a few minutes. After that a full run takes one to two minutes.
`--rebuild` picks up newer packages.

Firefox sometimes opens without giving its page the keyboard (seen on the 6.8
image when busy). The check notices before it delivers anything and starts that
desktop again, up to three times, and says so. It never retries after a
delivery.

## Cases

Native KWrite, KWrite under Xwayland, Konsole, a Firefox text box, and a
Firefox page whose button has focus. Each gets typed text, an Email style
paste and a paste of accented text. The focused button gets the pastes only:
typing a space presses a button by nature.

## What every delivery must show

1. The words are in the window, or Aura said they are not. Where Aura says
   what to press in Konsole, the check presses it and reads the line.
2. The user's earlier copy is back, or the clipboard holds what Aura said.
3. No key beyond what the delivery needs, read off the portal's D-Bus calls.
4. KWin counts no modifier as held.

Before #122 the check fails: Space and Backspace go out after an unanswered
Ctrl+V and click the focused button (`--rev 4e9acf5`).

## Not covered

- The whole app: microphone, hotkey, speech models, Settings, game detection
  and the choice of delivery for a game. The check calls the delivery code
  directly, with the clipboard methods read out of `wayfinder_main.py`.
- Anything the Flatpak or AppImage sandbox changes.
- GNOME and other desktops.
- Windows and Mac.
- Games, Steam Deck Game Mode, a physical keyboard, the on-screen keyboard.

A pass means delivery works in these windows, not that a build is ready.
