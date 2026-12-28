"""The Strong switch and the Personal style are gone: saved settings move to
Normal, scripts that ask for Personal get Normal, and what Personal saved about
someone's dictations can be deleted from the app. Caricature is unchanged."""
from __future__ import annotations

import json
import sys
import types
from types import SimpleNamespace

import pytest

import wayfinder.config as config_module
import wayfinder_main as wm
from wayfinder.core import postprocessor as P
from wayfinder.core import voice_profile as V

NORMAL_PROMPT = "Dictation with natural speech."


# ---------------------------------------------------------------- saved settings
@pytest.fixture
def load(tmp_path, monkeypatch):
    """Load the settings a user had; returns (what the app sees, what is saved)."""
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", path)
    monkeypatch.setattr(config_module, "_macos_keychain", lambda: None)
    monkeypatch.setattr(config_module.shutil, "which", lambda *_a, **_k: None)

    def run(platform, **saved):
        monkeypatch.setattr(config_module.sys, "platform", platform)
        path.write_text(json.dumps(saved))
        return config_module.load_config(), json.loads(path.read_text())
    return run


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_personal_becomes_normal_and_strong_is_dropped(load, platform):
    others_done = dict.fromkeys(("macos_hotkey_defaults_v2", "macos_hotkey_defaults_v3",
                                 "macos_overlay_anchor_defaults_v1", "windows_hotkey_defaults_v2"), True)
    config, saved = load(platform, **others_done,   # no other change that saves
                         output_tone="personal", prompt="my own voice", strong_mode=True,
                         voice_learning_history_limit=100, voice_learning_regen_interval=20,
                         caricature_mode=True, custom_vocabulary=["Daan"])
    for settings in (config, saved):
        assert settings["output_tone"] == "minimal"
        assert settings["prompt"] == NORMAL_PROMPT
        assert not {"strong_mode", "voice_learning_history_limit",
                    "voice_learning_regen_interval"} & set(settings)
        assert settings["caricature_mode"] is True and settings["custom_vocabulary"] == ["Daan"]


def test_linux_still_saves_only_what_the_user_had(load):
    """An unsaved hotkey must stay unsaved: it means the old default."""
    _config, saved = load("linux", output_tone="personal", hotkey_key=61)
    assert saved == {"output_tone": "minimal", "prompt": NORMAL_PROMPT, "hotkey_key": 61}


@pytest.mark.parametrize("unknown", ["poetic", "", None, ["dev"], 3])
def test_an_unknown_saved_style_becomes_normal(load, unknown):
    config, saved = load("linux", output_tone=unknown, prompt="x")
    assert (config["output_tone"], config["prompt"]) == ("minimal", NORMAL_PROMPT)
    assert saved["output_tone"] == "minimal"


def test_a_remaining_style_keeps_its_settings(load):
    for tone in config_module.OUTPUT_STYLES:
        had = {"output_tone": tone, "prompt": "mine", "caricature_mode": True}
        config, saved = load("linux", **had)
        assert saved == had and (config["output_tone"], config["prompt"]) == (tone, "mine")


@pytest.mark.parametrize("saved, used", [
    ("Developer dictation for coding and git. Terms: main, dev, useEffect.",
     "Developer dictation for coding and git."),
    ("Developer dictation for my own robot.", "Developer dictation for my own robot."),
    ("Terms: main, dev", "Terms: main, dev"),
])
def test_a_saved_coding_prompt_loses_its_word_list(load, saved, used):
    """The list made Whisper drop whole messages (test_prompt_damage.py)."""
    assert load("linux", output_tone="dev", prompt=saved)[0]["prompt"] == used


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_settings_that_cannot_be_saved_are_still_used(load, tmp_path, monkeypatch, platform):
    """A full disk is not a damaged file: nothing is renamed or reset."""
    def full(_config):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(config_module, "save_config", full)
    had = {"output_tone": "dev", "strong_mode": True, "custom_vocabulary": ["Daan"]}
    config, saved = load(platform, **had)
    assert (config["output_tone"], config["custom_vocabulary"]) == ("dev", ["Daan"])
    assert saved == had and [p.name for p in tmp_path.iterdir()] == ["config.json"]


def test_a_settings_file_that_is_not_a_settings_list_still_opens(tmp_path, load):
    load("linux")
    (tmp_path / "config.json").write_text("[]")
    assert config_module.load_config()["output_tone"] == "minimal"


def test_every_list_of_styles_agrees():
    from wayfinder.ui.icons import STYLE_ICONS
    from wayfinder.ui.overlay import STYLE_CYCLE, STYLE_PALETTES

    styles = config_module.OUTPUT_STYLES
    assert styles == ("minimal", "professional", "casual", "dev")
    for other in (wm.STYLE_CYCLE, STYLE_CYCLE, STYLE_PALETTES, STYLE_ICONS, wm.TONE_PROMPTS,
                  wm.STYLE_LABELS, P.STYLE_IDS, P.STYLE_NAMES, P.TONE_GUIDANCE, P.FORMATTING_RULES,
                  [option["id"] for option in P.get_tone_options()]):
        assert set(other) == set(styles)


# ---------------------------------------------------------------- scripts
@pytest.mark.parametrize("current", ["dev", "professional", "personal"])
def test_a_script_that_asks_for_personal_gets_normal(monkeypatch, current):
    monkeypatch.setattr(wm, "save_config", lambda _config: None)
    app = _App(config={"output_tone": current}, _apply_style_to_ui=lambda _tone: None,
               _sync_cleanup_residency=lambda: None, _style_available_map=dict)
    app.on_style_toggle("personal")
    assert app.config == {"output_tone": "minimal", "prompt": NORMAL_PROMPT}


def test_the_hotkey_leaves_an_unknown_style(monkeypatch):
    monkeypatch.setattr(wm, "save_config", lambda _config: None)
    app = _App(config={"output_tone": "personal"}, _apply_style_to_ui=lambda _tone: None,
               _sync_cleanup_residency=lambda: None, _style_available_map=dict)
    app.on_style_toggle(None)
    assert app.config["output_tone"] in config_module.OUTPUT_STYLES


# ---------------------------------------------------------------- what Personal saved
HISTORY = {"history": [{"text": "hello there you"}], "profile": {}}
CLEARED = {"history": [], "profile": {"summary": "", "vocabulary": [], "vocabulary_ignore": [],
                                      "generated_at": 0, "samples_used": 0},
           "transcriptions_since_regen": 0}


@pytest.mark.parametrize("name, content, holds", [
    ("voice_profile.json", json.dumps(HISTORY), True),
    ("voice_profile.json", json.dumps({"profile": {"vocabulary": ["frontend"]}}), True),
    ("voice_profile.json", '{"history": [{"text": "cut o', True),      # damaged, still words
    ("voice_profile.json.corrupt", '{"history": [{"text": "cut o', True),
    ("voice_profile.json", json.dumps(CLEARED), False),
    ("voice_profile.json", "", False),
    ("something_else.json", json.dumps(HISTORY), False),
])
def test_learned_files_are_the_ones_that_hold_something(tmp_path, name, content, holds):
    path = tmp_path / name
    path.write_text(content)
    assert V.learned_files(tmp_path) == ([path] if holds else [])
    assert path.read_text() == content


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_looking_makes_the_files_private(tmp_path):
    path = tmp_path / "voice_profile.json"
    path.write_text(json.dumps(HISTORY))
    path.chmod(0o644)
    V.learned_files(tmp_path)
    assert path.stat().st_mode & 0o777 == 0o600


def test_a_file_that_cannot_be_deleted_is_not_reported_as_deleted(tmp_path, monkeypatch):
    (tmp_path / "voice_profile.json").write_text(json.dumps(HISTORY))

    def refuse(self, missing_ok=False):
        raise PermissionError("in use")
    monkeypatch.setattr(V.Path, "unlink", refuse)
    assert V.delete_learned_files(tmp_path) is False


@pytest.mark.parametrize("name", V.LEARNED_FILES)
def test_a_linked_file_is_deleted_where_the_words_are(tmp_path, name):
    folder, elsewhere = tmp_path / "config", tmp_path / "elsewhere.json"
    folder.mkdir()
    elsewhere.write_text(json.dumps(HISTORY))
    try:
        (folder / name).symlink_to(elsewhere)
    except OSError:
        pytest.skip("links need extra rights on this Windows")
    assert V.learned_files(folder) == [folder / name]
    assert V.delete_learned_files(folder) is True
    assert not elsewhere.exists() and list(folder.iterdir()) == []


def test_a_linked_file_that_cannot_be_deleted_is_not_reported_as_deleted(tmp_path, monkeypatch):
    folder, elsewhere = tmp_path / "config", tmp_path / "elsewhere.json"
    folder.mkdir()
    elsewhere.write_text(json.dumps(HISTORY))
    try:
        (folder / "voice_profile.json").symlink_to(elsewhere)
    except OSError:
        pytest.skip("links need extra rights on this Windows")
    unlink = V.Path.unlink

    def refuse(self, missing_ok=False):
        if self.name == "elsewhere.json":
            raise PermissionError("read-only folder")
        unlink(self, missing_ok=missing_ok)
    monkeypatch.setattr(V.Path, "unlink", refuse)
    assert V.delete_learned_files(folder) is False
    assert V.learned_files(folder)         # the line stays, so it can be tried again


# ---------------------------------------------------------------- the app's screens
class _Widget:
    """Records what a CustomTkinter widget was given; draws nothing."""

    made: list = []

    def __init__(self, parent=None, *_args, **options):
        self.parent, self.options, self.alive = parent, options, True
        _Widget.made.append(self)

    def configure(self, **options):
        self.options.update(options)

    def cget(self, name):
        return self.options.get(name)

    def destroy(self):
        for widget in _Widget.made:
            if widget.parent is self and widget.alive:
                widget.destroy()
        self.alive = False

    def winfo_children(self):
        return [w for w in _Widget.made if w.parent is self and w.alive]

    def get(self):
        return self.options.get("value")

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *args, **kwargs: None


class _App(SimpleNamespace):
    """The real app's methods on a stand-in that has no window."""

    def __init__(self, premium=True, **kw):
        fonts = {name: 12 for name in ("caption", "small", "body", "header", "title")}
        super().__init__(**{**dict(
            config={}, logged=[], later=[], tab_frames={}, tab_content_container=_Widget(),
            bind=lambda *_a, **_k: None,
            font_header=("f",), font_body=("f",), font_mono=("f",), font_sizes=fonts,
            feature_gate=SimpleNamespace(is_premium=premium, has_feature=lambda _f: premium)), **kw})

    def __getattr__(self, name):
        value = getattr(wm.WayfinderApp, name)
        return types.MethodType(value, self) if callable(value) else value

    def log(self, message, *_args):
        self.logged.append(message)

    def after(self, _ms, fn=None, *_args):
        self.later.append(fn)


def _texts():
    return [str(w.options["text"]).strip() for w in _Widget.made if w.alive and w.options.get("text")]


def _button(text):
    return next(w for w in _Widget.made if w.alive and w.options.get("text") == text)


LINE = "Aura no longer uses what Personal learned from your dictations."


@pytest.fixture
def screen(tmp_path, monkeypatch):
    """Widgets without a display, and a settings folder of its own."""
    _Widget.made = []
    monkeypatch.setattr(wm, "ctk", type("Toolkit", (), {"__getattr__": lambda _self, _name: _Widget})())
    for name in ("SmoothScrollableFrame", "CompatibilityBanner", "ToolTip", "InlineOptionMenu"):
        monkeypatch.setattr(wm, name, _Widget)
    monkeypatch.setattr(wm, "get_icon", lambda *_a, **_k: None)
    monkeypatch.setattr("wayfinder.utils.platform.get_config_dir", lambda: tmp_path)
    return tmp_path


def _style_tab(**config):
    app = _App(config={"output_tone": "minimal", **config}, _update_compatibility_banner=lambda: None)
    app._create_style_tab()
    return app


def test_the_style_tab_has_four_styles_and_only_caricature(screen):
    app = _style_tab()
    assert list(app.tone_buttons) == ["minimal", "professional", "casual", "dev"]
    texts = _texts()
    assert [t for t in texts if t in ("Normal", "Email", "Text", "Coding")] == [
        "Normal", "Email", "Text", "Coding"]
    assert "🎭 Caricature" in texts
    assert "Caricature needs Qwen3 4B or a cloud model (Ultra)." in texts
    assert not [t for t in texts if "Strong" in t or "Personal" in t]


@pytest.mark.parametrize("tone", ["personal", "poetic", None])
def test_the_style_tab_opens_with_a_style_it_does_not_know(screen, tone):
    assert list(_style_tab(output_tone=tone).tone_buttons) == list(config_module.OUTPUT_STYLES)


def _vocabulary(premium):
    app = _App(premium, _vocabulary_tile=_Widget())
    app._render_vocabulary_tile()
    return app


@pytest.mark.parametrize("show", [_style_tab, lambda: _vocabulary(True), lambda: _vocabulary(False)],
                         ids=["style tab", "vocabulary, Ultra", "vocabulary, Free"])
def test_the_delete_line_removes_both_files_and_goes_away(screen, show):
    show()
    assert LINE not in _texts()            # nothing saved, nothing said

    files = [screen / "voice_profile.json", screen / "voice_profile.json.corrupt"]
    for path in files:
        path.write_text(json.dumps(HISTORY))
    (screen / "config.json").write_text("{}")
    app = show()
    assert LINE in _texts()

    _button("Delete").options["command"]()                       # first press only asks
    assert all(path.exists() for path in files)
    _button("Really delete?").options["command"]()
    assert sorted(path.name for path in screen.iterdir()) == ["config.json"]
    assert LINE not in _texts() and app.logged

    _Widget.made = []
    show()
    assert LINE not in _texts()


def test_the_first_press_wears_off(screen):
    (screen / "voice_profile.json").write_text(json.dumps(HISTORY))
    app = _style_tab()
    _button("Delete").options["command"]()
    app.later[-1]()
    _button("Delete").options["command"]()
    assert (screen / "voice_profile.json").exists()


def test_the_line_goes_from_both_places_at_once(screen):
    (screen / "voice_profile.json").write_text(json.dumps(HISTORY))
    app = _style_tab()
    app._vocabulary_tile = _Widget()
    app._render_vocabulary_tile()
    assert _texts().count(LINE) == 2
    app._delete_learned_words()
    assert LINE not in _texts()


def test_after_a_failed_delete_one_press_is_not_enough(screen, monkeypatch):
    (screen / "voice_profile.json").write_text(json.dumps(HISTORY))
    calls = []
    monkeypatch.setattr(V, "delete_learned_files", lambda: calls.append(1) and False)
    _style_tab()
    _button("Delete").options["command"]()
    _button("Really delete?").options["command"]()
    assert len(calls) == 1
    _button("Delete").options["command"]()
    assert len(calls) == 1


def test_the_line_stays_when_deleting_fails(screen, monkeypatch):
    (screen / "voice_profile.json").write_text(json.dumps(HISTORY))
    app = _style_tab()
    monkeypatch.setattr(V, "delete_learned_files", lambda: False)
    app._delete_learned_words()
    assert LINE in _texts() and "Could not delete" in app.logged[-1]


# ---------------------------------------------------------------- Caricature, as before
SMALL = ("google_gemma-3-1b-it-Q4_K_M.gguf", "Llama-3.2-1B-Instruct-Q4_K_M.gguf",
         "smollm2-360m-instruct.gguf")
CAPABLE = ("Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf", "Phi-3-mini-4k-instruct-q4.gguf",
           "Qwen2.5-7B-Instruct-Q4_K_M.gguf")


@pytest.mark.parametrize("tone", config_module.OUTPUT_STYLES)
def test_the_model_size_decides_caricature_in_every_style(tone):
    def runs(name):
        return P.LlamaCppCliBackend(model_path=f"/m/{name}", output_tone=tone,
                                    caricature_mode=True).intensity

    def prompt(name):
        return P.build_prompt("please send the report to the team today", {
            "output_tone": tone, "caricature_mode": True, "post_processing_backend": "llama_cpp",
            "llama_cpp_model_path": f"/m/{name}"})[0]
    for name in SMALL:
        assert runs(name) in ("standard", "light"), name
        assert "EXAGGERATED" not in prompt(name), name
    for name in CAPABLE:
        assert runs(name) == "caricature", name
        assert "EXAGGERATED" in prompt(name), name


def test_the_cloud_can_do_caricature():
    result = P.check_settings_compatibility({
        "post_processing_enabled": True, "post_processing_backend": "openai",
        "openai_model": "gpt-4o-mini", "output_tone": "dev", "caricature_mode": True})
    assert result["severity"] == "ok"


# ---------------------------------------------------------------- licences
def test_a_licence_that_lists_voice_profiles_still_works():
    from wayfinder.license import FeatureGate, LicenseInfo

    gate = FeatureGate.__new__(FeatureGate)
    gate._license_info = LicenseInfo(is_valid=True, is_premium=True, features=["voice_profiles", "tone_system"])
    assert gate.has_feature("tone_system") and gate.has_feature("voice_profiles")


def test_the_mask_marks_the_models_that_can_do_caricature(screen, monkeypatch):
    monkeypatch.setattr(wm, "_get_llm_models_dir", lambda: screen)
    menus = []

    class Menu(_Widget):
        def __init__(self, *args, **options):
            super().__init__(*args, **options)
            menus.append(options.get("values") or [])
    monkeypatch.setattr(wm, "InlineOptionMenu", Menu)
    app = _App(config={"llama_cpp_model_path": ""})
    app._build_llamacpp_inline_section(_Widget())
    shown = next(values for values in menus if len(values) == len(wm.LLM_GGUF_MODELS))
    for info, text in zip(wm.LLM_GGUF_MODELS.values(), shown):
        tier = P.detect_model_tier(info["filename"].rsplit(".", 1)[0])
        assert ("🎭" in text) is (P.MODEL_TIERS[tier]["max_intensity"] == "caricature"), text
    assert any("🎭" in text for text in shown) and not all("🎭" in text for text in shown)
