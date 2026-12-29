"""A copied picture or copied files, kept through a paste (Linux).

A paste puts the dictation on the clipboard and Tk can only put plain text back.
So what a copy of a picture or of files offers is read before the paste and
offered again after it: through data-control on a Wayland desktop (KWin,
wlroots), through the X11 clipboard on an X11 session. Where the desktop cannot
say what is copied (GNOME on Wayland, the Flatpak on KWin 6.8) and in Game Mode
nothing is kept, nor for text copied with a picture of it: the text restore does
those. Aura serves what it put back until something else is copied.
"""
from __future__ import annotations

import sys
import time
from typing import NamedTuple

_FILES = ("text/uri-list", "x-special/gnome-copied-files")
# The kinds of picture apps paste. A copy of one of these often offers twenty
# more, each converted when asked for: those are left out.
_PICTURES = ("image/png", "image/jpeg", "image/bmp", "image/gif", "image/webp",
             "image/tiff", "image/svg+xml")
# About the clipboard itself, or ids that die with the program that copied.
_UNKEPT = frozenset({"TARGETS", "TIMESTAMP", "MULTIPLE", "SAVE_TARGETS", "DELETE",
                     "INSERT_SELECTION", "INSERT_PROPERTY", "PIXMAP", "BITMAP",
                     "DRAWABLE", "COLORMAP",
                     "application/vnd.portal.filetransfer", "application/vnd.portal.files"})
_SECRET_TYPE = "x-kde-passwordManagerHint"
_MAX_BYTES = 256 * 1024 * 1024
_MAX_SECONDS = 0.5   # a 4K screenshot takes 0.26 s to arrive as a PNG

# Nothing to put back, and not to be read again as text:
SECRET = object()   # a password manager's copy, never written back without its hint
SILENT = object()   # the program that copied gives no answer: waiting twice gains nothing


class Kept(NamedTuple):
    wayland: bool
    items: dict     # {type: what the backend needs to offer it again}


def _is_text(name: str) -> bool:
    return name.startswith("text/plain") or name in ("UTF8_STRING", "STRING", "TEXT",
                                                    "COMPOUND_TEXT")


def _order(names) -> list:
    """The types to read, what must not be missed first: text, files, a picture."""
    names = [name for name in dict.fromkeys(names) if name not in _UNKEPT]
    first = [name for name in names if _is_text(name)]
    first += [name for name in _FILES + _PICTURES if name in names]
    return first + [name for name in names if name not in first]


def _collect(names, read_one) -> dict | object | None:
    """What to keep of a clipboard offering *names*: None when it holds no
    picture or files, or when those or their text cannot be had whole, in time
    and in size. Text with a picture and no files (spreadsheet cells) is None
    too, before anything is asked for: drawing the picture can busy the program
    that copied for seconds, and the text restore must find it free. With files
    the picture is extra: they and their text are kept without it.
    ``read_one(type, room)`` gives (value, size) or None, or raises TimeoutError."""
    if _SECRET_TYPE in names:
        return SECRET
    files = [name for name in _FILES if name in names]
    text = [name for name in names if _is_text(name)]
    picture = any(name.startswith("image/") for name in names)
    if not files and (text or not picture):
        return None
    got: dict = {}
    sizes: dict = {}
    pictured = False
    for name in _order(names):
        if pictured and (name.startswith("image/") or name == "application/x-qt-image"):
            continue   # one is enough, and each is made when asked for
        try:
            found = read_one(name, _MAX_BYTES - sum(sizes.values()))
        except TimeoutError:
            if not got and not text:
                return SILENT
            break
        if found is not None:
            got[name], sizes[name] = found
            pictured = pictured or (name.startswith("image/") and sizes[name] > 0)
    if any(not sizes.get(name) for name in files + text) or (
            picture and not pictured and not files):
        print("[INJECT] the copied picture or files cannot be kept through this paste",
              flush=True)
        return None
    return got


def _backend(wayland: bool):
    from . import wayland_clipboard, x11_clipboard

    return wayland_clipboard if wayland else x11_clipboard


def keep(timeout: float = _MAX_SECONDS) -> Kept | object | None:
    """The copied picture or files, to give back after a paste; SECRET or SILENT
    where there is nothing to put back; None for anything else, or when it cannot
    be told. Waits for the program that copied: never call it on the Tk thread."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        from ..utils.platform import is_game_mode
        from .portal_keyboard import host_is_wayland_desktop

        if is_game_mode():
            return None
        wayland = host_is_wayland_desktop()
        items = _backend(wayland).keep_all(_collect, timeout)
    except TimeoutError:
        return SILENT
    except Exception:
        return None
    if items is SECRET or items is SILENT:
        return items
    return Kept(wayland, items) if items else None


def wait_until_replaced(kept: Kept, timeout: float = 0.5) -> None:
    """Wait until the desktop no longer offers what *kept* was read from. Reading
    it first can slow the hand-over of the dictation past the settle, and Ctrl+V
    would then paste from the program that copied. Only the types are asked for."""
    if not kept.wayland:
        return
    from . import wayland_clipboard

    old = {name for name in kept.items if not _is_text(name)}
    give_up = time.monotonic() + timeout
    while time.monotonic() < give_up:
        now = wayland_clipboard.read(want_text=False, timeout=give_up - time.monotonic())
        if now is None or old.isdisjoint(now.types):
            return
        time.sleep(0.01)


def give_back(kept: Kept, pasted: str) -> bool:
    """Put *kept* back if the clipboard still holds *pasted*."""
    try:
        return _backend(kept.wayland).replace(kept.items, pasted)
    except Exception:
        return False
