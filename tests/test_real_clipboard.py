"""A dictation's paste against the real clipboard of the machine running it.

Everything else fakes the clipboard, which is how Windows came to lose copied
pictures and files unnoticed. These replace what is on the clipboard, so they
run only in CI or with AURA_REAL_CLIPBOARD=1. Only what needs a signed-in,
unlocked desktop is stubbed: the window checks and the paste keys. Linux is
covered by tests/desktop.
"""

import ctypes
import os
import struct
import sys
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(
    not (os.environ.get("CI") == "true" or os.environ.get("AURA_REAL_CLIPBOARD") == "1"),
    reason="replaces the real clipboard: CI, or AURA_REAL_CLIPBOARD=1")

KINDS = ["files", "picture", "formatted text", "plain text"]
DICTATED = "the dictated words"


# --- Windows -----------------------------------------------------------------

def _utf16(value):
    return (value + "\0").encode("utf-16-le")


def _windows_copy(win, kind):
    html = win._user32.RegisterClipboardFormatW("HTML Format")
    dropfiles = struct.pack("<IiiII", 20, 0, 0, 0, 1) + _utf16("C:\\report.txt") + b"\0\0"
    bitmap = struct.pack("<IiiHHIIiiII", 40, 2, 2, 1, 24, 0, 16, 0, 0, 0, 0) + bytes(range(16))
    return {
        "files": [(15, dropfiles)],
        "picture": [(8, bitmap)],
        "formatted text": [(13, _utf16("bold")), (html, b"<b>bold</b>\0")],
        "plain text": [(13, _utf16("mine"))],
    }[kind]


def _windows_put(win, pairs):
    with win._clipboard_held(require_owner=True) as held:
        assert held, "the clipboard did not open"
        assert win._user32.EmptyClipboard()
        for fmt, raw in pairs:
            assert win._user32.SetClipboardData(fmt, win._global_copy(raw)), fmt


def _windows_read(win, fmt):
    """The open clipboard's bytes for *fmt*, or None."""
    handle = win._user32.GetClipboardData(fmt)
    if not handle:
        return None
    size = win._kernel32.GlobalSize(handle)
    pointer = win._kernel32.GlobalLock(handle)
    try:
        return ctypes.string_at(pointer, size)
    finally:
        win._kernel32.GlobalUnlock(handle)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows clipboard")
@pytest.mark.parametrize("kind", KINDS)
def test_windows_paste_gives_the_clipboard_back(monkeypatch, kind):
    from wayfinder.core import injector_windows as win

    pasted = []
    monkeypatch.setattr(win, "_require_foreground_window", lambda: None)
    monkeypatch.setattr(win, "_refuse_own_window", lambda _text: None)
    monkeypatch.setattr(win, "require_modifier_release_windows", lambda: None)
    monkeypatch.setattr(win, "_press_keys",
                        lambda _keys: pasted.append(win._clipboard_get_windows()))
    copied = _windows_copy(win, kind)
    _windows_put(win, copied)
    try:
        win.inject_text_paste_windows(DICTATED)
        win._pending_restore.flush()
        assert pasted == [DICTATED], "Ctrl+V did not find the dictation on the clipboard"
        with win._clipboard_held() as held:
            assert held
            for fmt, raw in copied:
                back = _windows_read(win, fmt)
                # Windows may round a block's size up.
                assert back is not None and back.startswith(raw), f"format {fmt} was lost"
    finally:
        _windows_put(win, [])


# --- macOS -------------------------------------------------------------------

MAC_COPIES = {
    "files": [("public.file-url", b"file:///tmp/report.txt")],
    "picture": [("public.png", b"\x89PNG\r\n\x1a\n" + bytes(range(64)))],
    "formatted text": [("public.utf8-plain-text", b"bold"), ("public.html", b"<b>bold</b>")],
    "plain text": [("public.utf8-plain-text", b"mine")],
}


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS pasteboard")
@pytest.mark.parametrize("kind", KINDS)
def test_mac_paste_gives_the_pasteboard_back(monkeypatch, kind):
    import AppKit
    from Foundation import NSData

    from wayfinder.core import injector, macos_paste

    # A real pasteboard of this test's own, in place of the one the user copies to.
    board = AppKit.NSPasteboard.pasteboardWithUniqueName()
    item = AppKit.NSPasteboardItem.alloc().init()
    for type_name, raw in MAC_COPIES[kind]:
        item.setData_forType_(NSData.dataWithBytes_length_(raw, len(raw)), type_name)
    board.clearContents()
    assert board.writeObjects_([item])
    monkeypatch.setattr(AppKit, "NSPasteboard",
                        SimpleNamespace(generalPasteboard=lambda: board))
    pasted = []
    monkeypatch.setattr(macos_paste, "post_command_v", lambda: pasted.append(
        str(board.stringForType_(AppKit.NSPasteboardTypeString))))
    monkeypatch.setattr(macos_paste, "frontmost_window_id", lambda: None)
    monkeypatch.setattr(macos_paste, "aura_menu_open", lambda: False)
    monkeypatch.setattr(injector, "_wait_for_macos_modifier_release", lambda: True)
    try:
        injector.inject_text(DICTATED)
        macos_paste.pending_restore.flush()
        assert pasted == [DICTATED], "Cmd+V did not find the dictation on the clipboard"
        back = board.pasteboardItems()[0]
        for type_name, raw in MAC_COPIES[kind]:
            data = back.dataForType_(type_name)
            assert data is not None and bytes(data) == raw, f"{type_name} was lost"
    finally:
        board.releaseGlobally()
