"""Why the record shortcut cannot work yet on Linux, and the one step that fixes it.

Pure and headless: the app decides which reason applies (``_find_shortcut_problem``
in wayfinder_main), this module looks at /dev/input and writes the sentence. The
command is only ever shown for the user to copy; Aura never runs it.
"""

from __future__ import annotations

import glob
import os
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

INPUT_GROUP = "input-group"          # /dev/input is not readable: not in the group
INPUT_RELOGIN = "input-relogin"      # in the group, but this login predates it
EVDEV_MISSING = "evdev-missing"      # source install without python-evdev
DESKTOP_SHORTCUT = "desktop-shortcut"  # the desktop offers apps no shortcuts
REFUSED = "refused"                  # the desktop's shortcut dialog was not accepted
NO_KEY = "no-key"                    # the desktop registered it without a key


@dataclass(frozen=True)
class ShortcutNotice:
    text: str
    command: str = ""


def _is_keyboard(path: str) -> bool:
    """The F1+F12 test of get_all_input_devices, for one readable event node.
    Aura's own ydotool keyboard does not count: nobody presses keys on it."""
    try:
        from evdev import InputDevice, ecodes

        device = InputDevice(path)
        try:
            keys = device.capabilities().get(ecodes.EV_KEY, [])
            own_injector = any(n in device.name.lower() for n in ("ydotool", "dotoold"))
            return ecodes.KEY_F1 in keys and ecodes.KEY_F12 in keys and not own_injector
        finally:
            device.close()
    except Exception:
        return False


def keyboard_access_blocked(is_keyboard=_is_keyboard) -> bool:
    """Input devices exist that this user may not read, and no keyboard is among
    the readable ones. A readable game controller alone (Linux gives those to the
    logged-in user) does not make a shortcut work. False when every device is
    readable: a sleeping keyboard is picked up by the listener's rescan."""
    events = glob.glob("/dev/input/event*")
    readable = [path for path in events if os.access(path, os.R_OK)]
    if len(readable) == len(events):
        return False
    return not any(is_keyboard(path) for path in readable)


def _group_members(path: str) -> list[str] | None:
    """Members listed for the 'input' group in ``path``; None when it has no entry."""
    try:
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            fields = line.split(":")
            if fields[0] == "input" and len(fields) >= 4:
                return [name for name in fields[3].split(",") if name]
    except OSError:
        pass
    return None


def input_access_problem(user: str) -> str:
    """INPUT_RELOGIN once the user was added to the group, else INPUT_GROUP."""
    return INPUT_RELOGIN if user in (_group_members("/etc/group") or []) else INPUT_GROUP


def _input_group_command() -> str:
    command = "sudo usermod -aG input $USER"
    if _group_members("/etc/group") is None and _group_members("/usr/lib/group") is not None:
        # Bazzite, Silverblue, Kinoite: the group lives in /usr/lib/group, where
        # usermod cannot add anyone. Copy its line first, as their docs say.
        command = "grep '^input:' /usr/lib/group | sudo tee -a /etc/group && " + command
    return command


def toggle_command() -> str:
    app_id = os.environ.get("FLATPAK_ID") or "io.wayfindercollective.WayfinderAura"
    return f"flatpak run {app_id} --toggle"


def shortcut_notice(problem: str | None) -> ShortcutNotice | None:
    """The sentence for ``problem``, with the command to copy when there is one."""
    if problem == INPUT_GROUP:
        return ShortcutNotice(
            "Your shortcut can't work yet: Linux needs your permission first. "
            "Run this in a terminal, then log out and back in.",
            _input_group_command(),
        )
    if problem == INPUT_RELOGIN:
        return ShortcutNotice(
            "Your shortcut is almost ready. Log out of your desktop and back in to "
            "switch it on. Locking the screen isn't enough.")
    if problem == EVDEV_MISSING:
        return ShortcutNotice(
            "Your shortcut can't work yet: a small helper is missing. "
            "Run this in a terminal, then start Aura again.",
            f"{shlex.quote(sys.executable)} -m pip install evdev",
        )
    if problem == DESKTOP_SHORTCUT:
        if "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper():
            where = ("Open Settings → Keyboard → View and Customize Shortcuts → Custom "
                     "Shortcuts and add one that runs this command.")
        else:
            where = "Add a keyboard shortcut in your desktop's settings that runs this command."
        return ShortcutNotice(
            f"Your shortcut can't work yet: this desktop doesn't let apps set one. {where}",
            toggle_command(),
        )
    if problem == REFUSED:
        return ShortcutNotice(
            "Your desktop has not given Aura a shortcut yet. Close Aura and open it again. "
            "If your desktop doesn't ask then, choose a key for “Toggle voice recording” "
            "in its keyboard shortcut settings.")
    if problem == NO_KEY:
        return ShortcutNotice(
            "Your desktop has not given Aura's shortcut a key yet. Choose one for "
            "“Toggle voice recording” in your desktop's keyboard shortcut settings.")
    return None
