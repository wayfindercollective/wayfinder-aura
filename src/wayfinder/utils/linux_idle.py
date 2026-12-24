"""The desktop's screen lock (Linux): hold it off while a dictation is live, and
notice when a locked screen is unlocked again.

Nobody touches the keyboard during a long dictation. Fedora KDE, Bazzite and
Ubuntu lock after five minutes of that, and the text then went into the password
field of the lock screen, or nowhere.
"""

import secrets

_PORTAL = ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
           "org.freedesktop.portal.Inhibit")
_SCREENSAVER = ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver",
                "org.freedesktop.ScreenSaver")
_IDLE = 8   # flag of the portal's Inhibit: the session does not go idle

_held = None   # the connection that carries the hold


def _connect(Gio):
    """A bus connection of our own: closing it drops everything asked for on it."""
    return Gio.DBusConnection.new_for_address_sync(
        Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None),
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
        | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)


def _send(bus, Gio, target, method: str, args) -> None:
    bus.call(*target, method, args, None, Gio.DBusCallFlags.NONE, 5000, None, None)


def begin(reason: str) -> None:
    """Hold off the idle lock. Asks both ways, without waiting for an answer: a
    Flatpak may only use the portal, and GNOME's portal ignores an AppImage."""
    global _held
    if _held is not None:
        return
    from gi.repository import Gio, GLib
    _held = bus = _connect(Gio)
    _send(bus, Gio, _PORTAL, "Inhibit", GLib.Variant(
        "(sua{sv})", ("", _IDLE, {"reason": GLib.Variant("s", reason)})))
    _send(bus, Gio, _SCREENSAVER, "Inhibit", GLib.Variant("(ss)", ("Wayfinder Aura", reason)))


def end() -> None:
    global _held
    if _held is not None:
        bus, _held = _held, None
        bus.close_sync(None)


def watch_screen(bus, on_state) -> int:
    """Call ``on_state(locked)`` now and at every lock and unlock, on the thread
    context this is called from. Returns the bus subscription."""
    from gi.repository import Gio, GLib
    sub = bus.signal_subscribe(
        _PORTAL[0], _PORTAL[2], "StateChanged", None, None, Gio.DBusSignalFlags.NONE,
        lambda _c, _s, _p, _i, _n, params: on_state(
            bool(params.unpack()[1].get("screensaver-active"))))
    _send(bus, Gio, _PORTAL, "CreateMonitor", GLib.Variant("(sa{sv})", ("", {
        "session_handle_token": GLib.Variant("s", f"wayfinder_{secrets.token_hex(12)}")})))
    return sub


def locked_then_unlocked(grace_s: float = 3.0) -> bool:
    """Wait on this thread until a locked screen is unlocked. False when it does
    not turn out to be locked within ``grace_s``."""
    from gi.repository import Gio, GLib
    context = GLib.MainContext.new()
    context.push_thread_default()
    bus = _connect(Gio)
    try:
        loop = GLib.MainLoop.new(context, False)
        seen = {"locked": False, "unlocked": False}

        def on_state(locked: bool) -> None:
            if locked:
                seen["locked"] = True
            elif seen["locked"]:
                seen["unlocked"] = True
                loop.quit()

        def on_grace(*_a):
            if not seen["locked"]:
                loop.quit()
            return GLib.SOURCE_REMOVE

        grace = GLib.timeout_source_new(int(grace_s * 1000))
        grace.set_callback(on_grace)
        grace.attach(context)
        watch_screen(bus, on_state)
        loop.run()
        return seen["unlocked"]
    finally:
        bus.close_sync(None)
        context.pop_thread_default()
