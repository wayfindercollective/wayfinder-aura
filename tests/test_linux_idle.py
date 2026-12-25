"""A long dictation must not run into the desktop's idle screen lock (Linux)."""
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import wayfinder_main
from wayfinder.utils import linux_idle
from wayfinder_main import AppState, WayfinderApp


@pytest.fixture
def buses(monkeypatch):
    opened = []

    class Bus:
        def __init__(self):
            self.sent, self.closed = {}, False
            opened.append(self)

        def call(self, dest, _path, _iface, method, args, *_rest):
            self.sent[dest] = (method, args)

        def close_sync(self, _cancellable):
            self.closed = True

    glib = SimpleNamespace(Variant=lambda fmt, value: value)
    repo = types.ModuleType("gi.repository")
    repo.Gio, repo.GLib = MagicMock(), glib
    monkeypatch.setitem(sys.modules, "gi", types.ModuleType("gi"))
    monkeypatch.setitem(sys.modules, "gi.repository", repo)
    monkeypatch.setattr(linux_idle, "_connect", lambda _gio: Bus())
    monkeypatch.setattr(linux_idle, "_held", None)
    return opened


def test_the_screen_lock_is_held_off_for_the_whole_dictation(monkeypatch, buses):
    monkeypatch.setattr(wayfinder_main, "IS_MACOS", False)
    monkeypatch.setattr(wayfinder_main, "IS_WINDOWS", False)
    app = MagicMock(app_state=AppState.IDLE, _game_mode=False)
    for state in (AppState.RECORDING, AppState.PROCESSING):
        WayfinderApp.update_state(app, state)
    assert len(buses) == 1 and not buses[0].closed, "one hold, kept until the text is typed"
    # The portal for the Flatpak, the screen saver for GNOME, whose portal
    # ignores a program without an app id (an AppImage).
    method, args = buses[0].sent["org.freedesktop.portal.Desktop"]
    assert method == "Inhibit" and args[1] == 8   # idle only: locking by hand still works
    assert buses[0].sent["org.freedesktop.ScreenSaver"][0] == "Inhibit"
    WayfinderApp.update_state(app, AppState.IDLE)
    WayfinderApp.update_state(app, AppState.IDLE)
    assert len(buses) == 1 and buses[0].closed
