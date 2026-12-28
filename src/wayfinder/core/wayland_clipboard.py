"""What is on the Wayland clipboard, read the way a clipboard manager reads it.

Aura's window is an X11 one (Tk, through XWayland). KWin hands it the Wayland
clipboard only while an X11 window is in front, so from the background Tk sees
an old selection, often Aura's own last dictation, or none. The data-control
protocol (KWin, wlroots) shows the real one whatever is in front. It is spoken
here directly: Aura ships no Wayland library and no clipboard tool.

GNOME has no such protocol and a sandboxed app is not given it: ``read``
returns None there, which means "cannot tell", never "empty".
"""
from __future__ import annotations

import os
import select
import socket
import struct
import time
from typing import NamedTuple

_MANAGERS = ("ext_data_control_manager_v1", "zwlr_data_control_manager_v1")
_TEXT_TYPES = ("text/plain;charset=utf-8", "UTF8_STRING", "text/plain", "TEXT", "STRING")
# A password manager's copy: not read, so it is never written back without the
# hint that keeps it out of the clipboard history.
_SECRET_TYPE = "x-kde-passwordManagerHint"
_MAX_TEXT_BYTES = 4 * 1024 * 1024
# wl_display is object 1: its requests sync(0) and get_registry(1), its event error(0).
_DISPLAY = 1


class Clipboard(NamedTuple):
    types: tuple            # MIME types on offer, () for an empty clipboard
    text: "str | None"      # None: no text, a secret, or not read whole


def _socket_path() -> "str | None":
    name = os.environ.get("WAYLAND_DISPLAY")
    if not name:
        return None
    if os.path.isabs(name):
        return name
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    return os.path.join(runtime, name) if runtime else None


def _pack_string(value: str) -> bytes:
    raw = value.encode("utf-8") + b"\0"
    return struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)


def _string(body: bytes, at: int) -> str:
    length = struct.unpack_from("=I", body, at)[0]
    return body[at + 4:at + 3 + length].decode("utf-8", "replace")


class _Wire:
    def __init__(self, sock: socket.socket, deadline: float) -> None:
        self.sock, self.deadline, self.buffer = sock, deadline, b""
        self.last_id = _DISPLAY

    def left(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the compositor did not answer in time")
        return left

    def new_id(self) -> int:
        self.last_id += 1
        return self.last_id

    def send(self, obj: int, opcode: int, args: bytes = b"", fds=()) -> None:
        message = struct.pack("=II", obj, (8 + len(args)) << 16 | opcode) + args
        self.sock.settimeout(self.left())
        if fds:
            socket.send_fds(self.sock, [message], list(fds))
        else:
            self.sock.sendall(message)

    def event(self) -> "tuple[int, int, bytes]":
        while True:
            if len(self.buffer) >= 8:
                obj, word = struct.unpack_from("=II", self.buffer)
                size = word >> 16
                if size < 8:
                    raise OSError("broken message from the compositor")
                if len(self.buffer) >= size:
                    body, self.buffer = self.buffer[8:size], self.buffer[size:]
                    return obj, word & 0xFFFF, body
            self.sock.settimeout(self.left())
            chunk = self.sock.recv(4096)
            if not chunk:
                raise OSError("the compositor closed the connection")
            self.buffer += chunk

    def roundtrip(self, handle) -> None:
        """Hand every event to *handle* until the compositor has answered."""
        done = self.new_id()
        self.send(_DISPLAY, 0, struct.pack("=I", done))
        while True:
            obj, opcode, body = self.event()
            if obj == done:
                return
            if obj == _DISPLAY and opcode == 0:
                raise OSError("protocol error")
            handle(obj, opcode, body)


def _drain(fd: int, wire: _Wire) -> "bytes | None":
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


def _read(wire: _Wire, want_text: bool) -> "Clipboard | None":
    registry = wire.new_id()
    wire.send(_DISPLAY, 1, struct.pack("=I", registry))
    found: "dict[str, int]" = {}

    def on_global(obj, opcode, body):
        if obj == registry and opcode == 0:
            found.setdefault(_string(body, 4), struct.unpack_from("=I", body)[0])

    wire.roundtrip(on_global)
    manager_interface = next((name for name in _MANAGERS if name in found), None)
    if manager_interface is None or "wl_seat" not in found:
        return None

    def bind(interface: str) -> int:
        new = wire.new_id()
        wire.send(registry, 0, struct.pack("=I", found[interface]) + _pack_string(interface)
                  + struct.pack("=II", 1, new))
        return new

    seat, manager = bind("wl_seat"), bind(manager_interface)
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
            offers[obj].append(_string(body, 0))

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
            wire.send(selection[0], 0, _pack_string(mime), fds=[write_end])   # receive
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
    path = _socket_path()
    if path is None:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(path)
            return _read(_Wire(sock, time.monotonic() + timeout), want_text)
    except (OSError, ValueError, struct.error):
        return None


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
