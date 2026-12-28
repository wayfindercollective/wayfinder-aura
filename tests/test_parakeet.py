"""Parakeet v3: Ultra only, run by parakeet-cli, with a Whisper stand-in."""

from __future__ import annotations

import importlib.util
import subprocess
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest
import wayfinder_main as wm

from wayfinder import config as app_config
from wayfinder import models_cdn
from wayfinder.core import parakeet, transcriber
from wayfinder.core.transcriber import (
    ParakeetCppBackend,
    RequestAbandoned,
    TranscriptionError,
    WhisperCppBackend,
    WhisperServerBackend,
    get_backend,
)
from wayfinder.model_catalog import merge_section, sanitize_entry, validate_remote_document

REPO = Path(__file__).resolve().parent.parent
MODEL_FILE = f"ggml-{parakeet.MODEL_ID}.bin"
TURBO = "ggml-large-v3-turbo-q5_0.bin"
ULTRA = ("large_models", "gpu_acceleration", "custom_vocabulary")


def licence(monkeypatch, *features):
    monkeypatch.setattr("wayfinder.license.FeatureGate.has_feature",
                        lambda self, feature: feature in features)


@pytest.fixture(autouse=True)
def fresh_engine_state(monkeypatch):
    monkeypatch.setattr(transcriber, "_CPU_FALLBACK_ACTIVE", {})
    monkeypatch.setattr(transcriber, "_gpu_retry_state", {})
    monkeypatch.setattr(transcriber, "_parakeet_notices", set())


def program(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"#!/bin/sh\n")
    path.chmod(0o755)
    return str(path)


@pytest.fixture
def install(tmp_path, monkeypatch, no_host_binaries):
    """An install with both engines, Parakeet selected and Base beside it."""
    bin_dir, models = tmp_path / "bin", tmp_path / "models"
    models.mkdir()
    for name in (MODEL_FILE, "ggml-base.en.bin"):
        (models / name).write_bytes(b"x")
    monkeypatch.setattr(transcriber, "_speech_model_folders", lambda: [models])
    whisper = program(bin_dir / "whisper-cli")
    program(bin_dir / "parakeet-cli")
    config = {
        "transcription_backend": "whisper_cpp", "whisper_binary": whisper,
        "model_path": str(models / MODEL_FILE), "language": "en",
        "use_gpu": True, "whisper_server_mode": False, "threads": 5, "timeout": 120,
    }
    return SimpleNamespace(bin=bin_dir, models=models, config=config,
                           cli=str(bin_dir / "parakeet-cli"), model=str(models / MODEL_FILE))


def recording(path: Path, seconds: float = 1.0, quiet_at: float | None = None):
    samples = np.random.default_rng(0).integers(-3000, 3000, int(seconds * 16000)).astype("<i2")
    if quiet_at is not None:
        samples[int(quiet_at * 16000):int((quiet_at + 1) * 16000)] = 0
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(samples.tobytes())
    return str(path), samples


@pytest.fixture
def audio(tmp_path):
    return recording(tmp_path / "say.wav")[0]


def done(stdout="hello there\n", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class Runs:
    """Stands in for run_tracked: answers in order, then repeats the last."""

    def __init__(self, monkeypatch, *results):
        self.results, self.calls = list(results), []
        monkeypatch.setattr(transcriber, "run_tracked", self)

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if callable(result):
            result = result(cmd)
        if isinstance(result, BaseException):
            raise result
        return result


# --- Ultra only --------------------------------------------------------------

@pytest.mark.parametrize("features", [(), ("gpu_acceleration", "custom_vocabulary")])
def test_without_large_models_a_hand_edited_config_never_runs_parakeet(
        install, monkeypatch, features):
    licence(monkeypatch, *features)
    backend = get_backend(install.config)
    assert not isinstance(backend, ParakeetCppBackend)
    assert Path(backend.model_path).name == "ggml-base.en.bin"
    assert Path(backend.whisper_binary).name == "whisper-cli"
    assert backend.use_gpu is ("gpu_acceleration" in features)


def test_without_gpu_acceleration_parakeet_stays_on_the_processor(install, monkeypatch, audio):
    licence(monkeypatch, "large_models")
    runs = Runs(monkeypatch, done())
    backend = get_backend(install.config)
    assert isinstance(backend, ParakeetCppBackend) and backend.use_gpu is False
    assert backend.transcribe(audio) == "hello there"
    assert runs.calls[0][0][-1] == "-ng"


def test_free_sees_the_lock_in_the_model_lists(monkeypatch):
    from wayfinder.license import get_feature_gate, transcription_model_allowed

    licence(monkeypatch)
    assert not transcription_model_allowed(parakeet.MODEL_ID, get_feature_gate())
    assert not transcription_model_allowed(f"/models/{MODEL_FILE}", get_feature_gate())
    app = SimpleNamespace(
        config={"model_path": ""}, feature_gate=get_feature_gate(),
        create_model_setter=lambda _key: (lambda *_: None),
        get_available_models=lambda: [{"name": parakeet.NAME, "path": f"/m/{MODEL_FILE}",
                                       "filename": MODEL_FILE}])
    menu = wm.WayfinderApp._create_model_tray_menu(app)
    assert [item.text for item in menu.items] == ["Parakeet v3 (Ultra)"]


def test_free_cannot_download_parakeet(tmp_path, monkeypatch):
    gate = SimpleNamespace(has_feature=lambda _f: False, get_bearer_token=lambda: None)
    monkeypatch.setattr("wayfinder.license.get_feature_gate", lambda: gate)
    opened = []
    monkeypatch.setattr("urllib.request.OpenerDirector.open",
                        lambda *a, **k: opened.append(a) or (_ for _ in ()).throw(OSError()))
    downloader = wm.ModelDownloader(models_dir=tmp_path)
    errors = []
    downloader.download_model(parakeet.MODEL_ID, error_callback=errors.append)
    if downloader._current_download is not None:
        downloader._current_download.join(timeout=10)
    assert errors and "Ultra" in errors[-1]
    assert opened == []


def test_auto_repair_never_gives_free_parakeet_and_ultra_gets_it_last(tmp_path, monkeypatch):
    # Parakeet in the first folder searched: only its rank can put it last.
    first, second = tmp_path / "a", tmp_path / "b"
    for folder, name in ((first, MODEL_FILE), (second, TURBO), (second, "ggml-base.en.bin")):
        folder.mkdir(exist_ok=True)
        (folder / name).write_bytes(b"x")
    monkeypatch.setattr(app_config, "_user_whisper_model_dirs", lambda: [first, second])

    licence(monkeypatch)
    assert [Path(p).name for p in app_config._usable_model_candidates()] == ["ggml-base.en.bin"]
    licence(monkeypatch, *ULTRA)
    assert [Path(p).name for p in app_config._usable_model_candidates()] == [
        "ggml-base.en.bin", TURBO, MODEL_FILE]


def test_parakeet_is_not_the_recommended_or_default_model():
    from wayfinder.core.ultra_defaults import RECOMMENDED_SPEECH_MODEL_ID
    from wayfinder.ui.basic_mode import speech_choice

    assert RECOMMENDED_SPEECH_MODEL_ID == "large-v3-turbo-q5_0"
    assert not wm.WHISPER_CPP_MODELS[parakeet.MODEL_ID].get("recommended")
    assert speech_choice("English", True).model_id == RECOMMENDED_SPEECH_MODEL_ID
    assert list(wm.WHISPER_CPP_MODELS)[-1] == parakeet.MODEL_ID


# --- Download ----------------------------------------------------------------

def test_only_parakeet_may_download_from_its_pinned_public_url():
    info = wm.WHISPER_CPP_MODELS[parakeet.MODEL_ID]
    assert info["requires_feature"] == "large_models" and "cdn_object" not in info
    for base in ("", "https://cdn.example"):
        assert models_cdn.resolve_download_url(info, config={"models_cdn_base": base}) == info["url"]
    assert "Authorization" not in models_cdn.download_auth_headers(
        info, bearer_token="token", download_url=info["url"])
    for model_id, other in wm.WHISPER_CPP_MODELS.items():
        if model_id != parakeet.MODEL_ID and other.get("requires_feature"):
            assert models_cdn.resolve_download_url(other, config={"models_cdn_base": ""}) == ""


def test_a_remote_catalog_cannot_give_a_gated_model_a_public_url():
    info = wm.WHISPER_CPP_MODELS[parakeet.MODEL_ID]
    large = wm.WHISPER_CPP_MODELS["large-v3"]
    remote = validate_remote_document({"version": 1, "whisper": {
        "large-v3": {**large, "public_url": "https://elsewhere.example/x.bin"}}})
    assert "public_url" not in remote["whisper"]["large-v3"]
    assert "public_url" not in sanitize_entry(info)
    kept = merge_section({parakeet.MODEL_ID: dict(info)},
                         {parakeet.MODEL_ID: sanitize_entry(info)})
    assert kept[parakeet.MODEL_ID]["public_url"] == info["public_url"] == info["url"]


# --- One run per dictation ----------------------------------------------------

def test_one_run_per_dictation_with_parakeet_options(install, monkeypatch, audio):
    licence(monkeypatch, *ULTRA)
    runs = Runs(monkeypatch, done(" Grüße aus Köln.\n"))
    backend = get_backend(install.config)
    assert backend.transcribe(audio) == "Grüße aus Köln."
    assert backend.transcribe(audio) == "Grüße aus Köln."
    assert len(runs.calls) == 2
    cmd, kwargs = runs.calls[0]
    assert cmd == [install.cli, "-m", install.model, "-f", audio, "-t", "5", "-np"]
    assert kwargs["encoding"] == "utf-8" and kwargs["errors"] == "replace"


def test_silence_is_empty_text(install, monkeypatch, audio):
    licence(monkeypatch, *ULTRA)
    Runs(monkeypatch, done("\n"))
    assert get_backend(install.config).transcribe(audio) == ""


def test_an_empty_recording_starts_nothing(install, monkeypatch, tmp_path):
    licence(monkeypatch, *ULTRA)
    runs = Runs(monkeypatch, done())
    empty = recording(tmp_path / "empty.wav", seconds=0)[0]
    assert get_backend(install.config).transcribe(empty) == ""
    assert runs.calls == []


def test_a_failure_reported_with_exit_0_is_an_error_not_silence(install, monkeypatch, audio):
    licence(monkeypatch, *ULTRA)
    runs = Runs(monkeypatch, done("", 0, "error: failed to process audio"))
    with pytest.raises(TranscriptionError, match="failed to process audio"):
        get_backend(install.config).transcribe(audio)
    assert len(runs.calls) == 2  # the processor was tried too


def test_a_bad_recording_does_not_move_parakeet_off_the_gpu(install, monkeypatch, audio):
    licence(monkeypatch, *ULTRA)
    runs = Runs(monkeypatch, done("", 0, "error: failed to read audio file 'say.wav'"))
    with pytest.raises(TranscriptionError, match="failed to read audio"):
        get_backend(install.config).transcribe(audio)
    assert len(runs.calls) == 1
    assert transcriber._CPU_FALLBACK_ACTIVE == {}


@pytest.mark.parametrize("failure", [
    done("", -11),
    done("", 1, "ggml_vulkan: device lost"),
    done("", 1, "error: failed to initialize parakeet context"),
    done("", 0, ""),
    subprocess.TimeoutExpired("parakeet-cli", 120),
])
def test_a_gpu_failure_falls_back_to_the_processor_and_remembers(
        install, monkeypatch, audio, failure):
    licence(monkeypatch, *ULTRA)
    runs = Runs(monkeypatch, failure, done("on the processor\n"))
    backend = get_backend(install.config)
    assert backend.transcribe(audio) == "on the processor"
    assert backend.transcribe(audio) == "on the processor"
    commands = [cmd for cmd, _ in runs.calls]
    assert "-ng" not in commands[0]
    assert len(commands) == 3 and "-ng" in commands[1] and "-ng" in commands[2]
    assert commands[1][0] == commands[2][0] == install.cli


def test_the_cpu_build_beside_it_is_used_when_there_is_one(install, monkeypatch, audio):
    program(install.bin / "parakeet-cli-cpu")
    licence(monkeypatch, *ULTRA)
    runs = Runs(monkeypatch, done("", -11), done())
    get_backend(install.config).transcribe(audio)
    assert runs.calls[1][0][0] == str(install.bin / "parakeet-cli-cpu")
    transcriber._CPU_FALLBACK_ACTIVE.clear()
    licence(monkeypatch, "large_models")
    get_backend(install.config).transcribe(audio)
    assert runs.calls[-1][0][0] == str(install.bin / "parakeet-cli-cpu")


def test_a_run_cut_short_by_the_callers_budget_marks_nothing(install, monkeypatch, audio):
    licence(monkeypatch, *ULTRA)
    Runs(monkeypatch, subprocess.TimeoutExpired("parakeet-cli", 5))
    with pytest.raises(TranscriptionError, match="budget"):
        get_backend(install.config).transcribe(audio, deadline=time.monotonic() + 5)
    assert transcriber._CPU_FALLBACK_ACTIVE == {}


def test_quit_and_a_retired_dictation_start_nothing(install, monkeypatch, audio):
    licence(monkeypatch, *ULTRA)
    runs = Runs(monkeypatch, done())
    backend = get_backend(install.config)
    monkeypatch.setattr(WhisperServerBackend, "_closed", True)
    with pytest.raises(TranscriptionError, match="shutting down"):
        backend.transcribe(audio)
    monkeypatch.setattr(WhisperServerBackend, "_closed", False)
    token = WhisperServerBackend.request_token()
    WhisperServerBackend.abandon_requests()
    with transcriber.dictation_requests(token), pytest.raises(RequestAbandoned):
        backend.transcribe(audio)
    assert runs.calls == []


def test_a_long_recording_is_heard_in_parts_by_one_run(install, monkeypatch, tmp_path):
    licence(monkeypatch, *ULTRA)
    long_audio, samples = recording(tmp_path / "long.wav", seconds=310, quiet_at=110)
    heard = {}

    def hear(cmd):
        heard["parts"] = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-f"]
        heard["seconds"], data = [], b""
        for part in heard["parts"]:
            with wave.open(part) as source:
                heard["seconds"].append(source.getnframes() / source.getframerate())
                data += source.readframes(source.getnframes())
        heard["audio"] = data
        return done("".join(f"part {i}\n" for i in range(len(heard["parts"]))))

    runs = Runs(monkeypatch, hear)
    assert get_backend(install.config).transcribe(long_audio) == "part 0 part 1 part 2"
    assert len(runs.calls) == 1
    assert max(heard["seconds"]) <= parakeet.PART_SECONDS
    assert 110 <= heard["seconds"][0] <= 111  # cut in the pause
    assert heard["audio"] == samples.tobytes()  # nothing lost or repeated
    assert not any(Path(part).exists() for part in heard["parts"])
    assert runs.calls[0][1]["timeout"] == 120 + 15 * transcriber.extra_windows(310)


def test_a_part_that_was_not_heard_fails_the_whole_recording(install, monkeypatch, tmp_path):
    licence(monkeypatch, "large_models")
    long_audio = recording(tmp_path / "long.wav", seconds=250)[0]
    Runs(monkeypatch, done("one\ntwo\n", 0, "error: failed to process audio"))
    with pytest.raises(TranscriptionError):
        get_backend(install.config).transcribe(long_audio)


@pytest.mark.parametrize("stdout,passed", [(b"\n", True), (b"", False)])
def test_the_gpu_re_test_passes_only_when_parakeet_heard_the_clip(
        install, monkeypatch, stdout, passed):
    licence(monkeypatch, *ULTRA)
    runs = Runs(monkeypatch, done(stdout))
    assert get_backend(install.config)._gpu_probe_succeeds() is passed
    cmd = runs.calls[0][0]
    assert cmd[:3] == [install.cli, "-m", install.model] and "--no-timestamps" not in cmd


def test_corrections_still_apply_and_no_word_list_reaches_parakeet(install, monkeypatch, audio):
    licence(monkeypatch, *ULTRA)
    runs = Runs(monkeypatch, done("Ask way finder now.\n"))
    config = dict(install.config, custom_vocabulary=["way finder"], output_tone="minimal",
                  vocabulary_replacements=[["way finder", "Wayfinder"]],
                  post_processing_enabled=False, prompt="Words.")
    assert transcriber.transcribe_with_config(audio, config) == "Ask Wayfinder now."
    assert len(runs.calls) == 1 and "--prompt" not in runs.calls[0][0]


# --- Routing -----------------------------------------------------------------

def resident_server(monkeypatch, install):
    program(install.bin / "whisper-server")
    server = MagicMock()
    server.poll.return_value = None
    monkeypatch.setattr(WhisperServerBackend, "_server_process", server)
    monkeypatch.setattr(WhisperServerBackend, "_server_lock", threading.Lock())
    monkeypatch.setattr(WhisperServerBackend, "_server_epoch", WhisperServerBackend._epoch)
    return server


def test_the_resident_whisper_server_is_stopped_and_warm_up_loads_nothing(install, monkeypatch):
    licence(monkeypatch, *ULTRA)
    install.config["whisper_server_mode"] = True
    resident_server(monkeypatch, install)
    runs = Runs(monkeypatch, done())
    spawned = Mock()
    monkeypatch.setattr(transcriber.subprocess, "Popen", spawned)
    assert isinstance(get_backend(install.config), ParakeetCppBackend)
    assert WhisperServerBackend._server_process is None
    assert transcriber.warm_up_transcription(install.config) is False
    assert runs.calls == [] and spawned.call_count == 0


def test_a_dictation_from_before_a_switch_leaves_the_new_server_alone(install, monkeypatch):
    licence(monkeypatch, *ULTRA)
    install.config[transcriber.LOAD_EPOCH_KEY] = WhisperServerBackend.load_epoch()
    WhisperServerBackend.supersede()
    server = resident_server(monkeypatch, install)
    get_backend(install.config)
    assert WhisperServerBackend._server_process is server


def test_without_parakeet_cli_an_installed_whisper_model_takes_over(install, monkeypatch):
    licence(monkeypatch, *ULTRA)
    (install.bin / "parakeet-cli").unlink()
    (install.models / TURBO).write_bytes(b"x")
    # No speed preset, so get_backend has not already copied the config.
    install.config["accuracy_mode"] = "custom"
    log = []
    monkeypatch.setattr(transcriber, "_gpu_event_logger", log.append)
    first, _second = get_backend(install.config), get_backend(install.config)
    assert type(first) is WhisperCppBackend and Path(first.model_path).name == TURBO
    assert len(log) == 1 and "parakeet-cli is missing" in log[0] and "Turbo Q5" in log[0]
    assert install.config["model_path"] == install.model  # the choice is kept


@pytest.mark.parametrize("language", ["de", "auto", "uk", "pt-BR"])
def test_its_own_languages_go_to_parakeet(install, monkeypatch, language):
    licence(monkeypatch, *ULTRA)
    install.config["language"] = language
    assert isinstance(get_backend(install.config), ParakeetCppBackend)


def test_another_language_uses_a_multilingual_whisper_or_says_why(install, monkeypatch, audio):
    licence(monkeypatch, *ULTRA)
    install.config["language"] = "ja"
    runs = Runs(monkeypatch, done())
    # Only the English Base is installed: nothing can hear Japanese.
    with pytest.raises(TranscriptionError, match="does not hear the language 'ja'"):
        get_backend(install.config).transcribe(audio)
    assert runs.calls == []
    (install.models / "ggml-small.bin").write_bytes(b"x")
    backend = get_backend(install.config)
    assert type(backend) is WhisperCppBackend
    assert Path(backend.model_path).name == "ggml-small.bin" and backend.language == "ja"


def test_a_graphics_card_folder_without_it_uses_the_processor_build(tmp_path, monkeypatch):
    monkeypatch.setattr(transcriber, "_speech_model_folders", lambda: [])
    cpu, gpu = tmp_path / "whisper", tmp_path / "whisper-vulkan"
    for path in (cpu / "whisper-cli.exe", cpu / "parakeet-cli.exe", gpu / "whisper-cli.exe"):
        program(path)
    backend, stand_in = transcriber._parakeet_or_stand_in(
        {"model_path": f"/m/{MODEL_FILE}"}, str(gpu / "whisper-cli.exe"), True,
        WhisperServerBackend.load_epoch())
    assert stand_in is None and backend.whisper_binary == str(cpu / "parakeet-cli.exe")
    program(gpu / "parakeet-cli.exe")
    backend, _ = transcriber._parakeet_or_stand_in(
        {"model_path": f"/m/{MODEL_FILE}"}, str(gpu / "whisper-cli.exe"), True,
        WhisperServerBackend.load_epoch())
    assert backend.whisper_binary == str(gpu / "parakeet-cli.exe")


# --- The app around it -------------------------------------------------------

def test_a_cpu_only_session_keeps_parakeet(monkeypatch):
    monkeypatch.setattr(wm, "IS_MACOS", False)
    monkeypatch.setattr(wm, "_resolve_whisper_model", lambda _n: Path("/m/ggml-base.en.bin"))
    monkeypatch.setattr(wm.WayfinderApp, "_raw_session_enabled", lambda _self: False)
    monkeypatch.setattr(wm.WayfinderApp, "_gamer_asr_config", lambda _self, cfg: cfg)
    app = SimpleNamespace(
        config={"model_path": f"/m/{MODEL_FILE}", "use_gpu": True, "language": "en"},
        _gpu_setup_failed=True, log=Mock())
    session = wm.WayfinderApp._asr_config_for_dictation_unstamped(app)
    assert session["use_gpu"] is False and session["model_path"] == f"/m/{MODEL_FILE}"
    app.config["model_path"] = f"/m/{TURBO}"
    session = wm.WayfinderApp._asr_config_for_dictation_unstamped(app)
    assert session["model_path"] == str(Path("/m/ggml-base.en.bin"))


def test_picking_parakeet_stops_the_last_server_at_once(monkeypatch):
    stopped = []
    monkeypatch.setattr(WhisperServerBackend, "shutdown", classmethod(
        lambda cls, before_epoch=None, terminal=False: stopped.append(before_epoch)))
    wm._release_server_for_parakeet("/m/ggml-base.en.bin")
    wm._release_server_for_parakeet(f"/m/{MODEL_FILE}")
    for thread in threading.enumerate():
        if thread.name == "wayfinder-server-release":
            thread.join(timeout=5)
    assert stopped == [WhisperServerBackend._epoch]


@pytest.mark.parametrize("method", ["_set_active_whisper_model", "_apply_model_from_tray"])
def test_both_ways_of_picking_a_model_release_the_server(monkeypatch, method):
    released = []
    monkeypatch.setattr(wm, "_release_server_for_parakeet", released.append)
    monkeypatch.setattr(wm, "save_config", Mock())
    monkeypatch.setattr(wm, "IS_MACOS", False)
    monkeypatch.setattr(wm, "_resolve_whisper_model", lambda name: Path("/m") / name)
    monkeypatch.setattr("wayfinder.license.transcription_model_allowed", lambda *_a: True)
    for name in ("_note_speech_model_pick", "_refresh_basic_settings"):
        monkeypatch.setattr(wm.WayfinderApp, name, lambda _self: None)
    monkeypatch.setattr(wm.WayfinderApp, "_defer_model_selection", lambda _self, _p: False)
    app = SimpleNamespace(config={}, log=Mock(), get_model_display=lambda: "x",
                          feature_gate=SimpleNamespace(has_feature=lambda _f: True))
    argument = f"/m/{MODEL_FILE}" if method == "_set_active_whisper_model" else parakeet.MODEL_ID
    getattr(wm.WayfinderApp, method)(app, argument)
    assert released == [str(Path("/m") / MODEL_FILE)]


def test_the_app_names_parakeet_and_lists_it_with_its_ratings(monkeypatch):
    path = f"/m/{MODEL_FILE}"
    app = SimpleNamespace(config={"model_path": path}, get_hotkey_display=lambda: "F9")
    assert wm.WayfinderApp.get_model_display(app) == "Parakeet v3"
    assert wm.WayfinderApp._dictate_setup_chip_text(app).startswith("parakeet v3 ")
    assert wm.format_model_tile_title("x", parakeet.MODEL_ID) == ("Parakeet v3", None)
    monkeypatch.setattr(wm, "_resolve_whisper_model",
                        lambda name: Path(path) if name == MODEL_FILE else None)
    [listed] = wm.WayfinderApp.get_available_models(app)
    assert (listed["name"], listed["model_id"]) == ("Parakeet v3", parakeet.MODEL_ID)
    assert (listed["speed_rating"], listed["accuracy_rating"]) == (4, 4)


def test_the_picker_note_carries_the_credit_and_the_custom_word_limit():
    plain, custom = parakeet.picker_note(False), parakeet.picker_note(True)
    for text in (plain, custom):
        assert "by NVIDIA, CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)" in text
        assert "quantized by ggml-org" in text and "\u2014" not in text
    assert "custom words" not in plain and "custom words" in custom
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "Parakeet TDT 0.6B v3" in readme
    assert "https://creativecommons.org/licenses/by/4.0/" in readme


def test_the_speed_test_does_not_hand_parakeet_to_whisper(monkeypatch, tmp_path):
    monkeypatch.setattr(wm, "_whisper_model_search_dirs", lambda: [])
    app = SimpleNamespace(config={"model_path": str(tmp_path / MODEL_FILE)}, log=Mock(),
                          feature_gate=SimpleNamespace(has_feature=lambda _f: True))
    wm.WayfinderApp._run_inline_benchmark(app)  # returns before touching the UI
    assert "speed test" in app.log.call_args[0][0]


def test_a_language_change_in_the_simple_view_keeps_parakeet():
    from queue import Queue

    from wayfinder.state import AppState
    from wayfinder.ui.basic_settings import BasicSettingsController

    asked = []
    downloader = SimpleNamespace(get_model_path=lambda model_id: asked.append(model_id))
    downloader.download_model = lambda *_a, **_k: None
    app = SimpleNamespace(
        config={"model_path": f"/m/{MODEL_FILE}", "language": "en", "processing_mode": "local"},
        app_state=AppState.IDLE, event_queue=Queue(),
        feature_gate=SimpleNamespace(has_feature=lambda _f: True))
    controller = BasicSettingsController(app, lambda: downloader, {})
    controller.choose_model("Multilingual", True)
    assert asked == [parakeet.MODEL_ID]


# --- Every download ships the program ----------------------------------------

def load(path: str):
    spec = importlib.util.spec_from_file_location(path.replace("/", "_"), REPO / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_package_ships_parakeet_cli():
    def text(path):
        return (REPO / path).read_text(encoding="utf-8")

    flatpak = text("flatpak/io.wayfindercollective.WayfinderAura.yml")
    assert "bin/parakeet-cli ${FLATPAK_DEST}/bin/parakeet-cli\n" in flatpak
    assert "bin/parakeet-cli ${FLATPAK_DEST}/bin/parakeet-cli-cpu\n" in flatpak
    appimage = text("scripts/build-appimage.sh")
    assert appimage.count("whisper-cli whisper-server parakeet-cli") == 4
    assert 'cp "$WHISPER_CPU_BUILD/bin/parakeet-cli" "$APPDIR/usr/bin/parakeet-cli-cpu"' in appimage
    mac = load("packaging/macos/build.py")
    assert "parakeet-cli" in mac.NATIVE_BINARIES and "parakeet-cli" not in mac.COREML_BINARIES
    assert "'parakeet-cli'" in text("wayfinder-aura-macos.spec")
    assert "parakeet-cli.exe" in load("packaging/windows/build.py").WHISPER_FILES
    assert '"parakeet.dll"' not in text("packaging/windows/wayfinder-aura-windows.spec")
    from wayfinder.core.setup import WHISPER_WINDOWS_BINARIES

    assert "parakeet-cli.exe" in WHISPER_WINDOWS_BINARIES
