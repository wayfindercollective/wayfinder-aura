"""Just enough of the Wayland protocol to ask the compositor a question.

Aura ships no Wayland library. There may be no compositor to ask (X11, Game
Mode, an old install), and a sandboxed Flatpak is not offered everything, so
every caller has to cope with getting no answer.
"""
from __future__ import annotations

import os
import socket
import struct
import time

# wl_display is object 1: its requests sync(0) and get_registry(1), its event error(0).
DISPLAY = 1


def socket_path() -> "str | None":
    # The Flatpak launcher moves the name aside, so that windows and typing stay on X11.
    name = os.environ.get("WAYLAND_DISPLAY") or os.environ.get("AURA_WAYLAND_DISPLAY")
    if not name:
        return None
    if os.path.isabs(name):
        return name
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    return os.path.join(runtime, name) if runtime else None


def pack_string(value: str) -> bytes:
    raw = value.encode("utf-8") + b"\0"
    return struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)


def string(body: bytes, at: int) -> str:
    length = struct.unpack_from("=I", body, at)[0]
    return body[at + 4:at + 3 + length].decode("utf-8", "replace")


class Wire:
    def __init__(self, sock: socket.socket, deadline: "float | None") -> None:
        self.sock, self.deadline, self.buffer = sock, deadline, b""
        self.fds: "list[int]" = []   # descriptors that came with events, oldest first
        self.last_id = DISPLAY
        self.registry = 0
        self.offered: "dict[str, tuple[int, int]]" = {}   # interface: (name, version)

    def left(self) -> "float | None":
        if self.deadline is None:
            return None   # no hurry: what is copied is being served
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
            chunk, fds, _flags, _address = socket.recv_fds(self.sock, 4096, 32)
            self.fds += fds
            if not chunk:
                raise OSError("the compositor closed the connection")
            self.buffer += chunk

    def roundtrip(self, handle) -> None:
        """Hand every event to *handle* until the compositor has answered."""
        done = self.new_id()
        self.send(DISPLAY, 0, struct.pack("=I", done))
        while True:
            obj, opcode, body = self.event()
            if obj == done:
                return
            if obj == DISPLAY and opcode == 0:
                raise OSError("protocol error")
            handle(obj, opcode, body)

    def list_globals(self) -> None:
        """Fill ``offered`` with what the compositor has."""
        self.registry = self.new_id()
        self.send(DISPLAY, 1, struct.pack("=I", self.registry))

        def on_global(obj, opcode, body):
            if obj == self.registry and opcode == 0:
                length = struct.unpack_from("=I", body, 4)[0]
                self.offered.setdefault(string(body, 4), (
                    struct.unpack_from("=I", body)[0],
                    struct.unpack_from("=I", body, 8 + ((length + 3) & ~3))[0]))

        self.roundtrip(on_global)

    def bind(self, interface: str, version: int = 1) -> int:
        new = self.new_id()
        self.send(self.registry, 0, struct.pack("=I", self.offered[interface][0])
                  + pack_string(interface) + struct.pack("=II", version, new))
        return new


def ask(question, timeout: float):
    """``question(wire)`` on a fresh connection; None when it cannot be asked."""
    path = socket_path()
    if path is None:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(path)
            return question(Wire(sock, time.monotonic() + timeout))
    except (OSError, ValueError, struct.error):
        return None
