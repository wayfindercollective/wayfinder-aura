"""Hold off the idle screen lock while a dictation is live (Linux desktops).

Nobody touches the keyboard during a long dictation. Fedora KDE and Bazzite
lock after five minutes of that, and the text then went into the password field
of the lock screen. The desktop portal's Inhibit works for the AppImage and the
Flatpak alike. Both calls are sent without waiting for an answer; the desktop
drops the hold by itself when Aura exits.
"""

import secrets

_DEST = "org.freedesktop.portal.Desktop"
_PATH = "/org/freedesktop/portal/desktop"
_IDLE = 8   # flag of Inhibit: the session does not go idle

_held = None   # (bus, request path)


def _call(bus, path: str, iface: str, method: str, args) -> None:
    from gi.repository import Gio
    bus.call(_DEST, path, iface, method, args, None, Gio.DBusCallFlags.NONE, 5000, None, None)


def begin(reason: str) -> None:
    global _held
    if _held is not None:
        return
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    token = f"wayfinder_{secrets.token_hex(12)}"
    sender = bus.get_unique_name().lstrip(":").replace(".", "_")
    _call(bus, _PATH, "org.freedesktop.portal.Inhibit", "Inhibit", GLib.Variant(
        "(sua{sv})", ("", _IDLE, {"handle_token": GLib.Variant("s", token),
                                  "reason": GLib.Variant("s", reason)})))
    _held = (bus, f"{_PATH}/request/{sender}/{token}")


def end() -> None:
    global _held
    if _held is None:
        return
    (bus, path), _held = _held, None
    _call(bus, path, "org.freedesktop.portal.Request", "Close", None)
