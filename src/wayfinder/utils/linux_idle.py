"""The desktop's screen lock (Linux): hold it off while a dictation is live.

Nobody touches the keyboard during a long dictation. Fedora KDE, Bazzite and
Ubuntu lock after five minutes of that, and the text then went into the password
field of the lock screen, or nowhere.
"""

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
