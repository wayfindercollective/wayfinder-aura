"""A window that ignores Ctrl+V, such as a terminal on Wayland.

Aura cannot see which window is in front there, so it watches whether the window
fetches the text it was offered (docs/EVAL-2026-12-28-prompts.md, "Terminals").
"""
from types import SimpleNamespace

import pytest

from wayfinder.core import injector

EMAIL, FLAT = "Hi Sarah,\n\nThanks.", "Hi Sarah, Thanks."


@pytest.fixture
def desk(monkeypatch):
    """The portal keyboard, a clipboard Aura owns, and one window in front."""
    d = SimpleNamespace(front="", takes_paste=False, manager=False, taken_over=False,
                        clipboard="theirs", keys=[], now=0.0, watch=None, writes=[])

    def write(text, watch=None):
        d.clipboard, d.watch = text, watch
        d.writes.append(text)
        if watch is not None and d.manager:
            watch.asked += 2           # it reads every new clipboard, before any key
        return True

    def press(combo, _hold=0.0):
        d.keys.append(combo)
        if combo == "ctrl+v" and d.watch is not None:
            d.watch.asked += bool(d.takes_paste)
            d.watch.lost = d.taken_over

    def sleep(seconds):
        d.now += seconds

    monkeypatch.setattr(injector.sys, "platform", "linux")
    monkeypatch.setattr(injector.time, "sleep", sleep)
    monkeypatch.setattr(injector.time, "monotonic", lambda: d.now)
    monkeypatch.setattr(injector, "_front_app", lambda: d.front)
    monkeypatch.setattr(injector, "_something_else_is_copied", lambda: False)
    monkeypatch.setattr("wayfinder.utils.platform.get_text_injector", lambda: "portal")
    monkeypatch.setattr(injector, "_app_clipboard_reaches", lambda _tool: True)
    monkeypatch.setattr(injector, "_require_modifier_release", lambda *_a: None)
    monkeypatch.setattr(injector, "_send_ctrl_v_linux", lambda _tool: press("ctrl+v"))
    monkeypatch.setattr(injector, "_portal_press", press)
    monkeypatch.setattr(injector, "_PORTAL_CLIPBOARD_WRITE", write)
    monkeypatch.setattr(injector, "_PORTAL_CLIPBOARD_READ", lambda: d.clipboard)
    monkeypatch.setattr(injector, "_PORTAL_CLIPBOARD_RESTORE", None)
    monkeypatch.setattr(injector, "_inject_text_type_linux",
                        lambda text, *_a, **_k: d.keys.append(text))
    d.send = lambda: injector.inject_text_with_line_breaks(EMAIL, FLAT)
    return d


@pytest.mark.parametrize("manager", [False, True])
def test_a_terminal_that_ignores_the_email_leaves_it_on_one_line_to_paste(desk, manager):
    """With line breaks the user's own paste would run the first line."""
    desk.manager = manager
    with pytest.raises(injector.InjectionError, match="takes no paste.*Ctrl\\+Shift\\+V") as e:
        desk.send()
    assert desk.clipboard == FLAT and "\n" not in desk.clipboard
    assert e.value.uncertain_delivery and FLAT not in desk.keys   # never typed as well
    # No key of Aura's own: the window may be a game or a dialog. A shell takes
    # the next key literally, so the message asks for the user's Space first.
    assert desk.keys == ["ctrl+v"]
    assert "press Space before anything else, then Ctrl+Shift+V" in str(e.value)


@pytest.mark.parametrize("manager", [False, True])
def test_a_window_that_takes_the_email_gets_no_extra_key(desk, manager):
    desk.takes_paste, desk.manager = True, manager
    assert desk.send() == ""
    assert desk.keys == ["ctrl+v"] and desk.clipboard == "theirs"
    assert desk.now < injector._PASTE_TAKEN_WAIT_S / 2


def test_a_clipboard_somebody_took_over_cannot_tell(desk):
    """Then the old note stays: no key, no error, no overwritten clipboard."""
    desk.taken_over = True
    assert "If nothing appeared" in desk.send()
    assert desk.keys == ["ctrl+v"]


def test_a_window_that_can_be_named_is_not_watched(desk):
    desk.front = "Navigator"
    assert desk.send() == ""
    assert desk.watch is None and desk.keys == ["ctrl+v"]


def test_a_dictation_retired_while_aura_waits_gives_the_clipboard_back(desk, monkeypatch):
    """An email with line breaks must not wait there for the next paste."""
    def press(_combo, _hold=0.0):                # what the real keyboard does
        injector._refuse_if_cancelled()
    monkeypatch.setattr(injector, "_portal_press", press)
    with pytest.raises(injector.InjectionCancelled):
        injector.inject_text_with_line_breaks(EMAIL, FLAT, cancelled=lambda: desk.now > 1)
    assert desk.clipboard == "theirs" and desk.keys == ["ctrl+v"]


def test_a_clipboard_that_fails_at_the_end_points_to_the_copy_button(desk, monkeypatch):
    write = injector._PORTAL_CLIPBOARD_WRITE
    monkeypatch.setattr(injector, "_PORTAL_CLIPBOARD_WRITE",
                        lambda text, watch=None: write(text, watch) and watch is not None)
    with pytest.raises(injector.InjectionError, match="Press Copy on the Dictate tab"):
        desk.send()


def test_words_the_keyboard_lacks_are_watched_too(desk):
    """An accent the layout has no key for is pasted, in every style."""
    with pytest.raises(injector.InjectionError, match="takes no paste"):
        injector._portal_paste("café")
    assert desk.clipboard == "café"


def test_the_banner_says_it_word_for_word():
    import wayfinder_main

    message = "This window takes no paste (most terminals do not). Your text is on the clipboard"
    assert wayfinder_main.WayfinderApp._error_guidance(
        SimpleNamespace(config={}), "Injection: " + message) == message


class _Window:
    """The Tk calls the app makes, with a fetch and a take-over by others."""

    def __init__(self):
        self.text = self.serve = None

    def _write_tk_clipboard(self, text):
        self.clipboard_clear()
        self.clipboard_append(text)

    def clipboard_clear(self):
        self.text = ""

    def clipboard_append(self, text):
        self.text += text

    def clipboard_get(self):
        return self.text

    def after(self, _ms, fn):
        fn()

    def update_idletasks(self):
        pass

    def selection_handle(self, serve, selection):
        assert selection == "CLIPBOARD"
        self.serve = serve

    def selection_own(self, selection, command):
        assert selection == "CLIPBOARD"
        self.lose = command


def test_the_app_counts_each_fetch_and_serves_the_whole_text(monkeypatch):
    import wayfinder_main
    from wayfinder.core import wayland_clipboard
    monkeypatch.setattr(wayland_clipboard, "desktop_read", lambda *a, **k: None)
    monkeypatch.setattr(wayland_clipboard, "own_window_sees_it", lambda: True)

    app, watch = _Window(), injector.PasteWatch()
    app._serve_watched_clipboard = lambda o, n: (
        wayfinder_main.WayfinderApp._serve_watched_clipboard(app, o, n))
    text = "Grüße, 日本. " * 900
    assert wayfinder_main.WayfinderApp._set_clipboard_from_worker(app, text, watch=watch)
    assert watch.asked == 0 and not watch.lost
    got = ""
    while piece := app.serve(str(len(got)), "4000"):     # Tk asks in pieces, with strings
        got += piece
    assert got == text and watch.asked == 1              # one fetch, however many pieces
    # Its own text is put away without reading it back.
    restore = wayfinder_main.WayfinderApp._restore_clipboard_from_worker
    assert restore(app, text, "theirs") and app.text == "theirs"
    app.lose()
    assert watch.lost
    app.text = "copied meanwhile"
    assert not restore(app, text, "theirs") and app.text == "copied meanwhile"


@pytest.mark.parametrize("text, watched", [
    ("On my way 😀", True), ("Grüße " * 900, True), ("Good news. " * 400 + "😀", False)],
    ids=["short with emoji", "long without", "long with emoji"])
def test_tk_serves_a_long_text_with_an_emoji_itself(text, watched):
    """Tk 8.6 asks for it from the middle of an emoji; answered by position,
    592 of 16,799 characters went missing. Unwatched, the old note stays."""
    import wayfinder_main

    app, watch = _Window(), injector.PasteWatch()
    app._serve_watched_clipboard = None
    assert wayfinder_main.WayfinderApp._set_clipboard_from_worker(app, text, watch=watch)
    assert watch.lost is not watched
    assert app.text == (None if watched else text)
