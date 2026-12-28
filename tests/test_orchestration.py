"""Record-orchestration tests — the single most-used path in the product.

The orchestration layer lives on ``WayfinderApp`` in ``wayfinder_main.py`` (a
~13.3K-line module whose ``WayfinderApp`` needs a real Tk root, so it is never
instantiated here). Instead we drive the *real* unbound methods against a
controlled stub ``self`` (``FakeApp``): the methods under test are attached to
``FakeApp`` verbatim from ``WayfinderApp`` — so this is the production code, not
a reimplementation — while the infrastructure they lean on (Tk ``after``/UI
paint via ``update_state``, thread pools, the recorder/transcriber/injector) is
replaced by deterministic fakes.

What is asserted (behaviour, not just call counts):
  * the record → transcribe → paste happy path walks
    IDLE→RECORDING→PROCESSING→PASTING→IDLE and the final text reaches the
    injector unchanged;
  * a transcription failure recovers to IDLE and injects NOTHING;
  * empty / too-short / silent recordings error out and never inject;
  * chunked finalize combines chunks *in order*, post-processes the combined
    text exactly once, and emits a single terminal event;
  * session-generation staleness: a superseded session's late result is dropped.

``wayfinder.state.get_next_state`` is the pure core (covered by test_state.py);
these tests verify the orchestration transitions are consistent with it rather
than re-testing it.
"""

from __future__ import annotations

import queue
import threading
import wave
from types import SimpleNamespace

import pytest

wayfinder_main = pytest.importorskip("wayfinder_main")

# IMPORTANT: wayfinder_main.py defines its OWN AppState enum (line ~306), which
# is a DIFFERENT class object from wayfinder.state.AppState even though the two
# are structurally identical. The orchestration code hard-codes the former, so
# tests must drive/assert with wayfinder_main.AppState or enum-identity (Enum
# __eq__) comparisons silently fail. CoreState is the pure state machine's enum,
# used only for the get_next_state coherence check.
from wayfinder.state import AppState as CoreState, get_next_state  # noqa: E402

AppState = wayfinder_main.AppState
WApp = wayfinder_main.WayfinderApp


# ---------------------------------------------------------------------------
# Deterministic fakes
# ---------------------------------------------------------------------------

class SyncExecutor:
    """ThreadPoolExecutor stand-in: submit() runs the work synchronously.

    This collapses the executor→worker→event-queue hop into the calling thread
    so the whole pipeline is deterministic and single-threaded in tests.
    """

    def __init__(self):
        self.submitted = []

    def submit(self, fn, *args, **kwargs):
        self.submitted.append((fn, args, kwargs))
        fn(*args, **kwargs)
        return SimpleNamespace(result=lambda timeout=None: None)


class FakeOverlay:
    """Overlay controller stub — records the command sequence, always succeeds."""

    def __init__(self):
        self.commands = []

    def show(self, state):
        self.commands.append(("show", state))
        return True

    def update(self, state, **_kwargs):
        self.commands.append(("update", state))
        return True

    def send_command(self, payload):
        self.commands.append(("command", payload))


class FakeRecorder:
    """Simple (non-chunked) recorder stub."""

    def __init__(self, duration=3.0, peak=0.5, audio_path="/tmp/fake-wayfinder-rec.wav"):
        self._duration = duration
        self._peak = peak
        self._audio_path = audio_path
        self.started = False
        self.stopped = False
        self.cleaned = False
        self.device = 7

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True
        return self._audio_path

    def cleanup(self):
        self.cleaned = True

    def get_duration(self):
        return self._duration

    def get_peak_amplitude(self):
        return self._peak

    def is_recording(self):
        return self.started and not self.stopped


class FakeChunkedRecorder:
    """Chunked recorder stub. stop() returns (final_path, all_paths)."""

    def __init__(self, duration=45.0, peak=0.5, chunk_count=2,
                 final_path="/tmp/fake-final.wav", **kwargs):
        self._duration = duration
        self._peak = peak
        self._chunk_count = chunk_count
        self._final_path = final_path
        self.chunk_overlap = kwargs.get("chunk_overlap", 2.0)
        self.kwargs = kwargs
        self.started = False
        self.stopped = False
        self.cleaned = False
        self.device = 7

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True
        return self._final_path, ["/tmp/c0.wav", "/tmp/c1.wav"]

    def cleanup(self):
        self.cleaned = True

    def get_duration(self):
        return self._duration

    def get_peak_amplitude(self):
        return self._peak

    def get_chunk_count(self):
        return self._chunk_count

    def is_recording(self):
        return self.started and not self.stopped


class FakeApp:
    """A stub ``self`` carrying exactly the surface the record methods touch.

    The orchestration methods are the *real* WayfinderApp functions (attached
    below); everything else here is a deterministic fake. Tk affordances are
    stubbed: ``update_state`` records the transition and mutates ``app_state``
    the way the real one does (minus all UI/tray/ducking side effects), and
    ``after`` records callbacks WITHOUT auto-running them (so the recording-
    duration self-reschedule can never recurse). Tests that need a scheduled
    callback to fire call :meth:`run_after` explicitly.
    """

    # --- real production methods under test (bound to this fake instance) ---
    on_record_button = WApp.on_record_button
    on_hotkey = WApp.on_hotkey
    start_recording = WApp.start_recording
    _start_chunked_recording = WApp._start_chunked_recording
    _update_recording_duration = WApp._update_recording_duration
    _transcribe_chunk = WApp._transcribe_chunk
    stop_recording_and_process = WApp.stop_recording_and_process
    _stop_simple_recording = WApp._stop_simple_recording
    _stop_chunked_recording = WApp._stop_chunked_recording
    _finalize_chunked_transcription = WApp._finalize_chunked_transcription
    _deduplicate_overlap_text = WApp._deduplicate_overlap_text
    _find_text_overlap = WApp._find_text_overlap
    _speech_check = WApp._speech_check
    _silence_error_message = WApp._silence_error_message
    _maybe_show_gpu_nudge = WApp._maybe_show_gpu_nudge
    _has_visual_pyqt_overlay = WApp._has_visual_pyqt_overlay
    _set_status_indicator = WApp._set_status_indicator
    transcribe_and_inject = WApp.transcribe_and_inject
    on_transcription_done = WApp.on_transcription_done
    do_inject = WApp.do_inject
    on_injection_done = WApp.on_injection_done
    _finish_injection = WApp._finish_injection
    _on_processing_timeout = WApp._on_processing_timeout
    _error_guidance = WApp._error_guidance
    on_error = WApp.on_error
    handle_event = WApp.handle_event
    _restart_for_overlay_change = WApp._restart_for_overlay_change
    _do_force_reset = WApp._do_force_reset
    _cleanup_overlay = WApp._cleanup_overlay
    _split_gen = staticmethod(WApp._split_gen)  # real code: it's a @staticmethod

    def _close_audio_ducking(self):
        """Ducking is off in these tests."""

    def _macos_follow_default_input(self):
        """Real behaviour is covered in tests/test_macos_audio_input.py."""

    def _windows_follow_default_input(self):
        """Real behaviour is covered in tests/test_windows_parity.py."""

    def __init__(self, config):
        self.config = config
        self.app_state = AppState.IDLE
        self.session_generation = 0

        # transition + log capture
        self.states = []           # list[AppState] passed to update_state
        self.logs = []
        self.banners = []          # texts shown on the Dictate tab's banner

        # timers / jobs
        self._finish_injection_job = None
        self._duration_update_job = None
        self._recording_start_time = None
        self._processing_start_time = None
        self._gpu_nudge_shown = False  # GPU-nudge gate reads this; no feature_gate → no-op
        self._after_calls = []     # list[(delay, fn)] recorded, not auto-run
        self._after_cancelled = set()
        self._after_token = 0

        # overlay / indicator
        self._use_pyqt_overlay = True
        self.overlay_controller = FakeOverlay()
        self.indicator = None

        # status label (the recording-duration ticker writes to it)
        self.status_label = SimpleNamespace(configure=lambda **k: None)

        # recorders / audio
        self.recorder = FakeRecorder()
        self.chunked_recorder = None
        self.warm_mic = SimpleNamespace(device=7)
        self._resolved_audio_device = 7
        self._inject_target_window = None

        # chunk plumbing
        self.chunk_transcriptions = []
        self.chunk_transcription_lock = threading.Lock()

        # executors + event queue
        self.executor = SyncExecutor()
        self.transcription_executor = SyncExecutor()
        self.event_queue = queue.Queue()

        # misc flags read via getattr
        self._welcome_active = False
        self._welcome_pane = None
        self._game_mode = False
        self.last_transcription = ""
        # Most orchestration tests exercise the Ultra chunk path explicitly.
        # Individual entitlement tests replace this with a Free gate.
        self.feature_gate = SimpleNamespace(
            has_feature=lambda feature_id: feature_id == "chunked_recording"
        )


    # --- stubbed Tk / infra ------------------------------------------------
    def update_state(self, new_state):
        # Mirror the real method's core mutation (old→new) without any UI work.
        self.app_state = new_state
        self.states.append(new_state)

    def log(self, msg):
        self.logs.append(msg)

    def after(self, delay, fn=None):
        self._after_token += 1
        token = self._after_token
        self._after_calls.append((token, delay, fn))
        return token

    def after_cancel(self, token):
        self._after_cancelled.add(token)

    def _show_error_banner(self, text):
        self.banners.append(text)

    # --- test helpers ------------------------------------------------------
    def run_after(self):
        """Fire recorded, non-cancelled ``after`` callbacks once (FIFO).

        Snapshots the pending list first so callbacks that schedule *new*
        after() work don't get run in the same drain (prevents runaway
        self-rescheduling loops like the recording-duration timer).
        """
        pending = self._after_calls
        self._after_calls = []
        for token, _delay, fn in pending:
            if token in self._after_cancelled or fn is None:
                continue
            fn()

    def pump_events(self, limit=20):
        """Drain the event queue through the real handle_event dispatcher."""
        n = 0
        while n < limit:
            try:
                et, data = self.event_queue.get_nowait()
            except queue.Empty:
                break
            self.handle_event(et, data)
            n += 1
        return n


@pytest.fixture
def config(tmp_path):
    from wayfinder.config import DEFAULT_CONFIG
    cfg = DEFAULT_CONFIG.copy()
    cfg["chunked_mode"] = "off"        # simple path by default; chunked tests override
    cfg["post_processing_enabled"] = False
    cfg["audio_ducking_enabled"] = False
    cfg["min_recording_duration"] = 0.5
    # start_recording's no-model guard checks for a usable (license-permitted)
    # model on disk; give the fixture a real free-tier weight so orchestration
    # tests run on machines with no models installed (CI runners).
    model = tmp_path / "ggml-base.en.bin"
    model.write_bytes(b"\x00" * 1024)
    cfg["model_path"] = str(model)
    return cfg


@pytest.fixture
def app(config, monkeypatch):
    # Neutralise the X11 focus probe and the real injector for every test.
    monkeypatch.setattr(wayfinder_main, "inject_text", lambda *a, **k: None)
    import wayfinder.core.injector as _inj
    monkeypatch.setattr(_inj, "get_active_window", lambda: None, raising=False)
    return FakeApp(config)


# ===========================================================================
# on_record_button / on_hotkey dispatch
# ===========================================================================

class TestRecordButtonDispatch:
    def test_button_from_idle_starts_recording(self, app, monkeypatch):
        called = {}
        monkeypatch.setattr(app, "start_recording", lambda: called.setdefault("start", True))
        monkeypatch.setattr(app, "stop_recording_and_process", lambda: called.setdefault("stop", True))
        app.app_state = AppState.IDLE
        app.on_record_button()
        assert called == {"start": True}

    def test_button_from_recording_stops_and_processes(self, app, monkeypatch):
        called = {}
        monkeypatch.setattr(app, "start_recording", lambda: called.setdefault("start", True))
        monkeypatch.setattr(app, "stop_recording_and_process", lambda: called.setdefault("stop", True))
        app.app_state = AppState.RECORDING
        app.on_record_button()
        assert called == {"stop": True}

    def test_button_during_processing_is_ignored(self, app, monkeypatch):
        called = {}
        monkeypatch.setattr(app, "start_recording", lambda: called.setdefault("start", True))
        monkeypatch.setattr(app, "stop_recording_and_process", lambda: called.setdefault("stop", True))
        # A press mid-transcription must NOT start a new recording or double-stop.
        app.app_state = AppState.PROCESSING
        app.on_record_button()
        assert called == {}

    def test_hotkey_is_ignored_while_welcome_microphone_test_owns_input(
        self, app, monkeypatch
    ):
        called = {}
        monkeypatch.setattr(app, "start_recording", lambda: called.setdefault("start", True))
        app._welcome_active = True
        app._welcome_pane = SimpleNamespace(is_microphone_test_running=True)

        app.on_hotkey()

        assert called == {}
        assert any("welcome microphone test" in message for message in app.logs)
        app.app_state = AppState.PASTING
        app.on_record_button()
        assert called == {}


# ===========================================================================
# start_recording
# ===========================================================================

class TestStartRecording:
    def test_macos_holds_user_activity_before_mic_initialization(self, app, monkeypatch):
        from wayfinder.utils import macos_activity

        calls = []
        monkeypatch.setattr(wayfinder_main, "IS_MACOS", True)
        monkeypatch.setattr(wayfinder_main, "IS_WINDOWS", False)
        monkeypatch.setattr(WApp, "_gamer_profile_now", lambda self: calls.append(("context", None)))
        monkeypatch.setattr(macos_activity, "begin", lambda key, reason: calls.append(("begin", key)) or True)
        monkeypatch.setattr(macos_activity, "end", lambda key: calls.append(("end", key)))
        monkeypatch.setattr(app.recorder, "start", lambda: calls.append(("capture", None)))
        monkeypatch.setattr(app, "_set_status_indicator", lambda state: calls.append(("indicator", state)))

        app.start_recording()

        assert calls == [
            ("begin", "recording-startup"), ("context", None), ("capture", None),
            ("indicator", "listening"), ("end", "recording-startup"),
        ]
        assert app.app_state == AppState.RECORDING

    @pytest.mark.parametrize("failure", ["no_model", "mic_failure"])
    def test_macos_startup_activity_is_released_on_early_exit(self, app, monkeypatch, failure):
        from wayfinder.core import setup
        from wayfinder.utils import macos_activity

        calls = []
        monkeypatch.setattr(wayfinder_main, "IS_MACOS", True)
        monkeypatch.setattr(wayfinder_main, "IS_WINDOWS", False)
        monkeypatch.setattr(WApp, "_gamer_profile_now", lambda self: None)
        monkeypatch.setattr(macos_activity, "begin", lambda key, reason: calls.append(("begin", key)) or True)
        monkeypatch.setattr(macos_activity, "end", lambda key: calls.append(("end", key)))
        if failure == "no_model":
            monkeypatch.setattr(setup, "check_whisper_model", lambda config: SimpleNamespace(installed=False))
        else:
            def fail():
                raise RuntimeError("no microphone")

            monkeypatch.setattr(app.recorder, "start", fail)

        app.start_recording()

        assert calls == [("begin", "recording-startup"), ("end", "recording-startup")]

    def test_linux_has_no_new_native_startup_activity(self, app, monkeypatch, capsys):
        from wayfinder.utils import macos_activity

        monkeypatch.setattr(wayfinder_main, "IS_MACOS", False)
        monkeypatch.setattr(wayfinder_main, "IS_WINDOWS", False)
        monkeypatch.setattr(macos_activity, "begin", lambda *args: pytest.fail("Mac activity on Linux"))
        app.start_recording()
        assert app.recorder.started
        assert "[Recording Start]" not in capsys.readouterr().out

    def test_simple_mode_transitions_to_recording_and_starts_recorder(self, app):
        app.config["chunked_mode"] = "off"
        app.on_hotkey()  # from IDLE
        assert app.app_state == AppState.RECORDING
        assert app.states == [AppState.RECORDING]
        assert app.recorder.started is True
        # This matches the pure state machine's IDLE --hotkey--> RECORDING edge.
        assert get_next_state(CoreState.IDLE, "hotkey") == CoreState.RECORDING

    def test_start_bumps_session_generation(self, app):
        before = app.session_generation
        app.start_recording()
        assert app.session_generation == before + 1

    def test_start_shows_listening_overlay(self, app):
        app.start_recording()
        assert ("show", "listening") in app.overlay_controller.commands

    def test_chunked_mode_creates_chunked_recorder(self, app, monkeypatch):
        app.config["chunked_mode"] = "on"
        created = {}

        def fake_chunked(**kwargs):
            rec = FakeChunkedRecorder(**{k: v for k, v in kwargs.items()
                                          if k in ("duration", "peak", "chunk_count")})
            created["rec"] = rec
            created["kwargs"] = kwargs
            return rec

        monkeypatch.setattr(wayfinder_main, "ChunkedRecorder", fake_chunked)
        app.start_recording()
        assert app.app_state == AppState.RECORDING
        assert created["rec"].started is True
        assert app.chunked_recorder is created["rec"]
        # Chunk params come straight from config (single source of truth).
        assert created["kwargs"]["chunk_duration"] == app.config["chunk_duration"]
        assert created["kwargs"]["first_chunk_duration"] == app.config["chunk_duration"]
        assert created["kwargs"]["sample_rate"] == app.config["sample_rate"]

    def test_auto_mode_defers_first_chunk_to_threshold(self, app, monkeypatch):
        app.config["chunked_mode"] = "auto"
        app.config["chunk_auto_threshold"] = 30
        created = {}

        def fake_chunked(**kwargs):
            created["kwargs"] = kwargs
            created["rec"] = FakeChunkedRecorder()
            return created["rec"]

        monkeypatch.setattr(wayfinder_main, "ChunkedRecorder", fake_chunked)

        app.start_recording()

        assert created["rec"].started is True
        assert created["kwargs"]["chunk_duration"] == 15
        assert created["kwargs"]["first_chunk_duration"] == 30

    def test_free_tier_stale_chunked_setting_fails_closed(self, app):
        """An old/edited config cannot cross the Ultra execution boundary."""
        app.config["chunked_mode"] = "on"
        app.feature_gate = SimpleNamespace(has_feature=lambda _feature_id: False)

        app.start_recording()

        assert app.recorder.started is True
        assert app.chunked_recorder is None
        assert any("unavailable on Free" in message for message in app.logs)

    def test_broken_feature_gate_fails_closed(self, app):
        app.config["chunked_mode"] = "on"

        def broken_gate(_feature_id):
            raise RuntimeError("license store unavailable")

        app.feature_gate = SimpleNamespace(has_feature=broken_gate)
        app.start_recording()

        assert app.recorder.started is True
        assert app.chunked_recorder is None

    def test_remote_backend_skips_chunked_mode(self, app):
        # Cloud whisper backends handle long audio natively → simple recorder even
        # with chunked_mode on.
        app.config["chunked_mode"] = "on"
        app.config["transcription_backend"] = "groq_whisper"
        app.start_recording()
        assert app.recorder.started is True
        assert app.chunked_recorder is None

    def test_recorder_start_failure_routes_to_error(self, app, monkeypatch):
        app.config["chunked_mode"] = "off"

        def boom():
            raise RuntimeError("no mic")

        monkeypatch.setattr(app.recorder, "start", boom)
        app.start_recording()
        # on_error logged; state never advanced past the RECORDING it optimistically set,
        # but the error path funnels through _finish_injection → IDLE.
        app.run_after()
        assert any("no mic" in m for m in app.logs)

    def test_start_failure_drops_stop_press_queued_during_blocked_open(
        self, app, monkeypatch
    ):
        """A stop press during a timed-out mic open must not replay as a new start."""
        app.config["chunked_mode"] = "off"
        starts = 0

        def boom():
            nonlocal starts
            starts += 1
            # Socket/hotkey listener can enqueue this while Tk is blocked in
            # recorder.start(). It is intended to stop, never to start again.
            app.event_queue.put((wayfinder_main.EventType.HOTKEY_PRESSED, None))
            raise TimeoutError("audio device open exceeded 4s")

        monkeypatch.setattr(app.recorder, "start", boom)
        app.start_recording()
        app.pump_events()

        assert starts == 1
        assert app.app_state == AppState.IDLE
        # macOS/Windows open the mic BEFORE showing RECORDING (no lost first
        # words), so a failed open goes straight to the error; Linux shows it first.
        expected = 0 if (wayfinder_main.IS_MACOS or wayfinder_main.IS_WINDOWS) else 1
        assert app.states.count(AppState.RECORDING) == expected


# ===========================================================================
# stop_recording_and_process — simple path
# ===========================================================================

class TestStopSimplePath:
    def _record(self, app):
        app.config["chunked_mode"] = "off"
        app.start_recording()
        return app.session_generation

    def test_processing_state_and_transcription_submitted(self, app, monkeypatch):
        monkeypatch.setattr(wayfinder_main, "transcribe_with_config",
                            lambda path, cfg, **k: "hello world")
        self._record(app)
        app.stop_recording_and_process()
        assert AppState.PROCESSING in app.states
        # transcribe_and_inject ran (sync executor) and emitted a terminal event.
        et, data = app.event_queue.get_nowait()
        assert et == wayfinder_main.EventType.TRANSCRIPTION_DONE
        text, gen = app._split_gen(data)
        assert text == "hello world"

    def test_too_short_recording_errors_and_does_not_transcribe(self, app, monkeypatch):
        transcribed = {"called": False}
        monkeypatch.setattr(wayfinder_main, "transcribe_with_config",
                            lambda *a, **k: transcribed.update(called=True) or "x")
        app.recorder = FakeRecorder(duration=0.1)  # below min_recording_duration
        self._record(app)
        app.stop_recording_and_process()
        assert transcribed["called"] is False
        assert app.recorder.cleaned is True
        assert any("Too short" in m for m in app.logs)

    def test_silent_recording_errors_and_does_not_transcribe(self, app, monkeypatch):
        transcribed = {"called": False}
        monkeypatch.setattr(wayfinder_main, "transcribe_with_config",
                            lambda *a, **k: transcribed.update(called=True) or "x")
        # Long enough, but peak below the silence guard → whisper would hallucinate.
        app.recorder = FakeRecorder(duration=3.0, peak=wayfinder_main.SILENCE_PEAK_THRESHOLD / 2)
        self._record(app)
        app.stop_recording_and_process()
        assert transcribed["called"] is False
        assert app.recorder.cleaned is True
        # The silence message names the device / points at Settings → Microphone.
        assert any("audio" in m.lower() or "mic" in m.lower() for m in app.logs)


# ===========================================================================
# Full happy path: record → transcribe → paste
# ===========================================================================

class TestHappyPath:
    def test_full_pipeline_states_and_injection_handoff(self, app, monkeypatch):
        injected = []
        monkeypatch.setattr(wayfinder_main, "transcribe_with_config",
                            lambda path, cfg, **k: "Hello there, friend.")
        monkeypatch.setattr(wayfinder_main, "inject_text",
                            lambda text, **k: injected.append(text))

        app.config["chunked_mode"] = "off"

        # 1) hotkey from IDLE → RECORDING
        app.on_record_button()
        assert app.app_state == AppState.RECORDING

        # 2) hotkey again → PROCESSING, transcription runs, TRANSCRIPTION_DONE queued
        app.on_record_button()
        assert app.app_state == AppState.PROCESSING

        # 3) dispatch the transcription event → PASTING, injection runs → INJECTION_DONE
        app.pump_events()
        # 4) the min-display-time reset was scheduled via after(); fire it → IDLE
        app.run_after()
        app.pump_events()
        app.run_after()

        assert app.app_state == AppState.IDLE
        # The exact record→paste transition ladder, in order.
        assert app.states == [
            AppState.RECORDING,
            AppState.PROCESSING,
            AppState.PASTING,
            AppState.IDLE,
        ]
        # The injector received the final text unchanged (single injection).
        assert injected == ["Hello there, friend."]

    def test_multiline_transcript_flattened_before_injection(self, app, monkeypatch):
        # do_inject collapses newlines/whitespace so ydotool never sends Enter.
        injected = []
        monkeypatch.setattr(wayfinder_main, "inject_text",
                            lambda text, **k: injected.append(text))
        app.update_state(AppState.PASTING)
        app.do_inject("line one\nline two   \r\n  end", app.session_generation)
        app.pump_events()
        assert injected == ["line one line two end"]

    @pytest.mark.parametrize("game_mode, style_keeps, routes", [
        (False, True, ["paste"]),   # Email: its own lines, as a paste
        (True, True, ["type"]),     # a game gets one line, whatever the style
        (False, False, ["type"]),   # every other style
    ])
    def test_email_line_breaks_only_ever_travel_as_a_paste(
        self, app, monkeypatch, game_mode, style_keeps, routes
    ):
        import wayfinder.core.injector as injector
        import wayfinder.core.postprocessor as postprocessor
        email, calls = "Hi Bo,\n\nSee you at six.\n\nAnn", []
        monkeypatch.setattr(postprocessor, "keeps_line_breaks", lambda _cfg: style_keeps)
        monkeypatch.setattr(injector, "inject_text_with_line_breaks",
                            lambda text, flat, **_k: calls.append(("paste", text, flat)))
        monkeypatch.setattr(wayfinder_main, "inject_text",
                            lambda text, **_k: calls.append(("type", text)))
        app._game_mode = game_mode

        app.on_transcription_done(email, app.session_generation)
        app.pump_events()

        flat = "Hi Bo, See you at six. Ann"
        assert [c[0] for c in calls] == routes
        assert calls[0][1:] == ((email, flat) if routes == ["paste"] else (flat,))
        assert app.last_transcription == (email if style_keeps else flat)

    def test_a_game_that_gets_the_normal_delivery_still_gets_one_line(self, app, monkeypatch):
        import wayfinder.core.injector as injector
        import wayfinder.core.postprocessor as postprocessor
        calls = []
        monkeypatch.setattr(postprocessor, "keeps_line_breaks", lambda _cfg: True)
        monkeypatch.setattr(injector, "inject_text_with_line_breaks",
                            lambda text, _flat, **_k: calls.append(("paste", text)) or "")
        monkeypatch.setattr(wayfinder_main, "inject_text",
                            lambda text, **_k: calls.append(("type", text)))
        monkeypatch.setattr(wayfinder_main, "_IS_LINUX", True)
        app.config["gamer_mode"] = True
        for answer, expected in ((None, ("type", "Hi Bo, bye.")), (False, ("paste", "Hi Bo,\n\nbye."))):
            app._inject_into_game_chat = lambda _text, _gen=None, answer=answer: answer
            app.update_state(AppState.PASTING)
            app.do_inject("Hi Bo,\n\nbye.", app.session_generation)
            app.pump_events()
            assert calls.pop() == expected and not calls

    def test_the_user_reads_how_an_email_went(self, app, monkeypatch):
        import wayfinder.core.injector as injector
        import wayfinder.core.postprocessor as postprocessor
        logs = []
        monkeypatch.setattr(postprocessor, "keeps_line_breaks", lambda _cfg: True)
        monkeypatch.setattr(injector, "inject_text_with_line_breaks",
                            lambda *_a, **_k: "Email typed on one line")
        monkeypatch.setattr(app, "log", logs.append)
        app.update_state(AppState.PASTING)
        app.do_inject("Hi Bo,\n\nbye.", app.session_generation)
        app.pump_events()
        assert any("Email typed on one line" in line for line in logs)

    def test_raw_transcript_flattens_line_breaks_for_history_and_injection(
        self, app, monkeypatch
    ):
        injected = []
        monkeypatch.setattr(wayfinder_main, "inject_text",
                            lambda text, **_k: injected.append(text))
        app.config["raw_transcription"] = True
        app._raw_transcription_for_session = True
        raw = "  A, B, C\r\nD, E\u2028F  "

        app.on_transcription_done(raw, app.session_generation)
        app.pump_events()

        assert app.last_transcription == "  A, B, C D, E F  "
        assert injected == ["  A, B, C D, E F  "]

    def test_raw_injection_flattens_line_breaks_even_without_handoff(
        self, app, monkeypatch
    ):
        injected = []
        monkeypatch.setattr(wayfinder_main, "inject_text",
                            lambda text, **_k: injected.append(text))
        app.config["raw_transcription"] = True
        app._raw_transcription_for_session = True
        app.update_state(AppState.PASTING)

        app.do_inject("first\r\nsecond\nthird\u2029fourth", app.session_generation)
        app.pump_events()

        assert injected == ["first second third fourth"]

    def test_tray_only_controller_receives_recording_and_processing_states(
        self, app
    ):
        app._use_pyqt_overlay = False
        app.indicator = None
        app.overlay_controller.tray_only = True

        assert app._set_status_indicator("listening") is True
        assert app._set_status_indicator("processing") is True

        assert app.overlay_controller.commands == [
            ("show", "listening"),
            ("update", "processing"),
        ]

    def test_focus_change_respects_the_text_box_selected_while_processing(
        self, app, monkeypatch
    ):
        calls = []
        app._inject_target_window = "record-start-window"
        monkeypatch.setattr(
            wayfinder_main,
            "inject_text",
            lambda text, **kwargs: calls.append((text, kwargs)),
        )
        import wayfinder.core.injector as injector
        monkeypatch.setattr(injector, "get_active_window", lambda: "current-window")
        monkeypatch.setattr(
            "wayfinder.utils.platform.get_text_injector", lambda: "xdotool"
        )

        app.do_inject("type into the selected box", app.session_generation)

        assert calls[0][1]["target_window"] is None
        assert any("respecting current window" in message for message in app.logs)

    def test_record_start_window_is_only_fallback_when_focus_query_fails(
        self, app, monkeypatch
    ):
        calls = []
        app._inject_target_window = "record-start-window"
        monkeypatch.setattr(
            wayfinder_main,
            "inject_text",
            lambda text, **kwargs: calls.append((text, kwargs)),
        )
        import wayfinder.core.injector as injector
        monkeypatch.setattr(injector, "get_active_window", lambda: None)
        monkeypatch.setattr(
            "wayfinder.utils.platform.get_text_injector", lambda: "xdotool"
        )

        app.do_inject("use the safe fallback", app.session_generation)

        assert calls[0][1]["target_window"] == "record-start-window"

    def test_auto_enter_waits_for_final_text_then_target_settle(
        self, app, monkeypatch
    ):
        events = []
        app.config["press_enter_after_dictation"] = True
        app._inject_target_window = "window-42"

        monkeypatch.setattr(
            wayfinder_main,
            "inject_text",
            lambda text, **_kwargs: events.append(("inject", text)),
        )
        import time as time_module
        monkeypatch.setattr(
            time_module, "sleep", lambda seconds: events.append(("sleep", seconds))
        )
        import wayfinder.core.injector as injector
        monkeypatch.setattr(injector, "get_active_window", lambda: "window-42")
        monkeypatch.setattr(injector, "press_enter", lambda **_k: events.append(("enter", None)))
        monkeypatch.setattr(
            "wayfinder.utils.platform.get_text_injector", lambda: "ydotool"
        )

        app.do_inject("final processed text", app.session_generation)

        # Linux lets focus settle 80ms before pasting; macOS has nothing to
        # settle (non-activating pill, hotkey never moves focus).
        settle = [] if wayfinder_main.IS_MACOS else [("sleep", 0.08)]
        assert events == settle + [
            ("inject", "final processed text"),
            ("sleep", wayfinder_main._AUTO_ENTER_SETTLE_S),
            ("enter", None),
        ]
        assert any("after 350ms settle" in message for message in app.logs)

    def test_auto_enter_is_after_post_processing_in_full_pipeline(
        self, app, monkeypatch
    ):
        events = []
        app.config["post_processing_enabled"] = True
        app.config["press_enter_after_dictation"] = True

        def transcribe_and_postprocess(_path, config, **_kwargs):
            assert config["post_processing_enabled"] is True
            events.append("post-process")
            return "cleaned final prompt"

        monkeypatch.setattr(
            wayfinder_main, "transcribe_with_config", transcribe_and_postprocess
        )
        monkeypatch.setattr(
            wayfinder_main,
            "inject_text",
            lambda text, **_kwargs: events.append(f"inject:{text}"),
        )
        import time as time_module
        monkeypatch.setattr(time_module, "sleep", lambda _seconds: None)
        import wayfinder.core.injector as injector
        monkeypatch.setattr(injector, "get_active_window", lambda: "window-42")
        monkeypatch.setattr(injector, "press_enter", lambda **_k: events.append("enter"))
        monkeypatch.setattr(
            "wayfinder.utils.platform.get_text_injector", lambda: "ydotool"
        )

        app.transcribe_and_inject("/tmp/fake-auto-enter.wav", app.session_generation)
        app.pump_events()

        assert events == [
            "post-process",
            "inject:cleaned final prompt",
            "enter",
        ]

    def test_auto_enter_skips_if_focus_changes_during_settle(
        self, app, monkeypatch
    ):
        app.config["press_enter_after_dictation"] = True
        app._inject_target_window = "window-42"
        windows = iter(("window-42", "window-99"))
        entered = []

        monkeypatch.setattr(wayfinder_main, "inject_text", lambda *_a, **_k: None)
        import time as time_module
        monkeypatch.setattr(time_module, "sleep", lambda _seconds: None)
        import wayfinder.core.injector as injector
        monkeypatch.setattr(injector, "get_active_window", lambda: next(windows))
        monkeypatch.setattr(injector, "press_enter", lambda **_k: entered.append(True))
        monkeypatch.setattr(
            "wayfinder.utils.platform.get_text_injector", lambda: "ydotool"
        )

        app.do_inject("do not submit to the next window", app.session_generation)

        assert entered == []
        assert any("focus changed" in message for message in app.logs)

    @pytest.mark.parametrize("at", ["paste", "enter"])
    def test_a_reset_during_the_injectors_wait_injects_and_emits_nothing(
            self, app, monkeypatch, at):
        # Sol mac r11: do_inject checked the generation before the injector,
        # which then waited for the hotkey's modifiers and pasted anyway.
        import queue
        import time as time_module
        import wayfinder.core.injector as injector
        app.config["press_enter_after_dictation"] = True
        pasted, entered = [], []

        def reset():   # Escape, while the injector waits
            app.session_generation += 1

        def inject(text, cancelled=None, **_kwargs):
            if at == "paste":
                reset()
            if cancelled():
                raise injector.InjectionCancelled("the dictation was retired: nothing injected")
            pasted.append(text)

        def enter(cancelled=None):
            reset()
            if cancelled():
                raise injector.InjectionCancelled("the dictation was retired: nothing injected")
            entered.append(True)

        monkeypatch.setattr(wayfinder_main, "inject_text", inject)
        monkeypatch.setattr(time_module, "sleep", lambda _seconds: None)
        monkeypatch.setattr(injector, "get_active_window", lambda: "window-42")
        monkeypatch.setattr(injector, "press_enter", enter)
        monkeypatch.setattr("wayfinder.utils.platform.get_text_injector", lambda: "ydotool")
        app.do_inject("retired words", app.session_generation)
        emitted = []
        while True:
            try:
                emitted.append(app.event_queue.get_nowait()[0])
            except queue.Empty:
                break
        assert pasted == ([] if at == "paste" else ["retired words"])
        assert entered == []
        assert wayfinder_main.EventType.INJECTION_ERROR not in emitted
        assert wayfinder_main.EventType.INJECTION_DONE not in emitted
        assert not any("Auto-Enter failed" in message for message in app.logs)

    def test_a_reset_during_a_game_chat_send_pastes_nothing(self, app, monkeypatch):
        # Sol mac r11: a game chat opens the chat box, then pastes and sends;
        # each of those asks the dictation's generation through the scope.
        import queue
        import wayfinder.core.injector as injector
        app.config["gamer_mode"] = True
        pasted = []

        def game_chat(text, gen):
            app.session_generation += 1     # Escape, while the chat box opened
            injector._refuse_if_cancelled()  # the paste's own check
            pasted.append(text)
            return True

        app._inject_into_game_chat = game_chat
        monkeypatch.setattr(wayfinder_main, "inject_text", lambda *a, **k: pytest.fail("typed"))
        monkeypatch.setattr("wayfinder.utils.platform.get_text_injector", lambda: "ydotool")
        app.do_inject("retired words", app.session_generation)
        emitted = []
        while True:
            try:
                emitted.append(app.event_queue.get_nowait()[0])
            except queue.Empty:
                break
        assert pasted == []
        assert wayfinder_main.EventType.INJECTION_ERROR not in emitted
        assert wayfinder_main.EventType.INJECTION_DONE not in emitted
        assert getattr(injector._injection, "cancelled", None) is None

# ===========================================================================
# Failure / empty paths — must recover state and NOT inject
# ===========================================================================

class TestFailurePaths:
    def test_welcome_receives_errors_that_its_covering_pane_would_hide(self, app):
        received = []
        app._welcome_active = True
        app._welcome_pane = SimpleNamespace(receive_error=received.append)

        app.on_error("No speech detected", app.session_generation)
        app.run_after()

        assert received == ["No speech detected — try again, a bit closer to the mic."]

    def test_transcription_exception_recovers_without_injecting(self, app, monkeypatch):
        injected = []
        monkeypatch.setattr(wayfinder_main, "inject_text",
                            lambda text, **k: injected.append(text))

        def boom(path, cfg, **k):
            raise RuntimeError("whisper crashed")

        monkeypatch.setattr(wayfinder_main, "transcribe_with_config", boom)

        app.config["chunked_mode"] = "off"
        app.on_record_button()   # RECORDING
        app.on_record_button()   # PROCESSING → transcribe (raises) → TRANSCRIPTION_ERROR
        app.pump_events()
        app.run_after()
        app.pump_events()
        app.run_after()

        assert injected == []                     # nothing typed
        assert app.app_state == AppState.IDLE      # recovered
        assert AppState.PASTING not in app.states  # never reached the paste state
        assert any("whisper crashed" in m for m in app.logs)

    def test_empty_transcription_errors_and_skips_injection(self, app, monkeypatch):
        injected = []
        monkeypatch.setattr(wayfinder_main, "inject_text",
                            lambda text, **k: injected.append(text))
        app.on_transcription_done("   ", app.session_generation)  # whitespace only
        app.run_after()
        assert injected == []
        assert app.app_state == AppState.IDLE
        assert AppState.PASTING not in app.states

    def test_stale_transcription_is_dropped(self, app, monkeypatch):
        injected = []
        monkeypatch.setattr(wayfinder_main, "inject_text",
                            lambda text, **k: injected.append(text))
        stale_gen = app.session_generation
        app.session_generation += 1  # a newer recording superseded this one
        app.on_transcription_done("late result", stale_gen)
        assert injected == []
        assert app.states == []  # no transition at all for a superseded session

    def test_stale_injection_is_dropped(self, app, monkeypatch):
        injected = []
        monkeypatch.setattr(wayfinder_main, "inject_text",
                            lambda text, **k: injected.append(text))
        stale_gen = app.session_generation
        app.session_generation += 1
        app.do_inject("late text", stale_gen)
        assert injected == []


class TestCleanupControls:
    def test_defaults_preserve_existing_filter_but_leave_raw_off(self):
        from wayfinder.config import DEFAULT_CONFIG

        assert DEFAULT_CONFIG["collapse_whisper_repetitions"] is True
        assert DEFAULT_CONFIG["raw_transcription"] is False

    def test_switches_persist_separately_and_raw_choice_is_session_stable(
        self, app, monkeypatch
    ):
        saves = []
        monkeypatch.setattr(wayfinder_main, "save_config",
                            lambda config: saves.append(dict(config)))
        app.raw_transcription_var = SimpleNamespace(get=lambda: True)
        app.repetition_cleanup_var = SimpleNamespace(get=lambda: False)

        WApp._on_raw_transcription_changed(app)
        WApp._on_repetition_cleanup_changed(app)

        assert app.config["raw_transcription"] is True
        assert app.config["collapse_whisper_repetitions"] is False
        assert len(saves) == 2
        app._raw_transcription_for_session = False
        assert WApp._raw_session_enabled(app) is False
        app._raw_transcription_for_session = True
        assert WApp._raw_session_enabled(app) is True

    def test_raw_hides_bypassed_controls_and_restores_saved_choices(self, app):
        class Packed:
            def __init__(self):
                self.managed = True
                self.last_pack = None

            def pack_forget(self):
                self.managed = False

            def winfo_manager(self):
                return "pack" if self.managed else ""

            def pack(self, **kwargs):
                self.managed = True
                self.last_pack = kwargs

        style, games, history = Packed(), Packed(), Packed()
        repetition, postproc, corrections, save_row = (
            Packed(), Packed(), Packed(), Packed()
        )
        app.tab_buttons = {"style": style, "games": games, "history": history}
        app._repetition_cleanup_row = repetition
        app._postproc_controls_frame = postproc
        app._vocabulary_corrections_section = corrections
        app._vocabulary_save_row = save_row

        app.config["raw_transcription"] = True
        WApp._refresh_raw_settings_visibility(app)
        assert not any((style.managed, repetition.managed,
                        postproc.managed, corrections.managed))

        app.config["raw_transcription"] = False
        WApp._refresh_raw_settings_visibility(app)
        assert all((style.managed, repetition.managed,
                    postproc.managed, corrections.managed))
        assert style.last_pack["before"] is games
        assert repetition.last_pack["before"] is postproc
        assert corrections.last_pack["before"] is save_row

    def test_recording_snapshots_raw_choice_for_its_transcription(self, app):
        app.config["raw_transcription"] = True
        app.config["output_tone"] = "dev"
        app.config["prompt"] = wayfinder_main.TONE_PROMPTS["dev"]
        app.config["vocabulary_replacements"] = [["heard", "write"]]
        app.start_recording()
        assert app._raw_transcription_for_session is True

        app.config["raw_transcription"] = False  # changed while recording
        asr_config = WApp._asr_config_for_dictation(app)
        assert asr_config["raw_transcription"] is True
        assert asr_config["output_tone"] == "minimal"
        assert asr_config["prompt"] == wayfinder_main.TONE_PROMPTS["minimal"]
        assert asr_config["vocabulary_replacements"] == []
        assert app.config["output_tone"] == "dev"  # saved preference survives


# ===========================================================================
# Chunked finalize
# ===========================================================================

class TestChunkedFinalize:
    def test_combines_chunks_in_order_and_emits_once(self, app, monkeypatch):
        app.config["post_processing_enabled"] = False
        store = ["First chunk.", "Second chunk.", "Third chunk."]
        app.chunk_transcriptions = store
        rec = FakeChunkedRecorder()
        gen = app.session_generation

        app._finalize_chunked_transcription(len(store), gen, store, rec)

        # Exactly one terminal event, carrying the ordered combination.
        events = []
        while True:
            try:
                events.append(app.event_queue.get_nowait())
            except queue.Empty:
                break
        assert len(events) == 1
        et, data = events[0]
        assert et == wayfinder_main.EventType.CHUNKED_TRANSCRIPTION_DONE
        text, out_gen = app._split_gen(data)
        assert text == "First chunk. Second chunk. Third chunk."
        assert out_gen == gen
        assert rec.cleaned is True

    def test_post_processing_applied_once_to_combined_text(self, app, monkeypatch):
        app.config["post_processing_enabled"] = True
        calls = []

        def fake_pp(text, cfg):
            calls.append(text)
            return text.upper()

        import wayfinder.core.postprocessor as _pp
        monkeypatch.setattr(_pp, "process_with_config", fake_pp)

        store = ["alpha", "beta"]
        app.chunk_transcriptions = store
        gen = app.session_generation
        app._finalize_chunked_transcription(len(store), gen, store, FakeChunkedRecorder())

        # Post-processed exactly once, on the COMBINED text (not per-chunk).
        assert calls == ["alpha beta"]
        et, data = app.event_queue.get_nowait()
        text, _ = app._split_gen(data)
        assert text == "ALPHA BETA"

    def test_overlap_between_chunks_is_deduplicated(self, app):
        app.config["post_processing_enabled"] = False
        # Boundary repeats "over the lazy" — must appear once in the result.
        store = [
            "the quick brown fox jumps over the lazy",
            "over the lazy dog and keeps running",
        ]
        app.chunk_transcriptions = store
        gen = app.session_generation
        app._finalize_chunked_transcription(len(store), gen, store, FakeChunkedRecorder())
        et, data = app.event_queue.get_nowait()
        text, _ = app._split_gen(data)
        assert text.lower().count("over the lazy") == 1
        assert text.endswith("dog and keeps running")

    def test_raw_chunks_join_the_seam_and_skip_cleanup_model(self, app, monkeypatch):
        from wayfinder.core import postprocessor

        app.config.update({
            "raw_transcription": True,
            "post_processing_enabled": True,
            "collapse_whisper_repetitions": False,
        })
        app._raw_transcription_for_session = True
        monkeypatch.setattr(postprocessor, "process_with_config",
                            lambda *_a, **_k: pytest.fail("Raw Transcript invoked cleanup"))
        store = ["first go go over the lazy", "over the lazy go go second"]

        app._finalize_chunked_transcription(
            len(store), app.session_generation, store, FakeChunkedRecorder()
        )

        event_type, data = app.event_queue.get_nowait()
        text, _ = app._split_gen(data)
        assert event_type == wayfinder_main.EventType.CHUNKED_TRANSCRIPTION_DONE
        assert text == "first go go over the lazy go go second"

    @pytest.mark.parametrize("recorded_overlap, expected", [
        (2.0, "first over the lazy second"),
        (0.0, "first over the lazy over the lazy second"),
    ])
    def test_raw_seam_join_uses_the_recording_overlap_not_later_settings(
        self, app, recorded_overlap, expected
    ):
        app.config.update({
            "raw_transcription": True,
            "chunk_overlap": 0 if recorded_overlap else 2,
        })
        app._raw_transcription_for_session = True
        store = ["first over the lazy", "over the lazy second"]

        app._finalize_chunked_transcription(
            len(store), app.session_generation, store,
            FakeChunkedRecorder(chunk_overlap=recorded_overlap),
        )

        event_type, data = app.event_queue.get_nowait()
        text, _ = app._split_gen(data)
        assert event_type == wayfinder_main.EventType.CHUNKED_TRANSCRIPTION_DONE
        assert text == expected

    def test_all_chunks_empty_emits_error(self, app):
        app.config["post_processing_enabled"] = False
        store = ["[empty]", "[error]"]
        app.chunk_transcriptions = store
        gen = app.session_generation
        app._finalize_chunked_transcription(len(store), gen, store, FakeChunkedRecorder())
        et, data = app.event_queue.get_nowait()
        assert et == wayfinder_main.EventType.TRANSCRIPTION_ERROR

    def test_superseded_session_bails_without_emitting(self, app):
        store = ["chunk a", "chunk b"]
        app.chunk_transcriptions = store
        stale_gen = app.session_generation
        app.session_generation += 1  # a newer recording started
        rec = FakeChunkedRecorder()
        app._finalize_chunked_transcription(len(store), stale_gen, store, rec)
        # No terminal event for the dead session...
        assert app.event_queue.empty()
        # ...but this session's own recorder is still cleaned up (no leak).
        assert rec.cleaned is True

    def test_timeout_with_missing_chunks_still_finalizes(self, app, monkeypatch):
        import itertools
        app.config["post_processing_enabled"] = False
        # Only 1 of 3 chunks ever arrived. Drive time forward so the wait loop
        # trips its 120s timeout immediately (no real sleeping).
        monkeypatch.setattr(wayfinder_main.time, "sleep", lambda *a: None)
        monkeypatch.setattr(wayfinder_main.time, "time",
                            lambda _c=itertools.chain([0.0], itertools.repeat(9999.0)): next(_c))
        store = ["only chunk", "", ""]
        app.chunk_transcriptions = store
        gen = app.session_generation
        app._finalize_chunked_transcription(3, gen, store, FakeChunkedRecorder())
        et, data = app.event_queue.get_nowait()
        text, _ = app._split_gen(data)
        assert et == wayfinder_main.EventType.CHUNKED_TRANSCRIPTION_DONE
        assert text == "only chunk"
        assert any("Timeout" in m for m in app.logs)

    def test_final_chunk_completion_is_detected_within_50ms(self, app, monkeypatch):
        """The finalizer must not add the old random half-second tail after ASR."""
        app.config["post_processing_enabled"] = False
        store = [""]
        sleeps = []

        def complete_during_wait(delay):
            sleeps.append(delay)
            store[0] = "ready now"

        monkeypatch.setattr(wayfinder_main.time, "sleep", complete_during_wait)
        app._finalize_chunked_transcription(
            1,
            app.session_generation,
            store,
            FakeChunkedRecorder(),
        )

        event_type, data = app.event_queue.get_nowait()
        text, _ = app._split_gen(data)
        assert event_type == wayfinder_main.EventType.CHUNKED_TRANSCRIPTION_DONE
        assert text == "ready now"
        assert sleeps == [0.05]


class TestKeepWhatWasHeard:
    """One stuck piece threw away the whole long dictation, and a failed piece
    left a silent gap in the typed text."""

    PART_MISSING = "Part of this dictation couldn't be transcribed. Please check the text."

    def _stuck(self, app, store, recorder):
        app.app_state = AppState.PROCESSING
        app.session_generation = 4
        app.chunk_transcriptions = store
        app.chunked_recorder = recorder
        app._on_processing_timeout(4, 120.0)

    def test_a_timeout_keeps_the_finished_chunks(self, app, monkeypatch):
        monkeypatch.setattr(wayfinder_main, "inject_text",
                            lambda *a, **k: pytest.fail("a timed-out dictation was typed"))
        store = ["one two three.", "four five six.", "seven eight nine.", ""]
        self._stuck(app, store, FakeChunkedRecorder())
        assert app.last_transcription == "one two three. four five six. seven eight nine."
        assert app.banners == [
            "This took too long. What Aura heard so far is on the Dictate tab."]
        assert app.session_generation == 5   # the late chunk is dropped

    def test_a_one_piece_timeout_never_shows_an_older_dictation(self, app):
        app.last_transcription = "the last text"
        self._stuck(app, ["an older chunked dictation"], None)
        assert app.last_transcription == "the last text"
        assert len(app.banners) == 1 and "Dictate tab" not in app.banners[0]

    @pytest.mark.parametrize("store, banners", [
        (["hello there.", "[error]", "general store."], [PART_MISSING]),
        (["hello there.", "[empty]", "general store."], []),
    ])
    def test_a_failed_chunk_is_named_after_typing(self, app, monkeypatch, store, banners):
        typed = []

        def inject(text, **_k):
            assert app.banners == [], "shown before the text was typed"
            typed.append(text)

        monkeypatch.setattr(wayfinder_main, "inject_text", inject)
        app.app_state = AppState.PROCESSING
        app._finalize_chunked_transcription(3, app.session_generation, store,
                                            FakeChunkedRecorder())
        app.pump_events()
        assert typed == ["hello there. general store."]
        assert app.banners == banners

    def test_every_chunk_failed_does_not_blame_the_microphone(self, app):
        app.app_state = AppState.PROCESSING
        app._finalize_chunked_transcription(1, app.session_generation, ["[error]"],
                                            FakeChunkedRecorder())
        app.pump_events()
        assert app.banners == ["This dictation couldn't be transcribed. Please try again."]

    def test_every_chunk_failed_names_the_reason(self, app, monkeypatch, tmp_path):
        """The general sentence hid "processor too old" and "engine missing"."""
        def fail(*_a, **_k):
            raise RuntimeError("whisper.cpp failed: ")

        monkeypatch.setattr(wayfinder_main, "transcribe_with_config", fail)
        monkeypatch.setattr(wayfinder_main, "IS_APPIMAGE", True)
        monkeypatch.setattr(wayfinder_main, "processor_problem", lambda: "This processor is too old.")
        monkeypatch.setattr(app, "_error_guidance",
                            lambda m: wayfinder_main.WayfinderApp._error_guidance(app, m),
                            raising=False)
        app.app_state = AppState.PROCESSING
        store = []
        app._transcribe_chunk(str(tmp_path / "chunk.wav"), 0, app.session_generation, store)
        app._finalize_chunked_transcription(1, app.session_generation, store,
                                            FakeChunkedRecorder())
        app.pump_events()
        assert app.banners == ["This processor is too old."]


class TestLostMicrophone:
    """The counter ran on the clock, so an unplugged microphone went unnoticed
    and everything said after it was lost without a word."""

    NOTICE = ("Your microphone stopped sending sound (unplugged or muted). "
              "Aura typed what it heard until then.")

    def _tick(self, app, times, on_tick=lambda: None):
        for _ in range(times):
            on_tick()
            app.run_after()

    @pytest.mark.parametrize("chunked", [False, True])
    def test_a_recording_without_new_sound_is_typed_once(self, app, monkeypatch, chunked):
        typed = []
        monkeypatch.setattr(wayfinder_main, "inject_text", lambda text, **_k: typed.append(text))
        monkeypatch.setattr(wayfinder_main, "transcribe_with_config",
                            lambda *_a, **_k: "what was heard")
        closed = []   # what was typed when the dead stream was closed
        app.warm_mic.close = lambda: closed.append(list(typed))
        rec = FakeRecorder(duration=1.0)
        app.recorder = rec
        if chunked:
            app.config["chunked_mode"] = "on"
            rec = FakeChunkedRecorder(duration=1.0, chunk_count=0)
            monkeypatch.setattr(wayfinder_main, "ChunkedRecorder", lambda **_k: rec)

        def grow():
            rec._duration += 1.0

        app.start_recording()
        self._tick(app, 5, grow)
        self._tick(app, 2)
        assert app.app_state == AppState.RECORDING, "two quiet seconds are not a loss"
        self._tick(app, 1)
        assert rec.stopped and AppState.PROCESSING in app.states
        assert closed == [], "a close that hangs restarts Aura on a Mac"
        app.pump_events()
        self._tick(app, 5)
        assert typed == ["what was heard"]
        assert app.states.count(AppState.PROCESSING) == 1
        assert app.banners == [self.NOTICE]
        assert closed == [["what was heard"]]

    @pytest.mark.parametrize("mac, seconds, lost", [
        (True, 11, True), (True, 8, False), (False, 11, False)])
    def test_exact_zeros_after_sound_end_a_recording_on_the_mac(
            self, app, monkeypatch, mac, seconds, lost):
        """macOS delivers exact zeros, not nothing, once the microphone is gone."""
        import numpy as np

        from wayfinder.core.recorder import AudioRecorder, ChunkedRecorder

        monkeypatch.setattr(wayfinder_main, "IS_MACOS", mac)
        clock = [100.0]
        monkeypatch.setattr("wayfinder.core.recorder.time",
                            SimpleNamespace(monotonic=lambda: clock[0]))
        for rec in (AudioRecorder(), ChunkedRecorder(on_chunk_ready=lambda *_a: None)):
            zeros, voice = np.zeros(160, np.float32), np.full(160, 0.2, np.float32)
            rec._audio_callback(zeros, 160, None, None)
            assert rec.zeros_since is None, "zeros before any sound are a slow start"
            rec._audio_callback(voice, 160, None, None)
            rec._audio_callback(zeros, 160, None, None)
            now = clock[0]
            clock[0] += seconds
            rec._audio_callback(zeros, 160, None, None)
            app.recorder, app.chunked_recorder = rec, None
            with monkeypatch.context() as m:
                m.setattr(wayfinder_main.time, "monotonic", lambda: now + seconds)
                gone = wayfinder_main.WayfinderApp._microphone_went_quiet(app)
            assert gone is lost
            rec._audio_callback(voice, 160, None, None)
            assert rec.zeros_since is None, "unmuted in time: go on"

    @pytest.mark.parametrize("growth", [1.0, 0.0], ids=["silence", "nothing yet"])
    def test_a_quiet_or_slow_microphone_is_left_alone(self, app, growth):
        # Silence still arrives as data; a Bluetooth headset may start late.
        app.recorder = FakeRecorder(duration=0.0, peak=0.0)

        def grow():
            app.recorder._duration += growth

        app.start_recording()
        self._tick(app, 10, grow)
        assert app.app_state == AppState.RECORDING
        assert app.banners == []


class TestResetDuringALongRequest:
    """The old request kept the only worker, so the next dictation timed out unheard."""

    def test_the_next_dictation_does_not_wait_for_it(self, app, monkeypatch):
        from concurrent.futures import ThreadPoolExecutor

        old_request, heard = threading.Event(), threading.Event()
        calls = []

        def transcribe(*_a, **_k):
            calls.append(True)
            if len(calls) == 1:
                old_request.wait(10)
                return "old words"
            heard.set()
            return "new words"

        monkeypatch.setattr(wayfinder_main, "transcribe_with_config", transcribe)
        app.warm_mic.close = lambda: None
        app.overlay_controller._stop_audio_polling = lambda: None
        app.overlay_controller.refresh = lambda: True
        first_worker = app.executor = ThreadPoolExecutor(max_workers=1)
        try:
            app.start_recording()
            app.stop_recording_and_process()
            app._do_force_reset()
            assert app.app_state == AppState.IDLE
            app.start_recording()
            app.stop_recording_and_process()
            assert heard.wait(5), "the new dictation waits behind the abandoned one"
        finally:
            old_request.set()
            first_worker.shutdown()
            app.executor.shutdown()
        app.executor = SyncExecutor()   # for the typing
        app.pump_events()
        assert app.last_transcription == "new words"


class TestFullDisk:
    """A full disk was reported as "No speech detected"."""

    FULL = ("Your disk is full, so this dictation couldn't be saved. "
            "Free some space and try again.")
    END_LOST = ("Your disk is full, so the end of this dictation couldn't be saved. "
                "Free some space before you dictate again.")

    @pytest.fixture
    def disk(self, monkeypatch, tmp_path):
        """A disk with room for ``disk.room`` more WAV files, then half of one."""
        import errno

        from wayfinder.core import recorder as rec

        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        real_open = wave.open
        state = SimpleNamespace(room=0)

        def full_open(path, mode):
            if state.room > 0:
                state.room -= 1
                return real_open(path, mode)
            with open(path, "wb") as f:
                f.write(b"half a recording")
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(rec, "wave", SimpleNamespace(open=full_open, Error=wave.Error))
        from wayfinder.utils.fs_security import get_app_temp_dir
        state.files = lambda: list(get_app_temp_dir().iterdir())
        return state

    def _recorder(self, app, chunked, seconds):
        import numpy as np

        from wayfinder.core.recorder import AudioRecorder, ChunkedRecorder

        rate = 16000
        t = np.arange(int(rate * seconds)) / rate
        # Loud and quiet stretches, like speech.
        audio = (np.random.default_rng(1).normal(0, 0.2, t.size)
                 * (np.sin(2 * np.pi * 1.5 * t) > 0)).astype(np.float32)
        warm = SimpleNamespace(release=lambda: None)
        if chunked:
            app.chunked_recorder = recorder = ChunkedRecorder(warm_mic=warm, chunk_duration=15.0)
            recorder._buffer = [audio]
        else:
            app.recorder = recorder = AudioRecorder(warm_mic=warm)
            recorder.frames = [audio]
        recorder._active = True
        app.app_state = AppState.RECORDING
        return recorder

    @pytest.mark.parametrize("chunked", [False, True])
    def test_the_message_names_the_disk_and_nothing_is_left(self, app, disk, chunked):
        self._recorder(app, chunked, 20)
        app.stop_recording_and_process()
        app.pump_events()
        assert app.banners == [self.FULL]
        assert disk.files() == []

    def test_a_lost_end_is_named_after_the_beginning_is_typed(self, app, disk, monkeypatch):
        typed = []
        monkeypatch.setattr(wayfinder_main, "inject_text", lambda text, **_k: typed.append(text))
        disk.room = 1
        recorder = self._recorder(app, True, 25)
        recorder.on_chunk_ready = lambda path, index: app.chunk_transcriptions.append("the start")
        app.stop_recording_and_process()
        app.pump_events()
        assert typed == ["the start"]
        assert app.banners == [self.END_LOST]
        assert disk.files() == []

    def test_a_chunk_saved_on_a_later_try_is_no_loss(self, app, disk):
        recorder = self._recorder(app, True, 15)
        recorder._emit_ready_chunks()
        assert recorder.disk_full and disk.files() == []
        disk.room = 1
        recorder._emit_ready_chunks()
        assert not recorder.disk_full and len(disk.files()) == 1

    @pytest.mark.parametrize("free, banners", [
        (49_000_000, ["Your disk is almost full. A long dictation may not be saved."]),
        (51_000_000, []),
    ])
    def test_a_nearly_full_disk_is_named_before_recording(self, app, monkeypatch, free, banners):
        import shutil

        monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=free))
        app._hide_error_banner = app.banners.clear   # a new dictation clears the old banner
        app.start_recording()
        assert app.app_state == AppState.RECORDING
        assert app.banners == banners


class TestWhereTheTextIs:
    """"Your text is in History" was not true: History is the activity log and
    holds the first few words. The full text is on the Dictate tab."""

    @pytest.mark.parametrize("front, reset", [("another window", False), ("the game", True)])
    def test_a_stopped_game_paste_points_to_the_dictate_tab(
        self, app, monkeypatch, front, reset
    ):
        def paste_clipboard(guard):
            generation = app.session_generation
            app.session_generation += reset
            try:
                guard()
            finally:
                app.session_generation = generation

        monkeypatch.setattr(wayfinder_main, "_game_chat_module", lambda: SimpleNamespace(
            frontmost_app=lambda: (front, "", ""), paste_clipboard=paste_clipboard))
        app._set_clipboard_from_worker = lambda _text: True
        app._inject_into_game_chat = lambda text, gen: WApp._linux_paste_into_game(
            app, text, "the game", gen)
        for flag, value in (("_IS_LINUX", True), ("IS_MACOS", False), ("IS_WINDOWS", False)):
            monkeypatch.setattr(wayfinder_main, flag, value)
        text = "a long message for the raid " * 12
        app.app_state = AppState.PROCESSING
        app.on_transcription_done(text, app.session_generation)
        app.pump_events()
        assert len(app.banners) == 1
        assert app.banners[0].startswith("Game paste stopped: ")
        assert app.banners[0].endswith("Your text is on the Dictate tab (press Copy).")
        assert app.last_transcription == text.strip()

    def test_no_message_says_the_text_is_in_history(self):
        import ast
        from pathlib import Path

        root = Path(wayfinder_main.__file__).resolve().parent
        found = []
        for path in [root / "wayfinder_main.py", *(root / "src/wayfinder").rglob("*.py")]:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            docs = {id(node.value) for node in ast.walk(tree)
                    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)}
            found += [f"{path.name}:{node.lineno}" for node in ast.walk(tree)
                      if isinstance(node, ast.Constant) and isinstance(node.value, str)
                      and id(node) not in docs
                      and ("in History" in node.value or "in Aura History" in node.value)]
        assert found == []


class TestChunkRetryAfterReset:
    def test_a_chunk_re_heard_after_a_reset_builds_no_backend(self, app, monkeypatch, tmp_path):
        # Sol mac r6: a prompted chunk came back short as the reset landed,
        # and its re-hear took a fresh abandonment token, so the retired
        # dictation started, recovered and counted all over again.
        from wayfinder.core import transcriber
        cls = transcriber.WhisperServerBackend
        monkeypatch.setattr(cls, "_abandoned", cls._abandoned)
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        from wayfinder.core.recorder import SpeechActivity
        monkeypatch.setattr(wayfinder_main, "analyze_wav_speech_activity",
                            lambda _p: SpeechActivity("speech", 20000, 2000, 20000))
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 17.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)
        built = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                cls.abandon_requests()   # Escape while the chunk is heard
                return "a"

        def get_backend(_config):
            built.append(True)
            return Backend()

        monkeypatch.setattr(transcriber, "get_backend", get_backend)
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the words of the first chunk"]
        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)
        assert built == [True], "the re-hear of a retired dictation built a backend"
        assert store[1] == "[error]"


    @pytest.mark.parametrize("call", ["single shot", "first chunk"])
    def test_a_reset_before_the_request_builds_no_backend(self, app, monkeypatch, tmp_path, call):
        # The dictation's token, not one taken when the request starts.
        from wayfinder.core import transcriber
        cls = transcriber.WhisperServerBackend
        monkeypatch.setattr(cls, "_abandoned", cls._abandoned)
        from wayfinder.core.recorder import SpeechActivity
        monkeypatch.setattr(wayfinder_main, "analyze_wav_speech_activity",
                            lambda _p: SpeechActivity("speech", 20000, 2000, 20000))
        monkeypatch.setattr(app.recorder, "start", lambda: None)
        monkeypatch.setattr(transcriber, "get_backend",
                            lambda _config: pytest.fail("a retired dictation built a backend"))

        def reset_as_the_config_is_read(self):
            cls.abandon_requests()
            return {}

        monkeypatch.setattr(WApp, "_asr_config_for_dictation", reset_as_the_config_is_read)
        app.start_recording()
        audio = tmp_path / "audio.wav"
        audio.write_bytes(b"\x00")
        if call == "single shot":
            app.transcribe_and_inject(str(audio), app.session_generation)
            event_type, (message, _gen) = app.event_queue.get_nowait()
            assert event_type == wayfinder_main.EventType.TRANSCRIPTION_ERROR
            assert "abandoned" in message
        else:
            store = []
            app._transcribe_chunk(str(audio), 0, app.session_generation, store)
            assert store == ["[error]"]


    def test_a_settled_echo_chunk_is_not_re_heard_with_a_prompt(self, app, monkeypatch, tmp_path):
        """Sol echo r3: a quiet 15 s chunk after real speech came back as the
        vocabulary prompt; the echo guard heard it unprompted ("."), and the
        truncation retry then heard it AGAIN with the prompt, which can bring
        the echo back. Only the prompted and the unprompted request may run."""
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation",
                            lambda self: {"custom_vocabulary": ["Arawn", "Aura", "Wayfinder"]})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 15.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)
        monkeypatch.setattr(transcriber, "_has_feature", lambda _f: True, raising=False)
        prompts_sent = []

        class Backend:
            prompt = "Dictation with natural speech."
            custom_vocabulary = ["Arawn", "Aura", "Wayfinder"]

            def _build_prompt(self, context=""):
                return f"{context or self.prompt} {', '.join(self.custom_vocabulary)}"

            def transcribe(self, audio_path, context=""):
                prompt = transcriber._request_prompt(self, context)
                prompts_sent.append(prompt)
                return "Arawn, Aura, Wayfinder." if prompt else "."

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert len(prompts_sent) == 2
        assert "Arawn, Aura, Wayfinder" in prompts_sent[0] and prompts_sent[1] == ""
        assert store[1] == "[empty]"
        assert any("echo check (replaced)" in message for message in app.logs)


class TestShortChunkHeardInHalves:
    """28 Dec 2026: a 30 s first chunk with about 24 s of speech came back as
    "The" and only the dictation's last 12 s pasted. The first chunk has no
    context, so the unprompted re-hear never ran; it is now heard again in
    two halves cut at a pause."""

    FIRST = "This email needs to be way shorter. And what is the point of the email?"
    SECOND = "I don't understand what the message is, but either way it needs to get shorter."

    @pytest.fixture
    def heard(self, app, monkeypatch, tmp_path):
        import wave

        import numpy as np
        from wayfinder.core import transcriber
        from wayfinder.core.recorder import SpeechActivity

        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "IS_WINDOWS", True)
        monkeypatch.setattr(wayfinder_main, "IS_MACOS", False)
        self.activity = SpeechActivity("speech", 0.5, 0.05, 0.5)
        monkeypatch.setattr(wayfinder_main, "analyze_wav_speech_activity",
                            lambda _p: self.activity)
        monkeypatch.setattr(app.recorder, "start", lambda: None)
        self.replies = {"whole": "The", "half-a": self.FIRST, "half-b": self.SECOND}
        paths = []

        class Backend:
            custom_vocabulary = []

            def transcribe(backend, audio_path, context=""):
                paths.append(audio_path)
                name = audio_path.rsplit(".half-", 1)
                reply = self.replies["whole" if len(name) == 1 else "half-" + name[1][0]]
                if isinstance(reply, BaseException):
                    raise reply
                return reply() if callable(reply) else reply

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        rng = np.random.default_rng(3)
        audio = rng.uniform(-0.3, 0.3, 30 * 16000)
        audio[int(14.2 * 16000): int(14.8 * 16000)] = 0.0
        self.chunk = tmp_path / "chunk.wav"
        with wave.open(str(self.chunk), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes((audio * 32767).astype("<i2").tobytes())
        app.start_recording()
        return paths

    def _run_first_chunk(self, app):
        """The chunk's stored text; cleanup may end a fragment with a full stop."""
        store = []
        app._transcribe_chunk(str(self.chunk), 0, app.session_generation, store)
        return [text.rstrip(".") for text in store]

    def test_a_first_chunk_heard_as_one_word_is_heard_again_in_halves(self, app, heard, tmp_path):
        store = self._run_first_chunk(app)

        assert store == [f"{self.FIRST} {self.SECOND}".rstrip(".")]
        assert [p.rsplit("chunk", 1)[1] for p in heard] == [".wav", ".half-a.wav", ".half-b.wav"]
        assert any("heard again in halves (1 → " in message for message in app.logs)
        assert list(tmp_path.glob("*.half-*")) == [], "halves left behind"

    def test_halves_that_are_not_clearly_fuller_keep_the_original(self, app, heard):
        self.replies.update({"whole": "The email", "half-a": "The", "half-b": "email."})

        assert self._run_first_chunk(app) == ["The email"]
        assert any("kept the original (2 words)" in message for message in app.logs)

    def test_halves_that_loop_keep_the_original(self, app, heard):
        loop = " ".join(["if the player is level one they are going to be level one."] * 14)
        self.replies.update({"half-a": loop, "half-b": ""})

        assert self._run_first_chunk(app) == ["The"]
        assert any("they looped, kept the original" in message for message in app.logs)

    def test_a_chunk_with_enough_words_is_heard_once(self, app, heard):
        self.replies["whole"] = " ".join([self.FIRST, self.SECOND, self.FIRST])

        self._run_first_chunk(app)

        assert len(heard) == 1

    def test_unmeasured_audio_is_not_split(self, app, heard, monkeypatch):
        monkeypatch.setattr(wayfinder_main, "analyze_wav_speech_activity", lambda _p: None)

        assert self._run_first_chunk(app) == ["The"]
        assert len(heard) == 1

    def test_a_failed_second_listen_keeps_the_original(self, app, heard, tmp_path):
        self.replies["half-b"] = TimeoutError("timed out")

        assert self._run_first_chunk(app) == ["The"]
        assert any("hearing it again in halves failed (TimeoutError); kept the original (1 words)"
                   in message for message in app.logs)
        assert list(tmp_path.glob("*.half-*")) == [], "halves left behind"

    def test_a_dictation_cancelled_during_the_halves_still_stops(self, app, heard, monkeypatch):
        from wayfinder.core import transcriber
        cls = transcriber.WhisperServerBackend
        monkeypatch.setattr(cls, "_abandoned", cls._abandoned)

        def escape_while_heard():
            cls.abandon_requests()
            return self.FIRST

        self.replies["half-a"] = escape_while_heard

        assert self._run_first_chunk(app) == ["[error]"]

    @pytest.mark.parametrize("platform", ["macos", "linux"])
    def test_other_platforms_are_unchanged_for_now(self, app, heard, monkeypatch, platform):
        monkeypatch.setattr(wayfinder_main, "IS_WINDOWS", False)
        monkeypatch.setattr(wayfinder_main, "IS_MACOS", platform == "macos")

        assert self._run_first_chunk(app) == ["The"]
        assert len(heard) == 1


class TestLoopedChunkRetry:
    @pytest.fixture(autouse=True)
    def _chunks_carry_speech(self, monkeypatch):
        # Speech preservation now asks the structured activity analyzer. Keep
        # these loop tests on the real speech path rather than failing open
        # on a nonexistent test WAV or leaving a stub on the removed path.
        from wayfinder.core.recorder import SpeechActivity
        monkeypatch.setattr(
            wayfinder_main, "analyze_wav_speech_activity",
            lambda _path: SpeechActivity("speech", 0.5, 0.05, 0.5),
        )

    def test_a_looped_prompted_chunk_is_heard_again_without_context(
        self, app, monkeypatch, tmp_path
    ):
        # A chunk prompted with the previous chunk's text can make whisper-
        # server's decode get stuck looping that prompt; same shape as the
        # truncated-chunk retry, heard again without the prompt that caused it.
        # collapse_whisper_repetitions is off here so the loop reaches this
        # retry logic instead of being cleaned up first (the default path).
        from wayfinder.core import transcriber
        monkeypatch.setattr(
            WApp, "_asr_config_for_dictation",
            lambda self: {"collapse_whisper_repetitions": False},
        )
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 15.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        sentence = "if the player is level one they are going to be level one."
        looped = " ".join([sentence] * 14)
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return looped if context else sentence

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert contexts_heard[0] != ""   # first heard with the prompt, looped
        assert contexts_heard[1] == ""   # retried without it
        # Sentence-case capitalization is applied by post-processing; the
        # words themselves are the single retried sentence, not 14 repeats.
        assert store[1].lower() == sentence
        assert any("looped" in message.lower() for message in app.logs)

    def test_a_looped_prompted_chunk_is_retried_even_with_default_cleanup_on(
        self, app, monkeypatch, tmp_path
    ):
        # Sol loop r1: with the DEFAULT config (collapse_whisper_repetitions
        # on), clean_whisper_artifacts already collapses the 13 copies to one
        # sentence before _transcribe_chunk used to look at it — so the old
        # check against the CLEANED text never saw a loop and the audio was
        # never re-heard. The echoed sentence ("if the player...") is wrong:
        # it is not what the user actually said next ("the actual release
        # date..."), which only the unprompted re-hear can recover.
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 15.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        echoed_loop_sentence = "if the player is level one they are going to be level one."
        real_speech = "the actual release date for the update is next friday afternoon."
        looped = " ".join([echoed_loop_sentence] * 13)
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return looped if context else real_speech

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert contexts_heard[0] != ""   # first heard with the prompt, looped
        assert contexts_heard[1] == ""   # retried without it despite default cleanup
        assert store[1].lower() == real_speech
        assert any("looped" in message.lower() for message in app.logs)

    def test_both_decodes_looping_keeps_the_already_cleaned_prompted_text(
        self, app, monkeypatch, tmp_path
    ):
        # When the unprompted retry loops too, keep the prompted rendering as
        # transcribe_with_config's own cleanup already left it, rather than
        # hand-rolling another collapse (which used to run unconditionally,
        # ignoring a collapse_whisper_repetitions=False the user chose).
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 15.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        prompted_sentence = "if the player is level one they are going to be level one."
        retry_sentence = "we need to update the database before lunch today."
        prompted_loop = " ".join([prompted_sentence] * 13)
        retry_loop = " ".join([retry_sentence] * 13)
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return prompted_loop if context else retry_loop

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert contexts_heard[0] != ""
        assert contexts_heard[1] == ""
        assert store[1].lower() == prompted_sentence

    def test_an_empty_retry_does_not_replace_a_useful_prompted_intro(
        self, app, monkeypatch, tmp_path
    ):
        # "The actual release date is Friday." survived cleanup fine; the
        # loop that followed it triggered a retry, and an empty unprompted
        # re-hear must never overwrite the valid introduction with "[empty]".
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 15.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        intro = "The actual release date is Friday."
        loop_sentence = "if the player is level one they are going to be level one."
        prompted = f"{intro} " + " ".join([loop_sentence] * 13)
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return prompted if context else ""

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert contexts_heard[1] == ""           # retried
        assert store[1] != "[empty]"
        assert "release date" in store[1].lower()  # the valid intro survives

    def test_empty_retry_fallback_respects_collapse_whisper_repetitions_off(
        self, app, monkeypatch, tmp_path
    ):
        # The old manual re-collapse in the "retry didn't help" fallback ran
        # unconditionally. Falling back to the already-cleaned prompted text
        # must not apply a collapse the user's own config turned off.
        from wayfinder.core import transcriber
        monkeypatch.setattr(
            WApp, "_asr_config_for_dictation",
            lambda self: {"collapse_whisper_repetitions": False},
        )
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 15.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        loop_sentence = "if the player is level one they are going to be level one."
        prompted = " ".join([loop_sentence] * 13)
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return prompted if context else ""

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert contexts_heard[1] == ""
        # collapse_whisper_repetitions is off: the fallback keeps all 13
        # copies rather than quietly collapsing them like the old manual
        # re-collapse did regardless of this setting.
        assert len(store[1].split()) == len(prompted.split())

    def test_a_short_correct_loop_retry_beats_a_longer_cleaned_echo(
        self, app, monkeypatch, tmp_path
    ):
        # Sol loop r2: default cleanup leaves five words, which looked
        # truncated, and that branch's word-count bar rejected the retry.
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 17.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        loop_sentence = "We need to go home."
        looped = " ".join([loop_sentence] * 13)
        retry_sentence = "Take the next exit and then turn left."
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return looped if context else retry_sentence

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert contexts_heard[0] != ""   # first heard with the prompt, looped
        assert contexts_heard[1] == ""   # retried without it
        assert store[1].lower() == retry_sentence.lower()

    def test_a_failed_loop_retry_keeps_text_and_a_request_abandoned_still_propagates(
        self, app, monkeypatch, tmp_path
    ):
        # Sol loop r2: a failed retry cost the whole chunk; keeping the
        # prompted text must not swallow a retirement (RequestAbandoned is a
        # TranscriptionError).
        from wayfinder.core import transcriber
        cls = transcriber.WhisperServerBackend
        monkeypatch.setattr(cls, "_abandoned", cls._abandoned)
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 15.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)
        app.start_recording()

        # --- 1. ordinary retry failure: the cleaned prompted text survives ---
        intro = "The actual release date is Friday."
        loop_sentence = "if the player is level one they are going to be level one."
        prompted = f"{intro} " + " ".join([loop_sentence] * 13)
        contexts_heard = []

        class CrashingBackend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                if context:
                    return prompted
                raise transcriber.TranscriptionError("backend crashed")

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: CrashingBackend())
        chunk1 = tmp_path / "chunk1.wav"
        chunk1.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk1), 1, app.session_generation, store)

        assert contexts_heard[1] == ""        # the retry was attempted
        assert store[1] != "[error]"
        assert "release date" in store[1].lower()  # the cleaned intro survives
        retry_failure_logs = [m for m in app.logs if "retry failed" in m.lower()]
        assert retry_failure_logs
        # Scoped to the new retry-failure log line itself (Sol loop r3, minor
        # 5): handle_event separately logs a transcript preview when the
        # CHUNK_TRANSCRIBED event is processed, which predates this branch
        # and is out of scope for "no transcript text reaches this log line".
        assert not any("level one" in message.lower() for message in retry_failure_logs)

        # --- 2. the dictation is retired mid-retry: [error], not a swallow ---
        built = []

        class AbandoningBackend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                if context:
                    cls.abandon_requests()   # retirement lands right after the prompted decode
                    return prompted
                pytest.fail("the re-hear of a retired dictation got an answer")

        def get_backend(_config):
            built.append(True)
            return AbandoningBackend()

        monkeypatch.setattr(transcriber, "get_backend", get_backend)
        chunk2 = tmp_path / "chunk2.wav"
        chunk2.write_bytes(b"\x00")
        # store[1] (kept above) becomes chunk 2's prompt context.
        app._transcribe_chunk(str(chunk2), 2, app.session_generation, store)

        assert built == [True], "the re-hear of a retired dictation built a backend"
        assert store[2] == "[error]"

    def test_a_retirement_during_the_retry_itself_is_never_trusted(
        self, app, monkeypatch, tmp_path
    ):
        # Sol loop r3, minor 4: the test above abandons the PROMPTED decode,
        # before the retry backend even exists — transcribe_with_config's own
        # _check_not_abandoned calls (around backend.transcribe) stop the
        # retry from ever being attempted. This is the gap they didn't cover:
        # the retry itself returns normally, but the dictation was retired
        # while it ran. That text must never become the chunk's result or
        # reach a success event.
        from wayfinder.core import transcriber
        cls = transcriber.WhisperServerBackend
        monkeypatch.setattr(cls, "_abandoned", cls._abandoned)
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 15.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)
        app.start_recording()

        loop_sentence = "if the player is level one they are going to be level one."
        prompted = " ".join([loop_sentence] * 13)
        retry_text = "the actual release date for the update is next friday afternoon."

        class RetiringBackend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                if context:
                    return prompted
                cls.abandon_requests()   # retires after the retry decodes, before it is used
                return retry_text

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: RetiringBackend())
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert store[1] == "[error]"   # never the retry's text, never a swallow
        assert app.event_queue.empty()  # no success event carrying that text
        assert not any("release date" in message.lower() for message in app.logs)

    def test_a_closing_quote_boundary_triggers_no_retry(
        self, app, monkeypatch, tmp_path
    ):
        # Sol loop r3, finding 1: a closing quote right after the sentence
        # terminator used to defeat sentence splitting, making three quoted
        # sentences look like one span that a word-window scan then matched
        # across — which also looked like a loop and triggered an
        # unnecessary, word-destroying re-hear.
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 10.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        text = (
            '"We need to go home." "We need to go home." '
            '"We need to go home before dinner."'
        )
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return text

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert len(contexts_heard) == 1   # no retry: never looked like a loop
        assert "before dinner" in store[1]  # the third sentence's words survive

    def test_a_quoted_list_with_no_periods_triggers_no_retry(
        self, app, monkeypatch, tmp_path
    ):
        # Sol loop r4, finding 3: the same trap one token further out — a
        # quoted list item with no terminal period at all. _SENTENCE_END
        # can't split this (it needs [.!?]), so only the phrase-window span
        # boundary keeps the window scan off the fourth item.
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 10.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        item = '"we need to go home",'
        text = " ".join([item] * 4 + ['"we need to go home before dinner"'])
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return text

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert len(contexts_heard) == 1   # no retry: never looked like a loop
        assert "before dinner" in store[1]  # the fourth item's words survive

    def test_a_backtick_quoted_list_triggers_no_retry(
        self, app, monkeypatch, tmp_path
    ):
        # Sol loop r5, finding 1: _loop_norm stripped backticks but no span
        # boundary recognised them, so a window ran across the items, the
        # four-item list looked like a loop, and the re-hear replaced it.
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 10.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        item = "`we need to update the database before lunch.`,"
        text = " ".join([item] * 4 + ["`we need to update the database before lunch tomorrow.`"])
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return text if context else "Lunch."

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert len(contexts_heard) == 1   # no retry: never looked like a loop
        assert "before lunch tomorrow" in store[1]  # the last item survives whole

    def test_a_quoted_list_joined_by_or_triggers_no_retry(
        self, app, monkeypatch, tmp_path
    ):
        # Sol loop r6: four quoted items joined by "or", then a longer fifth
        # holding "or" itself — its prefix read as a fifth "<item> or", so the
        # list looked like a loop and a one-word retry replaced all of it.
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 10.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        text = " or ".join(['"we need to go home"'] * 4) + ' or "we need to go home or stay here"'
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return text if context else "Leave."

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert len(contexts_heard) == 1   # no retry: never looked like a loop
        assert store[1].count("we need to go home") == 5
        assert "or stay here" in store[1]

    def test_a_possessive_loop_is_retried_and_a_looping_retry_is_rejected(
        self, app, monkeypatch, tmp_path
    ):
        # Sol loop r5, finding 2: every "players'" ended a phrase span, so
        # five copies never looked like a loop (no re-hear, no collapse), and
        # a retry that looped the same way was accepted over the prompted text.
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 15.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        prompted_copy = "we changed the players' equipment before lunch"
        retry_copy = "we moved the coaches' meeting before the game"
        prompted = " ".join([prompted_copy] * 5) + "."
        retry = " ".join([retry_copy] * 5) + "."
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return prompted if context else retry

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert contexts_heard[0] != ""
        assert contexts_heard[1:] == [""]   # retried once, without the prompt
        assert store[1].lower().rstrip(".") == prompted_copy   # looping retry rejected

    def test_a_nonrepeating_chunk_triggers_no_retry_regardless_of_rate(
        self, app, monkeypatch, tmp_path
    ):
        # Word rate is no longer part of loop detection at all (Sol loop
        # r4) — 31 varied words in a 5 s chunk is fast, but it is not a loop.
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 5.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        text = (
            "Pack my red bag with the clean socks then put that blue coat by "
            "the front door and leave the keys on top so I can find them "
            "when I leave."
        )
        assert len(text.split()) == 31
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return text

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert len(contexts_heard) == 1   # no retry at all
        assert "leave the keys" in store[1]

    @pytest.mark.parametrize("copies", [3, 4])
    def test_three_and_four_copies_trigger_no_retry_and_text_is_unchanged(
        self, app, monkeypatch, tmp_path, copies
    ):
        # Sol loop r4: one bar now (LOOP_MIN_RUN, 5 FULL copies). Below it
        # nothing happens at all — no retry, no collapse — however many
        # times someone says a short sentence on purpose.
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 17.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        sentence = "We need to go home."
        prompted = " ".join([sentence] * copies)
        calls = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                calls.append(context)
                return prompted

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert len(calls) == 1   # the backend was never asked for a retry
        assert store[1].lower() == prompted.lower()

    def test_five_copies_triggers_retry_and_a_one_copy_retry_is_accepted(
        self, app, monkeypatch, tmp_path
    ):
        # The bar itself: 5 FULL copies suspects a loop and triggers the
        # re-hear, and a one-copy, non-looped retry is accepted outright —
        # no word-count comparison against the prompted text at all.
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 17.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        sentence = "We need to go home."
        prompted = " ".join([sentence] * 5)
        retry_sentence = "Leave."
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return prompted if context else retry_sentence

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert contexts_heard[1] == ""        # the retry was attempted
        assert store[1].lower() == retry_sentence.lower()

    def test_a_retirement_followed_by_a_retry_failure_errors_the_chunk(
        self, app, monkeypatch, tmp_path
    ):
        # Sol loop r4, finding 5: a retirement could land between the
        # prompted decode and the retry's own failure. The prompted text
        # used to be salvaged and the chunk still emitted CHUNK_TRANSCRIBED
        # successfully; it must go [error] via the outer handler instead.
        from wayfinder.core import transcriber
        cls = transcriber.WhisperServerBackend
        monkeypatch.setattr(cls, "_abandoned", cls._abandoned)
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 15.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)
        app.start_recording()

        loop_sentence = "if the player is level one they are going to be level one."
        prompted = " ".join([loop_sentence] * 13)

        class RetiringThenCrashingBackend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                if context:
                    return prompted
                cls.abandon_requests()   # retires, then the retry itself crashes
                raise transcriber.TranscriptionError("backend crashed")

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: RetiringThenCrashingBackend())
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert store[1] == "[error]"    # never the stale prompted text
        assert app.event_queue.empty()  # no success event carrying it
        assert not any("kept prompted text" in m.lower() for m in app.logs)

    def test_the_reported_shape_is_recovered_end_to_end(
        self, app, monkeypatch, tmp_path
    ):
        # The user's real case, through the full chunk pipeline: 3 copies of
        # a "level 5" sentence, then a stuck decode — 8 full copies of a
        # "level 1" sentence, one cut short, then one more full copy. The
        # whole shape collapses (it is a loop), so it is re-heard, and the
        # real, different next speech replaces it.
        from wayfinder.core import transcriber
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda self: {})
        monkeypatch.setattr(wayfinder_main, "get_wav_duration_seconds", lambda _p: 15.0)
        monkeypatch.setattr(app.recorder, "start", lambda: None)

        level5 = "If the player is level 5 they're going to be level 1."
        level1 = "If the player is level 1 they're going to be level 1."
        level1_cut = "If the player is level 1."
        looped = " ".join([level5] * 3 + [level1] * 8 + [level1_cut, level1])
        real_speech = "the actual release date for the update is next friday afternoon."
        contexts_heard = []

        class Backend:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                contexts_heard.append(context)
                return looped if context else real_speech

        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Backend())
        app.start_recording()
        chunk = tmp_path / "chunk.wav"
        chunk.write_bytes(b"\x00")
        store = ["the previous chunk ended mid sentence here"]

        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert contexts_heard[0] != ""   # first heard with the prompt, looped
        assert contexts_heard[1] == ""   # retried without it
        assert store[1].lower() == real_speech
        assert any("looped" in message.lower() for message in app.logs)


class TestChunkSilenceGuard:
    def test_noise_like_speech_is_heard_once_without_prior_context(
        self, app, monkeypatch, tmp_path
    ):
        # Joining the two fixes must not re-prime noise-like audio during a
        # loop retry. The noise path deliberately has no prior-chunk prompt.
        chunk = _steady_noise_wav(tmp_path)
        loop = " ".join(["we need to finish this project today."] * 5)
        calls = []

        def transcribe(_path, _config, **kwargs):
            calls.append(kwargs)
            kwargs["raw_out"].append(loop)
            return "real words from a noisy recording"

        monkeypatch.setattr(wayfinder_main, "transcribe_with_config", transcribe)
        store = ["words from the prior chunk"]
        app._transcribe_chunk(str(chunk), 1, app.session_generation, store)

        assert len(calls) == 1
        assert calls[0]["unprompted"] is True
        assert calls[0]["context"] == ""
        assert store[1] == "real words from a noisy recording"

    def test_silent_trailing_chunk_skips_whisper_and_completes_store(
        self, app, monkeypatch, tmp_path
    ):
        import numpy as np

        chunk = tmp_path / "silent-tail.wav"
        with wave.open(str(chunk), "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(16000)
            wav_file.writeframes(np.zeros(16000, dtype=np.int16).tobytes())

        called = {"transcribe": False}
        monkeypatch.setattr(
            wayfinder_main,
            "transcribe_with_config",
            lambda *_a, **_k: called.update(transcribe=True) or "hallucination",
        )
        store = []

        app._transcribe_chunk(str(chunk), 0, app.session_generation, store)

        assert called["transcribe"] is False
        assert store == ["[empty]"]
        assert any("skipped" in message.lower() for message in app.logs)
        event_type, data = app.event_queue.get_nowait()
        assert event_type == wayfinder_main.EventType.CHUNK_TRANSCRIBED
        assert data == (0, "", False)


# ===========================================================================
# Silent mic: exact digital zeros vs quiet-but-live audio
# ===========================================================================

def _write_wav(path, samples):
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(samples.tobytes())


def _all_zero_wav(tmp_path):
    import numpy as np

    path = tmp_path / "muted-headset.wav"
    _write_wav(path, np.zeros(48000, dtype=np.int16))
    return path


def _quiet_noise_wav(tmp_path):
    import numpy as np

    path = tmp_path / "quiet-room.wav"
    rng = np.random.default_rng(7)
    _write_wav(path, np.clip(rng.normal(0, 6, 48000), -32768, 32767).astype(np.int16))
    return path


def _steady_noise_wav(tmp_path):
    """Audible hiss whose loudness barely varies: the speech check's "noise"."""
    import numpy as np

    path = tmp_path / "fan.wav"
    rng = np.random.default_rng(9)
    _write_wav(path, np.clip(rng.normal(0, 300, 48000), -32768, 32767).astype(np.int16))
    return path


def _speech_like_wav(tmp_path):
    """Alternating loud/quiet 20ms bursts: a high loud/floor ratio, like real
    speech's pauses between words, so the speech check's verdict is "speech"."""
    import numpy as np

    path = tmp_path / "speech.wav"
    rng = np.random.default_rng(11)
    frame = 320  # 20ms at 16kHz
    bursts = [rng.normal(0, 9000 if i % 2 == 0 else 50, frame) for i in range(50)]
    _write_wav(path, np.clip(np.concatenate(bursts), -32768, 32767).astype(np.int16))
    return path


class TestSilentMicMessage:
    """Field report 2026-10-01: a muted USB headset recorded pure zeros and the
    banner said "try again, a bit closer to the mic", so the owner blamed paste.
    Exact digital silence now says the mic sent nothing; quiet-but-live audio
    keeps the no-speech message."""

    DEVICE = "Wireless Stereo Headset"

    @pytest.fixture(autouse=True)
    def _platform_neutral(self, app, monkeypatch, tmp_path):
        # Permission checks have their own tests; real TCC/registry reads here
        # would make the message depend on the machine running the suite.
        monkeypatch.setattr(wayfinder_main, "IS_MACOS", False)
        monkeypatch.setattr(wayfinder_main, "IS_WINDOWS", False)
        # Real recorders write their WAVs here instead of the user's cache.
        recordings = tmp_path / "recordings"
        recordings.mkdir()
        monkeypatch.setattr("wayfinder.utils.fs_security.get_app_temp_dir",
                            lambda: recordings)
        self.transcribed = []
        monkeypatch.setattr(wayfinder_main, "transcribe_with_config",
                            lambda path, cfg, **k: self.transcribed.append(path) or "hallucination")
        self.banners = []
        app._show_error_banner = self.banners.append
        app.config["audio_device_name"] = self.DEVICE

    @staticmethod
    def _recorder_from_wav(path, chunked):
        """A real recorder whose stream delivered *path*'s samples."""
        from unittest.mock import patch

        import numpy as np
        from wayfinder.core.recorder import AudioRecorder, ChunkedRecorder

        with patch("wayfinder.core.recorder.sd"):
            recorder = ChunkedRecorder() if chunked else AudioRecorder()
        with wave.open(str(path), "rb") as wav_file:
            frames = wav_file.readframes(wav_file.getnframes())
        samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
        for start in range(0, samples.size, 512):
            block = samples[start:start + 512].reshape(-1, 1)
            recorder._audio_callback(block, block.shape[0], None, None)
        if chunked:
            recorder._stream = SimpleNamespace(active=True, stop=lambda: None,
                                               close=lambda: None)
        return recorder

    def _stop(self, app, recorder, chunked, mode="on"):
        """*mode* (Sol pr67 r2 MINOR) is the configured chunked_mode ("on" or
        "auto") for a chunked *recorder* — plain ``chunked=True`` callers keep
        the old "on" behaviour; noise-path tests pass "auto" explicitly so
        Auto is actually exercised instead of always forced to "on"."""
        if chunked:
            app.config["chunked_mode"] = mode
            app.chunked_recorder = recorder
        else:
            app.recorder = recorder
        app.app_state = AppState.RECORDING
        app.stop_recording_and_process()
        app.run_after()

    @pytest.mark.parametrize("chunked", [False, True], ids=["one-shot", "chunked"])
    def test_all_zero_recording_says_mic_sent_no_sound(self, app, tmp_path, chunked):
        recorder = self._recorder_from_wav(_all_zero_wav(tmp_path), chunked)
        self._stop(app, recorder, chunked)

        expected = ("Your mic “Wireless Stereo Headset” sent no sound at all — "
                    "it may be muted or switched off (Settings → Microphone)")
        assert self.transcribed == []
        assert f"⚠ {expected}" in app.logs
        assert self.banners == [expected]
        assert ("show", "error") in app.overlay_controller.commands
        assert app.app_state == AppState.IDLE

    @pytest.mark.parametrize("chunked", [False, True], ids=["one-shot", "chunked"])
    def test_quiet_noise_keeps_the_no_speech_message(self, app, tmp_path, chunked):
        recorder = self._recorder_from_wav(_quiet_noise_wav(tmp_path), chunked)
        self._stop(app, recorder, chunked)

        assert self.transcribed == []
        assert any(m.startswith("⚠ No speech detected from “Wireless Stereo Headset”")
                   for m in app.logs)
        assert any(m.startswith("🔇 Speech check: silence (peak ") for m in app.logs)
        assert not any("sent no sound" in m for m in app.logs)
        assert self.banners == ["No speech detected — try again, a bit closer to the mic."]

    def _outcome(self, app):
        """(texts the recording produced, errors it raised) from the event queue."""
        events = wayfinder_main.EventType
        texts, errors = [], []
        while not app.event_queue.empty():
            event_type, data = app.event_queue.get_nowait()
            payload, _gen = app._split_gen(data)
            if event_type in (events.TRANSCRIPTION_DONE, events.CHUNKED_TRANSCRIPTION_DONE):
                texts.append(payload)
            elif event_type == events.TRANSCRIPTION_ERROR:
                errors.append(payload)
        return [t for t in texts if t], errors

    class _FakeRecognizer:
        """Stands in for the whisper backend's own ``transcribe()`` only — the
        rest of transcribe_with_config (prompt handling, the two-word rule,
        vocabulary/LLM cleanup) is the real production code. Sol review of PR
        #67 found the previous tests mocked transcribe_with_config itself, so
        the old wrapper-level noise gate (since removed — it ran on
        vocabulary/LLM-corrected text, never the recognizer's own words) was
        the only thing exercised."""

        def __init__(self, text):
            self.prompt = "unused prompt"
            self.custom_vocabulary = ["unused"]
            self.contexts = []
            self._text = text

        def transcribe(self, audio_path, context=""):
            self.contexts.append(context)
            return self._text

    def _real_transcription(self, monkeypatch, text):
        """Undo the class-level transcribe_with_config mock and fake only the
        recognizer, so chunked ("on"/"auto") and one-shot ("off") dictation
        both run the real two-word/hallucination rejection in
        transcribe_with_config."""
        from wayfinder.core import transcriber

        recognizer = self._FakeRecognizer(text)
        monkeypatch.setattr(wayfinder_main, "transcribe_with_config",
                            transcriber.transcribe_with_config)
        monkeypatch.setattr(transcriber, "get_backend", lambda cfg: recognizer)
        return recognizer

    # Sol pr67 r2 (MINOR): _stop used to force every chunked case to "on", so
    # these noise tests never exercised Auto. Off/On/Auto are now all three
    # driven through the SAME recorder/audio — a 3s clip, well under any
    # chunk boundary — so "auto" always stops before its first chunk
    # boundary, the scenario the finding calls out by name.
    MODES = ["off", "on", "auto"]

    @pytest.mark.parametrize("mode", MODES)
    def test_steady_noise_is_heard_unprompted_and_its_stray_word_dropped(
        self, app, tmp_path, monkeypatch, mode
    ):
        """Field report 2026-10-13: six real MacBook Air dictations got the noise
        verdict and were deleted unheard. Noise now reaches Whisper without a
        prompt (primed, it invents sentences), and its lone "So," is no speech."""
        chunked = mode != "off"
        recognizer = self._real_transcription(monkeypatch, "So,")
        self._stop(app, self._recorder_from_wav(_steady_noise_wav(tmp_path), chunked),
                   chunked, mode=mode)

        assert recognizer.contexts == [""]  # unprompted: no prompt, vocabulary or context
        assert any(m.startswith("🔇 Speech check: noise (peak ") for m in app.logs)
        # Field report 2026-10-13 rejected "Secret" into the activity log; the
        # rejection must say only that it happened, never what was heard.
        assert not any("So," in m for m in app.logs)
        if mode == "auto":
            # Confirms Auto's own branch actually ran, not just "on"'s.
            assert any("Auto stayed one-shot" in m for m in app.logs)
        texts, errors = self._outcome(app)
        assert texts == []
        assert errors == (["No speech detected"] if chunked else [])

    @pytest.mark.parametrize("mode", MODES)
    def test_speech_the_check_calls_noise_is_kept(self, app, tmp_path, monkeypatch, mode):
        chunked = mode != "off"
        spoken = "I need a technical manager who can run this"
        self._real_transcription(monkeypatch, spoken)
        app.config["post_processing_enabled"] = False
        self._stop(app, self._recorder_from_wav(_steady_noise_wav(tmp_path), chunked),
                   chunked, mode=mode)

        assert self._outcome(app) == ([spoken], [])
        assert self.banners == []

    @pytest.mark.parametrize("mode", MODES)
    def test_speech_verdict_one_word_output_is_accepted(self, app, tmp_path, monkeypatch, mode):
        """Finding 5 (Sol pr67 r2): speech-verdict audio is never subject to
        the noise path's two-word rule, so a short, real one-word utterance
        must survive regardless of chunked mode."""
        chunked = mode != "off"
        self._real_transcription(monkeypatch, "Yes.")
        app.config["post_processing_enabled"] = False
        self._stop(app, self._recorder_from_wav(_speech_like_wav(tmp_path), chunked),
                   chunked, mode=mode)

        assert self._outcome(app) == (["Yes."], [])
        assert self.banners == []

    @staticmethod
    def _license_vocabulary(monkeypatch):
        """Custom Vocabulary (heard -> write corrections) is a licensed
        feature; grant it so app.config["vocabulary_replacements"] takes
        effect in these two tests."""
        import wayfinder.license as lic

        monkeypatch.setattr(lic, "get_feature_gate",
                            lambda *a, **k: SimpleNamespace(has_feature=lambda f: True))

    @pytest.mark.parametrize("mode", MODES)
    def test_noise_two_word_rule_runs_before_vocabulary_correction(
        self, app, tmp_path, monkeypatch, mode
    ):
        """Sol review (MAJOR): the removed wrapper-level check ran AFTER
        vocabulary correction — a one-word noise artifact ("Okay.") corrected
        up to two words ("Sounds good.") was wrongly kept. The rule now runs
        inside transcribe_with_config, on the recognizer's own word."""
        chunked = mode != "off"
        self._license_vocabulary(monkeypatch)
        app.config["vocabulary_replacements"] = [["okay", "sounds good"]]
        self._real_transcription(monkeypatch, "Okay.")
        self._stop(app, self._recorder_from_wav(_steady_noise_wav(tmp_path), chunked),
                   chunked, mode=mode)

        texts, errors = self._outcome(app)
        assert texts == []
        assert errors == (["No speech detected"] if chunked else [])

    @pytest.mark.parametrize("mode", MODES)
    def test_noise_two_word_rule_survives_a_correction_that_collapses_real_speech(
        self, app, tmp_path, monkeypatch, mode
    ):
        """Sol review (MAJOR): real two-word speech ("open ai") corrected down
        to one word ("OpenAI") was wrongly discarded, because the removed
        wrapper-level check ran on the corrected text instead of what the
        recognizer actually heard."""
        chunked = mode != "off"
        self._license_vocabulary(monkeypatch)
        app.config["vocabulary_replacements"] = [["open ai", "OpenAI"]]
        app.config["post_processing_enabled"] = False
        self._real_transcription(monkeypatch, "open ai")
        self._stop(app, self._recorder_from_wav(_steady_noise_wav(tmp_path), chunked),
                   chunked, mode=mode)

        texts, errors = self._outcome(app)
        assert texts == ["OpenAI"]
        assert errors == []

    @pytest.mark.parametrize("trailing", ["noise", "silence"])
    def test_speech_session_logs_a_trailing_non_speech_chunks_levels(
        self, app, tmp_path, trailing
    ):
        """Sol review MINOR: a session can open with real speech and still end
        on a noise-like or silent tail chunk (the mic kept running into a quiet
        room, a fan kicking in). Every non-speech per-chunk verdict must now be
        logged with its levels before branching — an accepted noise chunk used
        to log nothing at all, and a silent one only the generic skip message,
        neither carrying a single number."""
        trailing_wav = (_steady_noise_wav(tmp_path) if trailing == "noise"
                        else _all_zero_wav(tmp_path))
        store = []
        app._transcribe_chunk(str(_speech_like_wav(tmp_path)), 0, app.session_generation, store)
        app._transcribe_chunk(str(trailing_wav), 1, app.session_generation, store)

        verdict_logs = [m for m in app.logs if m.startswith("🔇 Speech check:")]
        # Exactly one: the leading speech chunk never logs a verdict at all.
        assert len(verdict_logs) == 1
        assert verdict_logs[0].startswith(f"🔇 Speech check: {trailing} (peak ")

    def test_all_zero_recording_without_a_device_name(self, app, tmp_path):
        app.config["audio_device_name"] = None
        self._stop(app, self._recorder_from_wav(_all_zero_wav(tmp_path), False), False)

        assert self.banners == ["Your mic sent no sound at all — it may be muted or "
                                "switched off (Settings → Microphone)"]

    def test_blocked_mac_microphone_still_gets_the_permission_message(
        self, app, tmp_path, monkeypatch
    ):
        # macOS delivers exact zeros when it blocks the mic; the fix is a
        # privacy switch, not a mute button.
        from wayfinder.utils import macos_permissions as mp

        monkeypatch.setattr(wayfinder_main, "IS_MACOS", True)
        monkeypatch.setattr(mp, "microphone_authorization", lambda: mp.MIC_DENIED)
        app._refresh_macos_permission_banner = lambda: None
        self._stop(app, self._recorder_from_wav(_all_zero_wav(tmp_path), False), False)

        assert len(self.banners) == 1
        assert "Privacy & Security → Microphone" in self.banners[0]
        assert "sent no sound" not in self.banners[0]

    @pytest.mark.parametrize("message", [
        "No speech detected from “USB Type-C Headset” — check the mic's mute/gain, "
        "reduce steady background noise, or pick another in Settings → Microphone",
        "Your mic “USB Type-C Headset” sent no sound at all — it may be muted or "
        "switched off (Settings → Microphone)",
    ])
    def test_device_name_never_reads_as_a_paste_failure(self, message):
        guidance = WApp._error_guidance(None, message)
        assert "paste" not in guidance.lower() and "type the text" not in guidance


# ===========================================================================
# stop_recording_and_process — chunked path wiring
# ===========================================================================

class TestStopChunkedPath:
    def test_stop_chunked_submits_final_chunk_and_finalizer(self, app, monkeypatch):
        monkeypatch.setattr(wayfinder_main, "transcribe_with_config",
                            lambda *a, **k: "final text")
        app.config["chunked_mode"] = "on"
        # chunk_count=0 → the only chunk is the final one, so the finalizer's
        # expected count (0 + 1) is met immediately (no 120s wait for phantom chunks).
        rec = FakeChunkedRecorder(duration=45.0, peak=0.5, chunk_count=0)
        app.chunked_recorder = rec
        rec.started = True
        app.app_state = AppState.RECORDING
        app.session_generation = 3

        app.stop_recording_and_process()

        assert AppState.PROCESSING in app.states
        assert rec.stopped is True
        # Sync executors ran: the final chunk was transcribed AND the finalizer ran,
        # producing a terminal event tagged with this session.
        seen = []
        while True:
            try:
                seen.append(app.event_queue.get_nowait())
            except queue.Empty:
                break
        types = {et for et, _ in seen}
        assert wayfinder_main.EventType.CHUNKED_TRANSCRIPTION_DONE in types

    @pytest.mark.linux_only
    def test_chunk_transcription_repairs_blank_whisper_binary(self, app, tmp_path, monkeypatch):
        """Handoff regression: a live chunk logged
        ``Chunk 1 error: [Errno 13] Permission denied: ''`` when the saved
        whisper binary was blank. Exercise the real chunk wrapper and backend
        resolver so a stale ``whisper_binary=""`` still transcribes via the
        discovered home whisper-cli instead of trying to execute ``""``.
        """
        from wayfinder.core import transcriber

        home_cli = tmp_path / "whisper.cpp" / "build" / "bin" / "whisper-cli"
        home_cli.parent.mkdir(parents=True)
        home_cli.write_text("#!/bin/sh\n", encoding="utf-8")
        model = tmp_path / "ggml-base.en.bin"
        model.write_bytes(b"\x00")
        chunk = tmp_path / "chunk.wav"
        with wave.open(str(chunk), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\x00\x01" * 1600)

        app.config.update({
            "whisper_binary": "",
            "model_path": str(model),
            "whisper_server_mode": True,
            "post_processing_enabled": False,
            "use_gpu": False,
        })
        calls = []

        def fake_run(cmd, **_kwargs):
            calls.append(list(cmd))
            if "--help" in cmd:
                return SimpleNamespace(
                    returncode=0,
                    stdout="--no-gpu --beam-size --best-of --temperature --temperature-inc",
                    stderr="",
                )
            return SimpleNamespace(returncode=0, stdout="resolved chunk words", stderr="")

        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setattr(transcriber, "IS_FLATPAK", False)
        monkeypatch.setattr(transcriber.shutil, "which", lambda _name: None)
        monkeypatch.setattr(transcriber.subprocess, "run", fake_run)

        store = []
        app._transcribe_chunk(str(chunk), 0, app.session_generation, store)

        assert store == ["resolved chunk words"]
        assert calls, "whisper-cli should have been invoked"
        assert all(call[0] == str(home_cli) for call in calls)
        assert not any("Permission denied: ''" in msg for msg in app.logs)

    def test_stop_chunked_too_short_errors(self, app):
        app.config["chunked_mode"] = "on"
        rec = FakeChunkedRecorder(duration=0.1)
        app.chunked_recorder = rec
        rec.started = True
        app.app_state = AppState.RECORDING
        app.stop_recording_and_process()
        assert rec.cleaned is True
        assert app.chunked_recorder is None
        assert any("Too short" in m for m in app.logs)

    def test_stop_chunked_logs_dropped_chunks(self, app):
        """M4: a chunk that failed to save must be surfaced to the activity log at
        stop time, not silently dropped. (duration below min → the recording is
        then rejected, but the drop must already have been logged.)"""
        app.config["chunked_mode"] = "on"
        rec = FakeChunkedRecorder(duration=0.1)
        rec.dropped_chunk_count = 3  # three chunks failed to save this session
        app.chunked_recorder = rec
        rec.started = True
        app.app_state = AppState.RECORDING
        app.stop_recording_and_process()
        assert any("failed to save" in m and "dropped" in m for m in app.logs), \
            "dropped chunks must be logged (traceable), not a silent transcript hole"

    def test_stop_chunked_no_drop_no_noise(self, app):
        """The drop warning appears ONLY when chunks were actually lost."""
        app.config["chunked_mode"] = "on"
        rec = FakeChunkedRecorder(duration=0.1)  # dropped_chunk_count defaults to 0
        app.chunked_recorder = rec
        rec.started = True
        app.app_state = AppState.RECORDING
        app.stop_recording_and_process()
        assert not any("failed to save" in m for m in app.logs)


class TestGpuNudge:
    """Free-tier GPU upsell nudge gating (WayfinderApp._maybe_show_gpu_nudge).

    Real unbound methods driven against a minimal stub self — same approach as the
    orchestration tests above. Verifies the nudge fires ONLY on a long free-tier
    dictation, stays silent for Ultra users, short clips, an already-
    shown session, and a persisted dismissal; and that Dismiss persists 'never again'.
    """

    class _FakeBanner:
        def __init__(self):
            self._packed = False

        def winfo_manager(self):
            return "pack" if self._packed else ""

        def pack(self, **_k):
            self._packed = True

        def pack_forget(self):
            self._packed = False

    @pytest.fixture(autouse=True)
    def _gpu_hardware_present(self, monkeypatch):
        """Default: a GPU IS present, so these tests exercise the OTHER gates
        (duration/license/session/dismissal) regardless of the host — CI runners
        have no GPU, and the new hardware gate would otherwise suppress the nudge."""
        monkeypatch.setattr(
            wayfinder_main, "get_gpu_info",
            lambda: wayfinder_main.GPUInfo("amd", "AMD GPU", "amdgpu"),
        )

    def _make_self(self, *, shown=False, dismissed=False, has_gpu=False):
        ns = SimpleNamespace(
            _gpu_nudge_shown=shown,
            config={"gpu_nudge_dismissed": dismissed},
            feature_gate=SimpleNamespace(has_feature=lambda _fid: has_gpu),
            gpu_nudge_banner=self._FakeBanner(),
            _dictate_banner_anchor=None,
            log=lambda _m: None,
        )
        # Bind the real _hide_gpu_nudge so _dismiss_gpu_nudge exercises production code.
        ns._hide_gpu_nudge = wayfinder_main.WayfinderApp._hide_gpu_nudge.__get__(ns)
        return ns

    def _show(self, fake, dur):
        wayfinder_main.WayfinderApp._maybe_show_gpu_nudge(fake, dur)

    def test_long_free_dictation_shows_nudge(self):
        fake = self._make_self(has_gpu=False)
        self._show(fake, 60.0)
        assert fake.gpu_nudge_banner._packed
        assert fake._gpu_nudge_shown is True

    def test_short_dictation_stays_silent(self):
        fake = self._make_self(has_gpu=False)
        self._show(fake, 20.0)  # < _GPU_NUDGE_MIN_DURATION_S
        assert fake.gpu_nudge_banner._packed is False

    def test_premium_user_never_nudged(self):
        fake = self._make_self(has_gpu=True)  # already has GPU acceleration
        self._show(fake, 120.0)
        assert fake.gpu_nudge_banner._packed is False

    def test_no_gpu_hardware_stays_silent(self, monkeypatch):
        """M3: a free user on a machine with NO usable GPU must NOT be upsold GPU
        acceleration — the nudge would promise a speedup the hardware can't deliver.
        (Overrides the autouse 'GPU present' default with an unknown/absent GPU.)"""
        monkeypatch.setattr(
            wayfinder_main, "get_gpu_info",
            lambda: wayfinder_main.GPUInfo("unknown", "Unknown GPU", ""),
        )
        fake = self._make_self(has_gpu=False)   # GPU locked (free tier)
        self._show(fake, 120.0)                 # long dictation
        assert fake.gpu_nudge_banner._packed is False, \
            "must not upsell GPU acceleration on a GPU-less machine"

    def test_gpu_present_free_user_is_nudged(self):
        """Complement: with a real GPU present (the autouse default) a long free
        dictation DOES surface the upsell."""
        fake = self._make_self(has_gpu=False)
        self._show(fake, 60.0)
        assert fake.gpu_nudge_banner._packed is True

    def test_dismissed_for_good_stays_silent(self):
        fake = self._make_self(has_gpu=False, dismissed=True)
        self._show(fake, 120.0)
        assert fake.gpu_nudge_banner._packed is False

    def test_at_most_once_per_session(self):
        fake = self._make_self(has_gpu=False, shown=True)
        self._show(fake, 120.0)
        assert fake.gpu_nudge_banner._packed is False

    def test_dismiss_persists_never_again(self, monkeypatch):
        saved = {}
        monkeypatch.setattr(wayfinder_main, "save_config", lambda c: saved.update(c))
        fake = self._make_self(has_gpu=False)
        self._show(fake, 60.0)
        assert fake.gpu_nudge_banner._packed is True
        wayfinder_main.WayfinderApp._dismiss_gpu_nudge(fake)
        assert fake.gpu_nudge_banner._packed is False
        assert fake.config["gpu_nudge_dismissed"] is True
        assert saved.get("gpu_nudge_dismissed") is True


class TestStatusBreadcrumb:
    """The status.json breadcrumb (WayfinderApp._write_status_breadcrumb) that lets
    the live smoke test verify a tab/state change actually happened."""

    def test_writes_atomic_json_with_expected_fields(self, tmp_path, monkeypatch):
        import json
        import os
        status = tmp_path / "runtime" / "status.json"
        monkeypatch.setattr("wayfinder.config.STATUS_PATH", str(status))

        ns = SimpleNamespace(
            app_state=AppState.RECORDING, active_tab="settings", session_generation=7,
        )
        wayfinder_main.WayfinderApp._write_status_breadcrumb(ns)

        assert status.exists(), "breadcrumb file must be created (dirs auto-made)"
        data = json.loads(status.read_text())
        assert data["state"] == "RECORDING"
        assert data["tab"] == "settings"
        assert data["generation"] == 7
        assert data["pid"] == os.getpid()
        assert isinstance(data["ts"], (int, float))
        # No leftover temp files from the atomic write.
        assert not list(status.parent.glob("*.tmp"))

    def test_breadcrumb_never_raises_on_bad_path(self, monkeypatch):
        # A write failure (unwritable dir) must be swallowed — a diagnostic
        # breadcrumb must never break a state transition.
        monkeypatch.setattr("wayfinder.config.STATUS_PATH", "/proc/nonexistent/status.json")
        ns = SimpleNamespace(app_state=AppState.IDLE, active_tab="dictate",
                             session_generation=0)
        wayfinder_main.WayfinderApp._write_status_breadcrumb(ns)  # must not raise


class TestMacCaptureOrder:
    """macOS starts the microphone before the (acked) RECORDING overlay."""

    def test_capture_starts_before_recording_state(self, app, monkeypatch):
        order = []
        monkeypatch.setattr(wayfinder_main, "IS_MACOS", True)
        monkeypatch.setattr(app.recorder, "start", lambda: order.append("mic"))
        real_update = app.update_state
        monkeypatch.setattr(app, "update_state",
                            lambda state, *a, **k: (order.append(state), real_update(state, *a, **k)))
        app.config["chunked_mode"] = "off"
        app.start_recording()
        assert order[:2] == ["mic", AppState.RECORDING]

    def test_windows_also_captures_first(self, app, monkeypatch):
        order = []
        monkeypatch.setattr(wayfinder_main, "IS_MACOS", False)
        monkeypatch.setattr(wayfinder_main, "IS_WINDOWS", True)
        monkeypatch.setattr(app.recorder, "start", lambda: order.append("mic"))
        real_update = app.update_state
        monkeypatch.setattr(app, "update_state",
                            lambda state, *a, **k: (order.append(state), real_update(state, *a, **k)))
        app.config["chunked_mode"] = "off"
        app.start_recording()
        assert order[:2] == ["mic", AppState.RECORDING]

    def test_linux_keeps_state_first(self, app, monkeypatch):
        order = []
        monkeypatch.setattr(wayfinder_main, "IS_MACOS", False)
        monkeypatch.setattr(wayfinder_main, "IS_WINDOWS", False)
        monkeypatch.setattr(app.recorder, "start", lambda: order.append("mic"))
        real_update = app.update_state
        monkeypatch.setattr(app, "update_state",
                            lambda state, *a, **k: (order.append(state), real_update(state, *a, **k)))
        app.config["chunked_mode"] = "off"
        app.start_recording()
        assert order[:2] == [AppState.RECORDING, "mic"]


class TestMacPreemptFinishTail:
    """macOS: a press during the 800 ms minimum-PROCESSING display starts the
    next dictation instead of being swallowed (the text is already in)."""

    def _through_injection(self, app, monkeypatch):
        monkeypatch.setattr(wayfinder_main, "transcribe_with_config",
                            lambda path, cfg, **k: "First dictation.")
        monkeypatch.setattr(wayfinder_main, "inject_text", lambda text, **k: None)
        app.config["chunked_mode"] = "off"
        app.on_record_button()
        app.on_record_button()
        app.pump_events()  # transcription done → paste
        app.pump_events()  # Mac finishes immediately; Windows/Linux retain the tail.
        if wayfinder_main.IS_MACOS:
            assert app._finish_injection_job is None
            assert app.app_state == AppState.IDLE
        else:
            assert app._finish_injection_job is not None
            assert app.app_state != AppState.IDLE

    def test_fast_completion_starts_next_recording(self, app, monkeypatch):
        monkeypatch.setattr(wayfinder_main, "IS_MACOS", True)
        self._through_injection(app, monkeypatch)
        app.on_hotkey()
        assert app.app_state == AppState.RECORDING
        assert app._finish_injection_job is None

    def test_press_during_tail_starts_recording_on_windows(self, app, monkeypatch):
        monkeypatch.setattr(wayfinder_main, "IS_MACOS", False)
        monkeypatch.setattr(wayfinder_main, "IS_WINDOWS", True)
        self._through_injection(app, monkeypatch)
        app.on_hotkey()
        assert app.app_state == AppState.RECORDING
        assert app._finish_injection_job is None

    def test_linux_still_ignores_it(self, app, monkeypatch):
        monkeypatch.setattr(wayfinder_main, "IS_MACOS", False)
        monkeypatch.setattr(wayfinder_main, "IS_WINDOWS", False)
        self._through_injection(app, monkeypatch)
        before = app.app_state
        app.on_hotkey()
        assert app.app_state == before


# ===========================================================================
# Overlay restart: a dictation it cut short is never typed
# ===========================================================================

class TestARestartCutShortDictationIsNeverTyped:
    """Sol PR 2 r12: the overlay restart stopped a chunk's helper, the exec
    failed and helpers reopened. The chunk counted as failed, so the
    finalizer typed the chunks that had finished, or reported silence."""

    @pytest.fixture
    def restart(self, app, monkeypatch, tmp_path):
        import os
        from wayfinder.core.llama_server import LlamaServerManager
        from wayfinder.core.transcriber import WhisperServerBackend
        import sys
        from wayfinder.utils import child_supervisor

        def no_exec(*_args):
            raise OSError("exec failed")

        monkeypatch.setattr(os, "execv", no_exec)
        if sys.platform != "win32":   # POSIX only: the app's import of it fails there
            from wayfinder.utils import overlay_process
            monkeypatch.setattr(overlay_process, "kill_stale_overlay_from_pidfile", lambda: None)
        # Every chunk carries speech, so each one reaches its transcription.
        from wayfinder.core.recorder import SpeechActivity
        monkeypatch.setattr(wayfinder_main, "analyze_wav_speech_activity",
                            lambda _path: SpeechActivity("speech", 0.5, 0.05, 0.5))
        app.warm_mic = SimpleNamespace(device=7, close=lambda: None)
        typed = []
        monkeypatch.setattr(wayfinder_main, "inject_text", lambda text, *_a, **_k: typed.append(text))
        child_supervisor.reopen_tracked()
        yield SimpleNamespace(typed=typed, chunk=str(tmp_path / "chunk.wav"))
        WhisperServerBackend.reopen()
        LlamaServerManager.reopen()

    @staticmethod
    def _helper_transcription(monkeypatch, tmp_path, text, hold):
        """transcribe_with_config running a real tracked helper; `hold` keeps
        it running until something stops it."""
        import sys
        from wayfinder.utils import child_supervisor

        running = tmp_path / f"running-{text or 'held'}"

        def transcribe(*_args, **_kwargs):
            child_supervisor.run_tracked(
                [sys.executable, "-c",
                 f"import time; open({str(running)!r}, 'w').close(); time.sleep({30 if hold else 0})"],
                timeout=60,
            )
            return text

        monkeypatch.setattr(wayfinder_main, "transcribe_with_config", transcribe)
        return running

    @pytest.mark.parametrize("store,index", [
        (["chunk one words", ""], 1),
        ([""], 0),
    ], ids=["after a finished chunk", "the only chunk"])
    def test_a_failed_restart_types_nothing_and_returns_to_idle(
            self, app, restart, monkeypatch, tmp_path, store, index):
        import time

        running = self._helper_transcription(monkeypatch, tmp_path, "never typed", hold=True)
        app.app_state = AppState.PROCESSING
        gen = app.session_generation
        worker = threading.Thread(target=app._transcribe_chunk,
                                  args=(restart.chunk, index, gen, store), daemon=True)
        # The finalizer waits on its own thread, as stop_recording leaves it.
        finalizer = threading.Thread(target=app._finalize_chunked_transcription,
                                     args=(len(store), gen, store, FakeChunkedRecorder()),
                                     daemon=True)
        worker.start()
        finalizer.start()
        deadline = time.time() + 10
        while not running.exists():
            assert time.time() < deadline, "the chunk's helper never started"
            time.sleep(0.02)

        def the_dictation_finishes_during_cleanup(*_args):
            # After the helper stop, before the reopen, as an exec would.
            worker.join(10)
            finalizer.join(10)
            raise OSError("exec failed")

        import os
        monkeypatch.setattr(os, "execv", the_dictation_finishes_during_cleanup)
        app._restart_for_overlay_change()   # stops the helper; the exec fails
        assert not worker.is_alive(), "the restart did not stop the chunk's helper"
        assert not finalizer.is_alive()
        assert store[index] in ("[error]", "")   # failed, or skipped as superseded

        events = []
        while not app.event_queue.empty():
            events.append(app.event_queue.get_nowait())
        terminal = {wayfinder_main.EventType.CHUNKED_TRANSCRIPTION_DONE,
                    wayfinder_main.EventType.TRANSCRIPTION_ERROR}
        assert not [e for e in events if e[0] in terminal], "a retired dictation reported a result"
        for event_type, data in events:
            app.handle_event(event_type, data)
        assert restart.typed == []
        assert app.app_state == AppState.IDLE

    def test_dictation_works_after_a_failed_restart(self, app, restart, monkeypatch, tmp_path):
        # The reopen gives helpers back: the next dictation is typed.
        app._restart_for_overlay_change()
        assert app.app_state == AppState.IDLE
        self._helper_transcription(monkeypatch, tmp_path, "fresh words", hold=False)
        app.session_generation += 1   # start_recording's new session
        app.app_state = AppState.PROCESSING
        gen = app.session_generation
        store = [""]
        app._transcribe_chunk(restart.chunk, 0, gen, store)
        assert store == ["fresh words"]
        app._finalize_chunked_transcription(1, gen, store, FakeChunkedRecorder())
        app.pump_events()
        assert restart.typed == ["fresh words"]


class TestCleanupAfterAReset:
    """Sol mac r8: a reset while the llama-server cleanup runs retires the
    dictation there too. The request that then times out restarts no server
    (it could be the next dictation's), counts no failure and starts no CLI
    fallback, in single-shot and chunked dictation alike."""

    TEXT = "um so this is the dictation that the reset threw away just now okay"
    CLEANUP = {
        "output_tone": "minimal", "post_processing_enabled": True,
        "normal_llm_cleanup": True, "fast_filler_removal": False,
        "post_processing_backend": "llama_cpp",
    }

    @pytest.fixture
    def cleanup(self, app, monkeypatch, tmp_path):
        """The real llama cleanup ladder up to the server request, which a
        reset interrupts (when asked) before it times out."""
        import socket
        import subprocess
        import wayfinder.license as license_module
        from wayfinder.core import postprocessor, transcriber
        from wayfinder.core.llama_server import LlamaServerManager as M, LlamaServerSuperseded

        gate = SimpleNamespace(has_feature=lambda _feature: True)
        monkeypatch.setattr(license_module, "get_feature_gate", lambda: gate)
        cls = transcriber.WhisperServerBackend
        monkeypatch.setattr(cls, "_abandoned", cls._abandoned)
        for name in ("llama-simple", "llama-server", "m.gguf"):
            (tmp_path / name).touch()
        backend = postprocessor.LlamaCppCliBackend(
            llama_binary=str(tmp_path / "llama-simple"),
            model_path=str(tmp_path / "m.gguf"), residency="auto")
        monkeypatch.setattr(backend, "_resident_model", lambda: None)
        monkeypatch.setattr(postprocessor, "get_backend", lambda _config: backend)
        app.config.update(self.CLEANUP, llama_cpp_model_path=str(tmp_path / "m.gguf"))
        seen = SimpleNamespace(reset=None, requests=0, restarts=[], failures=[], cli=[])

        def escape():
            cls.abandon_requests()
            if seen.reset != "token":   # "token": a retirement alone (Sol mac r9)
                app.session_generation += 1

        def ensure(**_kwargs):
            if seen.reset == "start":   # Escape, and the start is cancelled
                escape()
                raise LlamaServerSuperseded("cancelled")
            return 8179

        def complete(**_kwargs):
            seen.requests += 1
            if seen.reset in ("request", "token"):   # Escape, as the request runs
                escape()
            raise socket.timeout()

        def run_cli(cmd, **_kwargs):
            seen.cli.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(M, "_closed", False)
        monkeypatch.setattr(M, "ensure", ensure)
        monkeypatch.setattr(M, "serving", lambda: None)
        monkeypatch.setattr(M, "still_ours", lambda *_a: True)
        monkeypatch.setattr(M, "complete", complete)
        monkeypatch.setattr(M, "restart", lambda *a: seen.restarts.append(a))
        monkeypatch.setattr(M, "note_failure", lambda *a: seen.failures.append(a) or False)
        monkeypatch.setattr(backend, "_subprocess_target", lambda deadline=None: ("llama-simple", 0))
        monkeypatch.setattr(postprocessor, "run_tracked", run_cli)

        text = self.TEXT

        class Asr:
            custom_vocabulary = []

            def transcribe(self, audio_path, context=""):
                return text
        monkeypatch.setattr(transcriber, "get_backend", lambda _config: Asr())
        monkeypatch.setattr(WApp, "_asr_config_for_dictation", lambda _self: dict(app.config))
        gen = app.session_generation
        app._request_tokens = {gen: cls.request_token()}
        return seen, gen

    @staticmethod
    def _events(app):
        events = []
        while not app.event_queue.empty():
            events.append(app.event_queue.get_nowait()[0])
        return events

    @staticmethod
    def _settle(seen):
        import time as _time
        deadline = _time.monotonic() + 2   # the restart runs on its own thread
        while not seen.restarts and _time.monotonic() < deadline:
            _time.sleep(0.01)

    @pytest.mark.parametrize("reset", ["request", "start", None])
    def test_single_shot(self, app, cleanup, tmp_path, reset):
        seen, gen = cleanup
        seen.reset = reset
        audio = tmp_path / "dictation.wav"
        audio.write_bytes(b"\x00")
        app.transcribe_and_inject(str(audio), gen)
        self._settle(seen)
        events = self._events(app)
        assert seen.requests == (0 if reset == "start" else 1)
        if reset:
            assert (seen.restarts, seen.failures, seen.cli) == ([], [], [])
            assert wayfinder_main.EventType.TRANSCRIPTION_DONE not in events
        else:   # the same failure, unretired: restarted and served by the CLI
            assert len(seen.restarts) == 1 and len(seen.cli) == 1
            assert wayfinder_main.EventType.TRANSCRIPTION_DONE in events

    @pytest.mark.parametrize("reset", ["request", "token", None])
    def test_chunked(self, app, cleanup, reset):
        seen, gen = cleanup
        seen.reset = reset
        store = [self.TEXT]
        app.chunk_transcriptions = store
        app._finalize_chunked_transcription(1, gen, store, FakeChunkedRecorder())
        self._settle(seen)
        events = self._events(app)
        assert seen.requests == 1
        if reset:
            assert (seen.restarts, seen.failures, seen.cli) == ([], [], [])
            assert events == []
        else:
            assert len(seen.restarts) == 1 and len(seen.cli) == 1
            assert events == [wayfinder_main.EventType.CHUNKED_TRANSCRIPTION_DONE]


def test_clear_in_history_also_empties_the_activity_log_file(tmp_path):
    path = tmp_path / "activity.log"
    path.write_text("")
    path.chmod(0o600)
    mode = path.stat().st_mode
    app = SimpleNamespace(
        _activity_log_path=path, event_queue=queue.Queue(),
        log_textbox=SimpleNamespace(configure=lambda **_kw: None, delete=lambda *_a: None),
        _update_log_placeholder=lambda: None)
    app._append_activity_log = lambda line: WApp._append_activity_log(app, line)

    WApp.log(app, "my private words")
    assert "my private words" in path.read_text(encoding="utf-8")
    WApp.clear_log(app)
    assert path.read_text(encoding="utf-8") == ""

    WApp.log(app, "after clearing")
    assert path.read_text(encoding="utf-8").splitlines()[0].endswith("] after clearing")
    assert path.stat().st_mode == mode
