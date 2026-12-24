"""Native macOS paste primitives for the clipboard injector.

* ``accessibility_trusted`` — without Accessibility, macOS silently drops
  synthetic key events, so a paste must be refused (and the text left on the
  clipboard) instead of being reported as typed.
* ``post_command_v`` — Cmd+V posted straight through Quartz. The V keycode
  comes from the active keyboard layout (on Dvorak, QWERTY's V position is K,
  so a fixed keycode sent Cmd+K: Terminal clears scrollback, Slack searches).
  The layout is read on the MAIN thread only (``refresh_layout_cache``): on
  macOS 27 the Text Input Sources API asserts it is on the main queue, and a
  call from the paste thread hung that thread forever - Aura sat on
  "Typing..." and nothing was pasted.
  No PyAutoGUI: its ~140ms of built-in pauses and its corner fail-safe (which
  aborts the paste whenever the pointer rests in a screen corner) are gone.
* ``DeferredRestore`` — the previous clipboard comes back ~0.8s after the paste
  on a background timer, so slow Electron/remote apps read the dictation, and
  the app returns to idle immediately. A new paste flushes a pending restore
  first so its snapshot never captures Aura's own text.

macOS-only; imported lazily by ``injector`` on darwin.
"""

from __future__ import annotations

import ctypes
import threading

_KVK_ANSI_V = 0x09
_KVK_COMMAND = 0x37
_KVK_RETURN = 0x24
_CARBON = "/System/Library/Frameworks/Carbon.framework/Carbon"
_CORE_FOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_UC_KEY_ACTION_DISPLAY = 3
_UC_KEY_TRANSLATE_NO_DEAD_KEYS = 1

RESTORE_DELAY_S = 0.8

# Layout-aware V keycode, read on the main thread (see refresh_layout_cache).
_v_keycode: int | None = None

# Seconds each posted key stays down. 0 for normal pastes; Gamer mode holds
# keys briefly because some game engines miss an instant down+up.
_key_hold_s = 0.0


class hold_keys:
    """``with hold_keys(0.035):`` - hold each posted key for that long."""

    def __init__(self, seconds: float):
        self.seconds = seconds

    def __enter__(self):
        global _key_hold_s
        self._prev, _key_hold_s = _key_hold_s, self.seconds

    def __exit__(self, *exc):
        global _key_hold_s
        _key_hold_s = self._prev


# Asked right before each key press, never before a release: the injector
# registers its check, which raises InjectionCancelled for a retired
# dictation, so a press that waited on the one before it sends nothing
# (Sol mac r13). Whatever was pressed is released however that ends. Kept
# across importlib.reload, which tests use to undo the autouse stubs.
_before_keys: list = globals().get("_before_keys", [])


def check_before_keys(check) -> None:
    if check not in _before_keys:
        _before_keys.append(check)


def _check_before_keys() -> None:
    for check in _before_keys:
        check()


def _hold() -> None:
    if _key_hold_s > 0:
        import time
        time.sleep(_key_hold_s)


def _on_main_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


def refresh_layout_cache() -> None:
    """Re-read the keyboard layout's V key. Main thread only (no-op elsewhere).

    Called at startup and whenever a recording starts, so a layout switch
    between dictations is picked up before the next paste.
    """
    global _v_keycode
    if not _on_main_thread():
        return
    code = keycode_for_character("v")
    if code is not None:
        _v_keycode = code


def paste_keycode() -> int:
    """V keycode for the paste: cached layout value, else the ANSI position."""
    return _v_keycode if _v_keycode is not None else _KVK_ANSI_V


def accessibility_trusted() -> bool | None:
    """True/False from AXIsProcessTrusted, or None if it cannot be queried."""
    try:
        from ApplicationServices import AXIsProcessTrusted

        return bool(AXIsProcessTrusted())
    except Exception:
        return None


def keycode_for_character(character: str) -> int | None:
    """Virtual keycode that types ``character`` (no modifiers) in the active layout.

    None off the main thread: Text Input Sources must not be called there.
    """
    if not _on_main_thread():
        return None
    try:
        carbon = ctypes.cdll.LoadLibrary(_CARBON)
        cf = ctypes.cdll.LoadLibrary(_CORE_FOUNDATION)
        carbon.TISCopyCurrentKeyboardLayoutInputSource.restype = ctypes.c_void_p
        carbon.TISGetInputSourceProperty.restype = ctypes.c_void_p
        carbon.TISGetInputSourceProperty.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        carbon.LMGetKbdType.restype = ctypes.c_uint8
        cf.CFDataGetBytePtr.restype = ctypes.c_void_p
        cf.CFDataGetBytePtr.argtypes = [ctypes.c_void_p]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        translate = carbon.UCKeyTranslate
        translate.restype = ctypes.c_int32
        translate.argtypes = [
            ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p,
        ]
        layout_key = ctypes.c_void_p.in_dll(carbon, "kTISPropertyUnicodeKeyLayoutData")

        source = carbon.TISCopyCurrentKeyboardLayoutInputSource()
        if not source:
            return None
        try:
            data = carbon.TISGetInputSourceProperty(source, layout_key)
            if not data:
                return None  # e.g. some input methods expose no uchr layout
            layout = cf.CFDataGetBytePtr(data)
            kbd_type = carbon.LMGetKbdType()
            for code in range(128):
                dead = ctypes.c_uint32(0)
                length = ctypes.c_ulong(0)
                chars = (ctypes.c_uint16 * 4)()
                status = translate(
                    layout, code, _UC_KEY_ACTION_DISPLAY, 0, kbd_type,
                    _UC_KEY_TRANSLATE_NO_DEAD_KEYS, ctypes.byref(dead), 4,
                    ctypes.byref(length), ctypes.cast(chars, ctypes.c_void_p),
                )
                if status == 0 and length.value == 1 and chr(chars[0]) == character:
                    return code
            return None
        finally:
            cf.CFRelease(source)
    except Exception:
        return None


def post_command_v() -> None:
    """Post Cmd+V (layout-aware V) to the frontmost app via Quartz.

    Sends the full physical sequence — Command down, V down, V up, Command up
    (flags cleared) — like a real keyboard. Posting only flagged V events
    leaves the HID system believing Command is still held, which turns the
    user's next clicks and keys into Cmd-clicks/shortcuts.
    """
    from Quartz import (
        CGEventCreateKeyboardEvent,
        CGEventPost,
        CGEventSetFlags,
        kCGEventFlagMaskCommand,
        kCGHIDEventTap,
    )

    code = paste_keycode()

    def post(keycode, pressed, flags):
        event = CGEventCreateKeyboardEvent(None, keycode, pressed)
        if event is None:
            raise RuntimeError("could not create the Cmd+V key event")
        CGEventSetFlags(event, flags)
        CGEventPost(kCGHIDEventTap, event)

    # Each press asks first, and what was pressed is released whatever stops
    # the rest (a failed event, a retirement): Command left down turns the
    # user's next clicks into Cmd-clicks (Sol mac r13).
    _check_before_keys()
    try:
        post(_KVK_COMMAND, True, kCGEventFlagMaskCommand)
        _check_before_keys()
        try:
            post(code, True, kCGEventFlagMaskCommand)
            _hold()
        finally:
            _release(post, code, kCGEventFlagMaskCommand)
    finally:
        _release(post, _KVK_COMMAND, 0)


def _release(post, keycode, flags) -> None:
    """Best effort: a release that fails must not hide why the sequence
    stopped, nor make the caller paste again by another route."""
    try:
        post(keycode, False, flags)
    except Exception:
        pass


def post_return() -> None:
    """Post a plain Return (no modifiers) to the frontmost app via Quartz."""
    from Quartz import CGEventCreateKeyboardEvent, CGEventPost, CGEventSetFlags, kCGHIDEventTap

    def post(keycode, pressed, flags):
        event = CGEventCreateKeyboardEvent(None, keycode, pressed)
        if event is None:
            raise RuntimeError("could not create the Return key event")
        CGEventSetFlags(event, flags)
        CGEventPost(kCGHIDEventTap, event)

    _check_before_keys()
    try:
        post(_KVK_RETURN, True, 0)
        _hold()
    finally:
        _release(post, _KVK_RETURN, 0)


def frontmost_window_id() -> str | None:
    """"<pid>:<window number>" for the frontmost app's front window, or None.

    Window numbers and owner pids need no Screen Recording permission (only
    titles do). Falls back to "<pid>:" when the app has no on-screen window.
    """
    try:
        from AppKit import NSWorkspace
        from Quartz import (
            CGWindowListCopyWindowInfo,
            kCGNullWindowID,
            kCGWindowListExcludeDesktopElements,
            kCGWindowListOptionOnScreenOnly,
        )

        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None
        pid = int(app.processIdentifier())
        windows = CGWindowListCopyWindowInfo(
            kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements,
            kCGNullWindowID,
        ) or []
        for info in windows:  # front-to-back
            if int(info.get("kCGWindowOwnerPID", -1)) == pid and int(info.get("kCGWindowLayer", 1)) == 0:
                return f"{pid}:{int(info.get('kCGWindowNumber', 0))}"
        return f"{pid}:"
    except Exception:
        return None


def aura_menu_open() -> bool:
    """Whether the menu of Aura's icon is open. An open menu swallows ⌘V while
    another app still counts as the one in front. Only Aura's own is looked for:
    many utilities keep a window on the menu level all day.
    """
    try:
        from Quartz import (
            CGWindowListCopyWindowInfo,
            kCGNullWindowID,
            kCGWindowListOptionOnScreenOnly,
        )

        return any(
            int(info.get("kCGWindowLayer", 0)) == 101   # the menu level
            and str(info.get("kCGWindowOwnerName")) == "Wayfinder Aura"
            for info in CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly,
                                                   kCGNullWindowID) or []
        )
    except Exception:
        return False


class DeferredRestore:
    """One pending clipboard restore, run on a timer or flushed early."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._job = None

    def schedule(self, restore, delay: float = RESTORE_DELAY_S) -> None:
        """Run ``restore()`` after ``delay`` (flushing any earlier pending one)."""
        self.flush()
        with self._lock:
            self._job = restore
            self._timer = threading.Timer(delay, self._fire)
            self._timer.daemon = True
            self._timer.start()

    def flush(self) -> None:
        """Run the pending restore now (before a new paste snapshots the clipboard)."""
        with self._lock:
            timer, job = self._timer, self._job
            self._timer = self._job = None
        if timer is not None:
            timer.cancel()
        if job is not None:
            try:
                job()
            except Exception:
                pass

    def _fire(self) -> None:
        with self._lock:
            job = self._job
            self._timer = self._job = None
        if job is not None:
            try:
                job()
            except Exception:
                pass


pending_restore = DeferredRestore()
