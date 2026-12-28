"""A desktop notification (Linux), for what Aura's own window cannot show."""
from __future__ import annotations

import sys

from ..utils.platform import WAYFINDER_FLATPAK_ID


def notify(summary: str, body: str, expire_ms: int = 12000) -> bool:
    """Ask the desktop to show a notification. False when it could not be asked.

    Waits for the notification service, so call it off the Tk thread.
    """
    if not sys.platform.startswith("linux"):
        return False
    from .portal_keyboard import _gi

    loaded = _gi()
    if loaded is None:
        return False
    Gio, GLib = loaded
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(
            "org.freedesktop.Notifications", "/org/freedesktop/Notifications",
            "org.freedesktop.Notifications", "Notify",
            GLib.Variant("(susssasa{sv}i)", (
                "Wayfinder Aura", 0, WAYFINDER_FLATPAK_ID, summary, body, [],
                {"desktop-entry": GLib.Variant("s", WAYFINDER_FLATPAK_ID)}, expire_ms)),
            None, Gio.DBusCallFlags.NONE, 3000, None)
        return True
    except Exception:
        return False
