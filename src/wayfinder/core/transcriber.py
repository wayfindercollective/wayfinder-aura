"""
Transcription module for Wayfinder Aura.
Supports multiple backends: whisper.cpp (with Vulkan GPU) and Faster-Whisper (with ROCm).
"""

import contextlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Optional

from wayfinder.config import IS_FLATPAK, free_whisper_model_fallback
from wayfinder.core import parakeet
from wayfinder.utils.hostexec import bundle_binary_env
from wayfinder.utils.loopback_http import urlopen_loopback
from wayfinder.utils.macos_ggml_env import whisper_metal_env
from wayfinder.utils.child_supervisor import (
    HelperNotStarted, HelpersClosed, bind_to_app_lifetime, helper_budget_shortened,
    refuse_spawns_when, run_tracked,
    signal_supervised, spawn_supervised, wait_supervised,
)
from wayfinder.utils.platform import subprocess_no_window_kwargs
from wayfinder.utils.timeout import carry_into_workers

# subprocess kwargs that hide the child console window on Windows (empty on
# POSIX). Every whisper-cli / whisper-server spawn below splats it so no stray
# terminal appears.
_NO_WINDOW = subprocess_no_window_kwargs()


# Developer vocabulary - common terms that Whisper often mishears
# These get added to the prompt when output_tone is "dev" to improve recognition
DEV_VOCABULARY = [
    # Git terminology
    "main", "dev", "master", "branch", "branches", "merge", "commit", "commits",
    "push", "pull", "fetch", "rebase", "checkout", "stash", "cherry-pick",
    "upstream", "origin", "remote", "clone", "fork", "diff", "HEAD", "staging",
    "repo", "repository", "git", "GitHub", "GitLab", "Bitbucket",
    # AI models and tools: names Whisper has no spelling for. In Minimal, Turbo
    # Q5 wrote "Quen" for Qwen and "Alima" for Ollama; with them in the Dev
    # prompt it wrote both right. Grok and Groq sound alike: both listed, so
    # neither is ever respelled as the other.
    "Qwen", "Ollama", "Gemma", "DeepSeek", "Grok", "Groq", "kubectl",
    # Common commands
    "npm", "npx", "yarn", "pnpm", "pip", "cargo", "brew", "apt", "sudo",
    "cd", "ls", "mkdir", "rm", "mv", "cp", "grep", "sed", "awk", "curl", "wget",
    # Languages, formats and jargon
    "API", "REST", "GraphQL", "JSON", "YAML", "TOML", "XML", "HTML", "CSS",
    "TypeScript", "JavaScript", "Python", "Rust", "Go", "Java", "C++",
    "async", "await", "const", "var", "localhost", "fullstack", "frontend", "backend",
    "Docker", "Kubernetes", "CI", "CD",
    # File paths / extensions
    ".js", ".ts", ".py", ".rs", ".go", ".json", ".yaml", ".yml", ".md",
    "src", "lib", "bin", "node_modules", "package.json", "requirements.txt",
    # Plain-English programming words Whisper already spells right: last, so
    # they are the first to fall out of the prompt budget.
    "function", "class", "method", "variable", "let", "import", "export",
    "module", "package", "server", "client", "deploy", "production", "debug",
    "console", "log", "error", "exception", "stack trace",
    # More names Whisper mostly knows, here so a lowercased one gets its
    # spelling back ("pytorch" -> "PyTorch"); in the prompt when there is room.
    "Claude", "Anthropic", "OpenAI", "ChatGPT", "Gemini", "Llama", "Mistral",
    "Copilot", "PyTorch", "CUDA", "llama.cpp", "whisper.cpp", "Postgres", "Neovim",
]

# Casual vocabulary - informal terms that Whisper tends to formalize
# These get added to the prompt when output_tone is "casual" to preserve casual speech
CASUAL_VOCABULARY = [
    # Contractions/informal speech
    "gonna", "wanna", "gotta", "kinda", "sorta", "coulda", "shoulda", "woulda",
    "dunno", "lemme", "gimme", "gotcha", "ya", "yep", "yup", "nope", "nah",
    # Casual affirmatives/responses  
    "yeah", "okay", "ok", "alright", "cool", "awesome", "nice", "sweet",
    "sure", "totally", "definitely", "absolutely", "exactly", "right",
    # Casual connectors
    "cuz", "cause", "tho", "tho", "btw", "tbh", "idk", "imo",
    # Casual expressions
    "like", "literally", "basically", "honestly", "actually", "seriously",
    "pretty much", "kind of", "sort of", "you know", "I mean", "I guess",
]


class TranscriptionError(Exception):
    """Raised when transcription fails."""
    pass


class ServerStartSuperseded(TranscriptionError):
    """A whisper-server startup was cancelled by a later shutdown or switch."""


class CoreMLNotLoaded(TranscriptionError):
    """A Core ML server serves only once it is loaded; see _ready_only_fallback."""


# The token of the dictation this thread's requests belong to: see
# dictation_requests().
_dictation = threading.local()


@contextlib.contextmanager
def dictation_requests(token: Optional[int]):
    """Run a dictation's requests under *token*, the abandonment count taken
    when the dictation began (WhisperServerBackend.request_token()). A
    retirement after that stops every one of them: a re-heard chunk, the
    Metal twin, whisper-cli and its CPU retry included (Sol mac r6). An
    enclosing scope keeps its own token."""
    if token is None or getattr(_dictation, "token", None) is not None:
        yield
        return
    _dictation.token = token
    try:
        yield
    finally:
        _dictation.token = None


# What one decode sent Whisper, per thread (a dictation's chunks decode on
# their own threads). Every decoder builds its request prompt through
# _request_prompt(), so a server, its Core ML stand-in and the whisper-cli
# fallback all obey one unprompted switch, and whichever of them actually ran
# reports the prompt and vocabulary it sent (Sol echo r2).
_decode = threading.local()


def _request_prompt(backend, context: str = "", one_window: bool = True) -> str:
    """The prompt *backend* sends for this request; "" inside _decoding(unprompted=True).

    whisper.cpp gets none for a recording longer than the 30 s it hears at once
    (one_window False): a prompt there now and then makes it drop whole windows.
    Measured 2026-12-24, 40 LibriSpeech speakers of 60-150 s, base.en: 5.8% word
    errors and 1 lost passage with the stock prompt, 12.9% and 11 with eight
    vocabulary terms, 3.9% and none without a prompt.
    """
    unprompted = getattr(_decode, "unprompted", False) or not one_window
    prompt = "" if unprompted else backend._build_prompt(context)
    _decode.sent = (prompt, [str(t) for t in (getattr(backend, "custom_vocabulary", None) or [])])
    return prompt


@contextlib.contextmanager
def _decoding(unprompted: bool = False):
    """Scope one decode: an unprompted one sends no prompt, vocabulary or
    context from any decoder it reaches. _sent_vocabulary() then tells what
    the decoder that ran last actually sent."""
    previous = getattr(_decode, "unprompted", False)
    _decode.unprompted = previous or unprompted
    _decode.sent = None
    try:
        yield
    finally:
        _decode.unprompted = previous


def _sent_vocabulary() -> list:
    """The vocabulary terms in the prompt of the last decode in this scope.

    Every decoder joins a contiguous tail of its custom_vocabulary with ", "
    (the server keeps the last 60, whisper-cli all of them, Groq none when
    they would not fit), so the longest such tail in the sent prompt is it.
    """
    sent = getattr(_decode, "sent", None)
    if not sent:
        return []
    prompt, vocabulary = sent
    for size in range(len(vocabulary), 0, -1):
        if ", ".join(vocabulary[-size:]) in prompt:
            return vocabulary[-size:]
    return []


def _retired_dictation() -> bool:
    """Whether this thread runs the requests of a dictation the app retired."""
    token = getattr(_dictation, "token", None)
    return token is not None and token != WhisperServerBackend._abandoned


def _check_dictation() -> None:
    """Right before a load, an inference or a request: none for a retired dictation."""
    if _retired_dictation():
        raise RequestAbandoned("the dictation was retired")


class RequestAbandoned(TranscriptionError):
    """The app retired this dictation (see WhisperServerBackend.abandon_requests):
    nothing may start, stop, retry, salvage or count on its behalf."""


class HelperRefused(RequestAbandoned, HelpersClosed):
    """A tracked helper refused because its dictation was retired. To the
    dictation it is RequestAbandoned; to a probe it is HelpersClosed, which
    learns and caches nothing, as for a helper Quit refused (Sol mac r10)."""


def _refuse_a_retired_helper() -> None:
    """No tracked helper (whisper-cli, llama-simple, a GPU or flag probe)
    starts for a retired dictation, whatever its caller waited on after its
    own check."""
    if _retired_dictation():
        raise HelperRefused("the dictation was retired: no helper for it")


refuse_spawns_when(_refuse_a_retired_helper)


def _carry_dictation(fn):
    """*fn*, to run on another thread under this thread's dictation, with a
    check first: a retirement while that thread waited to run stops it there,
    and its own helpers and checks see the dictation (Sol mac r11)."""
    token = getattr(_dictation, "token", None)
    if token is None:
        return fn

    def carried(*args, **kwargs):
        with dictation_requests(token):
            _check_dictation()
            return fn(*args, **kwargs)
    return carried


def _dictation_cancelled():
    """For a step another thread runs later on this dictation's behalf (a
    restart): whether the app has retired the dictation since."""
    token = getattr(_dictation, "token", None)
    return lambda: token is not None and token != WhisperServerBackend._abandoned


carry_into_workers(_carry_dictation)


def _expand_path(value: object) -> str:
    """Expand a config path without letting None/blank masquerade as cwd."""
    if value is None:
        return ""
    return os.path.expanduser(str(value).strip())


def _existing_file(value: object) -> bool:
    path = _expand_path(value)
    if not path:
        return False
    if path.startswith("/app/") and not IS_FLATPAK:
        return False
    p = Path(path)
    return p.exists() and not p.is_dir()


def _first_existing_file(candidates: list[object]) -> str | None:
    for candidate in candidates:
        path = _expand_path(candidate)
        if _existing_file(path):
            return path
    return None


def _which_runtime_file(name: str) -> str | None:
    """Return a PATH lookup result, ignoring Flatpak-bundled paths outside Flatpak."""
    found = shutil.which(name)
    if found and (IS_FLATPAK or not found.startswith("/app/")):
        return found
    return None


def _resolve_whisper_cli_binary(configured: object) -> str:
    """Return a real whisper-cli when possible, even if config saved a blank path."""
    from wayfinder.utils.runtime_assets import find_whisper_binary

    bundled_or_discovered = find_whisper_binary({"whisper_binary": configured})
    if bundled_or_discovered:
        return bundled_or_discovered

    candidates: list[object] = [
        configured,
        "~/whisper.cpp/build/bin/whisper-cli",
        "/usr/bin/whisper-cli",
        "/usr/local/bin/whisper-cli",
        "/opt/homebrew/bin/whisper-cli",
        _which_runtime_file("whisper-cli"),
    ]
    if IS_FLATPAK:
        candidates.insert(2, "/app/bin/whisper-cli")
    found = _first_existing_file(candidates)
    if found:
        return found
    configured_path = _expand_path(configured)
    if configured_path and (IS_FLATPAK or not configured_path.startswith("/app/")):
        return configured_path
    return os.path.expanduser("~/whisper.cpp/build/bin/whisper-cli")


def _derive_whisper_server_binary(cli_binary: str) -> str:
    if cli_binary and "whisper-cli" in cli_binary:
        return cli_binary.replace("whisper-cli", "whisper-server")
    return os.path.expanduser("~/whisper.cpp/build/bin/whisper-server")


# Whisper hears audio in 30 s windows, so a long recording needs time for each
# one. ASSUMPTION: 15 s per window after the first; the slowest figure we have
# is about 8.5 s (docs/WINDOWS-FROM-MACOS.md, Turbo Q5 on 12 CPU threads).
EXTRA_WINDOW_S = 15.0


def extra_windows(seconds: Optional[float]) -> int:
    """How many 30 s Whisper windows *seconds* of audio needs beyond the first."""
    return max(0, math.ceil((seconds or 0.0) / 30.0) - 1)


def _extra_audio_time(audio_path: str) -> float:
    """What each time limit gains for a recording longer than one window."""
    from wayfinder.core.recorder import get_wav_duration_seconds

    return EXTRA_WINDOW_S * extra_windows(get_wav_duration_seconds(audio_path))


class TranscriptionBackend(ABC):
    """Abstract base class for transcription backends."""
    
    @abstractmethod
    def transcribe(self, audio_path: str, context: str = "") -> str:
        """Transcribe an audio file to text.
        
        Args:
            audio_path: Path to the audio file
            context: Optional context from previous transcription for continuity
        """
        pass
    
    @abstractmethod
    def is_available(self) -> bool:
        """Check if this backend is available/installed."""
        pass
    
    @abstractmethod
    def get_name(self) -> str:
        """Return the display name of this backend."""
        pass
    
    @abstractmethod
    def supports_gpu(self) -> bool:
        """Check if GPU acceleration is available for this backend."""
        pass


# Machines where the GPU (Vulkan) whisper binary crashed route transcriptions to the
# sibling CPU binary, keyed by original binary path. Not persisted across sessions:
# a Mesa/driver update can fix Vulkan, and the next session retries GPU automatically.
# Within a session, a background recovery probe (see _maybe_probe_gpu_recovery) keeps
# re-testing the GPU binary on an exponential-backoff schedule and lifts the fallback
# the moment it works again — so a transient GPU reset doesn't pin a long session to CPU.
_CPU_FALLBACK_ACTIVE: dict = {}

# Per-binary retry bookkeeping: {"failures": int, "next_retry": epoch_seconds}.
# Kept (with halved failure count) after a successful restore so a flapping GPU
# climbs the backoff ladder instead of crash-looping a user's dictations.
_gpu_retry_state: dict = {}
_GPU_RETRY_BASE_SECONDS = 60.0
_GPU_RETRY_CAP_SECONDS = 1800.0

_gpu_probe_lock = threading.Lock()
_gpu_probe_inflight = False

# Serializes read-modify-write on _gpu_retry_state / _CPU_FALLBACK_ACTIVE. These
# globals are mutated from both chunk-transcription workers (transcription_executor
# has 2 workers) and the background GPU-probe thread; without this lock, concurrent
# GPU failures can lose failure-count increments and mis-time the retry backoff.
_gpu_state_lock = threading.Lock()

# Optional app-level logger (the UI activity log). The transcriber works fine
# without one — events still go to stdout.
_gpu_event_logger: Optional[Callable[[str], None]] = None


def set_gpu_event_logger(callback: Optional[Callable[[str], None]]) -> None:
    """Register an app-level logger for GPU fallback/restore events.

    The app passes its activity-log method so users SEE "GPU went down / GPU
    restored" instead of it disappearing into stdout.
    """
    global _gpu_event_logger
    _gpu_event_logger = callback


def _log_gpu_event(message: str) -> None:
    print(f"[Transcription] {message}")
    callback = _gpu_event_logger
    if callback is not None:
        try:
            callback(message)
        except Exception:
            pass  # a dying UI must never break transcription


def _fmt_delay(seconds: float) -> str:
    return f"{int(seconds)}s" if seconds < 120 else f"{int(seconds // 60)}m"


def _schedule_gpu_retry(binary: str, cancelled=None, cpu_binary=None) -> Optional[float]:
    """Record a GPU failure and compute the next retry time. Returns the delay,
    or None, changing nothing, when *cancelled* says so under the lock: a
    retired dictation's failure, its wait for this lock included (Sol mac
    r12). With *cpu_binary*, the CPU fallback is memoized in the same step."""
    with _gpu_state_lock:
        if cancelled is not None and cancelled():
            return None
        if cpu_binary is not None:
            _CPU_FALLBACK_ACTIVE[binary] = cpu_binary
        state = _gpu_retry_state.setdefault(binary, {"failures": 0, "next_retry": 0.0})
        state["failures"] += 1
        # Clamp the exponent: the delay saturates at _GPU_RETRY_CAP_SECONDS by ~6
        # failures (60 * 2**5 > cap), and an unbounded left-shift overflows float on
        # a pathologically flapping GPU (OverflowError past ~1000 failures in one
        # session). Clamping past-cap exponents leaves normal backoff unchanged.
        exp = min(state["failures"] - 1, 32)
        delay = min(_GPU_RETRY_BASE_SECONDS * (2 ** exp), _GPU_RETRY_CAP_SECONDS)
        state["next_retry"] = time.time() + delay
        return delay


def _cpu_fallback_binary(binary: str) -> Optional[str]:
    """Sibling CPU-only whisper build (e.g. /app/bin/whisper-cli-cpu), if bundled.

    The Flatpak ships whisper-cli (Vulkan) + whisper-cli-cpu (CPU baseline); from-source
    installs usually have only one binary, so this returns None there.
    """
    if not binary or binary.endswith("-cpu"):
        return None
    if sys.platform == "win32":
        # whisper-vulkan\whisper-cli.exe -> whisper\whisper-cli.exe (utils/windows_whisper.py)
        from wayfinder.utils.windows_whisper import cpu_twin

        twin = cpu_twin(binary)
        if twin:
            return twin
    p = Path(binary)
    candidate = p.with_name(p.name + "-cpu")
    return str(candidate) if candidate.is_file() else None


class WhisperCppBackend(TranscriptionBackend):
    """
    Whisper.cpp backend for transcription.
    Supports CPU and GPU (Vulkan/CUDA) acceleration.
    """

    # The most a GPU attempt with a CPU attempt behind it may take, before the
    # long-recording allowance. None: the full time limit.
    GPU_ATTEMPT_LIMIT: Optional[float] = None

    def __init__(
        self,
        whisper_binary: str = "~/whisper.cpp/build/bin/whisper-cli",
        model_path: str = "~/whisper.cpp/models/ggml-base.en.bin",
        prompt: str = "I'm going to talk about what I've been working on today. The project is coming along well, and I don't think we'll have any issues. Let's take a look at the details and see what needs to happen next.",
        threads: int = 6,
        timeout: int = 120,
        use_gpu: bool = False,
        gpu_layers: int = 0,
        # Accuracy enhancement parameters
        beam_size: int = 5,
        best_of: int = 3,
        language: str = "en",
        entropy_threshold: float = 2.6,
        no_speech_threshold: float = 0.5,
        temperature: float = 0.0,
        temperature_fallback: float = 0.0,  # Increment if decoding fails (0 = disabled)
        # Vocabulary and suppression
        custom_vocabulary: list = None,
        suppress_nst: bool = False,  # Suppress non-speech tokens (can drop words if True)
    ):
        self.whisper_binary = _expand_path(whisper_binary)
        self.model_path = _expand_path(model_path)
        self.prompt = prompt
        self.threads = threads
        self.timeout = timeout
        self.use_gpu = use_gpu
        self.gpu_layers = gpu_layers
        self.beam_size = beam_size
        self.best_of = best_of
        self.language = language
        self.entropy_threshold = entropy_threshold
        self.no_speech_threshold = no_speech_threshold
        self.temperature = temperature
        self.temperature_fallback = temperature_fallback
        self.custom_vocabulary = custom_vocabulary or []
        self.suppress_nst = suppress_nst
        
        # Cache GPU support check
        self._gpu_supported: Optional[bool] = None
    
    def _build_prompt(self, context: str = "") -> str:
        """
        Build the final prompt intelligently based on available context.
        
        Strategy:
        - First chunk (no context): Use base prompt + custom vocabulary
        - Subsequent chunks: Use chunk context + custom vocabulary
          (real speech is better context than a generic prompt)
        """
        parts = []
        
        if context:
            # We have real context from previous chunk - use it instead of base prompt
            # This gives Whisper actual speech patterns to continue from
            context_snippet = context.strip()[-200:] if len(context) > 200 else context.strip()
            parts.append(context_snippet)
        else:
            # First chunk - use base prompt to establish style
            if self.prompt:
                parts.append(self.prompt)
        
        # Always include custom vocabulary (user's specific terms/names)
        if self.custom_vocabulary:
            vocab_str = ", ".join(self.custom_vocabulary)
            parts.append(vocab_str)
        
        return " ".join(parts) if parts else ""
    
    def get_name(self) -> str:
        return "whisper.cpp"
    
    def is_available(self) -> bool:
        """Check if whisper.cpp binary exists."""
        return _existing_file(self.whisper_binary)
    
    def supports_gpu(self) -> bool:
        """
        Check if the whisper.cpp binary was compiled with GPU support.
        Runs whisper-cli --help and checks for GPU-related flags.
        In Vulkan builds, GPU is enabled by default and --no-gpu disables it.
        """
        if self._gpu_supported is not None:
            return self._gpu_supported
        
        if not self.is_available():
            self._gpu_supported = False
            return False
        
        try:
            result = run_tracked(
                [self.whisper_binary, "--help"],
                capture_output=True,
                text=True,
                timeout=5,
                env=bundle_binary_env(whisper_metal_env(gpu=False)),
                **_NO_WINDOW,
            )
            # Check for GPU-related flags in help output
            # Vulkan builds have --no-gpu (GPU on by default)
            # Older builds might have -ngl or --gpu-layers
            help_text = result.stdout + result.stderr
            self._gpu_supported = (
                "--no-gpu" in help_text or 
                "-ngl" in help_text or 
                "--gpu-layers" in help_text
            )
            return self._gpu_supported
        except HelpersClosed:
            return False  # refused or cut short by Quit: learned nothing, cache nothing
        except subprocess.TimeoutExpired:
            # Its time counts the helper's watcher start too: a slow start
            # says nothing about the binary, so a later call asks again.
            return False
        except Exception:
            self._gpu_supported = False
            return False
    
    def _supported_flags(
        self, probe_timeout: float = 5, binary: str | None = None
    ) -> set:
        """Long options the actual whisper-cli accepts (parsed from --help, cached).

        The Flatpak bundles whisper.cpp v1.7.2, which lacks --no-speech-thold and --suppress-nst
        that newer host builds expose. Passing an unknown flag makes whisper-cli print usage and
        transcribe NOTHING (a silent '' result -> "no dictation output"). Filtering the command
        to supported flags keeps it working across the bundled binary and a newer host one. Fails
        OPEN (empty set => no filtering) so flags are never stripped on a binary we couldn't
        introspect.
        """
        cached = getattr(self, "_supported_flags_cache", None)
        if cached is not None:
            return cached
        flags = set()
        try:
            import re
            h = run_tracked(
                [binary or self.whisper_binary, "--help"],
                capture_output=True, text=True, timeout=probe_timeout,
                env=bundle_binary_env(whisper_metal_env(gpu=False)),
                **_NO_WINDOW,
            )
            flags = set(re.findall(r"--[a-z][a-z0-9-]+", (h.stdout or "") + (h.stderr or "")))
        except subprocess.TimeoutExpired:
            # A deadline-truncated probe learned nothing — return empty for THIS call
            # but do NOT cache it, so a later unhurried call can still introspect.
            return set()
        except HelpersClosed:
            # Refused or cut short by Quit: no answer. Not an empty set, which
            # would fail open and run the CLI with flags it may not have.
            raise
        except Exception:
            pass
        self._supported_flags_cache = flags
        return flags

    def transcribe(self, audio_path: str, context: str = "", deadline: float = None) -> str:
        """
        Transcribe an audio file using whisper.cpp.

        Args:
            audio_path: Path to the WAV file to transcribe
            context: Optional context from previous transcription for continuity
            deadline: Optional absolute time.monotonic() deadline. When set (the
                whisper-server salvage path passes it), EACH GPU→CPU attempt is
                clamped to the time remaining so a salvage cascade cannot overrun the
                caller's recovery budget / the PROCESSING watchdog. None = full timeout.

        Returns:
            Transcribed text string

        Raises:
            TranscriptionError: If transcription fails
        """
        abandoned_at = self._check_start()
        self._check_files(audio_path)

        # Salvage budget already spent? Bail BEFORE the (possibly 5s) --help flag probe
        # below. With a small positive budget, also CLAMP that probe to what's left so
        # preprocessing can't overrun the deadline.
        probe_timeout = 5
        if deadline is not None:
            import time as _time
            remaining = deadline - _time.monotonic()
            if remaining <= 0:
                raise TranscriptionError("whisper-cli salvage budget exhausted before start")
            probe_timeout = max(0.2, min(5.0, remaining))

        # Build the final prompt with custom vocabulary and context
        one_window = _fits_one_window(audio_path)
        final_prompt = _request_prompt(self, context, one_window)

        # Choose the executable before probing flags. CPU mode probes and executes
        # the dedicated CPU sibling when packaged, so the Vulkan executable is
        # never started—not even for --help.
        if not self.use_gpu:
            active_binary = _cpu_fallback_binary(self.whisper_binary) or self.whisper_binary
        else:
            active_binary = _CPU_FALLBACK_ACTIVE.get(
                self.whisper_binary, self.whisper_binary
            )

        # Some accuracy/suppression flags exist only in newer whisper.cpp; the bundled v1.7.2
        # lacks --no-speech-thold / --suppress-nst, and whisper-cli aborts (transcribing nothing)
        # on the first unknown flag. Emit version-fragile flags only when --help advertises them;
        # _flag_ok fails OPEN (empty set => no filtering) so an un-introspectable binary is safe.
        try:
            _sup = self._supported_flags(
                probe_timeout=probe_timeout, binary=active_binary
            )
        except RequestAbandoned:
            raise
        except HelpersClosed:
            raise TranscriptionError("Aura is shutting down")
        # Retired while the probe ran: no GPU re-test and no attempt (Sol mac
        # r7). A failed attempt checks again before the next (_activate_fallback).
        WhisperServerBackend._check_not_abandoned(abandoned_at)
        # Under a salvage DEADLINE the --help probe may have been truncated to empty, so
        # do NOT fail OPEN on the version-fragile flags (v1.7.2 aborts on them → silent
        # empty transcription — the very failure this filtering prevents). Emit those
        # only when CONFIRMED present; dropping them costs a minor accuracy tweak, which
        # beats losing the words. Non-fragile flags keep the normal fail-open behavior.
        _fragile = {"--no-speech-thold", "--suppress-nst"}
        def _flag_ok(flag):
            if deadline is not None and flag in _fragile:
                return flag in _sup
            return (not _sup) or (flag in _sup)

        # Route to the CPU sibling if the GPU binary already crashed this session,
        # and (in the background) periodically re-test the GPU so it comes back
        # automatically once the driver recovers.
        if active_binary != self.whisper_binary:
            if self.use_gpu:
                self._maybe_probe_gpu_recovery()

        cmd = [
            active_binary,
            "-m", self.model_path,
            "-f", audio_path,
            "--prompt", final_prompt,
            "-t", str(self.threads),
            # Accuracy enhancement flags
            "--beam-size", str(self.beam_size),
            "--best-of", str(self.best_of),
            "--temperature", str(self.temperature),
            # Temperature fallback: if decoding fails, increment temperature and retry
            "--temperature-inc", str(self.temperature_fallback),
            # Performance optimizations
            "--no-prints",  # Suppress progress output (faster)
            "--no-fallback",  # Don't retry with temperature (faster, slight accuracy tradeoff)
        ]
        if one_window:
            cmd.append("--no-timestamps")
        if _flag_ok("--entropy-thold"):
            cmd += ["--entropy-thold", str(self.entropy_threshold)]
        if _flag_ok("--no-speech-thold"):
            cmd += ["--no-speech-thold", str(self.no_speech_threshold)]
        
        # Always sent, "auto" too: without it whisper.cpp listens in English.
        cmd.extend(["--language", whisper_cpp_language(self.language, self.model_path)])
        
        # Hallucination suppression flags
        # Use --suppress-nst to suppress non-speech tokens (works in current whisper.cpp)
        if self.suppress_nst and _flag_ok("--suppress-nst"):
            cmd.append("--suppress-nst")
        
        # GPU is enabled by default in Vulkan builds of whisper.cpp
        # Use --no-gpu to disable it if user doesn't want GPU acceleration
        if (
            not self.use_gpu
            and active_binary == self.whisper_binary
            and _flag_ok("--no-gpu")
        ):
            cmd.append("--no-gpu")

        # GPU device selection is handled at app startup via setup_gpu_environment()
        # which sets GGML_VK_VISIBLE_DEVICES in os.environ.
        # Subprocesses automatically inherit this - no extra logic needed here.

        # Log which GPU device is being used (if set)
        gpu_device = os.environ.get("GGML_VK_VISIBLE_DEVICES")
        if gpu_device and self.use_gpu:
            print(f"[Transcription] Using GPU device {gpu_device}")

        # Attempt order: active binary, then the CPU sibling (Flatpak bundles both).
        # A Vulkan binary that crashes (signal death), hangs, or errors out with a
        # Vulkan-specific message degrades to CPU transparently — the user gets their
        # transcription either way, and the choice is memoized for this session.
        attempts = [active_binary]
        if active_binary == self.whisper_binary:
            _fb = _cpu_fallback_binary(self.whisper_binary)
            if _fb:
                attempts.append(_fb)

        result = self._run_attempts(
            [[binary, *cmd[1:]] for binary in attempts],
            audio_path, deadline, abandoned_at)

        if result.returncode != 0:
            raise TranscriptionError(f"whisper.cpp failed: {result.stderr}")

        # Parse output - filter metadata and get transcription. Timestamps go with
        # their line break, which leaves the text as --no-timestamps prints it.
        output_lines = _CLI_TIMESTAMP.sub("", result.stdout).strip().split("\n")
        text_lines = []

        for line in output_lines:
            line = line.strip()
            if not line:
                continue
            # Skip whisper.cpp info lines
            if any(
                line.startswith(prefix)
                for prefix in [
                    "whisper_",
                    "main:",
                    "system_info:",
                    "operator():",
                    "log_mel_spectrogram",
                    "ggml_",
                    "vk_",  # Vulkan messages
                    "cuda_",  # CUDA messages
                ]
            ):
                continue
            text_lines.append(line)

        transcription = " ".join(text_lines).strip()
        return transcription

    def _check_start(self) -> int:
        """The token this run works under; nothing starts for a closing app or a
        retired dictation."""
        if WhisperServerBackend._closed:
            # Quit or restart: nothing starts after a terminal shutdown, its
            # --help probe included.
            raise TranscriptionError("Aura is shutting down")
        # A retired dictation runs no probe or attempt, and moves nothing to
        # the CPU (Sol mac r6).
        abandoned_at = WhisperServerBackend.request_token()
        WhisperServerBackend._check_not_abandoned(abandoned_at)
        return abandoned_at

    def _check_files(self, audio_path: str) -> None:
        if not _existing_file(self.whisper_binary):
            raise TranscriptionError(f"{self.get_name()} binary not found: {self.whisper_binary}")
        if not Path(self.model_path).exists():
            raise TranscriptionError(f"Model file not found: {self.model_path}")
        if not Path(audio_path).exists():
            raise TranscriptionError(f"Audio file not found: {audio_path}")

    def _run_attempts(self, commands: list, audio_path: str, deadline: Optional[float],
                      abandoned_at: Optional[int]):
        """Run the first command; on a GPU crash, hang or failure run the next
        (the CPU) and remember that. Returns the last CompletedProcess."""

        def _activate_fallback(reason: str) -> None:
            # Retired mid-attempt: the failure may be the reset's (sleep), so
            # neither the CPU retry nor the memo; asked under the lock, after
            # its wait (Sol mac r12).
            delay = _schedule_gpu_retry(
                self.whisper_binary, cpu_binary=commands[-1][0],
                cancelled=lambda: (abandoned_at is not None
                                   and WhisperServerBackend._abandoned != abandoned_at))
            if delay is None:
                raise RequestAbandoned("dictation abandoned")
            _log_gpu_event(
                f"⚠️ GPU transcription {reason} — switched to CPU "
                f"(will retry GPU in {_fmt_delay(delay)})"
            )

        result = None
        extra_time = _extra_audio_time(audio_path)
        full_timeout = float(self.timeout) + extra_time
        for attempt_idx, cmd in enumerate(commands):
            binary = cmd[0]
            is_last = attempt_idx == len(commands) - 1
            limit = full_timeout
            time_for_cpu = False   # after this attempt, whatever kept it from finishing
            if not is_last and self.GPU_ATTEMPT_LIMIT is not None:
                limit = min(full_timeout, self.GPU_ATTEMPT_LIMIT + extra_time)
                time_for_cpu = deadline is None
            # When a caller (the whisper-server salvage path) passes an absolute
            # deadline, clamp THIS attempt to the time left so a GPU→CPU cascade can't
            # overrun the shared recovery budget. deadline=None keeps the full timeout.
            attempt_timeout = limit
            if deadline is not None:
                import time as _time
                attempt_timeout = min(limit, deadline - _time.monotonic())
                if attempt_timeout <= 0:
                    raise TranscriptionError(
                        f"whisper-cli salvage budget exhausted after {attempt_idx} attempt(s)")
            try:
                result = run_tracked(
                    cmd,
                    capture_output=True,
                    # whisper.cpp prints UTF-8 whatever the code page: the
                    # locale default (cp1252 on Windows) garbled or dropped
                    # non-ASCII text.
                    encoding="utf-8",
                    errors="replace",
                    timeout=attempt_timeout,
                    # Preserve Vulkan selection while dropping PyInstaller's
                    # private library directory from native GPU children.
                    # macOS: no Metal init/heartbeat in CPU mode (macos_ggml_env).
                    env=bundle_binary_env(whisper_metal_env(cmd)),
                    **_NO_WINDOW,
                )
            except HelperNotStarted:
                # The deadline passed before this attempt's helper was ever
                # spawned: nothing ran, so this is not a GPU hang either —
                # same bail as the deadline-clamped branch just below, never
                # _activate_fallback's memoized CPU fallback (Sol mac r21).
                if time_for_cpu:
                    WhisperServerBackend._check_not_abandoned(abandoned_at)
                    continue
                raise TranscriptionError(
                    f"whisper-cli attempt {attempt_idx + 1} never started within its budget")
            except subprocess.TimeoutExpired as exc:
                # A deadline-CLAMPED timeout means the caller's salvage budget ran
                # out, NOT that the GPU hung — so it must NOT memoize CPU fallback
                # (that would poison GPU health for every future dictation). Bail
                # cleanly instead of degrading global state on a false signal.
                slow_start = (deadline is not None and attempt_timeout < limit
                              or helper_budget_shortened(exc, limit))
                if slow_start and time_for_cpu and exc.execution_budget >= limit / 2:
                    # The GPU still had most of its time. Blamed wrongly, it is tested
                    # again in 60 s; let off wrongly, it costs every dictation the wait.
                    slow_start = False
                if slow_start:
                    if time_for_cpu:   # a slow program start (a virus scan) ate the limit
                        WhisperServerBackend._check_not_abandoned(abandoned_at)
                        continue
                    raise TranscriptionError(
                        f"whisper-cli salvage attempt exceeded its {attempt_timeout:.0f}s budget")
                if is_last:
                    raise TranscriptionError(f"Transcription timed out after {attempt_timeout:.0f} seconds")
                _activate_fallback(f"hung past {attempt_timeout:.0f}s")
                continue
            except FileNotFoundError:
                raise TranscriptionError(f"Could not execute {self.get_name()}: {binary}")
            except RequestAbandoned:
                raise
            except HelpersClosed:
                raise TranscriptionError("Aura is shutting down")

            if not is_last:
                reason = self._gpu_failure(result, cmd)
                if reason:
                    _activate_fallback(reason)
                    continue
            break
        return result

    def _gpu_failure(self, result, cmd: list) -> Optional[str]:
        """Why a GPU attempt's result calls for the CPU, or None."""
        from wayfinder.utils.windows_whisper import crashed

        # A crash, not an error exit: a POSIX signal, or on Windows an
        # NTSTATUS code such as 0xC0000005 (a positive returncode).
        if crashed(result.returncode):
            return (f"died with signal {-result.returncode}" if result.returncode < 0
                    else f"crashed ({result.returncode & 0xFFFFFFFF:#010x})")
        if result.returncode != 0 and "vulkan" in (result.stderr or "").lower():
            return "failed with a Vulkan error"
        return None

    def _maybe_probe_gpu_recovery(self) -> None:
        """Spawn a background GPU recovery probe if the retry window has elapsed.

        Never blocks or risks the caller's transcription — the current dictation
        proceeds on CPU while the probe tests the GPU binary off to the side.
        """
        state = _gpu_retry_state.get(self.whisper_binary)
        if state is None or time.time() < state["next_retry"]:
            return
        global _gpu_probe_inflight
        with _gpu_probe_lock:
            # Not for a dictation retired meanwhile, during the lock wait
            # included (Sol mac r11).
            if _gpu_probe_inflight or _retired_dictation():
                return
            _gpu_probe_inflight = True
        threading.Thread(
            target=self._probe_gpu_recovery, args=(getattr(_dictation, "token", None),),
            daemon=True, name="wayfinder-gpu-probe",
        ).start()

    def _probe_gpu_recovery(self, token: Optional[int] = None) -> None:
        """Test the GPU binary on silence; restore it on success, back off on failure.

        Under the dictation that started it (*token*): a retirement refuses
        its helper, and whatever the probe found then sets nothing, neither a
        recovery nor a backoff (Sol mac r11)."""
        global _gpu_probe_inflight
        try:
            with dictation_requests(token):
                ok = self._gpu_probe_succeeds()
                if ok is None:
                    # The deadline passed before the probe helper was ever
                    # spawned (HelperNotStarted): no verdict, so neither a
                    # recovery nor a backoff — the next scheduled retry gets
                    # an unspent try instead of this one counting as a
                    # failure it never ran (Sol mac r21).
                    return
                if ok:
                    with _gpu_state_lock:
                        # Retired meanwhile, this lock's wait included: no
                        # recovery for it (Sol mac r12).
                        if _retired_dictation():
                            return
                        _CPU_FALLBACK_ACTIVE.pop(self.whisper_binary, None)
                        # Keep (halved) failure history so a flapping GPU climbs the
                        # backoff ladder instead of crash-looping the user's dictations.
                        state = _gpu_retry_state.get(self.whisper_binary)
                        if state is not None:
                            state["failures"] = state["failures"] // 2
                            state["next_retry"] = 0.0
                    _log_gpu_event("✅ GPU transcription restored — back on the GPU binary")
                else:
                    delay = _schedule_gpu_retry(self.whisper_binary, cancelled=_retired_dictation)
                    if delay is None:
                        return   # nor a backoff
                    _log_gpu_event(f"GPU still unavailable — next retry in {_fmt_delay(delay)}")
        except HelpersClosed:
            pass   # cut short by Quit: neither a recovery nor a failure
        finally:
            _gpu_probe_inflight = False

    def _gpu_probe_succeeds(self, options=("--no-timestamps",),
                            passed=lambda result: result.returncode == 0) -> Optional[bool]:
        """Run the GPU binary over 0.1s of silence; True iff it exits cleanly,
        None if the deadline passed before it was ever spawned (HelperNotStarted
        — no verdict either way, Sol mac r21)."""
        probe_wav = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                probe_wav = f.name
            with wave.open(probe_wav, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(b"\x00\x00" * 1600)
            result = run_tracked(
                [self.whisper_binary, "-m", self.model_path, "-f", probe_wav, *options],
                capture_output=True,
                timeout=60,
                env=bundle_binary_env(),
                **_NO_WINDOW,
            )
            return passed(result)
        except HelpersClosed:
            raise   # Quit, not the GPU: _probe_gpu_recovery leaves its state alone
        except HelperNotStarted:
            return None
        except subprocess.TimeoutExpired as exc:
            return None if helper_budget_shortened(exc, 60.0) else False
        except Exception:
            return False
        finally:
            if probe_wav:
                try:
                    os.unlink(probe_wav)
                except OSError:
                    pass


class ParakeetCppBackend(WhisperCppBackend):
    """Parakeet v3 through ``parakeet-cli``: one run per dictation, nothing kept
    loaded between them. It takes no prompt, word list or language.

    The start checks, GPU to CPU fallback, time limits and GPU re-test are
    WhisperCppBackend's; the command, its output and the failure signs differ.
    """

    # The app stops waiting for a dictation after 120 s, counted from before
    # this run: a hung GPU must give up in time for the processor to answer and
    # to be remembered (compare _CLI_SALVAGE_ATTEMPT_TIMEOUT).
    GPU_ATTEMPT_LIMIT = 45.0

    # What parakeet-cli says when the recording, not the engine, is at fault.
    _AUDIO_ERRORS = ("failed to read audio", "failed to read the frames", "no audio data")

    def __init__(self, parakeet_binary: str, model_path: str, threads: int = 4,
                 timeout: int = 120, use_gpu: bool = False, unavailable: str = ""):
        super().__init__(whisper_binary=parakeet_binary, model_path=model_path, prompt="",
                         threads=threads, timeout=timeout, use_gpu=use_gpu)
        # Why this dictation cannot be heard at all, said when it is tried.
        self.unavailable = unavailable

    def get_name(self) -> str:
        return "parakeet.cpp"

    def is_available(self) -> bool:
        return not self.unavailable and _existing_file(self.whisper_binary)

    def transcribe(self, audio_path: str, context: str = "", deadline: float = None) -> str:
        abandoned_at = self._check_start()
        if self.unavailable:
            raise TranscriptionError(self.unavailable)
        self._check_files(audio_path)

        from wayfinder.core.recorder import get_wav_duration_seconds
        seconds = get_wav_duration_seconds(audio_path)
        if seconds == 0:
            return ""

        gpu_binary = self.whisper_binary
        cpu_binary = _cpu_fallback_binary(gpu_binary) or gpu_binary
        # "" until a GPU failure this session; the CPU program may be the same
        # one (run with -ng), so the memo, not the path, says which mode.
        remembered = _CPU_FALLBACK_ACTIVE.get(gpu_binary)
        if self.use_gpu and remembered:
            self._maybe_probe_gpu_recovery()

        with parakeet.recording_parts(audio_path, seconds) as parts:
            WhisperServerBackend._check_not_abandoned(abandoned_at)
            options = ["-m", self.model_path]
            for part in parts:
                options += ["-f", part]
            options += ["-t", str(self.threads), "-np"]
            cpu = [remembered or cpu_binary, *options, "-ng"]
            commands = [cpu] if remembered or not self.use_gpu else [[gpu_binary, *options], cpu]
            result = self._run_attempts(commands, audio_path, deadline, abandoned_at)

        if result.returncode != 0 or not self._heard_all(result, len(parts)):
            raise TranscriptionError(f"parakeet.cpp failed: {(result.stderr or '').strip()[-500:]}")
        return " ".join(line.strip() for line in result.stdout.split("\n") if line.strip())

    @staticmethod
    def _heard_all(result, parts: int) -> bool:
        """parakeet-cli ends each file it heard with a line break, and exits 0
        even when one failed: a missing break is a failure, never silence."""
        output = result.stdout or ""
        return output.endswith("\n") and output.count("\n") >= parts

    def _gpu_failure(self, result, cmd: list) -> Optional[str]:
        reason = super()._gpu_failure(result, cmd)
        if reason:
            return reason
        if result.returncode == 0 and self._heard_all(result, cmd.count("-f")):
            return None
        if any(sign in (result.stderr or "") for sign in self._AUDIO_ERRORS):
            return None
        return "failed"

    def _gpu_probe_succeeds(self) -> Optional[bool]:
        # Exit 0 alone is not success here: the newline says the clip was heard.
        return super()._gpu_probe_succeeds(
            ("-np",),
            lambda result: result.returncode == 0 and (result.stdout or b"").endswith(b"\n"))


class WhisperServerBackend(TranscriptionBackend):
    """
    Whisper.cpp server backend — keeps model loaded in memory for fast inference.

    Instead of spawning whisper-cli per transcription (which reloads the ~1.5GB model
    each time), this uses whisper-server as a persistent HTTP service. The server loads
    the model once and handles requests via POST /inference.

    The backend owns the full server lifecycle: lazy start on first use, health checks,
    restart on failure, and clean shutdown via atexit.
    """

    # Class-level server process shared across instances with same config
    _server_process: Optional[subprocess.Popen] = None
    _server_port: int = 0
    _server_lock = None  # Initialized lazily
    _server_model_path: str = ""
    _server_binary: Optional[str] = None
    # CPU/GPU mode the resident server was spawned with. Part of the server's
    # identity for reuse checks: the flags are fixed at spawn, so a use_gpu
    # change (e.g. the toggle right after an Ultra activation) must MISS reuse
    # and respawn. Previously only toggle_gpu()'s explicit shutdown enforced
    # this — a single-write-site invariant nothing here guaranteed.
    _server_use_gpu: Optional[bool] = None
    _server_threads: Optional[int] = None  # -t at spawn (macOS/Windows reuse check)
    # The published child once past its readiness check: a server still loading
    # (Core ML takes ~11 s) would make the next dictation wait.
    _server_ready: Optional[subprocess.Popen] = None
    _server_vk_devices: Optional[str] = None  # GGML_VK_VISIBLE_DEVICES at spawn
    # whisper-server is intentionally verbose (several KB per request). Its stdout
    # MUST be consumed continuously: leaving Popen(stdout=PIPE) unread eventually
    # fills the kernel pipe and blocks the server in write(), which looks exactly like
    # a random inference hang after the app has handled enough dictations.
    _server_log_tail = None
    _server_log_thread = None
    # Set when every startup attempt failed on this machine — transcribe()
    # then delegates straight to the per-call CLI backend instead of paying
    # the failed-startup cost on every dictation.
    _server_disabled: bool = False
    # The epoch the failed start was configured under (None: unscoped). The
    # failure belongs to that mode: after a switch the new mode gets its own
    # try, and a start the switch cancelled cannot disable the mode after it.
    _server_disabled_epoch: Optional[int] = None
    # Bumped by supersede()/shutdown(). A startup that began under an older
    # epoch abandons its load and stops its own child: a CPU/GPU switch or Quit
    # never waits for a model load it no longer wants. _server_epoch is the
    # epoch the resident server's configuration was last validated under: by
    # the start that spawned it, or by the latest start that reused it.
    _epoch: int = 0
    _server_epoch: int = 0
    # Set by a terminal shutdown (Quit, restart, exit): no start is admitted
    # after it, so a dictation that read its settings just before cannot
    # leave a child behind for os._exit() to orphan.
    _closed: bool = False
    # macos_coreml.runtime_key() of a published Core ML server, cleared with
    # its record: when that record is stopped or replaced after the server
    # exited on its own, the exit counts as a Core ML failure, once.
    _server_coreml_key: Optional[tuple] = None
    # Bumped when the app retires a dictation (force reset, cancel, a
    # watchdog): its requests still in flight restart no server and count no
    # Core ML failure (Sol mac r4).
    _abandoned: int = 0

    # The server has its own short request/restart budget. CLI salvage must not
    # share the already-expired tail of that budget: it needs enough time to
    # load Turbo once on GPU, with a smaller remainder available for the CPU
    # safety twin. 30s + a 45s total salvage window keeps the complete default
    # ladder below the 120s PROCESSING watchdog (30s request + 30s recovery +
    # 45s salvage = 105s). Each of the three gains EXTRA_WINDOW_S per further
    # window of audio, and the watchdog gains three times that.
    _CLI_SALVAGE_ATTEMPT_TIMEOUT = 30.0
    _CLI_SALVAGE_TOTAL_BUDGET = 45.0

    def __init__(
        self,
        whisper_server_binary: str = "~/whisper.cpp/build/bin/whisper-server",
        model_path: str = "~/whisper.cpp/models/ggml-base.en.bin",
        port: int = 8178,
        threads: int = 4,
        timeout: int = 120,
        use_gpu: bool = False,
        beam_size: int = 3,
        best_of: int = 2,
        language: str = "en",
        entropy_threshold: float = 2.6,
        no_speech_threshold: float = 0.5,
        suppress_nst: bool = False,
        prompt: str = "",
        custom_vocabulary: list = None,
        # Ignored params (kept for interface compatibility)
        temperature: float = 0.0,
        temperature_fallback: float = 0.0,
        gpu_layers: int = 0,
        startup_timeout: float = 30.0,
    ):
        self.whisper_server_binary = _expand_path(whisper_server_binary)
        self.model_path = _expand_path(model_path)
        self.port = port
        self.threads = threads
        self.timeout = timeout
        self.startup_timeout = startup_timeout
        self.use_gpu = use_gpu
        self.beam_size = beam_size
        self.best_of = best_of
        self.language = language
        self.entropy_threshold = entropy_threshold
        self.no_speech_threshold = no_speech_threshold
        self.suppress_nst = suppress_nst
        self.prompt = prompt
        self.custom_vocabulary = custom_vocabulary or []
        # The switch this backend's configuration was read under. A server
        # start under a later one would load a mode the user has left.
        self._load_epoch = WhisperServerBackend._epoch
        # macOS Core ML: its server takes ~11 s to load on an M1, Metal's under
        # 1 s. A backend get_backend() chose because Core ML was resident uses
        # it only while it still is; otherwise this Metal twin serves and the
        # hand-over brings Core ML back once it is loaded (Sol mac r2).
        self._ready_only_fallback: Optional["WhisperServerBackend"] = None
        self._ready_only_config: Optional[dict] = None

        # Lazy-init the class-level lock
        if WhisperServerBackend._server_lock is None:
            import threading
            WhisperServerBackend._server_lock = threading.Lock()

    def _build_prompt(self, context: str = "") -> str:
        """Build the prompt string (same strategy as WhisperCppBackend).

        Subsequent chunks prefer real prior-speech context over the generic base
        prompt so the model continues the utterance rather than re-seeding style
        (and so we don't blow the prompt budget on base+context combined).
        """
        parts = []
        if context:
            snippet = context.strip()
            if len(snippet) > 200:
                snippet = snippet[-200:]
            parts.append(snippet)
        elif self.prompt:
            parts.append(self.prompt)
        if self.custom_vocabulary:
            vocab_str = ", ".join(self.custom_vocabulary[-60:])  # tail = user terms
            # Keep vocabulary as bare recognition hints, matching the CLI backend.
            # A literal "Vocabulary:" label leaked into output when Whisper received
            # a silent trailing chunk and then continued hallucinating prose.
            parts.append(vocab_str)
        return " ".join(parts) if parts else ""

    def _is_our_server(self, port: int, timeout: float = 2) -> bool:
        """Check if a whisper-server is running on the given port.

        timeout: health-probe budget. Recovery clamps it to the remaining deadline so
        a slow probe can't overrun the caller's watchdog budget.
        """
        try:
            import urllib.request
            req = urllib.request.Request(f"http://127.0.0.1:{port}/")
            resp = urlopen_loopback(req, timeout=timeout)
            # whisper-server returns an HTML page at root
            content = resp.read().decode("utf-8", errors="ignore")
            return "whisper" in content.lower()
        except Exception:
            return False

    def _find_available_port(self, probe_timeout: float = 2, reuse_ok: bool = True) -> int:
        """Find the configured port or the next available one.

        probe_timeout: budget for the reuse health-probe, so port discovery stays inside
        the recovery deadline.
        reuse_ok: when False (forced recovery), an occupied port is treated as
        unavailable — never re-adopt a wedged-but-listening endpoint we can't replace.
        """
        import socket
        port = self.port
        for attempt in range(5):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                if sock.connect_ex(("127.0.0.1", port)) != 0:
                    return port  # Port is free
                # macOS never adopts an unowned HTTP service: a local process
                # could serve a page containing "whisper" and receive Aura's
                # audio at /inference. There our own child is the ownership
                # proof, and its watcher ends it if the app dies. Linux keeps
                # main's reuse of our own server (no supervisor yet, so a
                # crash would otherwise stack a second server per launch).
                # Windows: the server is bound to the app by a job object
                # (bind_to_app_lifetime), so it never outlives us either.
                if (
                    sys.platform not in ("darwin", "win32")
                    and reuse_ok
                    and self._is_our_server(port, timeout=probe_timeout)
                ):
                    return port  # Reuse existing server
                port += 1  # Try next port
            finally:
                sock.close()
        return self.port  # Fall back to configured port

    def _server_cmd_attempts(self, port: int) -> list:
        """Ordered list of server spawn commands to try.

        whisper-server's flag set varies by release — v1.7.2 (the Flatpak's
        pinned build, whose server is examples/server installed under the
        whisper-server name) lacks -nth and -sns, and an unknown flag makes it
        print usage and exit, killing dictation entirely. And on machines with
        broken Vulkan the GPU build can die during model load. So the ladder is:
        full modern flags -> v1.7.2-safe flags -> v1.7.2-safe + no-GPU (the same
        degradation whisper-cli's binary auto-fallback provides).
        """
        # The CPU twin: on Windows the same exe in the sibling CPU-build folder
        # (utils/windows_whisper.py), else a whisper-server-cpu beside it.
        cpu_server = None
        if sys.platform == "win32":
            from wayfinder.utils.windows_whisper import cpu_twin

            cpu_server = cpu_twin(self.whisper_server_binary)
        if not cpu_server:
            cpu_server = self.whisper_server_binary.replace(
                "whisper-server", "whisper-server-cpu"
            )
        cpu_server_exists = (
            cpu_server != self.whisper_server_binary and _existing_file(cpu_server)
        )
        primary_server = (
            cpu_server if not self.use_gpu and cpu_server_exists
            else self.whisper_server_binary
        )
        base = [
            primary_server,
            "-m", self.model_path,
            "-t", str(self.threads),
            "--port", str(port),
            "-l", whisper_cpp_language(self.language, self.model_path),
            "-bs", str(self.beam_size),
            "-bo", str(self.best_of),
            "-et", str(self.entropy_threshold),
            "-nf",  # No fallback (faster)
        ]
        if not self.use_gpu and primary_server == self.whisper_server_binary:
            base = base + ["-ng"]

        full = list(base)
        full.extend(["-nth", str(self.no_speech_threshold)])
        if self.suppress_nst:
            full.append("-sns")

        attempts = [full, base]
        if self.use_gpu:
            attempts.append(base + ["-ng"])  # broken-Vulkan rescue: CPU server
        # A Vulkan-built server can crash at LIBRARY INIT even with -ng (ggml
        # enumerates Vulkan devices before no-gpu is honored — observed SIGSEGV
        # on the Deck's RDNA2 in-sandbox), so no flag can save it. The Flatpak
        # ships a separate CPU-only server binary for exactly this; try it last
        # so instant (model-resident) transcription survives broken Vulkan.
        if self.use_gpu and cpu_server_exists:
            attempts.append([cpu_server] + base[1:])
        return attempts

    @staticmethod
    def _drain_server_output(stream, tail: deque) -> None:
        """Continuously consume whisper-server output without growing memory.

        The bounded tail preserves useful startup diagnostics while the reader thread
        prevents stdout pipe backpressure from freezing inference. ``stream`` is binary
        for the Popen configuration below.
        """
        try:
            while True:
                raw_line = stream.readline()
                if not raw_line:
                    break
                # Production Popen pipes are binary. Treat a test double or corrupted
                # stream that violates that contract as EOF instead of spinning forever
                # on an object that can never equal the b"" sentinel.
                if not isinstance(raw_line, (bytes, bytearray)):
                    break
                line = raw_line.decode("utf-8", errors="replace").rstrip()
                if line:
                    tail.append(line)
        except (OSError, ValueError):
            # Normal during shutdown when the child/pipe is closed underneath us.
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    @classmethod
    def _start_server_output_drain(cls, proc: subprocess.Popen) -> None:
        """Attach the bounded background log reader immediately after Popen."""
        tail = deque(maxlen=200)
        thread = threading.Thread(
            target=cls._drain_server_output,
            args=(proc.stdout, tail),
            name="wayfinder-whisper-server-log",
            daemon=True,
        )
        cls._server_log_tail = tail
        cls._server_log_thread = thread
        thread.start()

    @classmethod
    def _server_output(cls) -> str:
        """Return the retained diagnostic tail for the current server attempt."""
        thread = cls._server_log_thread
        if thread is not None:
            # On a just-exited child, allow the reader a moment to consume the final
            # diagnostic lines and observe EOF.
            thread.join(timeout=0.2)
        return "\n".join(cls._server_log_tail or ())

    def _server_reusable(self) -> bool:
        """True when the resident server can serve THIS backend's requests:
        alive, same model, same CPU/GPU mode. GPU mode is part of the match —
        the server's flags are fixed at spawn, so a use_gpu flip (the toggle a
        user hits right after activating Ultra) must fail reuse and respawn."""
        return (
            WhisperServerBackend._server_process is not None
            and WhisperServerBackend._server_process.poll() is None
            and WhisperServerBackend._server_model_path == self.model_path
            and (WhisperServerBackend._server_binary is None
                 or WhisperServerBackend._server_binary == self.whisper_server_binary)
            # Unknown mode (None: adopted server / reset state) never matches.
            and WhisperServerBackend._server_use_gpu is not None
            and WhisperServerBackend._server_use_gpu == bool(self.use_gpu)
            # macOS/Windows: -t is also fixed at spawn. The warm-up server starts
            # before first-run thread auto-tuning, so without this the first
            # session kept the 4-thread default (0.90s vs 0.64s at 8 on a CPU
            # request).
            and (
                sys.platform not in ("darwin", "win32")
                or WhisperServerBackend._server_threads == self.threads
            )
            # Vulkan picks its device from GGML_VK_VISIBLE_DEVICES at spawn. GPU
            # setup sets it off the Tk thread after GPU is turned on, so a server
            # spawned before that finished runs on the default device and must
            # not be kept once the selection lands.
            and (
                not self.use_gpu or sys.platform == "darwin"
                or WhisperServerBackend._server_vk_devices
                == os.environ.get("GGML_VK_VISIBLE_DEVICES")
            )
        )

    def _start_server(self, deadline: float = None, force: bool = False,
                      abandoned_at: Optional[int] = None) -> None:
        """Start the whisper-server process if not already running.

        deadline: optional absolute time.monotonic() budget. When set (the recovery
        path passes it), EVERY blocking step — lock acquisition, shutdown waits, health
        probes, and the readiness sleeps — is clamped to the remaining budget, so a
        listening-but-unresponsive child (or a competing startup holding the lock)
        cannot push the caller past the PROCESSING watchdog. None = full, unbounded wait.
        force: restart even if a server appears to be running — recovery uses this to
        replace a wedged-but-listening server that would otherwise look healthy.
        abandoned_at: a dictation's abandon token; once the app retires it, the
        start raises RequestAbandoned before stopping or spawning anything.
        """
        if WhisperServerBackend._epoch != self._load_epoch:
            # Configured before a switch: what it finds missing is the old
            # mode's, so it must not disable the server for the new one.
            raise ServerStartSuperseded("whisper-server configuration superseded")
        if WhisperServerBackend._closed:
            raise ServerStartSuperseded("whisper-server shutting down")
        if not self.is_available():
            self._disable_server()
            raise TranscriptionError(
                f"whisper-server binary not found: {self.whisper_server_binary or '<empty>'}"
            )

        import atexit
        import time

        def _left() -> float:
            return float("inf") if deadline is None else deadline - time.monotonic()

        def _probe_budget() -> float:
            return 2 if deadline is None else max(0.2, min(2.0, _left()))

        # Bounded lock acquisition: a competing startup can hold this lock through its
        # entire readiness wait, so under a recovery deadline never block past the budget.
        if deadline is None:
            WhisperServerBackend._server_lock.acquire()
        else:
            rem = _left()
            if rem <= 0 or not WhisperServerBackend._server_lock.acquire(timeout=rem):
                raise TranscriptionError(
                    "recovery deadline hit while acquiring the server lock")
        epoch = self._load_epoch

        def _abandon_if_superseded() -> None:
            # Not a broken server: _server_disabled stays untouched.
            if WhisperServerBackend._epoch != epoch:
                self._stop_server_internal(deadline=deadline)
                raise ServerStartSuperseded("whisper-server startup superseded")

        try:
            if WhisperServerBackend._epoch != epoch:
                # Configured before a CPU/GPU or model switch: start nothing,
                # and leave whatever the new mode is running alone.
                raise ServerStartSuperseded("whisper-server configuration superseded")
            # Again under the lock: a start that passed the entry check before
            # a Quit must not spawn once the Quit's stop has run.
            if WhisperServerBackend._closed:
                raise ServerStartSuperseded("whisper-server shutting down")
            # Under the lock too: a reset that lands while this waited for it
            # must not let a retired dictation replace the next one's server.
            self._check_not_abandoned(abandoned_at)
            # Already running with the right model AND the right CPU/GPU mode?
            # Skipped when force=True so a wedged-but-alive server is replaced
            # instead of mistaken for healthy.
            if not force and self._server_reusable():
                # Validated for this start's epoch, so it is that mode's server
                # now: a teardown from an earlier switch (GPU off then on again
                # before it ran) must not stop it under the dictation.
                WhisperServerBackend._server_epoch = max(
                    WhisperServerBackend._server_epoch, epoch)
                return
            if self._ready_only_fallback is not None:
                # Core ML is not resident (it died, or a recovery would replace
                # it): never load it under a dictation. Decided under the lock,
                # so no start, restart or recovery spawns it here.
                raise CoreMLNotLoaded("Core ML server not loaded")

            # Kill any existing server (different config, or force-replace a wedge).
            self._stop_server_internal(deadline=deadline)

            # Budget already gone (before any spawn)? Bail. NOTE: a budget bail is NOT
            # a broken server, so it must NOT set _server_disabled (that would wrongly
            # send every future dictation to the slow CLI fallback).
            if deadline is not None and _left() <= 0:
                raise TranscriptionError(
                    "whisper-server startup skipped — recovery deadline already passed")

            # Under force (recovery), never re-adopt an occupied endpoint: a
            # wedged-but-listening server we cannot prove we own must be treated as
            # unavailable, so port discovery skips it (reuse_ok=False) AND the reuse
            # branch is disabled — recovery MUST bind a fresh server, not the wedge.
            # macOS never adopts (see _find_available_port).
            port = self._find_available_port(probe_timeout=_probe_budget(), reuse_ok=not force)
            _abandon_if_superseded()

            if (
                sys.platform not in ("darwin", "win32")
                and not force
                and self._is_our_server(port, timeout=_probe_budget())
            ):
                WhisperServerBackend._server_port = port
                WhisperServerBackend._server_model_path = self.model_path
                # An adopted pre-existing server's actual spawn flags are
                # unknowable — record honest-unknown (None). _server_reusable
                # treats None as never-matching, so the next start re-probes
                # adoption instead of trusting an unverified mode (code
                # review; adoption also leaves _server_process None, so the
                # in-memory reuse fast path never applied to it anyway).
                WhisperServerBackend._server_use_gpu = None
                print(f"[Whisper Server] Reusing existing server on port {port}")
                return

            last_error = ""
            for attempt, cmd in enumerate(self._server_cmd_attempts(port)):
                # Re-check the budget before each (re)spawn so a slow prior attempt
                # can't push a fresh Popen past the deadline.
                if deadline is not None and _left() <= 0:
                    raise TranscriptionError(
                        "whisper-server startup exceeded the recovery deadline (before spawn)")
                _abandon_if_superseded()
                if attempt:
                    print(f"[Whisper Server] Start failed ({last_error.strip()[-200:]}) — "
                          f"retrying with reduced flags (attempt {attempt + 1})...")
                else:
                    print(f"[Whisper Server] Starting on port {port}...")

                spawn_env = bundle_binary_env(whisper_metal_env(cmd))
                # Last, after every wait of this start (the stop, the port
                # scan, Linux's adoption probe): a retired dictation spawns
                # nothing (Sol mac r7/r8).
                self._check_not_abandoned(abandoned_at)

                def _still_wanted() -> None:
                    # The same again after macOS's crash-watcher wait, right
                    # before the server starts (Sol mac r18).
                    if deadline is not None and _left() <= 0:
                        raise TranscriptionError(
                            "whisper-server startup exceeded the recovery deadline (before spawn)")
                    _abandon_if_superseded()
                    self._check_not_abandoned(abandoned_at)
                proc = spawn_supervised(
                    cmd,
                    env=spawn_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    before_helper=_still_wanted,
                    ready_within=_left(),
                    **_NO_WINDOW,
                )
                # Windows: the server dies with the app even on a crash (job
                # object); no-op elsewhere.
                bind_to_app_lifetime(proc)
                # Which switch this child belongs to, for shutdown(before_epoch=...).
                WhisperServerBackend._server_epoch = epoch
                WhisperServerBackend._server_process = proc
                WhisperServerBackend._server_port = port
                WhisperServerBackend._server_model_path = self.model_path
                WhisperServerBackend._server_use_gpu = self.use_gpu
                WhisperServerBackend._server_binary = self.whisper_server_binary
                WhisperServerBackend._server_threads = self.threads
                WhisperServerBackend._server_vk_devices = spawn_env.get("GGML_VK_VISIBLE_DEVICES")
                # Start draining BEFORE readiness probes. A chatty startup or repeated
                # requests must never be able to fill stdout and deadlock inference.
                WhisperServerBackend._start_server_output_drain(proc)

                # Register atexit handler for cleanup (idempotent: shutdown is
                # safe to call multiple times)
                atexit.register(WhisperServerBackend._shutdown_at_exit)

                # Wait for server to be ready (model loading takes a few seconds).
                # macOS/Windows poll every 0.1s: with a warm Metal cache (or the
                # OS file cache on Windows) the server is up in ~0.2s, so the
                # 0.5s first sleep was pure latency on every (re)start. Same ~30s
                # ceiling either way. The explicitly opted-in Core ML encoder
                # needs a longer first-load budget for Apple's device compilation;
                # inference/recovery still obey the original request deadline.
                poll = 0.1 if sys.platform in ("darwin", "win32") else 0.5
                started = time.monotonic()
                died = False
                for i in range(int(self.startup_timeout / poll)):
                    if deadline is not None:
                        rem = _left()
                        if rem <= 0:
                            # Budget bail mid-startup — NOT a broken server, so leave
                            # _server_disabled untouched; just reap the child.
                            self._stop_server_internal(deadline=deadline)
                            raise TranscriptionError(
                                "whisper-server startup exceeded the recovery deadline")
                        sleep_to = min(poll, rem)
                        probe_to = max(0.2, min(2.0, rem))
                    else:
                        sleep_to, probe_to = poll, 2
                    time.sleep(sleep_to)
                    _abandon_if_superseded()
                    if self._is_our_server(port, timeout=probe_to):
                        # A switch during the probe wins over a late "ready".
                        _abandon_if_superseded()
                        print(f"[Whisper Server] Ready on port {port} (took {time.monotonic() - started:.1f}s)")
                        WhisperServerBackend._server_ready = proc
                        return
                    # A child stopped by a concurrent shutdown is not a failed start.
                    _abandon_if_superseded()
                    if proc.poll() is not None:
                        last_error = WhisperServerBackend._server_output()[-500:]
                        died = True
                        break

                if not died:
                    # Startup hang with budget still available — a real fault; stop trying.
                    _abandon_if_superseded()
                    self._stop_server_internal(deadline=deadline)
                    # Unless the dictation was retired meanwhile (sleep stalls
                    # a load too): then nothing is disabled (Sol mac r6).
                    self._check_not_abandoned(abandoned_at)
                    self._disable_server()
                    raise TranscriptionError(
                        f"whisper-server timed out during startup ({self.startup_timeout:g}s)")

                # A child a switch stopped is not a failed start (the check
                # above it in the loop can race the switch's kill).
                _abandon_if_superseded()
                # Reap the attempt (and on macOS end whatever it forked into
                # its group) before the next one replaces the record (Sol mac r6).
                self._stop_server_internal(deadline=deadline)
                # A retired dictation spawns no reduced-flags retry and
                # disables nothing: its failure may be the reset's doing.
                self._check_not_abandoned(abandoned_at)

            self._disable_server()
            raise TranscriptionError(f"whisper-server failed to start: {last_error}")
        finally:
            WhisperServerBackend._server_lock.release()

    @classmethod
    def _check_not_abandoned(cls, abandoned_at: Optional[int]) -> None:
        if abandoned_at is not None and cls._abandoned != abandoned_at:
            raise RequestAbandoned("dictation abandoned")

    @classmethod
    def request_token(cls) -> int:
        """The abandonment token a request runs under: its dictation's, taken
        when the dictation began (see dictation_requests), else the current one."""
        token = getattr(_dictation, "token", None)
        return cls._abandoned if token is None else token

    @classmethod
    def abandon_requests(cls) -> None:
        """The app retired a dictation: see _abandoned. Lock-free, for the Tk thread."""
        cls._abandoned += 1

    @classmethod
    def _note_core_ml_exit(cls) -> None:
        """Before a published record is stopped or replaced: a Core ML server
        that already exited on its own is a Core ML failure. Every stop of
        ours passes here first and clears the key, so each exit counts once,
        whether found by a dictation, a warm-up, get_backend picking Metal or
        a hand-over (Sol mac r4)."""
        proc, key = cls._server_process, cls._server_coreml_key
        cls._server_coreml_key = None
        if proc is None or key is None or cls._closed:
            return
        try:
            code = proc.poll()
        except Exception:
            return
        if code is None:
            return
        try:
            from wayfinder.utils.macos_coreml import record_runtime_failure
            count = record_runtime_failure(key, f"server exited ({code})")
            print(f"[Whisper] Core ML server exited ({code}, failure {count}); "
                  "Metal serves for the rest of this session")
        except Exception as exc:
            print(f"[Whisper] Core ML exit not recorded ({type(exc).__name__})")

    @classmethod
    def _stop_server_internal(cls, deadline: float = None) -> None:
        """Internal: stop the server process without acquiring the lock.

        deadline: when set (recovery), the graceful SIGTERM/SIGKILL waits are clamped
        to the remaining budget — under a deadline we escalate to SIGKILL sooner rather
        than blocking the caller for the full 5s + 2s.
        """
        cls._note_core_ml_exit()
        if cls._server_process is not None:
            import time
            term_wait, kill_wait = 5.0, 2.0
            if deadline is not None:
                term_wait = max(0.1, min(term_wait, deadline - time.monotonic()))
            # macOS: the server's whole group, while it is unreaped and so
            # still ours, whatever became of its watcher (Sol mac r6/r7).
            try:
                signal_supervised(cls._server_process)
                if not wait_supervised(cls._server_process, term_wait):
                    signal_supervised(cls._server_process, kill=True)
                    if deadline is not None:
                        kill_wait = max(0.1, min(kill_wait, deadline - time.monotonic()))
                    wait_supervised(cls._server_process, kill_wait)
            except Exception:
                pass
        # Identity clears even when no local Popen exists (adopted server /
        # already-reaped process) — stale identity must never satisfy a future
        # reuse check for a server we do not control (code review).
        cls._server_process = None
        cls._server_model_path = ""
        cls._server_binary = None
        cls._server_use_gpu = None

    @classmethod
    def load_epoch(cls) -> int:
        """The epoch to read a configuration under; see bind_to_epoch()."""
        return cls._epoch

    def bind_to_epoch(self, epoch: Optional[int]) -> None:
        """Tie this backend's server start to the epoch its config was read
        under, for a backend built later than that (see LOAD_EPOCH_KEY)."""
        if epoch is not None:
            self._load_epoch = epoch

    @classmethod
    def supersede(cls) -> int:
        """Cancel every startup in flight without waiting; returns the new epoch.

        Lock-free, so the Tk thread can call it. Pass the result to
        shutdown(before_epoch=...) to stop only servers spawned before it.
        """
        cls._epoch += 1
        return cls._epoch

    @classmethod
    def _disabled_now(cls) -> bool:
        """Whether a failed start disabled the server for the current mode."""
        return cls._server_disabled and cls._server_disabled_epoch in (None, cls._epoch)

    def _disable_server(self) -> None:
        WhisperServerBackend._server_disabled = True
        WhisperServerBackend._server_disabled_epoch = self._load_epoch

    @classmethod
    def reopen(cls) -> None:
        """Admit starts again after a terminal shutdown that did not exit."""
        from wayfinder.utils.child_supervisor import reopen_tracked
        cls._closed = False
        reopen_tracked()

    @classmethod
    def _shutdown_at_exit(cls) -> None:
        cls.shutdown(terminal=True)

    @classmethod
    def shutdown(cls, before_epoch: Optional[int] = None, *, terminal: bool = False) -> None:
        """Stop the whisper-server process. Safe to call multiple times.

        A startup in flight is superseded first, so this waits only for it to
        stop its own child, never for the model load to finish.
        before_epoch: stop the resident server only if it was spawned before
        that supersede() epoch. A server started after a CPU/GPU switch is in
        the new mode and stays. Without it the cutoff is this call's own
        supersede(): a start that read the new settings while this waited for
        the lock keeps its server.
        terminal: Quit, restart and final cleanup stop everything, that too,
        and admit no start after it (see reopen()).
        """
        if terminal:
            cls._closed = True   # before the supersede: see _start_server()
            cls.supersede()
            # whisper-cli too: a dictation that fell back just before this
            # must not outlive the app.
            from wayfinder.utils.child_supervisor import close_tracked
            close_tracked()
            before_epoch = None
        elif before_epoch is None:
            before_epoch = cls.supersede()
        if cls._server_lock is None:
            cls._stop_server_internal()
            return
        with cls._server_lock:
            proc = cls._server_process
            if (
                before_epoch is not None and proc is not None
                and cls._server_epoch >= before_epoch
            ):
                return
            cls._stop_server_internal()

    def is_available(self) -> bool:
        """Check if the whisper-server binary exists."""
        return _existing_file(self.whisper_server_binary) and Path(self.model_path).exists()

    def get_name(self) -> str:
        return "whisper.cpp (server)"

    def supports_gpu(self) -> bool:
        return True

    def warm_up(self) -> bool:
        """Pre-load the model into the server so the FIRST dictation is instant.

        Safe to call from a background thread at app startup. Swallows failures
        (a broken warm-up must never block launch — the lazy start in transcribe()
        is the fallback). No-op if the binary/model aren't present.
        Returns True only when the server really started (callers may ignore it).
        """
        if not self.is_available():
            return False
        try:
            self._start_server()
            return True
        except CoreMLNotLoaded:
            fallback = self._ready_only_fallback
            try:
                return fallback.warm_up()
            finally:
                self._schedule_coreml_hand_over()
        except Exception as e:
            print(f"[Whisper Server] Warm-up skipped: {e}")
            return False

    def _resolve_cli_binary(self) -> str:
        """Find a whisper-cli binary that ACTUALLY EXISTS for the salvage fallback.

        This used to be a blind string-replace of 'whisper-server'->'whisper-cli'.
        On a from-source install that built only the server, that derived sibling
        doesn't exist, so the salvage backend raised 'binary not found' and the
        chunk's words were dropped — the exact failure salvage exists to prevent.
        Resolve to a real binary instead: the derived sibling, then its CPU twin,
        then bundled Flatpak paths when running in Flatpak, then PATH. Falls back to the derived path
        (a clear not-found error) only if nothing resolves — honest, not silent.
        """
        import shutil
        derived = self.whisper_server_binary.replace("whisper-server", "whisper-cli")
        candidates = [
            derived,
            derived.replace("whisper-cli", "whisper-cli-cpu"),  # CPU twin, same dir
        ]
        if sys.platform == "win32":
            from wayfinder.utils.windows_whisper import cpu_twin

            candidates.insert(1, cpu_twin(derived) or derived)  # CPU twin, sibling dir
        if IS_FLATPAK:
            candidates.extend([
                "/app/bin/whisper-cli",       # Flatpak bundle (Vulkan)
                "/app/bin/whisper-cli-cpu",   # Flatpak bundle (CPU baseline)
            ])
        for cand in candidates:
            if _existing_file(cand):
                return cand
        for name in ("whisper-cli", "whisper-cli-cpu"):
            found = _which_runtime_file(name)
            if found:
                return found
        return derived

    def _cli_fallback(self) -> "WhisperCppBackend":
        """Per-call whisper-cli backend used when the server can't run here.

        The CLI backend has its own GPU->CPU binary auto-fallback, so the full
        degradation ladder is: server(GPU) -> server(CPU) -> cli(GPU) -> cli(CPU)
        — slower per dictation but always working.
        """
        if self._ready_only_fallback is not None:
            # Per-call Core ML loads its encoder each time: Metal's CLI.
            return self._ready_only_fallback._cli_fallback()
        if getattr(self, "_cli_backend", None) is None:
            self._cli_backend = WhisperCppBackend(
                whisper_binary=self._resolve_cli_binary(),
                model_path=self.model_path,
                prompt=self.prompt,
                threads=self.threads,
                timeout=self._CLI_SALVAGE_ATTEMPT_TIMEOUT,
                use_gpu=self.use_gpu,
                beam_size=self.beam_size,
                best_of=self.best_of,
                language=self.language,
                entropy_threshold=self.entropy_threshold,
                no_speech_threshold=self.no_speech_threshold,
                custom_vocabulary=self.custom_vocabulary,
                suppress_nst=self.suppress_nst,
            )
        return self._cli_backend

    def _schedule_coreml_hand_over(self) -> None:
        try:
            from wayfinder.utils.macos_coreml import schedule_preparation
            schedule_preparation(self._ready_only_config, self._ready_only_fallback)
        except Exception as exc:
            print(f"[Whisper] Core ML hand-over not scheduled ({type(exc).__name__})")

    def _coreml_outcome_void(self):
        """Whether this server's outcome stopped counting: Quit, a mode or
        model change (both supersede the epoch; Sol mac r3) or the dictation's
        retirement. Asked under the accounting lock, after its reads (Sol mac
        r11, r12)."""
        cls = WhisperServerBackend
        epoch = self._load_epoch
        retired = _dictation_cancelled()
        return lambda: cls._closed or cls._epoch != epoch or retired()

    def _record_coreml_failure(self, reason: str) -> None:
        """Count a failure of the loaded Core ML server, never one Quit, a mode
        or model change or a retirement caused (see _coreml_outcome_void)."""
        void = self._coreml_outcome_void()
        if void():
            return
        try:
            from wayfinder.utils.macos_coreml import record_runtime_failure, runtime_key
            count = record_runtime_failure(runtime_key(self._ready_only_config), reason,
                                           cancelled=void)
            if not count:
                return
            print(f"[Whisper] Core ML failed ({reason}, failure {count}); "
                  "Metal serves for the rest of this session")
        except Exception as exc:
            print(f"[Whisper] Core ML failure not recorded ({type(exc).__name__})")

    def _record_coreml_success(self) -> None:
        try:
            from wayfinder.utils.macos_coreml import record_runtime_success, runtime_key
            record_runtime_success(runtime_key(self._ready_only_config),
                                   cancelled=self._coreml_outcome_void())
        except Exception as exc:
            print(f"[Whisper] Core ML success not recorded ({type(exc).__name__})")

    def _serve_on_metal(self, audio_path: str, context: str, abandoned_at: Optional[int] = None) -> str:
        # The twin's transcribe takes its own token on entry, right after this.
        self._check_not_abandoned(abandoned_at)
        print("[Whisper] Core ML is not loaded; this dictation runs on Metal")
        try:
            return self._ready_only_fallback.transcribe(audio_path, context)
        finally:
            if abandoned_at is None or WhisperServerBackend._abandoned == abandoned_at:
                self._schedule_coreml_hand_over()

    def transcribe(self, audio_path: str, context: str = "") -> str:
        """Transcribe audio via the whisper-server HTTP API."""
        # One token for all this request runs, its Metal twin and whisper-cli
        # included (see dictation_requests).
        abandoned_at = WhisperServerBackend.request_token()
        with dictation_requests(abandoned_at):
            return self._transcribe(audio_path, context, abandoned_at)

    def _transcribe(self, audio_path: str, context: str, abandoned_at: int) -> str:
        if not Path(audio_path).exists():
            raise TranscriptionError(f"Audio file not found: {audio_path}")

        # Server already proved unusable on this machine — go straight to CLI.
        if WhisperServerBackend._disabled_now():
            return self._cli_fallback().transcribe(audio_path, context)

        # Ensure server is running
        try:
            self._start_server(abandoned_at=abandoned_at)
        except RequestAbandoned:
            raise
        except CoreMLNotLoaded:
            return self._serve_on_metal(audio_path, context, abandoned_at)
        except ServerStartSuperseded:
            if WhisperServerBackend._closed:
                # Quit or restart: nothing starts after a terminal shutdown,
                # whisper-cli included.
                raise TranscriptionError("Aura is shutting down")
            self._check_not_abandoned(abandoned_at)
            # A CPU/GPU switch or model change cancelled the load mid-dictation.
            print("[Whisper Server] Startup cancelled by a settings change; "
                  "this dictation uses whisper-cli.")
            return self._cli_fallback().transcribe(audio_path, context)
        except TranscriptionError as e:
            print(f"[Whisper Server] Unusable on this machine ({e}). "
                  "Falling back to whisper-cli per dictation.")
            return self._cli_fallback().transcribe(audio_path, context)
        # Retired while the server started: the server stays for the next
        # dictation, but this one sends it nothing (Sol mac r6).
        self._check_not_abandoned(abandoned_at)
        port = WhisperServerBackend._server_port
        # A failure counts against Core ML only while this is still the server.
        served_by = WhisperServerBackend._server_process

        # Build prompt
        one_window = _fits_one_window(audio_path)
        final_prompt = _request_prompt(self, context, one_window)

        # Adaptive request timeout (GPU). A healthy GPU transcribes a chunk in a small
        # fraction of its audio length, but under transient GPU contention (e.g. the
        # Wayfinder-OS whisperx stack loading its model on the SHARED GPU) a perfectly
        # healthy request can run several times slower. The old aggressive shrink
        # (floor 8s, dur*2+4) timed out on those slow-but-completing chunks, and the
        # recovery below then RELOADED the model — the multi-second "warm-up" stall the
        # user reported. A generous floor lets a slow chunk finish on the FIRST try, so
        # no reload happens; a timeout past THIS budget instead means a genuine wedge,
        # which the bounded restart handles. Still capped at the full limit so the whole
        # recovery can stay under the PROCESSING watchdog.
        #
        # CPU path (free tier): never shrink — base.en runs slower than realtime and a
        # cold restart + model load can itself exceed a short budget, starving a short
        # *final* chunk into a retry timeout that drops its words. Waiting beats losing
        # speech, and there is no fast GPU self-heal to win on CPU anyway.
        #
        # The full limit grows with the recording: with a fixed one, work that needed
        # 31 s failed the same way on every attempt and the dictation was lost.
        extra_time = _extra_audio_time(audio_path)
        full_timeout = float(self.timeout) + extra_time
        req_timeout = full_timeout
        if self.use_gpu:
            try:
                with contextlib.closing(wave.open(audio_path, "rb")) as _wf:
                    _dur = _wf.getnframes() / float(_wf.getframerate() or 16000)
                # full_timeout is the hard cap and must win even when it is below the
                # 15s floor (a short configured timeout) — hence min(cap, max(floor, …)),
                # NOT max(floor, min(cap, …)) which would return the floor > cap.
                req_timeout = min(full_timeout, max(15.0, _dur * 4.0 + 10.0))
            except Exception:
                pass  # unreadable header → fall back to the full configured timeout

        import urllib.request

        try:
            # Build the multipart request body ONCE. It is immutable bytes, so it is
            # safe to resubmit on a post-restart retry. A body-build failure (e.g. a
            # vanished audio file) is NOT a server problem and surfaces through the
            # generic handler below as a TranscriptionError, never the restart path.
            boundary = "----WayfinderBoundary"
            body = b""
            with open(audio_path, "rb") as f:
                audio_data = f.read()
            body += f"--{boundary}\r\n".encode()
            body += f'Content-Disposition: form-data; name="file"; filename="{os.path.basename(audio_path)}"\r\n'.encode()
            body += b"Content-Type: audio/wav\r\n\r\n"
            body += audio_data
            body += b"\r\n"
            body += f"--{boundary}\r\n".encode()
            body += b'Content-Disposition: form-data; name="response_format"\r\n\r\n'
            body += b"json\r\n"
            # Per request, not only at spawn: whisper-server applies these to
            # this request and resets after, so a changed setting takes effect
            # without a restart (the spawn flags never changed on the fly).
            for _field, _value in (
                ("beam_size", int(self.beam_size)), ("best_of", int(self.best_of)),
                ("language", whisper_cpp_language(self.language, self.model_path)),
            ):
                body += f"--{boundary}\r\n".encode()
                body += f'Content-Disposition: form-data; name="{_field}"\r\n\r\n'.encode()
                body += f"{_value}\r\n".encode()
            # Enforce the same no-temperature-retry policy as whisper-cli.
            # The server accepts -nf but v1.7.2/v1.9.1 never consult that flag
            # when constructing whisper_full_params: without this field it
            # silently uses a 0.2 increment and re-decodes uncertain speech
            # repeatedly. The multipart setting is supported by both pins.
            body += f"--{boundary}\r\n".encode()
            body += b'Content-Disposition: form-data; name="temperature_inc"\r\n\r\n'
            body += b"0.0\r\n"
            if sys.platform in ("darwin", "win32") and one_window:
                # Only the text is read. The server otherwise computes per-token
                # timestamps: MEASURED 3-14% slower (base.en, M3 Ultra), same WER;
                # ~5% on Windows (pinned b4938 CPU build, base.en), one line of text.
                body += f"--{boundary}\r\n".encode()
                body += b'Content-Disposition: form-data; name="no_timestamps"\r\n\r\n'
                body += b"true\r\n"
            else:
                # With timestamps, whisper-server wraps its text into 60-character
                # lines and Aura joins them with a space. Without this it wraps at
                # any token, inside a word too: "dictation" came out "dict ation".
                # Wrap only between words.
                body += f"--{boundary}\r\n".encode()
                body += b'Content-Disposition: form-data; name="split_on_word"\r\n\r\n'
                body += b"true\r\n"
            if final_prompt:
                body += f"--{boundary}\r\n".encode()
                body += b'Content-Disposition: form-data; name="prompt"\r\n\r\n'
                body += final_prompt.encode("utf-8")
                body += b"\r\n"
            body += f"--{boundary}--\r\n".encode()

            def _post(_port: int, _timeout: float) -> str:
                # Not for a dictation retired meanwhile, during the audio read
                # above or a recovery's start included (Sol mac r11).
                self._check_not_abandoned(abandoned_at)
                # Rebuilt per attempt: _start_server() may pick a DIFFERENT port on a
                # restart, so the URL must follow the live _server_port, not a stale one.
                req = urllib.request.Request(
                    f"http://127.0.0.1:{_port}/inference",
                    data=body,
                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                    method="POST",
                )
                request_started = time.perf_counter()
                resp = urlopen_loopback(req, timeout=_timeout)
                text = json.loads(resp.read().decode("utf-8")).get("text", "").strip()
                # Timings only: never include the recording, prompt, or text.
                print(f"[Whisper Server] Inference completed in "
                      f"{time.perf_counter() - request_started:.3f}s")
                return text

            try:
                # Initial attempt. ANY failure — connection refused/reset, a wedged or
                # merely slow inference worker (TimeoutError), OR a malformed/short/
                # undecodable response — routes to the SAME bounded recovery below, so
                # a bad response can never silently drop the chunk's words.
                text = _post(port, req_timeout)
                # A retired dictation's answer proves nothing about Core ML
                # (Sol mac r7).
                if (self._ready_only_fallback is not None
                        and WhisperServerBackend._abandoned == abandoned_at):
                    self._record_coreml_success()
                return text
            except Exception as e:
                # We deliberately do NOT re-POST to the same server before restarting:
                # after a client timeout the original /inference is usually still
                # running (whisper.cpp serialises inference behind the model mutex and
                # does not abort on client disconnect), so a bare re-POST would queue
                # behind the stuck request and duplicate work. Loosening req_timeout
                # above (so healthy-but-slow chunks finish on the first try) is what
                # avoids the needless model reload; the restart is reserved for a
                # genuine failure.
                #
                # Bound the server recovery (restart + one retry) with one deadline.
                # CLI salvage gets a separate, fixed window below: sharing this
                # deadline starved salvage whenever the retry consumed the last
                # second, producing a false "No speech detected" after valid audio.
                # Retired while in flight (sleep, Escape, the watchdog): no
                # restart and no Core ML failure for words nobody will type. A
                # restart could replace the next dictation's server, so every
                # later stage checks again (Sol mac r4/r5).
                self._check_not_abandoned(abandoned_at)
                recovery_deadline = time.monotonic() + full_timeout
                print(f"[Whisper Server] {type(e).__name__}: {e}. Restarting server...")
                coreml = self._ready_only_fallback is not None
                if coreml and WhisperServerBackend._server_process is served_by:
                    self._record_coreml_failure(f"request failed ({type(e).__name__})")
                try:
                    # force=True replaces a wedged-but-listening server (which would
                    # otherwise look "already running"); _start_server bounds every
                    # step of its own restart — lock, stop, probes, readiness — by the
                    # same deadline, so the whole recovery is hard-capped.
                    # Restarting Core ML is a cold load: its Metal twin replaces the
                    # failed server under this same deadline, and the CLI salvage
                    # below is Metal's, so the cascade fits the watchdog as Metal's
                    # does (Sol mac r3). The hand-over brings Core ML back unless
                    # this counted as its failure; then the next launch retries.
                    (self._ready_only_fallback or self)._start_server(
                        deadline=recovery_deadline, force=True, abandoned_at=abandoned_at)
                    # Retry once on the fresh server (fresh port), clamped to the
                    # remaining budget. Skip entirely if the restart already spent it.
                    remaining = recovery_deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("recovery budget exhausted before retry")
                    return _post(WhisperServerBackend._server_port, remaining)
                except Exception as retry_err:
                    self._check_not_abandoned(abandoned_at)
                    # Any recovery failure — still-dead server, _start_server() failure,
                    # malformed response, or exhausted budget — falls to the per-call
                    # whisper-cli salvage. Give it a FRESH bounded window: the server
                    # retry may have consumed its complete deadline, but that must not
                    # prevent an independent CLI process from saving the user's words.
                    # The fixed attempt/total budgets above keep the whole default
                    # cascade safely below the PROCESSING watchdog.
                    print(f"[Whisper Server] recovery failed ({retry_err}); "
                          "salvaging this chunk via whisper-cli.")
                    try:
                        cli_deadline = (
                            time.monotonic() + self._CLI_SALVAGE_TOTAL_BUDGET
                            + extra_time
                        )
                        return self._cli_fallback().transcribe(
                            audio_path, context, deadline=cli_deadline)
                    except RequestAbandoned:   # whisper-cli refused at its spawn
                        raise
                    except Exception as cli_err:
                        raise TranscriptionError(
                            f"whisper-server failed after restart ({retry_err}); "
                            f"whisper-cli salvage also failed: {cli_err}")
                finally:
                    if coreml and WhisperServerBackend._abandoned == abandoned_at:
                        self._schedule_coreml_hand_over()

        except TranscriptionError:
            raise
        except Exception as e:
            raise TranscriptionError(f"whisper-server transcription failed: {e}")


class FasterWhisperBackend(TranscriptionBackend):
    """
    Faster-Whisper backend for transcription.

    Inference runs through **CTranslate2**, not PyTorch. GPU acceleration therefore
    requires a CTranslate2 build that can open CUDA devices (stock PyPI wheels are
    NVIDIA-CUDA only). A ROCm-enabled *torch* install does **not** make this path
    use the AMD GPU — on AMD, expect CPU int8 unless a custom CT2 build is present.
    Prefer whisper.cpp + Vulkan for AMD GPU speed.
    """

    # Class-level model cache to avoid reloading
    _model_cache: dict = {}
    # True once we've logged why GPU was unavailable this process (avoid spam).
    _gpu_unavailable_logged: bool = False

    def __init__(
        self,
        model_size: str = "small",
        use_gpu: bool = False,
        compute_type: str = "float16",
        prompt: str = "I'm going to talk about what I've been working on today. The project is coming along well, and I don't think we'll have any issues. Let's take a look at the details and see what needs to happen next.",
        language: str = "en",
        beam_size: int = 5,
        best_of: int = 3,
        temperature: float = 0.0,
        custom_vocabulary: list = None,
        no_speech_threshold: float = 0.5,
        compression_ratio_threshold: float = 2.4,
        temperature_fallback: float = 0.0,
        suppress_nst: bool = False,
        vad_enabled: bool = True,
        vad_threshold: float = 0.3,
        gpu_device: str = "auto",  # legacy; ignored for CUDA index (Vulkan ordinal)
        cuda_device: str | int = "auto",  # CTranslate2 CUDA ordinal only
        timeout: float = 300.0,
    ):
        self.model_size = model_size
        self.use_gpu = use_gpu
        self.timeout = timeout  # wall-clock bound for the in-process transcribe+iteration
        self.compute_type = compute_type
        self.prompt = prompt
        self.language = language
        self.beam_size = beam_size
        self.best_of = best_of
        self.temperature = temperature
        self.custom_vocabulary = custom_vocabulary or []
        self.no_speech_threshold = no_speech_threshold
        self.compression_ratio_threshold = compression_ratio_threshold
        self.temperature_fallback = temperature_fallback
        self.suppress_nst = suppress_nst
        self.vad_enabled = vad_enabled
        self.vad_threshold = vad_threshold
        self.gpu_device = gpu_device  # kept for API compat; not used as CUDA index
        self.cuda_device = cuda_device

        self._model = None
        self._gpu_supported: Optional[bool] = None
        self._active_device: str = "cpu"  # set by _get_model after load

    def _build_prompt(self, context: str = "") -> str:
        """
        Build the final prompt intelligently based on available context.
        
        Strategy:
        - First chunk (no context): Use base prompt + custom vocabulary
        - Subsequent chunks: Use chunk context + custom vocabulary
        """
        parts = []
        
        if context:
            # Real context from previous chunk takes priority
            context_snippet = context.strip()[-200:] if len(context) > 200 else context.strip()
            parts.append(context_snippet)
        else:
            # First chunk - use base prompt
            if self.prompt:
                parts.append(self.prompt)
        
        # Always include custom vocabulary
        if self.custom_vocabulary:
            vocab_str = ", ".join(self.custom_vocabulary)
            parts.append(vocab_str)
        
        return " ".join(parts) if parts else ""
    
    def get_name(self) -> str:
        return "Faster-Whisper"
    
    def is_available(self) -> bool:
        """Check if faster-whisper is installed."""
        try:
            import faster_whisper
            return True
        except ImportError:
            return False

    @staticmethod
    def ctranslate2_cuda_device_count() -> int:
        """How many CUDA devices CTranslate2 can actually use (0 on AMD-only hosts).

        Faster-Whisper GPU = CT2 CUDA. Do **not** use ``torch.cuda.is_available()``:
        ROCm builds of PyTorch report True for AMD, but stock CT2 wheels still need
        NVIDIA drivers/libraries and will fail (or silently not see the GPU).
        """
        try:
            import ctranslate2
            return int(ctranslate2.get_cuda_device_count() or 0)
        except Exception:
            return 0

    def supports_gpu(self) -> bool:
        """True only when CTranslate2 reports at least one usable CUDA device."""
        if self._gpu_supported is not None:
            return self._gpu_supported

        if not self.is_available():
            self._gpu_supported = False
            return False

        n = self.ctranslate2_cuda_device_count()
        self._gpu_supported = n > 0
        if (
            not self._gpu_supported
            and self.use_gpu
            and not FasterWhisperBackend._gpu_unavailable_logged
        ):
            # One-shot notice so Settings "GPU on" + Faster-Whisper on AMD isn't mysterious.
            print(
                "[Faster-Whisper] No CUDA devices visible to CTranslate2 "
                f"(count={n}). GPU mode needs an NVIDIA-capable CT2 build; "
                "on AMD use whisper.cpp (Vulkan) for GPU, or Faster-Whisper on CPU.",
                flush=True,
            )
            FasterWhisperBackend._gpu_unavailable_logged = True
        return self._gpu_supported

    def _get_model(self):
        """Get or create the Whisper model (cached). Falls back to CPU on GPU failure."""
        if self._model is not None:
            return self._model

        want_gpu = bool(self.use_gpu and self.supports_gpu())
        # CUDA ordinal only. Never reuse Vulkan/ggml ``gpu_device`` indices here —
        # those enumerations differ and a bad index forces CUDA fail → CPU-large.
        device_index = self._cuda_device_index() if want_gpu else 0
        cache_key = (
            self.model_size,
            want_gpu,
            self.compute_type if want_gpu else "int8",
            device_index,
        )
        if cache_key in FasterWhisperBackend._model_cache:
            self._model = FasterWhisperBackend._model_cache[cache_key]
            self._active_device = "cuda" if want_gpu else "cpu"
            return self._model

        from faster_whisper import WhisperModel

        device = "cuda" if want_gpu else "cpu"
        compute_type = self.compute_type if device == "cuda" else "int8"

        # Not for a dictation retired meanwhile, during the CUDA discovery
        # above or the import included (Sol mac r11).
        _check_dictation()
        try:
            self._model = WhisperModel(
                self.model_size,
                device=device,
                device_index=device_index,
                compute_type=compute_type,
            )
            self._active_device = device
        except Exception as e:
            # Fall back to CPU on GPU memory errors or other GPU failures
            if device == "cuda":
                print(
                    f"[Faster-Whisper] CUDA load failed ({e}); "
                    "falling back to CPU int8 — this is slow for large models. "
                    "Prefer whisper.cpp + Vulkan on AMD, or fix CUDA/cuBLAS. "
                    f"(device_index={device_index}, compute_type={compute_type})",
                    flush=True,
                )
                _check_dictation()   # retired during the failed GPU load: no CPU one
                try:
                    self._model = WhisperModel(
                        self.model_size,
                        device="cpu",
                        compute_type="int8",
                    )
                    self._active_device = "cpu"
                    # Cache under the CPU key so the next call doesn't re-try a broken CUDA path.
                    cache_key = (self.model_size, False, "int8", 0)
                except Exception as cpu_e:
                    raise TranscriptionError(
                        f"Failed to load Faster-Whisper model on both GPU and CPU: {cpu_e}"
                    )
            else:
                raise TranscriptionError(f"Failed to load Faster-Whisper model: {e}")

        FasterWhisperBackend._model_cache[cache_key] = self._model
        return self._model

    def _cuda_device_index(self) -> int:
        """CUDA device ordinal for CTranslate2 (not Vulkan gpu_device).

        Prefer dedicated ``faster_whisper_cuda_device`` when set. Otherwise 0.
        The shared Settings ``gpu_device`` picker is Vulkan/ggml-ordered and must
        not be passed through as a CUDA index.
        """
        # Optional future config; default safe.
        raw = getattr(self, "cuda_device", None)
        if raw is None or raw == "" or raw == "auto":
            return 0
        try:
            return max(0, int(raw))
        except (ValueError, TypeError):
            return 0
    
    def transcribe(self, audio_path: str, context: str = "") -> str:
        """
        Transcribe an audio file using Faster-Whisper.
        
        Args:
            audio_path: Path to the audio file to transcribe
            context: Optional context from previous transcription for continuity
            
        Returns:
            Transcribed text string
            
        Raises:
            TranscriptionError: If transcription fails
        """
        if not self.is_available():
            raise TranscriptionError(
                "Faster-Whisper is not installed. "
                "Install with: pip install faster-whisper"
            )
        
        if not Path(audio_path).exists():
            raise TranscriptionError(f"Audio file not found: {audio_path}")
        
        try:
            model = self._get_model()
            
            # Prepare transcription options
            language = self.language if self.language.lower() != "auto" else None
            
            # Build prompt with custom vocabulary and context
            final_prompt = _request_prompt(self, context)
            
            # Build temperature: use fallback list if temperature_fallback > 0
            temp = self.temperature
            if self.temperature_fallback > 0:
                temp = [self.temperature, self.temperature + self.temperature_fallback,
                        self.temperature + self.temperature_fallback * 2]

            # Build VAD parameters when enabled
            vad_params = None
            if self.vad_enabled:
                vad_params = dict(
                    threshold=self.vad_threshold,
                    min_speech_duration_ms=100,
                    min_silence_duration_ms=700,
                    speech_pad_ms=200,
                )

            # faster-whisper returns a lazy generator; the actual work happens during segment
            # iteration, so the timed function must include the iteration. The in-process call
            # blocks in C and can't be killed by a thread timeout — on timeout we raise so the
            # pipeline emits TRANSCRIPTION_ERROR and resets rather than hanging forever.
            def _do_transcribe():
                segments, _info = model.transcribe(
                    audio_path,
                    language=language,
                    initial_prompt=final_prompt,
                    beam_size=self.beam_size,
                    best_of=self.best_of,
                    temperature=temp,
                    vad_filter=self.vad_enabled,
                    vad_parameters=vad_params,
                    condition_on_previous_text=True,
                    no_speech_threshold=self.no_speech_threshold,
                    compression_ratio_threshold=self.compression_ratio_threshold,
                    suppress_blank=self.suppress_nst,
                    word_timestamps=False,
                )
                return " ".join(seg.text.strip() for seg in segments).strip()

            from wayfinder.utils.timeout import run_with_timeout, CallTimeout
            try:
                return run_with_timeout(_do_transcribe, self.timeout)
            except CallTimeout:
                raise TranscriptionError(
                    f"Faster-Whisper transcription timed out after {self.timeout:.0f}s"
                )

        except TranscriptionError:
            raise
        except Exception as e:
            raise TranscriptionError(f"Faster-Whisper transcription failed: {e}")


def _friendly_cloud_error(e: Exception) -> str:
    """
    Map a raw cloud-backend exception to a plain-language, user-facing message.

    Inspects an HTTP status code on the exception where the SDK exposes one, and
    otherwise falls back to string-matching str(e). Returns a friendly string —
    the caller still raises TranscriptionError(...) with it.
    """
    status = getattr(e, "status_code", None) or getattr(e, "status", None)
    concise = ' '.join(str(e).split())[:200]
    msg = concise.lower()

    is_auth = (
        status == 401
        or "401" in msg
        or "unauthorized" in msg
        or "api key" in msg
        or "authentication" in msg
    )
    is_rate = status == 429 or "429" in msg or "rate limit" in msg
    is_network = (
        "connection" in msg
        or "timeout" in msg
        or "timed out" in msg
        or "dns" in msg
        or "getaddrinfo" in msg
        or "network" in msg
        or "name resolution" in msg
        or "unreachable" in msg
    )

    if is_auth:
        return "Cloud API key was rejected — check it in Settings."
    if is_rate:
        return "Cloud service is rate-limited — try again in a moment."
    if is_network:
        return "Couldn't reach the cloud service — check your internet."
    return f"Cloud transcription failed: {concise}"


class GroqWhisperBackend(TranscriptionBackend):
    """
    Groq Whisper API backend for ultra-fast cloud transcription.
    Uses Groq's LPU hardware for ~10x faster inference than standard Whisper.
    
    Note: Groq has a 896 character limit for the prompt parameter.
    Same Whisper Large-v3 model, dramatically lower latency.
    """
    
    def __init__(
        self,
        api_key: str = "",
        model: str = "whisper-large-v3",
        language: str = "en",
        prompt: str = "",
        temperature: float = 0.0,
        custom_vocabulary: list = None,
    ):
        self.api_key = api_key or os.environ.get("GROQ_API_KEY", "")
        self.model = model
        self.language = language
        self.prompt = prompt
        self.temperature = temperature
        self.custom_vocabulary = custom_vocabulary or []
        self._client = None
    
    def _build_prompt(self, context: str = "") -> str:
        """
        Build the prompt with context and custom vocabulary.
        
        Note: Groq has a strict 896 character limit for prompts.
        We prioritize: custom vocabulary > context > base prompt
        """
        GROQ_PROMPT_LIMIT = 896
        parts = []
        
        # Start with custom vocabulary (most important for accuracy)
        vocab_str = ""
        if self.custom_vocabulary:
            vocab_str = ", ".join(self.custom_vocabulary)
            if len(vocab_str) < GROQ_PROMPT_LIMIT - 100:  # Leave room for context
                parts.append(vocab_str)
        
        # Calculate remaining space
        current_len = len(" ".join(parts)) if parts else 0
        remaining = GROQ_PROMPT_LIMIT - current_len - 10  # Buffer
        
        if context and remaining > 50:
            # Use context from previous transcription
            context_snippet = context.strip()
            if len(context_snippet) > remaining:
                context_snippet = context_snippet[-(remaining):]
            parts.insert(0, context_snippet)  # Context first, then vocab
        elif self.prompt and remaining > 50:
            # Use base prompt if no context
            prompt_snippet = self.prompt
            if len(prompt_snippet) > remaining:
                prompt_snippet = prompt_snippet[:remaining]
            parts.insert(0, prompt_snippet)
        
        result = " ".join(parts) if parts else ""
        
        # Final safety check
        if len(result) > GROQ_PROMPT_LIMIT:
            result = result[:GROQ_PROMPT_LIMIT]
            print(f"[Groq Whisper] ⚠ Prompt truncated to {GROQ_PROMPT_LIMIT} chars")
        
        return result
    
    def get_name(self) -> str:
        return "Groq Whisper (Ultra-Fast)"
    
    def is_available(self) -> bool:
        """Check if groq is installed and API key is set."""
        try:
            import groq
            return bool(self.api_key)
        except ImportError:
            return False
    
    def supports_gpu(self) -> bool:
        """Cloud API - runs on Groq's LPU hardware."""
        return True
    
    def _get_client(self):
        """Get or create the Groq client."""
        if self._client is not None:
            return self._client
        
        if not self.api_key:
            raise TranscriptionError(
                "Groq API key not set. "
                "Set GROQ_API_KEY environment variable or configure in settings."
            )
        
        try:
            import groq
            self._client = groq.Groq(
                api_key=self.api_key,
                timeout=60.0,
            )
            return self._client
        except Exception as e:
            raise TranscriptionError(f"Failed to initialize Groq client: {e}")
    
    def transcribe(self, audio_path: str, context: str = "") -> str:
        """
        Transcribe an audio file using Groq's Whisper API.
        
        Args:
            audio_path: Path to the audio file to transcribe
            context: Optional context from previous transcription for continuity
            
        Returns:
            Transcribed text string
            
        Raises:
            TranscriptionError: If transcription fails
        """
        if not self.is_available():
            if not self.api_key:
                raise TranscriptionError("Groq API key not configured.")
            raise TranscriptionError(
                "groq package is not installed. "
                "Install with: pip install groq"
            )
        
        if not Path(audio_path).exists():
            raise TranscriptionError(f"Audio file not found: {audio_path}")
        
        try:
            client = self._get_client()
            
            # Build prompt with context and vocabulary
            prompt = _request_prompt(self, context)
            
            # Log for debugging
            file_size = Path(audio_path).stat().st_size
            print(f"[Groq Whisper] Sending {file_size / 1024:.1f}KB audio file...")
            
            import time
            start_time = time.time()
            
            # Groq Whisper API call
            with open(audio_path, "rb") as audio_file:
                # Prepare API parameters
                params = {
                    "model": self.model,
                    "file": audio_file,
                    "response_format": "text",
                    "temperature": self.temperature,
                }
                
                # Add optional parameters
                if prompt:
                    params["prompt"] = prompt
                
                # Language (None = auto-detect)
                if self.language and self.language.lower() != "auto":
                    params["language"] = self.language
                
                # Not for a dictation retired meanwhile, during the client's
                # setup or the file open included (Sol mac r11).
                _check_dictation()
                transcription = client.audio.transcriptions.create(**params)
            
            elapsed = time.time() - start_time
            print(f"[Groq Whisper] ✓ Transcription received in {elapsed:.2f}s")
            
            # Response is just text when response_format="text"
            return transcription.strip() if isinstance(transcription, str) else transcription.text.strip()
            
        except RequestAbandoned:
            raise
        except Exception as e:
            print(f"[Groq Whisper] ✗ Error: {e}")
            raise TranscriptionError(_friendly_cloud_error(e))


class OpenAIWhisperBackend(TranscriptionBackend):
    """
    OpenAI Whisper API backend for cloud transcription.
    Uses OpenAI's hosted Whisper model for high-quality transcription.
    """
    
    def __init__(
        self,
        api_key: str = "",
        model: str = "whisper-1",
        language: str = "en",
        prompt: str = "",
        temperature: float = 0.0,
        custom_vocabulary: list = None,
    ):
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.model = model
        self.language = language
        self.prompt = prompt
        self.temperature = temperature
        self.custom_vocabulary = custom_vocabulary or []
        self._client = None
    
    def _build_prompt(self, context: str = "") -> str:
        """Build the prompt with context and custom vocabulary."""
        parts = []
        
        if context:
            context_snippet = context.strip()[-200:] if len(context) > 200 else context.strip()
            parts.append(context_snippet)
        elif self.prompt:
            parts.append(self.prompt)
        
        if self.custom_vocabulary:
            vocab_str = ", ".join(self.custom_vocabulary)
            parts.append(vocab_str)
        
        return " ".join(parts) if parts else ""
    
    def get_name(self) -> str:
        return "OpenAI Whisper (Cloud)"
    
    def is_available(self) -> bool:
        """Check if openai is installed and API key is set."""
        try:
            import openai
            return bool(self.api_key)
        except ImportError:
            return False
    
    def supports_gpu(self) -> bool:
        """Cloud API - GPU is handled server-side."""
        return True  # Always "GPU" since it runs on OpenAI's servers
    
    def _get_client(self):
        """Get or create the OpenAI client."""
        if self._client is not None:
            return self._client
        
        if not self.api_key:
            raise TranscriptionError(
                "OpenAI API key not set. "
                "Set OPENAI_API_KEY environment variable or configure in settings."
            )
        
        try:
            import openai
            # Set a reasonable timeout (60 seconds for audio transcription)
            self._client = openai.OpenAI(
                api_key=self.api_key,
                timeout=60.0,  # 60 second timeout
            )
            return self._client
        except Exception as e:
            raise TranscriptionError(f"Failed to initialize OpenAI client: {e}")
    
    def transcribe(self, audio_path: str, context: str = "") -> str:
        """
        Transcribe an audio file using OpenAI's Whisper API.
        
        Args:
            audio_path: Path to the audio file to transcribe
            context: Optional context from previous transcription for continuity
            
        Returns:
            Transcribed text string
            
        Raises:
            TranscriptionError: If transcription fails
        """
        if not self.is_available():
            if not self.api_key:
                raise TranscriptionError("OpenAI API key not configured.")
            raise TranscriptionError(
                "openai package is not installed. "
                "Install with: pip install openai"
            )
        
        if not Path(audio_path).exists():
            raise TranscriptionError(f"Audio file not found: {audio_path}")
        
        try:
            client = self._get_client()
            
            # Build prompt with context and vocabulary
            prompt = _request_prompt(self, context)
            
            # Log for debugging
            file_size = Path(audio_path).stat().st_size
            print(f"[OpenAI Whisper] Sending {file_size / 1024:.1f}KB audio file...")
            
            # OpenAI Whisper API call
            with open(audio_path, "rb") as audio_file:
                # Prepare API parameters
                params = {
                    "model": self.model,
                    "file": audio_file,
                    "response_format": "text",
                    "temperature": self.temperature,
                }
                
                # Add optional parameters
                if prompt:
                    params["prompt"] = prompt
                
                # Language (None = auto-detect)
                if self.language and self.language.lower() != "auto":
                    params["language"] = self.language
                
                # Not for a dictation retired meanwhile, during the client's
                # setup or the file open included (Sol mac r11).
                _check_dictation()
                transcription = client.audio.transcriptions.create(**params)
            
            print(f"[OpenAI Whisper] ✓ Transcription received")
            
            # Response is just text when response_format="text"
            return transcription.strip() if isinstance(transcription, str) else transcription.text.strip()
            
        except RequestAbandoned:
            raise
        except Exception as e:
            print(f"[OpenAI Whisper] ✗ Error: {e}")
            raise TranscriptionError(_friendly_cloud_error(e))


def warm_up_transcription(config: dict) -> bool:
    """Pre-load the transcription model so the first dictation is instant.

    Only does work for backends that benefit from a persistent process — today
    that's whisper-server mode, which loads the ~1.5GB model into VRAM once and
    keeps it resident. For per-invocation backends (whisper-cli) there's nothing
    to warm, so this is a cheap no-op. Designed to be called in a daemon thread
    at app startup; never raises.
    """
    try:
        backend = get_backend(config)
        warm = getattr(backend, "warm_up", None)
        if callable(warm):
            loaded = warm() is not False
            if (loaded and isinstance(backend, WhisperServerBackend)
                    and sys.platform == "darwin" and backend.use_gpu
                    and config.get("whisper_coreml_encoder", True)):
                try:
                    from wayfinder.utils.macos_coreml import schedule_preparation
                    schedule_preparation(config, backend)
                except Exception as exc:
                    print(f"[Whisper] Encoder comparison deferred ({type(exc).__name__}); keeping Metal")
            return loaded
    except Exception as e:
        print(f"[Transcription] Warm-up skipped: {e}")
    return False


# A config snapshot carries the WhisperServerBackend.load_epoch() it was read
# under, so a server start for it after a CPU/GPU or model switch is
# cancelled however long the snapshot waited (a recording, a queued warm-up).
LOAD_EPOCH_KEY = "_whisper_load_epoch"


# Stand-ins already announced this session: said once, not on every dictation.
_parakeet_notices: set = set()


def _speech_model_folders() -> list:
    from wayfinder.utils.platform import get_data_dir, get_whisper_model_search_dirs

    folders = [*get_whisper_model_search_dirs(flatpak=IS_FLATPAK), get_data_dir() / "whisper-models"]
    if os.environ.get("APPDIR"):
        folders.append(Path(os.environ["APPDIR"]) / "usr" / "share" / "whisper-models")
    return folders


def _parakeet_cli(cli_binary: str) -> Optional[str]:
    """The parakeet-cli that goes with *cli_binary*, if this install has one."""
    binary = parakeet.cli_beside(cli_binary)
    if binary is None:
        # A Windows graphics-card folder without it: the processor build has it.
        from wayfinder.utils.windows_whisper import cpu_twin

        binary = parakeet.cli_beside(cpu_twin(cli_binary))
    return binary


def heard_by_parakeet(config: dict) -> bool:
    """Whether Parakeet hears this dictation, not a stand-in. It takes no
    context, so hearing something again runs the identical command."""
    from wayfinder.license import transcription_model_allowed

    model_path = config.get("model_path")
    return bool(
        config.get("transcription_backend", "whisper_cpp") == "whisper_cpp"
        and parakeet.is_parakeet_model(model_path)
        and transcription_model_allowed(model_path)
        and parakeet.hears(config.get("language", "en"))
        and _parakeet_cli(_resolve_whisper_cli_binary(config.get(
            "whisper_binary", "~/whisper.cpp/build/bin/whisper-cli"))))


def _parakeet_or_stand_in(config: dict, cli_binary: str, use_gpu: bool, load_epoch: int):
    """(backend, None) to run Parakeet, or (None, model) for an installed Whisper
    model to run instead. With neither, a backend that says why."""
    model_path = config.get("model_path", "")
    binary = _parakeet_cli(cli_binary)
    language = config.get("language", "en")
    if not parakeet.hears(language):
        problem = f"{parakeet.NAME} does not hear the language '{language}'"
    elif binary is None:
        problem = f"This install cannot run {parakeet.NAME} (parakeet-cli is missing)"
    else:
        problem = ""

    def _parakeet(unavailable: str = ""):
        return ParakeetCppBackend(
            parakeet_binary=binary or "parakeet-cli",
            model_path=model_path,
            threads=config.get("threads", 4),
            timeout=config.get("timeout", 120),
            use_gpu=use_gpu,
            unavailable=unavailable,
        )

    if not problem:
        # The last model's resident server must not stay loaded, and one still
        # loading is cancelled rather than waited for. Only one started before
        # any later switch: that one is the new model's.
        if load_epoch == WhisperServerBackend.load_epoch():
            WhisperServerBackend.supersede()
        WhisperServerBackend.shutdown(before_epoch=load_epoch + 1)
        return _parakeet(), None
    stand_in = parakeet.whisper_stand_in(model_path, language, _speech_model_folders(), use_gpu)
    if stand_in is None:
        return _parakeet(f"{problem}, and no installed Whisper model can take over. "
                         "Download one: turn on \"Show advanced settings\" in Settings, "
                         "then open Whisper model catalog."), None
    path, name = stand_in
    notice = f"{problem}. Using Whisper {name} instead."
    if notice not in _parakeet_notices:
        _parakeet_notices.add(notice)
        _log_gpu_event(f"⚠️ {notice}")  # the app's activity log
    return None, path


def get_backend(config: dict) -> TranscriptionBackend:
    """
    Factory function to create the appropriate transcription backend.

    Args:
        config: Configuration dictionary with transcription settings

    Returns:
        A TranscriptionBackend instance
    """
    # Read before any setting: a switch landing between the two reads then
    # cancels this backend's server start rather than mislabelling it.
    load_epoch = config.get(LOAD_EPOCH_KEY)
    # The caller's settings, before the presets below are folded into a copy:
    # what the Core ML preparation job is keyed on (see warm_up_transcription).
    requested_config = config
    if load_epoch is None:
        load_epoch = WhisperServerBackend.load_epoch()
    backend_type = config.get("transcription_backend", "whisper_cpp")

    # License gating (F1): a hand-edited config.json must not unlock a premium backend
    # (Groq/OpenAI cloud, Faster-Whisper) or a non-Base model without a license. When the
    # selected backend/model needs a premium feature the gate doesn't grant, fall back
    # to the free local whisper.cpp backend (with Base) and log one line. The
    # licensed path and the separate GPU gate below are untouched.
    try:
        from wayfinder.license import get_feature_gate
        _gate = get_feature_gate()
    except Exception:
        _gate = None

    def _has_feature(feature: str) -> bool:
        try:
            return bool(_gate.has_feature(feature)) if _gate is not None else False
        except Exception:
            return False

    if not _has_feature("tone_system") and (
        config.get("output_tone", "minimal") != "minimal"
        or config.get("caricature_mode", False)
    ):
        config = dict(config)
        config["output_tone"] = "minimal"
        config["caricature_mode"] = False
        config["prompt"] = "Dictation with natural speech."

    _premium_backend_feature = {
        "groq_whisper": "cloud_backends",
        "openai_whisper": "cloud_backends",
        "faster_whisper": "faster_whisper",
    }.get(backend_type)

    # The local model that would be loaded (cloud backends don't gate on large_models —
    # their "whisper-large-v3" is the standard cloud model, not the premium local tier).
    _local_model = (
        config.get("faster_whisper_model", "small")
        if backend_type == "faster_whisper"
        else config.get("model_path", "")
    )

    _gate_reason = None
    if _premium_backend_feature and not _has_feature(_premium_backend_feature):
        _gate_reason = (f"backend '{backend_type}' requires the "
                        f"'{_premium_backend_feature}' license feature")
    elif backend_type not in ("groq_whisper", "openai_whisper"):
        try:
            from wayfinder.license import transcription_model_allowed
            _model_allowed = transcription_model_allowed(_local_model, _gate)
        except Exception:
            _model_allowed = False
        if not _model_allowed:
            _gate_reason = (
                f"model '{_local_model}' requires the 'large_models' license feature"
            )

    if _gate_reason:
        print(f"[Transcription] {_gate_reason} — falling back to free local "
              f"whisper.cpp (Base model on CPU).")
        backend_type = "whisper_cpp"
        config = dict(config)
        config["transcription_backend"] = "whisper_cpp"
        # Downgrade any non-Base model to an installed Base model, in this copy of
        # the settings only.
        try:
            from wayfinder.license import transcription_model_allowed
            _saved_model_allowed = transcription_model_allowed(
                config.get("model_path", ""), _gate
            )
        except Exception:
            _saved_model_allowed = False
        if not _saved_model_allowed:
            config["model_path"] = free_whisper_model_fallback(config.get("model_path"))
            if not os.path.exists(os.path.expanduser(config["model_path"])):
                # The missing Base path makes transcription fail closed rather
                # than run the Ultra model.
                print(
                    "[Transcription] No free Whisper model found to replace Ultra weight; "
                    "refusing additional models without license (install Base to continue)."
                )

    # GPU entitlement: Ultra-only for every model. Enforced here so config.json
    # cannot unlock acceleration without a license. Every GPU-capable backend below uses
    # use_gpu_effective instead of the raw config value.
    try:
        from wayfinder.license import gpu_allowed_for_model
        # Prefer the (possibly downgraded) local model path for the size check.
        _gpu_model_ref = (
            config.get("faster_whisper_model", "small")
            if backend_type == "faster_whisper"
            else config.get("model_path", _local_model)
        )
        _gpu_allowed = gpu_allowed_for_model(_gpu_model_ref)
    except Exception:
        _gpu_allowed = False
    use_gpu_effective = bool(config.get("use_gpu", False)) and _gpu_allowed

    # Prompt enrichment is entitlement-aware at the backend factory boundary.
    # That keeps direct get_backend() callers and hand-edited configs from using
    # paid custom vocabulary while still allowing the
    # built-in Dev and Casual dictionaries as part of the licensed tone system.
    _effective_prompt = str(config.get("prompt", "") or "")
    _user_vocabulary: list[str] = []
    if _has_feature("custom_vocabulary"):
        # The spellings a user asked for in corrections are terms too.
        _user_vocabulary = user_vocabulary_terms(config)

    _effective_tone = str(config.get("output_tone", "minimal") or "minimal")
    _builtin_vocabulary: list[str] = []
    if _has_feature("tone_system"):
        _builtin_vocabulary = builtin_style_vocabulary(_effective_tone)
    # Gamer mode (macOS game chat): the game in front primes Whisper with its
    # chat slang. Free, like game chat itself; set per dictation by the app.
    _gamer_vocabulary = [str(w) for w in (config.get("gamer_vocabulary") or []) if str(w).strip()]
    if _gamer_vocabulary:
        _builtin_vocabulary = _gamer_vocabulary
    # User terms last and first in the budget: Whisper keeps the prompt's tail.
    _effective_custom_vocabulary = vocabulary_prompt_terms(_user_vocabulary, _builtin_vocabulary)

    # accuracy_mode presets now only feed Faster-Whisper (not measured there);
    # whisper.cpp uses whisper_decoding() - greedy - below.
    accuracy_mode = config.get("accuracy_mode", "balanced")
    accuracy_presets = {
        "fast": {"beam_size": 1, "best_of": 1},
        "balanced": {"beam_size": 3, "best_of": 2},
        "high": {"beam_size": 5, "best_of": 3},
    }
    if accuracy_mode in accuracy_presets:
        preset = accuracy_presets[accuracy_mode]
        config = dict(config)  # Don't mutate the original
        config["beam_size"] = preset["beam_size"]
        config["best_of"] = preset["best_of"]

    if backend_type == "faster_whisper":
        return FasterWhisperBackend(
            model_size=config.get("faster_whisper_model", "small"),
            use_gpu=use_gpu_effective,
            compute_type=config.get("faster_whisper_compute_type", "float16"),
            prompt=_effective_prompt,
            language=config.get("language", "en"),
            beam_size=config.get("beam_size", 5),
            best_of=config.get("best_of", 3),
            temperature=config.get("temperature", 0.0),
            custom_vocabulary=_effective_custom_vocabulary,
            no_speech_threshold=config.get("no_speech_threshold", 0.5),
            compression_ratio_threshold=config.get("compression_ratio_threshold", 2.4),
            temperature_fallback=config.get("temperature_fallback", 0.0),
            suppress_nst=config.get("suppress_nst", False),
            vad_enabled=config.get("faster_whisper_vad_enabled", True),
            vad_threshold=config.get("faster_whisper_vad_threshold", 0.3),
            # Never pass Vulkan gpu_device as CUDA index (different enumeration).
            cuda_device=config.get("faster_whisper_cuda_device", "auto"),
            # Wall-clock recovery bound for the in-process call. Generous default (CPU transcribe
            # can be slow) — honored from config if the user sets it.
            timeout=config.get("faster_whisper_timeout", 300.0),
        )
    elif backend_type == "openai_whisper":
        return OpenAIWhisperBackend(
            api_key=config.get("openai_api_key", ""),  # From config or OPENAI_API_KEY env var
            model=config.get("openai_whisper_model", "whisper-1"),
            language=config.get("language", "en"),
            prompt=_effective_prompt,
            temperature=config.get("temperature", 0.0),
            custom_vocabulary=_effective_custom_vocabulary,
        )
    elif backend_type == "groq_whisper":
        return GroqWhisperBackend(
            api_key=config.get("groq_api_key", ""),  # From config or GROQ_API_KEY env var
            model=config.get("groq_whisper_model", "whisper-large-v3"),
            language=config.get("language", "en"),
            prompt=_effective_prompt,
            temperature=config.get("temperature", 0.0),
            custom_vocabulary=_effective_custom_vocabulary,
        )
    else:
        # Default to whisper.cpp — use server mode if enabled (keeps model in memory
        # for instant transcription). Server mode is the default, but it requires the
        # whisper-server binary: the Flatpak bundles it, and a from-source install may
        # only have whisper-cli built. So fall back to the per-invocation CLI backend
        # whenever the server binary is absent — instant where possible, always working.
        cli_binary = _resolve_whisper_cli_binary(
            config.get("whisper_binary", "~/whisper.cpp/build/bin/whisper-cli")
        )
        if sys.platform == "win32" and use_gpu_effective:
            # Windows bundles the Vulkan build beside the CPU one; GPU mode (already
            # license-gated above) runs it, and its CPU twin stays the fallback.
            from wayfinder.utils.windows_whisper import gpu_twin

            cli_binary = gpu_twin(cli_binary) or cli_binary
        # After the licence gate above, so Free never gets here with Parakeet.
        if parakeet.is_parakeet_model(config.get("model_path")):
            parakeet_backend, stand_in = _parakeet_or_stand_in(
                config, cli_binary, use_gpu_effective, load_epoch)
            if parakeet_backend is not None:
                return parakeet_backend
            config = dict(config, model_path=stand_in)
            requested_config = dict(requested_config, model_path=stand_in)
        coreml_selected = False
        coreml_pending = False
        selected_model_path = config.get("model_path", "~/whisper.cpp/models/ggml-base.en.bin")
        if (sys.platform == "darwin" and use_gpu_effective
                and config.get("whisper_coreml_encoder", True)):
            from wayfinder.utils.macos_coreml import (
                converted_model_path, coreml_resident, coreml_twin,
            )

            coreml_binary = coreml_twin(cli_binary, config.get("model_path", ""))
            if (coreml_binary and config.get("whisper_server_mode", True)
                    and not coreml_resident(
                        _derive_whisper_server_binary(coreml_binary),
                        str(converted_model_path(config.get("model_path", ""))),
                        config.get("threads", 4))):
                # Its server takes ~11 s to load on an M1, Metal's under 1 s: a
                # dictation right after launch (or any reload) runs on Metal
                # while Core ML loads beside it and takes over when idle.
                coreml_binary = None
                coreml_pending = True
            metal_cli_binary = cli_binary
            if coreml_binary:
                cli_binary = coreml_binary
                selected_model_path = str(converted_model_path(config.get("model_path", "")))
                coreml_selected = True
                print("[Whisper] macOS encoder: Core ML (automatic)")
        _wc_beam, _wc_best_of = whisper_decoding(config)
        if config.get("whisper_server_mode", True):
            def _server_backend(binary: str, model: str, startup_timeout: float):
                backend = WhisperServerBackend(
                    whisper_server_binary=binary,
                    model_path=model,
                    port=config.get("whisper_server_port", 8178),
                    threads=config.get("threads", 4),
                    # Short, dedicated timeout (see config: whisper_server_timeout) so a
                    # wedged inference worker is caught fast → restart + retry can salvage
                    # the dictation before the 120s PROCESSING watchdog abandons it.
                    timeout=config.get("whisper_server_timeout", 30),
                    startup_timeout=startup_timeout,
                    use_gpu=use_gpu_effective,
                    beam_size=_wc_beam,
                    best_of=_wc_best_of,
                    language=config.get("language", "en"),
                    entropy_threshold=config.get("entropy_threshold", 2.6),
                    no_speech_threshold=config.get("no_speech_threshold", 0.5),
                    suppress_nst=config.get("suppress_nst", False),
                    prompt=_effective_prompt,
                    custom_vocabulary=_effective_custom_vocabulary,
                )
                backend.bind_to_epoch(load_epoch)
                return backend

            server_binary = _derive_whisper_server_binary(cli_binary)
            server_backend = _server_backend(
                server_binary, selected_model_path, 120.0 if coreml_selected else 30.0)
            if coreml_selected:
                # Resident now, but it can die before this dictation reaches
                # it: then Metal serves rather than an ~11 s Core ML load.
                server_backend._ready_only_fallback = _server_backend(
                    _derive_whisper_server_binary(metal_cli_binary),
                    config.get("model_path", "~/whisper.cpp/models/ggml-base.en.bin"), 30.0)
                server_backend._ready_only_config = requested_config
            if server_backend.is_available():
                # Not for a dictation retired while this ran (Sol mac r7).
                if coreml_pending and not _retired_dictation():
                    from wayfinder.utils.macos_coreml import schedule_preparation
                    schedule_preparation(requested_config, server_backend)
                return server_backend
            if sys.platform in ("darwin", "win32") and not Path(
                    os.path.expanduser(str(server_backend.model_path or ""))).is_file():
                # is_available() also needs the model; say which one is missing.
                print("[Transcription] no speech model installed yet "
                      f"({server_backend.model_path or 'none configured'}) — "
                      "download one in Settings or the welcome guide.")
            else:
                print("[Transcription] whisper-server binary not found — using whisper-cli "
                      "(per-dictation model load). Build whisper-server for instant mode.")
        return WhisperCppBackend(
            whisper_binary=cli_binary,
            model_path=selected_model_path,
            prompt=_effective_prompt or "Dictation with natural speech.",
            threads=config.get("threads", 6),
            timeout=config.get("timeout", 120),
            use_gpu=use_gpu_effective,
            gpu_layers=config.get("gpu_layers", 0),
            beam_size=_wc_beam,
            best_of=_wc_best_of,
            language=config.get("language", "en"),
            entropy_threshold=config.get("entropy_threshold", 2.6),
            no_speech_threshold=config.get("no_speech_threshold", 0.5),
            temperature=config.get("temperature", 0.0),
            temperature_fallback=config.get("temperature_fallback", 0.0),
            # Vocabulary and suppression
            custom_vocabulary=_effective_custom_vocabulary,
            suppress_nst=config.get("suppress_nst", False),
        )


def _collapse_whisper_repetitions(text: str) -> str:
    """Collapse a stuck decode that repeats 2-4 words over and over to one copy.

    Same bar as the longer loops in chunking.py: LOOP_MIN_RUN copies in a row,
    word for word (case and punctuation aside). Anything less is speech. Three
    neighbours that only looked alike used to count, which silently cut "to the
    store and to the bank and to the post office", phone numbers and lists.
    A garbled loop left in the text can be seen; missing words can't.
    """
    from wayfinder.core.chunking import LOOP_MIN_RUN, _loop_norm

    words = text.split()
    changed = False
    for size in (2, 3, 4):
        norm = [_loop_norm(word) for word in words]
        kept = []
        i = 0
        while i < len(words):
            end = i + size
            while norm[end:end + size] == norm[i:i + size]:
                end += size
            if end - i >= size * LOOP_MIN_RUN:
                kept.extend(words[i:i + size])
                i = end
                changed = True
            else:
                kept.append(words[i])
                i += 1
        words = kept
    return " ".join(words) if changed else text


def _collapse_repeated_sentences_for_phrase_match(text: str) -> str:
    """Return one sentence for exact repeats, only for hallucination matching."""
    import re

    sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', text.strip()) if s.strip()]
    if len(sentences) < 2:
        return text

    def key(sentence: str) -> str:
        return re.sub(r'[^a-z0-9]+', ' ', sentence.lower()).strip()

    first = key(sentences[0])
    if first and all(key(s) == first for s in sentences[1:]):
        return sentences[0]
    return text


# Known Whisper phrase-hallucinations: on silence/noise Whisper often emits one of
# these stock YouTube-caption phrases. Only ever matched against the ENTIRE cleaned
# output (never stripped mid-sentence) — a real utterance that merely contains one of
# these is left untouched.
_WHISPER_PHRASE_HALLUCINATIONS = frozenset({
    'thank you for watching',
    'thanks for watching',
    'thank you',
    'thank you.',
    "i'll see you next time",
    "we'll see you next time",
    "we'll be right back",
    "i'm going to talk to you about what's going on today",
    'please subscribe',
    'like and subscribe',
    'subtitles by the amara.org community',
    'you',
})


def _noise_phrase_words(text: str) -> tuple:
    """Lowercased words, every run of punctuation or whitespace a single
    break, for the noise path's phrase check only (Sol pr67 r8)."""
    import re

    return tuple(re.sub(r'[\W_]+', ' ', (text or '').lower()).split())


_NOISE_PHRASE_WORDS = frozenset(
    _noise_phrase_words(phrase) for phrase in _WHISPER_PHRASE_HALLUCINATIONS)
_NOISE_PHRASE_MAX_WORDS = max(len(words) for words in _NOISE_PHRASE_WORDS)


def _made_of_known_phrases(words: tuple) -> bool:
    """Whether *words* split, end to end, into known catch-phrases only."""
    ends = [True] + [False] * len(words)
    for end in range(1, len(words) + 1):
        for size in range(1, min(_NOISE_PHRASE_MAX_WORDS, end) + 1):
            if ends[end - size] and words[end - size:end] in _NOISE_PHRASE_WORDS:
                ends[end] = True
                break
    return bool(words) and ends[-1]


def _is_whisper_phrase_hallucination(text: str, *, noise_check: bool = False) -> bool:
    """Whether *text* is, in full, one of Whisper's known silence/noise
    catch-phrases — matched the same way :func:`clean_whisper_artifacts`
    matches it at the end of its cleanup (repeated sentences collapsed,
    trailing punctuation stripped). Never a mid-sentence substring match.

    *noise_check* (Sol pr67 r8): the noise path's own check ignores every
    mark and space between words, then asks whether the whole text is made
    of catch-phrases and nothing else: "Thank you, thank you", "Thank
    you.Thank you." and a repeated "Subtitles by the Amara.org community."
    all are, while "Turn it down. Turn it down." over a fan is speech.
    Splitting into sentences first kept missing a repeat written some new
    way. Normal cleanup (noise_check=False) keeps 2dad2af's exact
    behaviour: trailing punctuation only.
    """
    stripped = (text or "").strip()
    if not noise_check:
        candidate = _collapse_repeated_sentences_for_phrase_match(stripped)
        key = candidate.lower().rstrip('.!?,;: ').strip()
        return key in _WHISPER_PHRASE_HALLUCINATIONS

    return _made_of_known_phrases(_noise_phrase_words(stripped))


# Whisper's bracketed/parenthesized non-speech annotations ("[audience noise]",
# "(sound of the rain)") built only from known noise vocabulary. Shared by
# clean_whisper_artifacts and _strip_non_speech_markers below (Sol pr67 r2) so
# the speech-guard's own safety copy strips exactly what normal cleanup does,
# instead of a second, drifting copy of the same pattern.
_NOISE_WORD = (
    r'(?:audience|background|street|wind|static|noise|noises|sound|sounds|'
    r'music|applause|laughter|laughing|laughs|coughing|coughs?|typing|'
    r'keyboard|clicking|clicks|silence|silent|inaudible|unintelligible|'
    r'indistinct|chatter|murmuring|breathing|sighs?|sighing|sniffs?|'
    r'sniffing|beeping|buzzing|humming|rustling|footsteps|door|engine|'
    r'clapping|claps|cheering|cheers|whistling|whistles|ringing|phone|'
    r'camera|shutter|snapping|snaps|tapping|taps|knocking|knocks|'
    r'banging|thud|thumping|crowd|birds?|chirping|barking|dog|rain|'
    r'thunder|water|waves|crackling|scraping|shuffling|whispering|'
    r'whispers|mumbling|mumbles|gasps?|gasping|groans?|groaning|'
    r'grunts?|grunting|snoring|yawning|swallowing|throat|clearing)'
)
# Short joiners ("[sound of wind]", "(sound of the rain)") may sit between
# noise words; the annotation must still start and end with one.
_NOISE_JOINER = r'(?:\s+(?:of|the|a|an|and|in|from|with))*'
_NOISE_MARKER = r'\s*' + _NOISE_WORD + r'(?:' + _NOISE_JOINER + r'\s+' + _NOISE_WORD + r'){0,2}\s*'


def _symmetric_wrapper_spans(text: str, symbols: str, *, unclosed: bool):
    """Pair original delimiter runs without bridging separate annotations.

    Asterisk run lengths distinguish nested single/double/triple wrappers;
    music symbols share one kind. Only outer spans are yielded, so total
    scanning and coverage work stays linear even with deep nesting.
    """
    stack = []
    start = i = 0
    while i < len(text):
        if text[i] not in symbols:
            i += 1
            continue
        end = i + 1
        if symbols == '*':
            while end < len(text) and text[end] == '*':
                end += 1
        kind = end - i if symbols == '*' else 1
        if not stack:
            start = i
        if stack and stack[-1] == kind:
            stack.pop()
            if not stack:
                yield start, end
        else:
            stack.append(kind)
        i = end
    if stack and unclosed:
        yield start, len(text)


def _strip_non_speech_markers(text: str) -> str:
    """Remove Whisper's own non-speech annotations: *laughing*, [BLANK_AUDIO],
    [Music], (background noise), ♪, special-token leaks like <|endoftext|>
    or a <|0.00|> timestamp ... — the exact patterns
    :func:`clean_whisper_artifacts` strips during normal cleanup, reused here
    (Sol pr67 r2) to build a safety copy for the speech-guard's own checks,
    which must never read one of Whisper's own annotations, or a leaked
    special token like <|endoftext|>, as a transcribed word (Sol pr67 r3).
    """
    import re

    covered = [False] * len(text)
    for start, end in _symmetric_wrapper_spans(text, '*', unclosed=False):
        # Retain normal cleanup's established 40-character annotation limit.
        # Unmatched marks are stripped below without swallowing their text.
        if len(text[start:end].strip('*')) <= 40:
            covered[start:end] = [True] * (end - start)
    text = ''.join(' ' if gone else ch for ch, gone in zip(text, covered))
    text = re.sub(r'\*+', '', text)
    text = re.sub(r'\[BLANK_AUDIO\]', ' ', text, flags=re.IGNORECASE)
    text = re.sub(r'\[SILENCE\]', ' ', text, flags=re.IGNORECASE)
    text = re.sub(r'\[MUSIC\]', ' ', text, flags=re.IGNORECASE)
    text = re.sub(r'\[APPLAUSE\]', ' ', text, flags=re.IGNORECASE)
    text = re.sub(r'\[' + _NOISE_MARKER + r'\]', ' ', text, flags=re.IGNORECASE)
    text = re.sub(r'\(' + _NOISE_MARKER + r'\)', ' ', text, flags=re.IGNORECASE)
    text = re.sub(r'♪+', ' ', text)
    # Whisper special-token leaks: <|endoftext|>, a <|0.00|> timestamp, etc.
    text = re.sub(r'<\|[^|]*\|>', ' ', text)
    return text


# Anything Whisper wrapped, whatever it says inside: [Music], (door opens),
# {noise}, full-width and CJK brackets, <|endoftext|>.
_WRAP_OPENERS = '[({（【「『'
_WRAP_CLOSERS = '])}）】」』'
# Whisper's own music symbols (its tokenizer's non-speech set), all one kind.
_MUSIC_SYMBOLS = '♩♪♫♬♭♮♯'


def _noise_check_safety_copy(text: str) -> str:
    """A safety copy of *text* for the noise-verdict speech-guard's own two
    checks ONLY (Sol pr67 r2) — never what Raw Transcript, or anything else
    downstream, sees: an accepted recording's text is returned unchanged.

    Nothing Whisper wrapped counts as a spoken word here, whatever is
    inside (Sol pr67 r6). Erring towards removal is safe on this path only:
    these are recordings 1.3.0 dropped outright as having no speech
    activity, so a wrongly rejected one is dropped exactly as it was
    before, while annotation text wrongly counted as speech would type
    something that was never said.

    What is wrapped is worked out on the original text in one pass, then
    removed together (Sol pr67 r8): removing one kind of bracket first
    exposed another kind's contents ("[noise (] loud [) noise]"). Brackets
    of every kind, and <| |> special tokens, count as one nesting depth, so
    a crossed or mismatched pair still covers everything between; an opener
    never closed covers to the end, a closer never opened, from the start.
    Symmetric wrappers are paired on their original delimiter runs. Equal
    asterisk runs close their matching nesting level; all music symbols use
    one delimiter kind. Separate annotations cannot swallow the speech
    between them. An unclosed annotation still covers to the end. Whitespace is then
    canonicalised the same way normal cleanup does right before its own
    final hallucination check.
    """
    import re

    text = text or ""
    covered = [False] * len(text)
    depth = 0
    cut_before = 0
    i = 0
    while i < len(text):
        if text.startswith('<|', i) or text[i] in _WRAP_OPENERS:
            width = 2 if text.startswith('<|', i) else 1
            depth += 1
            covered[i:i + width] = [True] * width
        elif text.startswith('|>', i) or text[i] in _WRAP_CLOSERS:
            width = 2 if text.startswith('|>', i) else 1
            covered[i:i + width] = [True] * width
            if depth:
                depth -= 1
            else:
                cut_before = i + width
        else:
            width = 1
            if depth:
                covered[i] = True
        i += width
    covered[:cut_before] = [True] * cut_before
    for symbols in ('*', _MUSIC_SYMBOLS):
        for start, end in _symmetric_wrapper_spans(text, symbols, unclosed=True):
            covered[start:end] = [True] * (end - start)
    kept = ''.join(' ' if gone else ch for ch, gone in zip(text, covered))
    return re.sub(r'\s+', ' ', kept).strip()


# whisper.cpp refuses more than 8 decoders ("too many decoders requested"),
# which made a hand-edited beam_size of 9+ fail every dictation.
WHISPER_MAX_DECODERS = 8


def whisper_decoding(config: dict) -> tuple[int, int]:
    """(beam_size, best_of) for the whisper.cpp backends: greedy by default.

    docs/EVAL-2026-09-24.md (beam search): on 228 clips x base.en/small.en/
    turbo, beam 2-8 never beat greedy (every CI includes zero or favours
    greedy), cost 7-47% more time, and on the resident server made identical
    requests return different text. The old Accuracy Mode presets and the
    beam_size/best_of keys every saved config carries are therefore ignored;
    the hidden ``whisper_beam_size`` key (1-8) remains for experiments.
    """
    try:
        beam = int(config.get("whisper_beam_size", 1) or 1)
    except (TypeError, ValueError):
        beam = 1
    beam = max(1, min(beam, WHISPER_MAX_DECODERS))
    # best_of only matters for temperature fallback; keep it within the cap.
    return beam, (1 if beam == 1 else min(beam, 5))


def clean_whisper_artifacts(
    text: str, *, collapse_repetitions: bool = True
) -> str:
    """
    Clean up common Whisper transcription artifacts.

    This runs on ALL transcriptions regardless of post-processing settings.
    Removes known Whisper hallucination patterns:
    - Repeated dots/periods (. . . . . or .........)
    - Repeated punctuation patterns
    - Trailing silence artifacts
    - [BLANK_AUDIO] markers
    - Music/sound effect markers like ♪ or [Music]
    """
    if not text or not text.strip():
        return text
    
    import re
    
    original = text
    
    # Fix double-quote used as apostrophe in contractions (Whisper artifact)
    # e.g., Let"S → Let's, don"t → don't, I"m → I'm, we"ll → we'll
    text = re.sub(r'(\w)"([stmdlrv]\b)', r"\1'\2", text, flags=re.IGNORECASE)
    # Also handle "ll, "re, "ve (two-letter suffixes)
    text = re.sub(r'(\w)"(ll|re|ve)\b', r"\1'\2", text, flags=re.IGNORECASE)

    # Remove Whisper's own non-speech annotations: *laughing*, [BLANK_AUDIO],
    # [Music], (background noise), ♪ ... — "[audience noise]" was typed
    # verbatim into a user's document when they dictated near-silence (launch
    # feedback). Shared with the speech-guard's safety copy (Sol pr67 r2) so
    # both strip exactly the same patterns.
    text = _strip_non_speech_markers(text)

    # Fix angle brackets that Whisper inserts instead of punctuation
    # < often replaces commas, > often replaces periods
    text = re.sub(r'\s*<\s+', ', ', text)   # "word< next" or "word < next" -> "word, next"
    text = re.sub(r'\s*>\s*\.', '.', text)   # ">." -> "."
    text = re.sub(r'\s*>\s+', '. ', text)    # "word> next" or "word > next" -> "word. next"
    text = re.sub(r'<$', '', text)            # trailing <
    text = re.sub(r'>$', '', text)            # trailing >
    # Remove any remaining isolated angle brackets
    text = re.sub(r'<', '', text)
    text = re.sub(r'>', '', text)
    
    # Remove repeated dots with spaces: ". . . . ." or ". . ."
    # This pattern captures 2 or more dots separated by spaces
    text = re.sub(r'(\.\s*){2,}', '. ', text)
    
    # Remove repeated dots without spaces: "......" or "…"
    text = re.sub(r'\.{3,}', '...', text)  # Normalize to max 3 dots (ellipsis)
    text = re.sub(r'…+', '...', text)  # Unicode ellipsis
    
    # Remove standalone ellipsis at start/end
    text = re.sub(r'^\s*\.{1,3}\s*', '', text)
    text = re.sub(r'\s*\.{2,3}\s*$', '.', text)
    
    # Remove repeated commas, question marks, exclamation marks
    text = re.sub(r',{2,}', ',', text)
    text = re.sub(r'\?{2,}', '?', text)
    text = re.sub(r'!{2,}', '!', text)
    
    # Remove trailing/leading dots that aren't sentence endings
    # e.g., ". . ." at the end becomes nothing
    text = re.sub(r'\s+\.\s*$', '.', text)
    
    # Someone may really say the same words five times in a row, so let the
    # user opt out without disabling the other guards in this function.
    if collapse_repetitions:
        text = _collapse_whisper_repetitions(text)
        # _collapse_whisper_repetitions only tries 2-4 word windows, so a stuck
        # decode that loops a whole SENTENCE (whisper-server runs -nf, so it
        # never retries a looping decode itself) passes through untouched.
        # Same one bar as wayfinder_main's chunk_text_looks_looped (Sol loop
        # r4): LOOP_MIN_RUN FULL copies, so 3-4 copies of an intentionally
        # repeated sentence or unpunctuated phrase survive cleanup too.
        from wayfinder.core.chunking import (
            collapse_phrase_window_loops,
            collapse_sentence_loops,
        )

        text = collapse_sentence_loops(text)
        text = collapse_phrase_window_loops(text)

    # Clean up multiple spaces
    text = re.sub(r'\s+', ' ', text)

    text = text.strip()

    # Drop the whole thing if the entire cleaned output is a known Whisper
    # phrase-hallucination (the stock YouTube-caption strings it emits on silence).
    # Only the ENTIRE output is checked — never a mid-sentence substring.
    if _is_whisper_phrase_hallucination(text):
        # Say it was dropped, never what it said (Sol pr67 r2) — the speech-
        # guard's own diagnostics must not leak recognized text either.
        print("[Transcription] Dropped Whisper phrase-hallucination")
        return ""

    # Log if we cleaned something
    if text != original.strip():
        removed_chars = len(original.strip()) - len(text)
        if removed_chars > 5:  # Only log if we removed substantial artifacts
            print(f"[Transcription] Cleaned {removed_chars} chars of Whisper artifacts")

    return text


# =============================================================================
# Custom Vocabulary (Ultra): prompt budget + "heard -> write" corrections
# =============================================================================

# whisper.cpp keeps only the LAST n_text_ctx/2 (224) tokens of the prompt, so
# anything early in a long prompt is silently dropped. ~3.5 chars/token for
# English terms; this leaves room for the base prompt and punctuation hint.
VOCAB_PROMPT_CHAR_BUDGET = 560
VOCAB_TERM_MAX_CHARS = 80
VOCAB_MAX_REPLACEMENTS = 100


def normalize_vocabulary_terms(raw) -> list[str]:
    """User terms: stripped, <= 80 chars, case-insensitively de-duplicated."""
    if not isinstance(raw, (list, tuple)):
        return []
    seen, terms = set(), []
    for term in raw:
        term = " ".join(str(term or "").split())[:VOCAB_TERM_MAX_CHARS]
        if term and term.lower() not in seen:
            seen.add(term.lower())
            terms.append(term)
    return terms


def vocabulary_prompt_terms(user_terms, builtin_terms=(),
                            budget: int = VOCAB_PROMPT_CHAR_BUDGET) -> list[str]:
    """Order and trim vocabulary for Whisper's prompt window.

    The user's own terms go LAST (the end of the prompt is what Whisper keeps
    and weighs most) and take the budget first, in their order; built-in tone
    lists (dev/casual) fill whatever room is left, in front of them.
    """
    user = normalize_vocabulary_terms(list(user_terms or []))
    kept_user, used = [], 0
    for term in user:
        cost = len(term) + 2
        if used + cost > budget:
            break
        kept_user.append(term)
        used += cost
    taken = {t.lower() for t in kept_user}
    kept_builtin = []
    for term in builtin_terms or ():
        cost = len(term) + 2
        if term.lower() in taken or used + cost > budget:
            continue
        kept_builtin.append(term)
        taken.add(term.lower())
        used += cost
    return kept_builtin + kept_user


def parse_vocabulary_replacements(raw) -> list[tuple[str, str]]:
    """Accept [[heard, write]], [{"heard","write"}] or ["heard -> write"]."""
    pairs, seen = [], set()
    if not isinstance(raw, (list, tuple)):
        return pairs
    for item in raw:
        heard = write = None
        if isinstance(item, (list, tuple)) and len(item) == 2:
            heard, write = item
        elif isinstance(item, dict):
            heard, write = item.get("heard"), item.get("write")
        elif isinstance(item, str):
            for arrow in ("->", "→", "=>"):
                if arrow in item:
                    heard, write = item.split(arrow, 1)
                    break
        heard = " ".join(str(heard or "").split())[:VOCAB_TERM_MAX_CHARS]
        write = " ".join(str(write or "").split())[:VOCAB_TERM_MAX_CHARS]
        if not heard or not write or heard == write or heard.lower() in seen:
            continue
        seen.add(heard.lower())
        pairs.append((heard, write))
        if len(pairs) >= VOCAB_MAX_REPLACEMENTS:
            break
    return pairs


def apply_vocabulary_replacements(text: str, replacements, terms=(), style_terms=()) -> str:
    """Replace each "heard" phrase (whole words, any case, any spacing) with its
    exact "write" spelling, in ONE pass, then respell near-misses of ``terms``
    and ``style_terms`` (snap_near_vocabulary).

    Idempotent - it runs after transcription and again after cleanup: text
    already in a "write" spelling is matched first and kept (casing
    normalised), so "aura -> Wayfinder Aura" never becomes "Wayfinder Wayfinder
    Aura", and inserted text is never re-scanned. Longest phrases win.
    """
    import re

    pairs = parse_vocabulary_replacements(replacements)
    if text and pairs:
        target = {}
        for heard, write in pairs:
            target.setdefault(" ".join(write.lower().split()), write)
            target.setdefault(" ".join(heard.lower().split()), write)
        phrases = sorted(target, key=len, reverse=True)
        # A contraction is one word: "Don -> Daan" must not turn "don't" into
        # "Daan't". Only a possessive "'s" may follow ("Don's" -> "Daan's").
        end = r"(?!\w|['’](?!s\b)\w)"
        pattern = re.compile(
            "|".join(r"(?<!\w)" + r"\s+".join(re.escape(w) for w in phrase.split()) + end
                     for phrase in phrases),
            re.IGNORECASE)
        text = pattern.sub(lambda m: target[" ".join(m.group(0).lower().split())], text)
    return snap_near_vocabulary(text, terms, style_terms)


# Whisper rarely misspells a rare name the same way twice (Turbo Q5 wrote
# "Aeron" and "Arrhawn" for "Arawn"), so an exact "heard -> write" pair can't
# keep up. A word is respelled as one of the user's terms when it sounds the
# same (vocabulary_sound_key), is about as long, looks close, and is not real
# English (core.wordlist, the top 60,000 words): "Aaron", "Iran" and "niece"
# are left alone and still need a correction. The Dev and Casual styles add
# their built-in lists' uncommon words (Qwen, kubectl, Ollama) the same way.
VOCAB_SNAP_MIN_CHARS = 4
VOCAB_SNAP_MIN_SIMILARITY = 0.55
VOCAB_SNAP_SHORT_KEY_SIMILARITY = 0.75  # keys of 3 or fewer ("Aura" -> "*R*") collide more


def vocabulary_sound_key(word: str) -> str:
    """A rough sound skeleton: "Arawn", "Aeron" and "Arrhawn" all give "*R*N".

    Spellings that sound alike map together (ph/f, c/k/s, doubled letters, a
    silent h or final e, w and y used as vowels). Each run of vowels becomes
    one "*", so "collide" (K*L*D) and "Claude" (KL*D) stay apart.
    """
    import re

    vowels = "aeiou"
    w = re.sub(r"[^a-z]", "", str(word or "").lower())
    for a, b in (("sch", "sk"), ("sh", "X"), ("ch", "X"), ("th", "0"), ("ph", "f"),
                 ("wh", "w"), ("ck", "k"), ("gh", "g"), ("dg", "j"), ("qu", "kw"),
                 ("q", "k"), ("x", "ks"), ("z", "s")):
        w = w.replace(a, b)
    w = re.sub(r"c(?=[eiy])", "s", w).replace("c", "k")
    w = re.sub(r"(?<=.)h", "", w)
    if len(w) > 3 and w[-1] == "e" and w[-2] not in vowels + "y":
        w = w[:-1]
    out = []
    for i, ch in enumerate(w):
        prev, nxt = w[i - 1:i], w[i + 1:i + 2]
        if ch == "y":
            ch = "y" if i == 0 and nxt and nxt in vowels else "a"
        elif ch == "w":
            if prev and prev in vowels:
                ch = "a"  # aw, ew, ow: part of the vowel
            elif not nxt or nxt not in vowels + "y":
                continue  # before a consonant: silent
        out.append(ch)
    key = re.sub(r"(.)\1+", r"\1", "".join(out))
    return re.sub(r"[aeiou]+", "*", key).upper()


def _english_words():
    from .wordlist import COMMON_WORDS, MID_WORDS, STOP_WORDS

    return STOP_WORDS, MID_WORDS, COMMON_WORDS


def _is_english(word: str) -> bool:
    low = word.lower()
    return any(low in tier for tier in _english_words())


def snap_near_vocabulary(text: str, terms, style_terms=()) -> str:
    """Respell near-misses of single-word vocabulary with its exact spelling.

    ``terms`` are the user's (any word of 4+ letters). ``style_terms`` are the
    active style's built-in list; only its uncommon words count (Qwen, kubectl,
    not "merge" or "Claude", whose near-misses are mostly real words such as
    "clawed"), and only for a word no user term claims. A word is respelled
    only when it has 4+ letters, is lowercase or Capitalised (no acronyms,
    CamelCase or contractions), stands alone (not part of a path, file name,
    URL or address), is not real English and is not already a term. The
    sound keys must match, the length and spelling be close, and no other
    term may share the sound (Grok and Groq): then the word is left alone.

    A term that is not English also gets its own casing back ("pytorch" ->
    "PyTorch"; normalize_whisper_caps lowercases inner capitals).
    """
    import re
    from difflib import SequenceMatcher

    if not text or not (terms or style_terms):
        return text

    def _index(words, style):
        by_key: dict[str, list[str]] = {}
        for term in normalize_vocabulary_terms(list(words or ())):
            if (len(term) >= VOCAB_SNAP_MIN_CHARS and re.fullmatch(r"[A-Za-z]+", term)
                    and not (style and _is_english(term))):
                by_key.setdefault(vocabulary_sound_key(term), []).append(term)
        return by_key

    indexes = [i for i in (_index(terms, False), _index(style_terms, True)) if i]
    if not indexes:
        return text
    known = {t.lower() for t in list(terms or ()) + list(style_terms or ())}
    spelling: dict[str, str] = {}
    for by_key in reversed(indexes):  # the user's casing wins
        for group in by_key.values():
            spelling.update({t.lower(): t for t in group if not _is_english(t)})

    def _pick(word, low, key, by_key):
        group = by_key.get(key, ())
        if len(group) > 1:
            return word  # two terms sound alike: don't guess
        candidates = [t for t in group if abs(len(t) - len(word)) <= max(2, len(t) // 3)]
        floor = VOCAB_SNAP_MIN_SIMILARITY
        if len(key) <= 3:
            # "Aira" -> "Aura" but not "Oura" -> "Aura".
            floor = VOCAB_SNAP_SHORT_KEY_SIMILARITY
            candidates = [t for t in candidates if t[0].lower() == low[0]]
        if not candidates:
            return None
        term = candidates[0]
        return term if SequenceMatcher(None, low, term.lower()).ratio() >= floor else None

    def _snap(match):
        word = match.group(0)
        low = word.lower()
        if low in known:
            return spelling.get(low, word)
        if (len(word) < VOCAB_SNAP_MIN_CHARS or word[1:] != word[1:].lower()
                or _is_english(word)):
            return word  # also acronyms and identifiers (AURA, KWin, WayfinderAura)
        key = vocabulary_sound_key(word)
        for by_key in indexes:
            picked = _pick(word, low, key, by_key)
            if picked is not None:
                return picked
        return word

    # Whole words, possessive 's allowed; never part of a contraction (aren't),
    # a path, file name, URL or address (src/wayfinder, package.json, a@b).
    return re.sub(r"(?<![\w'’./\\@-])[A-Za-z]+(?=(?:['’]s)?(?![\w'’/\\@-]|\.\w))", _snap, text)


def builtin_style_vocabulary(tone: str) -> list[str]:
    """The built-in list a style primes Whisper with (Dev and Casual only)."""
    return {"dev": DEV_VOCABULARY, "casual": CASUAL_VOCABULARY}.get(str(tone or ""), [])


def _licensed(feature: str) -> bool:
    try:
        from wayfinder.license import get_feature_gate

        return bool(get_feature_gate().has_feature(feature))
    except Exception:
        return False


def user_vocabulary_terms(config: dict) -> list[str]:
    """The user's terms plus the spellings their corrections write. No gate:
    callers check Custom Vocabulary (licensed_vocabulary_terms, get_backend)."""
    return normalize_vocabulary_terms(
        list(config.get("custom_vocabulary", []) or [])
        + [write for _heard, write in parse_vocabulary_replacements(
            config.get("vocabulary_replacements", []))]
    )


def licensed_vocabulary_replacements(config: dict) -> list[tuple[str, str]]:
    """The user's corrections, only when Custom Vocabulary is licensed."""
    if not _licensed("custom_vocabulary"):
        return []
    return parse_vocabulary_replacements(config.get("vocabulary_replacements", []))


def licensed_vocabulary_terms(config: dict) -> list[str]:
    """The user's terms near-misses snap to, only when Custom Vocabulary is licensed."""
    if not _licensed("custom_vocabulary"):
        return []
    return user_vocabulary_terms(config)


def licensed_style_vocabulary(config: dict) -> list[str]:
    """The active style's built-in list, only when styles are licensed."""
    if not _licensed("tone_system"):
        return []
    return builtin_style_vocabulary(config.get("output_tone", "minimal"))


def drop_whisper_prompt_leak(text: str, custom_vocabulary: list | None = None) -> str:
    """Drop a chunk that begins with Aura's former internal vocabulary marker.

    Older/currently-running server prompts may still echo ``Vocabulary:`` on
    silence.  Only activate this compatibility guard when vocabulary hints are
    configured; ordinary dictation containing the word "vocabulary" elsewhere
    is left untouched.
    """
    if not text or not custom_vocabulary:
        return text

    import re

    if re.match(r"^\s*vocabulary\s*:", text, flags=re.IGNORECASE):
        print(f"[Transcription] Dropped Whisper vocabulary prompt leak: {text!r}")
        return ""
    return text


# Words that join real speech but never sit between the comma-joined terms of
# the vocabulary prompt, so one of them ends an echo run. A leading "and" needs
# no entry: observed echoes start "and Aura, Wayfinder, ..." and the run
# simply begins at the first term.
_ECHO_RUN_BREAKERS = frozenset({
    "a", "an", "and", "the", "or", "but", "so", "to", "of", "in", "on", "at",
    "for", "with", "from", "by", "is", "are", "was", "be", "it", "this", "that",
    "then", "also", "plus", "i", "you", "we", "my", "our", "your",
    "um", "uh", "hmm", "er", "ah", "like", "okay", "ok", "yeah",
})
# Garbled terms Whisper may leave inside or after an echo run ("Cure, g" for
# "Cyrus, Cru, Git"): up to this many words in a row.
_ECHO_MAX_GAP = 2


def _echo_words(text: str) -> list:
    """(lowercased word, start, end) for every word of *text*."""
    import re

    return [(m.group(0).lower(), m.start(), m.end())
            for m in re.finditer(r"[^\W_]+(?:['’][^\W_]+)*", text or "")]


def _echo_term_keys(custom_vocabulary) -> list:
    """Each vocabulary term as a word tuple, in prompt order, first kept."""
    keys, seen = [], set()
    for term in custom_vocabulary or []:
        key = tuple(word for word, _, _ in _echo_words(str(term)))
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


def vocabulary_prompt_echo_terms(text: str, custom_vocabulary: list | None = None) -> list:
    """The vocabulary terms *text* echoes from Whisper's prompt, or [].

    On a quiet stretch, Whisper can write back the vocabulary list it was
    primed with instead of the speech: "and Aura, Wayfinder, r." for a 1-4 s
    recording, or "Arawn, Aura, Wayfinder, Cure, g" twice for a 15 s quiet
    chunk (7 times between 2026-09-28 and 2026-10-25). Each echo is a
    comma-separated run of the user's terms in their prompt order, with a few
    garbled terms mixed in.

    Text alone cannot tell that from a user who says "Arawn, Aura, Wayfinder."
    on purpose, so this is only the suspicion; transcribe_with_config confirms
    it by hearing the audio again without a prompt. The bar is set to fire on
    every observed echo and stay quiet on ordinary dictation: a run needs two
    terms that are neighbours in the prompt with a comma between them, and
    then either three terms or at least half of the text.
    """
    words = _echo_words(text)
    keys = _echo_term_keys(custom_vocabulary)
    if not words or not keys:
        return []

    by_first: dict = {}
    for index, key in enumerate(keys):
        by_first.setdefault(key[0], []).append((key, index))
    for candidates in by_first.values():
        candidates.sort(key=lambda pair: -len(pair[0]))

    def term_at(i):
        for key, index in by_first.get(words[i][0], ()):
            if tuple(word for word, _, _ in words[i:i + len(key)]) == key:
                return index, len(key)
        return None

    def comma_between(left_word, right_word):
        return "," in text[words[left_word][2]:words[right_word][1]]

    i = 0
    while i < len(words):
        found = term_at(i)
        if found is None:
            i += 1
            continue
        hits = [(found[0], i, i + found[1])]   # (term index, first word, word after)
        j = last_end = i + found[1]
        gap = 0
        while j < len(words):
            found = term_at(j)
            if found is not None:
                hits.append((found[0], j, j + found[1]))
                j = last_end = j + found[1]
                gap = 0
                continue
            if gap == _ECHO_MAX_GAP or words[j][0] in _ECHO_RUN_BREAKERS:
                break
            gap += 1
            j += 1
        # Garbled terms after the last exact one, still in its comma list.
        end = last_end
        while (end < len(words) and end - last_end < _ECHO_MAX_GAP
               and words[end][0] not in _ECHO_RUN_BREAKERS
               and comma_between(end - 1, end)):
            end += 1

        neighbours = sum(
            1 for (left, _, left_end), (right, right_start, _) in zip(hits, hits[1:])
            if right == left + 1 and comma_between(left_end - 1, right_start)
        )
        if neighbours and (len(hits) >= 3 or 2 * (end - i) >= len(words)):
            return [" ".join(keys[index]) for index in dict.fromkeys(h[0] for h in hits)]
        i = max(end, i + 1)
    return []


def _sound_key(letters: str) -> str:
    """A rough English sound key: "arawn" and "aaron" both give "arn"."""
    import re

    s = letters
    for pattern, sound in ((r"ph", "f"), (r"ck", "k"), (r"c(?=[eiy])", "s"),
                           (r"[cq]", "k"), (r"x", "ks"), (r"z", "s"),
                           (r"dg", "j"), (r"th", "t")):
        s = re.sub(pattern, sound, s)
    if not s:
        return ""
    key = ("a" if s[0] in "aeiouy" else s[0]) + re.sub(r"[aeiouywh]", "", s[1:])
    return re.sub(r"(.)\1+", r"\1", key)


def _sounds_like(heard: str, term: str) -> bool:
    """Whether *heard* (letters only) is *term* or a near-miss of it."""
    from difflib import SequenceMatcher

    if heard == term or SequenceMatcher(None, heard, term).ratio() >= 0.75:
        return True
    # Two-letter keys ("ar" for Aura) would match "are", "or" and "air".
    heard_key, term_key = _sound_key(heard), _sound_key(term)
    return len(term_key) >= 3 and SequenceMatcher(None, heard_key, term_key).ratio() >= 0.8


# Word groupings two decodes of one utterance may split differently:
# "check out" / "checkout", "Postgres QL" / "PostgreSQL".
_AGREE_MOVES = ((1, 1), (1, 2), (1, 3), (2, 1), (3, 1))
# Beyond this many word pairs the comparison is skipped (and the decodes are
# treated as disagreeing): a single decode never carries that much speech.
_AGREE_MAX_CELLS = 40_000


def vocabulary_echo_reproduced(echoed: list, prompted: str, unprompted: str) -> bool:
    """Whether the unprompted pass heard the same utterance as the prompted
    one, so the *echoed* terms in it were really said.

    Every echoed term in the prompted text must come back spelled the same,
    word splits aside ("Postgres QL" for PostgreSQL, "check out" for
    checkout), and the whole utterance must agree: at least 80% of each
    side's words matched, in order. Only the words around the terms may
    come back as near-misses ("turnin" for turning).

    An echoed term never matches a near-miss. Fuzzy evidence for the terms
    themselves kept confirming other speech: "badly coded." for "Baldy,
    Codex.", then an exact "Zeathe" vouching for the rest (Sol echo r2-r4).
    So each term is one unit, matched exactly or not at all. A list the
    user really said and the unprompted pass misspells ("Aaron" for Arawn)
    is typed as that pass heard it: the words arrive, without the user's
    spelling. "Push Git to main." still cannot vouch for "Git, Main,
    FoxGrid.", nor "Git, Main." pass for it.
    """
    import math

    p = [word for word, _, _ in _echo_words(prompted)]
    u = [word for word, _, _ in _echo_words(unprompted)]
    n, m = len(p), len(u)
    if not n or not m or n * m > _AGREE_MAX_CELLS:
        return False

    # The prompted words as units: each echoed term found in them (longest
    # first, left to right) is one unit, every other word its own.
    keys = sorted({key for key in (tuple(w for w, _, _ in _echo_words(t)) for t in echoed)
                   if key}, key=len, reverse=True)
    units = []  # (letters, words, is_term)
    i = 0
    while i < n:
        key = next((k for k in keys if tuple(p[i:i + len(k)]) == k), None)
        if key:
            units.append(("".join(key), len(key), True))
            i += len(key)
        else:
            units.append((p[i], 1, False))
            i += 1
    if not any(unit[2] for unit in units):
        return False
    count = len(units)

    same: dict = {}

    def alike(k, a, j, b):
        """Units k..k+a against words j..j+b; a term only exactly."""
        if units[k][2]:
            return units[k][0] == "".join(u[j:j + b])
        pair = ("".join(unit[0] for unit in units[k:k + a]), "".join(u[j:j + b]))
        if pair not in same:
            x, y = pair
            same[pair] = x == y or (
                0.6 * max(len(x), len(y)) <= min(len(x), len(y)) and _sounds_like(y, x))
        return same[pair]

    def moves(k, j):
        if units[k][2]:
            # One term unit; the unprompted pass may split its words further.
            return [(1, b) for b in range(1, min(m - j, units[k][1] + 2) + 1)]
        return [(a, b) for a, b in _AGREE_MOVES if k + a <= count and j + b <= m
                and not any(unit[2] for unit in units[k:k + a])]

    # Is there ONE alignment that matches every term unit and at least 80%
    # of each side's words? Summing both sides into one score let a tie pick
    # an alignment short on one side over one that clears both (Sol echo
    # r7), so each cell keeps every (prompted, unprompted) count pair no
    # other pair beats on both sides, capped at the bars, and a term unit is
    # never skipped.
    need_p, need_u = math.ceil(0.8 * n), math.ceil(0.8 * m)

    def frontier(pairs):
        kept, most_u = [], -1
        for pair in sorted(set(pairs), reverse=True):
            if pair[1] > most_u:
                kept.append(pair)
                most_u = pair[1]
        return kept

    # reach[k][j]: the count pairs units[k:] and u[j:] can reach.
    reach = [[[] for _ in range(m + 1)] for _ in range(count + 1)]
    for j in range(m + 1):
        reach[count][j] = [(0, 0)]
    for k in range(count - 1, -1, -1):
        reach[k][m] = reach[k + 1][m] if not units[k][2] else []
        for j in range(m - 1, -1, -1):
            pairs = list(reach[k][j + 1])
            if not units[k][2]:
                pairs += reach[k + 1][j]
            for a, b in moves(k, j):
                rest = reach[k + a][j + b]
                if rest and alike(k, a, j, b):
                    words = sum(unit[1] for unit in units[k:k + a])
                    pairs += [(min(need_p, x + words), min(need_u, y + b)) for x, y in rest]
            reach[k][j] = frontier(pairs)
    return (need_p, need_u) in reach[0][0]


def _transcribe_unprompted(backend, audio_path: str) -> str:
    """Decode *audio_path* with no prompt, vocabulary or context — from the
    backend, its Core ML stand-in or a whisper-cli fallback, whichever runs."""
    with _decoding(unprompted=True):
        return backend.transcribe(audio_path, context="")


def _settle_vocabulary_prompt_echo(backend, audio_path: str, sent_vocabulary: list,
                                   text: str, request_token) -> tuple:
    """The recognizer text to keep when *text* may be Whisper writing back its
    vocabulary prompt ("and Aura, Wayfinder, r.") instead of speech.

    The audio is heard once more without a prompt; this is ASR only, so Aura's
    cleanup still runs exactly once, on whichever text is kept. When the
    unprompted pass heard the same utterance, the user said the terms and the
    primed spelling stays. Otherwise the unprompted pass is what was said —
    often nothing, or a known silence phrase, which counts as nothing. Raw
    Transcript gets this too: the echo is Aura's own input coming back.
    *sent_vocabulary* is what the decoder that ran actually put in its prompt.

    Returns (text, outcome): outcome is None when nothing was suspected, else
    "kept" (the decodes agreed), "replaced" (the unprompted pass won) or
    "failed" (the recheck failed; the prompted text stays).
    """
    echoed = vocabulary_prompt_echo_terms(text, sent_vocabulary)
    if not echoed:
        return text, None
    try:
        unprompted = _transcribe_unprompted(backend, audio_path)
    except RequestAbandoned:
        raise
    except TranscriptionError as exc:
        # A retirement while the recheck ran owns the outcome (Sol echo r1).
        WhisperServerBackend._check_not_abandoned(request_token)
        print(f"[Transcription] Prompt-echo recheck failed ({type(exc).__name__}); "
              f"kept the prompted text")
        return text, "failed"
    WhisperServerBackend._check_not_abandoned(request_token)
    # One ordered pass over what could be speech. Whisper's own annotations
    # are set aside first; this audio may be speech, so "(yes)" or
    # "[approved]" is a word (Sol echo r4). Nothing left (".",
    # "[BLANK_AUDIO]") is nothing to type, Raw Transcript included (Sol echo
    # r3), and never evidence for the terms, even when the vocabulary holds
    # "silence" or "music" (Sol echo r5).
    heard = _strip_non_speech_markers(unprompted)
    if not _echo_words(heard):
        return "", "replaced"
    # A silence catch-phrase is no evidence either, but it may open real
    # speech ("Thank you. We'll be right back."), so it is not dropped here:
    # the kept text meets the usual cleanup and Raw Transcript rules
    # (Sol echo r6). One word is an answer.
    if (not _is_whisper_phrase_hallucination(heard, noise_check=True)
            and vocabulary_echo_reproduced(echoed, text, heard)):
        return text, "kept"
    # Say what happened, never what was heard.
    print(f"[Transcription] Whisper echoed {len(echoed)} vocabulary terms from its "
          f"prompt; kept the unprompted pass")
    return unprompted, "replaced"


# Acronyms and abbreviations that should stay uppercase
_PRESERVE_CAPS = {
    'I', 'OK', 'API', 'HTML', 'CSS', 'JSON', 'XML', 'YAML', 'TOML',
    'HTTP', 'HTTPS', 'URL', 'SQL', 'CPU', 'GPU', 'RAM', 'ROM', 'USB',
    'PDF', 'FAQ', 'CEO', 'CTO', 'VP', 'HR', 'PR', 'AI', 'ML',
    'LLM', 'NLP', 'OCR', 'IDE', 'CLI', 'GUI', 'SSH', 'FTP', 'DNS',
    'TCP', 'UDP', 'IP', 'VPN', 'HDMI', 'AMD', 'NVIDIA',
    'CUDA', 'GGUF', 'GGML', 'US', 'UK', 'EU', 'UN', 'NASA', 'ASAP',
    'DIY', 'ETA', 'WiFi', 'BIOS', 'SSD', 'HDD', 'NVMe', 'PCIe',
    'RGB', 'LED', 'LCD', 'OLED', 'USB', 'JPEG', 'PNG', 'GIF', 'SVG',
    'AWS', 'GCP', 'REST', 'CRUD', 'DOM', 'CSS', 'NPM',
}


# Also everyday words: only capitals the engine wrote itself mean the acronym.
_EVERYDAY_WORDS = frozenset({"us", "rest", "led", "ram", "dom"})


def _fits_one_window(audio_path: str) -> bool:
    """Whether the recording fits the 30 s Whisper hears at once.

    Without timestamps, whisper.cpp moves a whole window ahead after each one and
    skips any speech the model left out (whisper-server v1.9.1, 2026-11-10: 14 of
    196 words lost at 60 s, 192 of 375 at 121 s; none with timestamps). So only
    audio that fits in one window goes without them.
    """
    try:
        with contextlib.closing(wave.open(audio_path, "rb")) as recording:
            return recording.getnframes() <= 30 * (recording.getframerate() or 16000)
    except Exception:
        return False


# whisper-cli starts each segment on its own line with "[00:00:00.000 --> 00:00:05.000]  ".
_CLI_TIMESTAMP = re.compile(r"(?:^|\n)\[[\d:.]+ --> [\d:.]+\]  ")


def whisper_cpp_language(language: Optional[str], model_path: str) -> str:
    """The language whisper.cpp listens in: the user's choice ("auto" detects it).

    An English-only model (".en.") hears nothing else, whatever is chosen.
    """
    if ".en." in os.path.basename(str(model_path or "")).lower():
        return "en"
    return str(language or "en").lower()


def dictating_english(config: dict) -> bool:
    """Whether the words are certainly English, so English-only clean-up is safe."""
    language = config.get("language", "en")
    if config.get("transcription_backend", "whisper_cpp") == "whisper_cpp":
        return whisper_cpp_language(language, config.get("model_path", "")) == "en"
    return str(language or "en").lower() == "en"


# Names with a capital inside: McDonald, O'Brien, MacBook, YouTube, d'Arc, iPhone.
# Noise has a stray one: "WeLL", "MaiNE'S", "cAn't", "THis".
_CAPS_NAME = re.compile(
    r"(?:[A-Z][a-z]+(?:[A-Z][a-z]{2,})+|i(?:Phone|Pad|Cloud|Mac|OS|Tunes)|eBay|macOS)s?")
_ELIDED_NAME = re.compile(r"\W*(?:O|[dl])['\u2019][A-Z][a-z]{2,}(?:['\u2019]s)?\W*")


def _is_caps_name(word: str, letters: str) -> bool:
    return bool(_CAPS_NAME.fullmatch(letters) or _ELIDED_NAME.fullmatch(word))


def normalize_whisper_caps(text: str, english: bool = True) -> str:
    """
    Fix random ALL CAPS and chaotic mixed-case words from Whisper.

    Whisper sometimes outputs words in ALL CAPS or with random uppercase
    letters scattered throughout (e.g., "WeLL", "cAn't", "MaiNE'S").
    This normalizes them while preserving intentional caps like acronyms.

    Outside English a lowercase or capitalised match is an ordinary word (French
    "un", Portuguese "eu", Italian "i"), so only a word already written as the
    acronym is one.
    """
    if not text:
        return text

    import re

    words = text.split()
    result = []

    for i, word in enumerate(words):
        # Strip punctuation for checking
        clean = re.sub(r'[^A-Za-z]', '', word)

        if not clean:
            result.append(word)
            continue

        # "the ER": in lowercase it is a filler sound, which cleanup removes.
        if english and clean == "ER":
            result.append(word)
            continue

        if english and clean.lower() in _EVERYDAY_WORDS and (clean.islower() or clean.istitle()):
            result.append(word)
            continue

        # Enforce known acronyms/words (e.g., lowercase "i" → "I")
        if clean in _PRESERVE_CAPS or (english and clean.upper() in _PRESERVE_CAPS):
            canonical = clean.upper() if clean.upper() in _PRESERVE_CAPS else clean
            # Replace the alpha portion with canonical form, keep punctuation
            new_word = ""
            ci = 0
            for ch in word:
                if ch.isalpha() and ci < len(canonical):
                    new_word += canonical[ci]
                    ci += 1
                else:
                    new_word += ch
            result.append(new_word)
            continue

        is_sentence_start = (i == 0) or (
            i > 0 and result[-1].rstrip().endswith(('.', '!', '?'))
        )

        # Check if the word is ALL CAPS
        if clean.isupper():
            if is_sentence_start:
                new_word = word[0] + word[1:].lower()
            else:
                new_word = word.lower()
            result.append(new_word)
            continue

        # Catch any remaining chaotic case (e.g., "mE", "WeLL", "cAn't", "MaiNE'S")
        # Normal patterns: "hello" (lower), "Hello" (title), "McDonald" (a name) —
        # anything else is Whisper noise
        if not clean.islower() and not clean.istitle() and not _is_caps_name(word, clean):
            if is_sentence_start:
                new_word = word[0].upper() + word[1:].lower()
            else:
                new_word = word.lower()
            result.append(new_word)
            continue

        result.append(word)

    return ' '.join(result)


def ensure_punctuation_postprocess(text: str) -> str:
    """
    Post-process transcription to ensure proper punctuation.
    
    Fixes common issues:
    - Capitalizes first letter of text and after sentence endings
    - Adds period at end if missing punctuation
    - Cleans up spacing around punctuation
    """
    if not text or not text.strip():
        return text
    
    import re
    
    text = text.strip()
    
    # Capitalize first letter (not in a name written without one: "iPhone")
    if text and text[0].islower() and not text[1:2].isupper():
        text = text[0].upper() + text[1:]
    
    # Capitalize after sentence-ending punctuation (. ! ?)
    def capitalize_after_punct(match):
        return match.group(1) + match.group(2).upper()
    
    text = re.sub(r'([.!?]\s+)([a-z])(?![A-Z])', capitalize_after_punct, text)
    
    # Ensure text ends with punctuation
    if text and text[-1] not in '.!?':
        # Check if it looks like a question
        question_words = ['who', 'what', 'where', 'when', 'why', 'how', 'is', 'are', 'do', 'does', 'did', 'can', 'could', 'would', 'should', 'will']
        first_word = text.split()[0].lower() if text.split() else ''
        if first_word in question_words or '?' in text:
            text += '?'
        else:
            text += '.'
    
    # Clean up spacing around punctuation
    text = re.sub(r'\s+([.,!?;:])', r'\1', text)  # Remove space before punctuation
    text = re.sub(r'([.,!?;:])([A-Za-z])', r'\1 \2', text)  # Add space after if missing
    
    # Clean up multiple spaces
    text = re.sub(r'\s+', ' ', text)
    
    return text.strip()


def transcribe_with_config(
    audio_path: str,
    config: dict,
    context: str = "",
    skip_post_processing: bool = False,
    request_token: Optional[int] = None,
    unprompted: bool = False,
    raw_out: Optional[list] = None,
    echo_out: Optional[list] = None,
) -> str:
    """
    Transcribe using settings from config dictionary.
    This is the main entry point for transcription.

    Args:
        audio_path: Path to the WAV file to transcribe
        config: Configuration dictionary with transcription settings
        context: Optional context from previous transcription (helps continuity)
        skip_post_processing: If True, skip LLM post-processing (useful for chunked mode
            where post-processing should happen on the final combined text)
        request_token: The dictation's WhisperServerBackend.request_token(),
            taken when it began; a retirement since raises RequestAbandoned
        unprompted: Send Whisper no prompt, vocabulary or context. For audio the
            speech check calls steady noise: primed with the dictation prompt,
            large-v3-turbo turned 9 of 36 fan/hum/hiss recordings into invented
            sentences; unprompted, 90 of 90 came back as "." or one word. The
            recognizer's own output is then held to the two-word rule (and
            checked for a known hallucination phrase) before anything else —
            including Raw Transcript's early return — can touch it.
        raw_out: When given, the backend's text is appended to it right after
            backend.transcribe — before any Aura cleanup. A caller that needs
            to know whether THIS chunk looped reads raw_out[0] rather than the
            returned text: with the default config, clean_whisper_artifacts
            already collapses a repetition loop before returning, so a check
            against the cleaned text never sees it (Sol loop r1). It is the
            FIRST decode's text, even when the prompt-echo guard then kept
            an unprompted one (see echo_out).
        echo_out: When given, the prompt-echo guard's outcome is appended if
            it heard the audio again without a prompt: "kept", "replaced" or
            "failed". The audio is then settled; a caller must not hear it
            once more with a prompt, which could bring the echo back
            (Sol echo r3).

    Returns:
        Transcribed text string
    """
    # Build enhanced prompt if punctuation is enabled
    raw_transcription = bool(config.get("raw_transcription", False))
    ensure_punct = not raw_transcription and config.get("ensure_punctuation", True)
    
    # Start with copy to avoid modifying original
    config = config.copy()
    original_prompt = config.get("prompt", "")
    
    if ensure_punct:
        # Add punctuation hint to the prompt
        punct_hint = "Use proper punctuation including periods, commas, and capitalization."
        if punct_hint not in original_prompt:
            original_prompt = f"{original_prompt} {punct_hint}".strip()
    
    config["prompt"] = original_prompt
    
    # A caller without a dictation (the Welcome test, a benchmark) is one
    # from here: a retirement during ASR still skips its cleanup (Sol mac r7).
    if request_token is None:
        request_token = WhisperServerBackend.request_token()
    with dictation_requests(request_token):
        WhisperServerBackend._check_not_abandoned(request_token)
        backend = get_backend(config)
        WhisperServerBackend._check_not_abandoned(request_token)
        echo_outcome = None
        if unprompted:
            context = ""
            text = first_text = _transcribe_unprompted(backend, audio_path)
        else:
            with _decoding():
                text = first_text = backend.transcribe(audio_path, context=context)
                sent_vocabulary = _sent_vocabulary()
            text, echo_outcome = _settle_vocabulary_prompt_echo(
                backend, audio_path, sent_vocabulary, text, request_token)

    if raw_out is not None:
        raw_out.append(first_text)
    if echo_out is not None and echo_outcome is not None:
        echo_out.append(echo_outcome)

    if unprompted:
        # Evaluate the RECOGNIZER's own words here, before vocabulary
        # replacement or LLM cleanup get a chance to rewrite them: those ran
        # AFTER the two-word rule below and could turn a one-word noise
        # artifact into something that reads like two words ("Okay." ->
        # "Sounds good.", wrongly kept) or collapse real two-word speech into
        # one corrected term ("open ai" -> "OpenAI", wrongly dropped). A known
        # Whisper hallucination phrase is rejected here too — unlike the
        # two-word rule, a phrase like "Thank you for watching." has enough
        # words to pass it, so Raw Transcript must not let it through either.
        # Both checks run on a SAFETY COPY only (Sol pr67 r2): stripped of
        # Whisper's own non-speech annotations and whitespace-canonicalised,
        # so "[Music] Okay." can't pass as two words and repeated whitespace
        # inside a known hallucination phrase can't dodge the match. The text
        # returned below, including to Raw Transcript, is still the raw text.
        from wayfinder.core.recorder import noise_transcript_has_speech
        safety_text = _noise_check_safety_copy(text)
        if (_is_whisper_phrase_hallucination(safety_text, noise_check=True)
                or not noise_transcript_has_speech(safety_text)):
            # Say the recording was rejected, never what was heard.
            return ""

    # Raw Transcript is an explicit opt-in to the recognizer's output. Keep
    # entitlement checks in get_backend(), but bypass every Aura text rewrite
    # below, including the repetition heuristic and optional LLM cleanup.
    if raw_transcription:
        return text

    # Compatibility guard for a prompt marker used by older server-mode code.
    # Run before punctuation/caps cleanup so the marker remains exact.
    text = drop_whisper_prompt_leak(
        text, getattr(backend, "custom_vocabulary", [])
    )
    
    # ALWAYS clean up Whisper artifacts (dots, [BLANK_AUDIO], <>, caps, etc.)
    # This runs regardless of post-processing settings
    if text:
        text = clean_whisper_artifacts(
            text,
            collapse_repetitions=bool(config.get("collapse_whisper_repetitions", True)),
        )
        text = normalize_whisper_caps(text, english=dictating_english(config))
        # Ultra "heard -> write" corrections and near-miss snapping run LAST,
        # after caps normalisation, so the user's exact spelling (GitHub, iOS,
        # McKenna) is what lands.
        text = apply_vocabulary_replacements(
            text, licensed_vocabulary_replacements(config), licensed_vocabulary_terms(config),
            licensed_style_vocabulary(config))

    # Apply basic post-processing if punctuation is enabled
    if ensure_punct and text:
        text = ensure_punctuation_postprocess(text)
    
    # Apply post-processing (and not skipped for chunked mode)
    # Note: For "minimal" style, regex cleanup runs even if LLM post-processing is disabled
    tone = config.get("output_tone", "professional")
    post_processing_enabled = config.get("post_processing_enabled", True)
    
    if (post_processing_enabled or tone == "minimal") and text and not skip_post_processing:
        # No cleanup model for words nobody will type.
        WhisperServerBackend._check_not_abandoned(request_token)
        try:
            from .postprocessor import process_with_config
            import os
            backend = config.get("post_processing_backend", "llama_cpp")
            
            # Debug: Check backend and log what's being used
            if tone == "minimal":
                print(f"[Post-processing] Using Minimal (regex-only, no LLM)")
            elif backend == "openai":
                key = os.environ.get("OPENAI_API_KEY", "")
                if not key:
                    print("[Post-processing] ⚠ OPENAI_API_KEY not set in environment")
                else:
                    print(f"[Post-processing] Using OpenAI ({config.get('openai_model', 'gpt-4o-mini')})")
            elif backend == "anthropic":
                key = os.environ.get("ANTHROPIC_API_KEY", "")
                if not key:
                    print("[Post-processing] ⚠ ANTHROPIC_API_KEY not set in environment")
                else:
                    print(f"[Post-processing] Using Anthropic ({config.get('anthropic_model', 'claude-3-haiku-20240307')})")
            else:  # llama_cpp
                model_path = config.get("llama_cpp_model_path", "")
                if not model_path:
                    print("[Post-processing] ⚠ No llama.cpp model selected")
                else:
                    print(f"[Post-processing] Using local model: {os.path.basename(model_path)}")
            
            original_text = text
            with dictation_requests(request_token):
                text = process_with_config(text, config)
            
            if text != original_text:
                print(f"[Post-processing] ✓ Text cleaned ({len(original_text)} → {len(text)} chars)")
            else:
                print("[Post-processing] Text unchanged (or processing skipped)")
                
        except RequestAbandoned:
            raise
        except ImportError as e:
            print(f"[Post-processing] ✗ Module not available: {e}")
        except Exception as e:
            print(f"[Post-processing] ✗ Error: {e}")
            # Continue with original text
    
    return text


# Legacy function for backwards compatibility
def transcribe(
    audio_path: str,
    whisper_binary: str = "~/whisper.cpp/build/bin/whisper-cli",
    model_path: str = "~/whisper.cpp/models/ggml-base.en.bin",
    prompt: str = "Hello, this is a dictation with proper punctuation and grammar.",
    threads: int = 6,
    timeout: int = 120,
    beam_size: int = 5,
    best_of: int = 3,
    language: str = "en",
    entropy_threshold: float = 2.4,
    no_speech_threshold: float = 0.6,
    temperature: float = 0.0,
) -> str:
    """
    Legacy transcription function using whisper.cpp.
    Kept for backwards compatibility.
    """
    backend = WhisperCppBackend(
        whisper_binary=whisper_binary,
        model_path=model_path,
        prompt=prompt,
        threads=threads,
        timeout=timeout,
        use_gpu=False,
        gpu_layers=0,
        beam_size=beam_size,
        best_of=best_of,
        language=language,
        entropy_threshold=entropy_threshold,
        no_speech_threshold=no_speech_threshold,
        temperature=temperature,
    )
    return backend.transcribe(audio_path)
