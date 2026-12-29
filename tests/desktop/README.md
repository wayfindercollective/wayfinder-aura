# Desktop check

Runs Aura's own delivery code into real windows on real KDE desktops, in
containers. Run it before cutting a beta. Needs podman.

    python3 tests/desktop/run.py                  # this checkout
    python3 tests/desktop/run.py --rev 4e9acf5    # any other commit
    python3 tests/desktop/run.py --case konsole --desktop fedora45

| Exit | Meaning |
| --- | --- |
| 0 | Everything held. |
| 1 | A delivery failed a check or never returned, whatever else happened. |
| 2 | Something could not be checked and nothing that was checked failed: no podman, a bad `--rev`, a failed build, a desktop that did not get ready. |
| 129, 130, 143 | Stopped by a signal. Its containers and temporary checkout are removed. |

The first run builds two images, from Fedora 43 and Fedora 45, which takes a few
minutes. KWin is whatever those releases ship on the day of the build (6.7 and
6.8 when this was written); each run prints the versions it used. After the
build a full run takes one to two minutes. `--rebuild` picks up newer packages.
To remove the images:

    podman rmi localhost/aura-desktop-check:fc43 localhost/aura-desktop-check:fc45

A desktop that fails before Aura's first delivery is started again, up to three
times, and the run says so with the reason. This is for Firefox opening without
giving its page the keyboard (seen on the Fedora 45 image when busy). It also
covers Aura's keyboard failing to start, so read the note. Once a delivery has
begun there is no second start.

## Cases

Native KWrite, KWrite under Xwayland, Konsole, a Firefox text box, and a
Firefox page whose button has focus. Each gets typed text, an Email style
paste and a paste of accented text. The focused button gets the pastes only:
typing a space presses a button by nature. The KWrite windows and the text box
also get a paste with a picture copied, one with files copied and one with text
copied along with a very slow picture (a spreadsheet's cells), and KWrite
under Xwayland gets the paste a game gets. The list is in `cases.py`; a case
with any of its deliveries unchecked does not pass.

## What every delivery must show

1. The words are in the window, or Aura said they are not. Where Aura says
   what to press in Konsole, the check presses it and reads the line.
2. The user's earlier copy is back (a picture or files byte for byte, with every
   type it was offered as), or the clipboard holds what Aura said.
3. No key beyond what the delivery needs, read off the portal's D-Bus calls.
   A key sent afterwards counts too, up to 3 seconds after the last delivery.
4. KWin counts no modifier as held.

Before #122 the check fails: Space and Backspace go out after an unanswered
Ctrl+V and click the focused button (`--rev 4e9acf5`).

## Not covered

- The whole app: microphone, hotkey, speech models, Settings, game detection
  and the choice of delivery for a game. The check calls the delivery code
  directly, with the clipboard methods read out of `wayfinder_main.py`.
- A full Plasma session. There is no Plasma shell and no clipboard manager
  (Klipper), so nothing Klipper does to the clipboard is tested.
- Anything the Flatpak or AppImage sandbox changes.
- GNOME and other desktops.
- Windows and Mac.
- Games, Steam Deck Game Mode, a physical keyboard, the on-screen keyboard.

A pass means delivery works in these windows, not that a build is ready.
