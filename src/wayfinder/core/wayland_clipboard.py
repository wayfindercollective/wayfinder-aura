"""What is on the Wayland clipboard, read the way a clipboard manager reads it.

Aura's window is an X11 one (Tk, through XWayland). KWin hands it the Wayland
clipboard only while an X11 window is in front, so from the background Tk sees
an old selection, often Aura's own last dictation, or none. The data-control
protocol (KWin, wlroots) shows the real one whatever is in front. It is spoken
here directly: Aura ships no Wayland library and no clipboard tool.

GNOME has no such protocol, and KWin 6.8 and newer do not give it to a
sandboxed app (a Flatpak): ``read`` returns None there, which means "cannot
tell", never "empty".
"""
from __future__ import annotations

import os
import select
import struct
from typing import NamedTuple

from . import wayland_wire

_MANAGERS = ("ext_data_control_manager_v1", "zwlr_data_control_manager_v1")
_TEXT_TYPES = ("text/plain;charset=utf-8", "UTF8_STRING", "text/plain", "TEXT", "STRING")
# A password manager's copy: not read, so it is never written back without the
# hint that keeps it out of the clipboard history.
_SECRET_TYPE = "x-kde-passwordManagerHint"
_MAX_TEXT_BYTES = 4 * 1024 * 1024


class Clipboard(NamedTuple):
    types: tuple            # MIME types on offer, () for an empty clipboard
    text: "str | None"      # None: no text, a secret, or not read whole


def _drain(fd: int, wire: wayland_wire.Wire) -> "bytes | None":
    """Everything written to the pipe, None if it is too much to put back."""
    data = bytearray()
    while True:
        if not select.select([fd], [], [], wire.left())[0]:
            continue   # left() raises once the time is up
        chunk = os.read(fd, 65536)
        if not chunk:
            return bytes(data)
        data += chunk
        if len(data) > _MAX_TEXT_BYTES:
            return None


def _read(wire: wayland_wire.Wire, want_text: bool) -> "Clipboard | None":
    wire.list_globals()
    manager_interface = next((name for name in _MANAGERS if name in wire.offered), None)
    if manager_interface is None or "wl_seat" not in wire.offered:
        return None
    seat, manager = wire.bind("wl_seat"), wire.bind(manager_interface)
    device = wire.new_id()
    wire.send(manager, 1, struct.pack("=II", device, seat))   # get_data_device
    offers: "dict[int, list]" = {}
    selection: "list[int]" = []

    def on_device(obj, opcode, body):
        if obj == device and opcode == 0:       # data_offer
            offers[struct.unpack_from("=I", body)[0]] = []
        elif obj == device and opcode == 1:     # selection, 0 for none
            selection[:] = [struct.unpack_from("=I", body)[0]]
        elif obj in offers and opcode == 0:     # offer.offer(mime type)
            offers[obj].append(wayland_wire.string(body, 0))

    wire.roundtrip(on_device)
    if not selection:
        return None
    types = tuple(offers.get(selection[0], ()))
    mime = next((name for name in _TEXT_TYPES if name in types), None)
    if not want_text or mime is None or _SECRET_TYPE in types:
        return Clipboard(types, None)
    read_end, write_end = os.pipe()
    try:
        try:
            wire.send(selection[0], 0, wayland_wire.pack_string(mime), fds=[write_end])   # receive
        finally:
            os.close(write_end)
        try:
            data = _drain(read_end, wire)
            text = None if data is None else data.decode(
                "latin-1" if mime == "STRING" else "utf-8")
        except (TimeoutError, UnicodeDecodeError):
            text = None
    finally:
        os.close(read_end)
    return Clipboard(types, text)


def read(want_text: bool = True, timeout: float = 1.0) -> "Clipboard | None":
    """The session's clipboard, or None when it cannot be told from here.

    Blocks until the program that owns the clipboard has sent the text, which
    may be Aura itself: never call it on the Tk thread.
    """
    return wayland_wire.ask(lambda wire: _read(wire, want_text), timeout)


def desktop_read(want_text: bool = True, timeout: float = 1.0) -> "Clipboard | None":
    """``read`` on a Wayland desktop; None on X11 and in Game Mode, where
    Aura's own window sees the clipboard."""
    from .portal_keyboard import host_is_wayland_desktop

    return read(want_text, timeout) if host_is_wayland_desktop() else None


def own_window_sees_it() -> bool:
    """Whether Aura's window, in the background, reads what is on the clipboard now.

    Asked only where ``read`` cannot tell. On a Wayland desktop other than
    GNOME it does so only while an X11 window is in front.
    """
    from ..utils.platform import is_gnome
    from .portal_keyboard import host_is_wayland_desktop

    if not host_is_wayland_desktop() or is_gnome():
        return True
    from .injector import _front_app

    return bool(_front_app())


def aura_holds_x11(window_id: int) -> bool:
    """Whether the X11 CLIPBOARD belongs to the program that made *window_id*.
    True too when that cannot be told: nothing old is put back on a guess.

    Asked of the X server, not of the owner, which may never answer (Qt does not
    reply to a target it does not know).
    """
    try:
        from Xlib import display

        server = display.Display()
        try:
            owner = server.get_selection_owner(server.intern_atom("CLIPBOARD"))
            mask = server.display.info.resource_id_mask
        finally:
            server.close()
        holder = getattr(owner, "id", owner)
        return bool(holder) and holder & ~mask == window_id & ~mask
    except Exception:
        return True

