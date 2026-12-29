"""Every type on the X11 clipboard, read and put back, on an X11 session.

Tk can only put plain text there, so this speaks to the X server itself
(python-xlib). Data too large for one request goes in pieces (INCR).
"""
from __future__ import annotations

import select
import threading
import time

_CHUNK = 64 * 1024   # well under the largest request every X server takes
# For the program that copied to say what it has: as long as the text read gives
# it, so one that is only slow to answer is not taken for one that will not.
_ANSWER_SECONDS = 1.0


def _id(window) -> int:
    return getattr(window, "id", window)


class _Client:
    """A connection of our own with a window to receive on and to own with."""

    def __init__(self, deadline: float) -> None:
        from Xlib import X, Xatom, display

        self.X, self.Xatom, self.deadline = X, Xatom, deadline
        self.display = display.Display()
        self.display.set_error_handler(lambda *_: None)   # a window that left is no news
        self.window = self.display.screen().root.create_window(
            0, 0, 1, 1, 0, X.CopyFromParent, event_mask=X.PropertyChangeMask)
        self.clipboard = self.atom("CLIPBOARD")
        self.property = self.atom("AURA_CLIPBOARD")

    def atom(self, name: str) -> int:
        return self.display.intern_atom(name)

    def close(self) -> None:
        try:
            self.display.close()
        except Exception:
            pass

    def owner(self) -> int:
        return _id(self.display.get_selection_owner(self.clipboard))

    def wait(self, wanted):
        """The next event *wanted* accepts, or TimeoutError at the deadline."""
        while True:
            self.display.flush()
            while self.display.pending_events():
                event = self.display.next_event()
                if wanted(event):
                    return event
            left = self.deadline - time.monotonic()
            if left <= 0 or not select.select([self.display.fileno()], [], [], left)[0]:
                raise TimeoutError("the program that copied did not answer in time")

    def _changed(self):
        return self.wait(lambda e: e.type == self.X.PropertyNotify and e.atom == self.property
                         and e.state == self.X.PropertyNewValue)

    def _take(self):
        found = self.window.get_full_property(self.property, self.X.AnyPropertyType)
        self.window.delete_property(self.property)
        self.display.flush()
        return found

    def convert(self, target: int, room: int) -> tuple | None:
        """(type atom, format, value) of the clipboard as *target*; None when the
        owner has none to give or it is larger than *room* bytes."""
        self.window.convert_selection(self.clipboard, target, self.property, self.X.CurrentTime)
        answer = self.wait(lambda e: e.type == self.X.SelectionNotify and e.target == target)
        if answer.property == self.X.NONE:
            return None
        found = self._take()
        if found is None:
            return None
        if found.property_type != self.atom("INCR"):
            size = len(found.value) * found.format // 8
            return None if size > room else (found.property_type, found.format, found.value)
        # In pieces: each comes once the one before is taken, an empty one ends it.
        value, size = None, 0
        while True:
            self._changed()
            piece = self._take()
            if piece is None:
                return None
            if not len(piece.value):
                return (piece.property_type, piece.format,
                        piece.value if value is None else value)
            size += len(piece.value) * piece.format // 8
            if size > room:
                return None
            if value is None:
                value = bytearray(piece.value) if piece.format == 8 else list(piece.value)
            else:
                value.extend(piece.value)


def keep_all(collect, timeout: float) -> dict | None:
    """Every type of what is copied that *collect* asks for,
    {type: (property type, format, value)}."""
    client = _Client(time.monotonic() + _ANSWER_SECONDS)
    try:
        if not client.owner():
            return None
        offered = client.convert(client.atom("TARGETS"), 1 << 20)
        if offered is None:
            return None
        client.deadline = time.monotonic() + timeout   # for the copy itself
        name_of = client.display.get_atom_name

        def one(name, room):
            found = client.convert(client.atom(name), room)
            if found is None:
                return None
            kind, form, value = found
            if form == 8:
                value = bytes(value)
            return (name_of(kind), form, value), len(value) * form // 8

        return collect([name_of(atom) for atom in offered[2]], one)
    finally:
        client.close()


def _answer(client: _Client, items: dict, since: int) -> None:
    """Serve *items* to whoever asks until something else is copied."""
    from Xlib.protocol import event

    X, Xatom, server = client.X, client.Xatom, client.display
    targets, timestamp, incr = client.atom("TARGETS"), client.atom("TIMESTAMP"), client.atom("INCR")
    offered = {client.atom(name): (client.atom(kind), form, value)
               for name, (kind, form, value) in items.items()}
    sending: dict = {}   # (window, property): the pieces still to go
    lost = False
    while not lost or sending:
        server.flush()
        if not server.pending_events() and not select.select(
                [server.fileno()], [], [], 5 if lost else None)[0]:
            return       # whoever was taking the pieces has stopped
        while server.pending_events():
            e = server.next_event()
            if e.type == X.SelectionClear:
                lost = True
            elif e.type == X.PropertyNotify and e.state == X.PropertyDelete:
                key = (_id(e.window), e.atom)
                if key in sending:
                    window, kind, form, value, at = sending[key]
                    piece = value[at:at + _CHUNK * 8 // form]
                    window.change_property(e.atom, kind, form, piece)
                    if len(piece):
                        sending[key][4] = at + len(piece)
                    else:
                        del sending[key]
            elif e.type == X.SelectionRequest:
                where = e.property or e.target
                if e.target == targets:
                    e.requestor.change_property(where, Xatom.ATOM, 32,
                                                [targets, timestamp, *offered])
                elif e.target == timestamp:
                    e.requestor.change_property(where, Xatom.INTEGER, 32, [since])
                elif e.target in offered:
                    kind, form, value = offered[e.target]
                    size = len(value) * form // 8
                    if size <= _CHUNK:
                        e.requestor.change_property(where, kind, form, value)
                    else:
                        e.requestor.change_attributes(event_mask=X.PropertyChangeMask)
                        e.requestor.change_property(where, incr, 32, [size])
                        sending[(_id(e.requestor), where)] = [e.requestor, kind, form, value, 0]
                else:
                    where = X.NONE
                e.requestor.send_event(event.SelectionNotify(
                    time=e.time, requestor=e.requestor, selection=e.selection,
                    target=e.target, property=where))


def _serve(items: dict, expected: str, timeout: float,
           done: threading.Event, result: list) -> None:
    """Own the clipboard with *items* in place of the text *expected*."""
    client = None
    try:
        client = _Client(time.monotonic() + timeout)
        server = client.display
        holder = client.owner()
        if not holder:
            return
        found = client.convert(client.atom("UTF8_STRING"), 4 * len(expected) + 1)
        # Something newly copied wins: only the dictation is written over.
        if found is None or bytes(found[2]) != expected.encode("utf-8"):
            return
        client.window.change_property(client.property, client.Xatom.STRING, 8, b"")
        now = client._changed().time        # the server's clock, to own it from
        server.grab_server()                # nobody copies between the look and the taking
        try:
            if client.owner() != holder:
                return
            client.window.set_selection_owner(client.clipboard, now)
        finally:
            server.ungrab_server()
            server.flush()
        if client.owner() != client.window.id:
            return
        result.append(True)
        done.set()
        _answer(client, items, now)
    except Exception:
        pass
    finally:
        done.set()
        if client is not None:
            client.close()


def replace(items: dict, expected: str, timeout: float = 1.0) -> bool:
    """Make *items* what is copied, if the clipboard still holds the text
    *expected*. A thread serves them until something else is copied."""
    # Qt answers UTF8_STRING without listing it: a program may ask for only that.
    plain = items.get("text/plain;charset=utf-8") or items.get("text/plain")
    if plain:
        items = {"UTF8_STRING": ("UTF8_STRING", *plain[1:]), **items}
    done, result = threading.Event(), []
    threading.Thread(target=_serve, args=(items, expected, timeout, done, result),
                     daemon=True, name="aura-clipboard").start()
    done.wait(timeout + 0.5)
    return bool(result)
