"""Tag the in-app Get Ultra checkout link so sales from the app are attributable.

Without tags, a purchase started from the app lands in Wayfinder's reports as
Direct/Unattributed. The checkout page already reads utm_* parameters.
"""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from wayfinder.utils import platform as _platform

_CHECKOUT_HOST = "wayfindercollective.io"


def _is_steam_deck() -> bool:
    try:
        with open("/sys/class/dmi/id/product_name") as f:
            return f.read().strip() in ("Jupiter", "Galileo")
    except Exception:
        return False


def install_label() -> str:
    """Short platform + install type, e.g. steamdeck-appimage, linux-flatpak, windows, macos."""
    if _platform.is_windows():
        return "windows"
    if _platform.is_macos():
        return "macos"
    base = "steamdeck" if _is_steam_deck() else "linux"
    if _platform.is_flatpak():
        return f"{base}-flatpak"
    if _platform.is_appimage():
        return f"{base}-appimage"
    return base


def tagged_checkout_url(url: str, content: str | None = None) -> str:
    """Add aura-app UTM tags to a wayfindercollective.io checkout URL.

    Other hosts, and URLs that already carry utm_source, are returned unchanged.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    query = parse_qsl(parts.query, keep_blank_values=True)
    if parts.netloc != _CHECKOUT_HOST or any(key == "utm_source" for key, _ in query):
        return url
    if content is None:
        try:
            content = install_label()
        except Exception:
            content = "unknown"
    query += [
        ("utm_source", "aura-app"),
        ("utm_medium", "in-app"),
        ("utm_campaign", "get-ultra"),
        ("utm_content", content),
    ]
    return urlunsplit(parts._replace(query=urlencode(query)))
