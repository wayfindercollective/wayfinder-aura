"""Parakeet v3: Ultra only, run by parakeet-cli, with a Whisper stand-in."""

from __future__ import annotations

import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import threading
import time
import wave
import zipfile
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest
import wayfinder_main as wm

from wayfinder import config as app_config
from wayfinder import models_cdn
from wayfinder.core import parakeet, setup, transcriber
from wayfinder.core.transcriber import (
    ParakeetCppBackend,
    RequestAbandoned,
    TranscriptionError,
    WhisperCppBackend,
    WhisperServerBackend,
    get_backend,
)
from wayfinder.utils.fs_security import cleanup_app_temp_dir, get_app_temp_dir

REPO = Path(__file__).resolve().parent.parent
MODEL_FILE = f"ggml-{parakeet.MODEL_ID}.bin"
TURBO = "ggml-large-v3-turbo-q5_0.bin"
ULTRA = ("large_models", "gpu_acceleration", "custom_vocabulary")


def licence(monkeypatch, *features):
    monkeypatch.setattr("wayfinder.license.FeatureGate.has_feature",
                        lambda self, feature: feature in features)


@pytest.fixture(autouse=True)
def fresh_engine_state(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))   # Aura's temp folder
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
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

def test_it_downloads_only_from_the_licensed_cdn():
    """Like every Ultra model: its public source is never handed to the app."""
    info = wm.WHISPER_CPP_MODELS[parakeet.MODEL_ID]
    assert info["requires_feature"] == "large_models"
    config = {"models_cdn_base": "https://cdn.example"}
    url = models_cdn.resolve_download_url(info, config=config)
    assert url == f"https://cdn.example/v1/objects/whisper/{info['filename']}"
    headers = models_cdn.download_auth_headers(
        info, bearer_token="token", download_url=url, config=config)
    assert headers["Authorization"] == "Bearer token"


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


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for parakeet-cli")
def test_a_hung_graphics_card_costs_one_wait_and_no_dictation(install, monkeypatch, audio):
    licence(monkeypatch, *ULTRA)
    calls = install.bin / "calls.log"
    (install.bin / "parakeet-cli").write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{calls}"\n'
        'case " $* " in *" -ng "*) echo "cpu words";; *) exec sleep 30;; esac\n')
    # The app's 120 s timer and the GPU's 45 s limit, scaled down.
    monkeypatch.setattr(ParakeetCppBackend, "GPU_ATTEMPT_LIMIT", 3.0)
    install.config["timeout"] = 8
    backend = get_backend(install.config)

    def dictate():
        app_timer = threading.Timer(6, WhisperServerBackend.abandon_requests)
        app_timer.start()
        try:
            with transcriber.dictation_requests(WhisperServerBackend.request_token()):
                return backend.transcribe(audio)
        finally:
            app_timer.cancel()

    assert dictate() == "cpu words"
    assert dictate() == "cpu words"
    on_processor = [run.split()[-1] == "-ng" for run in calls.read_text().splitlines()]
    assert on_processor == [False, True, True]


@pytest.mark.parametrize("seconds", [5, 29, 100, 600])
def test_the_gpu_attempt_gives_up_a_minute_before_the_apps_timer(
        install, monkeypatch, tmp_path, seconds):
    licence(monkeypatch, *ULTRA)
    long_audio = recording(tmp_path / "r.wav", seconds=seconds)[0]
    runs = Runs(monkeypatch, subprocess.TimeoutExpired("parakeet-cli", 1),
                lambda cmd: done("x\n" * cmd.count("-f")))
    delays = []
    app = SimpleNamespace(
        config={}, session_generation=0, chunked_recorder=None,
        recorder=SimpleNamespace(get_duration=lambda: seconds),
        after=lambda ms, _fn: delays.append(ms / 1000), _cancel_processing_watchdog=lambda: None)
    app._processing_extra_s = wm.WayfinderApp._long_audio_extra_s(app)
    wm.WayfinderApp._start_processing_watchdog(app)
    get_backend(install.config).transcribe(long_audio)
    gpu, cpu = [kwargs["timeout"] for _cmd, kwargs in runs.calls]
    assert gpu <= delays[0] - 60
    assert cpu == 120 + 15 * transcriber.extra_windows(seconds)


def test_a_graphics_card_run_that_used_its_whole_limit_falls_back(install, monkeypatch, audio):
    licence(monkeypatch, *ULTRA)
    hung = subprocess.TimeoutExpired("parakeet-cli", 45)
    hung.execution_budget = 44.9   # what run_tracked records: it had all 45 s
    Runs(monkeypatch, hung, done("on the processor\n"))
    assert get_backend(install.config).transcribe(audio) == "on the processor"


def slow_start(ate):
    """A program start (a virus scan) that used up *ate* of its 45 s."""
    if ate == "all":
        return transcriber.HelperNotStarted("parakeet-cli", 45)
    late = subprocess.TimeoutExpired("parakeet-cli", 45)
    late.execution_budget = 20.0
    return late


@pytest.mark.parametrize("ate", ["part", "all"])
def test_a_slow_program_start_goes_to_the_processor_and_blames_no_card(
        install, monkeypatch, audio, ate):
    licence(monkeypatch, *ULTRA)
    runs = Runs(monkeypatch, slow_start(ate), done("on the processor\n"))
    assert get_backend(install.config).transcribe(audio) == "on the processor"
    assert [cmd[-1] == "-ng" for cmd, _kwargs in runs.calls] == [False, True]
    assert transcriber._CPU_FALLBACK_ACTIVE == {}


@pytest.mark.parametrize("ate", ["part", "all"])
@pytest.mark.parametrize("deadline_in,attempts", [(600, 1), (None, 2)],
                         ids=["the caller has a deadline", "the processor starts slowly too"])
def test_a_slow_program_start_with_nothing_left_to_try_is_an_error(
        install, monkeypatch, audio, ate, deadline_in, attempts):
    licence(monkeypatch, *ULTRA)
    runs = Runs(monkeypatch, slow_start(ate))
    deadline = None if deadline_in is None else time.monotonic() + deadline_in
    with pytest.raises(TranscriptionError, match="budget"):
        get_backend(install.config).transcribe(audio, deadline=deadline)
    assert len(runs.calls) == attempts
    assert transcriber._CPU_FALLBACK_ACTIVE == {}


@pytest.mark.parametrize("ate", ["part", "all"])
def test_a_dictation_retired_during_a_slow_start_runs_nothing_more(
        install, monkeypatch, audio, ate):
    licence(monkeypatch, *ULTRA)

    def retired(_cmd):
        WhisperServerBackend.abandon_requests()
        return slow_start(ate)
    runs = Runs(monkeypatch, retired, done())
    with pytest.raises(transcriber.RequestAbandoned):
        get_backend(install.config).transcribe(audio)
    assert len(runs.calls) == 1


def whisper_cli_backend(install, use_gpu=True):
    return WhisperCppBackend(
        whisper_binary=install.config["whisper_binary"],
        model_path=str(install.models / "ggml-base.en.bin"), use_gpu=use_gpu)


def whisper_runs(monkeypatch, *results):
    """Runs that answers whisper-cli's --help probe apart from its two attempts."""
    answers, heard = list(results), []

    def answer(cmd):
        if "--help" in cmd:
            return done("")
        heard.append(cmd)
        return answers.pop(0)

    return Runs(monkeypatch, answer), heard


def test_whisper_keeps_its_full_limit_on_the_graphics_card(install, monkeypatch, audio):
    program(install.bin / "whisper-cli-cpu")
    runs, heard = whisper_runs(
        monkeypatch, subprocess.TimeoutExpired("whisper-cli", 120), done("ok\n"))
    assert whisper_cli_backend(install).transcribe(audio) == "ok"
    assert [kwargs["timeout"] for cmd, kwargs in runs.calls if cmd in heard] == [120, 120]


def test_whisper_still_falls_back_on_a_vulkan_error(install, monkeypatch, audio):
    program(install.bin / "whisper-cli-cpu")
    _runs, heard = whisper_runs(
        monkeypatch, done("", 1, "ggml_vulkan: device lost"), done("on the processor\n"))
    assert whisper_cli_backend(install).transcribe(audio) == "on the processor"
    assert heard[1][0] == str(install.bin / "whisper-cli-cpu")


@pytest.mark.parametrize("missing,message", [
    ("binary", "whisper.cpp binary not found"),
    ("model", "Model file not found"),
    ("audio", "Audio file not found"),
])
def test_whisper_still_checks_its_files_before_running(
        install, monkeypatch, audio, missing, message):
    backend = whisper_cli_backend(install)
    Path({"binary": backend.whisper_binary, "model": backend.model_path,
          "audio": audio}[missing]).unlink()
    runs = Runs(monkeypatch, done())
    with pytest.raises(TranscriptionError, match=message):
        backend.transcribe(audio)
    assert runs.calls == []


def test_a_missing_program_is_named_parakeet(install, monkeypatch, audio):
    licence(monkeypatch, *ULTRA)
    backend = get_backend(install.config)
    Runs(monkeypatch, FileNotFoundError())
    with pytest.raises(TranscriptionError, match="Could not execute parakeet.cpp"):
        backend.transcribe(audio)
    Path(install.cli).unlink()
    with pytest.raises(TranscriptionError, match="parakeet.cpp binary not found"):
        backend.transcribe(audio)


def test_after_a_fallback_the_graphics_card_is_tested_and_taken_back(install, monkeypatch, audio):
    licence(monkeypatch, *ULTRA)
    healed = []

    def answer(cmd):
        if "-ng" in cmd:
            return done("processor\n")
        if not healed:
            return done("", -11)
        return done("card\n" if cmd[cmd.index("-f") + 1] == audio else b"\n")

    Runs(monkeypatch, answer)
    backend = get_backend(install.config)
    assert backend.transcribe(audio) == "processor"
    healed.append(True)
    transcriber._gpu_retry_state[install.cli]["next_retry"] = 0
    assert backend.transcribe(audio) == "processor"   # the test runs off to the side
    for thread in threading.enumerate():
        if thread.name == "wayfinder-gpu-probe":
            thread.join(timeout=10)
    assert backend.transcribe(audio) == "card"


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
    assert runs.calls[0][1]["timeout"] == 45 + 15 * transcriber.extra_windows(310)


def test_a_part_that_was_not_heard_fails_the_whole_recording(install, monkeypatch, tmp_path):
    licence(monkeypatch, "large_models")
    long_audio = recording(tmp_path / "long.wav", seconds=250)[0]
    Runs(monkeypatch, done("one\ntwo\n", 0, "error: failed to process audio"))
    with pytest.raises(TranscriptionError):
        get_backend(install.config).transcribe(long_audio)


def test_a_dictation_retired_while_its_parts_are_cut_starts_nothing(
        install, monkeypatch, tmp_path):
    licence(monkeypatch, *ULTRA)
    long_audio = recording(tmp_path / "long.wav", seconds=250)[0]
    cut = parakeet._write_parts

    def cut_then_reset(*args):
        parts = cut(*args)
        WhisperServerBackend.abandon_requests()
        return parts

    monkeypatch.setattr(parakeet, "_write_parts", cut_then_reset)
    runs = Runs(monkeypatch, done())
    token = WhisperServerBackend.request_token()
    with transcriber.dictation_requests(token), pytest.raises(RequestAbandoned):
        get_backend(install.config).transcribe(long_audio)
    assert runs.calls == []
    assert list(get_app_temp_dir().iterdir()) == []


HOLD_THE_PARTS = """
import sys, time
from wayfinder.core import parakeet
with parakeet.recording_parts(sys.argv[1], 250.0) as parts:
    print(*parts, "ready", sep="\\n", flush=True)
    time.sleep(60)
"""


def test_parts_left_by_a_killed_run_go_at_the_next_start(tmp_path):
    long_audio = recording(tmp_path / "long.wav", seconds=250)[0]
    child = subprocess.Popen(
        [sys.executable, "-c", HOLD_THE_PARTS, long_audio], stdout=subprocess.PIPE, text=True,
        env=dict(os.environ, PYTHONPATH=str(REPO / "src")))
    try:
        parts = []
        for line in child.stdout:
            if line.strip() == "ready":
                break
            parts.append(Path(line.strip()))
    finally:
        child.kill()
        child.wait()
    assert len(parts) > 1 and all(part.is_file() for part in parts)
    assert {part.parent for part in parts} == {get_app_temp_dir()}
    cleanup_app_temp_dir()   # what Aura runs as it starts
    assert not any(part.exists() for part in parts)


@pytest.mark.parametrize("fails", ["the second part", "the temp folder"])
def test_a_full_disk_hands_over_the_whole_recording(install, monkeypatch, tmp_path, fails):
    licence(monkeypatch, *ULTRA)
    long_audio = recording(tmp_path / "long.wav", seconds=250)[0]
    full = OSError(28, "No space left on device")
    if fails == "the temp folder":
        monkeypatch.setattr("wayfinder.utils.fs_security.get_app_temp_dir", Mock(side_effect=full))
    else:
        make, made = tempfile.mkstemp, []

        def mkstemp(**kwargs):
            if made:
                raise full
            made.append(make(**kwargs))
            return made[-1]

        monkeypatch.setattr(tempfile, "mkstemp", mkstemp)
    left_while_heard = []
    runs = Runs(monkeypatch, lambda _cmd: left_while_heard.extend(
        get_app_temp_dir().iterdir()) or done("all of it\n"))
    assert get_backend(install.config).transcribe(long_audio) == "all of it"
    cmd = runs.calls[0][0]
    assert [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-f"] == [long_audio]
    assert left_while_heard == []   # the half-written parts free their space first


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


def test_a_whisper_model_still_loading_is_cancelled_not_waited_for(install, monkeypatch):
    """A stand-in loads for a language Parakeet does not hear; then the language changes."""
    licence(monkeypatch, *ULTRA)
    monkeypatch.setattr(WhisperServerBackend, "_server_lock", threading.Lock())
    epoch, loading = WhisperServerBackend.load_epoch(), threading.Event()

    def load():
        with WhisperServerBackend._server_lock:
            loading.set()
            give_up = time.monotonic() + 5
            while WhisperServerBackend.load_epoch() == epoch and time.monotonic() < give_up:
                time.sleep(0.01)

    loader = threading.Thread(target=load)
    loader.start()
    assert loading.wait(timeout=5)
    started = time.monotonic()
    assert isinstance(get_backend(install.config), ParakeetCppBackend)
    assert time.monotonic() - started < 2
    loader.join()


def test_a_switch_landing_as_parakeet_is_set_up_keeps_the_new_server(install, monkeypatch):
    licence(monkeypatch, *ULTRA)
    stop = WhisperServerBackend.__dict__["shutdown"].__func__
    servers = []

    def switch_then_stop(cls, before_epoch=None, *, terminal=False):
        cls.supersede()   # the user picks another model just now
        servers.append(resident_server(monkeypatch, install))
        stop(cls, before_epoch, terminal=terminal)

    monkeypatch.setattr(WhisperServerBackend, "shutdown", classmethod(switch_then_stop))
    get_backend(install.config)
    assert len(servers) == 1 and WhisperServerBackend._server_process is servers[0]


def remove_in_model_settings(monkeypatch, app, model_id):
    """Press Remove twice on *model_id* in the Whisper Models panel."""
    downloader = MagicMock()
    downloader.is_installed.side_effect = lambda other: other == model_id
    downloader.has_only_partial.return_value = False
    downloader.delete_model.return_value = {"ok": True, "removed": [model_id]}
    toolkit = MagicMock()
    monkeypatch.setattr(wm, "ModelDownloader", lambda: downloader)
    monkeypatch.setattr(wm, "ctk", toolkit)
    app._settings_loader = app._basic_settings_view = None
    wm.WayfinderApp.open_model_settings(app)
    app._show_inline_panel.call_args[0][2](MagicMock(), lambda: None)

    def commands():
        return [call.kwargs["command"]
                for call in toolkit.CTkButton.return_value.configure.call_args_list
                if "command" in call.kwargs]

    next(c for c in commands() if c.__name__ == "show_download")()
    next(c for c in commands() if c.__name__ == "_arm_remove")()
    downloader.delete_model.assert_called_once_with(model_id)


def switch_in_app(monkeypatch, install, site, target):
    """Make *target* the model the way the app does it at *site*."""
    monkeypatch.setattr(wm, "IS_MACOS", False)
    monkeypatch.setattr(wm, "IS_WINDOWS", False)
    monkeypatch.setattr(wm, "save_config", Mock())
    monkeypatch.setattr(
        wm, "_resolve_whisper_model",
        lambda name: install.models / name if (install.models / name).is_file() else None)
    for name in ("_note_speech_model_pick", "_refresh_basic_settings", "_on_speech_model_removed"):
        monkeypatch.setattr(wm.WayfinderApp, name, lambda *_args: None)
    monkeypatch.setattr(wm.WayfinderApp, "_defer_model_selection", lambda *_args: False)
    app = MagicMock()
    app.config = dict(install.config)

    def model_id(path):
        return Path(path).name[len("ggml-"):-len(".bin")]

    if site == "picker":
        wm.WayfinderApp._set_active_whisper_model(app, target)
    elif site == "tray":
        wm.WayfinderApp._apply_model_from_tray(app, model_id(target))
    elif site == "download finished":
        app._pending_welcome_after_model = False
        wm.WayfinderApp._on_whisper_model_ready(app, target)
    else:   # the model in use is removed, and *target* is the one left
        remove_in_model_settings(monkeypatch, app, model_id(app.config["model_path"]))
    for thread in threading.enumerate():
        if thread.name == "wayfinder-server-release":
            thread.join(timeout=5)
    assert app.config["model_path"] == target
    return app


SITES = ["picker", "tray", "download finished", "model removed"]


@pytest.mark.parametrize("site", SITES)
def test_picking_parakeet_stops_the_old_server_and_cancels_its_warm_up(install, monkeypatch, site):
    licence(monkeypatch, *ULTRA)
    (install.models / "ggml-base.en.bin").unlink()
    turbo = install.models / TURBO
    turbo.write_bytes(b"x")
    install.config.update(model_path=str(turbo), whisper_server_mode=True)
    resident_server(monkeypatch, install)
    warm_up = dict(install.config, **wm._server_load_epochs())
    switch_in_app(monkeypatch, install, site, install.model)
    assert WhisperServerBackend._server_process is None
    spawned = Mock(side_effect=OSError("not in a test"))
    monkeypatch.setattr(transcriber.subprocess, "Popen", spawned)
    transcriber.warm_up_transcription(warm_up)   # queued before the switch
    assert spawned.call_count == 0


@pytest.mark.parametrize("site", SITES)
def test_a_late_parakeet_warm_up_leaves_the_new_models_server(install, monkeypatch, site):
    licence(monkeypatch, *ULTRA)
    (install.models / "ggml-base.en.bin").unlink()
    turbo = install.models / TURBO
    turbo.write_bytes(b"x")
    install.config["whisper_server_mode"] = True
    warm_up = dict(install.config, **wm._server_load_epochs())
    switch_in_app(monkeypatch, install, site, str(turbo))
    server, epoch = resident_server(monkeypatch, install), WhisperServerBackend.load_epoch()
    transcriber.warm_up_transcription(warm_up)
    assert WhisperServerBackend._server_process is server
    assert WhisperServerBackend.load_epoch() == epoch   # nor is one still loading cancelled


def test_a_switch_between_whisper_models_moves_no_epoch(install, monkeypatch):
    licence(monkeypatch, *ULTRA)
    turbo = install.models / TURBO
    turbo.write_bytes(b"x")
    install.config["model_path"] = str(turbo)
    epoch = WhisperServerBackend.load_epoch()
    switch_in_app(monkeypatch, install, "picker", str(install.models / "ggml-base.en.bin"))
    assert WhisperServerBackend.load_epoch() == epoch


# --- finding 5 ---------------------------------------------------------------

@pytest.mark.parametrize("use_gpu,installed,chosen", [
    (False, [TURBO, "ggml-small.en.bin", "ggml-base.en.bin"], "ggml-small.en.bin"),
    (False, [TURBO, "ggml-base.en.bin"], "ggml-base.en.bin"),
    (False, [TURBO], TURBO),
    (True, [TURBO, "ggml-small.en.bin", "ggml-base.en.bin"], TURBO),
])
def test_the_stand_in_suits_the_processor_or_the_graphics_card(
        install, monkeypatch, use_gpu, installed, chosen):
    licence(monkeypatch, *ULTRA)
    (install.bin / "parakeet-cli").unlink()
    (install.models / "ggml-base.en.bin").unlink()
    for name in installed:
        (install.models / name).write_bytes(b"x")
    install.config["use_gpu"] = use_gpu
    assert Path(get_backend(install.config).model_path).name == chosen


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


def test_the_speed_test_times_the_stand_in_never_parakeet(install, monkeypatch, tmp_path):
    from wayfinder.core import whisper_timings

    workers, ticks, runs = [], [], []

    class DeferredThread:
        def __init__(self, target, **_kwargs):
            workers.append(target)

        def start(self):
            pass

    def after(ms, fn=None, *args):
        if fn is not None:
            (fn(*args) if ms == 0 else ticks.append(fn))
        return "tick"

    def measure(argv, *_args, **_kwargs):
        runs.append(argv)
        return SimpleNamespace(ok=True, seconds=1.0, load_seconds=0.5, wall_seconds=1.5,
                               returncode=0, stderr_tail="", timing_source="steady",
                               warmed_ok=True)

    monkeypatch.setattr(wm, "IS_MACOS", True)   # no Linux device probe
    monkeypatch.setattr(wm, "IS_WINDOWS", False)
    monkeypatch.setattr(wm.threading, "Thread", DeferredThread)
    monkeypatch.setattr(wm, "save_config", Mock())
    monkeypatch.setattr(wm, "_resolve_whisper_model", lambda name: install.models / name)
    monkeypatch.setattr(wm.BenchmarkRunner, "_find_whisper_binary", lambda self: "/b/whisper-cli")
    monkeypatch.setattr(wm.BenchmarkRunner, "_find_whisper_cpu_binary", lambda self: None)
    monkeypatch.setattr(wm.BenchmarkRunner, "run_postprocessing_benchmarks",
                        lambda self, config, progress_phase=None: {})
    monkeypatch.setattr(whisper_timings, "measure_transcription", measure)
    monkeypatch.setattr("wayfinder.utils.platform.get_cache_dir", lambda: tmp_path)
    app = SimpleNamespace(
        config={"model_path": install.model, "use_gpu": True, "benchmark_results": {},
                "benchmark_fastest_processor": "cpu"},
        feature_gate=SimpleNamespace(has_feature=lambda _f: True),
        log=Mock(), after=after, after_cancel=lambda _tick: None,
        benchmark_test_btn=Mock(), benchmark_status_label=Mock(), benchmark_progress=Mock(),
        _tick_benchmark_bar=lambda: None, _update_benchmark_results_display=Mock(),
        _refresh_benchmark_tooltips=Mock())
    wm.WayfinderApp._run_inline_benchmark(app)
    workers[0]()
    while ticks:
        ticks.pop(0)()
    base = str(install.models / "ggml-base.en.bin")
    assert runs and all(argv[argv.index("-m") + 1] == base for argv in runs)


def test_the_warm_up_claims_no_loaded_model_for_parakeet(install, monkeypatch):
    licence(monkeypatch, *ULTRA)
    monkeypatch.setattr(wm, "IS_MACOS", False)
    monkeypatch.setattr(wm, "IS_WINDOWS", False)
    monkeypatch.setattr(wm.WayfinderApp, "_gpu_device_ready_for_warm_up", lambda *_args: True)
    monkeypatch.setattr("wayfinder.core.postprocessor.warm_up_postprocessing", lambda _c: None)
    app = SimpleNamespace(config=dict(install.config, whisper_server_mode=True), log=Mock(),
                          _portal_typing_in_play=lambda: True)
    wm.WayfinderApp._warm_up_transcription(app)
    for thread in threading.enumerate():
        if thread.name == "wayfinder-model-warmup":
            thread.join(timeout=10)
    assert app.log.call_args_list == []


@pytest.mark.parametrize("model,waits,heard", [
    (MODEL_FILE, False, [""]),
    ("ggml-base.en.bin", True, ["context", ""]),
])
def test_a_parakeet_chunk_neither_waits_for_context_nor_is_heard_twice(
        install, monkeypatch, model, waits, heard):
    licence(monkeypatch, *ULTRA)
    install.config["model_path"] = str(install.models / model)
    monkeypatch.setattr(wm.WayfinderApp, "_asr_config_for_dictation",
                        lambda _self: dict(install.config))
    monkeypatch.setattr(wm.WayfinderApp, "_raw_session_enabled", lambda _self: False)
    monkeypatch.setattr(wm, "analyze_wav_speech_activity", lambda _path: None)
    monkeypatch.setattr(wm, "get_wav_duration_seconds", lambda _path: 30.0)
    contexts, store, slept = [], [], []
    monkeypatch.setattr(wm, "transcribe_with_config",
                        lambda *_a, **kw: contexts.append(kw["context"]) or "three short words")

    def the_earlier_chunk_finishes(_seconds):
        slept.append(True)
        store.append("the earlier chunk ended with these last few words")

    monkeypatch.setattr(wm.time, "sleep", the_earlier_chunk_finishes)
    app = SimpleNamespace(chunk_transcription_lock=threading.Lock(), session_generation=0,
                          event_queue=Queue(), log=Mock())
    wm.WayfinderApp._transcribe_chunk(app, "chunk.wav", 1, None, store)
    assert bool(slept) is waits
    assert [bool(c) for c in contexts] == [bool(c) for c in heard]
    assert store[1] == "three short words"


def test_a_stand_ins_chunks_keep_their_context(install, monkeypatch):
    """Heard by Whisper instead: another language, no licence, no program."""
    licence(monkeypatch, *ULTRA)
    assert transcriber.heard_by_parakeet(install.config)
    assert not transcriber.heard_by_parakeet({**install.config, "language": "ja"})
    assert not transcriber.heard_by_parakeet(
        {**install.config, "transcription_backend": "groq_whisper"})
    licence(monkeypatch)
    assert not transcriber.heard_by_parakeet(install.config)
    licence(monkeypatch, *ULTRA)
    (install.bin / "parakeet-cli").unlink()
    assert not transcriber.heard_by_parakeet(install.config)


@pytest.mark.parametrize("engine", ["whisper.cpp", "parakeet.cpp"])
def test_the_old_processor_advice_covers_both_engines(monkeypatch, engine):
    monkeypatch.setattr(wm, "IS_FLATPAK", True)
    monkeypatch.setattr(wm, "processor_problem", lambda: "This processor is too old.")
    app = SimpleNamespace(config={"transcription_backend": "whisper_cpp"})
    message = f"Transcription: {engine} failed: illegal instruction"
    assert wm.WayfinderApp._error_guidance(app, message) == "This processor is too old."


@pytest.mark.parametrize("installed,succeeds", [
    (("whisper-cli.exe", "whisper-server.exe"), True),
    (("whisper-cli.exe",), False),
    ((), False),
])
@pytest.mark.parametrize("network", [
    Mock(side_effect=OSError("offline")),
    Mock(return_value=SimpleNamespace(raise_for_status=lambda: None, content=b"<html>sign in")),
], ids=["offline", "sign-in page"])
def test_windows_setup_offline_keeps_a_working_whisper(
        monkeypatch, tmp_path, installed, succeeds, network):
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
    for name in installed:
        program(tmp_path / "whisper.cpp" / "build" / "bin" / name)
    monkeypatch.setattr("requests.get", network)
    finished, result = threading.Event(), []
    setup._download_whisper_binary_windows(
        lambda _message: None, lambda *args: (result.extend(args), finished.set()))
    assert finished.wait(timeout=10) and result[0] is succeeds


def windows_update(monkeypatch, tmp_path):
    """An install from before Parakeet, and run() to add parakeet-cli to it."""
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
    folder = tmp_path / "whisper.cpp" / "build" / "bin"
    names = ("whisper-cli.exe", "whisper-server.exe")
    for name in names:
        program(folder / name)
    before = {name: (folder / name).read_bytes() for name in names}
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        for name in (*names, "parakeet-cli.exe"):
            archive.writestr(f"Release/{name}", b"newer")
    monkeypatch.setattr("requests.get", Mock(return_value=SimpleNamespace(
        raise_for_status=lambda: None, content=packed.getvalue())))

    def run():
        finished, result, messages = threading.Event(), [], []
        setup._download_whisper_binary_windows(
            messages.append, lambda *args: (result.extend(args), finished.set()))
        assert finished.wait(timeout=10) and result[0] is True
        return messages[-1], {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    return SimpleNamespace(run=run, folder=folder, before=before,
                           after=dict.fromkeys((*names, "parakeet-cli.exe"), b"newer"))


def test_windows_setup_adds_parakeet(monkeypatch, tmp_path):
    update = windows_update(monkeypatch, tmp_path)
    message, files = update.run()
    assert "installed at" in message and files == update.after
    assert not [path for path in update.folder.iterdir() if path.is_dir()]


# Moves 1 to 5: parakeet-cli goes in, then each old Whisper program steps aside
# and its new one goes in.
@pytest.mark.parametrize("fails", ["no folder", "disk full", 1, 2, 3, 4, 5])
def test_a_failed_windows_update_leaves_the_installed_whisper_whole(monkeypatch, tmp_path, fails):
    update = windows_update(monkeypatch, tmp_path)
    full = Mock(side_effect=OSError(28, "disk full"))
    if fails == "no folder":
        monkeypatch.setattr(setup.tempfile, "TemporaryDirectory", full)
    elif fails == "disk full":
        monkeypatch.setattr(setup.shutil, "copyfileobj", full)
    else:
        move, moves = setup._move, []

        def one_fails(source, target):
            moves.append(target)
            if len(moves) == fails:
                raise OSError(5, "in use")
            move(source, target)
        monkeypatch.setattr(setup, "_move", one_fails)
    message, files = update.run()
    assert "keeping the installed one" in message and files == update.before


def test_a_windows_update_works_while_auras_own_server_runs(monkeypatch, tmp_path):
    """Windows refuses to overwrite or delete a running program, not to move it."""
    update = windows_update(monkeypatch, tmp_path)
    replace, unlink = os.replace, os.unlink
    running = (update.folder / "whisper-server.exe").stat().st_ino

    def refuse(path):
        if os.path.exists(path) and os.stat(path).st_ino == running:
            raise PermissionError(13, "in use")

    def guarded_replace(source, target):
        refuse(target)
        replace(source, target)

    def guarded_unlink(path, *, dir_fd=None):
        if os.stat(path, dir_fd=dir_fd).st_ino == running:
            raise PermissionError(13, "in use")
        unlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "replace", guarded_replace)
    monkeypatch.setattr(os, "unlink", guarded_unlink)
    message, files = update.run()
    assert "installed at" in message and files == update.after


@pytest.mark.parametrize("platform,refusals,waits", [("win32", 2, 2), ("win32", 9, 3), ("linux", 9, 0)])
def test_a_file_held_by_a_virus_scan_is_tried_again_on_windows(
        monkeypatch, tmp_path, platform, refusals, waits):
    replace, slept = Mock(side_effect=[PermissionError(13, "in use")] * refusals + [None]), []
    monkeypatch.setattr(setup, "os", SimpleNamespace(replace=replace))
    monkeypatch.setattr(setup, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(setup, "time", SimpleNamespace(sleep=slept.append))
    if refusals > waits:
        with pytest.raises(PermissionError):
            setup._move(tmp_path / "a", tmp_path / "b")
    else:
        setup._move(tmp_path / "a", tmp_path / "b")
    assert len(slept) == waits


def test_the_download_is_checked_against_the_published_file():
    info = wm.WHISPER_CPP_MODELS[parakeet.MODEL_ID]
    assert info["sha256"] == "4d64e9e96c2792186d072fde0034df0ad670cf680a2f53069052ead827fd600e"
    assert info["size_bytes"] == 668757119


def test_a_language_change_in_the_simple_view_keeps_parakeet():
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
