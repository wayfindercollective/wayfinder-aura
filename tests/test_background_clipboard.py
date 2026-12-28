"""Another program owns the clipboard while Aura is in the background.

On KWin, Aura's X11 window is then not told of the copy: it reads its own last
text, and Tk does not claim the clipboard again when it writes
(docs/EVAL-2026-12-28-prompts.md, "The clipboard in the background").
"""
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

import pytest

from wayfinder.core import (desktop_notify, injector, kwin_keys, portal_keyboard,
                           wayland_clipboard, wayland_wire)

unix_only = pytest.mark.skipif(sys.platform == "win32", reason="Wayland sockets are Unix ones")

_TEXT = ("text/plain;charset=utf-8", "UTF8_STRING")


class _Compositor:
    """Enough of a Wayland compositor for a data-control client to read from."""

    def __init__(self, manager="ext_data_control_manager_v1"):
        self.manager = manager
        self.text, self.types = "", ()     # the selection: none while types is ()
        self.stall = self.silent = self.refuse = False
        self.keys, self.keys_version = None, 5   # KWin's key states, {key: state}
        self.folder = tempfile.mkdtemp(prefix="wl", dir="/tmp")   # short: macOS caps the path
        self.path = os.path.join(self.folder, "wayland-7")
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.path)
        self.server.listen()
        self.held = []
        self.closing = False
        self.accepting = threading.Thread(target=self._accept, daemon=True)
        self.accepting.start()

    def copy(self, text, types=_TEXT):
        self.text, self.types = text, types

    def close(self):
        self.closing = True                         # wake the accept thread and see it end
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as wake:
            wake.connect(self.path)
        self.accepting.join(5)
        self.server.close()
        for fd in self.held:
            os.close(fd)
        shutil.rmtree(self.folder, ignore_errors=True)

    def _accept(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            if self.closing:
                conn.close()
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        ids, buffer, fds = {1: "display"}, b"", []

        def send(obj, opcode, args=b""):
            conn.sendall(struct.pack("=II", obj, (8 + len(args)) << 16 | opcode) + args)

        def string(value):
            raw = value.encode() + b"\0"
            return struct.pack("=I", len(raw)) + raw + b"\0" * (-len(raw) % 4)

        def uint(body, at=0):
            return struct.unpack_from("=I", body, at)[0]

        offer = 0xFF000000
        with conn:
            while True:
                try:
                    data, got, _flags, _address = socket.recv_fds(conn, 4096, 4)
                except OSError:
                    return
                if not data:
                    return
                if self.silent:
                    continue
                buffer, fds = buffer + data, fds + got
                while len(buffer) >= 8:
                    obj, word = struct.unpack_from("=II", buffer)
                    size, opcode = word >> 16, word & 0xFFFF
                    body, buffer = buffer[8:size], buffer[size:]
                    kind = ids.get(obj)
                    if kind == "display" and opcode == 0:
                        send(uint(body), 0, struct.pack("=I", 0))
                    elif kind == "display" and opcode == 1:
                        ids[uint(body)] = "registry"
                        offered = [(1, "wl_seat", 1), (2, self.manager, 1)]
                        if self.keys is not None:
                            offered.append((3, "org_kde_kwin_keystate", self.keys_version))
                        for name, interface, version in offered:
                            if interface:
                                send(uint(body), 0, struct.pack("=I", name) + string(interface)
                                     + struct.pack("=I", version))
                    elif kind == "registry":
                        bound = {1: "seat", 2: "manager", 3: "keystate"}[uint(body)]
                        ids[uint(body, len(body) - 4)] = bound
                    elif kind == "keystate" and opcode == 0:
                        for key, state in self.keys.items():
                            send(obj, 0, struct.pack("=II", key, state))
                    elif kind == "manager" and opcode == 1:
                        wrong_seat = ids.get(uint(body, 4)) != "seat"
                        if self.refuse or wrong_seat:
                            send(1, 0, struct.pack("=II", obj, 0) + string("no such object"))
                        if wrong_seat:
                            continue   # a refusal alone goes on, to see it is heeded
                        device = uint(body)
                        ids[device] = "device"
                        if self.types:
                            ids[offer] = "offer"
                            send(device, 0, struct.pack("=I", offer))
                            for mime in self.types:
                                send(offer, 0, string(mime))
                        send(device, 1, struct.pack("=I", offer if self.types else 0))
                    elif kind == "offer" and opcode == 0:
                        fd = fds.pop(0)
                        if self.stall:
                            self.held.append(fd)
                        else:
                            with os.fdopen(fd, "wb") as pipe:
                                pipe.write(self.text.encode())


@pytest.fixture
def compositor(monkeypatch):
    server = _Compositor()
    monkeypatch.setenv("WAYLAND_DISPLAY", server.path)
    yield server
    server.close()


@unix_only
@pytest.mark.parametrize("manager", ["ext_data_control_manager_v1", "zwlr_data_control_manager_v1"])
def test_another_programs_copy_is_read(compositor, manager):
    compositor.manager = manager
    compositor.copy("Grüße 🎉\nsecond line")
    assert wayland_clipboard.read() == (_TEXT, "Grüße 🎉\nsecond line")
    compositor.copy("long " * 100_000)   # more than a pipe holds
    assert wayland_clipboard.read().text == "long " * 100_000


@unix_only
def test_what_cannot_be_put_back_has_no_text(compositor):
    assert wayland_clipboard.read() == ((), None)                       # nothing copied
    compositor.copy("x", types=("image/png",))
    assert wayland_clipboard.read() == (("image/png",), None)
    compositor.copy("hunter2", types=_TEXT + ("x-kde-passwordManagerHint",))
    assert wayland_clipboard.read().text is None                        # a password
    compositor.copy("x" * (wayland_clipboard._MAX_TEXT_BYTES + 1))
    assert wayland_clipboard.read().text is None                        # never a part of it
    compositor.stall = True
    compositor.copy("never sent")
    started = time.monotonic()
    assert wayland_clipboard.read(timeout=0.3).text is None
    assert time.monotonic() - started < 2


@unix_only
def test_a_desktop_that_cannot_say_is_not_an_empty_clipboard(compositor, monkeypatch):
    compositor.manager = None                                            # GNOME
    assert wayland_clipboard.read() is None
    compositor.silent = True
    assert wayland_clipboard.read(timeout=0.2) is None
    monkeypatch.setenv("WAYLAND_DISPLAY", compositor.path + "-gone")     # the Flatpak
    assert wayland_clipboard.read() is None
    monkeypatch.delenv("WAYLAND_DISPLAY")
    assert wayland_clipboard.read() is None


class _Background:
    """Aura's window behind another program, as KWin and Tk 8.6 treat it.

    ``desktop`` is what every program gets. A copy by another program changes it
    without telling Tk, which still believes it owns the clipboard.
    """

    def __init__(self, desktop):
        self.desktop = desktop
        self.own_text = ""
        self.believes_it_owns = False
        self.serve = None
        self.other_x11 = None              # the text of another X11 program's clipboard

    def winfo_id(self):
        return 0x200001

    def x11_copy(self, text):
        """Another X11 program copies: Tk is told, and the desktop gets it too."""
        self.other_x11, self.believes_it_owns, self.serve = text, False, None
        self.desktop.copy(text)

    def clipboard_clear(self):
        if not self.believes_it_owns:       # only then does Tk claim it
            self.believes_it_owns = True
            self.desktop.copy("")
        self.own_text = ""
        self.other_x11 = None
        self.serve = None

    def clipboard_append(self, text):
        self.own_text += text
        if self.desktop_is_ours():
            self.desktop.copy(self.own_text)

    def clipboard_get(self, type=None):
        if self.other_x11 is not None:
            return self.other_x11
        if self.serve:                      # a watched write holds it
            return self.serve("0", "4000")
        return self.own_text                # stale once a Wayland program has copied

    def selection_handle(self, serve, selection):
        self.handler = serve

    def selection_own(self, selection, command=None):
        self.believes_it_owns = False       # Tk's own clipboard window lost it
        self.other_x11 = None
        self.serve = getattr(self, "handler", None) if command else None
        text = self.serve("0", "4000") if self.serve else ""
        self.desktop.copy(text)
        self.mine = self.desktop.text

    def desktop_is_ours(self):
        return getattr(self, "mine", None) == self.desktop.text or self.desktop.text == ""

    def after(self, _ms, fn):
        fn()

    def update_idletasks(self):
        pass


def _x_server(holder):
    """python-xlib, as far as asking who holds the clipboard goes."""
    def open_display():
        return SimpleNamespace(
            intern_atom=lambda name: name, close=lambda: None,
            get_selection_owner=lambda _atom: holder() and SimpleNamespace(id=holder()),
            display=SimpleNamespace(info=SimpleNamespace(resource_id_mask=0x1FFFFF)))

    return SimpleNamespace(display=SimpleNamespace(Display=open_display))


@pytest.mark.parametrize("holder, ours", [(0x200007, True), (0x400001, False), (0, False)],
                         ids=["a window of Aura's", "another program", "nobody"])
def test_the_x_server_says_who_holds_the_clipboard(monkeypatch, holder, ours):
    monkeypatch.setitem(sys.modules, "Xlib", _x_server(lambda: holder))
    assert wayland_clipboard.aura_holds_x11(0x200001) is ours


def test_an_x_server_that_cannot_be_asked_counts_as_ours(monkeypatch):
    monkeypatch.setitem(sys.modules, "Xlib", None)                   # import fails
    assert wayland_clipboard.aura_holds_x11(0x200001) is True


@pytest.fixture
def aura(monkeypatch, compositor):
    """The app's clipboard methods on KDE, another program in front."""
    import wayfinder_main

    app = _Background(compositor)
    app.log = lambda *_a: None
    monkeypatch.setitem(sys.modules, "Xlib", _x_server(
        lambda: 0x400001 if app.other_x11 is not None else 0x200007))
    for name in ("_write_tk_clipboard", "_serve_watched_clipboard", "_set_clipboard_from_worker",
                 "_aura_holds_x11_clipboard",
                 "_get_clipboard_from_worker", "_restore_clipboard_from_worker",
                 "_copy_dictation"):
        method = getattr(wayfinder_main.WayfinderApp, name)
        setattr(app, name, method.__get__(app))
    monkeypatch.setattr(portal_keyboard, "host_is_wayland_desktop", lambda: True)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    monkeypatch.setattr(injector, "_front_app", lambda: "")
    monkeypatch.setattr(injector, "_PORTAL_CLIPBOARD_WRITE", app._set_clipboard_from_worker)
    monkeypatch.setattr(injector, "_PORTAL_CLIPBOARD_READ", app._get_clipboard_from_worker)
    monkeypatch.setattr(injector, "_PORTAL_CLIPBOARD_RESTORE", app._restore_clipboard_from_worker)
    monkeypatch.setattr(injector, "_PORTAL_PASTE_SETTLE_S", 0)
    monkeypatch.setattr(injector, "_PORTAL_RESTORE_AFTER_S", 0)
    app.pasted = []
    app.paste = lambda text, then=lambda: None: injector._app_clipboard_paste(
        text, lambda: (app.pasted.append(compositor.text), then()))
    return app


def _after_an_old_dictation(aura, compositor):
    aura.paste("an older dictation")
    compositor.copy("what the user just copied")


@unix_only
def test_what_the_user_copied_comes_back_after_the_paste(aura, compositor):
    _after_an_old_dictation(aura, compositor)
    aura.paste("the new dictation")
    assert aura.pasted[-1] == "the new dictation"
    assert compositor.text == "what the user just copied"


@unix_only
def test_where_the_desktop_cannot_say_no_old_text_is_put_back(aura, compositor):
    _after_an_old_dictation(aura, compositor)
    compositor.manager = None                       # the Flatpak on KDE
    aura.paste("the new dictation")
    assert aura.pasted[-1] == "the new dictation"
    assert compositor.text == "the new dictation"   # never the older one


@unix_only
def test_an_x11_programs_copy_comes_back_where_the_desktop_cannot_say(aura, compositor):
    aura.paste("an older dictation")
    compositor.manager = None                       # the Flatpak on KDE
    aura.x11_copy("copied in an X11 program")
    aura.paste("the new dictation")
    assert compositor.text == "copied in an X11 program"


@unix_only
def test_an_x11_copy_comes_back_after_every_dictation_in_a_row(aura, compositor):
    """After the first restore Aura itself holds that copy: it was then refused,
    and the second dictation stayed on the clipboard."""
    compositor.manager = None                       # the Flatpak on KDE
    aura.x11_copy("copied in an X11 program")
    for dictation in ("first", "second", "third"):
        aura.paste(dictation)
        assert compositor.text == "copied in an X11 program", dictation


@unix_only
@pytest.mark.parametrize("by", ["a paste that stayed", "a watched write", "the Copy button"])
def test_a_dictation_written_after_a_restore_is_not_put_back(aura, compositor, by):
    compositor.manager = None
    aura.x11_copy("copied in an X11 program")
    aura.paste("first")                             # restored: Aura holds the copy
    if by == "a paste that stayed":
        aura._write_tk_clipboard("an older dictation")
    elif by == "a watched write":
        assert aura._set_clipboard_from_worker("an older dictation", watch=injector.PasteWatch())
    else:
        aura._copy_dictation("an older dictation")
    compositor.copy("copied in a Wayland program")  # Aura is not told
    aura.paste("the new dictation")
    assert compositor.text != "an older dictation"


@unix_only
def test_what_the_window_holds_is_asked_for_by_kind(aura, compositor):
    compositor.copy("", types=("image/png",))
    aura.own_text = "stale text"
    assert aura._get_clipboard_from_worker("TARGETS") == "image/png"


@unix_only
def test_a_window_that_reads_old_text_does_not_stop_the_restore(aura, compositor):
    """The desktop says the dictation is still there, whatever Tk would read."""
    compositor.copy("the dictation")
    aura.own_text = "something older"
    assert aura._restore_clipboard_from_worker("the dictation", "before")
    assert compositor.text == "before"


@unix_only
def test_a_watched_write_that_was_taken_over_protects_nothing(aura, compositor):
    compositor.manager = None
    watch = injector.PasteWatch()
    assert aura._set_clipboard_from_worker("same words", watch=watch)
    aura._write_tk_clipboard("same words again")
    aura.x11_copy("copied just now")
    assert not aura._restore_clipboard_from_worker("same words", "old copy")
    assert compositor.text == "copied just now"


@unix_only
def test_a_long_copy_with_emoji_comes_back_on_the_old_tk_too(aura, compositor, monkeypatch):
    """Tk 8.6 rarely damages one emoji of such a text; leaving the dictation
    there instead lost the whole copy every time."""
    import wayfinder_main

    monkeypatch.setattr(wayfinder_main.tk, "TkVersion", 8.6)
    compositor.copy("the dictation")
    assert aura._restore_clipboard_from_worker("the dictation", "party 🎉 " * 500)
    assert compositor.text == "party 🎉 " * 500


@unix_only
def test_a_protocol_error_is_not_an_answer(compositor):
    compositor.refuse = True
    compositor.copy("unreachable")
    assert wayland_clipboard.read(timeout=1) is None


@unix_only
def test_a_copy_made_during_the_paste_stays(aura, compositor):
    _after_an_old_dictation(aura, compositor)
    aura.paste("the new dictation", then=lambda: compositor.copy("copied mid-paste"))
    assert compositor.text == "copied mid-paste"


@unix_only
def test_a_write_after_another_programs_copy_still_lands(aura, compositor):
    """Tk alone would leave the user's copy there, and Ctrl+V would paste it."""
    assert aura._set_clipboard_from_worker("first")
    compositor.copy("the user's")
    assert aura._set_clipboard_from_worker("second")
    assert compositor.text == "second"


def test_the_own_window_is_believed_only_where_it_is_told(monkeypatch):
    monkeypatch.setattr(injector, "_front_app", lambda: "")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    monkeypatch.setattr(portal_keyboard, "host_is_wayland_desktop", lambda: False)
    assert wayland_clipboard.own_window_sees_it()                   # X11, Game Mode
    assert wayland_clipboard.desktop_read() is None
    monkeypatch.setattr(portal_keyboard, "host_is_wayland_desktop", lambda: True)
    assert not wayland_clipboard.own_window_sees_it()
    monkeypatch.setattr(injector, "_front_app", lambda: "discord")  # an X11 window in front
    assert wayland_clipboard.own_window_sees_it()
    monkeypatch.setattr(injector, "_front_app", lambda: "")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME")
    assert wayland_clipboard.own_window_sees_it() is (sys.platform.startswith("linux"))


@pytest.mark.parametrize("message, shown", [
    ("Injection: This window takes no paste (most terminals do not). Your text is on the "
     "clipboard", True),
    ("Injection: Couldn't paste", False)], ids=["ignored paste", "another error"])
def test_an_ignored_paste_is_said_on_the_desktop(monkeypatch, message, shown):
    import wayfinder_main

    said = []
    monkeypatch.setattr(desktop_notify, "notify", lambda summary, body: said.append((summary, body)))

    class _Inline:
        def __init__(self, target, args=(), **_k):
            self.start = lambda: target(*args)

    monkeypatch.setattr(wayfinder_main.threading, "Thread", _Inline)
    app = SimpleNamespace(config={}, session_generation=1, log=lambda *_: None,
                          _show_error_banner=lambda _t: None, overlay_controller=None,
                          _finish_injection=lambda *a, **k: None)
    app._error_guidance = lambda m: wayfinder_main.WayfinderApp._error_guidance(app, m)
    wayfinder_main.WayfinderApp.on_error(app, message, 1)
    assert bool(said) is shown
    if shown:
        assert said == [("Text not pasted", message.removeprefix("Injection: "))]


def test_the_notification_is_the_desktops_own(monkeypatch):
    calls = []
    bus = SimpleNamespace(call_sync=lambda *args: calls.append(args))
    gio = SimpleNamespace(bus_get_sync=lambda *_: bus, BusType=SimpleNamespace(SESSION=1),
                          DBusCallFlags=SimpleNamespace(NONE=0))
    glib = SimpleNamespace(Variant=lambda kind, value: (kind, value))
    monkeypatch.setattr(desktop_notify.sys, "platform", "linux")
    monkeypatch.setattr(portal_keyboard, "_gi", lambda: (gio, glib))
    assert desktop_notify.notify("Text not pasted", "why")
    (name, path, interface, method, (kind, value), *_), = calls
    assert (name, method) == ("org.freedesktop.Notifications", "Notify")
    assert kind == "(susssasa{sv}i)" and value[3:5] == ("Text not pasted", "why")
    monkeypatch.setattr(portal_keyboard, "_gi", lambda: None)
    assert not desktop_notify.notify("x", "y")


@unix_only
@pytest.mark.parametrize("held, stuck", [
    ({}, False), ({3: 3}, True), ({4: 3}, True), ({6: 3}, True),
    ({3: 1, 4: 2}, False), ({5: 3, 0: 2}, False)],
    ids=["nothing", "alt", "ctrl", "meta", "sticky keys", "shift and caps lock"])
def test_kwin_says_which_modifiers_are_stuck(compositor, held, stuck):
    compositor.keys = {**{key: 0 for key in range(8)}, **held}
    assert kwin_keys.stuck_modifiers() is stuck


@unix_only
def test_a_kwin_that_never_answers_holds_a_dictation_up_only_briefly(compositor):
    compositor.silent = True
    began = time.monotonic()
    assert kwin_keys.stuck_modifiers() is None
    assert time.monotonic() - began < 1.5


@unix_only
def test_a_kwin_that_cannot_say_which_is_not_a_no(compositor, monkeypatch):
    assert kwin_keys.stuck_modifiers() is None                  # not KWin
    compositor.keys, compositor.keys_version = {3: 3, 4: 0, 6: 0}, 4   # an older one
    assert kwin_keys.stuck_modifiers() is None
    compositor.keys, compositor.keys_version = {0: 0}, 5         # one that leaves them out
    assert kwin_keys.stuck_modifiers() is None
    monkeypatch.delenv("WAYLAND_DISPLAY")                        # the Flatpak
    assert kwin_keys.stuck_modifiers() is None



def test_the_flatpak_keeps_the_socket_name_to_itself(monkeypatch):
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("AURA_WAYLAND_DISPLAY", "wayland-1")

    assert wayland_wire.socket_path() == os.path.join("/run/user/1000", "wayland-1")
