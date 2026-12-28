"""split_wav_at_pause: cut a chunk in two at a pause near its middle, so a
chunk Whisper heard as one word can be heard again in halves (28 Dec 2026)."""
import wave
from pathlib import Path

import numpy as np

from wayfinder.core.recorder import split_wav_at_pause

RATE = 16000


def _write(path: Path, samples: np.ndarray, channels: int = 1) -> Path:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return path


def _talk_with_pause(seconds: float, pause: tuple[float, float]) -> np.ndarray:
    rng = np.random.default_rng(7)
    audio = rng.uniform(-0.3, 0.3, int(seconds * RATE)).astype(np.float32)
    audio[int(pause[0] * RATE): int(pause[1] * RATE)] = 0.0
    return audio


def _frames(path: str) -> int:
    with wave.open(path, "rb") as wav_file:
        return wav_file.getnframes()


def test_the_cut_lands_in_the_pause_near_the_middle(tmp_path):
    chunk = _write(tmp_path / "chunk.wav", _talk_with_pause(30.0, (14.2, 14.8)))

    first, second = split_wav_at_pause(chunk)

    assert Path(first).name == "chunk.half-a.wav"
    assert Path(second).name == "chunk.half-b.wav"
    cut = _frames(first)
    assert 14.2 * RATE <= cut <= 14.8 * RATE
    assert _frames(first) + _frames(second) == 30 * RATE


def test_a_pause_outside_the_middle_third_is_not_used(tmp_path):
    # A cut at 3 s would leave one half nearly empty; the middle third wins.
    chunk = _write(tmp_path / "chunk.wav", _talk_with_pause(30.0, (2.5, 3.5)))

    first, _second = split_wav_at_pause(chunk)

    assert 10 * RATE <= _frames(first) <= 20 * RATE


def test_stereo_halves_keep_every_channel(tmp_path):
    mono = _talk_with_pause(12.0, (5.8, 6.2))
    stereo = np.repeat(mono, 2)
    chunk = _write(tmp_path / "chunk.wav", stereo, channels=2)

    first, second = split_wav_at_pause(chunk)

    with wave.open(first, "rb") as half:
        assert half.getnchannels() == 2
    assert _frames(first) + _frames(second) == 12 * RATE


def test_too_short_or_unreadable_audio_is_not_split(tmp_path):
    short = _write(tmp_path / "short.wav", _talk_with_pause(6.0, (2.9, 3.1)))
    junk = tmp_path / "junk.wav"
    junk.write_bytes(b"\x00")

    assert split_wav_at_pause(short, min_part_seconds=4.0) is None
    assert split_wav_at_pause(junk) is None
    assert split_wav_at_pause(tmp_path / "missing.wav") is None
    assert sorted(p.name for p in tmp_path.iterdir()) == ["junk.wav", "short.wav"]
