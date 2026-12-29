"""
Text injection module for Wayfinder Aura.

Platform dispatch:
- Linux/X11: xdotool (preferred — no daemon, no uinput, present in stock SteamOS image)
- Linux/Wayland desktop: the RemoteDesktop portal once the user has allowed it
  (core/portal_keyboard.py — the compositor types, so every app receives it, Wayland-native
  or XWayland); until then or when declined, ydotool when its daemon is live, else wtype
  (refused outright by GNOME/Mutter and revocable by KWin), and xdotool in the Flatpak.
- Linux/X11 fallback: ydotool if xdotool unavailable
- macOS: native pasteboard snapshot + Cmd-V
"""

import contextlib
import ctypes
import os
import re
import string
import subprocess
import shutil
import sys
import threading
import time
from pathlib import Path

IS_MACOS = sys.platform == 'darwin'


class InjectionError(Exception):
    """Raised when text injection fails."""

    pass


class InjectionCancelled(InjectionError):
    """The app retired the dictation while its injection waited (a held
    modifier, the pasteboard): nothing is pasted, typed or sent (Sol mac r11)."""


# The cancellation of the injection running on this thread (see cancellable):
# every check below falls back to it, so the paths that pass none on (Linux's
# tools, a game chat's pastes and keys) are covered too.
_injection = threading.local()


@contextlib.contextmanager
def cancellable(cancelled):
    """Run this thread's injections under *cancelled*, asked after each wait
    right before anything is pasted, typed or sent (Sol mac r11). An
    enclosing one stays when *cancelled* is None."""
    previous = getattr(_injection, "cancelled", None)
    _injection.cancelled = cancelled if cancelled is not None else previous
    try:
        yield
    finally:
        _injection.cancelled = previous


def current_cancellation():
    """This thread's injection cancellation, for work it hands to another
    thread (the Tk clipboard write: Sol mac r13), or None."""
    return getattr(_injection, "cancelled", None)


def _never_cancelled() -> bool:
    return False


def _refuse_if_cancelled(cancelled=None) -> None:
    if cancelled is None:
        cancelled = getattr(_injection, "cancelled", None)
    if cancelled is not None and cancelled():
        raise InjectionCancelled("the dictation was retired: nothing injected")


# The portal keyboard asks too, under its type lock: a typing (or a game chat's
# keys) that waited there for another one sends nothing for a retired dictation.
from . import clipboard_keep as _clipboard_keep  # noqa: E402  (stdlib only)
from . import portal_keyboard as _portal_keyboard  # noqa: E402  (stdlib only)
_portal_keyboard.check_before_keys(_refuse_if_cancelled)
# And the Mac's Quartz key posts, before each press (Sol mac r13).
from . import macos_paste as _macos_paste  # noqa: E402  (Quartz only when posting)
_macos_paste.check_before_keys(_refuse_if_cancelled)


def _run_key_tool(argv, **kwargs):
    """subprocess.run for a command that sends keys or moves the focus
    (xdotool, wtype, ydotool): none for a retired dictation, whatever waited
    before it, a fallback's own readiness checks included (Sol mac r12)."""
    _refuse_if_cancelled()
    return subprocess.run(argv, **kwargs)


# A typing tool is one process that nothing can ask between its keys, so a
# long transcript goes out in pieces each scheduled to take at most
# TYPING_CHUNK_S, every one its own run of the tool, asked by _run_key_tool
# first. A reset mid-typing then stops within one piece, and every key a
# piece pressed it released (Sol mac r13). Most dictations fit in one piece.
TYPING_CHUNK_S = 0.5


def typing_chunks(text: str, seconds) -> list:
    """*text* in pieces whose ``seconds(piece)``, the time the tool is
    scheduled to take over it, sleeps included, stays within TYPING_CHUNK_S
    (one character at least), cut after a space when there is one in the
    second half of the piece (Sol mac r14)."""
    chunks = []
    while text:
        low, high = 1, len(text)      # the longest prefix within the budget
        while low < high:
            mid = (low + high + 1) // 2
            if seconds(text[:mid]) <= TYPING_CHUNK_S:
                low = mid
            else:
                high = mid - 1
        cut = low
        if cut < len(text):
            cut = text.rfind(" ", cut // 2, cut) + 1 or cut
            if text[cut - 1] == "\r" and text[cut] == "\n":
                cut += -1 if cut > 1 else 1   # one Enter, not two
        chunks.append(text[:cut])
        text = text[cut:]
    return chunks


def _pieces_for_one_window(text: str, seconds):
    """``enumerate(typing_chunks(...))`` that stops once another window is in
    front: the rest of a long text used to go into whatever the user switched
    to. A window nobody can name (most native Wayland apps: no id, or 0) never
    stops the typing."""
    pieces = typing_chunks(text, seconds)
    first = _known_window() if len(pieces) > 1 else None
    for index, piece in enumerate(pieces):
        if index and first:
            now = _known_window()
            if now and now != first:
                err = InjectionError("Typing stopped because you switched windows. "
                                     "The full text is on the Dictate tab.")
                err.uncertain_delivery = True   # part of it landed: no fallback
                raise err
        yield index, piece


def _known_window() -> "str | None":
    window = get_active_window()
    return None if window == "0" else window


# xdotool's own default when a key/keyup/keydown/type command gets no explicit
# --delay (cmd_key.c / cmd_type.c): 12ms per key event. The estimator below
# must charge this even for commands build_xdotool_type_command never passes
# --delay to itself (the warm-up `key` tap, the Shift-release `keyup` sweeps):
# those were previously free, undercounting the real xdotool run (code
# review finding 4).
_XDOTOOL_DEFAULT_DELAY_MS = 12
_XDOTOOL_KEY_COMMANDS = ("key", "keyup", "keydown")
_XDOTOOL_COMMAND_WORDS = frozenset(("sleep", "type") + _XDOTOOL_KEY_COMMANDS)


def xdotool_scheduled_seconds(argv) -> float:
    """What an xdotool command from build_xdotool_type_command is scheduled to
    take: every ``sleep``; every ``type`` character at THAT command's own
    ``--delay`` (xdotool's 12ms default when none is given) plus a
    millisecond for the key itself; and every key pressed by a
    ``key``/``keyup``/``keydown`` command at THAT command's own ``--delay``
    (again 12ms by default) plus a millisecond each — a chorded key-sequence
    argument such as ``"shift+a"`` counts every key in it. Each command's
    ``--delay`` applies only to that one command; nothing carries across
    commands (code review finding 4: key/keyup/keydown were not counted at
    all, so the warm-up tap and the Shift-release sweeps were free)."""
    total = 0.0
    i, n = 1, len(argv)   # argv[0] is "xdotool"
    while i < n:
        word = argv[i]
        if word == "sleep":
            total += float(argv[i + 1])
            i += 2
        elif word in _XDOTOOL_KEY_COMMANDS:
            i += 1
            delay = _XDOTOOL_DEFAULT_DELAY_MS
            keys = []
            while i < n and argv[i] not in _XDOTOOL_COMMAND_WORDS:
                if argv[i] == "--delay":
                    delay = int(argv[i + 1])
                    i += 2
                elif argv[i].startswith("--"):
                    i += 1
                else:
                    keys.append(argv[i])
                    i += 1
            total += sum(len(k.split("+")) for k in keys) * (delay + 1) / 1000
        elif word == "type":
            i += 1
            delay = _XDOTOOL_DEFAULT_DELAY_MS
            text = None
            while i < n and text is None:
                tok = argv[i]
                if tok == "--delay":
                    delay = int(argv[i + 1])
                    i += 2
                elif tok == "--args":
                    i += 2   # its value (e.g. "1"), never the typed text
                elif tok == "--":
                    text = argv[i + 1]
                    i += 2
                elif tok.startswith("--"):
                    i += 1
                elif tok in _XDOTOOL_COMMAND_WORDS:
                    break
                else:
                    text = tok
                    i += 1
            if text is not None:
                total += len(text) * (delay + 1) / 1000
        else:
            i += 1
    return total


@contextlib.contextmanager
def _piece_of_a_typing(index: int):
    """Every piece is uncertain once its tool run may already have typed
    something — piece zero included: no fallback may then type or paste the
    whole transcript again, since that would double whatever landed (code
    review finding 3; before this fix piece zero was always treated as safe,
    however it failed, which let a timeout or an unknown error after a
    partial type double the text).

    The only failures left certain (no ``uncertain_delivery``, so a caller's
    fallback chain may still run) are piece zero's, and then only when the
    failure is proven to have happened BEFORE any key could have reached the
    target. A call site proves that itself by setting
    ``err.proven_pre_delivery = True`` before raising — the tool could not
    be started (FileNotFoundError / other OSError from the spawn), or a
    non-zero exit whose message is a recognised pre-typing refusal (no
    virtual-keyboard protocol, no display/compositor connection, no
    ydotoold socket; see ``_is_pre_typing_refusal``). A timeout and an
    unrecognised non-zero exit are always uncertain, piece zero included,
    and any piece after the first is unconditionally uncertain regardless
    of how it failed (something already landed)."""
    try:
        yield
    except InjectionError as err:
        if index or not getattr(err, "proven_pre_delivery", False):
            err.uncertain_delivery = True
        raise
    except Exception as exc:
        # The type only: a command's own message carries the dictated text
        # (a TimeoutExpired's str embeds the argv, which holds the piece).
        err = InjectionError(f"typing stopped part way: {type(exc).__name__}")
        if index or not isinstance(exc, OSError):
            err.uncertain_delivery = True
        else:
            err.proven_pre_delivery = True
        raise err from exc


# Set once a wtype attempt reveals the compositor refuses the virtual-keyboard
# protocol (GNOME/Mutter always does; some KWin setups deny it). Selection
# happens before any attempt, so this session cache lets later injections skip
# straight to ydotool instead of re-failing every dictation.
_WTYPE_UNSUPPORTED = False

# A Bazzite/SteamOS user service can start before logind applies the session's
# uaccess ACL to /dev/uinput. ydotoold then exhausts systemd's restart limit and
# remains dead even though the device becomes writable moments later. Retry at
# most once from the app after the graphical session is fully established.
_YDOTOOL_USER_SERVICE_RESTART_ATTEMPTED = False


def _note_wtype_failure(detail: str) -> None:
    global _WTYPE_UNSUPPORTED
    if "virtual keyboard protocol" in detail.lower():
        _WTYPE_UNSUPPORTED = True


def _is_pre_typing_refusal(detail: str) -> bool:
    """True when a non-zero exit's own message is a refusal already known to
    happen before any key could reach the target: wtype's missing
    virtual-keyboard protocol (GNOME/Mutter always refuses it; some KWin
    setups deny it), no display/compositor connection at all (xdotool or
    wtype with no live session), or ydotool's socket connection to a dead
    ydotoold. Piece zero of a typing run may still fall back to another tool
    for these (code review finding 3); anything else — a timeout, or an
    unrecognised non-zero exit — might mean the tool already started typing,
    so it stays uncertain instead."""
    low = (detail or "").lower()
    return (
        "virtual keyboard protocol" in low
        or "wayland connection failed" in low
        or "failed to connect socket" in low
        or "failed to connect to display" in low
        or "failed to connect to compositor" in low
        or "can't open display" in low
        or "cannot open display" in low
        or "no protocol specified" in low
        or "connection refused" in low
    )


def _path_is_under(path: str, root: str) -> bool:
    """Real-path containment check (no string-prefix collisions, symlink-safe)."""
    try:
        return os.path.commonpath(
            [os.path.realpath(path), os.path.realpath(root)]
        ) == os.path.realpath(root)
    except (ValueError, OSError):
        return False


def _get_ydotool_binary() -> "str | None":
    """HOST ydotool client only — never a bundled one. None when absent.

    The client must protocol-match the host's ydotoold. Field bug: a bundled
    (Ubuntu-built) client against a Fedora daemon printed "ydotoold backend
    unavailable", silently switched to a throwaway direct-uinput device, and
    exited 0 while nothing reached the compositor. Worse, the CI (jammy) build
    would bundle ydotool 0.1.8, whose CLI predates the code's `key code:state`
    / `--key-hold` syntax entirely (code review). Policy: use the host's
    client, which matches the host's daemon, or report ydotool unavailable so
    selection uses wtype / the Setup wizard self-provisions.
    """
    appdir = os.environ.get("APPDIR", "")
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d:
            continue  # never interpret empty PATH entries as CWD
        d_abs = os.path.realpath(d)
        if appdir and _path_is_under(d_abs, appdir):
            continue  # AppRun prepends the bundle dir — we want the HOST client
        cand = os.path.join(d_abs, "ydotool")
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _ydotool_socket_candidates() -> list:
    """Common ydotoold socket locations, system service first."""
    return [
        "/run/ydotool/ydotool.sock",  # System service (Bazzite/Fedora)
        f"/run/user/{os.getuid()}/.ydotool_socket",  # User service
        "/tmp/.ydotool_socket",  # Fallback
    ]


def _get_ydotool_env() -> dict:
    """Get environment with correct ydotool socket path.

    Selection prefers a socket something actually LISTENS on: a stale
    system-socket FILE must not mask a live user socket (e.g. right after
    Setup self-provisions the user service — code review). Falls back to the
    first existing path when nothing is connectable, so error messages still
    name a concrete socket.

    Built on host_env(): the ydotool client is host-only by contract, and a
    host binary must not inherit the bundle's LD_LIBRARY_PATH.
    """
    from wayfinder.utils.hostexec import host_env
    env = host_env()

    # A user-set YDOTOOL_SOCKET is authoritative (custom daemon setups) —
    # only probe the common locations when it's unset or stale.
    preset = env.get("YDOTOOL_SOCKET")
    if preset and Path(preset).exists():
        return env

    existing = [p for p in _ydotool_socket_candidates() if Path(p).exists()]
    for socket_path in existing:
        if _probe_unix_socket(socket_path):
            env["YDOTOOL_SOCKET"] = socket_path
            return env
    if existing:
        env["YDOTOOL_SOCKET"] = existing[0]

    return env


# Typing speed presets: (key_delay_ms, key_hold_ms)
# Keep a 2ms floor for synthetic typing.  The earlier 1ms optimisation was
# fast enough to expose two compositor/input-client races in the field: Shift
# events could bleed into adjacent punctuation, and XWayland occasionally
# discarded the first character's very short press.  Two milliseconds remains
# effectively instant while preserving the first character reliably.
TYPING_SPEEDS = {
    "instant": (2, 2),       # Safe minimum for ydotool and XWayland/xdotool
    "fast": (2, 2),          # Same as instant (safe minimum)
    "normal": (12, 12),      # Comfortable speed
    "slow": (50, 20),        # Slower, more natural
    "very_slow": (100, 50),  # Very slow, like watching someone type
}

# --- xdotool under XWayland -------------------------------------------------
# On a Wayland desktop xdotool's XTest keys are bridged to the compositor
# through XWayland's EI client, and the compositor re-derives every key's case
# from its own modifier state. Field bug (2026-09-17, Bazzite/KWin, Konsole):
# a cleanly-cased transcript arrived as "CaN YOU TELL ME ABOUT HOW HUMANS
# WORK" — Shift state bled across the characters that followed a shifted key.
# Two defences, both cheap:
#   1. Shifted characters are typed in their own `type` command with a settle
#      gap before and after, so the Shift press/release never sits in the same
#      event batch as the neighbouring unshifted keys. Lowercase runs keep the
#      fast per-key delay.
#   2. Typographic punctuation is folded to ASCII first. Each character
#      outside the keymap (’ “ ” — …) makes xdotool remap a scratch keycode,
#      which under XWayland re-announces the keyboard to the compositor
#      mid-transcript — another place for modifier state to get lost.
# Characters xdotool types with Shift on the US layout. Other layouts differ;
# a missed character only loses the extra gap, never correctness.
_SHIFTED_ASCII = frozenset(string.ascii_uppercase + '~!@#$%^&*()_+{}|:"<>?')
SHIFT_ISOLATION_GAP_S = 0.012
# Per-key floor under XWayland: 2 ms was measured "safe" on Xorg/ydotool,
# but the EI bridge showed the bleed in the field. Native Xorg keeps the
# configured speed.
XWAYLAND_MIN_KEY_DELAY_MS = 4

# --- XWayland first-key drop ------------------------------------------------
# Separate field bug (2026-09-18): the FIRST synthetic key of an injection is
# swallowed by XWayland's EI bridge before the focused window is ready, so a
# sentence the pipeline produced as "Yeah, ..." lands as "eah, ...". It is not
# the caps bleed and the 2 ms floor never masked it. Fix: emit one warm-up key
# that produces NO character (a lone Shift tap) with a settle gap before the
# real text, so the swallowed press is the throwaway, not the user's first
# letter. Shift_L is inert on its own and prime_wayland_injection() already
# uses a Shift no-op for the same "wake the input path" purpose. If the bridge
# does NOT drop it, the tap is harmless and --clearmodifiers on the first real
# run clears any lingering state.
XWAYLAND_WARMUP_KEY = "Shift_L"
XWAYLAND_WARMUP_GAP_S = 0.020

# --- Dropped Shift release --------------------------------------------------
# The EI bridge can also drop a *release*: the compositor then keeps Shift held
# and everything after it is typed shifted (". " becomes "> ", "just" becomes
# "JUST"), though X itself saw the release. A second release after each shifted
# run (and after the warm-up tap) repairs it; releasing a key that is already
# up is a no-op, so it costs nothing when nothing was dropped.
SHIFT_RELEASE_SWEEP = ("keyup", "Shift_L", "Shift_R")

_TYPOGRAPHY_FOLD = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",
    "―": "-", "−": "-",
    "…": "...",
    " ": " ", " ": " ", " ": " ", "​": "",
})


def fold_typography_for_typing(text: str) -> str:
    """ASCII-fold the typographic punctuation Whisper/LLM cleanup emits.

    Curly quotes, dashes, ellipsis and thin/no-break spaces become their
    plain equivalents. Everything else (accented letters, emoji, other
    scripts) is left alone and still typed via xdotool's keymap remap.
    """
    if not text:
        return text
    return text.translate(_TYPOGRAPHY_FOLD)


def _char_class(ch: str) -> str:
    if ch in _SHIFTED_ASCII:
        return "shift"
    if ord(ch) > 0x7E or ord(ch) < 0x20:
        return "remap"   # outside the plain keymap: xdotool binds a scratch keycode
    return "plain"


def split_shift_segments(text: str) -> list:
    """Split *text* into runs that share a typing class (plain / shift / remap).

    Consecutive shifted characters ("JSON", "PR") stay in one run: the risky
    transitions are between classes, and that is where the caller inserts a
    settle gap.
    """
    segments = []
    current = []
    current_class = None
    for ch in text:
        cls = _char_class(ch)
        if cls != current_class and current:
            segments.append("".join(current))
            current = []
        current_class = cls
        current.append(ch)
    if current:
        segments.append("".join(current))
    return segments


def build_xdotool_type_command(
    text: str, key_delay_ms: int, gap_s: float = SHIFT_ISOLATION_GAP_S,
    warmup: bool = False,
) -> list:
    """xdotool argv that types *text* with shifted/remapped runs isolated.

    One xdotool process, chained commands: ``type --args 1 -- <run>`` per
    run with ``sleep <gap>`` between runs. ``--clearmodifiers`` is kept on
    every run so each behaves exactly like the former single-command call.

    When *warmup* is set, a no-op ``key Shift_L`` and a settle gap are
    prepended so XWayland's EI bridge drops the throwaway press instead of
    the first real character (see XWAYLAND_WARMUP_KEY).
    """
    argv = ["xdotool"]
    if warmup:
        argv += [
            "key", "--clearmodifiers", XWAYLAND_WARMUP_KEY,
            "sleep", f"{XWAYLAND_WARMUP_GAP_S:.3f}",
            *SHIFT_RELEASE_SWEEP,
        ]
    for i, seg in enumerate(split_shift_segments(text)):
        if i:
            argv += ["sleep", f"{gap_s:.3f}"]
        argv += [
            "type", "--clearmodifiers", "--delay", str(key_delay_ms),
            "--args", "1", "--", seg,
        ]
        if _char_class(seg[0]) == "shift":
            # Release Shift again after every shifted run: when the bridge
            # dropped the real release, the rest of the dictation came out
            # shifted in the field ("... JUST WORRY ABOUT ... BUGS>").
            argv += ["sleep", f"{gap_s:.3f}", *SHIFT_RELEASE_SWEEP]
    return argv


# How long spare keys keep their letters after the last one was typed. A busy
# app looks them up late: 1.4 s MEASURED 2026-12-27, and every "é" after that
# was lost with the keys cleared at 0.3 s.
SPARE_KEYS_STAY_S = 5.0

_spare_keys_lock = threading.Lock()
_spare_keys_used: dict = {}   # key: the letter Aura put on it
_spare_keys_timer = None


@contextlib.contextmanager
def letters_on_spare_keys(text: str):
    """Give each letter the X11 keyboard layout lacks ("ü" on a US one) a spare
    key of its own while *text* is typed.

    xdotool alone moves one spare key from letter to letter and clears it at
    once, so an app that looks the key up a moment later sees nothing or the
    next letter; Ubuntu and Debian's xdotool also types "Ä" as "ä" that way.
    MEASURED 2026-12-27 on X11: German, French and Spanish sentences lost
    letters in 28 of 36 runs; with this none of 60 on a busy machine.
    Native X11 only: under XWayland the compositor owns the layout.
    """
    global _spare_keys_timer
    letters = dict.fromkeys(ch for ch in text if ord(ch) > 0x7E)
    if not letters or _running_under_xwayland():
        yield
        return
    with _spare_keys_lock:
        _spare_keys_timer = None   # the last dictation's letters stay for now
        try:
            _lend_spare_keys(letters)
        except Exception as exc:
            print(f"[INJECT] spare keys unavailable: {type(exc).__name__}", flush=True)
    try:
        yield
    finally:
        with _spare_keys_lock:
            timer = threading.Timer(SPARE_KEYS_STAY_S, lambda: _clear_spare_keys(timer))
            timer.daemon = True
            _spare_keys_timer = timer
        timer.start()


def _lend_spare_keys(letters) -> None:
    from Xlib import display

    from .portal_keyboard import keysym_for_char
    server = display.Display()
    try:
        low, high = server.display.info.min_keycode, server.display.info.max_keycode
        keys = server.get_keyboard_mapping(low, high - low + 1)
        on_layout = {symbol for key in keys for symbol in key}
        needed = [keysym_for_char(ch) for ch in letters]
        missing = [symbol for symbol in needed if symbol not in on_layout]
        spare = [low + i for i, key in enumerate(keys) if not any(key)]
        # Then the keys the last dictation used for letters this one has not.
        old = [key for key, symbol in sorted(_spare_keys_used.items())
               if symbol not in needed and keys[key - low][0] == symbol]
        # The lowest spare key stays free: xdotool borrows it for letters
        # beyond these. With none free it wipes one of the Alt or Super keys.
        for symbol, key in zip(missing, spare[1:] + old):
            server.change_keyboard_mapping(key, [[symbol, symbol]])
            _spare_keys_used[key] = symbol
        server.sync()
    finally:
        server.close()


def _clear_spare_keys(timer) -> None:
    with _spare_keys_lock:
        if timer is not _spare_keys_timer:
            return   # a newer dictation is using them
        with contextlib.suppress(Exception):
            from Xlib import display
            server = display.Display()
            while _spare_keys_used:
                key, symbol = _spare_keys_used.popitem()
                # Not a key the user's new layout has meanwhile.
                if server.get_keyboard_mapping(key, 1)[0][0] == symbol:
                    server.change_keyboard_mapping(key, [[0, 0]])
            server.sync()
            server.close()


def _check_ydotool_result(result, action: str) -> None:
    """Raise unless the ydotool run BOTH exited 0 and actually used the daemon.

    The client exits 0 even when it prints 'ydotoold backend unavailable' and
    falls back to a throwaway direct-uinput device. That direct path is
    unreliable (the transient device often vanishes before the compositor
    registers it — observed as "typed nothing" in the field) but it is NOT
    provably a no-op: delivery is UNCERTAIN. Raise with `uncertain=True` so
    callers surface the problem WITHOUT auto-retrying another injector —
    a retry after partial delivery would duplicate text (code review).
    """
    stderr = _to_text(result.stderr).strip()
    stdout = _to_text(result.stdout).strip()
    if result.returncode != 0:
        detail = stderr or stdout or "(no output)"
        err = InjectionError(f"ydotool {action} failed (exit {result.returncode}): {detail}")
        if _is_pre_typing_refusal(detail):
            err.proven_pre_delivery = True
        raise err
    if "backend unavailable" in stderr.lower():
        err = InjectionError(
            f"ydotool {action}: ydotoold unreachable (client/daemon mismatch or dead "
            f"socket); the direct-uinput fallback makes delivery uncertain: {stderr}"
        )
        err.uncertain_delivery = True
        raise err


def _to_text(v) -> str:
    """stderr/stdout may be str or bytes depending on the caller's text= flag."""
    if v is None:
        return ""
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="replace")
    return str(v)


def check_ydotool_ready() -> tuple[bool, str]:
    """Check if ydotool is installed and the daemon is running.

    Returns:
        (ready, message) tuple
    """
    ydotool_bin = _get_ydotool_binary()
    if not ydotool_bin:
        from wayfinder.core.setup import _get_install_hint
        return False, f"ydotool not found on this system. Install with: {_get_install_hint('ydotool')}"

    env = _get_ydotool_env()
    socket_path = env.get("YDOTOOL_SOCKET")
    if not socket_path:
        restarted, restart_message = _restart_ydotool_user_service_once()
        if restarted:
            env = _get_ydotool_env()
            socket_path = env.get("YDOTOOL_SOCKET")
            if socket_path and _probe_unix_socket(socket_path):
                return True, f"ydotool ready after user-service recovery (socket: {socket_path})"
        # No socket found - daemon may not be running
        if shutil.which("systemctl"):
            hint = "Start the daemon: sudo systemctl enable --now ydotoold"
        else:
            hint = "Start the ydotoold daemon with your init system"
        if restart_message:
            hint = f"{hint} ({restart_message})"
        return False, f"ydotool daemon socket not found. {hint}"

    # A socket FILE can outlive a dead daemon (stale after a stop/crash), and a
    # process check can't tell WHICH socket a live ydotoold owns. Probe the
    # exact selected socket by CONNECTING (no input events, microseconds):
    # only a daemon actually listening there counts as ready (code review).
    if not _probe_unix_socket(socket_path):
        restarted, restart_message = _restart_ydotool_user_service_once()
        if restarted:
            env = _get_ydotool_env()
            recovered_path = env.get("YDOTOOL_SOCKET")
            if recovered_path and _probe_unix_socket(recovered_path):
                return True, (
                    "ydotool ready after user-service recovery "
                    f"(socket: {recovered_path})"
                )
        return False, (
            f"ydotool socket exists ({socket_path}) but nothing is listening "
            "on it (stale socket or dead daemon). Restart the daemon."
            + (f" ({restart_message})" if restart_message else "")
        )

    return True, f"ydotool ready (socket: {socket_path})"


def _restart_ydotool_user_service_once() -> tuple[bool, str]:
    """Recover a user ydotoold unit from the Bazzite /dev/uinput ACL race.

    This is deliberately narrow and safe: Wayland only, an already-writable
    uinput device, a host ydotoold binary, and an existing loaded user unit.
    It never invokes sudo, installs files, or touches a system service.
    """
    global _YDOTOOL_USER_SERVICE_RESTART_ATTEMPTED
    if _YDOTOOL_USER_SERVICE_RESTART_ATTEMPTED:
        return False, "user-service recovery was already attempted"
    _YDOTOOL_USER_SERVICE_RESTART_ATTEMPTED = True

    try:
        from wayfinder.utils.platform import is_wayland

        if not is_wayland():
            return False, "not a Wayland session"
    except Exception:
        return False, "could not identify the session type"

    if not shutil.which("systemctl") or not shutil.which("ydotoold"):
        return False, "systemctl or ydotoold is unavailable"
    if not os.path.exists("/dev/uinput") or not os.access("/dev/uinput", os.W_OK):
        return False, "/dev/uinput is not writable by this session"

    from wayfinder.utils.hostexec import host_env

    env = host_env()
    for unit in ("wayfinder-ydotoold.service", "ydotoold.service"):
        try:
            loaded = subprocess.run(
                ["systemctl", "--user", "show", "--property=LoadState", "--value", unit],
                capture_output=True,
                text=True,
                timeout=3,
                env=env,
            )
            if loaded.returncode != 0 or loaded.stdout.strip() != "loaded":
                continue
            subprocess.run(
                ["systemctl", "--user", "reset-failed", unit],
                capture_output=True,
                text=True,
                timeout=3,
                env=env,
            )
            started = subprocess.run(
                ["systemctl", "--user", "start", unit],
                capture_output=True,
                text=True,
                timeout=5,
                env=env,
            )
            if started.returncode != 0:
                detail = started.stderr.strip() or started.stdout.strip()
                return False, f"{unit} failed to start: {detail or 'unknown error'}"

            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                candidate_env = _get_ydotool_env()
                candidate = candidate_env.get("YDOTOOL_SOCKET")
                if candidate and _probe_unix_socket(candidate, timeout=0.1):
                    return True, f"restarted {unit}"
                time.sleep(0.05)
            return False, f"{unit} started but its socket did not become ready"
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"could not restart {unit}: {exc}"
    return False, "no user ydotoold service is installed"


def _probe_unix_socket(path: str, timeout: float = 1.0) -> bool:
    """True if a live endpoint exists at the unix socket *path*.

    ydotoold binds a DATAGRAM socket (verified live: SOCK_STREAM connect gets
    EPROTOTYPE against a running daemon) — probe DGRAM first, STREAM second
    for generality. connect() on either type fails for stale files and dead
    sockets, which is exactly the liveness signal we need. No input events.
    """
    import socket as _socket
    for stype in (_socket.SOCK_DGRAM, _socket.SOCK_STREAM):
        try:
            s = _socket.socket(_socket.AF_UNIX, stype)
            try:
                s.settimeout(timeout)
                s.connect(path)
                return True
            finally:
                s.close()
        except OSError:
            continue
    return False


def _inject_text_macos(text: str) -> None:
    """Compatibility alias for the native-pasteboard Mac injector."""
    _inject_text_pyautogui(text, "instant")


# Typing speed → pyautogui interval (seconds between keystrokes)
PYAUTOGUI_INTERVALS = {
    "instant": 0.0,
    "fast": 0.0,
    "normal": 0.012,
    "slow": 0.05,
    "very_slow": 0.1,
}


# nspasteboard.org markers honoured by clipboard managers (Maccy, Raycast,
# Paste, Alfred...) and macOS clipboard history: "don't record this".
_MACOS_TRANSIENT_TYPES = ("org.nspasteboard.TransientType", "org.nspasteboard.AutoGeneratedType")
# Restoring more than this is not worth forcing every lazily-provided format
# (Excel/Photoshop can offer dozens) on the paste path.
_MACOS_SNAPSHOT_MAX_BYTES = 64 * 1024 * 1024
# Snapshot sentinel: reading the clipboard would prompt/deny, or it is too big.
_NO_SNAPSHOT = object()


def _macos_pasteboard_readable(pasteboard) -> bool:
    """False when reading would show macOS's paste-permission prompt or is denied."""
    try:
        behavior = int(pasteboard.accessBehavior())
    except Exception:
        return True  # older macOS: no pasteboard privacy
    from AppKit import NSPasteboardAccessBehaviorAlwaysDeny, NSPasteboardAccessBehaviorAsk

    return behavior not in (NSPasteboardAccessBehaviorAsk, NSPasteboardAccessBehaviorAlwaysDeny)


def _snapshot_macos_pasteboard():
    """Capture every pasteboard item/type, not just its plain-text projection."""
    from AppKit import NSPasteboard

    pasteboard = NSPasteboard.generalPasteboard()
    if not _macos_pasteboard_readable(pasteboard):
        return pasteboard, _NO_SNAPSHOT
    items = []
    total = 0
    for item in pasteboard.pasteboardItems() or ():
        payload = []
        for type_name in item.types() or ():
            data = item.dataForType_(type_name)
            if data is not None:
                raw = bytes(data)
                total += len(raw)
                if total > _MACOS_SNAPSHOT_MAX_BYTES:
                    return pasteboard, _NO_SNAPSHOT
                payload.append((str(type_name), raw))
        items.append(payload)
    return pasteboard, items


def _prepare_macos_pasteboard(pasteboard) -> None:
    """Clear for Aura's own write, kept to this Mac (no Universal Clipboard)."""
    try:
        from AppKit import NSPasteboardContentsCurrentHostOnly

        pasteboard.prepareForNewContentsWithOptions_(NSPasteboardContentsCurrentHostOnly)
    except Exception:
        pasteboard.clearContents()


def _mark_macos_transient(pasteboard) -> None:
    try:
        from Foundation import NSData

        empty = NSData.data()
        for marker in _MACOS_TRANSIENT_TYPES:
            pasteboard.setData_forType_(empty, marker)
    except Exception:
        pass


def _write_macos_pasteboard_text(pasteboard, text: str) -> int:
    """Put the dictation on the clipboard for the paste only.

    Transient + this-Mac-only: it must not land in clipboard-manager history,
    Spotlight clipboard history, or the user's other devices.
    """
    from AppKit import NSPasteboardTypeString

    _prepare_macos_pasteboard(pasteboard)
    if not pasteboard.setString_forType_(text, NSPasteboardTypeString):
        raise InjectionError("macOS pasteboard refused the transcription text")
    _mark_macos_transient(pasteboard)
    return int(pasteboard.changeCount())


def _restore_macos_pasteboard(pasteboard, items) -> bool:
    from AppKit import NSPasteboardItem
    from Foundation import NSData

    if items is _NO_SNAPSHOT:
        return True  # never read (privacy prompt / too big): leave it alone
    restored = []
    for payload in items:
        item = NSPasteboardItem.alloc().init()
        for type_name, raw in payload:
            data = NSData.dataWithBytes_length_(raw, len(raw))
            item.setData_forType_(data, type_name)
        restored.append(item)
    # The user's own content coming back is not a new copy: keep it out of
    # clipboard history and off other devices too.
    if restored:
        empty = NSData.data()
        for marker in _MACOS_TRANSIENT_TYPES:
            restored[0].setData_forType_(empty, marker)
    _prepare_macos_pasteboard(pasteboard)
    if not restored:
        return True
    return bool(pasteboard.writeObjects_(restored))


def _wait_for_macos_modifier_release(timeout: float = 2.0) -> bool:
    """Wait until Command/Option/Control/Shift are physically released."""
    if sys.platform != "darwin":
        return True
    try:
        from Quartz import (
            CGEventSourceFlagsState,
            kCGEventFlagMaskAlternate,
            kCGEventFlagMaskCommand,
            kCGEventFlagMaskControl,
            kCGEventFlagMaskShift,
            kCGEventSourceStateCombinedSessionState,
        )
    except Exception:
        return True
    mask = (
        kCGEventFlagMaskAlternate
        | kCGEventFlagMaskCommand
        | kCGEventFlagMaskControl
        | kCGEventFlagMaskShift
    )
    deadline = time.monotonic() + timeout
    while True:
        if not (CGEventSourceFlagsState(kCGEventSourceStateCombinedSessionState) & mask):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def _leave_on_macos_clipboard(text: str, cancelled=None) -> bool:
    """A refused paste leaves the transcript on the clipboard for a manual
    one; returns whether it did. Not a retired dictation's: that raises
    InjectionCancelled instead (Sol mac r12)."""
    try:
        pasteboard, _snapshot = _snapshot_macos_pasteboard()
    except Exception:
        return False
    _refuse_if_cancelled(cancelled)
    try:
        _write_macos_pasteboard_text(pasteboard, text)
        return True
    except Exception:
        return False


def _inject_text_pyautogui(text: str, typing_speed: str = "instant", cancelled=None) -> None:
    """Inject text on macOS using clipboard paste (Cmd+V).

    pyautogui.typewrite() only handles ASCII and is slow. Instead, we copy
    the text to clipboard and post Cmd+V for instant, reliable paste that
    supports all Unicode characters. The key event goes straight through
    Quartz (layout-aware V, no PyAutoGUI pauses or corner fail-safe; see
    core/macos_paste); PyAutoGUI remains only as a fallback.
    """
    from wayfinder.core import macos_paste

    # A previous paste's deferred restore must land before this snapshot, or
    # the snapshot would capture Aura's own last dictation.
    macos_paste.pending_restore.flush()

    if macos_paste.accessibility_trusted() is False:
        # macOS silently drops synthetic keys without Accessibility. Leave the
        # dictation on the clipboard for a manual paste instead of "typing"
        # nothing and then restoring the old clipboard over it.
        _leave_on_macos_clipboard(text, cancelled)
        raise InjectionError(
            "macOS blocked the paste: Accessibility is off for Wayfinder Aura. "
            "Your text is on the clipboard — press ⌘V. To paste automatically, "
            "enable Wayfinder Aura in System Settings → Privacy & Security → Accessibility."
        )

    # A global hotkey can be pressed while Aura itself is frontmost. Quartz
    # would post Cmd+V back into Aura, then report success even though no text
    # reached the app the user intended. Keep the transcript for manual paste
    # and surface the focus mistake instead of a false "Text inserted" result.
    try:
        focused = macos_paste.frontmost_window_id()
    except Exception:
        focused = None
    if ((focused and focused.partition(":")[0] == str(os.getpid()))
            or macos_paste.aura_menu_open()):
        copied = _leave_on_macos_clipboard(text, cancelled)
        where = ("on the clipboard — click a text field in another app and press ⌘V"
                 if copied else "on the Dictate tab (press Copy)")
        raise InjectionError(
            f"Wayfinder Aura was frontmost, so there was no external paste target. "
            f"Your text is {where}."
        )

    pasteboard = None
    snapshot = None
    injected_change = None
    paste_succeeded = False
    try:
        if not _wait_for_macos_modifier_release():
            raise InjectionError(
                "Command, Option, Control, or Shift is still held; release it and try again."
            )
        # Retired while a modifier was held: the pasteboard stays untouched.
        _refuse_if_cancelled(cancelled)
        pasteboard, snapshot = _snapshot_macos_pasteboard()
        # ... or while the snapshot read the pasteboard: it is not written
        # (Sol mac r13).
        _refuse_if_cancelled(cancelled)
        injected_change = _write_macos_pasteboard_text(pasteboard, text)
        # ... or during the pasteboard writes: no Cmd+V, and the finally puts
        # the user's clipboard back now.
        _refuse_if_cancelled(cancelled)
        try:
            macos_paste.post_command_v()
        except InjectionCancelled:
            raise   # refused at a press: no other route sends it
        except Exception:
            import pyautogui

            # Retired while Quartz failed or PyAutoGUI loaded (Sol mac r12).
            _refuse_if_cancelled(cancelled)
            _pyautogui_command_v(pyautogui, cancelled)
        paste_succeeded = True
    except InjectionCancelled:
        raise
    except Exception as exc:
        raise InjectionError(f"macOS text injection failed: {exc}") from exc
    finally:
        if pasteboard is not None and snapshot is not None and injected_change is not None:
            def _restore(pasteboard=pasteboard, snapshot=snapshot, change=injected_change):
                # changeCount is the native ownership token. If the user copied
                # anything after Aura wrote, their new clipboard must win.
                if int(pasteboard.changeCount()) == change:
                    _restore_macos_pasteboard(pasteboard, snapshot)

            if paste_succeeded:
                # Some Electron/WebKit/remote apps read the pasteboard on a later
                # event-loop turn; restore off-thread so injection returns now.
                macos_paste.pending_restore.schedule(_restore)
            else:
                try:
                    _restore()
                except Exception:
                    # The injection error remains authoritative; restoration is
                    # best-effort and must not mask its actionable message.
                    pass


def _pyautogui_command_v(pyautogui, cancelled=None) -> None:
    """Cmd+V through PyAutoGUI, asking before each press: its Mac sender
    sleeps after every key it posts, and hotkey() would press V after a
    retirement during Command's (Sol mac r13). Releases always go out."""
    try:
        pyautogui.keyDown("command")
        _refuse_if_cancelled(cancelled)
        try:
            pyautogui.keyDown("v")
        finally:
            _release_quietly(pyautogui, "v")
    finally:
        _release_quietly(pyautogui, "command")


def _release_quietly(pyautogui, key) -> None:
    """Key up through PyAutoGUI's own sender first: its public keyUp raises
    the fail-safe with the pointer in a screen corner, which left Command
    down (Sol mac r14). A failed release must not replace why the paste
    stopped."""
    native = getattr(getattr(pyautogui, "platformModule", None), "_keyUp", None)
    for key_up in (native, pyautogui.keyUp):
        if key_up is None:
            continue
        try:
            key_up(key)
            return
        except Exception:
            pass


def warmup_clipboard() -> None:
    """Pre-warm the macOS pasteboard daemon (best-effort, non-blocking).

    The first pbcopy/pbpaste call can be slow (~100ms) due to pasteboard daemon
    startup. Calling this during app initialization eliminates the delay from
    the hot path.
    """
    if sys.platform != "darwin":
        return
    try:
        import subprocess
        subprocess.run(["pbpaste"], capture_output=True, timeout=2)
    except Exception:
        pass  # Best-effort — never block startup


def get_active_window() -> "str | None":
    """Return the active X11 window id, or None.

    Captured at record-start so injection can target the user's window even if focus drifts
    during transcription (global-hotkey dictation). Best-effort; None on any failure.

    macOS: "<pid>:<window number>" of the frontmost app's front window (no
    permission needed). xdotool does not exist there, so the Auto-Enter focus
    guard could never fire and Return could land in an app the user had just
    switched to.

    Windows: the foreground window handle (same reason).
    """
    if sys.platform == "darwin":
        from .macos_paste import frontmost_window_id
        return frontmost_window_id()
    if sys.platform == "win32":
        # The foreground HWND; xdotool does not exist on Windows either.
        from .injector_windows import foreground_window_id
        return foreground_window_id()
    try:
        from wayfinder.utils.hostexec import host_env
        result = subprocess.run(
            ["xdotool", "getactivewindow"], capture_output=True, text=True, timeout=5,
            env=host_env(),
        )
        if result.returncode == 0:
            wid = result.stdout.strip()
            return wid or None
    except Exception:
        pass
    return None


# X core modifier-mask bits (X.h). Lock (CapsLock, 0x02) and Mod2 (NumLock,
# 0x10) are latched states, not keys the user is holding — excluded so
# caps-lock/numlock users never stall an injection.
_X_HELD_MODIFIER_BITS = 0x01 | 0x04 | 0x08 | 0x20 | 0x40 | 0x80  # Shift Ctrl Mod1 Mod3 Mod4 Mod5


# Minimal xcb ABI (stable since libxcb 1.0). xcb — NOT Xlib — because injection
# runs off the Tk main thread and Tk already owns Xlib there without
# XInitThreads() (which is only safe as the very first Xlib call of the
# process, so it cannot be retrofitted). libxcb is thread-safe by design.
class _XcbScreen(ctypes.Structure):
    # Only the leading field is dereferenced; no iteration over the struct.
    _fields_ = [("root", ctypes.c_uint32)]


class _XcbScreenIterator(ctypes.Structure):
    _fields_ = [
        ("data", ctypes.POINTER(_XcbScreen)),
        ("rem", ctypes.c_int),
        ("index", ctypes.c_int),
    ]


class _XcbQueryPointerCookie(ctypes.Structure):
    _fields_ = [("sequence", ctypes.c_uint)]


class _XcbQueryPointerReply(ctypes.Structure):
    _fields_ = [
        ("response_type", ctypes.c_uint8),
        ("same_screen", ctypes.c_uint8),
        ("sequence", ctypes.c_uint16),
        ("length", ctypes.c_uint32),
        ("root", ctypes.c_uint32),
        ("child", ctypes.c_uint32),
        ("root_x", ctypes.c_int16),
        ("root_y", ctypes.c_int16),
        ("win_x", ctypes.c_int16),
        ("win_y", ctypes.c_int16),
        ("mask", ctypes.c_uint16),
    ]


class _XcbQueryExtensionCookie(ctypes.Structure):
    _fields_ = [("sequence", ctypes.c_uint)]


class _XcbQueryExtensionReply(ctypes.Structure):
    _fields_ = [
        ("response_type", ctypes.c_uint8),
        ("pad0", ctypes.c_uint8),
        ("sequence", ctypes.c_uint16),
        ("length", ctypes.c_uint32),
        ("present", ctypes.c_uint8),
        ("major_opcode", ctypes.c_uint8),
        ("first_event", ctypes.c_uint8),
        ("first_error", ctypes.c_uint8),
    ]


class _XcbCookie(ctypes.Structure):
    _fields_ = [("sequence", ctypes.c_uint)]


class _XcbQueryKeymapReply(ctypes.Structure):
    _fields_ = [
        ("response_type", ctypes.c_uint8),
        ("pad0", ctypes.c_uint8),
        ("sequence", ctypes.c_uint16),
        ("length", ctypes.c_uint32),
        ("keys", ctypes.c_uint8 * 32),
    ]


class _XcbGetModifierMappingReply(ctypes.Structure):
    _fields_ = [
        ("response_type", ctypes.c_uint8),
        ("keycodes_per_modifier", ctypes.c_uint8),
        ("sequence", ctypes.c_uint16),
        ("length", ctypes.c_uint32),
        ("pad0", ctypes.c_uint8 * 24),
    ]


# Lazy singleton: (libxcb, libc) or None. Loaded at most once per process —
# repeated CDLL() would leak dlopen refs and find_library() shells out to
# ldconfig (~2ms) on every call (code review).
_XCB_HANDLES = None
_XCB_LOAD_ATTEMPTED = False


def _load_xcb():
    global _XCB_HANDLES, _XCB_LOAD_ATTEMPTED
    if _XCB_LOAD_ATTEMPTED:
        return _XCB_HANDLES
    _XCB_LOAD_ATTEMPTED = True
    try:
        try:
            lib = ctypes.CDLL("libxcb.so.1")
        except OSError:
            # NOT `import ctypes.util` — inside a function that statement
            # makes `ctypes` function-local and every use above it explodes.
            from ctypes.util import find_library
            name = find_library("xcb")
            if not name:
                return None
            lib = ctypes.CDLL(name)
        libc = ctypes.CDLL(None)
        lib.xcb_connect.restype = ctypes.c_void_p
        lib.xcb_connect.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
        lib.xcb_connection_has_error.restype = ctypes.c_int
        lib.xcb_connection_has_error.argtypes = [ctypes.c_void_p]
        lib.xcb_disconnect.restype = None
        lib.xcb_disconnect.argtypes = [ctypes.c_void_p]
        lib.xcb_get_setup.restype = ctypes.c_void_p
        lib.xcb_get_setup.argtypes = [ctypes.c_void_p]
        lib.xcb_setup_roots_iterator.restype = _XcbScreenIterator
        lib.xcb_setup_roots_iterator.argtypes = [ctypes.c_void_p]
        lib.xcb_query_pointer.restype = _XcbQueryPointerCookie
        lib.xcb_query_pointer.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.xcb_query_pointer_reply.restype = ctypes.POINTER(_XcbQueryPointerReply)
        lib.xcb_query_pointer_reply.argtypes = [
            ctypes.c_void_p, _XcbQueryPointerCookie, ctypes.c_void_p,
        ]
        lib.xcb_query_extension.restype = _XcbQueryExtensionCookie
        lib.xcb_query_extension.argtypes = [
            ctypes.c_void_p, ctypes.c_uint16, ctypes.c_char_p,
        ]
        lib.xcb_query_extension_reply.restype = ctypes.POINTER(_XcbQueryExtensionReply)
        lib.xcb_query_extension_reply.argtypes = [
            ctypes.c_void_p, _XcbQueryExtensionCookie, ctypes.c_void_p,
        ]
        libc.free.restype = None
        libc.free.argtypes = [ctypes.c_void_p]
        # Keys actually down + which keycodes are modifiers (see
        # _ModifierProbe.query); optional, the mask alone is the fallback.
        try:
            lib.xcb_query_keymap.restype = _XcbCookie
            lib.xcb_query_keymap.argtypes = [ctypes.c_void_p]
            lib.xcb_query_keymap_reply.restype = ctypes.POINTER(_XcbQueryKeymapReply)
            lib.xcb_query_keymap_reply.argtypes = [ctypes.c_void_p, _XcbCookie, ctypes.c_void_p]
            lib.xcb_get_modifier_mapping.restype = _XcbCookie
            lib.xcb_get_modifier_mapping.argtypes = [ctypes.c_void_p]
            lib.xcb_get_modifier_mapping_reply.restype = ctypes.POINTER(_XcbGetModifierMappingReply)
            lib.xcb_get_modifier_mapping_reply.argtypes = [
                ctypes.c_void_p, _XcbCookie, ctypes.c_void_p,
            ]
            lib.xcb_get_modifier_mapping_keycodes.restype = ctypes.POINTER(ctypes.c_uint8)
            lib.xcb_get_modifier_mapping_keycodes.argtypes = [
                ctypes.POINTER(_XcbGetModifierMappingReply),
            ]
            lib._wf_keymap = True
        except AttributeError:
            lib._wf_keymap = False
        _XCB_HANDLES = (lib, libc)
    except Exception:
        _XCB_HANDLES = None
    return _XCB_HANDLES


class _ModifierProbe:
    """One xcb connection reused across a wait's polls; close() is mandatory."""

    def __init__(self, lib, libc, conn, root):
        self._lib = lib
        self._libc = libc
        self._conn = conn
        self._root = root

    def query(self) -> "int | None":
        """Held-modifier bits right now, or None when the query fails.

        The pointer mask is XKB's modifier state, which under XWayland can keep
        a bit with no key down: after Alt+Tab to a Wayland window the Mod1 bit
        stayed set indefinitely (measured 2026-09-28, keys up, mask Mod1), and
        every dictation was refused as "Alt still held". A mask bit only counts
        when one of that modifier's keys is actually down (QueryKeymap).
        """
        try:
            cookie = self._lib.xcb_query_pointer(self._conn, self._root)
            reply = self._lib.xcb_query_pointer_reply(self._conn, cookie, None)
            if not reply:
                return None
            try:
                mask = reply.contents.mask & _X_HELD_MODIFIER_BITS
            finally:
                self._libc.free(reply)
        except Exception:
            return None
        if not mask:
            return mask
        down = self._modifier_bits_with_a_key_down()
        return mask if down is None else mask & down

    def _modifier_bits_with_a_key_down(self) -> "int | None":
        """Modifier bits (Shift=0x01 ... Mod5=0x80) with a key physically down, or None."""
        lib = self._lib
        if not getattr(lib, "_wf_keymap", False):
            return None
        try:
            keymap = lib.xcb_query_keymap_reply(self._conn, lib.xcb_query_keymap(self._conn), None)
            if not keymap:
                return None
            try:
                keys = bytes(keymap.contents.keys)
            finally:
                self._libc.free(keymap)
            mapping = lib.xcb_get_modifier_mapping_reply(
                self._conn, lib.xcb_get_modifier_mapping(self._conn), None)
            if not mapping:
                return None
            try:
                per = mapping.contents.keycodes_per_modifier
                codes = lib.xcb_get_modifier_mapping_keycodes(mapping)
                bits = 0
                for index in range(8):
                    for j in range(per):
                        kc = codes[index * per + j]
                        if kc and keys[kc // 8] & (1 << (kc % 8)):
                            bits |= 1 << index
                            break
                return bits
            finally:
                self._libc.free(mapping)
        except Exception:
            return None

    def close(self) -> None:
        try:
            self._lib.xcb_disconnect(self._conn)
        except Exception:
            pass


def _open_modifier_probe() -> "_ModifierProbe | None":
    """Connect to the X server for modifier queries; None when unavailable.

    Works on native X11 and, via XWayland's mirrored seat state, on Wayland
    sessions too (where DISPLAY points at XWayland). No DISPLAY / no libxcb /
    connection failure → None, and callers skip the gate entirely.
    """
    if not os.environ.get("DISPLAY"):
        return None
    loaded = _load_xcb()
    if loaded is None:
        return None
    lib, libc = loaded
    conn = None
    try:
        conn = lib.xcb_connect(None, None)
        # xcb_connect never returns NULL — a failed connect is an error-state
        # object that must still be disconnected to free it.
        if not conn or lib.xcb_connection_has_error(conn):
            if conn:
                lib.xcb_disconnect(conn)
            return None
        it = lib.xcb_setup_roots_iterator(lib.xcb_get_setup(conn))
        if not it.data:
            lib.xcb_disconnect(conn)
            return None
        return _ModifierProbe(lib, libc, conn, it.data.contents.root)
    except Exception:
        if conn:
            try:
                lib.xcb_disconnect(conn)
            except Exception:
                pass
        return None


def _x11_held_modifiers() -> "int | None":
    """One-shot: modifier bits the X server considers held, or None."""
    probe = _open_modifier_probe()
    if probe is None:
        return None
    try:
        return probe.query()
    finally:
        probe.close()


# Cached per process: the X server does not change under a running app.
_XWAYLAND_RESULT = None


def _running_under_xwayland() -> bool:
    """True when DISPLAY is served by Xwayland.

    Asks the X server for the XWAYLAND extension (advertised since Xwayland
    23.1). The Flatpak forces XDG_SESSION_TYPE=x11 and moves WAYLAND_DISPLAY
    aside, so on a Wayland desktop this query is the only signal that
    xdotool's keys are really crossing XWayland's EI bridge. Falls back to
    the environment (WAYLAND_DISPLAY without an explicit x11 session) when
    the query cannot run.
    """
    global _XWAYLAND_RESULT
    if _XWAYLAND_RESULT is not None:
        return _XWAYLAND_RESULT
    result = False
    if os.environ.get("DISPLAY"):
        loaded = _load_xcb()
        if loaded is not None:
            lib, libc = loaded
            conn = None
            try:
                conn = lib.xcb_connect(None, None)
                if conn and not lib.xcb_connection_has_error(conn):
                    name = b"XWAYLAND"
                    cookie = lib.xcb_query_extension(conn, len(name), name)
                    reply = lib.xcb_query_extension_reply(conn, cookie, None)
                    if reply:
                        try:
                            result = bool(reply.contents.present)
                        finally:
                            libc.free(reply)
            except Exception:
                result = False
            finally:
                if conn:
                    try:
                        lib.xcb_disconnect(conn)
                    except Exception:
                        pass
        if (not result and os.environ.get("XDG_SESSION_TYPE") != "x11"
                and os.environ.get("WAYLAND_DISPLAY")):
            result = True
    _XWAYLAND_RESULT = result
    return result


def _wait_for_modifier_release(timeout: float = 2.0, poll: float = 0.1) -> bool:
    """Bounded wait until no modifier key is physically held. True when clear.

    Why: under XWayland the compositor keeps re-asserting the physical
    keyboard state, so xdotool's --clearmodifiers cannot neutralize a key the
    user is still holding — a dictation injected ~1s after hotkey release,
    with a hand back on Shift, lands fully shifted (field bug: `I"M ... NOW<`
    for "I'm ... now,"). Held Ctrl is worse: letters become shortcuts fired at
    the focused app.

    Runs once per injection immediately before synthetic keys — a transient
    bounded wait, not a repeating idle timer, and the 100ms poll honors the
    project's no-sub-100ms-polling rule. The common case returns on the first
    query (mask clear, or probe unavailable — which must never block).
    False means the user still held a modifier at *timeout*. Synthetic-key
    callers must abort in that case: typing through a live Shift changes every
    letter's case and punctuation (for example ``.`` becomes ``>``), while a
    live Ctrl can fire application shortcuts instead of inserting text.
    """
    probe = _open_modifier_probe()
    if probe is None:
        return True
    try:
        deadline = time.monotonic() + timeout
        while True:
            if not probe.query():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll)
    finally:
        probe.close()


def _require_modifier_release() -> None:
    """Fail closed when a physical modifier is still held after the wait.

    xdotool's ``--clearmodifiers`` only clears the X server's synthetic state.
    Under XWayland the compositor immediately reasserts a physically-held key,
    so continuing after the bounded wait corrupts the transcript. The complete
    transcript remains available in Aura's Last Transcription UI on this error.

    A dictation retired during the wait (*cancelled*, else this thread's
    cancellable) types nothing (Sol mac r11).
    """
    if not _wait_for_modifier_release():
        raise InjectionError(
            "A Shift, Ctrl, Alt, or Super key is still held. "
            "Release it, then dictate again; the transcript was not typed."
        )


def _inject_text_xdotool(text: str, typing_speed: str = "instant", target_window: "str | None" = None) -> None:
    """Inject text on Linux/X11 using xdotool type.

    xdotool synthesizes keystrokes via X11 XTEST — no daemon, no uinput, no input-group
    membership required. Works in stock SteamOS where ydotool packages get wiped by updates.
    """
    if typing_speed in TYPING_SPEEDS:
        key_delay, _ = TYPING_SPEEDS[typing_speed]
    else:
        key_delay = 2

    # See the XWayland note above TYPING_SPEEDS: a per-key floor on the EI
    # bridge, the configured speed on native Xorg.
    xwayland = _running_under_xwayland()
    if xwayland and key_delay < XWAYLAND_MIN_KEY_DELAY_MS:
        key_delay = XWAYLAND_MIN_KEY_DELAY_MS

    # xdotool is a host binary — never feed it the bundle's library path.
    from wayfinder.utils.hostexec import host_env
    _env = host_env()

    # Refocus the record-start window ONLY if focus actually drifted off it. When it's already
    # focused (the common case) we must NOT windowactivate — a redundant activate immediately
    # before typing races the synthetic keys (window not input-ready for ~tens of ms) and
    # intermittently dropped the WHOLE injection into a focused terminal. So: check current
    # focus; if it's already the target, type straight away (the proven-reliable path); only on
    # real drift do we activate, then settle so the focus-in completes before typing.
    if target_window:
        try:
            active = subprocess.run(
                ["xdotool", "getactivewindow"], capture_output=True, text=True, timeout=5,
                env=_env,
            )
            already_focused = active.returncode == 0 and active.stdout.strip() == str(target_window)
        except Exception:
            already_focused = False
        if not already_focused:
            try:
                _run_key_tool(
                    ["xdotool", "windowactivate", "--sync", str(target_window)],
                    capture_output=True, text=True, timeout=5, env=_env,
                )
                import time as _t
                # ``windowactivate --sync`` confirms the WM's active-window
                # property, but the target toolkit can still be finishing its
                # FocusIn handling.  At 60ms, XWayland occasionally accepted
                # every key except the first one.  Give that rare fallback a
                # full event-loop turn before the transcript begins.
                _t.sleep(0.10)
            except InjectionCancelled:
                raise
            except Exception:
                pass

    # Gate immediately before the synthetic keys (after refocus/settling, so
    # no later pre-work re-opens the race): the user's hand is often still on
    # the keyboard ~1s after hotkey release, and under XWayland
    # --clearmodifiers cannot neutralize a physically-held modifier.
    _require_modifier_release()

    text = fold_typography_for_typing(text)
    def scheduled(piece):
        # Each run is a new XTEST client: each one gets the warm-up.
        return build_xdotool_type_command(piece, key_delay, warmup=xwayland)

    def seconds(piece):
        return xdotool_scheduled_seconds(scheduled(piece))

    with letters_on_spare_keys(text):
        for index, piece in _pieces_for_one_window(text, seconds):
            cmd = scheduled(piece)
            with _piece_of_a_typing(index):
                try:
                    result = _run_key_tool(
                        cmd,
                        capture_output=True,
                        text=True,
                        timeout=120,
                        env=_env,
                    )
                    if result.returncode != 0:
                        error_detail = result.stderr.strip() or result.stdout.strip() or "(no output)"
                        err = InjectionError(f"xdotool failed (exit {result.returncode}): {error_detail}")
                        if _is_pre_typing_refusal(error_detail):
                            err.proven_pre_delivery = True
                        raise err
                except subprocess.TimeoutExpired:
                    raise InjectionError("xdotool timed out after 120s")
                except FileNotFoundError:
                    err = InjectionError("xdotool not found in PATH")
                    err.proven_pre_delivery = True
                    raise err
                except OSError as exc:
                    err = InjectionError(f"xdotool could not be started: {type(exc).__name__}")
                    err.proven_pre_delivery = True
                    raise err from exc


# Belt-and-suspenders for the very first wtype injection after launch: even with the
# startup primer (prime_wayland_injection), if the KDE "allow input control" approval is
# still settling, a short pause lets focus return to the target window before we type — so
# the first dictation can't land as garble (the classic "recurring T's") in the wrong window.
_wtype_first_injection = True


def _inject_text_wtype(text: str) -> None:
    """Inject text on Linux/Wayland using wtype (virtual-keyboard protocol).

    Needs no uinput device and no daemon, so it works inside a Flatpak sandbox (unlike
    ydotool). No per-key delay control. The compositor must implement the virtual-keyboard
    protocol (KDE Plasma 6 does); if it doesn't, wtype errors and the caller can fall back.
    """
    global _wtype_first_injection
    if _wtype_first_injection:
        _wtype_first_injection = False
        time.sleep(0.35)
    # Gate immediately before the synthetic keys (after the first-injection
    # settle): a physically-held modifier corrupts virtual-keyboard typing the
    # same way it corrupts XTEST typing.
    _require_modifier_release()
    # wtype has no delay: about a millisecond a character.
    for index, piece in _pieces_for_one_window(text, lambda p: len(p) / 1000):
        with _piece_of_a_typing(index):
            try:
                result = _run_key_tool(
                    ["wtype", "--", piece],   # a piece may start with "-"
                    capture_output=True, text=True, timeout=120,
                )
                if result.returncode != 0:
                    error_detail = result.stderr.strip() or result.stdout.strip() or "(no output)"
                    err = InjectionError(f"wtype failed (exit {result.returncode}): {error_detail}")
                    if _is_pre_typing_refusal(error_detail):
                        err.proven_pre_delivery = True
                    raise err
            except subprocess.TimeoutExpired:
                raise InjectionError("wtype timed out after 120s")
            except FileNotFoundError:
                err = InjectionError("wtype not found in PATH")
                err.proven_pre_delivery = True
                raise err
            except OSError as exc:
                err = InjectionError(f"wtype could not be started: {type(exc).__name__}")
                err.proven_pre_delivery = True
                raise err from exc


def prime_wayland_injection() -> "tuple[bool, str]":
    """Surface the compositor's one-time "allow input control" approval BEFORE any dictation.

    On Wayland (KDE Plasma) the first wtype call after an install/rebuild triggers a per-app
    security prompt for the virtual-keyboard protocol. If that prompt races the first REAL
    injection, the keystrokes land in the wrong window — the "recurring T's" garble the user hit
    on a fresh Flatpak build. This sends a benign no-op (press+release Shift, which emits no
    character) so the approval dialog appears at startup, decoupled from real text. Once the user
    approves, KDE remembers it and every injection after is clean.

    Best-effort and only meaningful when wtype is the active injector (i.e. the Flatpak/Wayland
    path); a no-op everywhere else (e.g. the desktop's ydotool path, which needs no approval).
    Returns (ran, message) for logging.
    """
    from ..utils.platform import get_text_injector
    if get_text_injector() != "wtype":
        return False, ""
    if not shutil.which("wtype"):
        return False, "wtype not found — can't pre-arm Wayland injection approval"
    try:
        # -M presses a modifier, -m releases it: Shift down then up types nothing, but it
        # exercises the virtual-keyboard protocol and so triggers the KDE approval prompt.
        result = subprocess.run(
            ["wtype", "-M", "shift", "-m", "shift"],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip() or "(no output)"
            # Learn compositor refusal at startup so the first REAL dictation
            # already routes to ydotool (with a clear enable-hint if it's down).
            _note_wtype_failure(detail)
            if _WTYPE_UNSUPPORTED:
                return False, (
                    f"this compositor refuses wtype ({detail}) — dictation will use "
                    "ydotool; enable its daemon: sudo systemctl enable --now ydotoold"
                )
            return False, f"injection primer failed (exit {result.returncode}): {detail}"
        return True, "Wayland injection pre-armed — approve KDE's 'allow input' prompt once if it appears"
    except subprocess.TimeoutExpired:
        return False, "injection primer timed out (an approval dialog may be waiting for you)"
    except FileNotFoundError:
        return False, "wtype not found — can't pre-arm Wayland injection approval"


# --- RemoteDesktop portal (Wayland desktops) --------------------------------
# Characters the layout has no plain or Shift key for cannot be typed as keys,
# so such text is pasted instead (every other Linux paste uses this clipboard
# too, see _app_clipboard_reaches): the app's Tk window owns the X11
# CLIPBOARD (the Flatpak has no clipboard tools) and KWin hands it to Wayland
# apps; then the portal presses Ctrl+V. The app registers the clipboard hooks.
_PORTAL_CLIPBOARD_WRITE = None   # Callable[[str], bool], set by the app
_PORTAL_CLIPBOARD_READ = None    # Callable[[kind], "str | None"], set by the app
# Callable[[str, str], None]: put ``previous`` back only if the clipboard still
# holds ``pasted``, compared and written in one step on the app's Tk thread.
_PORTAL_CLIPBOARD_RESTORE = None
_PORTAL_PASTE_SETTLE_S = 0.05
_PORTAL_RESTORE_AFTER_S = 0.4
# A window that takes a paste asks for the text right after Ctrl+V (12 ms in
# KWrite, KWin 6.7); one that ignores it never does. This long is waited for it.
_PASTE_TAKEN_WAIT_S = 1.5
# How long after it fetched the text a game has a copied picture or files back.
_GAME_RESTORE_AFTER_S = 0.8


class PasteWatch:
    """What happened to a text while Aura's window held the clipboard with it."""

    def __init__(self) -> None:
        self.asked = 0      # how often somebody fetched it
        self.lost = False   # somebody else took the clipboard over


def set_portal_clipboard_hooks(write, read=None, restore=None) -> None:
    """The app's clipboard writer/reader/restorer for the portal paste fallback."""
    global _PORTAL_CLIPBOARD_WRITE, _PORTAL_CLIPBOARD_READ, _PORTAL_CLIPBOARD_RESTORE
    _PORTAL_CLIPBOARD_WRITE, _PORTAL_CLIPBOARD_READ = write, read
    _PORTAL_CLIPBOARD_RESTORE = restore


def _portal_fallback_tool() -> str:
    from ..utils.platform import is_xdotool_available
    return "xdotool" if is_xdotool_available() else "none"


def _portal_key_error(e: Exception) -> InjectionError:
    """An InjectionError for a portal key that did not go through."""
    err = InjectionError(str(e))
    err.portal_failure = True
    return err


def _fallback_after_portal_error(err: InjectionError) -> str:
    """The tool to use after the portal path raised *err* before any key landed.

    When the portal itself stopped taking keys (a backend restart leaves the
    session dead without a Closed signal), mark it failed - the app logs that -
    so this and every later dictation take the normal selection (ydotool,
    wtype or xdotool) instead of silently retrying a dead session. Other
    errors (clipboard) keep the xdotool fallback.
    """
    if isinstance(err, InjectionCancelled):
        raise err   # refused for a retired dictation: no other tool sends it
    if not getattr(err, "portal_failure", False):
        return _portal_fallback_tool()
    from . import portal_keyboard
    from ..utils.platform import get_text_injector
    try:
        portal_keyboard.keyboard().mark_failed(f"keys did not reach the desktop: {err}")
    except Exception:
        pass
    tool = get_text_injector()
    return "none" if tool == "portal" else tool


def _portal_press(combo: str, hold_s: float = 0.0) -> None:
    from . import portal_keyboard
    layout = portal_keyboard.X11Layout()
    try:
        portal_keyboard.keyboard().press_keys(combo, hold_s, layout)
    except portal_keyboard.PortalKeyboardError as e:
        raise _portal_key_error(e) from e
    finally:
        layout.close()


def _portal_paste(text: str) -> None:
    """Clipboard + Ctrl+V through the portal, restoring the old clipboard."""
    _app_clipboard_paste(text, lambda: _portal_press("ctrl+v", 0.02),
                         one_line=None if _front_app() else text)


def _app_clipboard_paste(text: str, press_ctrl_v, one_line: "str | None" = None) -> bool:
    """Paste with Aura's own window holding the clipboard, then put the old one back.

    A copied picture or files (a clipboard_keep.Kept) go back only once the text
    was seen to be fetched: a window that is slow to take it still gets it.

    With *one_line* (the portal, and a front window that cannot be named) Aura
    looks whether the window fetched the text. A window that did not, such as a
    terminal, gets no paste: *one_line* stays on the clipboard for the user and
    the InjectionError says so. Returns whether the text was seen to be fetched.
    """
    previous = None
    if _PORTAL_CLIPBOARD_READ is not None:
        try:
            previous = _PORTAL_CLIPBOARD_READ()
        except Exception:
            previous = None
    kept = isinstance(previous, _clipboard_keep.Kept)
    watch = PasteWatch() if one_line is not None or kept else None
    _refuse_if_cancelled()   # retired during the read: the clipboard untouched
    if _PORTAL_CLIPBOARD_WRITE is None or not (
            _PORTAL_CLIPBOARD_WRITE(text) if watch is None
            else _PORTAL_CLIPBOARD_WRITE(text, watch=watch)):
        raise InjectionError("Could not set the clipboard for the paste")
    time.sleep(_PORTAL_PASTE_SETTLE_S)
    asked = watch.asked if watch is not None else 0   # a clipboard manager reads it too
    try:
        press_ctrl_v()
    except InjectionCancelled:
        _restore_portal_clipboard(text, previous)   # nothing pasted: now
        raise
    except Exception:
        # The keys may have gone out all the same: a slow app reads it late.
        time.sleep(_PORTAL_RESTORE_AFTER_S)
        _restore_portal_clipboard(text, previous)
        raise
    if watch is not None and not _wait_for_fetch(watch, asked):
        if one_line is None:
            print("[INJECT] the paste was not seen to be taken: the dictation stays on the "
                  "clipboard", flush=True)
            return False
        try:
            not_taken = _paste_not_taken(one_line)
        except InjectionCancelled:   # retired while Aura waited
            _restore_portal_clipboard(text, previous)
            raise
        raise not_taken
    if previous is not None and previous != text:
        time.sleep(_PORTAL_RESTORE_AFTER_S)
        _restore_portal_clipboard(text, previous)
    return watch is not None and watch.asked > asked


def _wait_for_fetch(watch: PasteWatch, asked: int) -> bool:
    """Wait for somebody to fetch the text once more than *asked* times. False
    when nobody did; True too when that can no longer be seen."""
    give_up = time.monotonic() + _PASTE_TAKEN_WAIT_S
    while watch.asked == asked and not watch.lost:
        if time.monotonic() >= give_up:
            return False
        time.sleep(0.01)
    return True


def _paste_not_taken(one_line: str) -> InjectionError:
    """The window ignored Ctrl+V: keep the text and say what to do.

    No key is pressed to tidy up. The window can be a game or a dialog, where a
    key acts: Space clicks a focused button, Backspace dropped a weapon in
    Xonotic. A shell takes the next key after an ignored Ctrl+V literally, so
    the message asks a terminal user for a Space of their own before anything else.
    """
    _refuse_if_cancelled()   # retired while Aura waited: the clipboard goes back
    kept = _PORTAL_CLIPBOARD_WRITE(one_line)
    err = InjectionError(
        "This window takes no paste (most terminals do not). "
        + ("Your text is on the clipboard, on one line. In a terminal, press Space "
           "before anything else, then Ctrl+Shift+V" if kept else "Press Copy on the Dictate tab"))
    err.uncertain_delivery = True   # a very late paste may still land: never type it too
    return err


def _restore_portal_clipboard(text: str, previous) -> None:
    if previous is None or previous == text:
        return
    if isinstance(previous, _clipboard_keep.Kept):
        _clipboard_keep.give_back(previous, text)
        return
    try:
        # Only if the clipboard still holds the dictation: the user may
        # have copied something new meanwhile. The app's restorer compares
        # and writes in one Tk step, so no copy can slip in between.
        if _PORTAL_CLIPBOARD_RESTORE is not None:
            _PORTAL_CLIPBOARD_RESTORE(text, previous)
        elif _PORTAL_CLIPBOARD_READ() == text:
            with cancellable(_never_cancelled):   # a restore always goes out
                _PORTAL_CLIPBOARD_WRITE(previous)
    except Exception:
        pass


# A game paste does not wait to give a copied picture or files back.
_GAME_LOCK = threading.Lock()
_game_owes = None   # (dictation, copy) a game paste has still to give back


def copy_for_game_paste():
    """The copied picture or files a game paste has to give back, else None."""
    global _game_owes
    with _GAME_LOCK:
        owed, _game_owes = _game_owes, None   # the thread waiting on it stands down
        if _PORTAL_CLIPBOARD_READ is None:
            return None
        try:
            found = _PORTAL_CLIPBOARD_READ()
        except Exception:
            return None
        if isinstance(found, _clipboard_keep.Kept):
            return found
        # A second chat message: the first may still hold the clipboard.
        return owed[1] if owed and found == owed[0] else None


def give_back_after_game_paste(text: str, copy, watch: PasteWatch, asked: int) -> None:
    """Once the game has fetched *text*, and a moment more, put *copy* back. A
    game that never fetches it keeps the dictation on the clipboard."""
    global _game_owes
    owed = (text, copy)
    with _GAME_LOCK:
        _game_owes = owed

    def later():
        global _game_owes
        if not _wait_for_fetch(watch, asked):
            return
        time.sleep(_GAME_RESTORE_AFTER_S)
        with _GAME_LOCK:
            if _game_owes is owed:
                _game_owes = None
                _restore_portal_clipboard(text, copy)

    threading.Thread(target=later, daemon=True, name="aura-game-copy").start()


def give_back_after_failed_game_paste(text: str, copy) -> None:
    """The paste stopped or failed. Keys may have gone out all the same."""
    time.sleep(_PORTAL_RESTORE_AFTER_S)
    _restore_portal_clipboard(text, copy)


# The on-screen keyboard echoes the tap back, up to 0.25 s late in tests, and a
# late echo can put the modifier on again: wait for it, then ask KWin once more.
_MODIFIER_ECHO_S = 0.3
_SLOW_TAP_SETTLE_S = 0.35   # longer than such an echo takes


def _take_off_modifiers(stuck: "bool | None") -> None:
    """Tap the modifiers off, and see that it worked when KWin can say so.

    A tap that did not work gets one slower one. When that fails too nothing is
    typed: the keys would run as shortcuts and the dictation be lost unseen.
    """
    from . import kwin_keys, portal_keyboard

    keyboard = portal_keyboard.keyboard()
    keyboard.clear_modifiers()
    if not stuck:   # KWin would not say, so there is nothing to ask again
        return

    def still_held():
        time.sleep(_MODIFIER_ECHO_S)
        try:
            _require_modifier_release()   # a key really held meanwhile is not a stuck one
        except InjectionError as e:
            e.uncertain_delivery = True   # KWin was not asked again: no other tool types
            raise
        return kwin_keys.stuck_modifiers()

    if not still_held():
        return
    print("[INJECT] a modifier is still held: tapping again, slower", flush=True)
    keyboard.clear_modifiers(_SLOW_TAP_SETTLE_S)
    if not still_held():
        return
    err = InjectionError(
        "KDE still counts Ctrl, Alt or Super as held, so nothing was typed. Tap "
        "each of those keys once, then dictate again, or press Copy on the Dictate tab")
    err.uncertain_delivery = True   # no other tool may type into a held key either
    raise err


def _clear_stuck_modifiers() -> None:
    """Before Aura's own keys: take off modifiers KDE counts as held with none down.

    Only when KWin counts one as held, or cannot say: a tap of Alt is a key
    press in somebody else's window.
    """
    from ..utils.platform import is_kde
    from . import kwin_keys, portal_keyboard

    stuck = kwin_keys.stuck_modifiers() if is_kde() else False
    if stuck is False:
        return
    print("[INJECT] clearing modifiers: "
          + ("KDE counts one as held" if stuck else "KDE would not say"), flush=True)
    try:
        _take_off_modifiers(stuck)
    except portal_keyboard.PortalKeyboardError as e:
        raise _portal_key_error(e) from e


def _inject_text_portal(text: str, typing_speed: str = "instant") -> None:
    """Type through the RemoteDesktop portal (see core/portal_keyboard.py)."""
    from . import portal_keyboard

    key_delay = TYPING_SPEEDS.get(typing_speed, (2, 2))[0]
    text = fold_typography_for_typing(text)
    _require_modifier_release()
    layout = portal_keyboard.X11Layout()
    try:
        _clear_stuck_modifiers()
        missing = portal_keyboard.untypeable_chars(text, layout) if layout.available else set()
        if missing:
            if _PORTAL_CLIPBOARD_WRITE is not None:
                layout.close()
                _portal_paste(text)
                return
            # Nothing can paste: keep the letters rather than drop them.
            text = portal_keyboard.ascii_fold(text)
            if portal_keyboard.untypeable_chars(text, layout):
                text = "".join(ch for ch in text if layout.key_for(
                    portal_keyboard.keysym_for_char(ch)) is not None)
        try:
            portal_keyboard.keyboard().type_text(text, key_delay, layout)
        except portal_keyboard.PortalKeyboardError as e:
            err = _portal_key_error(e)
            # Part of the text already landed: a fallback would type it twice.
            err.uncertain_delivery = bool(getattr(e, "typed", 0))
            raise err from e
    finally:
        layout.close()


def _clipboard_write_linux(text: str, *, restoring: bool = False) -> None:
    """Write *text* to the session clipboard. Raises InjectionError on failure."""
    # Prefer Wayland tools when available; fall back to X11 clipboard utilities.
    for cmd in (
        ["wl-copy", "--"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
    ):
        if not shutil.which(cmd[0]):
            continue
        # A dictation's write asks before each writer, after the one before
        # it failed or timed out; a restore always goes out (Sol mac r13).
        if not restoring:
            _refuse_if_cancelled()
        try:
            # Not capture_output: these tools stay in the background to serve
            # the clipboard and keep the pipes open, so waiting for the output
            # to end timed out after 5 s and the paste was given up.
            result = subprocess.run(
                cmd,
                input=text.encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            if result.returncode == 0:
                return
        except Exception:
            continue
    raise InjectionError(
        "No working clipboard writer found (need wl-copy, xclip, or xsel)"
    )


def _clipboard_read_linux() -> "str | None":
    """Best-effort read of the session clipboard (for restore after paste)."""
    for cmd in (
        ["wl-paste", "--no-newline", "--type", "text"],   # never a picture's bytes
        ["xclip", "-selection", "clipboard", "-o"],
        ["xsel", "--clipboard", "--output"],
    ):
        if not shutil.which(cmd[0]):
            continue
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=5)
            if result.returncode == 0:
                return result.stdout.decode("utf-8", errors="replace")
        except Exception:
            continue
    return None


def _send_ctrl_v_linux(tool: str) -> None:
    """Synthesize Ctrl+V with the active injection tool."""
    # A physically-held Shift would turn this into Ctrl+Shift+V (app-dependent
    # behavior) — same XWayland --clearmodifiers gap as the type path.
    _require_modifier_release()
    if tool == "portal":
        _clear_stuck_modifiers()   # an email is pasted: Alt+Ctrl+V pastes nothing
        _portal_press("ctrl+v")
        return
    if tool == "xdotool":
        from wayfinder.utils.hostexec import host_env
        result = _run_key_tool(
            ["xdotool", "key", "--clearmodifiers", "ctrl+v"],
            capture_output=True,
            text=True,
            timeout=10,
            env=host_env(),   # not the AppImage's own libraries
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip() or "(no output)"
            raise InjectionError(f"xdotool ctrl+v failed: {detail}")
        return
    if tool == "wtype":
        result = _run_key_tool(
            ["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip() or "(no output)"
            raise InjectionError(f"wtype ctrl+v failed: {detail}")
        return
    # ydotool (and any other Linux path that reached here)
    ydotool_bin = _get_ydotool_binary()
    if not ydotool_bin:
        raise InjectionError(
            "No host ydotool client found — install ydotool, or rely on wtype/xdotool"
        )
    env = _get_ydotool_env()
    # KEY_LEFTCTRL = 29, KEY_V = 47; 1=press, 0=release
    result = _run_key_tool(
        [ydotool_bin, "key", "29:1", "47:1", "47:0", "29:0"],
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
    )
    _check_ydotool_result(result, "ctrl+v")


def press_enter(cancelled=None) -> None:
    """Synthesize a single Enter keypress with the active injection backend.

    Backs the opt-in "Auto press Enter after dictation" setting: dictate →
    text lands → Enter fires, so chat-style inputs submit hands-free. Uses the
    same tool dispatch as text injection so it works wherever typing works.

    *cancelled*, as for inject_text: asked after every wait, on every platform.
    """
    with cancellable(cancelled):
        _press_enter(cancelled)


def _press_enter(cancelled=None) -> None:
    if sys.platform == "darwin":
        if not _wait_for_macos_modifier_release():
            raise InjectionError(
                "Command, Option, Control, or Shift is still held; Enter was not pressed."
            )
        from .macos_paste import accessibility_trusted, post_return
        if accessibility_trusted() is False:
            raise InjectionError("macOS blocked the key press: Accessibility is off.")
        # Retired while a modifier was held or the permission was asked.
        _refuse_if_cancelled(cancelled)
        # Quartz, not PyAutoGUI: no ~0.2s import, no 0.1s built-in pause, and
        # no corner fail-safe that aborts when the pointer rests in a corner.
        post_return()
        return
    if sys.platform == "win32":
        from .injector_windows import press_enter_windows
        press_enter_windows(cancelled)
        return
    if not sys.platform.startswith("linux"):
        raise InjectionError(
            "Text injection is not implemented for this platform yet."
        )

    from wayfinder.utils.platform import get_text_injector
    # Held Shift would send Shift+Return — newline instead of submit in most
    # chat inputs, silently breaking the auto-Enter promise.
    _require_modifier_release()
    tool = get_text_injector()
    if tool == "portal":
        try:
            _portal_press("Return")
            return
        except InjectionError as e:
            tool = _fallback_after_portal_error(e)
    if tool == "xdotool":
        result = _run_key_tool(
            ["xdotool", "key", "--clearmodifiers", "Return"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip() or "(no output)"
            raise InjectionError(f"xdotool Return failed: {detail}")
        return
    if tool == "wtype" and not _WTYPE_UNSUPPORTED:
        result = _run_key_tool(
            ["wtype", "-k", "Return"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0:
            return
        detail = result.stderr.strip() or result.stdout.strip() or "(no output)"
        _note_wtype_failure(detail)
        ready, _msg = check_ydotool_ready()
        if not ready:
            raise InjectionError(f"wtype Return failed: {detail}")
        # fall through to ydotool (same chain as text injection)
    # ydotool (and any other Linux path): KEY_ENTER = 28; 1=press, 0=release
    ydotool_bin = _get_ydotool_binary()
    if not ydotool_bin:
        raise InjectionError(
            "No host ydotool client found — install ydotool, or rely on wtype/xdotool"
        )
    env = _get_ydotool_env()
    result = _run_key_tool(
        [ydotool_bin, "key", "28:1", "28:0"],
        capture_output=True, text=True, timeout=10, env=env,
    )
    _check_ydotool_result(result, "Return")


def inject_text_clipboard_paste(text: str, cancelled=None) -> None:
    """Inject *text* via clipboard write + Ctrl+V (Linux) or Cmd+V (macOS).

    Used as the Game Mode fallback when synthetic typing fails, and as the
    native macOS path. Best-effort clipboard restore after paste.

    *cancelled*, as for inject_text: asked after every wait, on every platform.
    """
    with cancellable(cancelled):
        _inject_text_clipboard_paste(text, cancelled)


def _inject_text_clipboard_paste(text: str, cancelled=None,
                                 one_line: "str | None" = None) -> bool:
    """Returns whether the window was seen to fetch the text, which only the
    portal with *one_line* looks at (see _app_clipboard_paste)."""
    if not text:
        return False
    text = text.strip()
    if not text:
        return False

    if sys.platform == "darwin":
        _inject_text_pyautogui(text, "instant", cancelled)
        return False
    if sys.platform == "win32":
        from .injector_windows import inject_text_paste_windows
        inject_text_paste_windows(text, cancelled)
        return False
    if not sys.platform.startswith("linux"):
        raise InjectionError(
            "Text injection is not implemented for this platform yet."
        )

    from ..utils.platform import get_text_injector

    tool = get_text_injector()
    if tool == "none":
        raise InjectionError(
            "No text injection tool available for clipboard paste on Linux."
        )

    if _app_clipboard_reaches(tool):
        # Aura's own window holds the clipboard: no tool to install, and the
        # user's clipboard is put back in one step.
        return _app_clipboard_paste(text, lambda: _send_ctrl_v_linux(tool),
                                    one_line=one_line if tool == "portal" else None)

    old_clipboard = _clipboard_keep.keep()   # a picture or files, a password, or neither
    if old_clipboard is None:
        old_clipboard = _clipboard_read_linux()
    elif not isinstance(old_clipboard, _clipboard_keep.Kept):
        old_clipboard = None   # a password written back would lose its hint
    _refuse_if_cancelled(cancelled)   # the clipboard is not touched for it
    _clipboard_write_linux(text)
    time.sleep(0.05)
    try:
        _send_ctrl_v_linux(tool if tool in ("portal", "xdotool", "wtype", "ydotool") else "ydotool")
    finally:
        # Best-effort restore: only if clipboard still holds our text.
        if isinstance(old_clipboard, _clipboard_keep.Kept):
            time.sleep(_PORTAL_RESTORE_AFTER_S)   # nobody can see the fetch here
            _restore_portal_clipboard(text, old_clipboard)
        elif old_clipboard is not None:
            try:
                # An email client fetches a long paste a moment after Ctrl+V.
                time.sleep(0.4 if "\n" in text else 0.08)
                current = _clipboard_read_linux()
                if current == text:
                    _clipboard_write_linux(old_clipboard, restoring=True)
            except Exception:
                pass
    return False


def _app_clipboard_reaches(tool: str) -> bool:
    """Whether what Aura's window puts on the clipboard gets to the app in front.

    Yes on X11 and through the portal. With wtype or ydotool the app in front may
    be a Wayland one the X11 clipboard is not shared with, so wl-copy goes first.
    """
    if _PORTAL_CLIPBOARD_WRITE is None:
        return False
    return tool in ("portal", "xdotool") or not any(
        shutil.which(name) for name in ("wl-copy", "xclip", "xsel"))


# By window class (Linux), program (Windows) or bundle id (Mac), never by title.
_TERMINAL_RE = re.compile(
    r"term(?:inal|inator)?\d*\b|\bterm|konsole|\bkitty\b|alacritty|tilix|guake|yakuake|ptyxis|ghostty|"
    r"gnome\.console|\bkgx\b|\bwarp\b|rxvt|^foot(?:client)?$|^st(?:-256color)?$|mintty|^cmd\.exe$|"
    r"powershell|pwsh|conhost|\bhyper\b|\btabby\b|blackbox|^rio$|^putty|^contour$", re.IGNORECASE)


def _front_app() -> str:
    """What the app in front calls itself, "" when unknown (a native Wayland window)."""
    try:
        if sys.platform == "darwin":
            from .macos_game_chat import frontmost_app
        elif sys.platform == "win32":
            from .windows_game_chat import frontmost_app
        else:
            from .linux_game_chat import frontmost_app
        return str(frontmost_app()[1] or "")
    except Exception:
        return ""


def _something_else_is_copied() -> bool:
    """Linux: whether the clipboard holds a picture or files. A paste through the
    clipboard could only put plain text back."""
    from ..utils.platform import get_text_injector

    kinds = ""
    try:
        if _app_clipboard_reaches(get_text_injector()):
            kinds = _PORTAL_CLIPBOARD_READ("TARGETS") or ""
        else:
            for cmd in (["wl-paste", "--list-types"],
                        ["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"]):
                if shutil.which(cmd[0]):
                    kinds = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
                    break
    except Exception:
        return False
    names = kinds.split()
    text = any(name in ("STRING", "UTF8_STRING", "TEXT") or name.startswith("text/plain")
               for name in names)
    return "text/uri-list" in names or (not text and any("/" in name for name in names))


def inject_text_with_line_breaks(
    text: str,
    flat_text: str,
    typing_speed: str = "instant",
    target_window: "str | None" = None,
    cancelled=None,
) -> str:
    """Insert text whose line breaks matter (Email), always as a paste.

    A pasted line break is only a line break. A typed one is the Enter key,
    which sends half an email in a chat box, so *flat_text* (the same words on
    one line) goes out where a paste is not possible. Terminals get it too: they
    run what a line break ends, and on Linux most ignore Ctrl+V.
    Returns what the user should know about the way it went, or "".
    """
    with cancellable(cancelled):
        front = _front_app()
        if _TERMINAL_RE.search(front):
            text = flat_text
        if sys.platform == "darwin":
            _inject_text_pyautogui(text, "instant", cancelled)   # paste is its only route
            return ""
        if sys.platform != "win32":
            if text == flat_text:
                _inject_text_type_linux(flat_text, typing_speed, target_window)
                return ""
            if _something_else_is_copied():
                _inject_text_type_linux(flat_text, typing_speed, target_window)
                return ("Email typed on one line: pasting it would have replaced the picture or "
                        "files you copied")
        try:
            if sys.platform == "win32":
                from .injector_windows import inject_text_paste_windows
                # Classic Windows text boxes show a bare line feed as nothing.
                inject_text_paste_windows(text.replace("\n", "\r\n"), cancelled,
                                          may_type_instead=True)
            elif not _inject_text_clipboard_paste(
                    text, cancelled, one_line=None if front else flat_text) and not front:
                return ("Email pasted. If nothing appeared, that window takes no paste (most "
                        "terminals): press Copy on the Dictate tab")
            return ""
        except InjectionError as e:
            _refuse_if_cancelled(cancelled)
            if getattr(e, "uncertain_delivery", False):
                raise   # part of it may have landed: typing would double it
        if sys.platform == "win32":
            from .injector_windows import inject_text_windows
            inject_text_windows(flat_text, typing_speed)
        else:
            _inject_text_type_linux(flat_text, typing_speed, target_window)
        return ""


def _inject_text_type_linux(
    text: str,
    typing_speed: str = "instant",
    target_window: "str | None" = None,
) -> None:
    """Linux type-path only (xdotool / wtype / ydotool). Raises InjectionError."""
    from ..utils.platform import get_text_injector

    tool = get_text_injector()
    if tool == "portal":
        try:
            _inject_text_portal(text, typing_speed)
            return
        except InjectionError as e:
            # The session ended between the check and the keys (revoked,
            # portal restart): fall back, unless part of the text landed.
            if getattr(e, "uncertain_delivery", False):
                raise
            tool = _fallback_after_portal_error(e)
    if tool == "xdotool":
        _inject_text_xdotool(text, typing_speed, target_window)
        return
    if tool == "wtype" and _WTYPE_UNSUPPORTED:
        # This compositor already refused wtype's protocol this session —
        # go straight to ydotool instead of failing the same way again.
        tool = "ydotool"
    if tool == "wtype":
        try:
            _inject_text_wtype(text)
            return
        except InjectionCancelled:
            raise   # retired: no other tool types it (Sol mac r13)
        except InjectionError as wtype_err:
            if getattr(wtype_err, "uncertain_delivery", False):
                raise   # part of it landed: ydotool would type it twice
            # Tool selection can't know the compositor refuses the
            # virtual-keyboard protocol until the first real attempt
            # (GNOME/Mutter never supports it; some KWin setups deny it).
            # Fall through the documented chain — ydotool if its daemon is
            # up — instead of dying with a working alternative bundled.
            _note_wtype_failure(str(wtype_err))
            ready, _msg = check_ydotool_ready()
            if not ready:
                raise InjectionError(
                    f"{wtype_err} — and the ydotool daemon is not running. "
                    "Enable it for this desktop: sudo systemctl enable --now ydotoold"
                ) from wtype_err
            # fall through to the ydotool path below
    if tool == "none":
        raise InjectionError(
            "No text injection tool available on Linux. "
            "Install xdotool (X11) or ydotool (Wayland)."
        )

    # Linux/ydotool path — pre-flight check
    ready, msg = check_ydotool_ready()
    if not ready:
        raise InjectionError(msg)

    if typing_speed in TYPING_SPEEDS:
        key_delay, key_hold = TYPING_SPEEDS[typing_speed]
    else:
        key_delay, key_hold = 2, 2  # Safe default

    try:
        ydotool_bin = _get_ydotool_binary()
        if not ydotool_bin:
            raise InjectionError(
                "No host ydotool client found — install ydotool, or rely on wtype/xdotool"
            )
        env = _get_ydotool_env()
        # Gate immediately before the synthetic keys (after readiness checks):
        # uinput-level typing merges with physically-held modifiers in the
        # compositor exactly like the other backends.
        _require_modifier_release()
        per_char_s = (key_delay + key_hold) / 1000
        for index, piece in _pieces_for_one_window(text, lambda p: len(p) * per_char_s):
            cmd = [
                ydotool_bin, "type",
                "--key-delay", str(key_delay),
                "--key-hold", str(key_hold),
                "--", piece,
            ]
            with _piece_of_a_typing(index):
                try:
                    result = _run_key_tool(
                        cmd,
                        capture_output=True,
                        text=True,
                        timeout=120,
                        env=env,
                    )
                except subprocess.TimeoutExpired:
                    raise InjectionError("ydotool timed out after 120s")
                except FileNotFoundError:
                    from wayfinder.core.setup import _get_install_hint
                    err = InjectionError(
                        f"ydotool not found. Install with: {_get_install_hint('ydotool')}")
                    err.proven_pre_delivery = True
                    raise err
                except OSError as exc:
                    err = InjectionError(f"ydotool could not be started: {type(exc).__name__}")
                    err.proven_pre_delivery = True
                    raise err from exc
                _check_ydotool_result(result, "type")
    except subprocess.TimeoutExpired:
        raise InjectionError("ydotool timed out after 120s")
    except FileNotFoundError:
        from wayfinder.core.setup import _get_install_hint
        raise InjectionError(
            f"ydotool not found. Install with: {_get_install_hint('ydotool')}"
        )


def inject_text(
    text: str,
    typing_speed: str = "instant",
    target_window: "str | None" = None,
    *,
    game_mode: bool = False,
    paste_fallback: bool = True,
    cancelled=None,
) -> None:
    """
    Inject text into the active window.

    Dispatches to platform-specific backend:
    - Linux/X11: xdotool (preferred); ydotool as fallback
    - Linux/Wayland: ydotool when its daemon is live (compositor-proof), else
      wtype; a wtype refusal at injection time falls back to ydotool if ready
    - macOS: clipboard paste (pbcopy + Cmd-V)

    When *game_mode* is True and *paste_fallback* is True, a failed Linux type
    path is retried once via clipboard write + Ctrl+V (chat boxes that reject
    synthetic typing). Desktop Mode (game_mode=False) never takes that GM path.

    Args:
        text: Text to inject
        typing_speed: Speed preset (Linux only) - "instant", "fast", "normal", "slow", "very_slow"
        target_window: X11 window id (from get_active_window() at record-start) to refocus before
            typing, so a long dictation lands in the user's window even if focus drifted during
            transcription. xdotool backend only; ignored elsewhere.
        game_mode: Enable Game Mode type→paste fallback when the type path fails.
        paste_fallback: When game_mode is True, attempt clipboard paste after type failure.
        cancelled: asked after each wait (a held modifier, the clipboard), right
            before anything is pasted or typed: true for a dictation the app
            retired meanwhile, which then gets InjectionCancelled.
    """
    with cancellable(cancelled):
        _inject_text(text, typing_speed, target_window, game_mode, paste_fallback, cancelled)


def _inject_text(text, typing_speed, target_window, game_mode, paste_fallback, cancelled) -> None:
    if not text:
        return

    # Clean up the text - remove leading/trailing whitespace
    text = text.strip()

    if not text:
        return

    if sys.platform == "darwin":
        _inject_text_pyautogui(text, typing_speed, cancelled)
        return
    if sys.platform == "win32":
        # Clipboard paste (Ctrl+V) is the reliable cross-app primary on Windows:
        # modern rich-text / WinUI / Electron controls mishandle a rapid burst of
        # synthetic per-character SendInput events, dropping or garbling
        # characters (observed as runs of stray glyphs). Paste inserts the exact
        # Unicode text in one shot and restores the clipboard. SendInput typing
        # stays as the fallback for the rare control that ignores synthetic paste.
        from .injector_windows import inject_text_paste_windows, inject_text_windows
        try:
            inject_text_paste_windows(text, cancelled, may_type_instead=True)
            return
        except InjectionError as e:
            # Not for a retired dictation, whether the paste refused it or
            # failed meanwhile (Sol mac r11).
            _refuse_if_cancelled(cancelled)
            if getattr(e, "uncertain_delivery", False):
                # A partial Ctrl+V SendInput may have already landed (Finding
                # 3 / Sol mac r16): typing now could duplicate it, so surface
                # the error instead of falling back.
                raise
            inject_text_windows(text, typing_speed)
            return
    if not sys.platform.startswith("linux"):
        raise InjectionError(
            "Text injection is not implemented for this platform yet."
        )

    # Linux type path first.
    try:
        _inject_text_type_linux(text, typing_speed, target_window)
        return
    except InjectionCancelled:
        raise   # retired: no clipboard paste either (Sol mac r13)
    except InjectionError as e:
        # Uncertain delivery (ydotool direct-uinput fallback engaged): the text
        # MAY have partially landed — a paste retry could duplicate it. Surface
        # the error instead of retrying (code review).
        if getattr(e, "uncertain_delivery", False):
            raise
        if not (game_mode and paste_fallback):
            raise
        # Game Mode only: type failed → clipboard + Ctrl+V.
        inject_text_clipboard_paste(text)
