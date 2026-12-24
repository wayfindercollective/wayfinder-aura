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
def calls(monkeypatch):
    sent = []

    class Bus:
        def get_unique_name(self):
            return ":1.42"

        def call(self, _dest, path, _iface, method, args, *_rest):
            sent.append((method, path, args))

    gio = SimpleNamespace(bus_get_sync=lambda *_a: Bus(), BusType=SimpleNamespace(SESSION=2),
                          DBusCallFlags=SimpleNamespace(NONE=0))
    glib = SimpleNamespace(Variant=lambda fmt, value: value)
    repo = types.ModuleType("gi.repository")
    repo.Gio, repo.GLib = gio, glib
    monkeypatch.setitem(sys.modules, "gi", types.ModuleType("gi"))
    monkeypatch.setitem(sys.modules, "gi.repository", repo)
    monkeypatch.setattr(linux_idle, "_held", None)
    return sent


def test_the_screen_lock_is_held_off_for_the_whole_dictation(monkeypatch, calls):
    monkeypatch.setattr(wayfinder_main, "IS_MACOS", False)
    monkeypatch.setattr(wayfinder_main, "IS_WINDOWS", False)
    app = MagicMock(app_state=AppState.IDLE, _game_mode=False)
    for state in (AppState.RECORDING, AppState.PROCESSING):
        WayfinderApp.update_state(app, state)
    assert [c[0] for c in calls] == ["Inhibit"], "one hold, kept until the text is typed"
    _parent, flags, options = calls[0][2]
    assert flags == 8   # idle: the screen stays unlocked, sleep by hand still works
    WayfinderApp.update_state(app, AppState.IDLE)
    WayfinderApp.update_state(app, AppState.IDLE)
    assert [c[0] for c in calls] == ["Inhibit", "Close"]
    assert calls[1][1].endswith("/request/1_42/" + options["handle_token"])
