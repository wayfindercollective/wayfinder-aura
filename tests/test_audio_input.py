"""Packaged microphone capture and recovery tests."""

import os
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest


def test_command_capture_stream_delivers_float_frames_and_closes():
    from wayfinder.utils.audio_input import CommandCaptureStream

    received = []
    all_frames_received = threading.Event()

    def callback(data, frames, _time, _status):
        received.append((data.copy(), frames))
        if sum(count for _block, count in received) >= 2048:
            all_frames_received.set()

    command = [
        sys.executable,
        "-c",
        (
            "import sys,time; "
            "sys.stdout.buffer.write(b'\\x00\\x00\\x80?' * 2048); "
            "sys.stdout.buffer.flush(); time.sleep(2)"
        ),
    ]
    stream = CommandCaptureStream(
        "test capture",
        command,
        os.environ.copy(),
        callback,
        channels=1,
        startup_timeout=1.0,
    )

    stream.start()
    assert stream.active
    assert all_frames_received.wait(1.0)
    stream.close()

    assert received
    assert sum(frames for _data, frames in received) == 2048
    assert np.allclose(np.concatenate([data for data, _frames in received]), 1.0)
    assert not stream.active


@pytest.mark.linux_only
@pytest.mark.parametrize(
    ("recorder", "asked", "microphone", "speaker"),
    [
        ("pw-record", "wpctl", '* media.class = "Audio/Source"', '* media.class = "Audio/Sink"'),
        ("parec", "pactl", "alsa_input.usb-headset", "alsa_output.hdmi.monitor"),
    ],
)
def test_capture_ends_when_the_desktop_swaps_a_lost_microphone_for_the_speakers(
    tmp_path, recorder, asked, microphone, speaker
):
    from wayfinder.utils.audio_input import CommandCaptureStream

    source = tmp_path / "source"
    for name, script in (
        (recorder, "while head -c 4096 /dev/zero; do sleep 0.05; done"),
        (asked, f"cat '{source}'"),
    ):
        (tmp_path / name).write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}")

    def stream_with(first_source):
        source.write_text(first_source, encoding="utf-8")
        stream = CommandCaptureStream(
            "test capture", [str(tmp_path / recorder)], env, MagicMock(), channels=1)
        stream.start()
        time.sleep(1.5)
        source.write_text(speaker, encoding="utf-8")
        return stream

    lost, on_purpose = stream_with(microphone), stream_with(speaker)
    try:
        time.sleep(2.0)
        assert not lost.active
        assert on_purpose.active
    finally:
        lost.close()
        on_purpose.close()


def test_command_capture_stream_stall_is_killable():
    from wayfinder.utils.audio_input import CommandCaptureStream, PackagedCaptureStalled

    stream = CommandCaptureStream(
        "stalled capture",
        [sys.executable, "-c", "import time; time.sleep(30)"],
        os.environ.copy(),
        MagicMock(),
        channels=1,
        startup_timeout=0.1,
    )
    started = time.monotonic()
    with pytest.raises(PackagedCaptureStalled, match="delivered no microphone frames"):
        stream.start()
    assert time.monotonic() - started < 2.0
    assert not stream.active


def test_saved_raw_alsa_name_maps_to_pipewire_source():
    from wayfinder.core.recorder import _pulse_source_for_preference

    sources = [{
        "name": "alsa_input.usb-Shure_Inc_Shure_MV7-00.mono-fallback",
        "description": "Shure MV7 Mono",
    }]
    with patch("wayfinder.core.recorder._pactl_input_sources", return_value=sources):
        result = _pulse_source_for_preference("Shure MV7: USB Audio (hw:3,0)")

    assert result == "alsa_input.usb-Shure_Inc_Shure_MV7-00.mono-fallback"


def test_warm_mic_prefers_killable_packaged_capture_over_portaudio():
    from wayfinder.core.recorder import WarmMic

    stream = MagicMock()
    stream.active = True
    stream.backend = "host PipeWire"
    sink = MagicMock()

    with (
        patch("wayfinder.core.recorder.should_use_packaged_capture", return_value=True),
        patch(
            "wayfinder.core.recorder._pulse_source_for_preference",
            return_value="shure-source",
        ),
        patch("wayfinder.core.recorder.open_packaged_capture", return_value=stream) as open_capture,
        patch("wayfinder.core.recorder.sd") as sounddevice,
    ):
        warm = WarmMic(device=4, preferred_name="Shure MV7")
        warm.acquire(sink)

    open_capture.assert_called_once_with(
        warm._callback, 16000, 1, source_name="shure-source"
    )
    sounddevice.InputStream.assert_not_called()
    assert warm.is_open


def test_stalled_packaged_capture_does_not_rescan_or_open_raw_alsa():
    from wayfinder.core.recorder import WarmMic
    from wayfinder.utils.audio_input import PackagedCaptureStalled

    with (
        patch("wayfinder.core.recorder.should_use_packaged_capture", return_value=True),
        patch("wayfinder.core.recorder._pulse_source_for_preference", return_value=None),
        patch(
            "wayfinder.core.recorder.open_packaged_capture",
            side_effect=PackagedCaptureStalled("desktop source stalled"),
        ),
        patch("wayfinder.core.recorder._pa_rescan") as rescan,
        patch("wayfinder.core.recorder.sd") as sounddevice,
    ):
        warm = WarmMic(device=4)
        with pytest.raises(PackagedCaptureStalled, match="desktop source stalled"):
            warm.acquire(MagicMock())

    rescan.assert_not_called()
    sounddevice.InputStream.assert_not_called()


@pytest.mark.parametrize(
    "saved_name",
    ["Shure MV7 Mono", None],
    ids=["manual-source", "auto-detect"],
)
def test_device_refresh_preserves_desktop_source_or_auto_mode(saved_name):
    import wayfinder_main

    warm_mic = MagicMock()
    app = SimpleNamespace(
        config={
            "audio_device_name": saved_name,
            "sample_rate": 16000,
            "audio_preprocessing": "light",
        },
        warm_mic=warm_mic,
    )
    recorder = object()
    with (
        patch.object(wayfinder_main, "resolve_audio_device", return_value=7),
        patch.object(wayfinder_main, "AudioRecorder", return_value=recorder),
    ):
        wayfinder_main.WayfinderApp.update_audio_device(app)

    assert app.config["audio_device_name"] is saved_name
    assert app._resolved_audio_device == 7
    warm_mic.set_device.assert_called_once_with(7, preferred_name=saved_name)
    assert app.recorder is recorder


@pytest.mark.skipif(sys.platform != "linux", reason="host pw-record is Linux only")
@pytest.mark.parametrize("usage, raw", [
    ("pw-record [options] [<file>|-]\\n  -a, --raw   RAW mode", ["--raw"]),   # newer
    ("pw-record [options] [<file>|-]", []),                                 # Ubuntu 24.04
    ("pw-record [options] <file>", None),                                   # Ubuntu 22.04
])
def test_pw_record_is_asked_only_for_what_it_knows(tmp_path, monkeypatch, usage, raw):
    """Ubuntu 24.04's pw-record exits on --raw, and that system has no parec and
    no PortAudio: the AppImage could not record there at all."""
    from wayfinder.utils import audio_input, hostexec
    from wayfinder.utils import platform as wayfinder_platform

    tool = tmp_path / "pw-record"
    tool.write_text(f"#!/bin/sh\nprintf '{usage}\\n'\n")
    tool.chmod(0o755)
    monkeypatch.setattr(hostexec, "host_env", lambda: {"PATH": f"{tmp_path}:/nowhere"})
    monkeypatch.setattr(wayfinder_platform, "get_wayfinder_appimage_dir", lambda: tmp_path)

    candidates = audio_input._capture_candidates(16000, 1, None)

    if raw is None:
        assert candidates == []
    else:
        [(_backend, command, _env)] = candidates
        assert command[1:-1] == [*raw, "--rate", "16000", "--channels", "1", "--format", "f32"]
