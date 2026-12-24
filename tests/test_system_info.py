"""The shared CPU / GPU / RAM readout (Advanced + Basic Settings, benchmark)."""

import sys

import pytest

from wayfinder.utils import gpu, system_info


def test_readout_has_three_text_lines():
    info = system_info.get_system_info()
    assert set(info) == {"cpu", "gpu", "ram"}
    assert all(isinstance(value, str) and value for value in info.values())


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_linux_reads_cpu_and_ram_from_proc():
    info = system_info.get_system_info()
    assert info["cpu"] != "Unknown"
    assert info["ram"].endswith(" GB")


def test_every_entry_point_returns_the_same_readout(monkeypatch):
    fixed = {"cpu": "Test CPU", "gpu": "Test GPU", "ram": "8 GB"}
    monkeypatch.setattr(system_info, "get_system_info", lambda: dict(fixed))
    assert gpu.get_system_info() == fixed

    import wayfinder_main

    assert wayfinder_main.BenchmarkRunner.get_system_info() == fixed


NEW_CPU = "processor\t: 0\nflags\t\t: fpu sse4_2 avx f16c fma bmi1 avx2 bmi2\n"
OLD_CPU = "processor\t: 0\nflags\t\t: fpu sse4_2 avx f16c\n"


@pytest.mark.parametrize("cpuinfo,too_old", [
    (NEW_CPU, False),
    (OLD_CPU, True),
    (NEW_CPU.replace(" fma", ""), True),
    ("processor\t: 0\nFeatures\t: fp asimd\n", False),  # not an Intel or AMD chip
    (None, False),  # unreadable: never claim a problem
])
def test_a_processor_without_avx2_is_named(tmp_path, cpuinfo, too_old):
    path = tmp_path / "cpuinfo"
    if cpuinfo is not None:
        path.write_text(cpuinfo)
    assert ("AVX2" in system_info.processor_problem(str(path))) is too_old


@pytest.mark.parametrize("packaged", [True, False])
def test_a_processor_too_old_is_said_at_start_and_after_a_dictation(monkeypatch, packaged):
    from types import SimpleNamespace

    import wayfinder_main

    said = "This processor can't run it."
    monkeypatch.setattr(wayfinder_main, "processor_problem", lambda: said)
    monkeypatch.setattr(wayfinder_main, "IS_APPIMAGE", packaged)
    monkeypatch.setattr(wayfinder_main, "IS_FLATPAK", False)
    monkeypatch.setattr("wayfinder.utils.platform.get_text_injector", lambda: "xdotool")
    App = wayfinder_main.WayfinderApp

    # whisper.cpp dies without a word, so this is all the error there is.
    after = App._error_guidance(None, "whisper.cpp failed: ")
    assert after == (said if packaged else "whisper.cpp failed:")

    banners = []
    app = SimpleNamespace(
        config={"transcription_backend": "whisper_cpp", "whisper_binary": sys.executable,
                "threads_auto_adjusted": True},
        log=lambda message: None,
        _show_error_banner=banners.append,
        _start_portal_keyboard=lambda: None,
    )
    App._check_startup_dependencies(app)
    assert banners == ([said] if packaged else [])
