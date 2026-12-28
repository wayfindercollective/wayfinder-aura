"""Parakeet v3, the local speech model whisper.cpp's ``parakeet-cli`` runs.

Which file is Parakeet, which languages it hears, where its program sits, which
Whisper model stands in for it, and cutting long recordings. The engine itself is
``transcriber.ParakeetCppBackend``. Ultra only, by the same rule as every speech
model that is not Base (license.transcription_model_allowed).
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import wave
from pathlib import Path

NAME = "Parakeet v3"
MODEL_ID = "parakeet-tdt-0.6b-v3-q8_0"  # WHISPER_CPP_MODELS key

# CC BY 4.0 asks for this wherever the model is offered.
CREDIT = (
    "Parakeet TDT 0.6B v3 by NVIDIA, CC BY 4.0 "
    "(https://creativecommons.org/licenses/by/4.0/), "
    "converted to GGML and quantized by ggml-org."
)

# It detects these by itself and cannot be told which one to hear.
LANGUAGES = frozenset(
    "bg hr cs da nl en et fi fr de el hu it lv lt mt pl pt ro sk sl es sv ru uk".split()
)

# One run hears a whole file at once, and its memory grows with the length
# (2.1 GB for 2 minutes, 7 GB for 10, on an M3 Ultra). Longer recordings are cut
# into parts that one run hears one after another, in the memory one part needs.
PART_SECONDS = 120
CUT_SEARCH_SECONDS = 20

# Whisper models that can stand in, best first. ".en" ones hear only English.
_STAND_INS = (
    ("large-v3-turbo-q5_0", "Large v3 Turbo Q5"),
    ("large-v3-turbo", "Large v3 Turbo"),
    ("small.en", "Small (English)"),
    ("small", "Small"),
    ("medium.en", "Medium (English)"),
    ("medium", "Medium"),
    ("base.en", "Base (English)"),
    ("base", "Base"),
    ("large-v3", "Large v3"),
    ("tiny.en", "Tiny (English)"),
    ("tiny", "Tiny"),
)


def picker_note(has_custom_words: bool) -> str:
    """What the model picker says beside Parakeet, its licence credit included."""
    text = (f"{NAME}: fast without a strong graphics card. It hears 25 European "
            "languages by itself.")
    if has_custom_words:
        text += (" Your custom words and style prompt cannot steer it; "
                 "corrections still apply.")
    return f"{text}\n{CREDIT}"


def is_parakeet_model(model_ref: object) -> bool:
    """Whether a model path, filename or catalog id is a Parakeet model."""
    name = str(model_ref or "").replace("\\", "/").rsplit("/", 1)[-1]
    return "parakeet" in name.lower()


def _language_code(language: object) -> str:
    return str(language or "en").strip().lower().replace("_", "-").split("-")[0]


def hears(language: object) -> bool:
    """Whether Parakeet can serve the user's language setting."""
    code = _language_code(language)
    return code == "auto" or code in LANGUAGES


def cli_beside(whisper_cli: object) -> str | None:
    """parakeet-cli in *whisper_cli*'s folder (the -cpu build for the -cpu one)."""
    if not whisper_cli:
        return None
    path = Path(os.path.expanduser(str(whisper_cli)))
    if "whisper-cli" in path.name:
        name = path.name.replace("whisper-cli", "parakeet-cli")
    else:
        name = "parakeet-cli" + path.suffix
    candidate = path.with_name(name)
    return str(candidate) if candidate.is_file() else None


def whisper_stand_in(model_path: object, language: object, folders,
                     use_gpu: bool) -> tuple[str, str] | None:
    """(path, name) of an installed Whisper model that hears *language*.

    Looks beside the Parakeet model first, then in *folders*. On the processor
    the big models take far too long, so Small and Base come first.
    """
    english = _language_code(language) == "en"
    searched = [Path(os.path.expanduser(str(model_path or ""))).parent, *map(Path, folders)]
    order = _STAND_INS if use_gpu else sorted(
        _STAND_INS, key=lambda stand_in: not stand_in[0].startswith(("small", "base")))
    for model_id, name in order:
        if model_id.endswith(".en") and not english:
            continue
        for folder in searched:
            candidate = folder / f"ggml-{model_id}.bin"
            if candidate.is_file():
                return str(candidate), name
    return None


def _quietest_cuts(samples, rate: int) -> list[tuple[int, int]]:
    """(start, end) frame ranges no longer than PART_SECONDS, each cut in the
    quietest tenth of a second of its last CUT_SEARCH_SECONDS."""
    import numpy as np

    limit, search, step = PART_SECONDS * rate, CUT_SEARCH_SECONDS * rate, max(1, rate // 10)
    ranges, start = [], 0
    while len(samples) - start > limit:
        low = start + limit - search
        window = samples[low:start + limit].astype(np.float32)
        steps = len(window) // step
        loudness = (window[:steps * step].reshape(steps, -1) ** 2).mean(axis=1)
        cut = low + int(loudness.argmin()) * step + step // 2
        ranges.append((start, cut))
        start = cut
    ranges.append((start, len(samples)))
    return ranges


def _write_parts(audio_path: str, written: list[str]) -> list[str]:
    """Cut *audio_path* into plain files in Aura's private temp folder, which the
    startup purge empties. Each is added to *written* as soon as it exists."""
    import numpy as np

    from wayfinder.utils.fs_security import get_app_temp_dir

    with wave.open(str(audio_path), "rb") as source:
        params = source.getparams()
        if params.sampwidth != 2:
            return [str(audio_path)]
        frames = source.readframes(params.nframes)
    samples = np.frombuffer(frames, dtype="<i2").reshape(-1, params.nchannels)
    folder = get_app_temp_dir()
    for start, end in _quietest_cuts(samples, params.framerate):
        handle, part = tempfile.mkstemp(prefix="parakeet-part-", suffix=".wav", dir=folder)
        os.close(handle)
        written.append(part)
        with wave.open(part, "wb") as out:
            out.setnchannels(params.nchannels)
            out.setsampwidth(params.sampwidth)
            out.setframerate(params.framerate)
            out.writeframes(samples[start:end].tobytes())
    return list(written)


def _remove(paths: list[str]) -> None:
    for path in paths:
        with contextlib.suppress(OSError):  # the startup purge gets it
            os.unlink(path)
    paths.clear()


@contextlib.contextmanager
def recording_parts(audio_path: str, seconds: float | None):
    """The files to hand parakeet-cli for a recording of *seconds*.

    A short or unreadable one goes as it is. A long one is cut into temporary
    parts, removed again on the way out. Whatever stops the cutting (a full
    disk), the whole recording is handed over instead.
    """
    if seconds is None or seconds <= PART_SECONDS:
        yield [str(audio_path)]
        return
    written: list[str] = []
    try:
        try:
            parts = _write_parts(audio_path, written)
        except Exception:
            _remove(written)
            parts = [str(audio_path)]
        yield parts
    finally:
        _remove(written)
