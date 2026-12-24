"""The welcome tour ends honestly: no speech model or no typing tool is said."""

from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

import wayfinder_main as wm
from wayfinder.ui import welcome


class _Banner:
    shown = False

    def winfo_manager(self):
        return "pack" if self.shown else ""

    def pack(self, **_kwargs):
        self.shown = True

    def pack_forget(self):
        self.shown = False


def _app(model=False, **config):
    app = SimpleNamespace(
        config=config, setup_cue_banner=_Banner(), _welcome_active=True,
        _has_usable_whisper_model=lambda: model, show_welcome_pane=Mock(),
        _workspace=object(), log=Mock(), _welcome_pane=None,
    )

    def show_welcome_pane():
        app._welcome_pane = SimpleNamespace(
            flow=welcome.WelcomeFlow(include_model=True), _render_step=Mock())

    app.show_welcome_pane.side_effect = show_welcome_pane
    for name in ("_maybe_show_setup_cue", "_hide_setup_cue", "show_first_run_model_setup",
                 "_open_setup_from_cue"):
        setattr(app, name, getattr(wm.WayfinderApp, name).__get__(app))
    return app


def _skip_tour(app, monkeypatch):
    monkeypatch.setattr(welcome, "save_config", lambda _config: None)
    pane = welcome.WelcomePane.__new__(welcome.WelcomePane)
    pane.app, pane._only_permissions, pane._model_downloader = app, False, None
    pane.underlay = Mock()
    for name in ("_apply_login_item_choice", "_cancel_mic_test", "_cancel_help",
                 "_cancel_permission_poll"):
        setattr(pane, name, Mock())
    pane.flow = welcome.WelcomeFlow(on_complete=pane._complete_flow, include_model=True)
    pane._on_skip()


def test_skipping_the_tour_without_a_model_leaves_a_way_back(monkeypatch):
    app = _app()
    app._maybe_show_setup_cue()
    assert not app.setup_cue_banner.shown  # the tour itself offers the download

    _skip_tour(app, monkeypatch)

    assert app.setup_cue_banner.shown
    app._open_setup_from_cue()
    app.show_welcome_pane.assert_called_once_with()
    assert app._welcome_pane.flow.current == "model"


def test_skipping_the_tour_with_a_model_shows_nothing(monkeypatch):
    app = _app(model=True)
    _skip_tour(app, monkeypatch)
    assert not app.setup_cue_banner.shown


@pytest.mark.parametrize("wayland, tool, named", [
    (False, "none", True), (False, "xdotool", False), (True, "none", False),
])
def test_last_step_names_xdotool_only_when_x11_has_no_typing_tool(monkeypatch, wayland, tool, named):
    from wayfinder.utils import platform

    monkeypatch.setattr(welcome.sys, "platform", "linux")
    monkeypatch.setattr(platform, "is_wayland", lambda: wayland)
    monkeypatch.setattr(platform, "get_text_injector", lambda: tool)
    pane = welcome.WelcomePane.__new__(welcome.WelcomePane)
    pane.app = SimpleNamespace(config={})
    pane._ctk = SimpleNamespace(BooleanVar=MagicMock(), CTkSwitch=MagicMock())
    pane._body_label = MagicMock()
    pane._status_label = MagicMock()
    pane._continue_button = MagicMock()

    pane._render_preferences(None)

    said = " ".join(str(call.args[1]) for call in pane._status_label.call_args_list)
    assert ("Install xdotool" in said) is named
