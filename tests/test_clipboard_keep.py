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

from wayfinder.core import clipboard_keep, injector, x11_clipboard
from wayfinder.utils import platform as platform_utils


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
              "text/uri-list": b"file:///a", "UTF8_STRING": b"/a",
              "application/vnd.portal.filetransfer": b"123", "application/vnd.portal.files": b"123"}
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
], ids=["an empty picture", "an empty file list"])
def test_half_a_copy_is_not_put_back(copied):
    assert _collect(copied) is None


def test_one_kind_of_picture_is_enough():
    """Each is made when asked for: a second one only makes the paste later."""
    unread = AssertionError("read")
    copied = {"application/x-qt-image": unread, "image/jpeg": unread, "image/png": b"png",
              "image/x-icon": unread}
    assert _collect(copied) == {"image/png": b"png"}


def test_copied_text_with_a_picture_of_it_is_left_to_the_text_restore():
    """Spreadsheet cells: text and a picture that takes seconds. Nothing is
    asked for, so the program that copied is free when the text is read."""
    unread = AssertionError("read")
    assert _collect({"image/png": unread, "text/html": unread, "UTF8_STRING": unread}) is None


def test_the_text_of_copied_files_is_read_first_and_never_dropped():
    asked = []

    def one(name, room):
        asked.append(name)
        return None if name == "STRING" else (name.encode(), 1)

    names = ("image/png", "text/uri-list", "UTF8_STRING")
    assert set(clipboard_keep._collect(names, one)) == set(names)
    assert asked[0] == "UTF8_STRING"
    assert clipboard_keep._collect(names + ("STRING",), one) is None
    assert _collect({"text/uri-list": b"file:///a", "UTF8_STRING": TimeoutError()}) is None


def test_a_photos_file_and_address_are_kept_without_a_slow_picture():
    """A large photo in Gwenview: dropping them all would read the address again
    from a program still busy drawing the picture."""
    copied = {"text/uri-list": b"file:///a.jpg", "UTF8_STRING": b"/a.jpg",
              "image/png": TimeoutError()}
    assert _collect(copied) == {"text/uri-list": b"file:///a.jpg", "UTF8_STRING": b"/a.jpg"}


def test_game_mode_reads_no_clipboard_for_a_game_paste(monkeypatch):
    reads = []
    monkeypatch.setattr(platform_utils, "is_game_mode", lambda: True)
    monkeypatch.setattr(injector, "_PORTAL_CLIPBOARD_READ", lambda: reads.append("read"))
    assert injector.copy_for_game_paste() is None
    assert reads == []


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


def _copy(items: dict, busy: float = 0):
    """Another program copies *items*, {type: bytes}, and serves them; for the
    first *busy* seconds it answers nothing."""
    client = x11_clipboard._Client(time.monotonic() + 5)
    d = client.display
    atom = d.intern_atom("CLIPBOARD")
    offered = {name: (name, 8, data) for name, data in items.items()}
    client.window.set_selection_owner(atom, 0)
    d.sync()

    def serve():
        client.deadline = None
        time.sleep(busy)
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


def test_x11_copied_files_come_back_answering_utf8_string(x_server):
    files = {"text/uri-list": b"file:///a", "text/plain": b"/a"}
    _copy(files)
    kept = x11_clipboard.keep_all(clipboard_keep._collect, 5)
    _copy({"UTF8_STRING": b"the dictation"})
    assert x11_clipboard.replace(kept, "the dictation")
    assert _held() == {**files, "UTF8_STRING": b"/a"}


def test_x11_something_newly_copied_wins(x_server):
    _copy({"image/png": b"old picture"})
    kept = x11_clipboard.keep_all(clipboard_keep._collect, 5)
    _copy({"UTF8_STRING": b"copied since"})
    assert not x11_clipboard.replace(kept, "the dictation")
    assert _held() == {"UTF8_STRING": b"copied since"}


def test_x11_an_owner_slow_to_say_what_it_has_is_still_heard(x_server):
    """Giving up on it early would drop the text the restore still waits for."""
    _copy({"UTF8_STRING": b"words"}, busy=0.6)
    assert x11_clipboard.keep_all(clipboard_keep._collect, 0.3) is None


def test_x11_an_owner_that_never_answers_is_waited_for_briefly(x_server):
    client = x11_clipboard._Client(time.monotonic() + 30)
    client.window.set_selection_owner(client.display.intern_atom("CLIPBOARD"), 0)
    client.display.sync()
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        x11_clipboard.keep_all(clipboard_keep._collect, 0.3)
    assert time.monotonic() - started < 2
    client.display.close()
