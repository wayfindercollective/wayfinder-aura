"""
Tests for wayfinder.core.injector module.

Tests text injection via ydotool: typing speeds, binary resolution,
socket discovery, error handling, and whitespace behavior.
"""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock, PropertyMock

import pytest

from wayfinder.core.injector import (
    InjectionError,
    TYPING_SPEEDS,
    inject_text,
    press_enter,
    prime_wayland_injection,
    _get_ydotool_binary,
    _get_ydotool_env,
    _inject_text_type_linux,
    _inject_text_xdotool,
    _open_modifier_probe,
    _send_ctrl_v_linux,
    _wait_for_modifier_release,
    _x11_held_modifiers,
    _X_HELD_MODIFIER_BITS,
    _XcbQueryExtensionReply,
    # Captured at import time, before the autouse stub below replaces the name.
    _running_under_xwayland as _REAL_XWAYLAND_PROBE,
    build_xdotool_type_command,
    fold_typography_for_typing,
    split_shift_segments,
    SHIFT_ISOLATION_GAP_S,
    XWAYLAND_MIN_KEY_DELAY_MS,
    XWAYLAND_WARMUP_KEY,
    XWAYLAND_WARMUP_GAP_S,
)


@pytest.fixture(autouse=True)
def _assume_native_x11(monkeypatch):
    """xdotool tests are about argv shape. Pin the XWayland probe to False so
    the suite is deterministic on a Wayland desktop (where a delay floor
    applies); tests that cover the floor flip it explicitly."""
    monkeypatch.setattr("wayfinder.core.injector._running_under_xwayland", lambda: False)


# =============================================================================
# prime_wayland_injection — surface KDE's "allow input" approval before dictation
# =============================================================================
class TestPrimeWaylandInjection:
    """The startup primer is a no-op except on the wtype/Wayland path, where it
    fires a benign Shift no-op to trigger KDE's one-time approval early."""

    def test_noop_when_injector_is_not_wtype(self):
        with patch("wayfinder.utils.platform.get_text_injector", return_value="ydotool"), \
             patch("subprocess.run") as mock_run:
            ran, msg = prime_wayland_injection()
        assert ran is False
        assert msg == ""
        mock_run.assert_not_called()  # never touch the desktop's ydotool path

    def test_fires_benign_shift_noop_on_wtype(self):
        result = MagicMock(returncode=0, stdout="", stderr="")
        with patch("wayfinder.utils.platform.get_text_injector", return_value="wtype"), \
             patch("wayfinder.core.injector.shutil.which", return_value="/usr/bin/wtype"), \
             patch("subprocess.run", return_value=result) as mock_run:
            ran, msg = prime_wayland_injection()
        assert ran is True
        cmd = mock_run.call_args[0][0]
        # Press+release Shift = no character typed, but it exercises the protocol.
        assert cmd == ["wtype", "-M", "shift", "-m", "shift"]

    def test_reports_failure_without_raising_when_wtype_missing(self):
        with patch("wayfinder.utils.platform.get_text_injector", return_value="wtype"), \
             patch("wayfinder.core.injector.shutil.which", return_value=None):
            ran, msg = prime_wayland_injection()
        assert ran is False
        assert "wtype not found" in msg

    def test_nonzero_exit_is_reported_not_raised(self):
        result = MagicMock(returncode=1, stdout="", stderr="boom")
        with patch("wayfinder.utils.platform.get_text_injector", return_value="wtype"), \
             patch("wayfinder.core.injector.shutil.which", return_value="/usr/bin/wtype"), \
             patch("subprocess.run", return_value=result):
            ran, msg = prime_wayland_injection()
        assert ran is False
        assert "boom" in msg


# =============================================================================
# TYPING_SPEEDS constant
# =============================================================================


class TestTypingSpeeds:
    """Tests for the TYPING_SPEEDS dictionary."""

    def test_instant_speed(self):
        # 2ms is the proven floor: 1ms can lose the first XWayland key press
        # and can race ydotool's synthetic Shift around punctuation.
        assert TYPING_SPEEDS["instant"] == (2, 2)

    def test_fast_speed(self):
        assert TYPING_SPEEDS["fast"] == (2, 2)

    def test_normal_speed(self):
        assert TYPING_SPEEDS["normal"] == (12, 12)

    def test_slow_speed(self):
        assert TYPING_SPEEDS["slow"] == (50, 20)

    def test_very_slow_speed(self):
        assert TYPING_SPEEDS["very_slow"] == (100, 50)

    def test_has_exactly_five_presets(self):
        assert len(TYPING_SPEEDS) == 5


# =============================================================================
# inject_text — early returns
# =============================================================================


class TestInjectTextEarlyReturn:
    """Tests for inject_text returning early without calling subprocess."""

    def test_empty_string_returns_early(self, mock_ydotool_success):
        inject_text("", "instant")
        mock_ydotool_success.assert_not_called()

    def test_none_returns_early(self, mock_ydotool_success):
        inject_text(None, "instant")
        mock_ydotool_success.assert_not_called()

    def test_unimplemented_platform_fails_closed_before_linux_tool_selection(self):
        # A platform with no injector (not linux/darwin/win32) must fail closed
        # before the Linux tool selector runs. win32 is now implemented, so this
        # uses a genuinely unimplemented platform.
        with patch("wayfinder.core.injector.sys.platform", "freebsd"), \
             patch("wayfinder.utils.platform.get_text_injector") as mock_selector:
            with pytest.raises(InjectionError, match="not implemented"):
                inject_text("hello", "instant")

        mock_selector.assert_not_called()

    def test_whitespace_only_returns_early(self, mock_ydotool_success):
        inject_text("   \t\n  ", "instant")
        mock_ydotool_success.assert_not_called()

    def test_newlines_only_returns_early(self, mock_ydotool_success):
        inject_text("\n\n\n", "instant")
        mock_ydotool_success.assert_not_called()


# =============================================================================
# inject_text — correct subprocess calls
# =============================================================================


@pytest.mark.linux_only
class TestInjectTextSubprocess:
    """Tests for inject_text building and executing the correct ydotool command."""

    def test_calls_ydotool_with_correct_structure(self, mock_ydotool_success):
        """inject_text should call ydotool type --key-delay D --key-hold H -- TEXT."""
        inject_text("hello world", "instant")
        mock_ydotool_success.assert_called_once()
        cmd = mock_ydotool_success.call_args[0][0]
        # Verify command structure
        assert cmd[1] == "type"
        assert "--key-delay" in cmd
        assert "--key-hold" in cmd
        assert "--" in cmd
        assert cmd[-1] == "hello world"

    def test_strips_leading_trailing_whitespace(self, mock_ydotool_success):
        inject_text("  trimmed text  ", "instant")
        cmd = mock_ydotool_success.call_args[0][0]
        assert cmd[-1] == "trimmed text"

    @pytest.mark.parametrize(
        "speed,expected_delay,expected_hold",
        [
            ("instant", "2", "2"),
            ("fast", "2", "2"),
            ("normal", "12", "12"),
            ("slow", "50", "20"),
            ("very_slow", "100", "50"),
        ],
    )
    def test_typing_speed_delay_values(
        self, mock_ydotool_success, speed, expected_delay, expected_hold
    ):
        inject_text("test", speed)
        cmd = mock_ydotool_success.call_args[0][0]
        delay_idx = cmd.index("--key-delay") + 1
        hold_idx = cmd.index("--key-hold") + 1
        assert cmd[delay_idx] == expected_delay
        assert cmd[hold_idx] == expected_hold

    def test_unknown_speed_uses_safe_default(self, mock_ydotool_success):
        # Unknown speeds fall back to inject_text's (2, 2) "safe default", not instant.
        inject_text("test", "warp_speed")
        cmd = mock_ydotool_success.call_args[0][0]
        delay_idx = cmd.index("--key-delay") + 1
        hold_idx = cmd.index("--key-hold") + 1
        assert cmd[delay_idx] == "2"
        assert cmd[hold_idx] == "2"

    def test_passes_timeout_120(self, mock_ydotool_success):
        inject_text("test", "instant")
        kwargs = mock_ydotool_success.call_args[1]
        assert kwargs["timeout"] == 120

    def test_passes_capture_output_and_text(self, mock_ydotool_success):
        inject_text("test", "instant")
        kwargs = mock_ydotool_success.call_args[1]
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True

    def test_passes_env_dict(self, mock_ydotool_success):
        inject_text("test", "instant")
        kwargs = mock_ydotool_success.call_args[1]
        assert isinstance(kwargs["env"], dict)


# =============================================================================
# inject_text — error handling
# =============================================================================


@pytest.mark.linux_only
class TestInjectTextErrors:
    """Tests for InjectionError being raised on various failures."""

    def test_nonzero_returncode_raises_injection_error(self, mock_ydotool_failure):
        with pytest.raises(InjectionError, match="ydotool type failed"):
            inject_text("hello", "instant")

    def test_error_message_includes_stderr(self, mock_ydotool_failure):
        with pytest.raises(InjectionError, match="ydotool daemon not running"):
            inject_text("hello", "instant")

    def test_timeout_raises_injection_error(self):
        with patch("wayfinder.core.injector.sys") as mock_sys, \
             patch("wayfinder.utils.platform.get_text_injector", return_value="ydotool"), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "mocked")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="/usr/bin/ydotool"), \
             patch("wayfinder.core.injector.subprocess.run",
                   side_effect=subprocess.TimeoutExpired(cmd="ydotool", timeout=120)):
            mock_sys.platform = "linux"
            with pytest.raises(InjectionError, match="timed out"):
                inject_text("hello", "instant")

    def test_file_not_found_raises_injection_error(self):
        with patch("wayfinder.core.injector.sys") as mock_sys, \
             patch("wayfinder.utils.platform.get_text_injector", return_value="ydotool"), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "mocked")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="/usr/bin/ydotool"), \
             patch("wayfinder.core.injector.subprocess.run",
                   side_effect=FileNotFoundError("ydotool")):
            mock_sys.platform = "linux"
            with pytest.raises(InjectionError, match="ydotool not found"):
                inject_text("hello", "instant")


# =============================================================================
# _get_ydotool_binary
# =============================================================================


@pytest.mark.linux_only
class TestGetYdotoolBinary:
    """Tests for finding the ydotool binary.

    Contract (2026-07): prefer the HOST's ydotool client — it protocol-matches
    the host ydotoold; a bundled client against a foreign daemon silently
    typed nothing ("backend unavailable" + direct-uinput fallback). The
    bundled client is only a fallback for hosts without ydotool installed.
    """

    def _host_client(self, temp_dir):
        hostdir = temp_dir / "hostbin"
        hostdir.mkdir()
        host = hostdir / "ydotool"
        host.write_text("#!/bin/sh\n")
        host.chmod(0o755)
        return hostdir, host

    @pytest.mark.linux_only
    def test_prefers_host_client_over_bundle(
        self, monkeypatch, temp_dir, appimage_env
    ):
        """Host ydotool on PATH wins even when a bundled one exists."""
        bundled = appimage_env / "usr" / "bin" / "ydotool"
        bundled.touch()
        bundled.chmod(0o755)
        hostdir, host = self._host_client(temp_dir)
        # AppRun-style PATH: bundle dir first, host dir after
        monkeypatch.setenv("PATH", f"{appimage_env / 'usr' / 'bin'}:{hostdir}")

        assert _get_ydotool_binary() == str(host)

    def test_host_client_when_no_appdir(self, monkeypatch, temp_dir):
        monkeypatch.delenv("APPDIR", raising=False)
        hostdir, host = self._host_client(temp_dir)
        monkeypatch.setenv("PATH", str(hostdir))
        assert _get_ydotool_binary() == str(host)

    def test_no_bundle_fallback_ever(self, monkeypatch, temp_dir, appimage_env):
        """A bundled client is NEVER used, even with no host client on PATH.

        Jammy's bundled 0.1.8 didn't speak the app's CLI, and any bundled
        client can protocol-mismatch the host daemon (silent no-op typing).
        """
        bundled = appimage_env / "usr" / "bin" / "ydotool"
        bundled.touch()
        bundled.chmod(0o755)
        emptydir = temp_dir / "emptybin"
        emptydir.mkdir()
        monkeypatch.setenv("PATH", f"{appimage_env / 'usr' / 'bin'}:{emptydir}")

        assert _get_ydotool_binary() is None

    def test_none_when_no_client_anywhere(self, monkeypatch, temp_dir):
        """APPDIR set, nothing bundled, nothing on host → None."""
        appdir = temp_dir / "EmptyAppDir"
        appdir.mkdir()
        monkeypatch.setenv("APPDIR", str(appdir))
        emptydir = temp_dir / "emptybin"
        emptydir.mkdir()
        monkeypatch.setenv("PATH", str(emptydir))

        assert _get_ydotool_binary() is None

    def test_appdir_exclusion_is_realpath_based(self, monkeypatch, temp_dir):
        """A sibling dir sharing the APPDIR string prefix is NOT excluded."""
        appdir = temp_dir / "AppDir"
        (appdir / "usr" / "bin").mkdir(parents=True)
        lookalike = temp_dir / "AppDir2"  # startswith('.../AppDir') would wrongly skip this
        lookalike.mkdir()
        host = lookalike / "ydotool"
        host.write_text("#!/bin/sh\n")
        host.chmod(0o755)
        monkeypatch.setenv("APPDIR", str(appdir))
        monkeypatch.setenv("PATH", str(lookalike))

        assert _get_ydotool_binary() == str(host)


# =============================================================================
# _get_ydotool_env
# =============================================================================


@pytest.mark.linux_only
class TestGetYdotoolEnv:
    """Tests for finding the ydotool socket path."""

    def test_finds_socket_at_run_ydotool(self):
        """First priority: /run/ydotool/ydotool.sock."""
        def fake_exists(path_self):
            return str(path_self) == "/run/ydotool/ydotool.sock"

        with patch.object(Path, "exists", fake_exists):
            env = _get_ydotool_env()
            assert env.get("YDOTOOL_SOCKET") == "/run/ydotool/ydotool.sock"

    def test_finds_socket_at_user_runtime(self):
        """Second priority: /run/user/{uid}/.ydotool_socket."""
        uid = os.getuid()
        socket_path = f"/run/user/{uid}/.ydotool_socket"

        def fake_exists(path_self):
            return str(path_self) == socket_path

        with patch.object(Path, "exists", fake_exists):
            env = _get_ydotool_env()
            assert env.get("YDOTOOL_SOCKET") == socket_path

    def test_finds_socket_at_tmp(self):
        """Third priority: /tmp/.ydotool_socket."""
        def fake_exists(path_self):
            return str(path_self) == "/tmp/.ydotool_socket"

        with patch.object(Path, "exists", fake_exists):
            env = _get_ydotool_env()
            assert env.get("YDOTOOL_SOCKET") == "/tmp/.ydotool_socket"

    def test_no_socket_found_omits_env_var(self):
        """When no socket exists, YDOTOOL_SOCKET should not be set."""
        with patch.object(Path, "exists", return_value=False):
            env = _get_ydotool_env()
            assert "YDOTOOL_SOCKET" not in env

    def test_env_includes_inherited_environment(self):
        """Returned env should contain the process's existing variables."""
        with patch.object(Path, "exists", return_value=False):
            env = _get_ydotool_env()
            # Should contain at least PATH (present in virtually all envs)
            assert "PATH" in env


# =============================================================================
# InjectionError
# =============================================================================


class TestInjectionError:
    """Basic tests for the InjectionError exception class."""

    def test_is_exception_subclass(self):
        assert issubclass(InjectionError, Exception)

    def test_message_preserved(self):
        err = InjectionError("custom message")
        assert str(err) == "custom message"


# =============================================================================
# _inject_text_xdotool — the PREFERRED X11 path + drift-refocus logic
# =============================================================================


def _type_runs(argv):
    """The text runs a chained xdotool argv types, in order."""
    return [argv[k + 1] for k, tok in enumerate(argv) if tok == "--"]


def _xdotool_dispatcher(active_window="win-1", type_result=None):
    """Build a subprocess.run side_effect that routes by xdotool subcommand.

    getactivewindow -> returns `active_window` on stdout; windowactivate/type ->
    return `type_result` (default success). Any windowactivate/type call is also
    recorded so tests can assert whether the drift-refocus fired.
    """
    if type_result is None:
        type_result = MagicMock(returncode=0, stdout="", stderr="")

    def side_effect(cmd, *args, **kwargs):
        subcmd = cmd[1] if len(cmd) > 1 else ""
        if subcmd == "getactivewindow":
            return MagicMock(returncode=0, stdout=f"{active_window}\n", stderr="")
        return type_result

    return side_effect


class TestInjectTextXdotool:
    """Tests for _inject_text_xdotool: the reliable X11 XTEST path and its
    getactivewindow -> windowactivate --sync -> 60ms-settle drift-refocus guard
    (a redundant activate before typing previously dropped whole injections)."""

    def test_already_focused_skips_windowactivate(self):
        # getactivewindow == target_window -> type straight away, NO windowactivate.
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher(active_window="win-42")) as mock_run, \
             patch("time.sleep") as mock_sleep:
            _inject_text_xdotool("hello", "instant", target_window="win-42")

        calls = [c.args[0] for c in mock_run.call_args_list]
        assert not any("windowactivate" in cmd for cmd in calls)
        # No settle sleep when we didn't activate.
        mock_sleep.assert_not_called()
        # getactivewindow then type — two calls.
        assert calls[0] == ["xdotool", "getactivewindow"]
        assert calls[-1][1] == "type"

    def test_drift_activates_target_before_typing(self):
        # getactivewindow != target_window -> windowactivate --sync <target> then settle then type.
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher(active_window="other-win")) as mock_run, \
             patch("time.sleep") as mock_sleep:
            _inject_text_xdotool("hello", "instant", target_window="win-42")

        calls = [c.args[0] for c in mock_run.call_args_list]
        activate = ["xdotool", "windowactivate", "--sync", "win-42"]
        assert activate in calls
        # windowactivate must precede the type call.
        activate_idx = calls.index(activate)
        type_idx = next(i for i, cmd in enumerate(calls) if cmd[1] == "type")
        assert activate_idx < type_idx
        # Settle so the target toolkit completes FocusIn before the first key.
        mock_sleep.assert_called_once_with(0.10)

    def test_no_target_window_skips_focus_check(self):
        # Without a target_window there's no getactivewindow/windowactivate — just type.
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher()) as mock_run, \
             patch("time.sleep") as mock_sleep:
            _inject_text_xdotool("hello", "instant")

        calls = [c.args[0] for c in mock_run.call_args_list]
        assert len(calls) == 1
        assert calls[0][1] == "type"
        mock_sleep.assert_not_called()

    def test_type_command_passes_text_as_trailing_arg(self):
        # Text is passed as argv elements after `--` — no shell, no injection surface.
        # Since the shift-isolation change the text is split into runs, each its
        # own chained `type ... --args 1 -- <run>`; the runs must re-join exactly.
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher()) as mock_run, \
             patch("time.sleep"):
            _inject_text_xdotool("rm -rf ~; echo pwned", "instant")

        type_cmd = next(c.args[0] for c in mock_run.call_args_list if c.args[0][1] == "type")
        assert type_cmd[0] == "xdotool"
        runs = _type_runs(type_cmd)
        assert "".join(runs) == "rm -rf ~; echo pwned"
        # Every run sits right after a `--` guard so it can never be read as a flag,
        # and `--args 1` tells xdotool exactly one argument follows.
        for k, tok in enumerate(type_cmd):
            if tok == "--":
                assert type_cmd[k - 2:k] == ["--args", "1"]
                assert type_cmd[k + 1] in runs

    def test_typing_speed_maps_to_delay(self):
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher()) as mock_run, \
             patch("time.sleep"):
            _inject_text_xdotool("hi", "normal")

        type_cmd = next(c.args[0] for c in mock_run.call_args_list if c.args[0][1] == "type")
        delay_idx = type_cmd.index("--delay") + 1
        assert type_cmd[delay_idx] == "12"

    def test_unknown_speed_uses_safe_default_delay(self):
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher()) as mock_run, \
             patch("time.sleep"):
            _inject_text_xdotool("hi", "warp_speed")

        type_cmd = next(c.args[0] for c in mock_run.call_args_list if c.args[0][1] == "type")
        delay_idx = type_cmd.index("--delay") + 1
        assert type_cmd[delay_idx] == "2"

    def test_nonzero_exit_raises_injection_error(self):
        failure = MagicMock(returncode=1, stdout="", stderr="X connection refused")
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher(type_result=failure)), \
             patch("time.sleep"):
            with pytest.raises(InjectionError, match="xdotool failed"):
                _inject_text_xdotool("hello", "instant")

    def test_missing_binary_raises_injection_error(self):
        # xdotool absent from PATH -> FileNotFoundError -> graceful InjectionError.
        def side_effect(cmd, *args, **kwargs):
            raise FileNotFoundError("xdotool")

        with patch("wayfinder.core.injector.subprocess.run", side_effect=side_effect), \
             patch("time.sleep"):
            with pytest.raises(InjectionError, match="xdotool not found"):
                _inject_text_xdotool("hello", "instant")

    def test_timeout_raises_injection_error(self):
        def side_effect(cmd, *args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="xdotool", timeout=120)

        with patch("wayfinder.core.injector.subprocess.run", side_effect=side_effect), \
             patch("time.sleep"):
            with pytest.raises(InjectionError, match="timed out"):
                _inject_text_xdotool("hello", "instant")

    def test_focus_check_failure_falls_through_to_type(self):
        # If getactivewindow itself raises, already_focused is False but the activate
        # is best-effort (swallowed) — typing must still happen (no crash).
        def side_effect(cmd, *args, **kwargs):
            if cmd[1] == "getactivewindow":
                raise OSError("display gone")
            if cmd[1] == "windowactivate":
                raise OSError("display gone")
            return MagicMock(returncode=0, stdout="", stderr="")

        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=side_effect) as mock_run, \
             patch("time.sleep"):
            _inject_text_xdotool("hello", "instant", target_window="win-42")

        type_cmd = next(c.args[0] for c in mock_run.call_args_list if c.args[0][1] == "type")
        assert type_cmd[-1] == "hello"


class TestUncertainDelivery:
    """Exit-0 'backend unavailable' means delivery is UNCERTAIN, never success."""

    def _unavailable_result(self):
        m = MagicMock()
        m.returncode = 0
        m.stdout = ""
        m.stderr = "ydotool: notice: ydotoold backend unavailable (may have latency+delay issues)"
        return m

    def test_backend_unavailable_raises_uncertain(self):
        from wayfinder.core.injector import InjectionError, _check_ydotool_result

        with pytest.raises(InjectionError) as exc:
            _check_ydotool_result(self._unavailable_result(), "type")
        assert getattr(exc.value, "uncertain_delivery", False) is True
        assert "uncertain" in str(exc.value)

    def test_clean_success_passes(self):
        from wayfinder.core.injector import _check_ydotool_result

        m = MagicMock(returncode=0, stdout="", stderr="")
        _check_ydotool_result(m, "type")  # must not raise

    def test_game_mode_paste_retry_suppressed_for_uncertain(self, monkeypatch):
        """Uncertain delivery must NOT trigger the clipboard retry (double-type risk)."""
        from wayfinder.core import injector as inj

        err = inj.InjectionError("uncertain")
        err.uncertain_delivery = True

        def raise_uncertain(*a, **k):
            raise err

        pasted = []
        monkeypatch.setattr(inj, "_inject_text_type_linux", raise_uncertain)
        monkeypatch.setattr(inj, "inject_text_clipboard_paste", lambda t: pasted.append(t))
        monkeypatch.setattr(inj.sys, "platform", "linux")

        with pytest.raises(inj.InjectionError):
            inj.inject_text("hello", "instant", game_mode=True, paste_fallback=True)
        assert pasted == []

    def test_game_mode_paste_retry_still_works_for_certain_failures(self, monkeypatch):
        from wayfinder.core import injector as inj

        def raise_plain(*a, **k):
            raise inj.InjectionError("wtype refused")

        pasted = []
        monkeypatch.setattr(inj, "_inject_text_type_linux", raise_plain)
        monkeypatch.setattr(inj, "inject_text_clipboard_paste", lambda t: pasted.append(t))
        monkeypatch.setattr(inj.sys, "platform", "linux")

        inj.inject_text("hello", "instant", game_mode=True, paste_fallback=True)
        assert pasted == ["hello"]


@pytest.mark.linux_only
class TestSocketSelectionPrefersConnectable:
    """A stale system socket FILE must not mask a live user socket (review P1)."""

    def test_stale_system_socket_does_not_mask_live_user_socket(
        self, monkeypatch, temp_dir
    ):
        import socket as socketlib
        from wayfinder.core import injector as inj

        stale_system = temp_dir / "system.sock"
        stale_system.touch()  # exists, nothing listening
        live_user = temp_dir / "user.sock"
        server = socketlib.socket(socketlib.AF_UNIX, socketlib.SOCK_STREAM)
        try:
            server.bind(str(live_user))
            server.listen(1)
            monkeypatch.delenv("YDOTOOL_SOCKET", raising=False)
            monkeypatch.setattr(
                inj, "_ydotool_socket_candidates",
                lambda: [str(stale_system), str(live_user)],
            )
            env = inj._get_ydotool_env()
        finally:
            server.close()
        assert env["YDOTOOL_SOCKET"] == str(live_user)

    def test_falls_back_to_first_existing_when_none_connectable(
        self, monkeypatch, temp_dir
    ):
        from wayfinder.core import injector as inj

        stale_a = temp_dir / "a.sock"
        stale_a.touch()
        stale_b = temp_dir / "b.sock"
        stale_b.touch()
        monkeypatch.delenv("YDOTOOL_SOCKET", raising=False)
        monkeypatch.setattr(
            inj, "_ydotool_socket_candidates",
            lambda: [str(stale_a), str(stale_b)],
        )
        env = inj._get_ydotool_env()
        # Named for error messages, and check_ydotool_ready's probe then fails it.
        assert env["YDOTOOL_SOCKET"] == str(stale_a)


@pytest.mark.linux_only
class TestProbeDgramSocket:
    """ydotoold binds a DGRAM socket — the probe must detect it (field bug:
    a STREAM-only probe got EPROTOTYPE against every LIVE daemon)."""

    def test_live_dgram_socket_probes_true(self, temp_dir):
        import socket as socketlib
        from wayfinder.core.injector import _probe_unix_socket

        path = temp_dir / "dgram.sock"
        server = socketlib.socket(socketlib.AF_UNIX, socketlib.SOCK_DGRAM)
        try:
            server.bind(str(path))
            assert _probe_unix_socket(str(path)) is True
        finally:
            server.close()

    def test_plain_file_probes_false(self, temp_dir):
        from wayfinder.core.injector import _probe_unix_socket

        path = temp_dir / "stale"
        path.touch()
        assert _probe_unix_socket(str(path)) is False


class TestYdotoolUserServiceRecovery:
    """Recover the Bazzite login race after /dev/uinput gains its uaccess ACL."""

    def test_resets_failed_loaded_user_unit_and_waits_for_socket(self, monkeypatch):
        from wayfinder.core import injector as inj

        monkeypatch.setattr(inj, "_YDOTOOL_USER_SERVICE_RESTART_ATTEMPTED", False)
        monkeypatch.setattr("wayfinder.utils.platform.is_wayland", lambda: True)
        monkeypatch.setattr(inj.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(inj.os.path, "exists", lambda path: path == "/dev/uinput")
        monkeypatch.setattr(inj.os, "access", lambda path, mode: True)
        monkeypatch.setattr("wayfinder.utils.hostexec.host_env", lambda: {"PATH": "/usr/bin"})
        monkeypatch.setattr(
            inj, "_get_ydotool_env", lambda: {"YDOTOOL_SOCKET": "/run/user/1000/.ydotool_socket"}
        )
        monkeypatch.setattr(inj, "_probe_unix_socket", lambda path, timeout=1.0: True)

        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if "show" in cmd:
                loaded = cmd[-1] == "ydotoold.service"
                return MagicMock(returncode=0, stdout="loaded\n" if loaded else "not-found\n", stderr="")
            return MagicMock(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(inj.subprocess, "run", fake_run)

        ready, detail = inj._restart_ydotool_user_service_once()

        assert ready is True
        assert detail == "restarted ydotoold.service"
        assert ["systemctl", "--user", "reset-failed", "ydotoold.service"] in calls
        assert ["systemctl", "--user", "start", "ydotoold.service"] in calls

    def test_does_not_restart_without_uinput_access(self, monkeypatch):
        from wayfinder.core import injector as inj

        monkeypatch.setattr(inj, "_YDOTOOL_USER_SERVICE_RESTART_ATTEMPTED", False)
        monkeypatch.setattr("wayfinder.utils.platform.is_wayland", lambda: True)
        monkeypatch.setattr(inj.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(inj.os.path, "exists", lambda path: path == "/dev/uinput")
        monkeypatch.setattr(inj.os, "access", lambda path, mode: False)
        run = MagicMock()
        monkeypatch.setattr(inj.subprocess, "run", run)

        ready, detail = inj._restart_ydotool_user_service_once()

        assert ready is False
        assert "/dev/uinput is not writable" in detail
        run.assert_not_called()


# =============================================================================
# Modifier-release gate — injection must wait for the user's hands
# =============================================================================
class _FakeProbe:
    """Stands in for _ModifierProbe: yields queued masks, then 0 (clear)."""

    def __init__(self, masks):
        self.masks = list(masks)
        self.closed = False

    def query(self):
        return self.masks.pop(0) if self.masks else 0

    def close(self):
        self.closed = True


class TestModifierReleaseGate:
    """xdotool's --clearmodifiers is unreliable under XWayland (the compositor
    re-asserts physically-held keys), so every synthetic-key path must first
    wait for the live X modifier mask to clear. Field bug: a 267-char dictation
    typed ~1s after hotkey release, with a hand back on Shift, landed fully
    shifted (`I"M ... NOW<`)."""

    def test_returns_true_immediately_when_mask_clear(self):
        probe = _FakeProbe([0])
        with patch("wayfinder.core.injector._open_modifier_probe", return_value=probe), \
             patch("wayfinder.core.injector.time.sleep") as slept:
            assert _wait_for_modifier_release() is True
        slept.assert_not_called()
        assert probe.closed  # one connection per wait, always released

    def test_unavailable_probe_never_blocks_injection(self):
        # None = no DISPLAY / no libxcb / connect failure — behave exactly
        # like the pre-gate code (no wait, no error).
        with patch("wayfinder.core.injector._open_modifier_probe", return_value=None), \
             patch("wayfinder.core.injector.time.sleep") as slept:
            assert _wait_for_modifier_release() is True
        slept.assert_not_called()

    def test_waits_until_shift_released(self):
        probe = _FakeProbe([0x01, 0x01, 0])
        with patch("wayfinder.core.injector._open_modifier_probe", return_value=probe), \
             patch("wayfinder.core.injector.time.sleep") as slept, \
             patch("wayfinder.core.injector.time.monotonic", return_value=0.0):
            assert _wait_for_modifier_release() is True
        assert slept.call_count == 2
        assert probe.closed

    def test_times_out_and_reports_still_held(self):
        # Clock: deadline computed at 0.0, then checks march past timeout.
        probe = _FakeProbe([0x01] * 10)
        clock = [0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
        with patch("wayfinder.core.injector._open_modifier_probe", return_value=probe), \
             patch("wayfinder.core.injector.time.sleep"), \
             patch("wayfinder.core.injector.time.monotonic", side_effect=clock):
            assert _wait_for_modifier_release(timeout=2.0) is False
        assert probe.closed  # released even on the timeout path

    def test_xdotool_aborts_instead_of_typing_shift_corrupted_text(self):
        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("wayfinder.core.injector._wait_for_modifier_release",
                   return_value=False), \
             patch("wayfinder.core.injector.subprocess.run",
                   return_value=ok) as run:
            with pytest.raises(InjectionError, match="still held"):
                _inject_text_xdotool("I'm ready.")
        run.assert_not_called()

    def test_a_dictation_retired_during_the_modifier_wait_types_nothing(self):
        # Sol mac r11, on Linux: every tool waits for the modifiers in
        # _require_modifier_release(), which asks inject_text's cancellation.
        import wayfinder.core.injector as injector
        retired = [False]

        def wait():
            retired[0] = True   # Escape, while a modifier was held
            return True

        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("wayfinder.core.injector._wait_for_modifier_release", side_effect=wait), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="xdotool"), \
             patch("wayfinder.core.injector.subprocess.run", return_value=ok) as run:
            with pytest.raises(injector.InjectionCancelled):
                injector.inject_text("retired words", cancelled=lambda: retired[0])
            assert not any("type" in call.args[0] for call in run.call_args_list)
            with pytest.raises(injector.InjectionCancelled):
                injector.press_enter(cancelled=lambda: retired[0])
            assert not any("Return" in call.args[0] for call in run.call_args_list)
        assert getattr(injector._injection, "cancelled", None) is None

    def test_wtype_aborts_instead_of_typing_shift_corrupted_text(self):
        with patch("wayfinder.core.injector._wait_for_modifier_release",
                   return_value=False), \
             patch("wayfinder.core.injector.subprocess.run") as run:
            from wayfinder.core.injector import _inject_text_wtype
            with pytest.raises(InjectionError, match="still held"):
                _inject_text_wtype("I'm ready.")
        run.assert_not_called()

    def test_poll_interval_honors_no_sub_100ms_rule(self):
        probe = _FakeProbe([0x01, 0])
        with patch("wayfinder.core.injector._open_modifier_probe", return_value=probe), \
             patch("wayfinder.core.injector.time.sleep") as slept, \
             patch("wayfinder.core.injector.time.monotonic", return_value=0.0):
            _wait_for_modifier_release()
        assert slept.call_args[0][0] >= 0.1

    def test_latched_lock_bits_never_gate(self):
        # CapsLock (Lock, 0x02) and NumLock (Mod2, 0x10) are latched states,
        # not held keys — a caps-lock user must not stall 2s per dictation.
        assert _X_HELD_MODIFIER_BITS & 0x02 == 0
        assert _X_HELD_MODIFIER_BITS & 0x10 == 0

    def test_corrupting_modifiers_all_gate(self):
        # Shift, Ctrl, Alt (Mod1), Super (Mod4), AltGr (Mod5) held → corruption.
        for bit in (0x01, 0x04, 0x08, 0x40, 0x80):
            assert _X_HELD_MODIFIER_BITS & bit == bit

    def test_one_shot_query_closes_probe(self):
        probe = _FakeProbe([0x05])
        with patch("wayfinder.core.injector._open_modifier_probe", return_value=probe):
            assert _x11_held_modifiers() == 0x05
        assert probe.closed

    def test_probe_unavailable_without_display(self):
        with patch.dict(os.environ, {}, clear=True):
            assert _open_modifier_probe() is None
            assert _x11_held_modifiers() is None

    def test_xdotool_type_waits_after_refocus_before_keys(self):
        order = []
        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("wayfinder.core.injector._wait_for_modifier_release",
                   side_effect=lambda *a, **k: order.append("wait") or True), \
             patch("wayfinder.core.injector.subprocess.run",
                   side_effect=lambda *a, **k: order.append(a[0][:2]) or ok):
            _inject_text_xdotool("hello")
        assert order == ["wait", ["xdotool", "type"]]

    def test_wtype_waits_before_keys(self):
        order = []
        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("wayfinder.core.injector._wait_for_modifier_release",
                   side_effect=lambda *a, **k: order.append("wait") or True), \
             patch("wayfinder.core.injector.subprocess.run",
                   side_effect=lambda *a, **k: order.append("keys") or ok), \
             patch("wayfinder.core.injector.time.sleep"):
            from wayfinder.core.injector import _inject_text_wtype
            _inject_text_wtype("hello")
        assert order == ["wait", "keys"]

    def test_ydotool_type_waits_before_keys(self):
        order = []
        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("wayfinder.utils.platform.get_text_injector", return_value="ydotool"), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="/usr/bin/ydotool"), \
             patch("wayfinder.core.injector._get_ydotool_env", return_value={}), \
             patch("wayfinder.core.injector._wait_for_modifier_release",
                   side_effect=lambda *a, **k: order.append("wait") or True), \
             patch("wayfinder.core.injector.subprocess.run",
                   side_effect=lambda *a, **k: order.append("keys") or ok):
            _inject_text_type_linux("hello")
        assert order == ["wait", "keys"]

    def test_ctrl_v_waits_before_keypress(self):
        order = []
        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("wayfinder.core.injector._wait_for_modifier_release",
                   side_effect=lambda *a, **k: order.append("wait") or True), \
             patch("wayfinder.core.injector.subprocess.run",
                   side_effect=lambda *a, **k: order.append("key") or ok):
            _send_ctrl_v_linux("xdotool")
        assert order == ["wait", "key"]

    @pytest.mark.linux_only
    def test_press_enter_waits_before_return_key(self):
        order = []
        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("wayfinder.utils.platform.get_text_injector", return_value="xdotool"), \
             patch("wayfinder.core.injector._wait_for_modifier_release",
                   side_effect=lambda *a, **k: order.append("wait") or True), \
             patch("wayfinder.core.injector.subprocess.run",
                   side_effect=lambda *a, **k: order.append("key") or ok):
            press_enter()
        assert order == ["wait", "key"]


# =============================================================================
# xdotool under XWayland — shift isolation, typography folding, delay floor
# =============================================================================


class TestXdotoolShiftIsolation:
    """Field bug 2026-09-17 (Bazzite/KWin, Konsole): a normal-case transcript
    was typed as "CaN YOU TELL ME ABOUT HOW HUMANS WORK". xdotool's XTest keys
    cross XWayland's EI bridge and Shift state bled across neighbouring keys.
    Shifted runs are now typed in their own chained command with a settle gap
    on both sides, and typographic punctuation is folded so xdotool never has
    to remap a scratch keycode mid-transcript."""

    def test_segments_split_on_shift_class_transitions(self):
        assert split_shift_segments("Can you") == ["C", "an you"]
        # Consecutive shifted characters stay together; shifted punctuation counts.
        assert split_shift_segments("the JSON, PR?") == ["the ", "JSON", ", ", "PR?"]
        assert split_shift_segments("all lowercase, no shifts.") == ["all lowercase, no shifts."]
        assert split_shift_segments("") == []

    def test_segments_isolate_characters_outside_the_keymap(self):
        # Non-ASCII needs a keymap remap: its own run, gapped from neighbours.
        assert split_shift_segments("café au lait") == ["caf", "é", " au lait"]

    def test_segments_rejoin_to_the_original_text(self):
        text = "Is that a reasonable conclusion? I think so: JSON/PR @ 100% (done)."
        assert "".join(split_shift_segments(text)) == text

    def test_fold_typography(self):
        assert fold_typography_for_typing("it’s “quoted” — fine…") == "it's \"quoted\" - fine..."
        assert fold_typography_for_typing("plain ascii") == "plain ascii"
        assert fold_typography_for_typing("") == ""
        # Untouched: accented letters and emoji still go through xdotool's remap.
        assert fold_typography_for_typing("café 🚀") == "café 🚀"

    def test_build_command_chains_runs_with_gaps(self):
        argv = build_xdotool_type_command("Can you", 2)
        assert argv == [
            "xdotool",
            "type", "--clearmodifiers", "--delay", "2", "--args", "1", "--", "C",
            # A second Shift release after the shifted run (a dropped release
            # left the rest of a dictation shifted: "... BUGS>").
            "sleep", f"{SHIFT_ISOLATION_GAP_S:.3f}", "keyup", "Shift_L", "Shift_R",
            "sleep", f"{SHIFT_ISOLATION_GAP_S:.3f}",
            "type", "--clearmodifiers", "--delay", "2", "--args", "1", "--", "an you",
        ]

    def test_every_shifted_run_is_followed_by_a_shift_release(self):
        argv = build_xdotool_type_command("Don't worry. Just WORRY about bugs.", 4)
        runs = [i for i, a in enumerate(argv) if a == "type"]
        for i in runs:
            seg = argv[i + 7]
            after = argv[i + 8:i + 13]
            if seg[0].isupper() or seg[0] in "?!:\"<>":
                assert after == ["sleep", f"{SHIFT_ISOLATION_GAP_S:.3f}",
                                 "keyup", "Shift_L", "Shift_R"], (seg, after)

    def test_build_command_single_run_has_no_sleep(self):
        argv = build_xdotool_type_command("no shifts here", 12)
        assert argv == ["xdotool", "type", "--clearmodifiers", "--delay", "12",
                        "--args", "1", "--", "no shifts here"]

    def test_inject_folds_typography_before_typing(self):
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher()) as mock_run, \
             patch("time.sleep"):
            _inject_text_xdotool("it’s done — really…", "instant")
        type_cmd = next(c.args[0] for c in mock_run.call_args_list if c.args[0][1] == "type")
        assert "".join(_type_runs(type_cmd)) == "it's done - really..."

    def test_xwayland_raises_instant_delay_to_floor(self, monkeypatch):
        monkeypatch.setattr("wayfinder.core.injector._running_under_xwayland", lambda: True)
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher()) as mock_run, \
             patch("time.sleep"):
            _inject_text_xdotool("hi", "instant")
        type_cmd = next(c.args[0] for c in mock_run.call_args_list if "type" in c.args[0])
        assert type_cmd[type_cmd.index("--delay") + 1] == str(XWAYLAND_MIN_KEY_DELAY_MS)

    def test_xwayland_keeps_a_slower_configured_speed(self, monkeypatch):
        monkeypatch.setattr("wayfinder.core.injector._running_under_xwayland", lambda: True)
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher()) as mock_run, \
             patch("time.sleep"):
            _inject_text_xdotool("hi", "normal")
        type_cmd = next(c.args[0] for c in mock_run.call_args_list if "type" in c.args[0])
        assert type_cmd[type_cmd.index("--delay") + 1] == "12"

    def test_native_x11_keeps_instant_delay(self):
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher()) as mock_run, \
             patch("time.sleep"):
            _inject_text_xdotool("hi", "instant")
        type_cmd = next(c.args[0] for c in mock_run.call_args_list if c.args[0][1] == "type")
        assert type_cmd[type_cmd.index("--delay") + 1] == "2"


class TestRunningUnderXwayland:
    """The probe asks the X server for the XWAYLAND extension; the Flatpak
    forces XDG_SESSION_TYPE=x11, so the environment alone cannot tell."""

    @pytest.fixture(autouse=True)
    def _uncached(self, monkeypatch):
        import wayfinder.core.injector as inj
        monkeypatch.setattr(inj, "_XWAYLAND_RESULT", None)

    def test_no_display_means_not_xwayland(self, monkeypatch):
        monkeypatch.delenv("DISPLAY", raising=False)
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        assert _REAL_XWAYLAND_PROBE() is False

    def test_env_fallback_when_xcb_unavailable(self, monkeypatch):
        import wayfinder.core.injector as inj
        monkeypatch.setattr(inj, "_load_xcb", lambda: None)
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
        assert _REAL_XWAYLAND_PROBE() is True
        # Cached per process.
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        assert _REAL_XWAYLAND_PROBE() is True

    def test_forced_x11_session_disables_env_fallback(self, monkeypatch):
        import wayfinder.core.injector as inj
        monkeypatch.setattr(inj, "_load_xcb", lambda: None)
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        monkeypatch.setenv("XDG_SESSION_TYPE", "x11")   # what the Flatpak manifest forces
        assert _REAL_XWAYLAND_PROBE() is False

    @pytest.mark.parametrize("present", [1, 0])
    def test_extension_query_decides_even_in_a_forced_x11_sandbox(self, monkeypatch, present):
        import ctypes
        import wayfinder.core.injector as inj
        reply = _XcbQueryExtensionReply(present=present)
        lib = MagicMock()
        lib.xcb_connect.return_value = 1
        lib.xcb_connection_has_error.return_value = 0
        lib.xcb_query_extension_reply.return_value = ctypes.pointer(reply)
        libc = MagicMock()
        monkeypatch.setattr(inj, "_load_xcb", lambda: (lib, libc))
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
        assert _REAL_XWAYLAND_PROBE() is bool(present)
        name_len, name = lib.xcb_query_extension.call_args[0][1:]
        assert (name_len, name) == (8, b"XWAYLAND")
        lib.xcb_disconnect.assert_called_once()
        libc.free.assert_called_once()


class TestXdotoolFirstKeyWarmup:
    """Field bug 2026-09-18: XWayland's EI bridge swallows the FIRST synthetic
    key of an injection, so "Yeah, ..." lands as "eah, ...". A no-op Shift_L
    tap with a settle gap is prepended under XWayland so the throwaway press is
    dropped instead of the user's first character."""

    def test_warmup_prepends_noop_key_and_gap(self):
        argv = build_xdotool_type_command("hi", 4, warmup=True)
        assert argv[:9] == [
            "xdotool", "key", "--clearmodifiers", XWAYLAND_WARMUP_KEY,
            "sleep", f"{XWAYLAND_WARMUP_GAP_S:.3f}",
            # The warm-up Shift is released again: if its release were
            # dropped, the whole dictation would be typed shifted.
            "keyup", "Shift_L", "Shift_R",
        ]
        # The real text still follows as a normal type run.
        assert argv[9] == "type"
        assert "".join(_type_runs(argv)) == "hi"

    def test_no_warmup_by_default(self):
        argv = build_xdotool_type_command("hi", 2)
        assert argv[1] == "type"
        assert "key" not in argv

    def test_warmup_key_produces_no_character(self):
        # A lone modifier keysym: pressing/releasing it types nothing.
        assert XWAYLAND_WARMUP_KEY in ("Shift_L", "Shift_R", "Control_L", "Control_R")

    def test_inject_under_xwayland_warms_up(self, monkeypatch):
        monkeypatch.setattr("wayfinder.core.injector._running_under_xwayland", lambda: True)
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher()) as mock_run, \
             patch("time.sleep"):
            _inject_text_xdotool("Yeah", "instant")
        argv = next(c.args[0] for c in mock_run.call_args_list if "type" in c.args[0])
        # Warm-up key + settle precede the text so the swallowed press is the throwaway.
        assert argv[:4] == ["xdotool", "key", "--clearmodifiers", XWAYLAND_WARMUP_KEY]
        assert argv[argv.index(XWAYLAND_WARMUP_KEY) + 1] == "sleep"
        # And the user's leading capital is preserved in the runs.
        assert "".join(_type_runs(argv)) == "Yeah"

    def test_inject_native_x11_has_no_warmup(self):
        # autouse fixture pins XWayland False; native X11 keeps the proven path.
        with patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher()) as mock_run, \
             patch("time.sleep"):
            _inject_text_xdotool("Yeah", "instant")
        type_cmd = next(c.args[0] for c in mock_run.call_args_list if c.args[0][1] == "type")
        assert "key" not in type_cmd
        assert "".join(_type_runs(type_cmd)) == "Yeah"


class TestModifierProbeStaleMask:
    """XWayland can keep a modifier bit in the pointer mask with no key down
    (Alt after Alt+Tab to a Wayland window, measured 2026-09-28); that bit
    must not block dictation. A key actually down still does."""

    ALT_KEYCODE = 64

    class _Ptr:
        def __init__(self, obj):
            self.contents = obj

        def __bool__(self):
            return True

    def _lib(self, mask, keys_down=(), keymap_calls=True):
        from types import SimpleNamespace

        Ptr = self._Ptr
        alt = self.ALT_KEYCODE

        class Lib:
            _wf_keymap = keymap_calls

            def xcb_query_pointer(self, conn, root):
                return None

            def xcb_query_pointer_reply(self, conn, cookie, err):
                return Ptr(SimpleNamespace(mask=mask))

            def xcb_query_keymap(self, conn):
                return None

            def xcb_query_keymap_reply(self, conn, cookie, err):
                keys = bytearray(32)
                for kc in keys_down:
                    keys[kc // 8] |= 1 << (kc % 8)
                return Ptr(SimpleNamespace(keys=bytes(keys)))

            def xcb_get_modifier_mapping(self, conn):
                return None

            def xcb_get_modifier_mapping_reply(self, conn, cookie, err):
                return Ptr(SimpleNamespace(keycodes_per_modifier=2))

            def xcb_get_modifier_mapping_keycodes(self, reply):
                # Shift, Lock, Control, Mod1 (Alt_L=64), Mod2..Mod5; 2 slots each.
                flat = [50, 62, 66, 0, 37, 105, alt, 108] + [0] * 8
                return flat

        return Lib()

    def _probe(self, lib):
        from types import SimpleNamespace
        from wayfinder.core.injector import _ModifierProbe

        return _ModifierProbe(lib, SimpleNamespace(free=lambda p: None), object(), 1)

    def test_stale_alt_bit_with_no_key_down_is_not_held(self):
        assert self._probe(self._lib(mask=0x08)).query() == 0

    def test_alt_really_held_still_blocks(self):
        assert self._probe(self._lib(mask=0x08, keys_down=(self.ALT_KEYCODE,))).query() == 0x08

    def test_without_keymap_calls_the_mask_decides(self):
        assert self._probe(self._lib(mask=0x01, keymap_calls=False)).query() == 0x01


class TestARetiredClipboardPaste:
    """do_inject's explicit clipboard paste (Sol mac r12) asks the dictation's
    cancellation on Linux: before the clipboard and after the modifier wait."""

    @pytest.mark.parametrize("retire_at", ["before", "modifier-wait", None])
    def test_a_retired_clipboard_paste_pastes_nothing(self, retire_at):
        import wayfinder.core.injector as injector
        state = {"retired": retire_at == "before", "clipboard": "theirs"}

        def wait():
            if retire_at == "modifier-wait":
                state["retired"] = True   # Escape, while a modifier was held
            return True

        writes = []

        def write(text, restoring=False):
            writes.append(text)
            state["clipboard"] = text

        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("wayfinder.core.injector._wait_for_modifier_release", side_effect=wait), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="xdotool"), \
             patch("wayfinder.core.injector._clipboard_read_linux", side_effect=lambda: state["clipboard"]), \
             patch("wayfinder.core.injector._clipboard_write_linux", side_effect=write), \
             patch("wayfinder.core.injector.time.sleep"), \
             patch("wayfinder.core.injector.subprocess.run", return_value=ok) as run:
            if retire_at is None:
                injector.inject_text_clipboard_paste("live words", cancelled=lambda: state["retired"])
                assert any("ctrl+v" in call.args[0] for call in run.call_args_list)
                return
            with pytest.raises(injector.InjectionCancelled):
                injector.inject_text_clipboard_paste("retired words", cancelled=lambda: state["retired"])
            assert not any("ctrl+v" in call.args[0] for call in run.call_args_list)
        assert state["clipboard"] == "theirs"      # untouched, or put back
        if retire_at == "before":
            assert writes == []                    # not even for a moment
        assert getattr(injector._injection, "cancelled", None) is None


class TestEveryLinuxKeyToolAsks:
    """Sol mac r12: the check sits right before each key command, so a
    fallback's own waits (wtype failing, ydotool's readiness) let none through."""

    def test_a_key_tool_for_a_retired_dictation_never_runs(self):
        import wayfinder.core.injector as injector
        with patch("wayfinder.core.injector.subprocess.run") as run:
            with injector.cancellable(lambda: True):
                with pytest.raises(injector.InjectionCancelled):
                    injector._run_key_tool(["xdotool", "key", "Return"])
            run.assert_not_called()
            injector._run_key_tool(["xdotool", "key", "Return"])
            run.assert_called_once()

    @pytest.mark.parametrize("retire", [True, False])
    def test_an_enter_fallback_retired_during_its_readiness_sends_nothing(self, retire):
        import wayfinder.core.injector as injector
        state = {"retired": False}
        failed = MagicMock(returncode=1, stdout="", stderr="unsupported")
        ok = MagicMock(returncode=0, stdout="", stderr="")

        def ready():
            state["retired"] = retire   # Escape while ydotool's readiness is checked
            return True, ""

        def run(argv, **_k):
            return failed if argv[0] == "wtype" else ok

        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="wtype"), \
             patch("wayfinder.core.injector._WTYPE_UNSUPPORTED", False), \
             patch("wayfinder.core.injector._note_wtype_failure"), \
             patch("wayfinder.core.injector.check_ydotool_ready", side_effect=ready), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="ydotool"), \
             patch("wayfinder.core.injector._get_ydotool_env", return_value={}), \
             patch("wayfinder.core.injector._check_ydotool_result"), \
             patch("wayfinder.core.injector.subprocess.run", side_effect=run) as runs:
            if retire:
                with pytest.raises(injector.InjectionCancelled):
                    injector.press_enter(cancelled=lambda: state["retired"])
            else:
                injector.press_enter(cancelled=lambda: state["retired"])
        tools = [call.args[0][0] for call in runs.call_args_list]
        assert tools == (["wtype"] if retire else ["wtype", "ydotool"])


class TestLinuxTypingInPieces:
    """Sol mac r13: a typing tool is one process nothing can ask between its
    keys; a reset while it typed let it type the rest. Long text now goes out
    in pieces, each its own run, each asked first."""

    @pytest.fixture(autouse=True)
    def _window_unknown(self, monkeypatch):
        # These count the typing runs; TestTypingStopsWhenTheWindowChanges
        # covers the window question asked between them.
        monkeypatch.setattr("wayfinder.core.injector.get_active_window", lambda: None)

    def test_pieces_put_the_text_back_together(self):
        import wayfinder.core.injector as injector
        text = "one two three four five six seven eight nine ten " * 8 + "end\r\nnext"
        pieces = injector.typing_chunks(text, lambda p: len(p) * 0.025)   # 20 characters each
        assert "".join(pieces) == text and len(pieces) > 5
        assert all(len(p) <= 20 for p in pieces)
        assert all(p.endswith(" ") for p in pieces[:-2])   # cut after a space
        assert injector.typing_chunks("short", lambda p: len(p) * 0.005) == ["short"]
        assert injector.typing_chunks("", lambda p: 1.0) == []
        crlf_text = "x" * 15 + "\r\n" + "y" * 20
        crlf = injector.typing_chunks(crlf_text, lambda p: len(p) * 0.5 / 16)   # 16 a piece
        assert "".join(crlf) == crlf_text
        assert not any(p.endswith("\r") for p in crlf)     # one Enter, not two
        # A character over the budget alone still goes out, one at a time.
        assert injector.typing_chunks("abc", lambda p: len(p) * 2.0) == ["a", "b", "c"]

    def test_the_schedule_counts_every_sleep(self):
        # Sol mac r14: an alternating "aA" piece slept 1.8 s between its keys.
        # Review finding 4: the warm-up `key` tap and both Shift-release
        # `keyup` sweeps also cost xdotool's own 12ms-per-key default, which
        # the estimator used to skip entirely.
        import wayfinder.core.injector as injector
        argv = injector.build_xdotool_type_command("aB", 10, warmup=True)
        # warm-up key press, warm-up gap, the release sweep after it,
        # "a", the gap before "B", "B", the gap before the final sweep,
        # the final release sweep (two keys).
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(
            0.013 + 0.020 + 0.026 + 0.011 + 0.012 + 0.011 + 0.012 + 0.026)

    @pytest.mark.parametrize("text", ["aA" * 300, "Hello World. " * 40, "x" * 600])
    @pytest.mark.parametrize("speed", ["instant", "fast", "normal", "slow", "very_slow"])
    def test_no_xdotool_piece_is_scheduled_past_the_budget(self, text, speed):
        import wayfinder.core.injector as injector
        delay = injector.TYPING_SPEEDS[speed][0]
        for warmup in (False, True):
            def seconds(piece):
                return injector.xdotool_scheduled_seconds(
                    injector.build_xdotool_type_command(piece, delay, warmup=warmup))
            pieces = injector.typing_chunks(text, seconds)
            assert "".join(pieces) == text
            assert all(seconds(p) <= injector.TYPING_CHUNK_S for p in pieces)

    def test_very_slow_ydotool_pieces_stay_within_the_budget(self, monkeypatch):
        # Sol mac r14: a 16-character floor made a very slow piece 2.4 s.
        # Review finding 7: this must force ydotool selection explicitly — on
        # a host that also has xdotool, get_text_injector() would prefer it,
        # silently exercising the WRONG budget math (xdotool's, not
        # ydotool's key_delay+key_hold) and this test would pass for the
        # wrong reason, or fail, depending on what happens to be installed.
        import wayfinder.core.injector as injector
        delay, hold = injector.TYPING_SPEEDS["very_slow"]
        runs, bins = [], []
        ok = MagicMock(returncode=0, stdout="", stderr="")

        def record(argv, **_k):
            bins.append(argv[0])
            if argv[1:2] == ["type"]:
                runs.append(argv[-1])
            return ok

        monkeypatch.setattr("wayfinder.utils.platform.get_text_injector", lambda: "ydotool")
        with patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="ydotool"), \
             patch("wayfinder.core.injector._get_ydotool_env", return_value={}), \
             patch("wayfinder.core.injector._require_modifier_release"), \
             patch("wayfinder.core.injector._check_ydotool_result"), \
             patch("wayfinder.core.injector.subprocess.run", side_effect=record):
            injector._inject_text_type_linux("slow and steady words", "very_slow")
        assert "".join(runs) == "slow and steady words"
        # The executable actually run was ydotool, not xdotool.
        assert bins and all(b == "ydotool" for b in bins)
        assert all(len(p) * (delay + hold) / 1000 <= injector.TYPING_CHUNK_S for p in runs)


    def test_wtype_types_a_dash_as_text(self):
        # Sol mac r14: wtype read a piece starting with "-" as its options.
        import wayfinder.core.injector as injector
        argvs = []
        ok = MagicMock(returncode=0, stdout="", stderr="")
        text = "-" + "x" * 499 + "-n --" + " y" * 200
        with patch("wayfinder.core.injector._require_modifier_release"), \
             patch("wayfinder.core.injector._wtype_first_injection", False), \
             patch("wayfinder.core.injector.subprocess.run",
                   side_effect=lambda argv, **_k: argvs.append(argv) or ok):
            injector._inject_text_wtype(text)
            injector._inject_text_wtype("-")
        assert len(argvs) > 2 and any(a[-1].startswith("-") for a in argvs[1:-1])
        assert all(a[:2] == ["wtype", "--"] and len(a) == 3 for a in argvs)
        assert "".join(a[-1] for a in argvs[:-1]) == text

    @pytest.mark.parametrize("tool", ["xdotool", "wtype", "ydotool"])
    def test_a_reset_mid_typing_stops_at_the_next_piece(self, tool):
        import wayfinder.core.injector as injector
        state = {"retired": False}
        ok = MagicMock(returncode=0, stdout="", stderr="")

        def run(argv, **_k):
            state["retired"] = True     # Escape while the first piece types
            return ok

        text = "word " * 200
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector._running_under_xwayland", return_value=False), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="ydotool"), \
             patch("wayfinder.core.injector._get_ydotool_env", return_value={}), \
             patch("wayfinder.core.injector._wtype_first_injection", False), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="ydotool"), \
             patch("wayfinder.core.injector._check_ydotool_result"), \
             patch("wayfinder.core.injector.time.sleep"), \
             patch("wayfinder.core.injector.subprocess.run", side_effect=run) as runs:
            typing = {"xdotool": lambda: injector._inject_text_xdotool(text),
                      "wtype": lambda: injector._inject_text_wtype(text),
                      "ydotool": lambda: injector._inject_text_type_linux(text)}[tool]
            with injector.cancellable(lambda: state["retired"]):
                with pytest.raises(injector.InjectionCancelled):
                    typing()
            assert runs.call_count == 1
            state["retired"] = False
            runs.reset_mock()
            runs.side_effect = lambda argv, **_k: ok
            with injector.cancellable(lambda: state["retired"]):
                typing()
            typed = "".join(call.args[0][-1] for call in runs.call_args_list)
            assert runs.call_count > 1 and typed.replace(" ", "") == text.replace(" ", "")

    @pytest.mark.parametrize("failure", ["exit", "timeout", "oserror"])
    @pytest.mark.parametrize("tool", ["xdotool", "wtype", "ydotool"])
    def test_a_later_piece_failing_is_uncertain_and_never_falls_back(self, tool, failure):
        # Part of the text landed: ydotool or a game-mode paste would type it
        # all again, a timed-out ydotool piece too (Sol mac r14).
        import wayfinder.core.injector as injector
        runs = []
        ok = MagicMock(returncode=0, stdout="", stderr="")
        failed = MagicMock(returncode=1, stdout="", stderr="gone")

        def run(argv, **_k):
            runs.append(argv[0])
            if len(runs) == 1:
                return ok
            if failure == "timeout":
                raise subprocess.TimeoutExpired(argv, 120)
            if failure == "oserror":
                raise OSError(7, "Argument list too long")
            return failed

        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value=tool), \
             patch("wayfinder.core.injector._WTYPE_UNSUPPORTED", False), \
             patch("wayfinder.core.injector._wtype_first_injection", False), \
             patch("wayfinder.core.injector._running_under_xwayland", return_value=False), \
             patch("wayfinder.core.injector._note_wtype_failure") as noted, \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="ydotool"), \
             patch("wayfinder.core.injector._get_ydotool_env", return_value={}), \
             patch("wayfinder.core.injector.inject_text_clipboard_paste") as pasted, \
             patch("wayfinder.core.injector.time.sleep"), \
             patch("wayfinder.core.injector.subprocess.run", side_effect=run):
            with pytest.raises(injector.InjectionError) as caught:
                injector.inject_text("word " * 200, game_mode=True, paste_fallback=True)
        assert caught.value.uncertain_delivery is True
        assert "word" not in str(caught.value)              # never the dictated text
        assert failure != "timeout" or "timed out" in str(caught.value)
        assert set(runs) == {tool} and len(runs) == 2
        noted.assert_not_called()
        pasted.assert_not_called()

    def test_game_chat_typing_stops_at_the_next_piece(self, monkeypatch):
        import wayfinder.core.injector as injector
        from wayfinder.core import linux_game_chat as gc
        state, runs = {"retired": False}, []
        ok = MagicMock(returncode=0, stdout="", stderr="")

        def run(argv, **_k):
            runs.append(argv)
            state["retired"] = True
            return ok

        monkeypatch.setattr(injector, "_require_modifier_release", lambda *_a: None)
        monkeypatch.setattr(injector, "_running_under_xwayland", lambda: False)
        monkeypatch.setattr(gc, "_portal", lambda: None)
        monkeypatch.setattr(gc.subprocess, "run", run)
        with injector.cancellable(lambda: state["retired"]):
            with pytest.raises(injector.InjectionCancelled):
                gc.type_text("gg " * 100)
        assert len(runs) == 1


    def test_game_chat_later_piece_timing_out_is_uncertain(self, monkeypatch):
        import wayfinder.core.injector as injector
        from wayfinder.core import linux_game_chat as gc
        runs = []
        ok = MagicMock(returncode=0, stdout="", stderr="")

        def run(argv, **_k):
            runs.append(argv)
            if len(runs) > 1:
                raise subprocess.TimeoutExpired(argv, 10)
            return ok

        monkeypatch.setattr(injector, "_require_modifier_release", lambda *_a: None)
        monkeypatch.setattr(injector, "_running_under_xwayland", lambda: False)
        monkeypatch.setattr(gc, "_portal", lambda: None)
        monkeypatch.setattr(gc.subprocess, "run", run)
        with pytest.raises(injector.InjectionError) as caught:
            gc.type_text("gg " * 100)
        assert caught.value.uncertain_delivery is True and len(runs) == 2


def _xdotool_commands(argv):
    """Split a real xdotool argv (everything after the leading "xdotool")
    into (command_word, following_tokens) pairs, cut at each sleep/type/
    key/keyup/keydown boundary found by scanning the whole list up front.
    A structurally different first step than xdotool_scheduled_seconds's
    own single running index, so the oracle built on it below cannot
    retrace that loop and inherit the same mistake (code review finding
    4b: the previous "independent" model was a byte-for-byte copy of the
    estimator's parser).

    Finding 6 (Sol mac r17): the boundary scan used to match a command word
    anywhere in the list, including a dictated "type", "sleep" or "key"
    sitting in a `type` command's own text argument — the one token that
    always follows a "--" terminator (build_xdotool_type_command never
    emits `type`'s text any other way). That token is data, never a new
    command, so it is skipped here regardless of its value."""
    words = argv[1:]
    starts = []
    data_next = False
    for i, w in enumerate(words):
        if data_next:
            data_next = False
            continue
        if w in ("sleep", "type", "key", "keyup", "keydown"):
            starts.append(i)
        elif w == "--":
            data_next = True   # the very next token is an argument value
    ends = starts[1:] + [len(words)]
    return [(words[s], words[s + 1:e]) for s, e in zip(starts, ends)]


_INDEPENDENT_XDOTOOL_DEFAULT_MS = 12  # xdotool's own default, read from
                                      # cmd_key.c / cmd_type.c, kept as a
                                      # separate name from the estimator's
                                      # private constant on purpose.


def _independent_xdotool_seconds(argv) -> float:
    """A second reading of xdotool's documented defaults — (--delay or the
    12ms default) + 1ms per key or character; ``sleep`` costs its literal
    argument — derived without reusing xdotool_scheduled_seconds's parsing
    loop: commands are cut out first (_xdotool_commands) and each is costed
    by indexing/slicing the already-isolated token list, not by an
    incrementing index walked branch-by-branch like the estimator's."""
    total = 0.0
    for command, rest in _xdotool_commands(argv):
        if command == "sleep":
            total += float(rest[0])
        elif command == "type":
            # The typed text is always the command's LAST token — either
            # the bare argument, or whatever follows a "--" terminator —
            # since nothing xdotool accepts for `type` can follow it.
            text = rest[-1]
            delay = (int(rest[rest.index("--delay") + 1]) if "--delay" in rest
                      else _INDEPENDENT_XDOTOOL_DEFAULT_MS)
            total += len(text) * (delay + 1) / 1000
        else:  # key / keyup / keydown
            delay = (int(rest[rest.index("--delay") + 1]) if "--delay" in rest
                      else _INDEPENDENT_XDOTOOL_DEFAULT_MS)
            # Every token that is neither a "--flag" nor the value sitting
            # right after "--delay" is a key (a "+"-joined chord counts
            # every member it names).
            keys = [tok for pos, tok in enumerate(rest)
                    if not tok.startswith("--")
                    and not (pos and rest[pos - 1] == "--delay")]
            total += sum(tok.count("+") + 1 for tok in keys) * (delay + 1) / 1000
    return total


class TestTypingStopsWhenTheWindowChanges:
    """The rest of a long text was typed into whatever window the user
    switched to while it was still going out."""

    STOPPED = ("Typing stopped because you switched windows. "
               "The full text is on the Dictate tab.")

    def _type(self, monkeypatch, tool, windows):
        """Type a long text; *windows* are the answers to "which window?".
        Returns the pieces typed, the error (or None) and the whole text."""
        import wayfinder.core.injector as injector

        text = "word " * 400
        answers = iter(windows)
        typed = []

        def run(argv, **_k):
            typed.append(argv[-1])
            return MagicMock(returncode=0, stdout="", stderr="")

        for name, value in {
            "sys.platform": "linux",
            "get_active_window": lambda: next(answers, windows[-1]),
            "_require_modifier_release": lambda: None,
            "_running_under_xwayland": lambda: False,
            "check_ydotool_ready": lambda: (True, ""),
            "_get_ydotool_binary": lambda: "ydotool",
            "_get_ydotool_env": lambda: {},
            "_wtype_first_injection": False,
            "_WTYPE_UNSUPPORTED": False,
            "_run_key_tool": run,
            "inject_text_clipboard_paste": lambda *_a, **_k: pytest.fail("pasted it again"),
        }.items():
            monkeypatch.setattr(f"wayfinder.core.injector.{name}", value)
        monkeypatch.setattr("wayfinder.utils.platform.get_text_injector", lambda: tool)
        error = None
        try:
            injector.inject_text(text, game_mode=True, paste_fallback=True)
        except injector.InjectionError as exc:
            error = exc
        return typed, error, text.strip()

    @pytest.mark.parametrize("tool", ["xdotool", "wtype", "ydotool"])
    def test_a_switch_after_the_second_piece_stops_the_third(self, monkeypatch, tool):
        typed, error, _text = self._type(monkeypatch, tool, ["111", "111", "222"])
        assert len(typed) == 2
        assert str(error) == self.STOPPED and error.uncertain_delivery
        # The user reads this sentence, not the generic "Couldn't type the text".
        wayfinder_main = pytest.importorskip("wayfinder_main")
        assert wayfinder_main.WayfinderApp._error_guidance(
            None, f"Injection: {error}") == self.STOPPED

    @pytest.mark.parametrize("windows", [["111"], [None], ["0"], [None, "222"],
                                         ["111", None], ["111", "0", "111"]])
    @pytest.mark.parametrize("tool", ["xdotool", "wtype", "ydotool"])
    def test_the_same_or_an_unknown_window_gets_all_of_it(self, monkeypatch, tool, windows):
        typed, error, text = self._type(monkeypatch, tool, windows)
        assert error is None and len(typed) > 2
        assert "".join(typed).replace(" ", "") == text.replace(" ", "")


class TestXdotoolScheduledSecondsKeyCommands:
    """code review finding 4: key/keyup/keydown delays were omitted
    entirely from the estimator, so the warm-up tap and the Shift-release
    sweeps build_xdotool_type_command emits were free. Hand-written argv,
    hand-computed expected seconds — never calling the estimator to check
    the estimator."""

    def test_single_key_no_delay_uses_xdotools_12ms_default(self):
        import wayfinder.core.injector as injector
        argv = ["xdotool", "key", "--clearmodifiers", "Shift_L"]
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(0.013)

    def test_keyup_sweep_two_keys_no_delay(self):
        import wayfinder.core.injector as injector
        argv = ["xdotool", "keyup", "Shift_L", "Shift_R"]
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(0.026)

    def test_key_with_explicit_delay_and_a_chorded_sequence(self):
        # "shift+a" is two keys, "b" is one: 3 keys at (50+1)ms each.
        import wayfinder.core.injector as injector
        argv = ["xdotool", "key", "--delay", "50", "shift+a", "b"]
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(0.153)

    def test_keydown_single_key_zero_delay(self):
        import wayfinder.core.injector as injector
        argv = ["xdotool", "keydown", "--delay", "0", "Return"]
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(0.001)

    def test_type_without_delay_uses_xdotools_12ms_default(self):
        import wayfinder.core.injector as injector
        argv = ["xdotool", "type", "--", "hello"]
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(0.065)

    def test_each_commands_delay_is_scoped_to_itself(self):
        # The `key` command gets no --delay (xdotool's 12ms default applies
        # to it alone); `type`'s own 4ms --delay never leaks into `key`.
        import wayfinder.core.injector as injector
        argv = ["xdotool",
                "sleep", "0.5",
                "key", "Return",
                "type", "--delay", "4", "--", "hi"]
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(
            0.5 + 0.013 + 2 * 0.005)


class TestXdotoolPieceBudgetIndependentModel:
    """code review finding 4b: a piece built by typing_chunks using the real
    estimator must also respect the budget under an INDEPENDENTLY DERIVED
    model — not a second copy of xdotool_scheduled_seconds's own parsing
    loop — otherwise a shared mistake in the estimator and its "independent"
    check would agree with each other and hide the regression (e.g. 'aA' *
    300 at the XWayland 4ms floor with warm-up was once estimated at 0.485s
    while its key delays alone really cost 0.740s). The first few tests
    below hand-compute the expected schedule straight from xdotool's own
    documented defaults for a handful of representative pieces; the rest
    cost every piece with _independent_xdotool_seconds, which reads argv
    differently from the estimator (see its docstring above)."""

    # -- representative pieces, hand-computed against xdotool's own
    # documented defaults (cmd_key.c / cmd_type.c: (--delay or 12ms) + 1ms
    # per key or character; cmd_sleep: the literal argument) --------------

    def test_plain_lowercase_no_warmup_no_shift(self):
        import wayfinder.core.injector as injector
        argv = injector.build_xdotool_type_command("hello", 12)
        # one plain `type` run: 5 chars x (12+1)ms
        expected = 5 * 0.013
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(expected)
        assert _independent_xdotool_seconds(argv) == pytest.approx(expected)

    def test_alternating_case_without_warmup(self):
        import wayfinder.core.injector as injector
        argv = injector.build_xdotool_type_command("aA", 10)
        # "a" (plain, 1 char x (10+1)ms) + settle gap before "A"; "A"
        # (shift, 1 char x (10+1)ms) + settle gap; the Shift-release sweep
        # after it (2 keys x xdotool's own 12ms default — this run's
        # --delay 10 only ever reaches the `type` commands):
        expected = 0.011 + 0.012 + 0.011 + 0.012 + 0.026
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(expected)
        assert _independent_xdotool_seconds(argv) == pytest.approx(expected)

    def test_word_with_a_shift_sweep(self):
        import wayfinder.core.injector as injector
        argv = injector.build_xdotool_type_command("Hi there", 12)
        # "H" (shift, 1 char x 13ms) + its release sweep (2 keys x 13ms) +
        # settle gap; "i there" (plain, 7 chars x 13ms) + its own leading
        # settle gap:
        expected = 0.013 + 0.012 + 0.026 + 0.012 + 7 * 0.013
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(expected)
        assert _independent_xdotool_seconds(argv) == pytest.approx(expected)

    def test_warmup_adds_its_own_key_and_sweep_before_the_text(self):
        import wayfinder.core.injector as injector
        argv = injector.build_xdotool_type_command("hi", 4, warmup=True)
        # warm-up key (1 key x 13ms) + its settle gap (20ms) + its own
        # release sweep (2 keys x 13ms); "hi" typed plain at --delay 4:
        # 2 chars x (4+1)ms
        expected = 0.013 + 0.020 + 0.026 + 2 * 0.005
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(expected)
        assert _independent_xdotool_seconds(argv) == pytest.approx(expected)

    def test_explicit_delay_overrides_the_default(self):
        import wayfinder.core.injector as injector
        argv = injector.build_xdotool_type_command("abc", 50)
        # one plain run, --delay 50: 3 chars x (50+1)ms
        expected = 3 * 0.051
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(expected)
        assert _independent_xdotool_seconds(argv) == pytest.approx(expected)

    def test_key_command_with_a_chorded_sequence(self):
        # build_xdotool_type_command never emits a "+"-joined chord itself
        # (its warm-up/release keys are always single), but
        # xdotool_scheduled_seconds must still cost one correctly, so this
        # is a hand-built argv rather than one from the app's own builder.
        import wayfinder.core.injector as injector
        argv = ["xdotool", "key", "--delay", "20", "shift+a", "b"]
        # chord "shift+a" (2 keys) + "b" (1 key) = 3 keys x (20+1)ms
        expected = 3 * 0.021
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(expected)
        assert _independent_xdotool_seconds(argv) == pytest.approx(expected)

    # -- Finding 6 (Sol mac r17): dictating one of the oracle's own boundary
    # words must not be mistaken for a second command. Each is typed plain
    # (lowercase, no Shift segment), so build_xdotool_type_command emits one
    # `type` run and nothing else; the only correct accounting is that run's
    # own char count at its own --delay. -------------------------------

    def test_a_dictated_type_is_data_not_a_command_boundary(self):
        import wayfinder.core.injector as injector
        argv = injector.build_xdotool_type_command("type", 12)
        # one plain `type` run: 4 chars x (12+1)ms. The old oracle matched
        # the typed word "type" itself as a second `type` command with no
        # text argument left, and raised IndexError reading it.
        expected = 4 * 0.013
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(expected)
        assert _independent_xdotool_seconds(argv) == pytest.approx(expected)

    def test_a_dictated_sleep_is_data_not_a_command_boundary(self):
        import wayfinder.core.injector as injector
        argv = injector.build_xdotool_type_command("sleep", 12)
        # one plain `type` run: 5 chars x (12+1)ms. The old oracle matched
        # the typed word "sleep" as a second, argument-less `sleep` command
        # and raised IndexError reading its duration.
        expected = 5 * 0.013
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(expected)
        assert _independent_xdotool_seconds(argv) == pytest.approx(expected)

    def test_a_dictated_key_is_data_not_a_command_boundary(self):
        import wayfinder.core.injector as injector
        argv = injector.build_xdotool_type_command("key", 12)
        # one plain `type` run: 3 chars x (12+1)ms = 0.039s. The old oracle
        # cut the real `type` run short at the "--" before the typed word
        # "key" (costing its "--" token as 2 "chars") and then matched "key"
        # itself as a third, key-less command — 0.026s total instead.
        expected = 3 * 0.013
        assert injector.xdotool_scheduled_seconds(argv) == pytest.approx(expected)
        assert _independent_xdotool_seconds(argv) == pytest.approx(expected)

    # -- every piece typing_chunks actually produces, costed again by the
    # independent oracle rather than the estimator being tested ----------

    @pytest.mark.parametrize("text", [
        "aA" * 300,                                       # worst case: a Shift transition every character
        "Hello World. " * 40,                              # shifted words: a cap after every ". "
        "plain lowercase text with no shifting at all " * 10,  # no Shift transitions at all
    ])
    @pytest.mark.parametrize("speed", list(TYPING_SPEEDS))
    @pytest.mark.parametrize("warmup", [False, True])
    def test_pieces_stay_within_budget_and_rejoin_exactly(self, text, speed, warmup):
        import wayfinder.core.injector as injector
        delay = TYPING_SPEEDS[speed][0]

        def seconds(piece):
            return injector.xdotool_scheduled_seconds(
                injector.build_xdotool_type_command(piece, delay, warmup=warmup))

        pieces = injector.typing_chunks(text, seconds)
        assert "".join(pieces) == text
        for piece in pieces:
            real = _independent_xdotool_seconds(
                injector.build_xdotool_type_command(piece, delay, warmup=warmup))
            assert real <= injector.TYPING_CHUNK_S

    def test_the_xwayland_floor_case_from_the_review(self):
        """'aA' * 300 at the XWayland 4ms floor, with warm-up: the review's
        own numbers (0.485s estimated, 0.740s real) came from exactly this
        combination, and the first piece must stay within TYPING_CHUNK_S."""
        import wayfinder.core.injector as injector
        text = "aA" * 300
        delay = XWAYLAND_MIN_KEY_DELAY_MS

        def seconds(piece):
            return injector.xdotool_scheduled_seconds(
                injector.build_xdotool_type_command(piece, delay, warmup=True))

        pieces = injector.typing_chunks(text, seconds)
        assert "".join(pieces) == text
        first_piece_cost = _independent_xdotool_seconds(
            injector.build_xdotool_type_command(pieces[0], delay, warmup=True))
        assert first_piece_cost <= injector.TYPING_CHUNK_S
        for piece in pieces:
            real = _independent_xdotool_seconds(
                injector.build_xdotool_type_command(piece, delay, warmup=True))
            assert real <= injector.TYPING_CHUNK_S


class TestIsPreTypingRefusal:
    """code review finding 3: the short-list of failures proven to precede
    any delivery, so piece zero may still fall back to another tool."""

    @pytest.mark.parametrize("detail", [
        "wtype: the compositor does not support the virtual keyboard protocol",
        "Wayland connection failed",
        "VIRTUAL KEYBOARD PROTOCOL not supported",
        "ydotool: failed to connect socket: Connection refused",
        "Error: Can't open display: (null)",
        "cannot open display ''",
        "failed to connect to display",
        "failed to connect to compositor",
        "No protocol specified",
        "X connection refused",
    ])
    def test_recognised_refusals(self, detail):
        from wayfinder.core.injector import _is_pre_typing_refusal
        assert _is_pre_typing_refusal(detail) is True

    @pytest.mark.parametrize("detail", [
        "BadWindow (invalid window parameter)",
        "ydotoold backend unavailable (may have latency+delay issues)",  # stays uncertain, not safe
        "",
        "unexpected internal error",
    ])
    def test_unrecognised_failures_are_not_refusals(self, detail):
        from wayfinder.core.injector import _is_pre_typing_refusal
        assert _is_pre_typing_refusal(detail) is False


class TestFirstPieceProvenPreDelivery:
    """code review finding 3: piece zero is NOT exempt. A timeout or an
    unrecognised non-zero exit on the very first piece must be uncertain,
    exactly like any later piece, because the tool run may already have
    typed something before it failed. Only a failure PROVEN to precede any
    delivery (the tool never started, or a recognised pre-typing refusal)
    may still let the documented fallback run."""

    # -- the wrapper itself: only a failure to start is proven -------------

    def test_an_unknown_error_on_piece_zero_is_uncertain(self):
        from wayfinder.core.injector import _piece_of_a_typing
        with pytest.raises(InjectionError) as caught:
            with _piece_of_a_typing(0):
                raise RuntimeError("typed: secret words")
        assert getattr(caught.value, "uncertain_delivery", False) is True
        assert not getattr(caught.value, "proven_pre_delivery", False)
        assert "secret" not in str(caught.value)

    def test_a_tool_that_cannot_start_on_piece_zero_is_proven(self):
        from wayfinder.core.injector import _piece_of_a_typing
        with pytest.raises(InjectionError) as caught:
            with _piece_of_a_typing(0):
                raise PermissionError("xdotool")
        assert getattr(caught.value, "proven_pre_delivery", False) is True
        assert not getattr(caught.value, "uncertain_delivery", False)

    # -- timeouts: always uncertain, even on piece zero, every backend -----

    def test_xdotool_first_piece_timeout_is_uncertain(self):
        def run(argv, **_k):
            raise subprocess.TimeoutExpired(argv, 120)
        with patch("wayfinder.core.injector.subprocess.run", side_effect=run), \
             patch("time.sleep"):
            with pytest.raises(InjectionError) as caught:
                _inject_text_xdotool("hello", "instant")
        assert caught.value.uncertain_delivery is True

    def test_wtype_first_piece_timeout_triggers_no_ydotool_fallback(self):
        import wayfinder.core.injector as injector

        def run(argv, **_k):
            raise subprocess.TimeoutExpired(argv, 120)
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="wtype"), \
             patch("wayfinder.core.injector._WTYPE_UNSUPPORTED", False), \
             patch("wayfinder.core.injector._wtype_first_injection", False), \
             patch("wayfinder.core.injector._note_wtype_failure") as noted, \
             patch("wayfinder.core.injector.check_ydotool_ready") as ready, \
             patch("wayfinder.core.injector.subprocess.run", side_effect=run) as runs:
            with pytest.raises(injector.InjectionError) as caught:
                injector._inject_text_type_linux("hello")
        assert caught.value.uncertain_delivery is True
        assert {c.args[0][0] for c in runs.call_args_list} == {"wtype"}
        noted.assert_not_called()
        ready.assert_not_called()

    def test_ydotool_first_piece_timeout_triggers_no_game_mode_paste(self):
        import wayfinder.core.injector as injector

        def run(argv, **_k):
            raise subprocess.TimeoutExpired(argv, 120)
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="ydotool"), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="ydotool"), \
             patch("wayfinder.core.injector._get_ydotool_env", return_value={}), \
             patch("wayfinder.core.injector.inject_text_clipboard_paste") as pasted, \
             patch("wayfinder.core.injector.subprocess.run", side_effect=run):
            with pytest.raises(injector.InjectionError) as caught:
                injector.inject_text("hello", game_mode=True, paste_fallback=True)
        assert caught.value.uncertain_delivery is True
        pasted.assert_not_called()

    def test_xdotool_first_piece_timeout_triggers_no_game_mode_paste(self):
        import wayfinder.core.injector as injector

        def run(argv, **_k):
            raise subprocess.TimeoutExpired(argv, 120)
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="xdotool"), \
             patch("wayfinder.core.injector._running_under_xwayland", return_value=False), \
             patch("wayfinder.core.injector.inject_text_clipboard_paste") as pasted, \
             patch("wayfinder.core.injector.subprocess.run", side_effect=run):
            with pytest.raises(injector.InjectionError) as caught:
                injector.inject_text("hello", game_mode=True, paste_fallback=True)
        assert caught.value.uncertain_delivery is True
        pasted.assert_not_called()

    def test_game_chat_first_piece_timeout_is_uncertain(self, monkeypatch):
        import wayfinder.core.injector as injector
        from wayfinder.core import linux_game_chat as gc

        def run(argv, **_k):
            raise subprocess.TimeoutExpired(argv, 10)
        monkeypatch.setattr(injector, "_require_modifier_release", lambda *_a: None)
        monkeypatch.setattr(injector, "_running_under_xwayland", lambda: False)
        monkeypatch.setattr(gc, "_portal", lambda: None)
        monkeypatch.setattr(gc.subprocess, "run", run)
        with pytest.raises(injector.InjectionError) as caught:
            gc.type_text("gg " * 100)
        assert caught.value.uncertain_delivery is True

    # -- unrecognised non-zero exits: also always uncertain ----------------

    def test_xdotool_first_piece_unknown_exit_triggers_no_game_mode_paste(self):
        import wayfinder.core.injector as injector
        failure = MagicMock(returncode=1, stdout="", stderr="BadWindow (invalid window parameter)")
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="xdotool"), \
             patch("wayfinder.core.injector._running_under_xwayland", return_value=False), \
             patch("wayfinder.core.injector.inject_text_clipboard_paste") as pasted, \
             patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher(type_result=failure)):
            with pytest.raises(injector.InjectionError) as caught:
                injector.inject_text("hello", game_mode=True, paste_fallback=True)
        assert caught.value.uncertain_delivery is True
        pasted.assert_not_called()

    def test_wtype_first_piece_unknown_exit_triggers_no_ydotool_fallback(self):
        import wayfinder.core.injector as injector
        failure = MagicMock(returncode=1, stdout="", stderr="some other wtype problem")
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="wtype"), \
             patch("wayfinder.core.injector._WTYPE_UNSUPPORTED", False), \
             patch("wayfinder.core.injector._wtype_first_injection", False), \
             patch("wayfinder.core.injector._note_wtype_failure") as noted, \
             patch("wayfinder.core.injector.check_ydotool_ready") as ready, \
             patch("wayfinder.core.injector.subprocess.run", return_value=failure) as runs:
            with pytest.raises(injector.InjectionError) as caught:
                injector._inject_text_type_linux("hello")
        assert caught.value.uncertain_delivery is True
        assert {c.args[0][0] for c in runs.call_args_list} == {"wtype"}
        noted.assert_not_called()
        ready.assert_not_called()

    def test_ydotool_first_piece_unknown_exit_triggers_no_game_mode_paste(self):
        import wayfinder.core.injector as injector
        failed = MagicMock(returncode=1, stdout="", stderr="some other ydotool problem")
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="ydotool"), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="ydotool"), \
             patch("wayfinder.core.injector._get_ydotool_env", return_value={}), \
             patch("wayfinder.core.injector.inject_text_clipboard_paste") as pasted, \
             patch("wayfinder.core.injector.subprocess.run", return_value=failed):
            with pytest.raises(injector.InjectionError) as caught:
                injector.inject_text("hello", game_mode=True, paste_fallback=True)
        assert caught.value.uncertain_delivery is True
        pasted.assert_not_called()

    def test_game_chat_first_piece_unknown_exit_is_uncertain(self, monkeypatch):
        import wayfinder.core.injector as injector
        from wayfinder.core import linux_game_chat as gc
        failed = MagicMock(returncode=1, stdout="", stderr="BadWindow")
        monkeypatch.setattr(injector, "_require_modifier_release", lambda *_a: None)
        monkeypatch.setattr(injector, "_running_under_xwayland", lambda: False)
        monkeypatch.setattr(gc, "_portal", lambda: None)
        monkeypatch.setattr(gc.subprocess, "run", lambda *a, **k: failed)
        with pytest.raises(injector.InjectionError) as caught:
            gc.type_text("gg " * 100)
        assert caught.value.uncertain_delivery is True

    # -- recognised pre-typing refusals: piece zero still falls back -------

    def test_wtype_virtual_keyboard_refusal_falls_back_to_ydotool(self):
        import wayfinder.core.injector as injector
        refusal = MagicMock(
            returncode=1, stdout="",
            stderr="wtype: wl_keyboard: the compositor does not support the "
                   "virtual keyboard protocol")
        ok = MagicMock(returncode=0, stdout="", stderr="")

        def run(argv, **_k):
            return refusal if argv[0] == "wtype" else ok
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="wtype"), \
             patch("wayfinder.core.injector._WTYPE_UNSUPPORTED", False), \
             patch("wayfinder.core.injector._wtype_first_injection", False), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="ydotool"), \
             patch("wayfinder.core.injector._get_ydotool_env", return_value={}), \
             patch("wayfinder.core.injector._check_ydotool_result"), \
             patch("wayfinder.core.injector.subprocess.run", side_effect=run) as runs:
            injector._inject_text_type_linux("hello")   # must not raise
        assert [c.args[0][0] for c in runs.call_args_list] == ["wtype", "ydotool"]

    def test_wtype_display_connection_refusal_falls_back_to_ydotool(self):
        import wayfinder.core.injector as injector
        refusal = MagicMock(returncode=1, stdout="", stderr="failed to connect to display")
        ok = MagicMock(returncode=0, stdout="", stderr="")

        def run(argv, **_k):
            return refusal if argv[0] == "wtype" else ok
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="wtype"), \
             patch("wayfinder.core.injector._WTYPE_UNSUPPORTED", False), \
             patch("wayfinder.core.injector._wtype_first_injection", False), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="ydotool"), \
             patch("wayfinder.core.injector._get_ydotool_env", return_value={}), \
             patch("wayfinder.core.injector._check_ydotool_result"), \
             patch("wayfinder.core.injector.subprocess.run", side_effect=run) as runs:
            injector._inject_text_type_linux("hello")   # must not raise
        assert [c.args[0][0] for c in runs.call_args_list] == ["wtype", "ydotool"]

    def test_wtype_missing_binary_still_falls_back_to_ydotool(self):
        import wayfinder.core.injector as injector
        ok = MagicMock(returncode=0, stdout="", stderr="")

        def run(argv, **_k):
            if argv[0] == "wtype":
                raise FileNotFoundError("wtype")
            return ok
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="wtype"), \
             patch("wayfinder.core.injector._WTYPE_UNSUPPORTED", False), \
             patch("wayfinder.core.injector._wtype_first_injection", False), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="ydotool"), \
             patch("wayfinder.core.injector._get_ydotool_env", return_value={}), \
             patch("wayfinder.core.injector._check_ydotool_result"), \
             patch("wayfinder.core.injector.subprocess.run", side_effect=run) as runs:
            injector._inject_text_type_linux("hello")   # must not raise
        assert [c.args[0][0] for c in runs.call_args_list] == ["wtype", "ydotool"]

    def test_ydotool_socket_refusal_still_triggers_game_mode_paste(self):
        import wayfinder.core.injector as injector
        failed = MagicMock(returncode=1, stdout="",
                           stderr="ydotool: failed to connect socket: Connection refused")
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="ydotool"), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="ydotool"), \
             patch("wayfinder.core.injector._get_ydotool_env", return_value={}), \
             patch("wayfinder.core.injector.inject_text_clipboard_paste") as pasted, \
             patch("wayfinder.core.injector.subprocess.run", return_value=failed):
            injector.inject_text("hello", game_mode=True, paste_fallback=True)   # must not raise
        pasted.assert_called_once_with("hello")

    def test_ydotool_missing_binary_still_triggers_game_mode_paste(self):
        import wayfinder.core.injector as injector
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="ydotool"), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "")), \
             patch("wayfinder.core.injector._get_ydotool_binary", return_value="ydotool"), \
             patch("wayfinder.core.injector._get_ydotool_env", return_value={}), \
             patch("wayfinder.core.injector.inject_text_clipboard_paste") as pasted, \
             patch("wayfinder.core.injector.subprocess.run",
                   side_effect=FileNotFoundError("ydotool")):
            injector.inject_text("hello", game_mode=True, paste_fallback=True)   # must not raise
        pasted.assert_called_once_with("hello")

    def test_xdotool_display_refused_still_triggers_game_mode_paste(self):
        import wayfinder.core.injector as injector
        failure = MagicMock(returncode=1, stdout="", stderr="X connection refused")
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="xdotool"), \
             patch("wayfinder.core.injector._running_under_xwayland", return_value=False), \
             patch("wayfinder.core.injector.inject_text_clipboard_paste") as pasted, \
             patch("wayfinder.core.injector.subprocess.run",
                   side_effect=_xdotool_dispatcher(type_result=failure)):
            injector.inject_text("hello", game_mode=True, paste_fallback=True)   # must not raise
        pasted.assert_called_once_with("hello")

    def test_xdotool_missing_binary_still_triggers_game_mode_paste(self):
        import wayfinder.core.injector as injector
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="xdotool"), \
             patch("wayfinder.core.injector._running_under_xwayland", return_value=False), \
             patch("wayfinder.core.injector.inject_text_clipboard_paste") as pasted, \
             patch("wayfinder.core.injector.subprocess.run",
                   side_effect=FileNotFoundError("xdotool")):
            injector.inject_text("hello", game_mode=True, paste_fallback=True)   # must not raise
        pasted.assert_called_once_with("hello")

    def test_game_chat_missing_binary_is_not_uncertain(self, monkeypatch):
        import wayfinder.core.injector as injector
        from wayfinder.core import linux_game_chat as gc

        def run(*a, **k):
            raise FileNotFoundError("xdotool")
        monkeypatch.setattr(injector, "_require_modifier_release", lambda *_a: None)
        monkeypatch.setattr(injector, "_running_under_xwayland", lambda: False)
        monkeypatch.setattr(gc, "_portal", lambda: None)
        monkeypatch.setattr(gc.subprocess, "run", run)
        with pytest.raises(injector.InjectionError) as caught:
            gc.type_text("hello")
        assert getattr(caught.value, "uncertain_delivery", False) is False

    def test_game_chat_display_refused_is_not_uncertain(self, monkeypatch):
        import wayfinder.core.injector as injector
        from wayfinder.core import linux_game_chat as gc
        failed = MagicMock(returncode=1, stdout="", stderr="X connection refused")
        monkeypatch.setattr(injector, "_require_modifier_release", lambda *_a: None)
        monkeypatch.setattr(injector, "_running_under_xwayland", lambda: False)
        monkeypatch.setattr(gc, "_portal", lambda: None)
        monkeypatch.setattr(gc.subprocess, "run", lambda *a, **k: failed)
        with pytest.raises(injector.InjectionError) as caught:
            gc.type_text("hello")
        assert getattr(caught.value, "uncertain_delivery", False) is False


class TestLinuxClipboardWritersAsk:
    """Sol mac r13: a clipboard writer failing or timing out while the
    dictation was retired let the next writer write the retired text."""

    @pytest.mark.parametrize("retire", [True, False])
    def test_the_next_writer_asks_after_one_failed(self, retire):
        import wayfinder.core.injector as injector
        state, runs = {"retired": False}, []
        failed = MagicMock(returncode=1, stdout=b"", stderr=b"no display")
        ok = MagicMock(returncode=0, stdout=b"", stderr=b"")

        def run(argv, **_k):
            runs.append(argv[0])
            if argv[0] == "wl-copy":
                state["retired"] = retire
                return failed
            return ok

        with patch("wayfinder.core.injector.shutil.which", return_value="/usr/bin/x"), \
             patch("wayfinder.core.injector.subprocess.run", side_effect=run):
            with injector.cancellable(lambda: state["retired"]):
                if retire:
                    with pytest.raises(injector.InjectionCancelled):
                        injector._clipboard_write_linux("retired words")
                else:
                    injector._clipboard_write_linux("live words")
                injector._clipboard_write_linux("theirs", restoring=True)   # never refused
        assert runs == (["wl-copy", "wl-copy", "xclip"] if retire
                        else ["wl-copy", "xclip", "wl-copy", "xclip"])

    def test_a_retired_paste_puts_the_clipboard_back_through_the_writers(self):
        import wayfinder.core.injector as injector
        state = {"clipboard": "theirs", "retired": False}
        ok = MagicMock(returncode=0, stdout="", stderr="")

        def run(argv, **kwargs):
            if argv[0] == "wl-copy":
                state["clipboard"] = kwargs["input"].decode()
                state["retired"] = True              # Escape during the settle
            return ok

        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="xdotool"), \
             patch("wayfinder.core.injector._clipboard_read_linux",
                   side_effect=lambda: state["clipboard"]), \
             patch("wayfinder.core.injector.shutil.which", return_value="/usr/bin/x"), \
             patch("wayfinder.core.injector.time.sleep"), \
             patch("wayfinder.core.injector.subprocess.run", side_effect=run) as runs:
            with pytest.raises(injector.InjectionCancelled):
                injector.inject_text_clipboard_paste("retired words",
                                                     cancelled=lambda: state["retired"])
        assert state["clipboard"] == "theirs"
        assert not any("ctrl+v" in call.args[0] for call in runs.call_args_list)


class TestLinuxFallbacksLetACancellationThrough:
    """Sol mac r13: the fallback handlers took InjectionCancelled for an
    ordinary failure: wtype's checked ydotool's readiness (and marked wtype
    unsupported), game mode's pasted."""

    def test_a_cancelled_wtype_typing_tries_no_ydotool(self):
        import wayfinder.core.injector as injector
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="wtype"), \
             patch("wayfinder.core.injector._WTYPE_UNSUPPORTED", False), \
             patch("wayfinder.core.injector._wtype_first_injection", False), \
             patch("wayfinder.core.injector._note_wtype_failure") as noted, \
             patch("wayfinder.core.injector.check_ydotool_ready") as ready, \
             patch("wayfinder.core.injector.inject_text_clipboard_paste") as pasted, \
             patch("wayfinder.core.injector.subprocess.run") as runs:
            with pytest.raises(injector.InjectionCancelled):
                injector.inject_text("retired words", game_mode=True, paste_fallback=True,
                                     cancelled=lambda: True)
        runs.assert_not_called()
        ready.assert_not_called()
        noted.assert_not_called()
        pasted.assert_not_called()

    def test_a_cancelled_xdotool_typing_pastes_nothing_in_game_mode(self):
        import wayfinder.core.injector as injector
        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector.sys.platform", "linux"), \
             patch("wayfinder.utils.platform.get_text_injector", return_value="xdotool"), \
             patch("wayfinder.core.injector._running_under_xwayland", return_value=False), \
             patch("wayfinder.core.injector._clipboard_read_linux") as read, \
             patch("wayfinder.core.injector.inject_text_clipboard_paste") as pasted, \
             patch("wayfinder.core.injector.subprocess.run") as runs:
            with pytest.raises(injector.InjectionCancelled):
                injector.inject_text("retired words", game_mode=True, paste_fallback=True,
                                     cancelled=lambda: True)
        runs.assert_not_called()
        pasted.assert_not_called()
        read.assert_not_called()

    def test_a_cancelled_windowactivate_types_nothing(self):
        import wayfinder.core.injector as injector
        state = {"retired": False}
        calls = []
        active = MagicMock(returncode=0, stdout="111\n", stderr="")

        def run(argv, **_k):
            calls.append(argv[1])
            return active

        def activate(argv, **_k):
            state["retired"] = True
            raise injector.InjectionCancelled("the dictation was retired: nothing injected")

        with patch("wayfinder.core.injector._wait_for_modifier_release", return_value=True), \
             patch("wayfinder.core.injector._running_under_xwayland", return_value=False), \
             patch("wayfinder.core.injector._run_key_tool", side_effect=activate) as keys, \
             patch("wayfinder.core.injector.subprocess.run", side_effect=run):
            with pytest.raises(injector.InjectionCancelled):
                injector._inject_text_xdotool("retired words", target_window="222")
        assert keys.call_count == 1 and calls == ["getactivewindow"]


class TestLettersOnSpareKeys:
    """2026-12-27, real X11: xdotool lends every letter the layout lacks the same
    key in turn, and a busy app read it too late ("bis spter")."""

    @pytest.fixture
    def server(self, monkeypatch):
        """An X server: keys 8 to 12, the last three with nothing on them."""
        from types import ModuleType, SimpleNamespace

        import wayfinder.core.injector as injector
        keys = {8: [0x61, 0x41], 9: [0xFC, 0xDC], 10: [0, 0], 11: [0, 0], 12: [0, 0]}
        typed = []

        class Display:
            display = SimpleNamespace(info=SimpleNamespace(min_keycode=8, max_keycode=12))

            def get_keyboard_mapping(self, first, count):
                return [keys[first + i] for i in range(count)]

            def change_keyboard_mapping(self, first, rows):
                keys[first] = list(rows[0])

            def sync(self):
                pass

            close = sync

        xlib = ModuleType("Xlib")
        xlib.display = ModuleType("Xlib.display")
        xlib.display.Display = Display
        monkeypatch.setitem(sys.modules, "Xlib", xlib)
        monkeypatch.setitem(sys.modules, "Xlib.display", xlib.display)
        state = SimpleNamespace(keys=keys, typed=typed, free=set(), xwayland=False,
                                mod=injector, timers=[])

        class Timer:
            def __init__(self, delay, clear):
                assert delay >= 3   # a busy app looked a key up 1.4 s late
                self.fire = clear

            def start(self):
                state.timers.append(self)

        def type_it(_cmd, **_kwargs):
            typed.append({s for key in keys.values() for s in key})
            state.free = {code for code, key in keys.items() if not any(key)}
            return MagicMock(returncode=0)

        monkeypatch.setattr(injector, "_running_under_xwayland", lambda: state.xwayland)
        monkeypatch.setattr(injector, "_require_modifier_release", lambda: None)
        monkeypatch.setattr(injector.time, "sleep", lambda _s: None)
        monkeypatch.setattr(injector, "_run_key_tool", type_it)
        monkeypatch.setattr(injector.threading, "Timer", Timer)
        monkeypatch.setattr(injector, "_spare_keys_used", {})
        return state

    def test_each_missing_letter_has_its_own_key_while_it_is_typed(self, server):
        before = {k: list(v) for k, v in server.keys.items()}
        server.mod._inject_text_xdotool("Ö, für é")
        assert server.typed and all({0xD6, 0xE9} <= on_keys for on_keys in server.typed)
        assert server.keys != before   # a busy app is still looking them up
        server.timers.pop().fire()
        assert server.keys == before   # and the user's layout is as it was

    def test_the_next_dictation_keeps_its_letters(self, server):
        """The first one's clearing is due while the second is being typed."""
        server.mod._inject_text_xdotool("é")
        with server.mod.letters_on_spare_keys("éü"):
            server.timers.pop().fire()
            assert server.keys[11] == [0xE9, 0xE9]
        server.timers.pop().fire()
        assert server.keys[11] == [0, 0]

    def test_the_next_dictation_takes_over_keys_it_needs(self, server):
        """French, then at once Russian: two keys can be lent, both still French."""
        server.mod._inject_text_xdotool("éè")
        server.mod._inject_text_xdotool("éш")
        assert {0xE9, 0x1000448} <= server.typed[-1] and server.free == {10}
        for timer in server.timers:
            timer.fire()
        assert server.keys[11] == server.keys[12] == [0, 0]

    def test_a_key_the_new_layout_uses_is_left_alone(self, server):
        """US, then a Brazilian layout within the 5 s: its "/" key was wiped."""
        server.mod._inject_text_xdotool("éè")
        server.keys[11] = [0x2F, 0x3F]
        server.mod._inject_text_xdotool("ш")
        assert server.keys[11] == [0x2F, 0x3F]
        for timer in server.timers:
            timer.fire()
        assert server.keys[11] == [0x2F, 0x3F] and server.keys[12] == [0, 0]

    def test_the_keys_are_cleared_when_typing_fails(self, server, monkeypatch):
        monkeypatch.setattr(server.mod, "_run_key_tool",
                            MagicMock(return_value=MagicMock(returncode=1, stderr="no", stdout="")))
        with pytest.raises(InjectionError):
            server.mod._inject_text_xdotool("é")
        server.timers.pop().fire()
        assert server.keys[11] == [0, 0]

    def test_xdotool_keeps_a_spare_key_when_there_are_too_many_letters(self, server):
        server.mod._inject_text_xdotool("éèà")
        assert all(0xE0 not in on_keys and {0xE9, 0xE8} <= on_keys for on_keys in server.typed)
        assert server.free == {10}   # the one xdotool takes: the lowest

    def test_the_layout_is_left_alone_under_xwayland(self, server):
        server.xwayland = True
        server.mod._inject_text_xdotool("é")
        assert server.typed and all(0xE9 not in on_keys for on_keys in server.typed)

    def test_game_chat_types_with_them_too(self, server, monkeypatch):
        from wayfinder.core import linux_game_chat as gc
        monkeypatch.setattr(gc, "_xdotool", lambda *_a, **_k: server.typed.append(
            {s for key in server.keys.values() for s in key}))
        gc.type_text("é")
        assert server.typed and all(0xE9 in on_keys for on_keys in server.typed)


class TestLinuxPasteClipboard:
    """2026-12-27, real X11: the paste waited 5 s for xclip and gave up, and
    with no clipboard tool installed there was no paste at all."""

    @pytest.fixture
    def paste(self, monkeypatch):
        from types import SimpleNamespace

        import wayfinder.core.injector as injector
        import wayfinder.utils.platform as host
        state = SimpleNamespace(board="theirs", keys=[], tool="xdotool", tools=set(), mod=injector)

        def restore(pasted, previous):
            if state.board == pasted:
                state.board = previous

        monkeypatch.setattr(injector.sys, "platform", "linux")
        monkeypatch.setattr(injector.time, "sleep", lambda _s: None)
        monkeypatch.setattr(injector, "_PORTAL_CLIPBOARD_WRITE",
                            lambda text: setattr(state, "board", text) or True)
        monkeypatch.setattr(injector, "_PORTAL_CLIPBOARD_READ", lambda: state.board)
        monkeypatch.setattr(injector, "_PORTAL_CLIPBOARD_RESTORE", restore)
        monkeypatch.setattr(injector, "_send_ctrl_v_linux",
                            lambda tool: state.keys.append((tool, state.board)))
        monkeypatch.setattr(injector.shutil, "which",
                            lambda name: name if name in state.tools else None)
        monkeypatch.setattr(host, "get_text_injector", lambda: state.tool)
        return state

    @pytest.mark.parametrize("tool", ["xdotool", "portal", "ydotool"])
    def test_no_clipboard_tool_has_to_be_installed(self, paste, tool):
        paste.tool = tool
        paste.mod.inject_text_clipboard_paste("hello")
        assert paste.keys == [(tool, "hello")] and paste.board == "theirs"

    def test_a_failed_paste_gives_the_clipboard_back(self, paste, monkeypatch):
        monkeypatch.setattr(paste.mod, "_send_ctrl_v_linux", MagicMock(side_effect=InjectionError))
        with pytest.raises(InjectionError):
            paste.mod.inject_text_clipboard_paste("hello")
        assert paste.board == "theirs"

    def test_a_wayland_app_gets_the_wayland_clipboard(self, paste, monkeypatch):
        """With ydotool the X11 clipboard may not reach the app in front."""
        paste.tool, paste.tools, wrote = "ydotool", {"wl-copy"}, []
        monkeypatch.setattr(paste.mod, "_clipboard_read_linux", lambda: None)
        monkeypatch.setattr(paste.mod, "_clipboard_write_linux", wrote.append)
        paste.mod.inject_text_clipboard_paste("hello")
        assert wrote == ["hello"] and paste.board == "theirs"

    @pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX shell")
    def test_a_tool_that_stays_in_the_background_is_not_waited_for(self, tmp_path, monkeypatch):
        """xclip serves the clipboard from a child that keeps its output open."""
        import time

        import wayfinder.core.injector as injector
        tool = tmp_path / "wl-copy"
        tool.write_text("#!/bin/sh\ncat > /dev/null\nsleep 20 &\nexit 0\n")
        tool.chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
        started = time.monotonic()
        injector._clipboard_write_linux("hello")
        assert time.monotonic() - started < 3
