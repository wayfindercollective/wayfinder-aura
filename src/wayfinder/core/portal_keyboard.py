"""Typing through the RemoteDesktop portal: Aura's keyboard on Wayland desktops.

The Flatpak's windows and tools are X11 ones, so xdotool there reaches
X11/XWayland windows and nothing else: a native Wayland window (most KDE and GNOME apps, Firefox on
Wayland) never saw a dictation. The desktop's RemoteDesktop portal is the one
input path a sandboxed app has into every window: the compositor types the
keys itself, as if from a keyboard, so they reach Wayland and XWayland windows
alike (Wine and Proton games included) and never cross XWayland's XTest bridge
that dropped keys.

    CreateSession → SelectDevices(keyboard, persist until revoked) → Start
    → NotifyKeyboardKeycode press/release for every character

Keys are sent the way a keyboard sends them: the key that carries the
character in the current layout, with Shift pressed around it when the
character is on the Shift level. The layout is read from the X server's
keymap (XWayland mirrors the compositor's; X keycode - 8 = evdev code).
Keysyms were tried first and are kept as the fallback when no X server is
reachable: KWin 6.4 (SteamOS 3.8) types a keysym's key without Shift into
XWayland windows ("Hello!" arrived as "hello1"), and XWayland is where
Wine and Proton games live.

Start shows the desktop's "allow remote control" dialog once. The restore
token from Start (stored next to the config) lets every later launch start
without a dialog; each Start returns a fresh token. The session is opened at
app launch, never mid-dictation, and kept for the app's lifetime. A declined
request is remembered so the dialog is not shown on every launch; the user can
ask again from Settings.

Not used in SteamOS Game Mode: gamescope has no RemoteDesktop portal, and
xdotool on gamescope's own X server reaches every game there. X11 sessions
keep xdotool too (the KDE portal refuses remote control on X11).

The session thread owns a private D-Bus connection on its own GLib context
(the same pattern as hotkeys/dbus.py); key calls come from the injection
thread with ``call_sync``, which is safe from any thread.
"""
from __future__ import annotations

import ctypes
import json
import secrets
import threading
import time
import unicodedata
from pathlib import Path
from typing import Callable, Optional

_PORTAL_DEST = "org.freedesktop.portal.Desktop"
_PORTAL_PATH = "/org/freedesktop/portal/desktop"
_REQUEST_IFACE = "org.freedesktop.portal.Request"
_SESSION_IFACE = "org.freedesktop.portal.Session"
_REMOTE_IFACE = "org.freedesktop.portal.RemoteDesktop"
_REGISTRY_IFACE = "org.freedesktop.host.portal.Registry"

DEVICE_KEYBOARD = 1
KEY_LEFTSHIFT = 42  # evdev; used when the layout has no Shift_L
KEY_LEFTCTRL, KEY_LEFTALT, KEY_LEFTMETA = 29, 56, 125
# Pause after every Shift press and release when typing by key code. On KDE
# the virtual keyboard (plasma-keyboard, KWin's default input method on Fedora
# KDE and Bazzite) receives each key and modifier change and echoes the
# modifier state back, and KWin applies that echo to its own state. An echo of
# "Shift down" that lands after Aura's Shift release leaves Shift on until the
# next Shift key, so "Give me the summary." arrives as "GivE ME THE SUMMARY>".
# Stress test 2026-11-10 (KWin 6.7.5): 5 stuck lines in 200 with no pause,
# 0 with this pause, 0 with the virtual keyboard turned off.
SHIFT_SETTLE_S = 0.012
# The same echo can leave Ctrl, Alt or Meta on after the user's own shortcut:
# with Ctrl+Alt+Space the text then ran as shortcuts (Alt+Space opened KRunner)
# and none of it was typed. A press and release takes the modifier off again.
# Under load the echo itself came some 0.1 s late, so each step gives it time.
MODIFIER_SETTLE_S = 0.06
_MAIN_BLOCK_LAST = 88  # evdev KEY_F12: Esc..F12 incl. letters, digits, keypad
PERSIST_UNTIL_REVOKED = 2
_RESPONSE_OK = 0
_RESPONSE_CANCELLED = 1

# CreateSession and SelectDevices answer at once; Start waits for the user.
_SETUP_TIMEOUT_S = 20
_CALL_TIMEOUT_MS = 2000

_STATE_FILE = "portal-keyboard.json"

# Keysyms for the characters and keys Aura sends.
KEYSYM_RETURN = 0xFF0D
_CHAR_KEYSYMS = {"\n": KEYSYM_RETURN, "\r": KEYSYM_RETURN, "\t": 0xFF09}
_NAMED_KEYSYMS = {
    "return": KEYSYM_RETURN, "enter": KEYSYM_RETURN, "tab": 0xFF09,
    "escape": 0xFF1B, "backspace": 0xFF08, "space": 0x20,
    "ctrl": 0xFFE3, "control": 0xFFE3, "shift": 0xFFE1, "alt": 0xFFE9,
    "super": 0xFFEB,
}


class PortalKeyboardError(Exception):
    """A key could not be sent through the portal."""


def keysym_for_char(ch: str) -> int:
    """The X keysym for one character: Latin-1 keysyms equal the code point,
    everything else uses the Unicode keysym range."""
    if ch in _CHAR_KEYSYMS:
        return _CHAR_KEYSYMS[ch]
    cp = ord(ch)
    if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF:
        return cp
    return 0x01000000 | cp


def keysym_for_name(name: str) -> int:
    """Keysym for a key name ("Return", "ctrl", "v")."""
    key = name.strip()
    if key.lower() in _NAMED_KEYSYMS:
        return _NAMED_KEYSYMS[key.lower()]
    if len(key) == 1:
        return keysym_for_char(key)
    raise PortalKeyboardError(f"unknown key name {name!r}")


def untypeable_chars(text: str, key_for: Callable[[int], Optional[tuple]]) -> set:
    """Characters the current layout has no plain or Shift key for.

    Typing them would drop them (or need AltGr, which the portal cannot be
    trusted to add), so the caller pastes such text instead.
    """
    return {ch for ch in set(text) if key_for(keysym_for_char(ch)) is None}


class X11Layout:
    """Where each keysym sits on the keyboard: ``key_for(keysym)`` gives
    (evdev keycode, needs Shift) or None. Read from the X server's keymap,
    which XWayland keeps equal to the compositor's layout. Connects on first
    use; ``available`` is False when there is no X server to ask.
    """

    def __init__(self, display_factory=None):
        self._factory = display_factory
        self._disp = None
        self._failed = False

    def _display(self):
        if self._disp is None and not self._failed:
            try:
                if self._factory is not None:
                    self._disp = self._factory()
                else:
                    from Xlib import display
                    self._disp = display.Display()
            except Exception:
                self._failed = True
        return self._disp

    @property
    def available(self) -> bool:
        return self._display() is not None

    def key_for(self, keysym: int) -> Optional[tuple]:
        disp = self._display()
        if disp is None:
            return None
        try:
            codes = list(disp.keysym_to_keycodes(keysym))
        except Exception:
            return None
        # Core keymap index: 0 = plain, 1 = Shift (2, 3 = second group,
        # 4, 5 = AltGr levels: not typed, pasted instead). A key on the main
        # block wins over an exotic one even when it needs Shift: evdev
        # layouts also put "(" and ")" unshifted on KEY_KPLEFTPAREN/
        # KEY_KPRIGHTPAREN (179/180), which GTK reads but Wine drops.
        best = None
        for code, index in codes:
            if index not in (0, 1) or code < 8:
                continue
            rank = (code - 8 > _MAIN_BLOCK_LAST, index, code)
            if best is None or rank < best[0]:
                best = (rank, code - 8, index == 1)
        return (best[1], best[2]) if best else None

    __call__ = key_for

    def close(self) -> None:
        if self._disp is not None:
            try:
                self._disp.close()
            except Exception:
                pass
            self._disp = None


def layout_characters() -> set:
    """Every character the X keyboard layout can type, the AltGr ones included."""
    try:
        from Xlib import display
        disp = display.Display()
        try:
            low, high = disp.display.info.min_keycode, disp.display.info.max_keycode
            keys = disp.get_keyboard_mapping(low, high - low + 1)
        finally:
            disp.close()
    except Exception:
        return set()
    try:   # layouts also use the old names of letters: "ł" is 0x1b3
        to_char = ctypes.CDLL("libxkbcommon.so.0").xkb_keysym_to_utf32
    except (OSError, AttributeError):
        def to_char(symbol):
            return symbol if symbol < 0x100 else max(0, symbol - 0x01000000)
    return {chr(code) for code in map(to_char, {s for key in keys for s in key})
            if 0 < code < 0x110000}


# Letters with no accent to strip: without these they vanished.
_PLAIN_LETTERS = str.maketrans({
    "ß": "ss", "ẞ": "SS", "ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "æ": "ae", "Æ": "Ae",
    "œ": "oe", "Œ": "Oe", "ı": "i", "đ": "d", "Đ": "D", "ð": "d", "Ð": "D", "þ": "th", "Þ": "Th",
})


def ascii_fold(text: str) -> str:
    """Accents stripped (café -> cafe); the last resort when nothing can paste."""
    text = text.translate(_PLAIN_LETTERS)
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


# --------------------------------------------------------------------------
# When to use it
# --------------------------------------------------------------------------

def _gi():
    try:
        import gi
        gi.require_version("Gio", "2.0")
        gi.require_version("GLib", "2.0")
        from gi.repository import Gio, GLib
        return Gio, GLib
    except Exception:
        return None


def gamescope_x_server() -> bool:
    """True when DISPLAY is gamescope's X server (SteamOS Game Mode or a
    gamescope window): its root window carries GAMESCOPE_* properties."""
    try:
        from Xlib import X, display
    except Exception:
        return False
    try:
        disp = display.Display()
    except Exception:
        return False
    try:
        root = disp.screen().root
        atom = disp.intern_atom("GAMESCOPE_FOCUSED_WINDOW", only_if_exists=True)
        if not atom:
            return False
        return root.get_full_property(atom, X.AnyPropertyType) is not None
    except Exception:
        return False
    finally:
        try:
            disp.close()
        except Exception:
            pass


def host_is_wayland_desktop() -> bool:
    """A Wayland desktop session (KDE Plasma, GNOME), not Game Mode and not X11.

    Inside the Flatpak XDG_SESSION_TYPE is forced to x11, so the X server is
    asked instead: XWayland means a Wayland compositor, and gamescope (also
    XWayland) is told apart by its root properties.
    """
    import os
    import sys

    if not sys.platform.startswith("linux"):
        return False
    try:
        from ..utils.platform import is_game_mode
        if is_game_mode():
            return False
    except Exception:
        pass
    try:
        from .injector import _running_under_xwayland
        xwayland = _running_under_xwayland()
    except Exception:
        xwayland = False
    if not xwayland and not (os.environ.get("WAYLAND_DISPLAY")
                             and os.environ.get("XDG_SESSION_TYPE") != "x11"):
        return False
    return not gamescope_x_server()


def host_app_id() -> str:
    """The app ID the AppImage registers with the portal, or "" (no registration).

    A Flatpak is identified by its sandbox. A host process only by its systemd
    scope, which an AppImage started from a file manager or terminal does not
    carry: the desktop then cannot name Aura in the dialog or keep its approval
    for the next launch. The AppImage installs
    io.wayfindercollective.WayfinderAura.desktop (utils/desktop_integration.py),
    so it registers under that ID. Source runs have no such desktop file.
    """
    try:
        from ..utils.desktop_integration import APP_ID, _xdg_data_home
        from ..utils.platform import is_appimage, is_flatpak
        if is_flatpak() or not is_appimage():
            return ""
        if not (_xdg_data_home() / "applications" / f"{APP_ID}.desktop").is_file():
            return ""
        return APP_ID
    except Exception:
        return ""


def register_host_app(bus, Gio, GLib, app_id: str) -> bool:
    """Tell the portal which app this connection is (xdg-desktop-portal 1.19+).

    Must be the connection's first portal call. Older portals lack the
    Registry and a launcher's scope may already name the app; either way the
    call fails harmlessly and the desktop identifies Aura as before.
    """
    if not app_id:
        return False
    try:
        # The setup timeout, not the key timeout: a portal still starting
        # (D-Bus activation at login) answered after 2 s in testing, and a
        # registration that lands late still holds.
        bus.call_sync(_PORTAL_DEST, _PORTAL_PATH, _REGISTRY_IFACE, "Register",
                      GLib.Variant("(sa{sv})", (app_id, {})), None,
                      Gio.DBusCallFlags.NONE, _SETUP_TIMEOUT_S * 1000, None)
        return True
    except Exception as exc:
        print(f"[portal-keyboard] not registered as {app_id}: {exc}", flush=True)
        return False


def portal_keyboard_offered(bus=None) -> bool:
    """The desktop's RemoteDesktop portal exists and offers a keyboard."""
    gi = _gi()
    if gi is None:
        return False
    Gio, GLib = gi
    try:
        if bus is None:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync(
            _PORTAL_DEST, _PORTAL_PATH, "org.freedesktop.DBus.Properties", "Get",
            GLib.Variant("(ss)", (_REMOTE_IFACE, "AvailableDeviceTypes")),
            GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, _CALL_TIMEOUT_MS, None,
        )
        return bool(int(reply.unpack()[0]) & DEVICE_KEYBOARD)
    except Exception:
        return False


# --------------------------------------------------------------------------
# Remembered state (restore token, declined)
# --------------------------------------------------------------------------

def _state_path() -> Path:
    from ..utils.platform import get_config_dir
    return get_config_dir() / _STATE_FILE


def load_state(path: Optional[Path] = None) -> dict:
    try:
        data = json.loads((path or _state_path()).read_text())
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    if not isinstance(data.get("restore_token", ""), str):
        data["restore_token"] = ""  # hand-edited: ask again rather than fail every launch
    return data


def save_state(update: dict, path: Optional[Path] = None) -> None:
    target = path or _state_path()
    data = load_state(target)
    data.update(update)
    try:
        from ..utils.fs_security import atomic_write_json
        # Owner-only from creation: the restore token lets Aura type without asking.
        atomic_write_json(target, data)
    except Exception:
        pass


# --------------------------------------------------------------------------
# The session
# --------------------------------------------------------------------------

_before_keys: list = []


def check_before_keys(check: Callable[[], None]) -> None:
    """Run *check* under the type lock, right before any key goes out; it
    raises to send nothing. A typing that waited for another one to finish is
    asked again there (the injector registers its cancellation: Sol mac r12)."""
    if check not in _before_keys:
        _before_keys.append(check)


def _check_before_keys() -> None:
    for check in _before_keys:
        check()


class PortalKeyboard:
    """One keyboard-only RemoteDesktop session, kept open while the app runs."""

    IDLE, STARTING, WAITING, READY, DECLINED, FAILED, CLOSED = (
        "idle", "starting", "waiting for approval", "ready", "declined", "failed", "closed")

    def __init__(self, *, state_path: Optional[Path] = None, bus_factory=None):
        self._state_path = state_path
        self._bus_factory = bus_factory
        self._state = self.IDLE
        self._detail = ""
        self._bus = None
        self._session = ""
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._changed = threading.Condition()
        self._type_lock = threading.Lock()
        self._listeners: list = []
        # start() is serialized (two starters must not launch two workers);
        # close() only counts and signals, so it never waits on a starter.
        self._lifecycle = threading.Lock()
        self._close_count = 0

    # -- status ---------------------------------------------------------------
    @property
    def state(self) -> str:
        return self._state

    @property
    def detail(self) -> str:
        return self._detail

    def ready(self) -> bool:
        return self._state == self.READY and bool(self._session) and self._bus is not None

    @property
    def close_count(self) -> int:
        """How many times close() ran; start(after_closes=...) uses it to drop a
        start that was asked for before the latest close."""
        return self._close_count

    def mark_failed(self, detail: str) -> None:
        """Keys stopped reaching the desktop although no Closed signal came (a
        portal backend restart): stop routing dictation here, so the next one
        takes the normal fallback instead of failing the same way again."""
        if self._state == self.READY:
            self._set(self.FAILED, detail)

    def on_change(self, callback: Callable[[str, str], None]) -> None:
        """callback(state, detail) on every state change (any thread)."""
        self._listeners.append(callback)

    def _set(self, state: str, detail: str = "") -> None:
        with self._changed:
            self._state, self._detail = state, detail
            self._changed.notify_all()
        for callback in list(self._listeners):
            try:
                callback(state, detail)
            except Exception:
                pass

    def wait_until_settled(self, timeout: float) -> str:
        """Wait while starting (not while the dialog waits for the user)."""
        deadline = time.monotonic() + timeout
        with self._changed:
            while self._state in (self.IDLE, self.STARTING) and self._thread is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._changed.wait(left)
        return self._state

    # -- lifecycle ------------------------------------------------------------
    def start(self, *, parent_window: str = "", ask_again: bool = False,
              log: Optional[Callable[[str], None]] = None,
              may_ask: Optional[Callable[[], bool]] = None,
              after_closes: Optional[int] = None) -> bool:
        """Open the session in the background. False when nothing was started
        (already running, a declined request and ``ask_again`` is False, or a
        close() since ``after_closes``, the close_count the caller saw when it
        decided to start). ``may_ask`` holds the request that can show the
        desktop's dialog until it returns True (the app: no dictation running).
        """
        closes = self._close_count if after_closes is None else after_closes
        with self._lifecycle:
            if self._close_count != closes:
                return False  # switched off after this start was asked for
            if self._thread is not None and self._thread.is_alive():
                if not self._stop.is_set():
                    return False
                self._thread.join(timeout=2.0)  # closing: let it finish first
                if self._thread.is_alive():
                    return False
            remembered = load_state(self._state_path)
            if remembered.get("declined") and not ask_again:
                self._set(self.DECLINED, "declined earlier")
                return False
            self._stop.clear()
            self._set(self.STARTING)
            self._thread = threading.Thread(
                target=self._run,
                args=(parent_window, remembered.get("restore_token") or "", log, may_ask,
                      closes),
                name="wayfinder-portal-keyboard", daemon=True)
            self._thread.start()
            # Still under the lock: a close() during the state read cancels this
            # worker, and only this one (a later start cannot slip in between).
            if self._close_count != closes:
                self._stop.set()
        return True

    def close(self) -> None:
        self._close_count += 1
        self._stop.set()
        bus, session = self._bus, self._session
        if bus is not None and session:
            gi = _gi()
            if gi is not None:
                Gio, _GLib = gi
                try:
                    bus.call_sync(_PORTAL_DEST, session, _SESSION_IFACE, "Close", None, None,
                                  Gio.DBusCallFlags.NONE, _CALL_TIMEOUT_MS, None)
                except Exception:
                    pass

    def _open_bus(self, Gio):
        if self._bus_factory is not None:
            return self._bus_factory()
        address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
        return Gio.DBusConnection.new_for_address_sync(
            address,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)

    def _run(self, parent_window: str, restore_token: str,
             log: Optional[Callable[[str], None]],
             may_ask: Optional[Callable[[], bool]] = None,
             closes: Optional[int] = None) -> None:
        def say(msg: str) -> None:
            if log:
                try:
                    log(msg)
                except Exception:
                    pass

        gi = _gi()
        if gi is None:
            self._set(self.FAILED, "PyGObject unavailable")
            return
        Gio, GLib = gi
        context = GLib.MainContext.new()
        context.push_thread_default()
        bus = None
        subs: list = []
        try:
            bus = self._open_bus(Gio)
            register_host_app(bus, Gio, GLib, host_app_id())
            sender = (bus.get_unique_name() or "").lstrip(":").replace(".", "_")
            responses: dict = {}
            waiting = {"path": "", "loop": None, "closed": ""}

            def quit_loop() -> None:
                loop = waiting["loop"]
                if loop is not None:
                    loop.quit()

            def on_response(_c, _s, path, _i, _n, params):
                try:
                    code, results = params.unpack()
                except Exception:
                    code, results = 2, {}
                responses[path] = (int(code), results if isinstance(results, dict) else {})
                if path == waiting["path"]:
                    quit_loop()

            def on_closed(_c, _s, path, _i, _n, _p):
                if path and path == self._session:
                    waiting["closed"] = "the desktop ended the session"
                    quit_loop()

            def on_owner(_c, _s, _p, _i, _n, params):
                try:
                    _name, old, new = params.unpack()
                except Exception:
                    return
                if old:
                    waiting["closed"] = "the portal restarted" if new else "the portal exited"
                    quit_loop()

            subs.append(bus.signal_subscribe(_PORTAL_DEST, _REQUEST_IFACE, "Response", None,
                                             None, Gio.DBusSignalFlags.NONE, on_response))
            subs.append(bus.signal_subscribe(_PORTAL_DEST, _SESSION_IFACE, "Closed", None,
                                             None, Gio.DBusSignalFlags.NONE, on_closed))
            subs.append(bus.signal_subscribe("org.freedesktop.DBus", "org.freedesktop.DBus",
                                             "NameOwnerChanged", "/org/freedesktop/DBus",
                                             _PORTAL_DEST, Gio.DBusSignalFlags.NONE, on_owner))

            poll = GLib.timeout_source_new(500)

            def on_poll(*_a):
                if self._stop.is_set() or waiting["closed"] or waiting["path"] in responses:
                    quit_loop()
                return GLib.SOURCE_CONTINUE

            poll.set_callback(on_poll)
            poll.attach(context)

            def wait(path: str, timeout_s: Optional[int]):
                if path in responses:
                    return responses[path]
                waiting["path"] = path
                loop = GLib.MainLoop.new(context, False)
                waiting["loop"] = loop
                timer = None
                if timeout_s is not None:
                    timer = GLib.timeout_source_new_seconds(timeout_s)
                    timer.set_callback(lambda *_: (loop.quit(), GLib.SOURCE_REMOVE)[1])
                    timer.attach(context)
                try:
                    loop.run()
                finally:
                    if timer is not None:
                        timer.destroy()
                    waiting["loop"] = None
                    waiting["path"] = ""
                return responses.get(path)

            def request(method: str, signature: str, args: tuple, timeout_s: Optional[int]):
                token = f"wayfinder_{secrets.token_hex(12)}"
                predicted = f"{_PORTAL_PATH}/request/{sender}/{token}"
                options = dict(args[-1])
                options["handle_token"] = GLib.Variant("s", token)
                reply = bus.call_sync(_PORTAL_DEST, _PORTAL_PATH, _REMOTE_IFACE, method,
                                      GLib.Variant(signature, args[:-1] + (options,)),
                                      GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE,
                                      _SETUP_TIMEOUT_S * 1000, None)
                try:
                    path = reply.unpack()[0] or predicted
                except Exception:
                    path = predicted
                return wait(path, timeout_s)

            created = request("CreateSession", "(a{sv})", ({
                "session_handle_token": GLib.Variant("s", f"wayfinder_{secrets.token_hex(12)}"),
            },), _SETUP_TIMEOUT_S)
            if self._stop.is_set():
                return
            if created is None or created[0] != _RESPONSE_OK:
                self._set(self.FAILED, "the desktop did not create a session")
                return
            self._session = str(created[1].get("session_handle") or "")
            if not self._session:
                self._set(self.FAILED, "no session handle")
                return

            select_options = {
                "types": GLib.Variant("u", DEVICE_KEYBOARD),
                "persist_mode": GLib.Variant("u", PERSIST_UNTIL_REVOKED),
            }
            if restore_token:
                select_options["restore_token"] = GLib.Variant("s", restore_token)
            selected = request("SelectDevices", "(oa{sv})", (self._session, select_options),
                               _SETUP_TIMEOUT_S)
            if self._stop.is_set():
                return
            if selected is None or selected[0] != _RESPONSE_OK:
                self._set(self.FAILED, "the desktop refused a keyboard")
                return

            def closed_since_start() -> bool:
                return closes is not None and self._close_count != closes

            # Start can show the desktop's approval dialog: never mid-dictation,
            # and never after the user switched typing off.
            while may_ask is not None and not may_ask():
                if self._stop.wait(0.5) or closed_since_start():
                    return
            if self._stop.is_set() or closed_since_start():
                return
            self._set(self.WAITING)
            if not restore_token:
                say("⌨️ Your desktop is asking whether Aura may type in every app: "
                    "approve it once and leave 'restore on future sessions' on")
            # No timeout: the dialog waits for the user (maybe away at login).
            started = request("Start", "(osa{sv})", (self._session, parent_window or "", {}),
                              None)
            if self._stop.is_set():
                return
            if waiting["closed"]:
                self._set(self.CLOSED, waiting["closed"])
                return
            if started is None:
                self._set(self.FAILED, "no answer from the desktop")
                return
            code, results = started
            if code == _RESPONSE_CANCELLED:
                save_state({"declined": True, "restore_token": ""}, self._state_path)
                self._set(self.DECLINED, "you chose not to allow it")
                return
            if code != _RESPONSE_OK:
                self._set(self.FAILED, f"the desktop answered {code}")
                return
            devices = int(results.get("devices", 0) or 0)
            if not devices & DEVICE_KEYBOARD:
                self._set(self.FAILED, "the desktop granted no keyboard")
                return
            token = results.get("restore_token")
            save_state({"declined": False, "restore_token": str(token or "")}, self._state_path)
            def on_screen(locked: bool) -> None:
                if locked:
                    waiting["closed"] = "the desktop ended the session"
                    quit_loop()

            try:
                from wayfinder.utils import linux_idle, platform
                # GNOME ends the session at every screen lock. Ubuntu 22.04's does
                # not say so, and keys sent afterwards are lost without an error.
                if platform.is_gnome():
                    subs.append(linux_idle.watch_screen(bus, on_screen))
            except Exception:
                pass
            self._bus = bus
            self._set(self.READY)
            # Stay alive to notice the session ending (revoked, portal restart).
            while not self._stop.is_set() and not waiting["closed"]:
                wait("", None)
            self._bus = None
            if waiting["closed"]:
                self._set(self.CLOSED, waiting["closed"])
        except Exception as exc:
            self._set(self.FAILED, f"{type(exc).__name__}: {exc}")
        finally:
            self._bus = None
            if self._stop.is_set() and self._state in (self.STARTING, self.WAITING, self.READY):
                self._set(self.IDLE, "stopped")
            if bus is not None:
                for sub in subs:
                    try:
                        bus.signal_unsubscribe(sub)
                    except Exception:
                        pass
            try:
                context.pop_thread_default()
            except Exception:
                pass

    # -- keys -----------------------------------------------------------------
    def _notify(self, method: str, value: int, pressed: bool) -> None:
        # Every press asks, never a release: the D-Bus call for the press
        # before it (a Shift, a Ctrl) can span a reset (Sol mac r13).
        if pressed:
            _check_before_keys()
        bus, session = self._bus, self._session
        if bus is None or not session:
            raise PortalKeyboardError("the portal keyboard is not ready")
        gi = _gi()
        if gi is None:
            raise PortalKeyboardError("PyGObject unavailable")
        Gio, GLib = gi
        try:
            bus.call_sync(_PORTAL_DEST, _PORTAL_PATH, _REMOTE_IFACE, method,
                          GLib.Variant("(oa{sv}iu)", (session, {}, int(value), 1 if pressed else 0)),
                          None, Gio.DBusCallFlags.NONE, _CALL_TIMEOUT_MS, None)
        except Exception as exc:
            raise PortalKeyboardError(f"portal key failed: {exc}") from exc

    def _key(self, code: int, pressed: bool) -> None:
        self._notify("NotifyKeyboardKeycode", code, pressed)

    def _keysym(self, keysym: int, pressed: bool) -> None:
        self._notify("NotifyKeyboardKeysym", keysym, pressed)

    @staticmethod
    def _tap(send, value: int) -> None:
        send(value, True)
        # Always release, retrying once: a key left down auto-repeats in the
        # target app until the next press.
        try:
            send(value, False)
        except PortalKeyboardError:
            send(value, False)

    def type_text(self, text: str, key_delay_ms: float = 0.0,
                  layout: Optional[X11Layout] = None) -> None:
        """Type ``text`` as key presses; Enter for newlines.

        With a ``layout``: key codes, Shift pressed around Shift-level runs.
        Without one: keysyms (the compositor picks the key).
        """
        delay = max(0.0, key_delay_ms) / 1000.0
        with self._type_lock:
            if layout is None or not layout.available:
                for typed, ch in enumerate(text):
                    try:
                        self._tap(self._keysym, keysym_for_char(ch))
                    except PortalKeyboardError as e:
                        e.typed = typed
                        raise
                    if delay:
                        time.sleep(delay)
                return
            shift_code = (layout.key_for(0xFFE1) or (KEY_LEFTSHIFT, False))[0]
            shift_down = False
            try:
                for typed, ch in enumerate(text):
                    try:
                        key = layout.key_for(keysym_for_char(ch))
                        if key is None:
                            raise PortalKeyboardError(f"no key for {ch!r} in this layout")
                        code, shifted = key
                        if shifted != shift_down:
                            self._key(shift_code, shifted)
                            shift_down = shifted
                            time.sleep(SHIFT_SETTLE_S)
                        self._tap(self._key, code)
                    except PortalKeyboardError as e:
                        e.typed = typed  # characters that already landed
                        raise
                    if delay:
                        time.sleep(delay)
            finally:
                if shift_down:
                    try:
                        self._key(shift_code, False)
                        time.sleep(SHIFT_SETTLE_S)  # before Auto-Enter or the user's next key
                    except PortalKeyboardError:
                        pass

    def clear_modifiers(self, settle_s: Optional[float] = None) -> None:
        """Take off modifiers KDE still counts as held although no key is down.

        Meta goes inside Alt, and both inside Ctrl: tapped alone they open a
        menu or the launcher. Ctrl around Alt is not enough: Electron apps
        (Slack) open their menu bar whenever no other key comes between Alt's
        press and release, and the text then picked "Sign Out" from the menu.
        No Shift, which with Ctrl or Alt can switch the layout. *settle_s* is the
        time each step gets.
        """
        if settle_s is None:
            settle_s = MODIFIER_SETTLE_S

        def hold(code, *inside):
            self._key(code, True)
            try:
                time.sleep(settle_s)
                if inside:
                    hold(*inside)
            finally:   # each key comes up again, also when an inner one failed
                self._key(code, False)
            time.sleep(settle_s)

        with self._type_lock:
            hold(KEY_LEFTCTRL, KEY_LEFTALT, KEY_LEFTMETA)

    def press_keys(self, combo: str, hold_s: float = 0.0,
                   layout: Optional[X11Layout] = None) -> None:
        """Press "Return", "ctrl+v"...: modifiers first, released last."""
        keysyms = [keysym_for_name(part) for part in combo.split("+") if part.strip()]
        if not keysyms:
            return
        send, values = self._keysym, keysyms
        if layout is not None and layout.available:
            keys = [layout.key_for(ks) for ks in keysyms]
            if all(key is not None for key in keys):
                send, values = self._key, [key[0] for key in keys]
        with self._type_lock:
            pressed: list = []
            try:
                for value in values:
                    send(value, True)
                    pressed.append(value)
                if hold_s > 0:
                    time.sleep(hold_s)
            finally:
                for value in reversed(pressed):
                    try:
                        send(value, False)
                    except PortalKeyboardError:
                        pass


_KEYBOARD: Optional[PortalKeyboard] = None
_KEYBOARD_LOCK = threading.Lock()


def keyboard() -> PortalKeyboard:
    """The app's single portal keyboard."""
    global _KEYBOARD
    with _KEYBOARD_LOCK:
        if _KEYBOARD is None:
            _KEYBOARD = PortalKeyboard()
        return _KEYBOARD


def ready() -> bool:
    """True when dictation should type through the portal."""
    return _KEYBOARD is not None and _KEYBOARD.ready()
