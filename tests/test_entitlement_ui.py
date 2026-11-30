"""Headless checks for UI entitlement boundaries (real unbound methods)."""

from types import SimpleNamespace

import pytest
from unittest.mock import patch

import pytest

import wayfinder_main


class _Var:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class _Entry:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value


class _Label:
    def __init__(self):
        self.options = {}

    def configure(self, **kwargs):
        self.options.update(kwargs)

    def winfo_exists(self):
        return True


def _free_app():
    prompts = []
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(has_feature=lambda _feature: False),
        config={"output_tone": "minimal", "use_gpu": False},
        active_tab="dictate",
        gpu_var=_Var(True),
        _show_premium_prompt=lambda feature: prompts.append(feature),
    )
    return app, prompts


def test_free_style_tab_click_opens_ultra_prompt_without_switching():
    app, prompts = _free_app()

    wayfinder_main.WayfinderApp._switch_tab(app, "style")

    assert prompts == ["tone_system"]
    assert app.active_tab == "dictate"


def test_free_style_hotkey_opens_ultra_prompt_without_changing_tone():
    app, prompts = _free_app()

    wayfinder_main.WayfinderApp.on_style_toggle(app)

    assert prompts == ["tone_system"]
    assert app.config["output_tone"] == "minimal"


def test_ultra_style_selection_persists_and_updates_ui(monkeypatch):
    applied = []
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(has_feature=lambda feature: feature == "tone_system"),
        config={"output_tone": "minimal", "prompt": "old"},
        log=lambda _message: None,
        _apply_style_to_ui=applied.append,
        _sync_cleanup_residency=lambda: None,
    )
    monkeypatch.setattr(wayfinder_main, "save_config", lambda _cfg: None)

    wayfinder_main.WayfinderApp._set_output_style(app, "professional")

    assert app.config["output_tone"] == "professional"
    assert app.config["prompt"] == wayfinder_main.TONE_PROMPTS["professional"]
    assert applied == ["professional"]


def test_free_strong_and_caricature_toggles_snap_off():
    prompts = []
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(has_feature=lambda _feature: False),
        config={"strong_mode": False, "caricature_mode": False},
        strong_mode_var=_Var(True),
        caricature_mode_var=_Var(True),
        _show_premium_prompt=prompts.append,
    )

    wayfinder_main.WayfinderApp._on_strong_mode_toggled(app)
    wayfinder_main.WayfinderApp._set_caricature_mode(app, True)

    assert app.strong_mode_var.get() is False
    assert app.caricature_mode_var.get() is False
    assert app.config["strong_mode"] is False
    assert app.config["caricature_mode"] is False
    assert prompts == ["tone_system", "tone_system"]


def test_direct_style_set_is_also_gated():
    app, prompts = _free_app()

    wayfinder_main.WayfinderApp._set_output_style(app, "professional")

    assert prompts == ["tone_system"]
    assert app.config["output_tone"] == "minimal"


def test_free_gpu_toggle_snaps_off_and_opens_ultra_prompt():
    app, prompts = _free_app()

    wayfinder_main.WayfinderApp.toggle_gpu(app)

    assert app.gpu_var.get() is False
    assert prompts == ["gpu_acceleration"]
    assert app.config["use_gpu"] is False


def test_ultra_gpu_toggle_on_persists_and_restarts_runtime(monkeypatch):
    saved = []
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(has_feature=lambda feature: feature == "gpu_acceleration"),
        config={"use_gpu": False},
        gpu_var=_Var(True),
        log=lambda _message: None,
    )
    app._apply_transcription_hardware_change = (
        lambda on: wayfinder_main.WayfinderApp._apply_transcription_hardware_change(app, on)
    )
    monkeypatch.setattr(wayfinder_main, "save_config", lambda cfg: saved.append(dict(cfg)))

    with patch("wayfinder.core.transcriber.WhisperServerBackend.shutdown") as shutdown, \
         patch.object(wayfinder_main, "_release_cleanup_residency"):
        wayfinder_main.WayfinderApp.toggle_gpu(app)
        # The old mode's servers stop on a worker thread, off the Tk thread.
        assert app._model_teardown_done.wait(5)

    assert app.config["use_gpu"] is True
    assert saved[-1]["use_gpu"] is True
    shutdown.assert_called_once()


def test_ultra_gpu_toggle_off_persists_cpu_and_restarts_runtime(monkeypatch):
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(has_feature=lambda feature: feature == "gpu_acceleration"),
        config={"use_gpu": True},
        gpu_var=_Var(False),
        log=lambda _message: None,
    )
    app._apply_transcription_hardware_change = (
        lambda on: wayfinder_main.WayfinderApp._apply_transcription_hardware_change(app, on)
    )
    monkeypatch.setattr(wayfinder_main, "save_config", lambda _cfg: None)

    with patch("wayfinder.core.transcriber.WhisperServerBackend.shutdown") as shutdown, \
         patch.object(wayfinder_main, "_release_cleanup_residency"):
        wayfinder_main.WayfinderApp.toggle_gpu(app)
        # The old mode's servers stop on a worker thread, off the Tk thread.
        assert app._model_teardown_done.wait(5)

    assert app.config["use_gpu"] is False
    shutdown.assert_called_once()


def test_free_chunk_selector_snaps_off_and_prompts():
    prompts = []
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(has_feature=lambda _feature: False),
        config={"chunked_mode": "off"},
        chunked_mode_var=_Var("Auto (Recommended)"),
        _show_premium_prompt=prompts.append,
    )

    wayfinder_main.WayfinderApp.on_chunked_mode_changed(app, "Auto (Recommended)")

    assert app.chunked_mode_var.get() == "Off"
    assert app.config["chunked_mode"] == "off"
    assert prompts == ["chunked_recording"]


def test_ultra_chunk_selector_persists_auto(monkeypatch):
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(
            has_feature=lambda feature: feature == "chunked_recording"
        ),
        config={"chunked_mode": "off", "chunk_auto_threshold": 30},
        chunked_mode_var=_Var("Auto (Recommended)"),
        log=lambda _message: None,
    )
    monkeypatch.setattr(wayfinder_main, "save_config", lambda _cfg: None)

    wayfinder_main.WayfinderApp.on_chunked_mode_changed(app, "Auto (Recommended)")

    assert app.config["chunked_mode"] == "auto"


def test_free_remote_mode_resets_selector_and_prompts():
    prompts = []
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(has_feature=lambda _feature: False),
        config={"processing_mode": "local"},
        mode_selector=_Var("remote"),
        _show_premium_prompt=prompts.append,
    )

    wayfinder_main.WayfinderApp._on_processing_mode_changed(app, "remote")

    assert app.mode_selector.get() == "local"
    assert app.config["processing_mode"] == "local"
    assert prompts == ["cloud_backends"]


def test_ultra_remote_mode_selects_cloud_backend(monkeypatch):
    rebuilt = []
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(
            has_feature=lambda feature: feature == "cloud_backends"
        ),
        config={
            "processing_mode": "local",
            "transcription_backend": "whisper_cpp",
        },
        log=lambda _message: None,
        _build_mode_settings=rebuilt.append,
    )
    monkeypatch.setattr(wayfinder_main, "save_config", lambda _cfg: None)

    wayfinder_main.WayfinderApp._on_processing_mode_changed(app, "remote")

    assert app.config["processing_mode"] == "remote"
    assert app.config["transcription_backend"] == "groq_whisper"
    assert rebuilt == ["remote"]


def test_free_faster_whisper_selection_restores_previous_backend():
    prompts = []
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(has_feature=lambda _feature: False),
        config={
            "transcription_backend": "whisper_cpp",
            "transcription_backend_auto": True,
        },
        backend_var=_Var("Faster-Whisper (experimental)"),
        _backend_display_map={"Faster-Whisper (experimental)": "faster_whisper"},
        _show_premium_prompt=prompts.append,
    )

    wayfinder_main.WayfinderApp.on_backend_changed(
        app, "Faster-Whisper (experimental)"
    )

    assert app.backend_var.get() == "Auto (whisper.cpp)"
    assert app.config["transcription_backend"] == "whisper_cpp"
    assert prompts == ["faster_whisper"]


def test_ultra_faster_whisper_selection_persists(monkeypatch):
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(
            has_feature=lambda feature: feature == "faster_whisper"
        ),
        config={
            "transcription_backend": "whisper_cpp",
            "transcription_backend_auto": True,
        },
        _backend_display_map={"Faster-Whisper (experimental)": "faster_whisper"},
        log=lambda _message: None,
        _refresh_backend_tooltip=lambda: None,
    )
    monkeypatch.setattr(wayfinder_main, "save_config", lambda _cfg: None)
    monkeypatch.setattr(
        wayfinder_main,
        "get_gpu_info",
        lambda: SimpleNamespace(is_nvidia=True),
    )
    monkeypatch.setattr(
        "wayfinder.utils.gpu.ctranslate2_cuda_available", lambda: True
    )

    wayfinder_main.WayfinderApp.on_backend_changed(
        app, "Faster-Whisper (experimental)"
    )

    assert app.config["transcription_backend"] == "faster_whisper"
    assert app.config["transcription_backend_auto"] is False


def test_free_large_cleanup_selection_restores_previous_and_prompts():
    prompts = []
    app = SimpleNamespace(
        config={},
        _llamacpp_model_var=_Var("Qwen 4B  ·  Ultra"),
        _llamacpp_current_display="Gemma 1B",
        _llamacpp_model_data={
            "Qwen 4B  ·  Ultra": {
                "unlocked": False,
                "installed": True,
                "path": "/models/qwen-4b.gguf",
                "info": {"requires_feature": "large_cleanup_models"},
            }
        },
        _show_premium_prompt=prompts.append,
    )

    wayfinder_main.WayfinderApp._on_llamacpp_model_selected(
        app, "Qwen 4B  ·  Ultra"
    )

    assert app._llamacpp_model_var.get() == "Gemma 1B"
    assert "llama_cpp_model_path" not in app.config
    assert prompts == ["large_cleanup_models"]


def test_ultra_installed_cleanup_selection_persists(monkeypatch):
    app = SimpleNamespace(
        config={},
        _llamacpp_model_var=_Var("Qwen 4B"),
        _llamacpp_current_display="Gemma 1B",
        _llamacpp_model_data={
            "Qwen 4B": {
                "unlocked": True,
                "installed": True,
                "path": "/models/qwen-4b.gguf",
                "info": {
                    "name": "Qwen 4B",
                    "requires_feature": "large_cleanup_models",
                },
            }
        },
        log=lambda _message: None,
        _update_llamacpp_download_button=lambda: None,
        _update_llamacpp_info_panel=lambda: None,
        _update_compatibility_banner=lambda: None,
    )
    monkeypatch.setattr(wayfinder_main, "save_config", lambda _cfg: None)

    wayfinder_main.WayfinderApp._on_llamacpp_model_selected(app, "Qwen 4B")

    assert app.config["llama_cpp_model_path"] == "/models/qwen-4b.gguf"
    assert app.config["llama_cpp_model_requires_feature"] == "large_cleanup_models"


def test_free_voice_profile_dialog_and_learning_are_blocked():
    prompts = []
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(has_feature=lambda _feature: False),
        _show_premium_prompt=prompts.append,
    )

    wayfinder_main.WayfinderApp.open_voice_profile_dialog(app)
    wayfinder_main.WayfinderApp._add_to_voice_learning(app, "secret history")

    assert prompts == ["voice_profiles"]


def test_base_tooltip_is_candid_about_free_default_accuracy():
    tip = wayfinder_main.get_dynamic_tooltip(
        "whisper_model", {"model_path": "/models/ggml-base.en.bin"}
    ).lower()

    assert "free default" in tip
    assert "fast" in tip
    assert "less accurate" in tip
    assert "43% fewer mistakes" in tip  # the measured gap, not a vague claim


def test_benchmark_can_compare_gpu_while_free_pipeline_remains_cpu():
    summary = wayfinder_main.BenchmarkRunner.build_pipeline_summary(
        asr_model_id="base.en",
        asr_model_name="Base",
        gpu_time=1.0,
        cpu_time=4.0,
        use_gpu=False,
        pp_results={},
        pp_enabled=False,
    )

    assert summary["asr_mode"] == "cpu"
    assert summary["asr_time"] == 4.0


def test_your_setup_never_headlines_the_inactive_processor():
    """Free (use_gpu=False) with the CPU test failed and the GPU Ultra
    preview succeeded: the old fallback headlined the preview as 'your
    setup' — a speed Free does not deliver (code review)."""
    summary = wayfinder_main.BenchmarkRunner.build_pipeline_summary(
        asr_model_id="base.en",
        asr_model_name="Base",
        gpu_time=0.5,
        cpu_time=None,
        use_gpu=False,
        pp_results={},
        pp_enabled=False,
    )

    assert summary["asr_mode"] is None
    assert summary["asr_time"] is None
    assert summary["total_time"] is None

    # And symmetrically: an Ultra GPU user whose GPU test failed must not be
    # shown the CPU number as their setup.
    summary = wayfinder_main.BenchmarkRunner.build_pipeline_summary(
        asr_model_id="base.en",
        asr_model_name="Base",
        gpu_time=None,
        cpu_time=4.0,
        use_gpu=True,
        pp_results={},
        pp_enabled=False,
    )

    assert summary["asr_mode"] is None
    assert summary["total_time"] is None


def test_root_tooltip_retires_legacy_cold_benchmarks():
    """Entries without the warm marker were cold single shots; the root
    get_dynamic_tooltip copy must retire them like every other consumer."""
    tip = wayfinder_main.get_dynamic_tooltip(
        "whisper_model",
        {
            "model_path": "/models/ggml-base.en.bin",
            "benchmark_results": {"base.en": {"cpu_10s": 0.6, "gpu_10s": 0.8}},
            "benchmark_fastest_processor": "cpu",
        },
    )

    assert "0.6" not in tip and "0.8" not in tip
    assert "Run Benchmark" in tip


@pytest.mark.parametrize("settings_write_failed", [False, True])
def test_successful_activation_replaces_form_with_active_state(monkeypatch, settings_write_failed):
    events, queued = [], []
    feedback = _Label()
    button = _Label()
    gate = SimpleNamespace(is_premium=True)
    result = SimpleNamespace(is_valid=True, is_premium=True, error_message=None, replaced_device=False)

    def apply_defaults(**_kwargs):
        events.append("ultra-defaults")
        if settings_write_failed:
            raise PermissionError("settings file is busy")

    app = SimpleNamespace(
        _license_key_entry=_Entry("wv-test-key"),
        _license_feedback=feedback,
        _license_activation_button=button,
        event_queue=SimpleNamespace(put=queued.append),
        log=events.append,
        _apply_ultra_defaults=apply_defaults,
        _rebuild_header=lambda: events.append("header"),
        _refresh_entitlement_ui=lambda: events.append("entitlements"),
        _render_license_tile=lambda: events.append("license"),
        _show_ultra_banner=lambda **kwargs: events.append(kwargs["setup_warning"]),
        _write_status_breadcrumb=lambda: events.append("breadcrumb"),
        after=lambda _ms, _fn: events.append("permissions-check"),
        show_permissions_setup=lambda: None,
    )
    app._finish_license_activation = lambda *args: wayfinder_main.WayfinderApp._finish_license_activation(app, *args)
    monkeypatch.setattr(wayfinder_main.threading, "Thread", _SyncThread)

    with patch("wayfinder.license.store_license", return_value=result) as store, patch(
        "wayfinder.license.get_feature_gate", return_value=gate
    ) as refresh:
        wayfinder_main.WayfinderApp._activate_license(app)
        assert feedback.options["text"] == "Contacting the license server…"
        assert button.options["state"] == "disabled"
        assert events == []
        wayfinder_main.WayfinderApp._activate_license(app)
        store.assert_called_once_with("WV-TEST-KEY")
        kind, callback = queued.pop()
        assert kind == wayfinder_main.EventType.UI_CALLBACK
        callback()
        refresh.assert_called_once_with(force_refresh=True, refresh_online=False)

    assert app.feature_gate is gate
    assert feedback.options["text"] == "Ultra is active on this device."
    assert button.options["state"] == "normal"
    ui = [e for e in events if e != "permissions-check"]
    assert ui.index("ultra-defaults") < ui.index("header")
    assert ui[-4:-1] == ["header", "entitlements", "license"]
    assert ("couldn't save" in ui[-1]) == settings_write_failed
    # macOS offers the permissions checklist after the gold banner; never elsewhere.
    assert ("permissions-check" in events) == bool(wayfinder_main.IS_MACOS)
    # Entitlements changed, so locked_tabs must be republished — a stale
    # breadcrumb would misreport the Style tab as locked after activation.
    assert "breadcrumb" in events


@pytest.mark.parametrize("storage_failed", [False, True])
def test_upgrade_panel_key_uses_its_own_entry_and_feedback(monkeypatch, storage_failed):
    panel_entry = _Entry("  wv-new-key  ")
    panel_feedback = _Label()
    settings_feedback = _Label()
    queued = []
    app = SimpleNamespace(
        _license_key_entry=_Entry("wv-old-key"),
        _license_feedback=settings_feedback,
        event_queue=SimpleNamespace(put=queued.append),
    )
    app._finish_license_activation = lambda *args: wayfinder_main.WayfinderApp._finish_license_activation(app, *args)
    monkeypatch.setattr(wayfinder_main.threading, "Thread", _SyncThread)
    result = SimpleNamespace(is_valid=False, error_message="Invalid license key")

    with patch("wayfinder.license.store_license", return_value=result) as store:
        if storage_failed:
            store.side_effect = PermissionError("license file is busy")
        wayfinder_main.WayfinderApp._activate_license(app, panel_entry, panel_feedback)
        _, callback = queued.pop()
        callback()

    store.assert_called_once_with("WV-NEW-KEY")
    expected = "Couldn't save the license" if storage_failed else "Invalid license key"
    assert panel_feedback.options["text"].startswith(expected)
    assert settings_feedback.options == {}


class _SyncThread:
    def __init__(self, target, daemon=None, name=None):
        self._target = target

    def start(self):
        self._target()


@pytest.mark.parametrize("released, says", [
    (True, "activation is free again"),
    (False, "still counted"),
])
def test_license_removal_frees_the_slot_off_the_ui_thread(monkeypatch, released, says):
    """Remove license calls the licensing service on a worker thread, then the
    Tk thread re-renders Free and says whether the activation slot was freed."""
    from wayfinder.license import LicenseRelease

    feedback = _Label()
    gate = SimpleNamespace(is_premium=False)
    events, queued = [], []
    app = SimpleNamespace(
        config={},
        _license_feedback=feedback,
        _ultra_banner=None,
        log=events.append,
        event_queue=SimpleNamespace(put=queued.append),
        _rebuild_header=lambda: events.append("header"),
        _refresh_entitlement_ui=lambda: events.append("entitlements"),
        _render_license_tile=lambda: events.append("license"),
        _write_status_breadcrumb=lambda: events.append("breadcrumb"),
    )
    app._finish_license_removal = lambda result: wayfinder_main.WayfinderApp._finish_license_removal(
        app, result)
    message = ("License removed. This computer's activation is free again." if released
               else "License removed from this computer. Its activation slot is still counted.")
    result = LicenseRelease(released=released, status="released" if released else "offline",
                            message=message)
    monkeypatch.setattr(wayfinder_main.threading, "Thread", _SyncThread)

    with patch("wayfinder.license.release_license", return_value=result) as release, patch(
        "wayfinder.license.get_feature_gate", return_value=gate
    ), patch("wayfinder.config.enforce_license_config", return_value=False):
        wayfinder_main.WayfinderApp._deactivate_license(app)
        assert "removing" in feedback.options["text"].lower()  # before the UI callback
        (kind, callback), = queued
        assert kind == wayfinder_main.EventType.UI_CALLBACK
        callback()

    release.assert_called_once_with()
    assert app.feature_gate is gate
    assert says in feedback.options["text"]
    assert events[-3:] == ["header", "entitlements", "license"]


def test_license_activation_date_is_human_readable_and_safe():
    formatter = wayfinder_main.WayfinderApp._format_license_activation_date

    assert formatter("2026-08-03T12:34:56") == "Aug 03, 2026"
    assert formatter("not-a-date") == ""
    assert formatter(None) == ""


def test_rebuild_header_flips_footer_tier_label_live():
    """The settings footer ("wayfinder aura vX · TIER") must flip on
    activate/deactivate like the sidebar label — field bug: it stayed
    "· Free" while the License tile already said "Ultra is active"."""
    footer = _Label()
    sidebar = _Label()
    app = SimpleNamespace(
        _header_parent=None,  # skip the Tk header rebuild — label sync only
        _sidebar_tier_label=sidebar,
        _sidebar_tier_pill=None,
        _footer_tier_label=footer,
        _footer_version="1.1.8-beta.3",
        feature_gate=SimpleNamespace(is_premium=True),
    )

    wayfinder_main.WayfinderApp._rebuild_header(app)
    assert footer.options["text"] == "wayfinder aura v1.1.8-beta.3 · Ultra 😇"

    app.feature_gate = SimpleNamespace(is_premium=False)
    wayfinder_main.WayfinderApp._rebuild_header(app)
    assert footer.options["text"] == "wayfinder aura v1.1.8-beta.3 · Free"
    assert sidebar.options["text"] == "Free"


def test_premium_prompt_refuses_to_sell_an_owned_feature():
    """Field bug: after activation, the GPU nudge's Upgrade button opened the
    Buy Now panel for a paying user. Owned feature → log, never build UI."""
    events = []
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(has_feature=lambda _f: True),
        log=events.append,
    )

    # No Tk objects exist on the stub — reaching UI construction would raise.
    wayfinder_main.WayfinderApp._show_premium_prompt(app, "gpu_acceleration")

    assert any("already active" in str(e) for e in events)


class _Destroyable:
    def __init__(self):
        self.destroyed = False

    def destroy(self):
        self.destroyed = True

    def place_forget(self):
        pass


def test_premium_prompt_dismissal_is_idempotent_and_keeps_root_bindings():
    """Dismissal never unbinds <Escape>: on Python < 3.11.7 unbind(seq, funcid)
    drops every root <Escape> binding, including the dropdown-close one."""
    banner = _Destroyable()
    unbound = []
    app = SimpleNamespace(
        _premium_banner=banner,
        _premium_prompt_open=True,
        unbind=lambda *args: unbound.append(args),
        _write_status_breadcrumb=lambda: None,
    )
    app._dismiss_premium_prompt = lambda _event=None: wayfinder_main.WayfinderApp._dismiss_premium_prompt(app)

    assert wayfinder_main.WayfinderApp._dismiss_premium_prompt(app) == "break"
    assert banner.destroyed
    assert app._premium_banner is None
    assert app._premium_prompt_open is False
    assert unbound == []

    # A second exit route (for example Escape after Maybe later) is harmless,
    # and the permanent Escape handler is inert once the panel is closed.
    assert wayfinder_main.WayfinderApp._dismiss_premium_prompt(app) == "break"
    assert wayfinder_main.WayfinderApp._on_premium_escape(app) is None


def test_refresh_entitlement_ui_retires_visible_upsell_surfaces():
    """Field bug: the free-tier GPU nudge banner and the Ultra purchase panel
    both lingered on screen after key activation."""
    hidden = []
    banner = _Destroyable()
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(
            has_feature=lambda _f: True, is_premium=True
        ),
        _hide_gpu_nudge=lambda: hidden.append("nudge"),
        _premium_banner=banner,
    )

    wayfinder_main.WayfinderApp._refresh_entitlement_ui(app)

    assert hidden == ["nudge"]
    assert banner.destroyed
    assert app._premium_banner is None


def test_refresh_entitlement_ui_leaves_upsells_alone_for_free_tier():
    """Deactivation direction: a Free user's visible surfaces are untouched."""
    hidden = []
    banner = _Destroyable()
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(
            has_feature=lambda _f: False, is_premium=False
        ),
        _hide_gpu_nudge=lambda: hidden.append("nudge"),
        _premium_banner=banner,
    )

    wayfinder_main.WayfinderApp._refresh_entitlement_ui(app)

    assert hidden == []
    assert banner.destroyed is False
    assert app._premium_banner is banner


class _Banner:
    def __init__(self, managed=False):
        self.managed = managed
        self.pack_kwargs = None
        self.forgot = False

    def winfo_manager(self):
        return "pack" if self.managed else ""

    def pack(self, **kwargs):
        self.managed = True
        self.pack_kwargs = kwargs

    def pack_forget(self):
        self.managed = False
        self.forgot = True


def _ultra_tips_app(*, premium=True, dismissed=False, banner=None):
    return SimpleNamespace(
        config={
            "ultra_tips_dismissed": dismissed,
            "model_path": "/models/ggml-base.en.bin",
            "use_gpu": False,
            "llama_cpp_model_requires_feature": None,
            "chunked_mode": "off",
        },
        feature_gate=SimpleNamespace(is_premium=premium, has_feature=lambda _f: premium),
        ultra_tips_banner=banner if banner is not None else _Banner(),
        ultra_tips_label=_Label(),
        _dictate_banner_anchor=None,
        _hide_ultra_tips=lambda: None,
    )


def test_ultra_tips_show_for_underutilized_ultra_user():
    app = _ultra_tips_app()
    with patch("wayfinder_main.get_gpu_info", return_value=SimpleNamespace(has_gpu=True)):
        wayfinder_main.WayfinderApp._maybe_show_ultra_tips(app)

    assert app.ultra_tips_banner.managed
    text = app.ultra_tips_label.options["text"]
    assert text.startswith("Ultra tip")
    assert "speech model" in text and "GPU" in text


def test_ultra_tips_never_show_for_free_user_or_after_dismissal():
    free = _ultra_tips_app(premium=False)
    with patch("wayfinder_main.get_gpu_info", return_value=SimpleNamespace(has_gpu=True)):
        wayfinder_main.WayfinderApp._maybe_show_ultra_tips(free)
    assert free.ultra_tips_banner.managed is False

    dismissed = _ultra_tips_app(dismissed=True)
    with patch("wayfinder_main.get_gpu_info", return_value=SimpleNamespace(has_gpu=True)):
        wayfinder_main.WayfinderApp._maybe_show_ultra_tips(dismissed)
    assert dismissed.ultra_tips_banner.managed is False


def test_ultra_tips_self_hide_when_nothing_left_to_suggest():
    # Visible banner + everything now in use → the cue retires itself.
    hidden = []
    app = _ultra_tips_app(banner=_Banner(managed=True))
    app.config.update(
        model_path="/models/ggml-large-v3-turbo.bin",
        use_gpu=True,
        llama_cpp_model_requires_feature="large_cleanup_models",
        chunked_mode="auto",
    )
    app._hide_ultra_tips = lambda: hidden.append(True)
    with patch("wayfinder_main.get_gpu_info", return_value=SimpleNamespace(has_gpu=True)):
        wayfinder_main.WayfinderApp._maybe_show_ultra_tips(app)
    assert hidden == [True]


def test_ultra_tips_dismiss_persists_and_hides():
    hidden = []
    app = SimpleNamespace(
        config={},
        log=lambda _m: None,
        _hide_ultra_tips=lambda: hidden.append(True),
    )
    with patch("wayfinder_main.save_config") as saved:
        wayfinder_main.WayfinderApp._dismiss_ultra_tips(app)

    assert hidden == [True]
    assert app.config["ultra_tips_dismissed"] is True
    saved.assert_called_once_with(app.config)


def test_rebuild_header_survives_settings_page_not_built_yet():
    """Activation can happen before the settings page (and its footer label)
    exists — the sync must not raise."""
    app = SimpleNamespace(
        _header_parent=None,
        feature_gate=SimpleNamespace(is_premium=True),
    )

    wayfinder_main.WayfinderApp._rebuild_header(app)  # must not raise


@pytest.mark.parametrize("unlocked, icon", [(True, "pen-line"), (False, "lock")])
def test_style_tab_icon_follows_the_license_on_every_platform(monkeypatch, unlocked, icon):
    """Linux built the lock icon but only macOS swapped it on activation, so
    the Style tab kept its padlock until a restart."""
    monkeypatch.setattr(wayfinder_main, "IS_MACOS", False)
    asked, configured = [], []
    monkeypatch.setattr(wayfinder_main, "get_icon",
                        lambda name, size, color: asked.append(name) or f"img:{name}")
    style_btn = SimpleNamespace(configure=lambda **k: configured.append(k))
    app = SimpleNamespace(
        feature_gate=SimpleNamespace(has_feature=lambda _f: unlocked, is_premium=unlocked),
        tab_buttons={"style": style_btn},
        _hide_gpu_nudge=lambda: None,
        _premium_banner=None,
        _style_tab_icon_and_label=wayfinder_main.WayfinderApp._style_tab_icon_and_label,
    )
    wayfinder_main.WayfinderApp._refresh_entitlement_ui(app)
    assert configured[0] == {"text": "Style", "image": f"img:{icon}"}
