"""The upgrade panel only claims a launch offer while there is one."""
from types import SimpleNamespace

import pytest

import wayfinder_main as wm


@pytest.mark.parametrize("price,shown", [
    ("$29.99", ["$60", "launch price"]),
    ("$60", []),
])
def test_launch_offer_goes_when_the_prices_are_equal(monkeypatch, price, shown):
    labels = []

    def label(_parent, *, text, **_kwargs):
        labels.append(text)
        return SimpleNamespace(pack=lambda **_k: None)

    monkeypatch.setattr(wm.ctk, "CTkLabel", label)
    app = SimpleNamespace(
        config={"premium_price": price, "premium_price_regular": "$60"},
        font_body=("Test",), font_sizes={"body": 13, "small": 11},
    )
    wm.WayfinderApp._build_launch_offer(app, None)
    assert labels == shown
