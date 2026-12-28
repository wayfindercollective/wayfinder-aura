"""
Audio recording module for Wayfinder Aura.
Captures audio using sounddevice with callback-based streaming.
Automatically resamples to 16kHz for Whisper compatibility.
Includes audio preprocessing for improved transcription accuracy.
Supports chunked recording for indefinite duration sessions.
"""

import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import wave
from collections.abc import Mapping
from numbers import Real
from math import gcd
from pathlib import Path
from typing import Callable, NamedTuple

import numpy as np

from wayfinder.utils.audio_input import (
    PackagedCaptureStalled,
    PackagedCaptureUnavailable,
    open_packaged_capture,
    should_use_packaged_capture,
)

try:
    import sounddevice as sd
except (ImportError, OSError) as _sounddevice_error:
    _SOUNDDEVICE_IMPORT_ERROR = str(_sounddevice_error)

    class _MissingInputStream:
        def __init__(self, *args, **kwargs):
            raise OSError(f"sounddevice unavailable: {_SOUNDDEVICE_IMPORT_ERROR}")

    class _MissingDefault:
        device = [None, None]

    class _MissingSoundDevice:
        PortAudioError = OSError
        InputStream = _MissingInputStream
        default = _MissingDefault()

        def query_devices(self, *args, **kwargs):
            raise OSError(f"sounddevice unavailable: {_SOUNDDEVICE_IMPORT_ERROR}")

        def query_hostapis(self, *args, **kwargs):
            raise OSError(f"sounddevice unavailable: {_SOUNDDEVICE_IMPORT_ERROR}")

        def check_input_settings(self, *args, **kwargs):
            raise OSError(f"sounddevice unavailable: {_SOUNDDEVICE_IMPORT_ERROR}")

        def _terminate(self):
            raise OSError(f"sounddevice unavailable: {_SOUNDDEVICE_IMPORT_ERROR}")

        def _initialize(self):
            raise OSError(f"sounddevice unavailable: {_SOUNDDEVICE_IMPORT_ERROR}")

    sd = _MissingSoundDevice()
    sys.modules.setdefault("sounddevice", sd)

# Resampling and the rumble filter are NumPy (core.audio_dsp), checked against
# scipy.signal by tests/test_audio_dsp.py. SciPy itself is no longer bundled:
# it was ~100 MB of the Flatpak and cost ~0.4-1 s to import on the first
# dictation, for three functions.
from wayfinder.core.audio_dsp import butter, filtfilt, resample_poly  # noqa: E402

# Medium and Heavy preprocessing high-pass corner.
RUMBLE_CUTOFF_HZ = 80


def preload_audio_processing() -> None:
    """Warm the rumble filter after first paint.

    A one-shot, not a resident worker: the filter caches its impulse response,
    so computing it here keeps the first Medium/Heavy dictation from paying.
    """
    try:
        b, a = butter(2, RUMBLE_CUTOFF_HZ / (WHISPER_SAMPLE_RATE / 2), btype="high")
        filtfilt(b, a, np.zeros(64))
    except Exception:
        pass


# Target sample rate for Whisper
WHISPER_SAMPLE_RATE = 16000

# Known microphone brands/keywords to prioritize
PREFERRED_MIC_KEYWORDS = [
    # Dedicated USB microphones (high priority — these are what users want for dictation)
    "shure", "mv7", "sm7", "blue", "yeti", "snowball", "rode", "nt-usb", "ntusb",
    "audio-technica", "at2020", "at2035", "hyperx", "quadcast", "elgato", "wave",
    "focusrite", "scarlett", "behringer", "samson", "fifine", "maono", "tonor",
    "microphone", "mic input", "headset",
]

# Dedicated USB mic brands get a higher score than generic "microphone" keyword
_USB_MIC_BRANDS = {
    "shure", "mv7", "sm7", "blue", "yeti", "snowball", "rode", "nt-usb", "ntusb",
    "audio-technica", "at2020", "at2035", "hyperx", "quadcast", "elgato", "wave",
    "focusrite", "scarlett", "behringer", "samson", "fifine", "maono", "tonor",
    "obsbot",
}

# Keywords indicating the device is NOT a microphone input
EXCLUDED_DEVICE_KEYWORDS = [
    # Output devices
    "monitor", "hdmi", "hdmi/dp", "loopback", "output", "speaker", "playback",
    "digital stereo (hdmi", "s/pdif", "headphone", "front headphone",
    "rear headphone",
    # GPU audio controllers (these are HDMI/DP audio outputs, not microphones)
    "navi ", "radeon", "nvidia", "geforce", "intel hda",
    "dp audio controller", "hdmi audio controller",
    "display audio", "displayport",
    # Virtual/system devices (when they appear as standalone device names)
    "pipewire", "pulse", "default",
    # ALSA output nodes
    "alsa_output",
]


# Peak amplitude below this means the recording is effectively silence — a muted,
# disconnected, or wrong-device capture (true silence is exact zeros; floor noise on a
# live mic is well above this). Whisper hallucinates text on silence, so callers should
# check get_peak_amplitude() against this before transcribing and tell the user instead.
SILENCE_PEAK_THRESHOLD = 0.001


def _frame_rms(audio_data: np.ndarray, sample_rate: int, frame_ms: float = 20.0) -> np.ndarray:
    """Return non-overlapping short-time RMS values for mono/interleaved audio."""
    samples = np.asarray(audio_data, dtype=np.float32).reshape(-1)
    frame_samples = max(1, int(sample_rate * frame_ms / 1000.0))
    usable = (samples.size // frame_samples) * frame_samples
    if usable == 0:
        return np.empty(0, dtype=np.float32)
    frames = samples[:usable].reshape(-1, frame_samples)
    return np.sqrt(np.mean(frames * frames, axis=1)).astype(np.float32)


def _dbfs(level: float) -> float:
    return 20.0 * float(np.log10(max(level, 1e-10)))


class SpeechActivity(NamedTuple):
    """What the speech-activity check measured, and its verdict.

    ``verdict`` is ``"silence"`` (nothing above SILENCE_PEAK_THRESHOLD),
    ``"noise"`` (audible, but its loudness barely varies, like a fan, hum or
    hiss) or ``"speech"``. ``floor`` and ``loud`` are the 20th and 90th
    percentile 20ms RMS levels the noise test compares.
    """

    verdict: str
    peak: float
    floor: float
    loud: float

    @property
    def has_speech(self) -> bool:
        return self.verdict == "speech"

    def describe(self) -> str:
        """Levels for the activity log, e.g. ``peak -24 dBFS, floor -52 dBFS, loud/floor ×8.4``."""
        ratio = self.loud / max(self.floor, 1e-7)
        return (f"peak {_dbfs(self.peak):.0f} dBFS, floor {_dbfs(self.floor):.0f} dBFS, "
                f"loud/floor ×{ratio:.1f}")


def analyze_speech_activity(audio_data: np.ndarray, sample_rate: int = 16000) -> SpeechActivity:
    """Conservative speech-activity check for Whisper hallucination prevention.

    Peak-only silence detection treats a steady fan, hum, or low microphone noise
    floor as speech. Normalization can then amplify that stationary sound into a
    confident invented transcript. Speech has substantial short-time energy
    variation; stationary noise does not. Only recordings at least 0.5s long
    whose 20ms RMS distribution is very flat are called noise; everything else
    fails open so unusual but real speech is preserved.
    """
    samples = np.asarray(audio_data, dtype=np.float32).reshape(-1)
    if samples.size == 0:
        return SpeechActivity("silence", 0.0, 0.0, 0.0)
    samples = np.nan_to_num(samples, nan=0.0, posinf=0.0, neginf=0.0)
    peak = float(np.max(np.abs(samples)))
    frame_levels = _frame_rms(samples, sample_rate)
    if frame_levels.size:
        floor = float(np.percentile(frame_levels, 20))
        loud = float(np.percentile(frame_levels, 90))
    else:
        floor = loud = 0.0
    if peak < SILENCE_PEAK_THRESHOLD:
        return SpeechActivity("silence", peak, floor, loud)
    if frame_levels.size < 25:  # less than 0.5s: peak guard only, fail open
        return SpeechActivity("speech", peak, floor, loud)
    verdict = "speech" if loud / max(floor, 1e-7) >= 1.8 else "noise"
    return SpeechActivity(verdict, peak, floor, loud)


def audio_has_speech_activity(audio_data: np.ndarray, sample_rate: int = 16000) -> bool:
    """Whether :func:`analyze_speech_activity` calls *audio_data* speech."""
    return analyze_speech_activity(audio_data, sample_rate).has_speech


# Unprompted, Whisper's whole output for steady noise is "." or one stray word
# ("so", "Okay.", "Oh"): large-v3-turbo with Light preprocessing on 90 fan/hum/
# hiss recordings, 2026-10-13. Audio the check calls noise is still transcribed
# (unprompted), because that verdict also deleted real dictations on a MacBook
# Air mic, but its transcript only counts as speech with at least this many words.
NOISE_TRANSCRIPT_MIN_WORDS = 2

# A script that doesn't separate words with spaces (Chinese, Japanese kana,
# Korean Hangul, Thai, Lao, Tibetan, Burmese, Khmer, Balinese, Javanese, ...)
# would otherwise read as one long "word" and get silently dropped no matter
# how much was said; such a transcript is counted by character instead, at
# roughly a word's worth per character. Lao, Burmese and Khmer were missing
# (Sol pr67 r3).
NOISE_TRANSCRIPT_MIN_NO_SPACE_CHARS = 4
_NO_SPACE_SCRIPT_RANGES = (
    (0x4E00, 0x9FFF),   # CJK Unified Ideographs
    (0x3040, 0x30FF),   # Hiragana + Katakana
    (0xAC00, 0xD7A3),   # Hangul syllables
    (0x0E00, 0x0E7F),   # Thai
    (0x0E80, 0x0EFF),   # Lao
    (0x0F00, 0x0FFF),   # Tibetan
    (0x1000, 0x109F),   # Myanmar (Burmese)
    (0x1780, 0x17FF),   # Khmer
    (0x1B00, 0x1B7F),   # Balinese
    (0xA980, 0xA9DF),   # Javanese
)

# Any Unicode letter or digit, excluding "_" (which \w matches but a word
# doesn't consist of).
_WORD_CHAR = re.compile(r"[^\W_]", re.UNICODE)


def _is_no_space_script_letter(ch: str) -> bool:
    """Whether *ch* is a letter or combining mark of a script written without
    spaces: its block's digits and punctuation ("・・・・") are not speech
    (Sol pr67 r3)."""
    if not any(lo <= ord(ch) <= hi for lo, hi in _NO_SPACE_SCRIPT_RANGES):
        return False
    return unicodedata.category(ch)[0] in ("L", "M")


def noise_transcript_has_speech(text: str) -> bool:
    """Whether Whisper's transcript of noise-verdict audio is real speech.

    Splits on whitespace and keeps a token if it has any letter or digit, so
    an internal apostrophe or dot ("I'm.", "Let's.", "O.K.") stays one word
    instead of splitting into two the way a bare ``\\w+`` scan would (that
    counted "I'm." as two words and let a single filler word through).

    The no-space-script count and the whitespace word count are judged
    separately, and either reaching its own bar is enough (Sol pr67 r2): a
    sentence with no-space-script text used to also need EVERY letter in the
    whole transcript to come from such a script, so one digit, Latin letter
    or bit of punctuation mixed in ("10時に", "GitHubの...", a trailing "。")
    fell through to whitespace-word-counting, which sees the whole no-space
    run as a single giant "word" and drops a real sentence as noise. Counting
    no-space-script letters on their own fixes that without weakening the
    word-count side for scripts that DO use spaces.
    """
    text = text or ""
    no_space_letters = sum(1 for ch in text if _is_no_space_script_letter(ch))
    if no_space_letters >= NOISE_TRANSCRIPT_MIN_NO_SPACE_CHARS:
        return True
    words = [token for token in text.split() if _WORD_CHAR.search(token)]
    return len(words) >= NOISE_TRANSCRIPT_MIN_WORDS


def audio_is_digital_silence(audio_data: np.ndarray) -> bool:
    """Whether captured audio is non-empty and every sample is exactly zero.

    A live microphone always carries some analogue noise, so even a quiet room
    leaves non-zero samples. Exact zeros mean the device sent no signal at all:
    a hardware-muted USB headset, a wireless headset switched off while its
    dongle stays plugged in, or a dead virtual device. Callers use this to tell
    the user the mic is muted or off instead of asking them to speak closer.
    """
    samples = np.asarray(audio_data)
    return samples.size > 0 and not np.any(samples)


def get_wav_duration_seconds(audio_path: str | Path) -> float | None:
    """Return a WAV's length in seconds, or ``None`` if unreadable."""
    try:
        with wave.open(str(audio_path), "rb") as wav_file:
            rate = wav_file.getframerate()
            return wav_file.getnframes() / float(rate) if rate else None
    except (OSError, EOFError, wave.Error):
        return None


def analyze_wav_speech_activity(audio_path: str | Path) -> SpeechActivity | None:
    """:func:`analyze_speech_activity` for a 16-bit PCM WAV, or ``None`` if unreadable.

    Chunked recordings are written as signed 16-bit PCM before transcription.
    Measuring the saved file lets the orchestration layer skip an individually
    silent trailing chunk even when earlier chunks contained real speech. Callers
    fail open on ``None`` so a format mismatch never drops words.
    """
    try:
        with wave.open(str(audio_path), "rb") as wav_file:
            if wav_file.getsampwidth() != 2:
                return None
            sample_rate = wav_file.getframerate()
            frames = wav_file.readframes(wav_file.getnframes())
        samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
        return analyze_speech_activity(samples, sample_rate)
    except (OSError, EOFError, wave.Error, ValueError):
        return None


def split_wav_at_pause(
    audio_path: str | Path, min_part_seconds: float = 4.0
) -> tuple[str, str] | None:
    """Cut a 16-bit PCM WAV in two at its quietest moment near the middle.

    The cut is the centre of the quietest 100 ms in the middle third, so it
    lands in a pause between words rather than through one. The halves are
    written beside the file (``<stem>.half-a.wav``, ``<stem>.half-b.wav``)
    and their paths returned; the caller deletes them. ``None`` when the file
    can't be read or written, or is too short for two halves of
    *min_part_seconds*.
    """
    try:
        with wave.open(str(audio_path), "rb") as wav_file:
            channels = wav_file.getnchannels()
            rate = wav_file.getframerate()
            if wav_file.getsampwidth() != 2 or channels < 1 or rate <= 0:
                return None
            samples = np.frombuffer(wav_file.readframes(wav_file.getnframes()), dtype="<i2")
    except (OSError, EOFError, wave.Error, ValueError):
        return None
    total = len(samples) // channels
    min_part = int(min_part_seconds * rate)
    if total < 2 * min_part or total == 0:
        return None
    frames = samples[: total * channels].reshape(total, channels).astype(np.float64)
    power = (frames ** 2).mean(axis=1)
    window = max(1, int(rate * 0.1))
    lo = max(total // 3, min_part)
    hi = min(2 * total // 3, total - min_part)
    if hi - lo <= window:
        cut = total // 2
    else:
        running = np.concatenate(([0.0], np.cumsum(power[lo:hi])))
        energy = running[window:] - running[:-window]
        cut = lo + int(np.argmin(energy)) + window // 2
    base = Path(audio_path)
    halves = (
        (base.with_name(f"{base.stem}.half-a.wav"), 0, cut),
        (base.with_name(f"{base.stem}.half-b.wav"), cut, total),
    )
    try:
        for out, start, end in halves:
            with wave.open(str(out), "wb") as half:
                half.setnchannels(channels)
                half.setsampwidth(2)
                half.setframerate(rate)
                half.writeframes(samples[start * channels : end * channels].tobytes())
    except (OSError, wave.Error, ValueError):
        for out, _start, _end in halves:
            try:
                out.unlink()
            except OSError:
                pass
        return None
    return str(halves[0][0]), str(halves[1][0])


def is_output_device(device_name: str) -> bool:
    """Check if a device name matches known output device patterns."""
    name_lower = device_name.lower()
    return any(kw in name_lower for kw in EXCLUDED_DEVICE_KEYWORDS)


_IS_STEAM_DECK: bool | None = None
_PA_DEVICE_EPOCH = 0


def _is_steam_deck() -> bool:
    """True on Steam Deck hardware (DMI product 'Jupiter'/'Galileo'), cached.

    Decides whether to hide JACK-backed devices: on the Deck the libjack shim fails to open
    streams (PaErrorCode -9999 in a user-service context — Issue 20), but off-Deck the JACK
    host API is PipeWire and exposes the user's real, friendly-named mics. Local DMI check to
    avoid importing wayfinder.core.setup from the recorder.
    """
    global _IS_STEAM_DECK
    if _IS_STEAM_DECK is None:
        try:
            with open("/sys/class/dmi/id/product_name") as f:
                _IS_STEAM_DECK = f.read().strip() in ("Jupiter", "Galileo")
        except Exception:
            _IS_STEAM_DECK = False
    return _IS_STEAM_DECK


def _pa_rescan() -> bool:
    """Force PortAudio to rebuild its device table. Returns True if the re-init worked.

    PortAudio snapshots the host's devices at initialization and NEVER updates the
    table, so a device that appears later (a mic on a USB hub powered on after the
    app booted) is invisible to this process — by index OR by name — until the
    library is re-initialized. sounddevice exposes that as _terminate/_initialize.
    Only call this with no streams open: re-init invalidates existing streams.
    """
    global _PA_DEVICE_EPOCH
    try:
        sd._terminate()
        sd._initialize()
        _PA_DEVICE_EPOCH += 1
        return True
    except Exception as e:
        print(f"PortAudio rescan failed: {e}")
        return False


def _system_default_input_index() -> int | None:
    """Index of the ALSA ``pulse``/``default`` PCM that routes to the user's system-default source.

    In a Flatpak/sandbox PortAudio is built ALSA-only: the raw ``hw:`` devices expose no capture
    and the only working mic is the ``pulse`` PCM -- the PipeWire/Pulse proxy, which follows
    whatever KDE/PipeWire has chosen as the default source. Prefer ``pulse``; on SteamOS the bare
    ``default`` PCM can route to a silent sink while ``pulse`` carries the live signal. Returns
    None when neither is capturable (a normal desktop with real hardware mics, where this
    fallback is never reached).
    """
    try:
        devices = sd.query_devices()
    except Exception:
        return None
    for target in ("pulse", "default"):
        for i, dev in enumerate(devices):
            if dev.get("name", "").lower() == target and dev.get("max_input_channels", 0) > 0:
                return i
    return None


def find_best_input_device(preferred_name: str | None = None) -> int | None:
    """
    Intelligently find the best audio input device for voice recording.
    
    Strategy:
    1. If preferred_name is given, try to find a device matching that name
    2. Prefer PipeWire/PulseAudio/JACK virtual devices over raw ALSA
    3. Prioritize devices with microphone-related keywords
    4. Filter out monitor, HDMI, and loopback devices
    5. Ensure the device has input channels
    
    Args:
        preferred_name: Optional device name to look for (partial match)
        
    Returns:
        Device index, or None to use system default
    """
    try:
        devices = sd.query_devices()
    except Exception:
        return None
    
    candidates = []
    
    for i, dev in enumerate(devices):
        name = dev.get('name', '').lower()
        max_inputs = dev.get('max_input_channels', 0)
        
        # Skip devices with no input channels
        if max_inputs < 1:
            continue
        
        # Skip excluded device types
        if any(excl in name for excl in EXCLUDED_DEVICE_KEYWORDS):
            continue
        
        # Calculate a priority score
        score = 0
        
        # Preferred name match (highest priority)
        if preferred_name and preferred_name.lower() in name:
            score += 1000
        
        # Host-API preference. JACK-backed devices are NOT preferred: on PipeWire/SteamOS
        # the libjack shim won't autostart from a user-service context and the stream open
        # fails with PaErrorCode -9999 on every recording (STEAMDECK-INSTALL-LOG Issue 20).
        # Skip them on Linux so auto-selection never lands on an unusable clone.
        hostapi = dev.get('hostapi', -1)
        try:
            hostapi_info = sd.query_hostapis(hostapi)
            hostapi_name = hostapi_info.get('name', '').lower()
            if 'jack' in hostapi_name:
                if sys.platform.startswith('linux'):
                    continue  # unusable on PipeWire/SteamOS
            elif 'pulse' in hostapi_name or 'pipewire' in hostapi_name:
                score += 80
        except Exception:
            pass
        
        # Prefer known USB microphone brands (high confidence these are real mics)
        is_usb_brand = any(kw in name for kw in _USB_MIC_BRANDS)
        if is_usb_brand:
            score += 200  # Strong preference for dedicated USB mics
        elif any(kw in name for kw in PREFERRED_MIC_KEYWORDS):
            score += 50  # Generic "microphone" keyword match

        # Penalize phone/mobile/bluetooth mics (unreliable for dictation)
        if any(kw in name for kw in ("iphone", "ipad", "android", "phone", "airpod", "bluetooth")):
            score -= 100
        
        # Prefer "mono" for voice (cleaner for speech recognition)
        if 'mono' in name:
            score += 20
        
        # Slight preference for devices with fewer channels (more likely dedicated mics)
        if max_inputs == 1:
            score += 10
        elif max_inputs == 2:
            score += 5
        
        # Penalize raw ALSA hw: devices (IDs can shift)
        if 'hw:' in name:
            score -= 30
        
        candidates.append((score, i, dev['name']))
    
    if not candidates:
        # No dedicated hardware mic was found. In a Flatpak/sandbox the raw hw: devices expose
        # no capture, and the only usable input is the 'pulse' PCM (PipeWire proxy -> the user's
        # system-default source) -- fall back to it. Off-sandbox this returns None (unchanged).
        return _system_default_input_index()
    
    # Sort by score (highest first)
    candidates.sort(key=lambda x: x[0], reverse=True)
    
    # Return the best candidate
    best_score, best_idx, best_name = candidates[0]
    
    # Only use auto-detected device if it has a reasonable score
    if best_score > 0:
        print(f"Auto-selected audio device: {best_name} (score: {best_score})")
        return best_idx
    
    # Fall back to system default if no good candidates
    return None


def get_input_device_by_name(name: str) -> int | None:
    """
    Find a device by name (partial match, case-insensitive).

    Args:
        name: Device name to search for

    Returns:
        Device index or None if not found
    """
    if not name:
        return None

    jack_fallback = None  # a JACK-only name match — used only if nothing better exists
    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        name_lower = name.lower()

        for i, dev in enumerate(devices):
            if name_lower in dev.get('name', '').lower() and dev.get('max_input_channels', 0) > 0:
                # Avoid the JACK host API on Linux: on PipeWire a mic is often exposed
                # ONLY as a pipewire-jack clone, whose tiny ~3ms buffer xruns ("input
                # overflow") every time audio ducking reconfigures the graph — and that
                # occasionally cascades into a wedged whisper-server request or a
                # PortAudio teardown abort. The ALSA/Pulse PCM has a real ~35ms buffer.
                # (Mirrors the JACK avoidance in find_best_input_device.)
                hostapi_name = ""
                try:
                    hostapi_name = hostapis[dev['hostapi']].get('name', '').lower()
                except Exception:
                    pass
                if 'jack' in hostapi_name and sys.platform.startswith('linux'):
                    if jack_fallback is None:
                        jack_fallback = i
                    continue
                return i

        # Only a JACK clone matched the name (common on PipeWire). Route through the
        # system-default Pulse/PipeWire PCM, which carries the same mic when it's the
        # default source but with a buffer big enough to survive ducking.
        if jack_fallback is not None:
            sysdef = _system_default_input_index()
            if sysdef is not None:
                return sysdef
    except Exception:
        pass

    # The picker may have stored a pactl friendly description (e.g. "Webcam C920")
    # that has no PortAudio name equivalent on Pulse-only systems — resolve it via
    # the same source→device matching the curated picker uses.
    try:
        name_lower = name.lower()
        for s in _pactl_input_sources():
            if name_lower == s['description'].lower():
                return _match_source_to_device(s, sd.query_devices(), sd.query_hostapis())
    except Exception:
        pass

    # Last resort: if the only match was a JACK clone and nothing better resolved,
    # use it rather than failing to find the mic at all (never worse than before).
    return jack_fallback


def _pactl_input_sources() -> list[dict]:
    """Real capture sources from pactl — the same list KDE/GNOME sound settings show.

    Returns [{'name', 'description', 'alsa_card', 'alsa_device', 'is_default'}, ...] or
    [] when pactl is unavailable or returns nothing (non-PipeWire/Pulse systems,
    sandboxes without the socket). Monitor sources (sink loopbacks) are skipped — they
    are playback taps, not microphones.
    """
    from wayfinder.utils.hostexec import host_env
    _env = host_env()
    try:
        out = subprocess.run(["pactl", "list", "sources"],
                             capture_output=True, text=True, timeout=3, env=_env)
        if out.returncode != 0 or not out.stdout:
            return []
    except Exception:
        return []

    default_name = ""
    try:
        d = subprocess.run(["pactl", "get-default-source"],
                           capture_output=True, text=True, timeout=3, env=_env)
        if d.returncode == 0:
            default_name = d.stdout.strip()
    except Exception:
        pass

    sources: list[dict] = []
    cur: dict | None = None
    for raw in out.stdout.splitlines():
        line = raw.strip()
        if line.startswith("Source #"):
            cur = {"name": "", "description": "", "alsa_card": "", "alsa_device": "",
                   "is_default": False}
            sources.append(cur)
        elif cur is None:
            continue
        elif line.startswith("Name:"):
            cur["name"] = line.split(":", 1)[1].strip()
        elif line.startswith("Description:"):
            cur["description"] = line.split(":", 1)[1].strip()
        elif line.startswith("alsa.card = "):
            cur["alsa_card"] = line.split("=", 1)[1].strip().strip('"')
        elif line.startswith("alsa.device = "):
            cur["alsa_device"] = line.split("=", 1)[1].strip().strip('"')

    result = []
    for s in sources:
        if not s["name"] or s["name"].endswith(".monitor") or not s["description"]:
            continue
        s["is_default"] = bool(default_name) and s["name"] == default_name
        result.append(s)
    return result


def _pulse_source_for_preference(preferred_name: str | None) -> str | None:
    """Resolve a persisted friendly mic name to its Pulse/PipeWire source name."""
    if not preferred_name:
        return None
    preferred = preferred_name.strip().lower()
    base = preferred.split(":", 1)[0].split("(", 1)[0].strip()
    sources = _pactl_input_sources()
    for source in sources:
        if preferred in (source["name"].lower(), source["description"].lower()):
            return source["name"]
    for source in sources:
        description = source["description"].lower()
        if (
            preferred in description
            or description in preferred
            or (base and (base in description or description in base))
        ):
            return source["name"]
    return None


def _match_source_to_device(source: dict, devices, hostapis) -> int | None:
    """Map a pactl source to its PortAudio device index.

    Preference order: exact JACK/PipeWire name match (PipeWire names JACK capture
    nodes after the source description) → exact name match on any host API → ALSA
    "(hw:card,device)" match via the source's alsa.* properties (Pulse-only systems,
    where descriptions never appear in PortAudio names) → substring match.
    """
    desc = source["description"].lower()
    hw_tag = None
    if source["alsa_card"]:
        hw_tag = f"(hw:{source['alsa_card']},{source['alsa_device'] or '0'}"
    jack_eq = name_eq = alsa_hw = fuzzy = None

    for i, dev in enumerate(devices):
        if dev.get("max_input_channels", 0) < 1:
            continue
        name = dev.get("name", "").lower()
        try:
            api = hostapis[dev.get("hostapi", -1)].get("name", "")
        except (IndexError, KeyError, TypeError):
            api = ""
        if name == desc:
            if "JACK" in api:
                if jack_eq is None:
                    jack_eq = i
            elif name_eq is None:
                name_eq = i
        elif hw_tag and hw_tag in name:
            if alsa_hw is None:
                alsa_hw = i
        elif desc in name or name in desc:
            if fuzzy is None:
                fuzzy = i

    for cand in (jack_eq, name_eq, alsa_hw, fuzzy):
        if cand is not None:
            return cand
    return None


def list_input_devices(exclude_outputs: bool = False) -> list[dict]:
    """
    List all available input devices with relevant info.
    
    Args:
        exclude_outputs: If True, omit devices that look like outputs/monitors.
    
    Returns:
        List of dicts with device info (index, name, channels, recommended, excluded)
    """
    result = []

    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        is_linux = sys.platform.startswith('linux')

        # Curated path (desktop Linux): pactl's source list is exactly what KDE/GNOME
        # sound settings show. PortAudio's raw list both over-shows (sink monitors
        # exposed as JACK capture nodes, raw ALSA hw: duplicates, app streams) and
        # under-shows (keyword filters can hide odd-named real mics) — the two picker
        # complaints. Show the real sources by friendly name, mapped to their PortAudio
        # index. Fall back to legacy enumeration when pactl is absent (non-PipeWire
        # distros) or nothing maps (e.g. ALSA-only sandbox, where the pulse-PCM
        # fallback below takes over). Deck keeps its validated legacy behavior.
        if is_linux and not _is_steam_deck():
            pw_sources = _pactl_input_sources()
            if pw_sources:
                curated = []
                for s in pw_sources:
                    idx = _match_source_to_device(s, devices, hostapis)
                    channels = 1
                    if idx is not None:
                        channels = devices[idx].get('max_input_channels', 1)
                    curated.append({
                        # idx None = source visible in the OS but unmapped in PortAudio;
                        # keep it listed (it may be the user's mic) — selection falls
                        # back to the system default stream until it maps.
                        'index': idx,
                        'name': s['description'],
                        'channels': channels,
                        'recommended': s['is_default'] or any(
                            kw in s['description'].lower() for kw in PREFERRED_MIC_KEYWORDS),
                        'excluded': False,
                    })
                # Packaged capture addresses these sources by PipeWire/Pulse
                # name, so a PortAudio index is not required for them to work.
                if should_use_packaged_capture() or any(c['index'] is not None for c in curated):
                    return curated

        for i, dev in enumerate(devices):
            max_inputs = dev.get('max_input_channels', 0)
            if max_inputs < 1:
                continue

            name = dev.get('name', f'Device {i}')

            # On the Steam Deck, hide JACK-backed clones — the libjack shim can't open a
            # stream there (PaErrorCode -9999 in a user-service context, Issue 20). But OFF
            # the Deck the JACK host API IS PipeWire, and these entries are the user's real,
            # friendly-named mics (Shure/OBSBOT/Wireless …). Filtering them everywhere left
            # only cryptic ALSA "hw:" names and broke mic selection on desktops — so only
            # filter on the Deck.
            if is_linux and _is_steam_deck():
                try:
                    if 'JACK' in hostapis[dev.get('hostapi', -1)].get('name', ''):
                        continue
                except (IndexError, KeyError, TypeError):
                    pass

            is_excluded = is_output_device(name)

            if exclude_outputs and is_excluded:
                continue
            
            is_recommended = (
                not is_excluded and
                any(kw in name.lower() for kw in PREFERRED_MIC_KEYWORDS)
            )
            
            result.append({
                'index': i,
                'name': name,
                'channels': max_inputs,
                'recommended': is_recommended,
                'excluded': is_excluded,
            })
    except Exception:
        pass
    
    # Sandbox/Flatpak: PortAudio is ALSA-only and every entry above is an output/monitor or a
    # 0-input hw: device -- the only capture path is the 'pulse' PCM (PipeWire proxy). If nothing
    # usable surfaced, present that single PCM as one friendly "System Default" mic so the picker
    # isn't empty and dictation works out of the box. (Desktops with real mics never hit this.)
    if not any(not r['excluded'] for r in result):
        sysidx = _system_default_input_index()
        if sysidx is not None:
            return [{
                'index': sysidx,
                'name': 'System Default (PipeWire)',
                'channels': 1,
                'recommended': True,
                'excluded': False,
            }]

    return result


# A healthy mic opens in well under a second; anything past this is a wedged
# PipeWire/PortAudio node (e.g. a source stuck in a bad state — a default source
# left in a '(null)' state hangs PortAudio's `pulse`/`default` probe forever).
# Because the open runs on the Tk main thread, a hang freezes the ENTIRE app
# (UI, tray, hotkeys). This watchdog caps every attempt so a wedged device falls
# through the fallback chain instead of taking the app down. (2026-07-03 freeze.)
_MIC_OPEN_TIMEOUT = 4.0
# CoreAudio/PortAudio can wedge forever in AudioOutputUnitStop when an input
# device is reconfigured while the warm stream is being released.  Teardown
# must never own WarmMic's shared lock or block Tk indefinitely.
_MIC_CLOSE_TIMEOUT = 1.0
# Windows: closing a stream takes ~0.35 s even when healthy (MME, a USB mic,
# measured 2026-10-01), so a 1 s budget tripped the restart-required quarantine
# on a single slow moment (memory pressure). A genuinely wedged close still
# fails within 5 s, and one that overruns but finishes is recovered from (see
# WarmMic._close_stream); the Mac keeps 1 s and its restart for the CoreAudio
# deadlock this guards against.
_IS_WINDOWS = sys.platform == "win32"
if _IS_WINDOWS:
    _MIC_CLOSE_TIMEOUT = 5.0


class MicrophoneRestartRequired(RuntimeError):
    """The native audio backend is unsafe to reuse until the process restarts."""


def _run_with_timeout(fn: Callable, timeout_s: float):
    """Run ``fn()`` on a daemon thread; return its result, or raise
    ``TimeoutError`` if it doesn't finish within ``timeout_s``.

    A hung PortAudio C call can't be interrupted, so on timeout the worker thread
    is abandoned (it leaks until/unless the call ever returns) — but the CALLER is
    freed, which is the whole point: the Tk main thread must never block forever on
    a wedged audio device. Exceptions raised by ``fn`` propagate to the caller.
    """
    box: dict = {}

    def run():
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 — relay the real failure
            box["error"] = exc

    t = threading.Thread(target=run, daemon=True, name="mic-open-watchdog")
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        raise TimeoutError(f"audio device open exceeded {timeout_s:.0f}s (wedged node?)")
    if "error" in box:
        raise box["error"]
    return box.get("result")


def get_supported_sample_rate(device: int | None = None, target_rate: int = 16000,
                              channels: int = 1) -> int:
    """
    Find a supported sample rate for the given device.
    
    Args:
        device: Audio device index (None for default)
        target_rate: Preferred sample rate
        
    Returns:
        Supported sample rate (may be different from target)
    """
    # Common sample rates to try, in order of preference
    sample_rates_to_try = [target_rate, 44100, 48000, 22050, 32000, 96000]
    
    # Get device info
    try:
        if device is not None:
            device_info = sd.query_devices(device)
        else:
            device_info = sd.query_devices(kind='input')
        
        # Try the device's default rate first
        default_rate = int(device_info.get('default_samplerate', 44100))
        if default_rate not in sample_rates_to_try:
            sample_rates_to_try.insert(0, default_rate)
    except Exception:
        pass
    
    # Test each sample rate
    for rate in sample_rates_to_try:
        try:
            # Test if this rate works by checking device compatibility
            sd.check_input_settings(device=device, samplerate=rate, channels=channels, dtype="float32")
            return rate
        except sd.PortAudioError:
            continue
    
    # Fallback to 44100 which is most universally supported
    return 44100


def get_capture_sample_rate(device: int | None = None, target_rate: int = 16000,
                            device_info: Mapping | None = None) -> int:
    """First real-open candidate, not a redundant test stream.

    Every platform tries actual capture directly. CoreAudio's format probe is
    itself an OpenStream/CloseStream, so Mac uses live native-rate metadata to
    avoid a throwaway audio unit and unnecessary host-rate conversion. Shared
    resampling still supplies Whisper's 16 kHz input.
    """
    if sys.platform == "darwin":
        try:
            if device_info is None:
                device_info = sd.query_devices(device) if device is not None else sd.query_devices(kind="input")
            name = device_info.get("name") if isinstance(device_info, Mapping) else None
            if isinstance(name, str) and name:
                from wayfinder.utils.macos_audio import input_sample_rate
                rate = input_sample_rate(name)
                if rate is not None:
                    return rate
        except Exception:
            pass  # Opening the requested rate remains valid if HAL is unavailable.
    return target_rate


def _open_capture_stream(device, target_rate, channels, callback, *, rate_cache=None):
    """Open once on the normal path; probe alternatives only on a rate rejection.

    Cache only a successful real open, keyed by device metadata + rescan epoch.
    Device/default changes invalidate it; a cached/native rate rejection falls
    back to the existing rate search for THAT microphone. Errors unrelated to
    sample rate keep the existing outer device-healing path.
    """
    selected_at = time.perf_counter()
    try:
        info = sd.query_devices(device) if device is not None else sd.query_devices(kind="input")
    except Exception:
        info = None
    initial = get_capture_sample_rate(device, target_rate, device_info=info)
    key = None
    if isinstance(info, Mapping) and isinstance(info.get("name"), str):
        key = (device, info["name"], info.get("hostapi"), info.get("max_input_channels"),
               info.get("default_samplerate"), channels, target_rate, initial, _PA_DEVICE_EPOCH)
    rate = rate_cache.get(key, initial) if rate_cache is not None and key is not None else initial
    timings = {"selection": time.perf_counter() - selected_at, "prepare": 0.0, "start": 0.0, "attempts": 0}

    def open_at(candidate):
        stream = None
        before = time.perf_counter()
        timings["attempts"] += 1
        try:
            stream = sd.InputStream(samplerate=candidate, channels=channels, device=device,
                                    dtype=np.float32, callback=callback, latency="high")
            prepared_at = time.perf_counter()
            timings["prepare"] += prepared_at - before
            try:
                stream.start()
            finally:
                timings["start"] += time.perf_counter() - prepared_at
            actual = getattr(stream, "samplerate", candidate)
            actual = round(actual) if isinstance(actual, Real) and 0 < actual < 1000000 else candidate
            return stream, actual
        except Exception:
            if stream is None:
                timings["prepare"] += time.perf_counter() - before
            else:
                # The WarmMic watchdog also bounds this cleanup. Never retry
                # another rate/open beside a failed or stuck native close.
                try:
                    stream.close()
                except Exception as exc:
                    raise MicrophoneRestartRequired("Microphone could not release a failed stream; restart Aura") from exc
            raise

    try:
        stream, actual = open_at(rate)
    except Exception as exc:
        if rate_cache is not None and key is not None:
            rate_cache.pop(key, None)
        # paInvalidSampleRate is -9997 in PortAudio's public API. Permission,
        # unavailable-device, and start errors must NOT launch extra rate tests.
        if len(exc.args) < 2 or exc.args[1] != -9997:
            raise
        probed_at = time.perf_counter()
        fallback = get_supported_sample_rate(device, target_rate, channels=channels)
        timings["selection"] += time.perf_counter() - probed_at
        if fallback == rate:
            raise
        stream, actual = open_at(fallback)
    if rate_cache is not None and key is not None:
        rate_cache[key] = actual
    return stream, actual, timings


def resample_audio(audio: np.ndarray, orig_rate: int, target_rate: int) -> np.ndarray:
    """
    Resample audio to target sample rate.
    
    Args:
        audio: Audio data as numpy array
        orig_rate: Original sample rate
        target_rate: Target sample rate
        
    Returns:
        Resampled audio
    """
    if orig_rate == target_rate:
        return audio
    
    g = gcd(orig_rate, target_rate)
    return resample_poly(audio, target_rate // g, orig_rate // g).astype(np.float32)


def preprocess_audio(
    audio_data: np.ndarray, 
    sample_rate: int, 
    level: str = "light"
) -> np.ndarray:
    """
    Preprocess audio for transcription.
    
    Levels:
    - "off": No processing at all (raw audio)
    - "light": Only gain normalization (recommended for most cases)
    - "medium": Gain normalization + gentle high-pass filter
    - "heavy": Full processing including noise gate (may cut off words)
    
    Args:
        audio_data: Audio samples as float32 array
        sample_rate: Sample rate in Hz
        level: Processing level - "off", "light", "medium", "heavy"
        
    Returns:
        Preprocessed audio data
    """
    # Work with a finite float copy. PortAudio should never emit NaN/Inf, but a
    # malformed buffer must not become undefined int16 samples or poison the filters.
    audio = np.asarray(audio_data, dtype=np.float32).copy()
    if audio.size == 0:
        return audio
    audio = np.nan_to_num(audio, nan=0.0, posinf=1.0, neginf=-1.0)
    if level == "off" or not level:
        return audio
    
    # Flatten if needed (mono)
    if audio.ndim > 1:
        audio = audio.flatten()
    
    # Gain normalization - applied for all levels except "off". Limit upward
    # gain to +18dB: the previous unbounded target_peak/peak ratio could amplify
    # a 0.2% stationary noise floor by 40-50dB and make Whisper invent paragraphs.
    peak = np.max(np.abs(audio))
    if peak > 0.001:  # Avoid division by near-zero
        target_peak = 0.707  # -3dB
        gain = min(target_peak / peak, 8.0)
        audio = audio * gain
    
    # Medium and Heavy: High-pass filter at 80Hz (remove rumble/noise)
    if level in ("medium", "heavy"):
        try:
            cutoff = RUMBLE_CUTOFF_HZ / (sample_rate / 2)
            if cutoff < 1:
                b, a = butter(2, cutoff, btype='high')
                audio = filtfilt(b, a, audio).astype(np.float32)
        except Exception:
            pass
    
    # Heavy only: frame-based soft noise gate. A sample-by-sample gate changes
    # gain at every waveform zero crossing, adding distortion while barely
    # reducing actual background noise. Estimate the quiet-frame floor, retain
    # 40ms of context around active frames, and interpolate the gain envelope.
    if level == "heavy":
        frame_samples = max(1, int(sample_rate * 0.02))
        frame_levels = _frame_rms(audio, sample_rate)
        if frame_levels.size:
            noise_floor = float(np.percentile(frame_levels, 20))
            threshold = max(0.003, min(0.25, noise_floor * 1.5))
            active = frame_levels >= threshold
            if active.size > 1:
                # Preserve word attacks/releases and soft consonants near a voiced frame.
                active = np.convolve(active.astype(np.int8), np.ones(5, dtype=np.int8), mode="same") > 0
            frame_gain = np.where(active, 1.0, 0.15).astype(np.float32)
            centers = np.arange(frame_gain.size, dtype=np.float32) * frame_samples + frame_samples / 2
            positions = np.arange(audio.size, dtype=np.float32)
            envelope = np.interp(
                positions,
                centers,
                frame_gain,
                left=float(frame_gain[0]),
                right=float(frame_gain[-1]),
            ).astype(np.float32)
            audio *= envelope
    
    # Ensure output shape matches input
    if audio_data.ndim > 1:
        audio = audio.reshape(audio_data.shape)
    
    # Filters can overshoot slightly. Clipping before int16 conversion prevents
    # values above 1.0 from wrapping across the sign bit into severe distortion.
    return np.clip(audio, -1.0, 1.0).astype(np.float32)


class WarmMic:
    """A single persistent capture stream, kept 'warm' between recordings.

    Opening the capture stream on SteamOS/PipeWire (the 'pulse' PCM in the Flatpak sandbox)
    costs ~0.4-0.5s, and a stale cached device index adds a ~0.15s dead-probe on top — so a
    fresh open per recording clipped the first words of short or rapid-fire dictations into
    silence ("No speech detected"). WarmMic opens the stream once and keeps it open, routing
    audio to whichever recorder is currently attached (its ``_audio_callback``) and dropping it
    otherwise, so the next recording starts capturing instantly. The stream auto-closes after
    ``idle_secs`` with no recorder attached, releasing the mic.

    It also heals the dead/renumbered-index problem once: ``acquire()`` walks the same fallback
    chain the recorders used (configured device -> system-default PCM -> None) and remembers the
    index that actually opened, so a dead index is probed at most once instead of on every
    recording. Shared by both AudioRecorder and ChunkedRecorder; only one is ever attached at a
    time (start/stop are serialized on the Tk thread).
    """

    def __init__(self, device: int | None = None, sample_rate: int = 16000,
                 channels: int = 1, idle_secs: float = 30.0,
                 resolve_device: Callable[[], int | None] | None = None,
                 preferred_name: str | None = None,
                 on_restart_required: Callable[[str], None] | None = None):
        self.device = device
        self.target_sample_rate = sample_rate
        self.channels = channels
        self.idle_secs = idle_secs
        # Optional re-resolver (e.g. the app's name-based resolve_audio_device). Called
        # after a PortAudio rescan when the whole fallback chain fails — the one case a
        # rescan can fix is a device that APPEARED after this process initialized
        # PortAudio (its device table is a snapshot from init and never updates), e.g.
        # a mic on a USB hub powered on after the app booted.
        self._resolve_device = resolve_device
        self.preferred_name = preferred_name
        self._on_restart_required = on_restart_required
        self._restart_required_notified = False
        self._stream: object | None = None
        self._recording_sample_rate: int | None = None
        self._sample_rate_cache: dict = {}
        self._sink: Callable | None = None
        # RLock so acquire() can cancel the idle timer and open the stream while holding it,
        # and the idle-timer thread can take the same lock without self-deadlock.
        self._lock = threading.RLock()
        self._idle_timer: threading.Timer | None = None
        # True when an open was abandoned by the watchdog — a late PortAudio worker may
        # still be inside InputStream()/start(). Never _pa_rescan() while set: terminate
        # racing an in-flight open has SEGV'd ALSA (2026-07-13 Detect session).
        self._abandoned_open = False
        # Closing is also a native, potentially unbounded operation.  The stream
        # is detached under _lock, then stopped on a watchdog worker.  If that
        # worker times out, quarantine this WarmMic for the rest of the process:
        # starting or rescanning PortAudio beside the stuck CoreAudio call can
        # deadlock or crash its callback thread.
        self._close_done = threading.Event()
        self._close_done.set()
        self._closing_stream = False
        self._abandoned_close = False
        self._first_frame_started_at: float | None = None

    @property
    def sample_rate(self) -> int:
        """The open stream's rate, or the target rate until opened."""
        return self._recording_sample_rate or self.target_sample_rate

    @property
    def is_open(self) -> bool:
        return self._stream is not None

    def _callback(self, indata, frames, time_info, status) -> None:
        # Runs on PortAudio's thread. Read the sink once (atomic under the GIL) and forward to
        # the attached recorder's callback, which makes its own copy. No lock on this hot path —
        # a swap at the boundary at worst mis-routes a single frame, which is harmless.
        sink = self._sink
        if sink is not None:
            started_at = self._first_frame_started_at
            if started_at is not None:
                self._first_frame_started_at = None
                if sys.platform == "darwin":
                    print(f"[Microphone Start] first_frame={time.perf_counter() - started_at:.3f}s",
                          flush=True)
            sink(indata, frames, time_info, status)

    def _open(self) -> None:
        """Open the stream, healing a stale device index via the fallback chain.

        If the ENTIRE chain fails, force a PortAudio rescan and retry once: PortAudio's
        device table is a snapshot from process init, so a mic that appeared after the
        app booted (USB hub powered on in the morning) is invisible to every rung of
        the chain until the tables are rebuilt (2026-07-02 morning failure mode).

        Never rescan while an open was abandoned mid-flight — ``sd._terminate()`` racing
        a still-running ``InputStream()`` is the ALSA SEGV class of crash.
        """
        # Do NOT clear _abandoned_open here. Once a watchdog abandoned an in-flight
        # PortAudio open, a late C worker may still be inside InputStream()/start()
        # for the rest of the process lifetime of this WarmMic. Clearing the flag on
        # the next acquire would re-enable _pa_rescan() under that worker (Sol R2).
        if self._abandoned_open:
            raise RuntimeError(
                "Microphone backend is still recovering from a timed-out open; "
                "restart Wayfinder Aura before recording again"
            )
        if self._abandoned_close:
            raise MicrophoneRestartRequired(
                "Microphone backend got stuck releasing the previous stream; "
                "restart Wayfinder Aura before recording again"
            )
        try:
            self._open_chain()
        except PackagedCaptureStalled:
            # The subprocess has already been terminated safely. A PortAudio
            # rescan/retry would cross back into the raw-device deadlock path.
            raise
        except MicrophoneRestartRequired:
            self._abandoned_close = True
            raise  # do not rescan underneath an unsafe failed-stream cleanup
        except Exception as first_err:
            if self._abandoned_open:
                # A watchdog-abandoned open may still be inside PortAudio; terminating
                # the library here is worse than leaving a stale device table.
                raise first_err
            if not _pa_rescan():
                raise first_err
            # Re-resolve the user's saved mic by name against the FRESH device table.
            if self._resolve_device is not None:
                try:
                    fresh = self._resolve_device()
                    if fresh is not None:
                        self.device = fresh
                except Exception:
                    pass
            print("WarmMic: all inputs failed — rescanned PortAudio devices, retrying")
            self._open_chain()  # raises to the caller if the rescan didn't help

    def _open_chain(self) -> None:
        """Walk the fallback chain (configured -> system default -> None) once."""
        if should_use_packaged_capture():
            source_name = _pulse_source_for_preference(self.preferred_name)
            try:
                stream = open_packaged_capture(
                    self._callback,
                    self.target_sample_rate,
                    self.channels,
                    source_name=source_name,
                )
            except PackagedCaptureStalled:
                # A connected-but-stalled desktop graph must not be followed by
                # a raw ALSA open: that is the uncancellable AppImage deadlock.
                raise
            except PackagedCaptureUnavailable as exc:
                # Preserve ALSA-only distro compatibility when there is no
                # working PipeWire/Pulse server/client at all.
                print(f"WarmMic: packaged capture unavailable ({exc}); trying PortAudio")
            else:
                with self._lock:
                    self._stream = stream
                    self._recording_sample_rate = self.target_sample_rate
                print(
                    f"WarmMic: using {stream.backend} capture"
                    + (f" ({source_name})" if source_name else " (system default)")
                )
                return

        fallbacks: list[int | None] = []
        if self.device is not None:
            fallbacks.append(self.device)
        sys_default = _system_default_input_index()
        if sys_default is not None and sys_default not in fallbacks:
            fallbacks.append(sys_default)
        fallbacks.append(None)
        last_err = None
        for dev in fallbacks:
            def _probe_and_open(dev=dev):
                stream, rate, phases = _open_capture_stream(
                    dev, self.target_sample_rate, self.channels, self._callback,
                    rate_cache=self._sample_rate_cache,
                )
                if sys.platform == "darwin":
                    print(f"[Microphone Start] selection={phases['selection']:.3f}s "
                          f"prepare={phases['prepare']:.3f}s start={phases['start']:.3f}s "
                          f"attempts={phases['attempts']}", flush=True)
                return stream, rate
            try:
                # Cap the probe+open with a watchdog: a wedged device (e.g. a
                # '(null)'-state default source) hangs PortAudio here, and this runs
                # on the Tk main thread — uncapped, that hang freezes the whole app.
                # On timeout we abandon it and fall through to the next fallback.
                stream, rate = _run_with_timeout(_probe_and_open, _MIC_OPEN_TIMEOUT)
                with self._lock:
                    self._stream = stream
                    self._recording_sample_rate = rate
                    self.device = dev  # remember the working index — heals a stale/dead cached one
                return
            except TimeoutError as e:
                last_err = e
                self._abandoned_open = True
                print(f"WarmMic: device {dev} open timed out (>{_MIC_OPEN_TIMEOUT:.0f}s) — "
                      "likely a wedged PipeWire node; blocking further opens until restart")
                # PortAudio is process-global.  The timed-out C call is still alive
                # on the watchdog thread, so trying the system-default/None fallbacks
                # concurrently only creates more uncancellable opens and eventually
                # wedges PipeWire itself.  Fail this recording immediately and let a
                # process restart clear the one abandoned call.
                raise
            except MicrophoneRestartRequired:
                self._abandoned_close = True
                raise
            except Exception as e:
                last_err = e
                if dev is not None:
                    print(f"WarmMic: device {dev} failed to open ({e}); trying next input")
        raise last_err if last_err else RuntimeError("WarmMic: no audio input device could be opened")

    def acquire(self, sink: Callable) -> int | None:
        """Attach ``sink`` (a recorder's ``_audio_callback``) and ensure the stream is warm.

        Returns the device index that actually opened so the caller can heal its cached index.
        """
        # Never wait on a PortAudio close while owning _lock.  A normal close is
        # sub-millisecond; the bound exists for the CoreAudio stop deadlock seen
        # in the field.  Fail closed instead of freezing Tk or opening a second
        # stream beside a native teardown that may still be running.
        if not self._close_done.wait(_MIC_CLOSE_TIMEOUT):
            with self._lock:
                if _IS_WINDOWS and not self._closing_stream:
                    finished_late = True     # Windows: it did finish; retry
                else:
                    finished_late = False
                    self._abandoned_close = True
            if finished_late:
                return self.acquire(sink)
            raise MicrophoneRestartRequired(
                "Microphone backend got stuck releasing the previous stream; "
                "restart Wayfinder Aura before recording again"
            )

        close_inactive = False
        with self._lock:
            self._cancel_idle_timer()
            if self._abandoned_close:
                raise MicrophoneRestartRequired(
                    "Microphone backend got stuck releasing the previous stream; "
                    "restart Wayfinder Aura before recording again"
                )
            if self._closing_stream:
                # The close completed between Event.wait() and this lock only
                # when _closing_stream is false.  Seeing true here means a new
                # close won the race; retry through the bounded wait above.
                close_inactive = True
            elif self._stream is not None and not bool(
                getattr(self._stream, "active", True)
            ):
                close_inactive = True

            if not close_inactive:
                self._sink = sink
                self._first_frame_started_at = time.perf_counter()
                try:
                    if self._stream is None:
                        self._open()
                except Exception:
                    self._sink = None
                    self._first_frame_started_at = None
                    raise
                return self.device

        if close_inactive:
            # _close_stream atomically detaches the stale handle and performs
            # native teardown outside _lock.  A concurrent idle close may have
            # detached it already; either way the recursive acquire is bounded
            # by _close_done and cannot freeze the UI.
            closed = self._close_stream()
            if closed is False and _IS_WINDOWS:
                with self._lock:
                    stuck = self._abandoned_close
            else:
                stuck = False
            if stuck:
                # Just waited the full budget for it; fail now rather than
                # freezing the window a second time in the retry.
                raise MicrophoneRestartRequired(
                    "Microphone backend got stuck releasing the previous stream; "
                    "restart Wayfinder Aura before recording again"
                )
            return self.acquire(sink)

        # Kept for type checkers; every branch above returns or raises.
        raise RuntimeError("Microphone stream could not be acquired")

    def release(self) -> None:
        """Detach the current sink and arm the idle-close timer. Leaves the stream warm."""
        with self._lock:
            self._sink = None
            self._first_frame_started_at = None
            self._arm_idle_timer()

    def _arm_idle_timer(self) -> None:
        self._cancel_idle_timer()
        if self.idle_secs and self.idle_secs > 0:
            self._idle_timer = threading.Timer(self.idle_secs, self._on_idle)
            self._idle_timer.daemon = True
            self._idle_timer.start()

    def _cancel_idle_timer(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _on_idle(self) -> None:
        # Timer target. Only close if still idle — a recording may have re-acquired the mic
        # after the timer fired but before this ran.
        self._close_stream(only_if_idle=True)
        with self._lock:
            self._idle_timer = None

    def _notify_restart_required(self, reason: str) -> None:
        """Notify the app once, outside native audio and UI callback threads."""
        with self._lock:
            if _IS_WINDOWS and not self._abandoned_close:
                return  # the slow close already finished and recovered
            if self._restart_required_notified:
                return
            self._restart_required_notified = True
            callback = self._on_restart_required
        if callback is not None:
            try:
                callback(reason)
            except Exception:
                pass

    def _close_stream(self, *, only_if_idle: bool = False) -> bool:
        """Stop/close the PortAudio stream without double-close races.

        Atomically detach under ``_lock`` so concurrent callers cannot stop/close the
        same handle twice. ALSA's ``snd_async_del_handler`` / ``snd_pcm_close`` has
        SEGV'd when PortAudio tore down a stream that was already half-closed
        (live: 2026-07-13 Detect-key session after a mic rescan). Python
        try/except cannot catch SIGSEGV, so the only defense is never double-enter.

        Native teardown runs on a watchdog worker and never owns ``_lock``.
        CoreAudio has hung indefinitely in AudioOutputUnitStop; in that case
        this returns False and permanently quarantines the WarmMic so Tk stays
        responsive and no second PortAudio call races the stuck worker.
        """
        with self._lock:
            if only_if_idle and self._sink is not None:
                return True
            stream = self._stream
            if stream is None:
                return not self._closing_stream and not self._abandoned_close
            self._stream = None
            self._recording_sample_rate = None
            self._closing_stream = True
            self._close_done.clear()

        finished = threading.Event()

        def teardown() -> None:
            try:
                try:
                    # abort() is preferred when available: stop() can block
                    # waiting for the PortAudio callback thread while a
                    # rescan/terminate is racing.
                    abort = getattr(stream, "abort", None)
                    if callable(abort):
                        abort()
                    else:
                        stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            finally:
                recovered = False
                with self._lock:
                    self._closing_stream = False
                    finished.set()
                    if _IS_WINDOWS and self._abandoned_close:
                        # Windows: the close overran the watchdog but returned,
                        # so PortAudio is out of this stream and the mic can be
                        # used again without restarting the app.
                        self._abandoned_close = False
                        self._restart_required_notified = False
                        recovered = True
                self._close_done.set()
                if recovered:
                    print("WarmMic: the slow stream close finished; microphone available again")

        try:
            _run_with_timeout(teardown, _MIC_CLOSE_TIMEOUT)
        except TimeoutError:
            with self._lock:
                if _IS_WINDOWS and finished.is_set():
                    return True    # finished between the timeout and here
                self._abandoned_close = True
            reason = (
                "Microphone backend got stuck releasing the previous stream"
            )
            print(
                "WarmMic: stream close timed out "
                f"(>{_MIC_CLOSE_TIMEOUT:.0f}s) — quarantining PortAudio until restart"
            )
            self._notify_restart_required(reason)
            return False
        return True

    def close(self) -> None:
        """Stop and close the stream entirely (app shutdown, device change, force reset)."""
        with self._lock:
            self._cancel_idle_timer()
            self._sink = None
        self._close_stream()

    def set_device(self, device: int | None, preferred_name: str | None = None) -> None:
        """Point at a new device and drop the warm stream so the next acquire reopens on it."""
        with self._lock:
            self.device = device
            self.preferred_name = preferred_name
            self._sample_rate_cache.clear()
        self._close_stream()

    @property
    def in_use(self) -> bool:
        """True while a recorder currently holds the mic (a sink is attached)."""
        return self._sink is not None

    def rescan(self) -> bool:
        """Rebuild PortAudio's device table so a hotplugged mic becomes visible.

        PortAudio snapshots devices at init and never updates the table, so a mic plugged in
        after the app started is invisible until a re-init. A rescan invalidates open streams,
        so the warm stream is closed first; the next acquire() re-opens against the fresh table
        (via resolve_device). Serialized on the same lock as open/close. Refuses (returns False)
        while a recording holds the mic — call it between recordings. Returns True on success.
        Also refuses while an open was abandoned mid-flight (watchdog timeout) so we never
        ``_terminate()`` PortAudio under a still-running InputStream constructor.
        """
        with self._lock:
            if self._sink is not None:
                return False  # a recording is active — don't yank its stream
            if self._abandoned_open or self._abandoned_close:
                return False  # late open worker may still be inside PortAudio
            self._cancel_idle_timer()
        # Older adapters/tests override this legacy internal method without a
        # return value; only an explicit False means native teardown failed.
        if self._close_stream() is False:
            return False
        with self._lock:
            if (
                self._sink is not None
                or self._abandoned_open
                or self._abandoned_close
            ):
                return False
            return _pa_rescan()


class AudioRecorder:
    """Records audio to a temporary WAV file for transcription."""

    def __init__(
        self,
        sample_rate: int = 16000,
        channels: int = 1,
        device: int | None = None,
        preprocessing: bool | str = "light",
        warm_mic: "WarmMic | None" = None,
    ):
        """
        Initialize the audio recorder.

        Args:
            sample_rate: Target audio sample rate in Hz (default 16000 for whisper)
            channels: Number of audio channels (default 1 for mono)
            device: Audio input device index (None for default)
            preprocessing: Audio preprocessing level:
                - False or "off": No processing
                - True or "light": Only gain normalization (recommended)
                - "medium": Normalization + high-pass filter
                - "heavy": Full processing with noise gate
            warm_mic: Optional shared WarmMic. When given, this recorder does not own its own
                stream — it attaches to the warm stream on start() (instant capture) and detaches
                on stop(), instead of opening/closing a stream each time.
        """
        self.target_sample_rate = sample_rate  # What we want (for Whisper)
        self.channels = channels
        self.device = device
        self.recording_sample_rate = None  # Will be set when starting
        self._sample_rate_cache: dict = {}
        # Convert bool to level string for backwards compatibility
        if preprocessing is True:
            self.preprocessing = "light"
        elif preprocessing is False:
            self.preprocessing = "off"
        else:
            self.preprocessing = preprocessing
        self.frames: list[np.ndarray] = []
        self.stream: sd.InputStream | None = None
        self.warm_mic = warm_mic
        self._active = False
        self._temp_file: tempfile.NamedTemporaryFile | None = None
        self.last_peak: float = 0.0
        # When the current run of exact zeros began, after real sound; else None.
        self.zeros_since: float | None = None

    @property
    def sample_rate(self) -> int:
        """Return the current/target sample rate."""
        return self.recording_sample_rate or self.target_sample_rate

    def _audio_callback(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        """Callback function for sounddevice stream."""
        if status:
            print(f"Audio status: {status}")
        peak = float(np.max(np.abs(indata)))
        if peak > self.last_peak:
            self.last_peak = peak
        if peak or not self.last_peak:
            self.zeros_since = None
        elif self.zeros_since is None:
            self.zeros_since = time.monotonic()
        # Make a copy since indata is reused
        self.frames.append(indata.copy())

    def get_peak_amplitude(self) -> float:
        """Highest absolute sample seen since start() — compare to SILENCE_PEAK_THRESHOLD."""
        return self.last_peak

    def speech_activity(self) -> SpeechActivity:
        """The speech-activity verdict and levels for the captured audio."""
        if not self.frames:
            return analyze_speech_activity(np.empty(0, dtype=np.float32))
        return analyze_speech_activity(np.concatenate(self.frames, axis=0), self.sample_rate)

    def has_speech_activity(self) -> bool:
        """Whether captured audio looks like speech rather than stationary noise."""
        return self.speech_activity().has_speech

    def is_digital_silence(self) -> bool:
        """Whether the device delivered audio but every sample was exactly zero."""
        frames = self.frames
        return bool(frames) and all(audio_is_digital_silence(f) for f in frames)

    def start(self) -> None:
        """Start recording audio.

        If the configured device fails to open (a renumbered/disconnected index, or a JACK
        clone that errors with PaErrorCode -9999), fall back to the system default device so
        dictation still works instead of failing.
        """
        self.frames = []
        self.last_peak = 0.0
        self.zeros_since = None

        # Warm path: attach to the shared, already-open stream — capture is instant.
        if self.warm_mic is not None:
            self.device = self.warm_mic.acquire(self._audio_callback)
            self.recording_sample_rate = self.warm_mic.sample_rate
            self._active = True
            return

        fallbacks = []
        if self.device is not None:
            fallbacks.append(self.device)
        sys_default = _system_default_input_index()
        if sys_default is not None and sys_default not in fallbacks:
            fallbacks.append(sys_default)
        fallbacks.append(None)
        last_err = None
        for dev in fallbacks:
            try:
                self._open_stream(dev)
                self.device = dev
                self._active = True
                return
            except MicrophoneRestartRequired:
                raise
            except Exception as e:
                last_err = e
                if dev is not None:
                    print(f"Audio device {dev} failed to open ({e}); trying next input")
        raise last_err if last_err else RuntimeError("No audio input device could be opened")

    def _open_stream(self, device: int | None) -> None:
        self.stream, self.recording_sample_rate, _ = _open_capture_stream(
            device, self.target_sample_rate, self.channels, self._audio_callback,
            rate_cache=self._sample_rate_cache,
        )

        if self.recording_sample_rate != self.target_sample_rate:
            print(f"Note: Recording at {self.recording_sample_rate}Hz, will resample to {self.target_sample_rate}Hz")


    def stop(self, apply_preprocessing: bool | str | None = None) -> str:
        """
        Stop recording and save to a temporary WAV file.

        Args:
            apply_preprocessing: Override instance preprocessing setting
                Can be bool (True="light", False="off") or level string
            
        Returns:
            Path to the temporary WAV file containing the recording.
        """
        self._active = False
        if self.warm_mic is not None:
            self.warm_mic.release()  # detach, leave the stream warm for the next recording
        elif self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None

        if not self.frames:
            raise ValueError("No audio recorded")

        # Concatenate all frames
        audio_data = np.concatenate(self.frames, axis=0)
        
        # Flatten if needed (mono)
        if audio_data.ndim > 1:
            audio_data = audio_data.flatten()
        
        # Resample to target rate if needed (16kHz for Whisper)
        if self.recording_sample_rate and self.recording_sample_rate != self.target_sample_rate:
            audio_data = resample_audio(
                audio_data, 
                self.recording_sample_rate, 
                self.target_sample_rate
            )
        
        # Determine preprocessing level
        level = apply_preprocessing if apply_preprocessing is not None else self.preprocessing
        if level is True:
            level = "light"
        elif level is False:
            level = "off"
        
        # Apply preprocessing (using target sample rate)
        if level and level != "off":
            audio_data = preprocess_audio(audio_data, self.target_sample_rate, level=level)

        # Sanitize and clip even when preprocessing is Off. Out-of-range/invalid
        # floats otherwise wrap during int16 conversion and create loud corruption.
        audio_data = np.nan_to_num(audio_data, nan=0.0, posinf=1.0, neginf=-1.0)
        audio_int16 = (np.clip(audio_data, -1.0, 1.0) * 32767).astype(np.int16)

        # Create temporary WAV file under the app-owned private temp dir (0700).
        from wayfinder.utils.fs_security import get_app_temp_dir
        self._temp_file = tempfile.NamedTemporaryFile(
            suffix=".wav", delete=False, dir=str(get_app_temp_dir())
        )
        temp_path = self._temp_file.name
        # We only needed NamedTemporaryFile to reserve a unique path in the
        # private temp dir; the audio is written via wave.open below. Close the
        # reservation handle now: on Windows a lingering open handle keeps the
        # file locked, so the whisper-cli subprocess can't read it ("failed to
        # read audio file") and cleanup's unlink() also fails. POSIX tolerates
        # the concurrent handle, so closing here is safe on every platform.
        self._temp_file.close()

        # Write WAV file at target sample rate (16kHz for Whisper)
        try:
            with wave.open(temp_path, "wb") as wav_file:
                wav_file.setnchannels(self.channels)
                wav_file.setsampwidth(2)  # 16-bit = 2 bytes
                wav_file.setframerate(self.target_sample_rate)
                wav_file.writeframes(audio_int16.tobytes())
        except Exception:
            self.cleanup()   # a full disk: never leave half a recording behind
            raise

        return temp_path

    def cancel(self) -> None:
        """Stop capture and discard buffered audio without producing a WAV."""
        self._active = False
        if self.warm_mic is not None:
            self.warm_mic.release()
        elif self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None
        self.frames = []
        self.cleanup()

    def get_duration(self) -> float:
        """
        Get the duration of recorded audio in seconds.

        Returns:
            Duration in seconds, or 0 if no frames recorded.
        """
        if not self.frames:
            return 0.0
        total_frames = sum(f.shape[0] for f in self.frames)
        return total_frames / self.sample_rate

    def get_audio_level(self) -> float:
        """
        Get current audio level (RMS) for visual feedback.
        
        Returns:
            RMS level between 0.0 and 1.0
        """
        if not self.frames:
            return 0.0
        # Use last few frames for responsiveness
        recent_frames = self.frames[-5:] if len(self.frames) >= 5 else self.frames
        audio = np.concatenate(recent_frames, axis=0)
        rms = np.sqrt(np.mean(audio ** 2))
        return min(1.0, rms * 3)  # Scale up for visibility

    def cleanup(self) -> None:
        """Clean up temporary files."""
        if self._temp_file is not None:
            try:
                Path(self._temp_file.name).unlink(missing_ok=True)
            except Exception:
                pass
            self._temp_file = None

    def is_recording(self) -> bool:
        """Check if currently recording."""
        if self.warm_mic is not None:
            return self._active
        return self.stream is not None and self.stream.active


class ChunkedRecorder:
    """
    Records audio in chunks for indefinite duration sessions.
    
    Features:
    - Automatic chunk extraction at configurable intervals
    - Overlap between chunks to avoid cutting words
    - Background processing via callback
    - No maximum recording duration
    - Automatic resampling to 16kHz for Whisper compatibility
    """

    def __init__(
        self,
        sample_rate: int = 16000,
        channels: int = 1,
        device: int | None = None,
        preprocessing: bool | str = "light",
        chunk_duration: float = 30.0,
        chunk_overlap: float = 2.0,
        first_chunk_duration: float | None = None,
        on_chunk_ready: Callable[[str, int], None] | None = None,
        warm_mic: "WarmMic | None" = None,
    ):
        """
        Initialize the chunked audio recorder.

        Args:
            sample_rate: Target audio sample rate in Hz (default 16000 for whisper)
            channels: Number of audio channels (default 1 for mono)
            device: Audio input device index (None for default)
            preprocessing: Audio preprocessing level:
                - False or "off": No processing
                - True or "light": Only gain normalization (recommended)
                - "medium": Normalization + high-pass filter
                - "heavy": Full processing with noise gate
            chunk_duration: Duration of each chunk in seconds
            chunk_overlap: Overlap between chunks in seconds
            first_chunk_duration: Optional longer first boundary. Auto mode uses
                30 seconds here, then ``chunk_duration`` for later segments. If
                recording stops before this boundary, one final WAV is emitted.
            on_chunk_ready: Callback when a chunk is ready (path, chunk_index)
            warm_mic: Optional shared WarmMic. When given, this recorder attaches to the warm
                stream on start() (instant capture) instead of opening its own each time.
        """
        self.target_sample_rate = sample_rate  # What we want (for Whisper)
        self.recording_sample_rate = None  # Will be set when starting
        self._sample_rate_cache: dict = {}
        self.channels = channels
        self.device = device
        # Convert bool to level string for backwards compatibility
        if preprocessing is True:
            self.preprocessing = "light"
        elif preprocessing is False:
            self.preprocessing = "off"
        else:
            self.preprocessing = preprocessing
        self.chunk_duration = chunk_duration
        self.chunk_overlap = chunk_overlap
        self.first_chunk_duration = (
            float(first_chunk_duration)
            if first_chunk_duration is not None and first_chunk_duration > 0
            else float(chunk_duration)
        )
        self.on_chunk_ready = on_chunk_ready
        
        # Audio buffer (ring buffer style)
        self._buffer: list[np.ndarray] = []
        self._buffer_lock = threading.Lock()
        
        # Chunk management
        self._chunk_queue: queue.Queue = queue.Queue()
        self._chunk_index = 0
        self._last_chunk_end = 0  # Sample position of last chunk end
        
        # Recording state
        self._stream: sd.InputStream | None = None
        self.warm_mic = warm_mic
        self._active = False
        self._stop_event = threading.Event()
        self._chunk_thread: threading.Thread | None = None
        self._temp_files: list[str] = []
        self.last_peak: float = 0.0
        # When the current run of exact zeros began, after real sound; else None.
        self.zeros_since: float | None = None
        # Count of chunks that failed to save (resample/preprocess/WAV-write error).
        # A nonzero count means a section of audio was dropped; the app layer reads
        # this after stop() and surfaces it to the activity log so a mid-dictation
        # hole is traceable instead of silently vanishing.
        self.dropped_chunk_count: int = 0
        # Whether the latest save failed because the disk is full. A failed chunk
        # is tried again, so after stop() this means the end was not saved.
        self.disk_full: bool = False

        # Calculate samples (will be updated based on actual recording rate)
        self._chunk_samples = int(chunk_duration * sample_rate)
        self._first_chunk_samples = int(self.first_chunk_duration * sample_rate)
        self._overlap_samples = int(chunk_overlap * sample_rate)

    @property
    def sample_rate(self) -> int:
        """Return the current/target sample rate."""
        return self.recording_sample_rate or self.target_sample_rate

    def _audio_callback(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        """Callback function for sounddevice stream."""
        if status:
            print(f"Audio status: {status}")
        peak = float(np.max(np.abs(indata)))
        if peak > self.last_peak:
            self.last_peak = peak
        if peak or not self.last_peak:
            self.zeros_since = None
        elif self.zeros_since is None:
            self.zeros_since = time.monotonic()
        with self._buffer_lock:
            self._buffer.append(indata.copy())

    def get_peak_amplitude(self) -> float:
        """Highest absolute sample seen since start() — compare to SILENCE_PEAK_THRESHOLD."""
        return self.last_peak

    def speech_activity(self) -> SpeechActivity:
        """The speech-activity verdict and levels for the captured audio."""
        with self._buffer_lock:
            if not self._buffer:
                return analyze_speech_activity(np.empty(0, dtype=np.float32))
            audio = np.concatenate(self._buffer, axis=0)
        return analyze_speech_activity(audio, self.sample_rate)

    def has_speech_activity(self) -> bool:
        """Whether captured audio looks like speech rather than stationary noise."""
        return self.speech_activity().has_speech

    def is_digital_silence(self) -> bool:
        """Whether the device delivered audio but every sample was exactly zero."""
        with self._buffer_lock:
            frames = list(self._buffer)
        return bool(frames) and all(audio_is_digital_silence(f) for f in frames)

    def _get_total_samples(self) -> int:
        """Get total number of samples in buffer."""
        with self._buffer_lock:
            return sum(f.shape[0] for f in self._buffer)

    def _extract_chunk(self, start_sample: int, end_sample: int) -> np.ndarray | None:
        """Extract a chunk of audio from the buffer."""
        with self._buffer_lock:
            if not self._buffer:
                return None
            
            # Concatenate buffer
            all_audio = np.concatenate(self._buffer, axis=0)
            
            if end_sample > len(all_audio):
                return None
            
            return all_audio[start_sample:end_sample].copy()

    def _emit_ready_chunks(self) -> int:
        """Save and publish every complete chunk currently in the buffer.

        The first boundary can be longer than later chunks, which is how Auto
        stays one-shot for short recordings but begins background work at 30s.
        Returns the number emitted during this call.
        """
        emitted = 0
        while True:
            total_samples = self._get_total_samples()
            next_chunk_end = (
                self._first_chunk_samples
                if self._chunk_index == 0
                else self._last_chunk_end + self._chunk_samples
            )
            if total_samples < next_chunk_end:
                return emitted

            start = (
                0
                if self._chunk_index == 0
                else max(0, self._last_chunk_end - self._overlap_samples)
            )
            chunk_audio = self._extract_chunk(start, next_chunk_end)
            if chunk_audio is None:
                return emitted
            chunk_path = self._save_chunk(chunk_audio)
            if not chunk_path:
                return emitted

            chunk_index = self._chunk_index
            self._chunk_queue.put((chunk_path, chunk_index))
            if self.on_chunk_ready:
                try:
                    self.on_chunk_ready(chunk_path, chunk_index)
                except Exception as e:
                    print(f"Chunk callback error: {e}")

            self._chunk_index += 1
            self._last_chunk_end = next_chunk_end
            emitted += 1

    def _chunk_monitor_thread(self) -> None:
        """Background thread that monitors for ready chunks."""
        while not self._stop_event.is_set():
            self._emit_ready_chunks()
            # Small sleep to avoid busy waiting
            self._stop_event.wait(0.25)

    def _save_chunk(self, audio_data: np.ndarray) -> str | None:
        """Save a chunk to a temporary WAV file."""
        temp_path = None
        try:
            # Flatten if needed (mono)
            if audio_data.ndim > 1:
                audio_data = audio_data.flatten()
            
            # Resample to target rate if needed (16kHz for Whisper)
            if self.recording_sample_rate and self.recording_sample_rate != self.target_sample_rate:
                audio_data = resample_audio(
                    audio_data, 
                    self.recording_sample_rate, 
                    self.target_sample_rate
                )
            
            # Apply preprocessing based on level (using target sample rate)
            if self.preprocessing and self.preprocessing != "off":
                audio_data = preprocess_audio(audio_data, self.target_sample_rate, level=self.preprocessing)
            
            # Avoid invalid/out-of-range float wrap even with preprocessing Off.
            audio_data = np.nan_to_num(audio_data, nan=0.0, posinf=1.0, neginf=-1.0)
            audio_int16 = (np.clip(audio_data, -1.0, 1.0) * 32767).astype(np.int16)
            
            # Create temp file under app-owned private temp dir (0700).
            from wayfinder.utils.fs_security import get_app_temp_dir
            temp_file = tempfile.NamedTemporaryFile(
                suffix=f"_chunk{self._chunk_index}.wav",
                delete=False,
                dir=str(get_app_temp_dir()),
            )
            temp_path = temp_file.name
            # Close the reservation handle before writing via wave.open: on
            # Windows a lingering open handle locks the file so the whisper-cli
            # subprocess can't read the chunk. Harmless on POSIX.
            temp_file.close()
            self._temp_files.append(temp_path)
            
            # Write WAV at target sample rate (16kHz for Whisper)
            with wave.open(temp_path, "wb") as wav_file:
                wav_file.setnchannels(self.channels)
                wav_file.setsampwidth(2)
                wav_file.setframerate(self.target_sample_rate)
                wav_file.writeframes(audio_int16.tobytes())
            
            self.disk_full = False
            return temp_path
        except Exception as e:
            from wayfinder.core.download_guard import is_disk_full

            self.disk_full = is_disk_full(e)
            if temp_path in self._temp_files:
                # Half a chunk. Each retry makes a new file, so left alone these
                # would fill the last of the disk.
                self._temp_files.remove(temp_path)
                Path(temp_path).unlink(missing_ok=True)
            # A dropped chunk is a hole in the transcript. Count it so the app layer
            # can surface the loss to the activity log (the recorder stays UI-agnostic
            # — it does not know about the log file, only that a chunk was lost).
            self.dropped_chunk_count += 1
            print(f"Error saving chunk: {e}")
            return None

    def start(self) -> None:
        """Start chunked recording."""
        self._buffer = []
        self._chunk_index = 0
        self._last_chunk_end = 0
        self._temp_files = []
        self.last_peak = 0.0
        self.zeros_since = None
        self.dropped_chunk_count = 0
        self.disk_full = False
        self._stop_event.clear()
        
        # Clear queue
        while not self._chunk_queue.empty():
            try:
                self._chunk_queue.get_nowait()
            except queue.Empty:
                break
        
        if self.warm_mic is not None:
            # Warm path: attach to the shared open stream — capture is instant. Chunk sizes
            # come from the warm stream's actual rate, not the 16k target.
            self.device = self.warm_mic.acquire(self._audio_callback)
            self.recording_sample_rate = self.warm_mic.sample_rate
            self._chunk_samples = int(self.chunk_duration * self.recording_sample_rate)
            self._first_chunk_samples = int(
                self.first_chunk_duration * self.recording_sample_rate
            )
            self._overlap_samples = int(self.chunk_overlap * self.recording_sample_rate)
        else:
            # Open the audio stream. If the configured device fails (renumbered index, or a JACK
            # clone with PaErrorCode -9999), fall back to the system default so recording still
            # works instead of failing.
            _sys_default = _system_default_input_index()
            _devices = [self.device] if self.device is not None else []
            if _sys_default is not None and _sys_default not in _devices:
                _devices.append(_sys_default)
            _devices.append(None)
            _last_err = None
            for _dev in _devices:
                try:
                    self._stream, self.recording_sample_rate, _ = _open_capture_stream(
                        _dev, self.target_sample_rate, self.channels, self._audio_callback,
                        rate_cache=self._sample_rate_cache,
                    )
                    if self.recording_sample_rate != self.target_sample_rate:
                        print(f"Note: Recording at {self.recording_sample_rate}Hz, will resample to {self.target_sample_rate}Hz")
                    # Recalculate chunk samples based on actual recording rate
                    self._chunk_samples = int(self.chunk_duration * self.recording_sample_rate)
                    self._first_chunk_samples = int(
                        self.first_chunk_duration * self.recording_sample_rate
                    )
                    self._overlap_samples = int(self.chunk_overlap * self.recording_sample_rate)
                    self.device = _dev
                    break
                except MicrophoneRestartRequired:
                    raise
                except Exception as e:
                    _last_err = e
                    if _dev is not None:
                        print(f"Audio device {_dev} failed to open ({e}); falling back to system default")
            else:
                raise _last_err if _last_err else RuntimeError("Failed to open any audio input device")

        # Start chunk monitoring thread
        self._chunk_thread = threading.Thread(target=self._chunk_monitor_thread, daemon=True)
        self._chunk_thread.start()
        self._active = True

    def stop(self) -> tuple[str | None, list[str]]:
        """
        Stop recording and return final chunk and all chunk paths.
        
        Returns:
            Tuple of (final_chunk_path, list_of_all_chunk_paths)
        """
        self._active = False
        self._stop_event.set()

        if self.warm_mic is not None:
            self.warm_mic.release()  # detach, leave the stream warm for the next recording
        elif self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

        if self._chunk_thread is not None:
            self._chunk_thread.join(timeout=2.0)
            self._chunk_thread = None

        # Stop can land just after the Auto threshold but before the monitor's
        # next 250ms tick. Flush completed boundaries synchronously so a 30.1s
        # recording really does activate chunking instead of reverting to one
        # large final request by timing accident.
        self._emit_ready_chunks()
        
        # Save any remaining audio as final chunk
        final_path = None
        with self._buffer_lock:
            if self._buffer:
                all_audio = np.concatenate(self._buffer, axis=0)
                
                # Get remaining audio after last chunk. The overlap itself is not
                # new speech: if Stop lands exactly on a completed boundary, the old
                # code saved an overlap-only "final" WAV and asked Whisper to decode
                # it again. Tiny repeated tails are especially hallucination-prone.
                if self._chunk_index == 0:
                    # No chunks extracted yet, save everything
                    remaining = all_audio
                    new_sample_count = len(all_audio)
                else:
                    # Save from overlap point before last chunk end
                    start = max(0, self._last_chunk_end - self._overlap_samples)
                    remaining = all_audio[start:]
                    new_sample_count = max(0, len(all_audio) - self._last_chunk_end)
                
                # Require 0.5s of genuinely NEW audio. ``remaining`` includes the
                # overlap by design, so checking its total length accepts a tail that
                # contains no post-boundary samples at all.
                if new_sample_count > self.sample_rate * 0.5:
                    final_path = self._save_chunk(remaining)
        
        return final_path, self._temp_files.copy()

    def cancel(self) -> None:
        """Stop capture and delete every partial chunk without finalizing."""
        self._active = False
        self._stop_event.set()
        if self.warm_mic is not None:
            self.warm_mic.release()
        elif self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        if self._chunk_thread is not None:
            self._chunk_thread.join(timeout=2.0)
            self._chunk_thread = None
        with self._buffer_lock:
            self._buffer = []
        self.cleanup()

    def get_duration(self) -> float:
        """Get total duration of recorded audio in seconds."""
        return self._get_total_samples() / self.sample_rate

    def get_chunk_count(self) -> int:
        """Get number of chunks extracted so far."""
        return self._chunk_index

    def get_pending_chunks(self) -> list[tuple[str, int]]:
        """Get all pending chunks from the queue."""
        chunks = []
        while not self._chunk_queue.empty():
            try:
                chunks.append(self._chunk_queue.get_nowait())
            except queue.Empty:
                break
        return chunks

    def get_audio_level(self) -> float:
        """Get current audio level (RMS) for visual feedback."""
        with self._buffer_lock:
            if not self._buffer:
                return 0.0
            # Use last few frames for responsiveness
            recent_frames = self._buffer[-5:] if len(self._buffer) >= 5 else self._buffer
            audio = np.concatenate(recent_frames, axis=0)
            rms = np.sqrt(np.mean(audio ** 2))
            return min(1.0, rms * 3)

    def is_recording(self) -> bool:
        """Check if currently recording."""
        if self.warm_mic is not None:
            return self._active
        return self._stream is not None and self._stream.active

    def cleanup(self) -> None:
        """Clean up all temporary files."""
        for path in self._temp_files:
            try:
                Path(path).unlink(missing_ok=True)
            except Exception:
                pass
        self._temp_files = []


# =============================================================================
# Audio Calibration
# =============================================================================

class AudioCalibrationResult:
    """Results from audio calibration analysis."""
    
    def __init__(
        self,
        peak_level: float,
        rms_level: float,
        noise_floor: float,
        clipping_detected: bool,
        clipping_percentage: float,
        signal_to_noise: float,
        recommended_preprocessing: str,
        issues: list[str],
        recommendations: list[str],
    ):
        self.peak_level = peak_level
        self.rms_level = rms_level
        self.noise_floor = noise_floor
        self.clipping_detected = clipping_detected
        self.clipping_percentage = clipping_percentage
        self.signal_to_noise = signal_to_noise
        self.recommended_preprocessing = recommended_preprocessing
        self.issues = issues
        self.recommendations = recommendations
    
    @property
    def overall_quality(self) -> str:
        """Get overall audio quality assessment."""
        if self.clipping_detected and self.clipping_percentage > 1.0:
            return "poor"
        elif self.clipping_detected or self.signal_to_noise < 20:
            return "fair"
        elif self.signal_to_noise > 40 and not self.clipping_detected:
            return "excellent"
        else:
            return "good"
    
    @property
    def quality_icon(self) -> str:
        """Get icon for quality level."""
        icons = {
            "excellent": "✅",
            "good": "✅",
            "fair": "⚠️",
            "poor": "❌",
        }
        return icons.get(self.overall_quality, "❓")


def analyze_audio_calibration(
    audio_data: np.ndarray,
    sample_rate: int = 16000,
) -> AudioCalibrationResult:
    """
    Analyze recorded audio to detect issues and recommend settings.
    
    Args:
        audio_data: Audio samples as float32 array (-1.0 to 1.0)
        sample_rate: Sample rate in Hz
        
    Returns:
        AudioCalibrationResult with analysis and recommendations
    """
    # Flatten, sanitize, and handle an empty/invalid calibration capture without
    # crashing the settings UI.
    audio_data = np.asarray(audio_data, dtype=np.float32).reshape(-1)
    audio_data = np.nan_to_num(audio_data, nan=0.0, posinf=1.0, neginf=-1.0)
    issues = []
    recommendations = []
    if audio_data.size == 0:
        return AudioCalibrationResult(
            peak_level=0.0,
            rms_level=0.0,
            noise_floor=0.0,
            clipping_detected=False,
            clipping_percentage=0.0,
            signal_to_noise=0.0,
            recommended_preprocessing="light",
            issues=["No audio captured"],
            recommendations=["Check the selected microphone and try calibration again"],
        )
    
    # === Basic level analysis ===
    peak_level = float(np.max(np.abs(audio_data)))
    rms_level = float(np.sqrt(np.mean(audio_data ** 2)))
    
    # === Clipping detection ===
    # Samples very close to or at max level indicate clipping
    clipping_threshold = 0.99
    clipping_samples = np.sum(np.abs(audio_data) >= clipping_threshold)
    total_samples = len(audio_data)
    clipping_percentage = (clipping_samples / total_samples) * 100
    clipping_detected = clipping_percentage > 0.1  # More than 0.1% clipping
    
    # === Noise floor estimation ===
    # Individual waveform samples cross zero even in loud noise, so their 10th
    # percentile is not a noise floor. Use quiet 20ms frame RMS instead.
    frame_levels = _frame_rms(audio_data, sample_rate)
    noise_floor = (
        float(np.percentile(frame_levels, 20)) if frame_levels.size else rms_level
    )
    
    # Ensure noise floor isn't zero for SNR calculation
    noise_floor = max(noise_floor, 0.0001)
    
    # === Signal-to-noise ratio (rough estimate) ===
    # Use RMS as signal, noise floor as noise
    if noise_floor > 0:
        signal_to_noise = 20 * np.log10(rms_level / noise_floor) if rms_level > noise_floor else 0
    else:
        signal_to_noise = 60  # Assume good if noise floor is 0
    
    # === Issue detection and recommendations ===
    
    # Clipping issues
    if clipping_percentage > 5.0:
        issues.append(f"Severe clipping detected ({clipping_percentage:.1f}% of samples)")
        recommendations.append("Turn down your microphone gain significantly")
        recommendations.append("Move the microphone further from your mouth")
    elif clipping_percentage > 1.0:
        issues.append(f"Clipping detected ({clipping_percentage:.1f}% of samples)")
        recommendations.append("Turn down your microphone gain slightly")
    elif clipping_detected:
        issues.append(f"Minor clipping detected ({clipping_percentage:.2f}% of samples)")
        recommendations.append("Consider reducing microphone gain")
    
    # Signal level issues
    if peak_level < 0.1:
        issues.append("Signal is very quiet")
        recommendations.append("Turn up your microphone gain")
        recommendations.append("Move closer to the microphone")
    elif peak_level < 0.3:
        issues.append("Signal is somewhat quiet")
        recommendations.append("Consider turning up microphone gain slightly")
    
    # Noise floor issues
    if noise_floor > 0.05:
        issues.append("High background noise detected")
        recommendations.append("Try to reduce background noise in your environment")
        recommendations.append("Use a noise gate or 'Heavy' audio preprocessing")
    elif noise_floor > 0.02:
        issues.append("Moderate background noise")
        recommendations.append("Consider using 'Medium' audio preprocessing")
    
    # === Determine recommended preprocessing ===
    if clipping_detected and clipping_percentage > 1.0:
        # Digital processing cannot reconstruct samples already flattened at capture.
        recommended_preprocessing = "off"
        recommendations.insert(0, "Processing cannot repair clipping — reduce microphone gain first")
    elif noise_floor > 0.05:
        # Very noisy - use the soft frame gate after rumble filtering.
        recommended_preprocessing = "heavy"
    elif noise_floor > 0.02:
        # Moderate noise - remove low-frequency rumble without gating words.
        recommended_preprocessing = "medium"
    elif peak_level < 0.2:
        # Quiet signal - normalization will help
        recommended_preprocessing = "light"
        if "Consider turning up microphone gain" not in recommendations:
            recommendations.append("Audio normalization will boost your signal")
    else:
        # Normal signal - light preprocessing is fine
        recommended_preprocessing = "light"
    
    # Add positive feedback if everything looks good
    if not issues:
        if signal_to_noise > 40:
            issues.append("Excellent audio quality!")
        elif signal_to_noise > 30:
            issues.append("Good audio quality")
        else:
            issues.append("Audio quality is acceptable")
    
    return AudioCalibrationResult(
        peak_level=peak_level,
        rms_level=rms_level,
        noise_floor=noise_floor,
        clipping_detected=clipping_detected,
        clipping_percentage=clipping_percentage,
        signal_to_noise=signal_to_noise,
        recommended_preprocessing=recommended_preprocessing,
        issues=issues,
        recommendations=recommendations,
    )


class AudioCalibrator:
    """
    Records and analyzes audio for calibration purposes.
    
    Usage:
        calibrator = AudioCalibrator(device=device_id)
        calibrator.start()
        # ... wait for user to speak ...
        result = calibrator.stop_and_analyze()
        print(result.recommendations)
    """
    
    def __init__(
        self,
        sample_rate: int = 16000,
        device: int | None = None,
    ):
        self.target_sample_rate = sample_rate
        self.device = device
        self.recording_sample_rate = None
        self._sample_rate_cache: dict = {}
        self._frames: list[np.ndarray] = []
        self._stream: sd.InputStream | None = None
    
    def _audio_callback(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        """Callback for audio stream."""
        if status:
            print(f"Audio calibration status: {status}")
        self._frames.append(indata.copy())
    
    def start(self) -> None:
        """Start recording for calibration."""
        self._frames = []
        
        self._stream, self.recording_sample_rate, _ = _open_capture_stream(
            self.device, self.target_sample_rate, 1, self._audio_callback,
            rate_cache=self._sample_rate_cache,
        )
    
    def stop_and_analyze(self) -> AudioCalibrationResult:
        """Stop recording and analyze the audio."""
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        
        if not self._frames:
            # Return empty result
            return AudioCalibrationResult(
                peak_level=0,
                rms_level=0,
                noise_floor=0,
                clipping_detected=False,
                clipping_percentage=0,
                signal_to_noise=0,
                recommended_preprocessing="light",
                issues=["No audio recorded"],
                recommendations=["Try recording again"],
            )
        
        # Concatenate frames
        audio_data = np.concatenate(self._frames, axis=0)
        
        # Flatten if multi-channel
        if audio_data.ndim > 1:
            audio_data = audio_data.flatten()
        
        # Resample if needed
        if self.recording_sample_rate != self.target_sample_rate:
            audio_data = resample_audio(
                audio_data,
                self.recording_sample_rate,
                self.target_sample_rate,
            )
        
        return analyze_audio_calibration(audio_data, self.target_sample_rate)
    
    def get_current_level(self) -> float:
        """Get current audio level for live feedback."""
        if not self._frames:
            return 0.0
        recent_frames = self._frames[-5:] if len(self._frames) >= 5 else self._frames
        audio = np.concatenate(recent_frames, axis=0)
        rms = np.sqrt(np.mean(audio ** 2))
        return min(1.0, rms * 3)
    
    def get_duration(self) -> float:
        """Get duration of recorded audio in seconds."""
        if not self._frames:
            return 0.0
        total_samples = sum(f.shape[0] for f in self._frames)
        rate = self.recording_sample_rate or self.target_sample_rate
        return total_samples / rate
    
    def is_recording(self) -> bool:
        """Check if currently recording."""
        return self._stream is not None and self._stream.active
