"""
Tests for wayfinder.ui.overlay module.

Since PyQt6 may not be available in CI, these tests focus on:
- IPC command JSON format validation
- Style badge color constants / palettes
- State name constants
- Scale parameter validation
- Pure helper functions (e.g., squircle geometry)

PyQt6-dependent tests are guarded with importorskip.
"""

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest


# =============================================================================
# IPC Command Format Tests (no PyQt6 required)
# =============================================================================


class TestIPCCommandFormat:
    """Validate the JSON command schema used for stdin IPC with the overlay process."""

    def test_show_command_format(self):
        """'show' command must have cmd and state fields."""
        cmd = {"cmd": "show", "state": "listening"}
        raw = json.dumps(cmd)
        parsed = json.loads(raw)
        assert parsed["cmd"] == "show"
        assert parsed["state"] in ("ready", "listening", "processing")

    def test_show_ack_protocol_shape(self):
        """Phase 1: critical show may carry nonce; Qt acks with nonce+state+ok."""
        cmd = {"cmd": "show", "state": "processing", "nonce": "1-abc"}
        raw = json.dumps(cmd)
        assert "\n" not in raw
        parsed = json.loads(raw)
        assert parsed["nonce"] == "1-abc"
        ack = {"ack": True, "nonce": parsed["nonce"], "state": "processing", "ok": True}
        assert json.loads(json.dumps(ack))["ack"] is True

    def test_ping_command_format(self):
        cmd = {"cmd": "ping", "nonce": "2-xyz"}
        parsed = json.loads(json.dumps(cmd))
        assert parsed["cmd"] == "ping"
        assert "nonce" in parsed

    def test_hide_command_format(self):
        cmd = {"cmd": "hide"}
        parsed = json.loads(json.dumps(cmd))
        assert parsed["cmd"] == "hide"

    def test_level_command_format(self):
        """'level' command carries a float value between 0.0 and 1.0."""
        cmd = {"cmd": "level", "value": 0.5}
        parsed = json.loads(json.dumps(cmd))
        assert parsed["cmd"] == "level"
        assert 0.0 <= parsed["value"] <= 1.0

    def test_scale_command_format(self):
        cmd = {"cmd": "scale", "value": 1.0}
        parsed = json.loads(json.dumps(cmd))
        assert parsed["cmd"] == "scale"
        assert isinstance(parsed["value"], (int, float))

    def test_style_command_format(self):
        cmd = {"cmd": "style", "value": "professional"}
        parsed = json.loads(json.dumps(cmd))
        assert parsed["cmd"] == "style"
        assert parsed["value"] in ("minimal", "professional", "casual", "dev")

    def test_quality_command_format(self):
        """'quality' command carries 'high' or 'performance' (live overlay-quality toggle)."""
        cmd = {"cmd": "quality", "value": "high"}
        parsed = json.loads(json.dumps(cmd))
        assert parsed["cmd"] == "quality"
        assert parsed["value"] in ("high", "performance")

    def test_quit_command_format(self):
        cmd = {"cmd": "quit"}
        parsed = json.loads(json.dumps(cmd))
        assert parsed["cmd"] == "quit"

    def test_all_commands_are_valid_json_strings(self):
        """All IPC commands must serialize to valid single-line JSON."""
        commands = [
            {"cmd": "show", "state": "listening"},
            {"cmd": "show", "state": "processing"},
            {"cmd": "show", "state": "ready"},
            {"cmd": "hide"},
            {"cmd": "level", "value": 0.0},
            {"cmd": "level", "value": 1.0},
            {"cmd": "scale", "value": 0.7},
            {"cmd": "style", "value": "dev"},
            {"cmd": "quit"},
        ]
        for cmd in commands:
            raw = json.dumps(cmd)
            assert "\n" not in raw, f"IPC commands must be single-line: {raw}"
            parsed = json.loads(raw)
            assert "cmd" in parsed


# =============================================================================
# Style Palette Constants (importable without PyQt6)
# =============================================================================

# Import the overlay module carefully -- the top-level import of PyQt6 will fail
# in headless CI, so we guard with importorskip on PyQt6 for anything that
# touches the widget classes, but the palette dicts are defined before the
# PyQt6 imports in the file (after the QPA env setup block).
# We import selectively to test what we can.

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


@pytest.fixture(scope="module")
def overlay_module():
    """Try to import the overlay module; skip entire class if PyQt6 is missing."""
    return pytest.importorskip("wayfinder.ui.overlay")


def test_overlay_bare_script_import_bootstraps_wayfinder_package():
    """Desktop source mode launches ``overlay.py`` as a bare script.

    In that mode only ``src/wayfinder/ui`` is on ``sys.path``; without the
    bootstrap near the top of overlay.py, the Qt tray setup later fails with
    ``No module named 'wayfinder'`` and the notification tray dies on state
    changes. Run this in a child process so the current test runner's imported
    packages and ``PYTHONPATH=src`` cannot mask the failure. The child also
    drops any other checkout's ``src/`` (e.g. a shared venv's editable-install
    ``.pth`` pointing at the main checkout while this runs from a git
    worktree); site-packages stays, since PyQt6 lives there.
    """
    pytest.importorskip("PyQt6")
    repo = Path(__file__).resolve().parent.parent
    overlay = repo / "src" / "wayfinder" / "ui" / "overlay.py"
    code = f"""
import importlib.util
import sys
from pathlib import Path

overlay = Path({str(overlay)!r})
src_root = overlay.parents[2]
repo_root = overlay.parents[3]
def _is_wayfinder_src_checkout(p):
    path = Path(p)
    return path.name == 'src' and (path / 'wayfinder' / 'ui' / 'overlay.py').is_file()

sys.path = [
    p for p in sys.path
    if p not in ('', str(src_root), str(repo_root))
    and not _is_wayfinder_src_checkout(p)
]
sys.path.insert(0, str(overlay.parent))
spec = importlib.util.spec_from_file_location('wayfinder_overlay_bare', overlay)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
import wayfinder
import wayfinder.config
import wayfinder.ui.tray_icon
assert str(src_root) in sys.path
"""
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        # A cold PyQt6 import on the shared Windows runner (Defender scanning
        # every DLL) took over 10 s once (PR #21); this checks paths, not speed.
        timeout=60,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_macos_overlay_selects_accessory_activation_policy(
    monkeypatch, overlay_module
):
    """The renderer helper must not create a second Dock icon on macOS."""
    import types

    calls = []

    class NativeApp:
        @staticmethod
        def setActivationPolicy_(policy):
            calls.append(policy)
            return True

    appkit = types.ModuleType("AppKit")
    appkit.NSApplication = type(
        "NSApplication",
        (),
        {"sharedApplication": staticmethod(lambda: NativeApp())},
    )
    appkit.NSApplicationActivationPolicyAccessory = 1
    monkeypatch.setitem(sys.modules, "AppKit", appkit)

    assert overlay_module.configure_macos_overlay_as_accessory("darwin") is True
    assert calls == [1]


def test_macos_overlay_window_has_no_system_shadow(monkeypatch, overlay_module):
    """AppKit's traced window shadow drew a stale halo around the pill's glow."""
    import types

    calls = []

    class NativeWindow:
        def title(self):
            return "Wayfinder Aura Overlay"

        def setLevel_(self, level):
            calls.append(("level", level))

        def setCollectionBehavior_(self, behavior):
            calls.append(("behavior", behavior))

        def setHidesOnDeactivate_(self, hides):
            calls.append(("hides", hides))

        def setHasShadow_(self, has_shadow):
            calls.append(("shadow", has_shadow))

    appkit = types.ModuleType("AppKit")
    appkit.NSApp = types.SimpleNamespace(windows=lambda: [NativeWindow()])
    monkeypatch.setitem(sys.modules, "AppKit", appkit)

    overlay_module.GlassmorphicOverlay._apply_macos_level(None)

    assert ("shadow", False) in calls
    assert ("level", 3) in calls


def test_overlay_signal_handler_does_not_raise_through_qt():
    """SIGTERM during a Qt callback must stop the loop without aborting PyQt."""
    overlay = (
        Path(__file__).resolve().parent.parent
        / "src"
        / "wayfinder"
        / "ui"
        / "overlay.py"
    )
    tree = ast.parse(overlay.read_text())
    run_overlay = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "run_overlay"
    )
    signal_handler = next(
        node
        for node in run_overlay.body
        if isinstance(node, ast.FunctionDef) and node.name == "signal_handler"
    )
    calls = {
        ast.unparse(node.func)
        for node in ast.walk(signal_handler)
        if isinstance(node, ast.Call)
    }

    assert "QApplication.quit" in calls
    assert "sys.exit" not in calls
    assert "print" not in calls


def test_kwin_placement_raises_overlay_above_plasma_panel():
    """A keep-above Aura window can share Plasma's layer with its dock panel.

    Position/setup scripts must explicitly restack Aura last or an overlapping
    panel covers the bottom of the pill even though ``keepAbove`` is true.
    """
    overlay = (
        Path(__file__).resolve().parent.parent
        / "src"
        / "wayfinder"
        / "ui"
        / "overlay.py"
    ).read_text(encoding="utf-8")

    assert overlay.count("workspace.raiseWindow(w);") >= 3
    assert "workspace.raiseWindow(client);" in overlay


def test_x11_placement_restacks_visible_overlay_for_flatpak():
    """The Flatpak runs under XWayland and must restack after repositioning."""
    overlay = (
        Path(__file__).resolve().parent.parent
        / "src"
        / "wayfinder"
        / "ui"
        / "overlay.py"
    ).read_text(encoding="utf-8")
    x11_branch = overlay.split("# x11 backend: Qt owns geometry.", 1)[1]
    x11_branch = x11_branch.split("def _update_size", 1)[0]

    assert "self.isVisible()" in x11_branch
    assert "self.raise_()" in x11_branch


class TestLoadKwinScriptStartFailures:
    """A loaded-but-never-started KWin script positions nothing, so a failed
    `start` must not read as success — on either the QtDBus path or the qdbus
    subprocess fallback (whose `start` call could previously raise
    TimeoutExpired straight out of the function)."""

    @staticmethod
    def _fake_qtdbus(start_ok: bool):
        import types

        mod = types.ModuleType("PyQt6.QtDBus")

        class MessageType:
            ReplyMessage = 1
            ErrorMessage = 2

        class QDBusMessage:
            pass

        QDBusMessage.MessageType = MessageType

        class _Reply:
            def __init__(self, ok):
                self._ok = ok

            def type(self):
                return MessageType.ReplyMessage if self._ok else MessageType.ErrorMessage

            def errorMessage(self):
                return "" if self._ok else "start refused"

        class QDBusConnection:
            @staticmethod
            def sessionBus():
                class _Bus:
                    def isConnected(self):
                        return True

                return _Bus()

        class QDBusInterface:
            def __init__(self, *a, **k):
                pass

            def isValid(self):
                return True

            def call(self, method, *a):
                return _Reply(True) if method == "loadScript" else _Reply(start_ok)

        mod.QDBusConnection = QDBusConnection
        mod.QDBusInterface = QDBusInterface
        mod.QDBusMessage = QDBusMessage
        return mod

    @pytest.fixture
    def no_qdbus_binaries(self, overlay_module, monkeypatch):
        def fake_run(cmd, **kwargs):
            raise FileNotFoundError(cmd[0])

        monkeypatch.setattr(overlay_module.subprocess, "run", fake_run)

    def test_qtdbus_start_error_is_not_success(
        self, overlay_module, no_qdbus_binaries, monkeypatch
    ):
        monkeypatch.setitem(sys.modules, "PyQt6.QtDBus", self._fake_qtdbus(start_ok=False))
        assert overlay_module._load_kwin_script("/tmp/x.js") is False

    def test_qtdbus_start_success_is_success(self, overlay_module, no_qdbus_binaries, monkeypatch):
        monkeypatch.setitem(sys.modules, "PyQt6.QtDBus", self._fake_qtdbus(start_ok=True))
        assert overlay_module._load_kwin_script("/tmp/x.js") is True

    def _qdbus_fallback(self, overlay_module, monkeypatch, start_behaviour):
        # Break the in-process path so the qdbus subprocess fallback runs.
        monkeypatch.setitem(sys.modules, "PyQt6.QtDBus", None)

        def fake_run(cmd, **kwargs):
            if cmd[3].endswith(".loadScript"):
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return start_behaviour(cmd)

        monkeypatch.setattr(overlay_module.subprocess, "run", fake_run)
        return overlay_module._load_kwin_script("/tmp/x.js")

    def test_qdbus_start_nonzero_exit_is_not_success(self, overlay_module, monkeypatch):
        result = self._qdbus_fallback(
            overlay_module, monkeypatch,
            lambda cmd: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="no such script"),
        )
        assert result is False

    def test_qdbus_start_timeout_is_not_success_and_does_not_raise(
        self, overlay_module, monkeypatch
    ):
        def raise_timeout(cmd):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=1)

        assert self._qdbus_fallback(overlay_module, monkeypatch, raise_timeout) is False

    def test_qdbus_start_zero_exit_is_success(self, overlay_module, monkeypatch):
        result = self._qdbus_fallback(
            overlay_module, monkeypatch,
            lambda cmd: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
        )
        assert result is True


class TestStylePalettes:
    """Tests for the STYLE_PALETTES dict and STYLE_CYCLE list."""

    def test_all_four_styles_exist(self, overlay_module):
        palettes = overlay_module.STYLE_PALETTES
        expected_styles = ["minimal", "professional", "casual", "dev"]
        for style in expected_styles:
            assert style in palettes, f"Missing style palette: {style}"

    def test_style_colors_are_valid_hex(self, overlay_module):
        """Each style's badge color must be valid hex (the dead `glow` field was removed)."""
        for name, palette in overlay_module.STYLE_PALETTES.items():
            assert HEX_COLOR_RE.match(palette.color), (
                f"STYLE_PALETTES['{name}'].color = '{palette.color}' is not valid hex"
            )

    def test_style_letters_are_non_empty(self, overlay_module):
        """Each style must have a non-empty letter/label."""
        for name, palette in overlay_module.STYLE_PALETTES.items():
            assert len(palette.letter) > 0, f"Empty letter for style: {name}"

    def test_style_cycle_order(self, overlay_module):
        """STYLE_CYCLE should contain all styles in the expected toggle order."""
        assert overlay_module.STYLE_CYCLE == [
            "minimal", "professional", "casual", "dev"
        ]

    def test_style_cycle_matches_palettes(self, overlay_module):
        """Every entry in STYLE_CYCLE must have a corresponding palette."""
        for style in overlay_module.STYLE_CYCLE:
            assert style in overlay_module.STYLE_PALETTES


# =============================================================================
# Overlay State Constants
# =============================================================================


class TestOverlayStateConstants:
    """Tests for OverlayState enum and STATE_PALETTES / STATE_LABELS."""

    def test_overlay_states_exist(self, overlay_module):
        OverlayState = overlay_module.OverlayState
        assert hasattr(OverlayState, "HIDDEN")
        assert hasattr(OverlayState, "READY")
        assert hasattr(OverlayState, "LISTENING")
        assert hasattr(OverlayState, "PROCESSING")

    def test_state_palettes_cover_visible_states(self, overlay_module):
        """STATE_PALETTES should have entries for READY, LISTENING, PROCESSING."""
        OverlayState = overlay_module.OverlayState
        palettes = overlay_module.STATE_PALETTES
        for state in [OverlayState.READY, OverlayState.LISTENING, OverlayState.PROCESSING]:
            assert state in palettes, f"Missing STATE_PALETTE for {state}"

    def test_state_palette_colors_are_hex(self, overlay_module):
        """All colors in state palettes must be valid hex."""
        for state, palette in overlay_module.STATE_PALETTES.items():
            for field in ["border_top", "border_bottom", "glow", "wave"]:
                value = getattr(palette, field)
                assert HEX_COLOR_RE.match(value), (
                    f"STATE_PALETTES[{state}].{field} = '{value}' is not valid hex"
                )

    def test_state_labels_defined(self, overlay_module):
        """STATE_LABELS should have entries for READY, LISTENING, PROCESSING."""
        OverlayState = overlay_module.OverlayState
        labels = overlay_module.STATE_LABELS
        assert labels[OverlayState.READY] == ""
        assert labels[OverlayState.LISTENING] == "Listening..."
        assert labels[OverlayState.PROCESSING] == "Processing..."


# =============================================================================
# Scale Validation
# =============================================================================


class TestScaleValidation:
    """Test that scale clamping works correctly in the overlay."""

    def test_scale_clamp_range(self, overlay_module):
        """The overlay clamps scale to [0.5, 2.0]."""
        # The clamping logic is: max(0.5, min(2.0, scale))
        clamp = lambda s: max(0.5, min(2.0, s))
        assert clamp(0.3) == 0.5
        assert clamp(0.5) == 0.5
        assert clamp(1.0) == 1.0
        assert clamp(2.0) == 2.0
        assert clamp(3.0) == 2.0

    def test_scale_affects_height_calculation(self, overlay_module):
        """Scaled height should be BASE_HEIGHT * scale."""
        base = overlay_module.GlassmorphicOverlay.BASE_HEIGHT
        # The formula is int(BASE_HEIGHT * scale)
        assert int(base * 0.7) == 16  # Default scale
        assert int(base * 1.0) == 24
        assert int(base * 2.0) == 48


# =============================================================================
# Pure Geometry Helper (squircle)
# =============================================================================


class TestSquircleGeometry:
    """Tests for the create_squircle_path() pure geometry function."""

    def test_squircle_path_creates_closed_path(self, overlay_module):
        """create_squircle_path() should return a closed QPainterPath."""
        from PyQt6.QtCore import QRectF
        path = overlay_module.create_squircle_path(QRectF(0, 0, 200, 30))
        # A closed path should have non-zero element count
        assert path.elementCount() > 0

    def test_squircle_bounding_rect(self, overlay_module):
        """Squircle path bounding rect should be within or equal to the input rect."""
        from PyQt6.QtCore import QRectF
        input_rect = QRectF(10, 10, 180, 24)
        path = overlay_module.create_squircle_path(input_rect)
        bounds = path.boundingRect()
        # The path should be contained within (or very close to) the input rect
        assert bounds.left() >= input_rect.left() - 1
        assert bounds.top() >= input_rect.top() - 1
        assert bounds.right() <= input_rect.right() + 1
        assert bounds.bottom() <= input_rect.bottom() + 1


# =============================================================================
# LiquidWaveRenderer (pure logic, no display)
# =============================================================================


class TestLiquidWaveRenderer:
    """Tests for LiquidWaveRenderer audio level logic (no painting)."""

    def test_audio_level_instant_attack(self, overlay_module):
        """Audio level should jump to peak immediately (instant attack)."""
        renderer = overlay_module.LiquidWaveRenderer()
        renderer.update_audio_level(0.8)
        assert renderer.audio_level == pytest.approx(0.8)

    def test_audio_level_slow_decay(self, overlay_module):
        """After peak, level should decay gradually (not instantly)."""
        renderer = overlay_module.LiquidWaveRenderer()
        renderer.update_audio_level(1.0)
        renderer.update_audio_level(0.0)
        # After one update with 0.0, the smoothed level should still be > 0
        assert renderer.audio_level > 0.5  # 1.0 * 0.75 + 0.0 * 0.25 = 0.75

    def test_advance_time_increments(self, overlay_module):
        """advance_time() should increase internal time counters."""
        renderer = overlay_module.LiquidWaveRenderer()
        initial_time = renderer.time
        renderer.advance_time(0.016)
        assert renderer.time > initial_time

    def test_render_uses_ten_continuous_paths_not_overlapping_segments(
        self, overlay_module, monkeypatch
    ):
        """macOS: four glow/core pairs + one highlight pair = ten draw calls.

        The former 2px segments allocated hundreds of pens per frame and their
        round caps accumulated alpha at every joint, producing fuzzy fringes.
        """
        from PyQt6.QtCore import QRectF
        from PyQt6.QtGui import QColor

        class Painter:
            def __init__(self):
                self.paths = []
                self.pens = []

            def save(self):
                pass

            def restore(self):
                pass

            def setRenderHint(self, *_args):
                pass

            def setPen(self, pen):
                self.pens.append(pen)

            def drawPath(self, path):
                self.paths.append(path)

        monkeypatch.setattr(overlay_module.sys, "platform", "darwin")
        painter = Painter()
        renderer = overlay_module.LiquidWaveRenderer()
        renderer.render(painter, QRectF(0, 0, 90, 32), QColor("#5B8FD4"))

        assert len(painter.paths) == 10
        assert len(painter.pens) == 10

    def test_linux_old_look_keeps_main_segment_strokes(self, overlay_module, monkeypatch):
        """WAYFINDER_LINUX_MAC_LOOK=0 keeps main's per-segment strokes on Linux."""
        from PyQt6.QtCore import QRectF
        from PyQt6.QtGui import QColor

        class Painter:
            def __init__(self):
                self.lines = 0
                self.paths = 0

            def save(self):
                pass

            def restore(self):
                pass

            def setRenderHint(self, *_args):
                pass

            def setPen(self, _pen):
                pass

            def drawLine(self, *_args):
                self.lines += 1

            def drawPath(self, _path):
                self.paths += 1

        monkeypatch.setattr(overlay_module.sys, "platform", "linux")
        monkeypatch.setenv("WAYFINDER_LINUX_MAC_LOOK", "0")
        painter = Painter()
        overlay_module.LiquidWaveRenderer().render(
            painter, QRectF(0, 0, 90, 32), QColor("#5B8FD4")
        )

        # x = 0..90 step 2 -> 46 samples, 45 segments; (4 waves + highlight) x (glow + core).
        assert painter.lines == 45 * 10
        assert painter.paths == 0

        # Default Linux look: one path per strand, like macOS and Windows.
        monkeypatch.delenv("WAYFINDER_LINUX_MAC_LOOK")
        painter = Painter()
        overlay_module.LiquidWaveRenderer().render(
            painter, QRectF(0, 0, 90, 32), QColor("#5B8FD4")
        )
        assert painter.lines == 0
        assert painter.paths > 0


# =============================================================================
# Click-through (input transparency)
# =============================================================================

class TestOverlayIsClickThrough:
    """The pill is a status indicator with NO mouse handlers, so any click that
    lands on it is a click the user aimed at the window underneath.

    Input transparency used to live inside the ``self._backend == "x11"`` branch,
    which never runs on a Wayland session: the module forces
    QT_QPA_PLATFORM=wayland when XDG_SESSION_TYPE is wayland, so
    positioning_backend() returns "kwin". The overlay then swallowed clicks —
    field report: could not press the buttons on a video-call toolbar it sat over.

    MEASURED on KWin/Wayland with a fullscreen probe window: without the flag the
    surface received Enter+MouseMove; with it, zero pointer events. The compositor
    honors it, so the flag is the whole fix.
    """

    def _setup_window_ast(self):
        import ast as _ast
        src = Path("src/wayfinder/ui/overlay.py").read_text()
        for node in _ast.walk(_ast.parse(src)):
            if isinstance(node, _ast.FunctionDef) and node.name == "_setup_window":
                return node
        pytest.fail("_setup_window not found")

    def test_flag_is_not_gated_on_the_x11_backend(self):
        import ast as _ast
        fn = self._setup_window_ast()
        gated = [
            _ast.unparse(n) for n in _ast.walk(fn)
            if isinstance(n, _ast.If) and "x11" in _ast.unparse(n.test)
        ]
        assert gated, "the x11 branch disappeared — update this test"
        assert not any("WindowTransparentForInput" in g for g in gated), (
            "WindowTransparentForInput is inside the x11-only branch again; it "
            "never applies on a Wayland session and the overlay eats clicks"
        )

    def test_flag_is_present_in_the_function(self):
        import ast as _ast
        assert "WindowTransparentForInput" in _ast.unparse(self._setup_window_ast())

    def test_bypass_hint_stays_x11_only(self):
        """Override-redirect is an X11 concept; it must NOT leak to the flag set
        applied on Wayland."""
        import ast as _ast
        fn = self._setup_window_ast()
        gated = " ".join(
            _ast.unparse(n) for n in _ast.walk(fn)
            if isinstance(n, _ast.If) and "x11" in _ast.unparse(n.test)
        )
        assert "X11BypassWindowManagerHint" in gated

    def test_the_overlay_still_has_no_mouse_handlers(self):
        """The justification for click-through. If a handler is ever added, the
        flag makes it dead code and this must be reconsidered."""
        src = Path("src/wayfinder/ui/overlay.py").read_text()
        for handler in ("def mousePressEvent", "def mouseReleaseEvent",
                        "def mouseDoubleClickEvent", "def contextMenuEvent"):
            assert handler not in src, (
                f"{handler} was added, but the overlay is input-transparent so it "
                "can never fire — remove the handler or the flag, not both"
            )

    def test_flag_is_set_on_a_constructed_overlay(self):
        """Belt and braces: the flag must survive into the real window flags."""
        pytest.importorskip("PyQt6")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        overlay_mod = pytest.importorskip("wayfinder.ui.overlay")
        ov = overlay_mod.GlassmorphicOverlay()
        try:
            assert bool(ov.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        finally:
            ov.deleteLater()


def test_disappearing_qt_pill_moves_without_remapping_or_raising(monkeypatch):
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from wayfinder.ui.overlay import GlassmorphicOverlay, OverlayState

    app = QApplication.instance() or QApplication([])
    overlay = GlassmorphicOverlay()
    try:
        overlay._overlay_mode = "transient"
        overlay.setWindowOpacity(0.0)
        overlay.setGeometry(-9999, -9999, overlay.width(), overlay.height())
        overlay.show()  # one startup map, while transparent and offscreen
        app.processEvents()
        monkeypatch.setattr(overlay, "show", lambda: pytest.fail("remapped during dictation"))
        monkeypatch.setattr(overlay, "raise_", lambda: pytest.fail("raised during dictation"))

        overlay._state = OverlayState.LISTENING
        overlay._delayed_show(animate=False)
        assert overlay._state == OverlayState.LISTENING

        overlay.set_state(OverlayState.READY, animate=False)
        app.processEvents()
        assert overlay._state == OverlayState.HIDDEN
        assert overlay.geometry().x() <= -9999
    finally:
        overlay.deleteLater()


def test_linux_xcb_transient_pill_remaps_on_each_reveal(monkeypatch):
    """KWin attaches a Breeze frame to the override-redirect XWayland pill
    whenever window rules reload; only an unmap clears it. On Linux xcb the
    transient pill therefore remaps (hide then show) on every reveal."""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from wayfinder.ui.overlay import GlassmorphicOverlay, OverlayState

    app = QApplication.instance() or QApplication([])
    overlay = GlassmorphicOverlay()
    try:
        overlay._overlay_mode = "transient"
        overlay.setWindowOpacity(0.0)
        overlay.show()
        app.processEvents()
        calls = []
        monkeypatch.setattr(overlay, "_remap_on_reveal", lambda: True)
        monkeypatch.setattr(overlay, "hide", lambda: calls.append("hide"))
        monkeypatch.setattr(overlay, "show", lambda: calls.append("show"))
        monkeypatch.setattr(overlay, "raise_", lambda: pytest.fail("raised during dictation"))

        overlay._state = OverlayState.LISTENING
        overlay._delayed_show(animate=False)
        assert calls == ["hide", "show"]
    finally:
        overlay.deleteLater()


def test_linux_xcb_persistent_pill_remaps_at_dictation_start_only(monkeypatch):
    """The persistent pill never leaves the screen, so on Linux xcb it remaps
    when dictation starts (READY -> LISTENING) and fades back in; other
    transitions leave the window alone."""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from wayfinder.ui.overlay import GlassmorphicOverlay, OverlayState

    app = QApplication.instance() or QApplication([])
    overlay = GlassmorphicOverlay()
    try:
        overlay._overlay_mode = "persistent"
        overlay.show()
        overlay.set_state(OverlayState.READY, animate=False)
        app.processEvents()
        calls = []
        monkeypatch.setattr(overlay, "_remap_on_reveal", lambda: True)
        monkeypatch.setattr(overlay, "hide", lambda: calls.append("hide"))
        monkeypatch.setattr(overlay, "show", lambda: calls.append("show"))

        overlay.set_state(OverlayState.LISTENING, animate=False)
        assert calls == ["hide", "show"]
        assert overlay._opacity._value == 1.0

        overlay.set_state(OverlayState.PROCESSING, animate=False)
        overlay.set_state(OverlayState.READY, animate=False)
        assert calls == ["hide", "show"]
    finally:
        overlay.deleteLater()


def test_pill_hwnd_for_keeper_skips_hidden_minimized_and_cloaked(monkeypatch):
    """20 Oct: persistent mode never calls hide() — _finish_hide() parks the
    pill off-screen instead (see test_disappearing_qt_pill_... above), so
    isVisible() stays True while HIDDEN and the Windows topmost keeper kept
    scanning/repairing a pill nobody can see. A minimized or cloaked (parked
    on another virtual desktop) pill reports isVisible() True too — exercise
    the actual _pill_hwnd_for() wiring run_overlay() hands the keeper, not a
    stand-in."""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from wayfinder.ui import overlay as overlay_mod
    from wayfinder.ui.overlay import GlassmorphicOverlay, OverlayState

    app = QApplication.instance() or QApplication([])
    ov = GlassmorphicOverlay()
    try:
        ov._state = OverlayState.READY
        ov.show()
        app.processEvents()
        assert ov.isVisible()
        assert overlay_mod._pill_hwnd_for(ov) == int(ov.winId())  # normal case: a real hwnd

        ov._state = OverlayState.HIDDEN
        assert ov.isVisible()                            # parked off-screen, not hide()
        assert overlay_mod._pill_hwnd_for(ov) is None     # but the keeper must leave it alone

        ov._state = OverlayState.READY
        monkeypatch.setattr(ov, "isMinimized", lambda: True)
        assert overlay_mod._pill_hwnd_for(ov) is None     # minimized

        monkeypatch.setattr(ov, "isMinimized", lambda: False)
        monkeypatch.setattr(overlay_mod, "_cloaked", lambda h: True)
        assert overlay_mod._pill_hwnd_for(ov) is None     # cloaked (other virtual desktop)
    finally:
        ov.deleteLater()


def test_set_state_notifies_on_hide_and_show():
    """Round 3: the Windows topmost keeper's suspend()/resume() hang off
    this one hook (overlay._on_hidden_changed), fired only when self._state
    actually crosses into/out of HIDDEN — see run_overlay()'s win32 setup
    block in overlay.py, which wires it to the keeper."""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from wayfinder.ui.overlay import GlassmorphicOverlay, OverlayState

    app = QApplication.instance() or QApplication([])  # noqa: F841
    overlay = GlassmorphicOverlay()
    try:
        calls = []
        overlay._on_hidden_changed = calls.append
        overlay._state = OverlayState.READY

        overlay.set_state(OverlayState.HIDDEN, animate=False)
        assert calls == [True]

        overlay.set_state(OverlayState.READY, animate=False)
        assert calls == [True, False]
    finally:
        overlay.deleteLater()


def test_set_state_notifies_when_a_transient_ready_remaps_to_hidden():
    """Round 2 left this split across the "show"/"hide" command handlers in
    overlay.py, keyed on which COMMAND ran rather than where self._state
    actually landed — so a transient overlay's "show ready" (remapped to
    HIDDEN right here; see set_state() above) kept resuming the keeper
    regardless of whether the pill was actually still hidden. The idle
    watchdog's own HIDDEN transition (process_commands() in run_overlay(),
    transient mode) goes through this exact same call, so covering it here
    covers that path too."""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from wayfinder.ui.overlay import GlassmorphicOverlay, OverlayState

    app = QApplication.instance() or QApplication([])  # noqa: F841
    overlay = GlassmorphicOverlay()
    try:
        overlay._overlay_mode = "transient"
        overlay._state = OverlayState.LISTENING
        calls = []
        overlay._on_hidden_changed = calls.append

        overlay.set_state(OverlayState.READY, animate=False)  # remapped to HIDDEN
        assert overlay._state == OverlayState.HIDDEN
        assert calls == [True]
    finally:
        overlay.deleteLater()


def test_set_state_does_not_notify_again_when_a_transient_overlay_is_already_hidden():
    """The actual round-3 bug: "hide" (state -> HIDDEN) then "show ready" on
    a transient overlay remaps to HIDDEN again — state == self._state, so
    set_state() early-returns with no transition at all. The hook must not
    fire a spurious resume here; the old code did, because it lived in the
    "show" command handler and ran regardless of what set_state() had
    actually done (state=HIDDEN, keeper_suspended=False, timer_active=True,
    per the review)."""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from wayfinder.ui.overlay import GlassmorphicOverlay, OverlayState

    app = QApplication.instance() or QApplication([])  # noqa: F841
    overlay = GlassmorphicOverlay()
    try:
        overlay._overlay_mode = "transient"
        overlay._state = OverlayState.HIDDEN
        calls = []
        overlay._on_hidden_changed = calls.append

        overlay.set_state(OverlayState.READY, animate=False)  # remapped to HIDDEN == self._state
        assert overlay._state == OverlayState.HIDDEN
        assert calls == []
    finally:
        overlay.deleteLater()


def test_set_state_notifies_when_an_error_auto_return_lands_on_hidden():
    """The ERROR banner auto-returns to READY after ~2s via set_state()'s
    own single-shot timer (see set_state(), the "_error_return_timer"
    block) — on a transient overlay that lands on HIDDEN too, through the
    exact same remap exercised above, and must suspend the keeper just as
    an explicit "hide" would. Calls set_state() directly with the state the
    auto-return timer would apply, rather than waiting on the real timer."""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from wayfinder.ui.overlay import GlassmorphicOverlay, OverlayState

    app = QApplication.instance() or QApplication([])  # noqa: F841
    overlay = GlassmorphicOverlay()
    try:
        overlay._overlay_mode = "transient"
        overlay._state = OverlayState.ERROR
        calls = []
        overlay._on_hidden_changed = calls.append

        overlay.set_state(OverlayState.READY, animate=False)  # the auto-return's own call
        assert overlay._state == OverlayState.HIDDEN
        assert calls == [True]
    finally:
        overlay.deleteLater()


def test_set_state_notifies_active_through_listening_processing_ready():
    """Sol pill r4: overlay._on_active_changed fires exactly when self._state
    crosses into/out of ACTIVE_OVERLAY_STATES (LISTENING, PROCESSING) — the
    Windows topmost keeper's set_active() hangs off this, the same way
    suspend()/resume() hang off _on_hidden_changed above. PROCESSING must
    not fire a second "active" notification; only READY (leaving both
    states) fires "inactive"."""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from wayfinder.ui.overlay import GlassmorphicOverlay, OverlayState

    app = QApplication.instance() or QApplication([])  # noqa: F841
    overlay = GlassmorphicOverlay()
    try:
        calls = []
        overlay._on_active_changed = calls.append
        overlay._state = OverlayState.READY

        overlay.set_state(OverlayState.LISTENING, animate=False)
        assert calls == [True]

        overlay.set_state(OverlayState.PROCESSING, animate=False)
        assert calls == [True]           # still active: no duplicate notify

        # PROCESSING->READY has its own, unrelated minimum-display-time
        # guard (shows "Processing..." for >=800ms by delaying this exact
        # transition on a QTimer) — push the recorded start back so this
        # test exercises the real, immediate transition instead of a timer
        # callback that a non-interactive test never pumps.
        overlay._processing_start_time -= 1.0
        overlay.set_state(OverlayState.READY, animate=False)
        assert calls == [True, False]
    finally:
        overlay.deleteLater()


def test_set_state_notifies_active_false_when_an_error_interrupts_a_dictation():
    """The ERROR banner (set_state()'s own auto-return timer) is not an
    active dictation state — a recording that errors out must free the
    keeper from its ACTIVE_MAX_PAUSE_S cap immediately, not keep it active
    until the ~2s auto-return to READY lands."""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from wayfinder.ui.overlay import GlassmorphicOverlay, OverlayState

    app = QApplication.instance() or QApplication([])  # noqa: F841
    overlay = GlassmorphicOverlay()
    try:
        calls = []
        overlay._on_active_changed = calls.append
        overlay._state = OverlayState.LISTENING

        overlay.set_state(OverlayState.ERROR, animate=False)
        assert calls == [False]

        overlay.set_state(OverlayState.READY, animate=False)   # the auto-return's own call
        assert calls == [False]          # already inactive: no duplicate notify
    finally:
        overlay.deleteLater()


def test_set_state_notifies_active_through_the_idle_watchdog_remap():
    """The idle watchdog (process_commands() in run_overlay(), transient
    mode) calls set_state(READY) on a stuck LISTENING/PROCESSING pill, which
    set_state() itself remaps to HIDDEN for a transient overlay (see the
    remap at the top of set_state()) — a single call that must still notify
    _on_active_changed(False), the same as a real "hide" would, not leave
    the keeper thinking a dictation is still in progress."""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from wayfinder.ui.overlay import GlassmorphicOverlay, OverlayState

    app = QApplication.instance() or QApplication([])  # noqa: F841
    overlay = GlassmorphicOverlay()
    try:
        overlay._overlay_mode = "transient"
        overlay._state = OverlayState.LISTENING
        calls = []
        overlay._on_active_changed = calls.append

        overlay.set_state(OverlayState.READY, animate=False)  # remapped to HIDDEN
        assert overlay._state == OverlayState.HIDDEN
        assert calls == [False]
    finally:
        overlay.deleteLater()


@pytest.mark.parametrize("platform_name, expected", [("linux", "primary"), ("darwin", "pointer")])
def test_overlay_screen_follows_pointer_on_macos_only(
    monkeypatch, overlay_module, platform_name, expected
):
    """Linux keeps the primary screen (QCursor.pos() is unreliable on Wayland)."""
    monkeypatch.setattr(overlay_module.sys, "platform", platform_name)
    monkeypatch.setattr(overlay_module.QApplication, "primaryScreen", staticmethod(lambda: "primary"))
    monkeypatch.setattr(overlay_module.QApplication, "screenAt", staticmethod(lambda pos: "pointer"))
    monkeypatch.setattr(overlay_module.QCursor, "pos", staticmethod(lambda: None))

    assert overlay_module.GlassmorphicOverlay._target_screen() == expected


class TestMacQuitAppleEvent:
    """The overlay helper must never refuse Quit (logout/restart/shutdown)."""

    @pytest.mark.skipif(not hasattr(__import__("socket"), "AF_UNIX"), reason="needs AF_UNIX")
    def test_quit_is_forwarded_to_the_main_app(self, tmp_path, monkeypatch):
        import socket
        import threading
        import wayfinder.config as config_module
        from wayfinder.ui import overlay as ov

        import tempfile
        # AF_UNIX paths are limited to 104 bytes on macOS; pytest's tmp_path is longer.
        path = Path(tempfile.mkdtemp(prefix="wfq", dir="/tmp")) / "a.sock"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        server.listen(1)
        got = []

        def accept():
            conn, _ = server.accept()
            got.append(conn.recv(64))
            conn.close()

        thread = threading.Thread(target=accept, daemon=True)
        thread.start()
        monkeypatch.setattr(config_module, "SOCKET_PATH", str(path))
        assert ov._forward_quit_to_main_app() is True
        thread.join(2)
        server.close()
        assert got == [b"quit\n"]

    def test_forwarding_without_a_main_app_is_harmless(self, tmp_path, monkeypatch):
        import wayfinder.config as config_module
        from wayfinder.ui import overlay as ov
        monkeypatch.setattr(config_module, "SOCKET_PATH", str(tmp_path / "missing.sock"))
        assert ov._forward_quit_to_main_app() is False

    def test_handler_installs_on_macos_only(self):
        import sys as _sys
        from wayfinder.ui import overlay as ov
        assert ov.install_macos_quit_handler("linux") is False
        if _sys.platform == "darwin":
            assert ov.install_macos_quit_handler() is True


def test_static_window_fits_every_style_badge():
    """The pill window is sized once at boot. Sized for "Pro", switching to the
    six-letter "Normal" badge clipped the pill's right end; the envelope must
    cover every style's badge in every state."""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])  # noqa: F841
    overlay_mod = pytest.importorskip("wayfinder.ui.overlay")
    ov = overlay_mod.GlassmorphicOverlay()
    try:
        ov._current_style = "professional"   # booted on a short badge
        envelope = ov._static_content_width()
        for style in overlay_mod.STYLE_PALETTES:
            ov._current_style = style
            widest = max(ov._calculate_target_width(label)
                         for label in overlay_mod.STATE_LABELS.values())
            assert widest <= envelope, style
    finally:
        ov.deleteLater()


def test_style_switch_while_ready_updates_pill_width():
    """Switching from a 3-letter badge ('Pro') to 6-letter 'Normal' while visible
    in READY must widen _current_width immediately instead of clipping the wave
    until the next recording."""
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])  # noqa: F841
    overlay_mod = pytest.importorskip("wayfinder.ui.overlay")
    ov = overlay_mod.GlassmorphicOverlay()
    try:
        ov.set_style_indicator("professional", animate=False)
        ov.set_state(overlay_mod.OverlayState.READY, animate=False)
        pro_width = ov._current_width
        ov.set_style_indicator("minimal", animate=False)
        assert ov._current_width > pro_width
        assert ov._current_width == ov._calculate_target_width("", "minimal")
    finally:
        ov.deleteLater()


def test_a_style_the_overlay_does_not_know_shows_normal():
    pytest.importorskip("PyQt6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])  # noqa: F841
    overlay_mod = pytest.importorskip("wayfinder.ui.overlay")
    ov = overlay_mod.GlassmorphicOverlay()
    try:
        ov.set_style_indicator("dev", animate=False)
        ov.set_style_indicator("personal", animate=False)
        assert ov._current_style == "minimal"
    finally:
        ov.deleteLater()
