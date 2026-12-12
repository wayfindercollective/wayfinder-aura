from urllib.parse import parse_qs, urlsplit

from wayfinder.utils import checkout_link
from wayfinder.utils.checkout_link import tagged_checkout_url

BASE = "https://wayfindercollective.io/checkout/aura-ultra"


def test_tags_the_wayfinder_checkout_link():
    parts = urlsplit(tagged_checkout_url(BASE, content="steamdeck-appimage"))
    assert parts.netloc == "wayfindercollective.io"
    assert parts.path == "/checkout/aura-ultra"
    assert parse_qs(parts.query) == {
        "utm_source": ["aura-app"],
        "utm_medium": ["in-app"],
        "utm_campaign": ["get-ultra"],
        "utm_content": ["steamdeck-appimage"],
    }


def test_keeps_existing_query_and_existing_tags():
    assert tagged_checkout_url(BASE + "?utm_source=reddit") == BASE + "?utm_source=reddit"
    kept = parse_qs(urlsplit(tagged_checkout_url(BASE + "?ref=x", content="linux")).query)
    assert kept["ref"] == ["x"] and kept["utm_source"] == ["aura-app"]


def test_leaves_other_hosts_alone():
    assert tagged_checkout_url("https://example.com/buy", content="linux") == "https://example.com/buy"


def test_install_label(monkeypatch):
    p = checkout_link._platform
    monkeypatch.setattr(p, "is_windows", lambda: False)
    monkeypatch.setattr(p, "is_macos", lambda: False)
    monkeypatch.setattr(p, "is_flatpak", lambda: True)
    monkeypatch.setattr(checkout_link, "_is_steam_deck", lambda: True)
    assert checkout_link.install_label() == "steamdeck-flatpak"
    monkeypatch.setattr(p, "is_flatpak", lambda: False)
    monkeypatch.setattr(p, "is_appimage", lambda: False)
    monkeypatch.setattr(checkout_link, "_is_steam_deck", lambda: False)
    assert checkout_link.install_label() == "linux"
    monkeypatch.setattr(p, "is_windows", lambda: True)
    assert checkout_link.install_label() == "windows"
