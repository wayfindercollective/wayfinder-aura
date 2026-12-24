"""Linux: a shortcut that cannot work yet is explained, with the step that fixes it."""

from types import SimpleNamespace

import pytest

import wayfinder_main as wm
from wayfinder.hotkeys import readiness
from wayfinder.hotkeys.types import EventType
from wayfinder.ui import welcome

App = wm.WayfinderApp


@pytest.fixture(autouse=True)
def _linux(monkeypatch):
    monkeypatch.setattr(wm, "_IS_LINUX", True)
    monkeypatch.setattr(wm, "HAS_EVDEV", True)
    monkeypatch.setattr(wm, "save_config", lambda config: None)
    monkeypatch.setattr(welcome.sys, "platform", "linux")


def _devices(monkeypatch, **nodes):
    """/dev/input with these nodes: name -> (readable, is a keyboard)."""
    paths = {f"/dev/input/{name}": state for name, state in nodes.items()}
    monkeypatch.setattr(readiness.glob, "glob", lambda pattern: list(paths))
    monkeypatch.setattr(readiness.os, "access", lambda path, mode: paths[path][0])
    real = readiness.keyboard_access_blocked
    monkeypatch.setattr(readiness, "keyboard_access_blocked",
                        lambda: real(lambda path: paths[path][1]))


def _groups(monkeypatch, etc="input:x:104:\n", usr=""):
    texts = {"/etc/group": etc, "/usr/lib/group": usr}
    monkeypatch.setattr(readiness, "Path", lambda path: SimpleNamespace(
        read_text=lambda **_kw: texts[path]))


def _app(backend, **extra):
    app = SimpleNamespace(
        config={}, log=lambda m: None, _hotkey_backend=backend,
        _hotkey_thread=SimpleNamespace(is_alive=lambda: True),
        _compositor_owns_hotkeys=lambda: False,
        get_hotkey_display=lambda: "Ctrl+Alt+Space",
        _record_hotkey_is_tap_hold=lambda: False,
        _update_portal_binding_captions=lambda: None, **extra)
    for name in ("_find_shortcut_problem", "_shortcut_notice", "_refresh_shortcut_notice",
                 "_update_shortcut_banner", "_external_shortcut_heard",
                 "_cancel_hotkey_display", "_on_portal_notice", "_place_hotkey_chip",
                 "_refresh_dictate_setup_chip", "_dictate_setup_chip_text"):
        setattr(app, name, getattr(App, name).__get__(app))
    app._refresh_shortcut_notice()
    return app


def _tour_text(app, step, help_shown=False, transcript=""):
    """What the tour writes on ``step`` (labels, commands, buttons), without Tk."""
    said = []

    class Widget:
        def __init__(self, *_a, text="", **_kw):
            said.append(text)

        def pack(self, **_kw):
            return self

    pane = welcome.WelcomePane.__new__(welcome.WelcomePane)
    pane.app = app
    pane._ctk = SimpleNamespace(CTkLabel=Widget, CTkFrame=Widget)
    pane._transcript, pane._help_shown, pane._dictation_error = transcript, help_shown, ""
    pane._wrap_labels = []
    pane._wraplength = lambda: 400
    pane._body_label = pane._status_label = lambda _b, text, *_a, **_kw: said.append(text)
    pane._continue_button = lambda _b, text, **_kw: said.append(text)
    pane._schedule_help = lambda: None
    with pytest.MonkeyPatch.context() as patch:
        import wayfinder.ui.command_row as row
        patch.setattr(row, "build_command_row", lambda _p, command: Widget(text=command))
        getattr(pane, f"_render_{step}")(None)
    return "\n".join(said)


def test_no_readable_keyboard_is_explained_in_the_tour(monkeypatch):
    _devices(monkeypatch, event0=(False, True), event1=(False, False))
    _groups(monkeypatch)
    app = _app("evdev")
    for text in (_tour_text(app, "hotkey"), _tour_text(app, "dictate", help_shown=True)):
        assert "sudo usermod -aG input $USER" in text and "log out and back in" in text
        assert "press it once" not in text and "check your mic" not in text
        assert "Shift+Esc" not in text and "Ctrl+Alt+Space" not in text
    assert app._cancel_hotkey_display() is None


def test_a_working_shortcut_keeps_the_tour_as_it_was(monkeypatch):
    _devices(monkeypatch, event0=(True, True))
    text = _tour_text(_app("evdev"), "hotkey")
    assert text == ("Ctrl+Alt+Space\n"
                    "press it once to start a dictation — press it again to stop.\n"
                    "Changed your mind? Press Shift+Esc to cancel — nothing is typed.\n"
                    "continue")


def test_atomic_desktops_get_a_command_that_works_there(monkeypatch):
    """Bazzite/Silverblue keep the group in /usr/lib/group, where a plain
    usermod adds nobody."""
    _devices(monkeypatch, event0=(False, True))
    _groups(monkeypatch, etc="wheel:x:10:me\n", usr="input:x:104:\n")
    command = _app("evdev")._shortcut_notice().command
    assert command.startswith("grep '^input:' /usr/lib/group | sudo tee -a /etc/group && ")
    assert command.endswith("sudo usermod -aG input $USER")


def test_a_member_who_has_not_logged_in_again_is_told_only_that(monkeypatch):
    import getpass
    _devices(monkeypatch, event0=(False, True))
    _groups(monkeypatch, etc="input:x:104:me\n")
    monkeypatch.setattr(getpass, "getuser", lambda: "me")
    notice = _app("evdev")._shortcut_notice()
    assert "Log out of your desktop and back in" in notice.text and not notice.command


def test_a_desktop_without_shortcuts_shows_the_toggle_command(monkeypatch):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME")
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    text = _tour_text(_app("unavailable"), "hotkey")
    assert "flatpak run io.wayfindercollective.WayfinderAura --toggle" in text
    assert "Custom Shortcuts" in text and "press it once" not in text


def test_a_refused_or_keyless_desktop_shortcut_is_explained():
    app = _app("portal")
    assert app._shortcut_notice() is None          # the dialog is still open
    app._on_portal_notice("refused")
    app._refresh_shortcut_notice()
    refused = app._shortcut_notice().text
    # KDE never asks a second time: its settings are the way back.
    assert "open it again" in refused and "Toggle voice recording" in refused
    keyless = _app("portal", _portal_triggers={"style-toggle": "Ctrl+Alt+Return"})
    assert "Toggle voice recording" in keyless._shortcut_notice().text
    assert _app("portal", _portal_triggers={"record-toggle": "F3"})._shortcut_notice() is None


def test_a_shortcut_kde_delivers_needs_no_notice(monkeypatch):
    _devices(monkeypatch, event0=(False, True))
    app = _app("evdev")
    app._compositor_owns_hotkeys = lambda: True
    app._refresh_shortcut_notice()
    assert app._shortcut_notice() is None


def test_a_press_from_a_desktop_shortcut_ends_the_notice_but_the_tray_does_not(monkeypatch):
    app = _app("unavailable", _pressed=[], app_state=None, _record_toggle_suppress_until=0)
    app.on_hotkey = lambda: app._pressed.append(True)
    monkeypatch.setitem(wm._HOTKEY_CAPTURE, "armed", False)
    monkeypatch.setitem(wm._HOTKEY_CAPTURE, "suppress_until", 0)
    App.handle_event(app, EventType.HOTKEY_PRESSED, "tray")
    assert app._shortcut_notice() is not None
    App.handle_event(app, EventType.HOTKEY_PRESSED, None)
    assert app._shortcut_notice() is None and app._pressed == [True, True]


class _Widget:
    """Stands in for a label or frame on the main window."""
    shown, text = True, ""

    def pack(self, **_kw):
        self.shown = True

    def pack_forget(self):
        self.shown = False

    def configure(self, text):
        self.text = text


def test_the_main_window_shows_the_key_only_while_it_can_work(monkeypatch):
    _devices(monkeypatch, event0=(False, True))
    _groups(monkeypatch)
    app = _app("evdev", _hero_hotkey_chip=_Widget(), _dictate_setup_label=_Widget())
    assert not app._hero_hotkey_chip.shown
    assert "Ctrl+Alt+Space" not in app._dictate_setup_label.text
    app._place_hotkey_chip()  # the window lays itself out again
    assert not app._hero_hotkey_chip.shown
    monkeypatch.setattr(readiness, "keyboard_access_blocked", lambda: False)
    app._refresh_shortcut_notice()
    assert app._hero_hotkey_chip.shown
    assert "Ctrl+Alt+Space" in app._dictate_setup_label.text


def test_after_a_desktop_shortcut_press_the_tour_does_not_name_auras_own_key(monkeypatch):
    monkeypatch.delenv("FLATPAK_ID", raising=False)
    app = _app("unavailable")
    app._external_shortcut_heard()
    for text in (_tour_text(app, "hotkey"), _tour_text(app, "dictate", help_shown=True)):
        assert "your desktop shortcut" in text and "Ctrl+Alt+Space" not in text
