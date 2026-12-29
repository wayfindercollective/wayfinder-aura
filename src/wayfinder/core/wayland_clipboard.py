"""What is on the Wayland clipboard, read and put back the way a clipboard
manager does it.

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
import socket
import struct
import threading
import time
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


class _Selection(NamedTuple):
    manager: int
    device: int
    offer: int      # 0: nothing is copied
    types: tuple


def _drain(fd: int, wire: wayland_wire.Wire, limit: int) -> "bytes | None":
    """Everything written to the pipe, None if it is too much to put back."""
    data = bytearray()
    while True:
        if not select.select([fd], [], [], wire.left())[0]:
            continue   # left() raises once the time is up
        chunk = os.read(fd, 65536)
        if not chunk:
            return bytes(data)
        data += chunk
        if len(data) > limit:
            return None


def _selection(wire: wayland_wire.Wire) -> "_Selection | None":
    """What is copied now; None where the desktop cannot say."""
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
    return _Selection(manager, device, selection[0], tuple(offers.get(selection[0], ())))


def _receive(wire: wayland_wire.Wire, offer: int, mime: str, limit: int) -> "bytes | None":
    """One type of what is copied, None when it is larger than *limit*."""
    read_end, write_end = os.pipe()
    try:
        try:
            wire.send(offer, 0, wayland_wire.pack_string(mime), fds=[write_end])   # receive
        finally:
            os.close(write_end)
        return _drain(read_end, wire, limit)
    finally:
        os.close(read_end)


def _text(wire: wayland_wire.Wire, found: _Selection) -> "str | None":
    """The copied text; None for no text, a secret, or one not read whole."""
    mime = next((name for name in _TEXT_TYPES if name in found.types), None)
    if mime is None or _SECRET_TYPE in found.types:
        return None
    try:
        data = _receive(wire, found.offer, mime, _MAX_TEXT_BYTES)
        return None if data is None else data.decode("latin-1" if mime == "STRING" else "utf-8")
    except (TimeoutError, UnicodeDecodeError):
        return None


def _read(wire: wayland_wire.Wire, want_text: bool) -> "Clipboard | None":
    found = _selection(wire)
    if found is None:
        return None
    return Clipboard(found.types, _text(wire, found) if want_text else None)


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


def keep_all(collect, timeout: float) -> "dict | None":
    """Every type of what is copied that *collect* asks for, {type: bytes}."""
    def question(wire):
        found = _selection(wire)
        if found is None or not found.offer:
            return None

        def one(mime, room):
            data = _receive(wire, found.offer, mime, room)
            return None if data is None else (data, len(data))

        return collect(found.types, one)

    return wayland_wire.ask(question, timeout)


def _write(fd: int, data: bytes) -> None:
    """Hand *data* to whoever pastes, on a thread of its own: it may be slow."""
    try:
        os.set_blocking(fd, True)   # some hand over a pipe that would not wait
        with os.fdopen(fd, "wb") as pipe:
            pipe.write(data)
    except OSError:
        pass                        # it stopped reading


def _serve(path: str, items: dict, expected: str, timeout: float,
           done: threading.Event, result: list) -> None:
    """Offer *items* in place of the text *expected* until something else is copied."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(path)
            wire = wayland_wire.Wire(sock, time.monotonic() + timeout)
            found = _selection(wire)
            # Something newly copied wins: only the dictation is written over.
            if found is None or not found.offer or _text(wire, found) != expected:
                return
            source, over = wire.new_id(), []
            wire.send(found.manager, 0, struct.pack("=I", source))   # create_data_source
            for mime in items:
                wire.send(source, 0, wayland_wire.pack_string(mime))   # offer

            def on_event(obj, opcode, body):
                if obj == source and opcode == 0:     # send
                    data = items.get(wayland_wire.string(body, 0), b"")
                    threading.Thread(target=_write, args=(wire.fds.pop(0), data),
                                     daemon=True).start()
                elif (obj == source and opcode == 1) or (obj == wayland_wire.DISPLAY and opcode == 0):
                    over.append(True)                 # cancelled, or an error

            wire.send(found.device, 0, struct.pack("=I", source))    # set_selection
            wire.send(found.device, 1)                # destroy: no news of later copies
            wire.roundtrip(on_event)
            result.append(True)
            done.set()
            wire.deadline = None
            while not over:
                on_event(*wire.event())
    except (OSError, ValueError, struct.error):
        pass
    finally:
        done.set()


def replace(items: dict, expected: str, timeout: float = 1.0) -> bool:
    """Make *items* ({type: bytes}) what is copied, if the clipboard still holds
    the text *expected*. A thread serves them until something else is copied."""
    path = wayland_wire.socket_path()
    if path is None:
        return False
    done, result = threading.Event(), []
    threading.Thread(target=_serve, args=(path, items, expected, timeout, done, result),
                     daemon=True, name="aura-clipboard").start()
    done.wait(timeout + 0.5)
    return bool(result)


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

