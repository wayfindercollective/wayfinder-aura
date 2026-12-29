"""A copied picture or files through a paste: what is kept, and the X11 side.

The Wayland side and the paste paths are in test_background_clipboard.py.
"""
import os
import shutil
import subprocess
import sys
import threading
import time

import pytest

from wayfinder.core import clipboard_keep, x11_clipboard


def _collect(copied: dict, room_used=None):
    def one(name, room):
        data = copied[name]
        if isinstance(data, Exception):
            raise data
        return None if len(data) > room else (data, len(data))

    return clipboard_keep._collect(tuple(copied), one)


def test_text_alone_is_left_to_the_text_restore():
    assert _collect({"UTF8_STRING": b"words", "text/html": b"<b>words</b>"}) is None


def test_files_and_pictures_are_read_without_the_copying_programs_leftovers():
    copied = {"TARGETS": b"x", "TIMESTAMP": b"1", "x-special/gnome-copied-files": b"copy\nfile:///a",
              "text/uri-list": b"file:///a", "UTF8_STRING": b"/a"}
    assert set(_collect(copied)) == {"x-special/gnome-copied-files", "text/uri-list", "UTF8_STRING"}
    copied = {"image/x-bmp": b"converted", "image/png": b"png", "text/html": b"<img>"}
    assert set(_collect(copied)) == {"image/png", "text/html"}
    assert set(_collect({"image/x-only-this": b"kept"})) == {"image/x-only-this"}


def test_a_password_managers_copy_is_not_read():
    copied = {"x-kde-passwordManagerHint": b"secret", "image/png": AssertionError("read")}
    assert _collect(copied) is clipboard_keep.SECRET


@pytest.mark.parametrize("copied", [
    {"image/png": b""},
    {"text/uri-list": b"", "UTF8_STRING": b"/a"},
    {"text/uri-list": b"file:///a", "image/png": TimeoutError()},
], ids=["an empty picture", "an empty file list", "a picture that never arrives"])
def test_half_a_copy_is_not_put_back(copied):
    assert _collect(copied) is None


def test_too_much_is_not_put_back(monkeypatch):
    monkeypatch.setattr(clipboard_keep, "_MAX_BYTES", 4)
    assert _collect({"image/png": b"12345"}) is None


def test_what_only_came_too_late_is_left_out():
    got = _collect({"image/png": b"png", "text/html": TimeoutError()})
    assert got == {"image/png": b"png"}
    assert _collect({"image/png": TimeoutError()}) is clipboard_keep.SILENT


@pytest.fixture
def x_server(monkeypatch):
    """A virtual X server with a clipboard of its own."""
    pytest.importorskip("Xlib")
    if not sys.platform.startswith("linux") or not shutil.which("Xvfb"):
        pytest.skip("needs Xvfb")
    read_end, write_end = os.pipe()
    server = subprocess.Popen(["Xvfb", "-displayfd", str(write_end), "-screen", "0", "64x64x24"],
                              pass_fds=[write_end], stderr=subprocess.DEVNULL)
    os.close(write_end)
    with os.fdopen(read_end) as pipe:
        number = pipe.readline().strip()
    monkeypatch.setenv("DISPLAY", f":{number}")
    monkeypatch.delenv("XAUTHORITY", raising=False)
    yield
    server.terminate()
    server.wait(10)


def _copy(items: dict):
    """Another program copies *items*, {type: bytes}, and serves them."""
    client = x11_clipboard._Client(time.monotonic() + 5)
    d = client.display
    atom = d.intern_atom("CLIPBOARD")
    offered = {name: (name, 8, data) for name, data in items.items()}
    client.window.set_selection_owner(atom, 0)
    d.sync()

    def serve():
        client.deadline = None
        try:
            x11_clipboard._answer(client, offered, 0)
        except Exception:
            pass

    threading.Thread(target=serve, daemon=True).start()


def _held() -> "dict | None":
    found = x11_clipboard.keep_all(
        lambda names, one: {name: one(name, 1 << 30) for name in names
                            if name not in clipboard_keep._UNKEPT}, 5)
    return found and {name: value[0][2] for name, value in found.items()}


def test_x11_a_picture_comes_back_over_the_dictation(x_server):
    picture = {"image/png": os.urandom(3_000_000), "text/html": b"<img>"}   # sent in pieces
    _copy(picture)
    kept = x11_clipboard.keep_all(clipboard_keep._collect, 5)
    _copy({"UTF8_STRING": "Grüße".encode()})
    assert x11_clipboard.replace(kept, "Grüße")
    assert _held() == picture
    assert x11_clipboard.keep_all(clipboard_keep._collect, 5) == kept   # and the next paste


def test_x11_something_newly_copied_wins(x_server):
    _copy({"image/png": b"old picture"})
    kept = x11_clipboard.keep_all(clipboard_keep._collect, 5)
    _copy({"UTF8_STRING": b"copied since"})
    assert not x11_clipboard.replace(kept, "the dictation")
    assert _held() == {"UTF8_STRING": b"copied since"}


def test_x11_an_owner_that_never_answers_is_waited_for_briefly(x_server):
    client = x11_clipboard._Client(time.monotonic() + 30)
    client.window.set_selection_owner(client.display.intern_atom("CLIPBOARD"), 0)
    client.display.sync()
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        x11_clipboard.keep_all(clipboard_keep._collect, 0.3)
    assert time.monotonic() - started < 2
    client.display.close()
