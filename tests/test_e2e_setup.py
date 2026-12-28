"""
End-to-end tests for the first-run setup wizard flow.

Tests the dependency detection, installation logic, model catalog,
and config updates that happen during onboarding. All system calls
(apt, git, cmake, nvidia-smi, etc.) are mocked.
"""

import io
import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest

from wayfinder.config import DEFAULT_CONFIG, load_config, save_config
from wayfinder.core.setup import (
    WHISPER_MODELS,
    MODEL_DOWNLOAD_BASE,
    Dependency,
    DependencyStatus,
    check_audio,
    check_build_tools,
    check_cuda_toolkit,
    check_gpu_driver,
    check_whisper_cpp,
    check_whisper_model,
    check_ydotool,
    get_dependencies,
    get_missing_system_packages,
    get_recommended_model,
    install_system_packages,
    build_whisper_cpp,
    download_whisper_model,
    _detect_gpu_vendor,
)


@pytest.fixture(autouse=True)
def _model_dirs_in_fake_home(monkeypatch, temp_dir: Path):
    """These tests stage models under a fake home's whisper.cpp/models. The
    download and search folders come from utils.platform (on Windows
    %LOCALAPPDATA%), so point them at that fake home too."""
    fake = temp_dir / "whisper.cpp" / "models"
    monkeypatch.setattr("wayfinder.utils.platform.get_whisper_download_dir", lambda: fake)
    monkeypatch.setattr("wayfinder.utils.platform.get_whisper_host_model_dirs", lambda: [fake])


# =============================================================================
# Helpers
# =============================================================================


def _mock_popen_success(stdout_lines=None):
    """Create a properly-iterable mock Popen for subprocess tests."""
    if stdout_lines is None:
        stdout_lines = ["Done\n"]

    mock_proc = MagicMock()
    mock_proc.stdout = io.StringIO("".join(stdout_lines))
    mock_proc.wait.return_value = None
    mock_proc.returncode = 0
    return mock_proc


def _mock_popen_failure(returncode=1, stdout_lines=None):
    """Create a mock Popen that fails."""
    if stdout_lines is None:
        stdout_lines = ["Error\n"]

    mock_proc = MagicMock()
    mock_proc.stdout = io.StringIO("".join(stdout_lines))
    mock_proc.wait.return_value = None
    mock_proc.returncode = returncode
    return mock_proc


def _wait_done(done_event, timeout=10):
    """Wait for a done_event with timeout, fail test if it doesn't fire."""
    assert done_event.wait(timeout=timeout), "Operation timed out"


# =============================================================================
# Dependency Status Dataclass
# =============================================================================


class TestDependencyStatus:
    """Test the DependencyStatus dataclass."""

    def test_installed_status(self):
        s = DependencyStatus(installed=True, detail="v1.0")
        assert s.installed is True
        assert s.detail == "v1.0"
        assert s.warning == ""
        assert s.error == ""

    def test_missing_status(self):
        s = DependencyStatus(installed=False, error="Not found")
        assert s.installed is False
        assert s.error == "Not found"

    def test_warning_status(self):
        s = DependencyStatus(installed=True, detail="found", warning="daemon not running")
        assert s.installed is True
        assert s.warning == "daemon not running"


# =============================================================================
# Dependency Object
# =============================================================================


class TestDependencyObject:
    """Test the Dependency dataclass and its methods."""

    def test_dependency_check_calls_function(self):
        check_fn = MagicMock(return_value=DependencyStatus(installed=True, detail="ok"))
        dep = Dependency(id="test", name="Test", description="A test dep", _check=check_fn)
        status = dep.check()
        check_fn.assert_called_once()
        assert status.installed is True
        assert dep.is_ok is True

    def test_dependency_is_ok_false_when_not_checked(self):
        dep = Dependency(id="test", name="Test", description="desc")
        assert dep.is_ok is False

    def test_dependency_is_ok_false_when_missing(self):
        check_fn = MagicMock(return_value=DependencyStatus(installed=False, error="missing"))
        dep = Dependency(id="test", name="Test", description="desc", _check=check_fn)
        dep.check()
        assert dep.is_ok is False

    def test_dependency_can_install(self):
        dep_with = Dependency(id="a", name="A", description="", _install=lambda: None)
        dep_without = Dependency(id="b", name="B", description="")
        assert dep_with.can_install is True
        assert dep_without.can_install is False

    def test_dependency_required_flag(self):
        dep = Dependency(id="r", name="Required", description="", required=True)
        opt = Dependency(id="o", name="Optional", description="", required=False)
        assert dep.required is True
        assert opt.required is False


# =============================================================================
# Audio Check
# =============================================================================


class TestCheckAudio:
    """Test audio input device detection."""

    @patch("sounddevice.query_devices")
    def test_audio_found(self, mock_query):
        def side_effect(*args, **kwargs):
            if kwargs.get("kind") == "input":
                return {"name": "USB Mic", "max_input_channels": 2}
            return [
                {"name": "USB Mic", "max_input_channels": 2},
                {"name": "Built-in", "max_input_channels": 1},
            ]
        mock_query.side_effect = side_effect

        status = check_audio()
        assert status.installed is True
        assert "USB Mic" in status.detail
        assert "2 input" in status.detail

    @patch("sounddevice.query_devices")
    def test_no_audio_devices(self, mock_query):
        mock_query.return_value = [
            {"name": "Speaker", "max_input_channels": 0},
        ]
        status = check_audio()
        assert status.installed is False

    @patch.dict("sys.modules", {"sounddevice": None})
    def test_sounddevice_not_importable(self):
        """When sounddevice can't be imported, check_audio returns error."""
        # Force reimport of setup to hit the import error
        status = check_audio()
        assert status.installed is False


# =============================================================================
# ydotool Check
# =============================================================================


@pytest.mark.skipif(sys.platform != "linux", reason="ydotool is Linux-only")
class TestCheckYdotool:
    """Test ydotool detection (Linux-only)."""

    # check_ydotool is an alias for check_text_injection, which now dispatches via
    # get_text_injector() (wtype on Wayland / xdotool on X11 / ydotool fallback). Mock that
    # to pin the backend under test, rather than the old ydotool-only shutil.which mocks.

    def test_portal_backend_is_ready(self):
        """Approved desktop portal -> ready; never 'No text injection backend'."""
        with patch("wayfinder.utils.platform.get_text_injector", return_value="portal"):
            status = check_ydotool()
        assert status.installed is True
        assert "portal" in status.detail

    def test_ydotool_backend_with_daemon_running(self):
        """ydotool backend + a LIVE daemon (per check_ydotool_ready) -> installed."""
        with patch("wayfinder.utils.platform.get_text_injector", return_value="ydotool"), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(True, "ok")):
            status = check_ydotool()
        assert status.installed is True
        assert "daemon" in status.detail.lower()

    def test_ydotool_backend_without_daemon(self):
        """Daemon down and NOT self-provisionable -> installed + blocking warning."""
        with patch("wayfinder.utils.platform.get_text_injector", return_value="ydotool"), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(False, "down")), \
             patch("wayfinder.core.setup.can_self_provision_ydotoold", return_value=False):
            status = check_ydotool()
        assert status.installed is True
        assert status.warning != ""  # Should warn about the missing daemon

    def test_ydotool_backend_daemon_down_self_provisions(self):
        """Daemon down and self-provisionable -> not-installed so Setup auto-installs."""
        with patch("wayfinder.utils.platform.get_text_injector", return_value="ydotool"), \
             patch("wayfinder.core.injector.check_ydotool_ready", return_value=(False, "down")), \
             patch("wayfinder.core.setup.can_self_provision_ydotoold", return_value=True):
            status = check_ydotool()
        assert status.installed is False
        assert "one-click" in status.error.lower()

    def test_no_injection_backend_available(self):
        """No wtype/xdotool/ydotool -> not installed, error tells the user to install one."""
        with patch("wayfinder.utils.platform.get_text_injector", return_value="none"):
            status = check_ydotool()
        assert status.installed is False
        assert "install" in status.error.lower()


# =============================================================================
# GPU Driver Check
# =============================================================================


class TestCheckGpuDriver:
    """Test GPU driver detection."""

    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="nvidia")
    @patch("subprocess.run")
    def test_nvidia_driver_working(self, mock_run, mock_vendor):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="NVIDIA GeForce RTX 3090, 535.183.01\n",
        )
        status = check_gpu_driver()
        assert status.installed is True
        assert "NVIDIA" in status.detail or "3090" in status.detail

    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="nvidia")
    @patch("subprocess.run", side_effect=FileNotFoundError)
    def test_nvidia_no_driver(self, mock_run, mock_vendor):
        status = check_gpu_driver()
        assert status.installed is False
        assert "nvidia-smi" in status.error.lower() or "driver" in status.error.lower()

    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="unknown")
    def test_no_gpu_detected(self, mock_vendor):
        status = check_gpu_driver()
        assert status.installed is False
        assert "CPU" in status.error or "No GPU" in status.error


# =============================================================================
# CUDA Toolkit Check
# =============================================================================


class TestCheckCudaToolkit:
    """Test CUDA toolkit detection."""

    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="nvidia")
    @patch("wayfinder.core.setup.shutil.which", return_value="/usr/bin/nvcc")
    @patch("subprocess.run")
    def test_cuda_installed(self, mock_run, mock_which, mock_vendor):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="nvcc: NVIDIA (R) Cuda compiler driver\nrelease 12.4, V12.4.131\n",
        )
        status = check_cuda_toolkit()
        assert status.installed is True
        assert "release" in status.detail.lower() or "12.4" in status.detail

    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="nvidia")
    @patch("wayfinder.core.setup.shutil.which", return_value=None)
    def test_cuda_not_installed(self, mock_which, mock_vendor):
        with patch.object(Path, "exists", return_value=False):
            status = check_cuda_toolkit()
        assert status.installed is False
        assert "CUDA" in status.error

    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="amd")
    def test_cuda_not_needed_for_amd(self, mock_vendor):
        status = check_cuda_toolkit()
        assert status.installed is True
        assert "Not needed" in status.detail


# =============================================================================
# Build Tools Check
# =============================================================================


class TestCheckBuildTools:
    """Test build tool detection."""

    @patch("wayfinder.core.setup.shutil.which")
    def test_all_tools_present(self, mock_which):
        def which_side_effect(name):
            tools = {"git": "/usr/bin/git", "cmake": "/usr/bin/cmake",
                     "make": "/usr/bin/make", "g++": "/usr/bin/g++", "clang++": None}
            return tools.get(name)
        mock_which.side_effect = which_side_effect

        status = check_build_tools()
        assert status.installed is True

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="Windows needs no build toolchain (prebuilt binary download)",
    )
    @patch("wayfinder.core.setup.shutil.which")
    def test_missing_cmake(self, mock_which):
        def which_side_effect(name):
            tools = {"git": "/usr/bin/git", "cmake": None,
                     "make": "/usr/bin/make", "g++": "/usr/bin/g++", "clang++": None}
            return tools.get(name)
        mock_which.side_effect = which_side_effect

        status = check_build_tools()
        assert status.installed is False
        assert "cmake" in status.error.lower()

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="Windows needs no build toolchain (prebuilt binary download)",
    )
    @patch("wayfinder.core.setup.shutil.which")
    def test_missing_compiler(self, mock_which):
        def which_side_effect(name):
            tools = {"git": "/usr/bin/git", "cmake": "/usr/bin/cmake",
                     "make": "/usr/bin/make", "g++": None, "clang++": None}
            return tools.get(name)
        mock_which.side_effect = which_side_effect

        status = check_build_tools()
        assert status.installed is False
        assert "C++" in status.error


# =============================================================================
# whisper.cpp Check
# =============================================================================


@pytest.mark.usefixtures("no_host_binaries")
class TestCheckWhisperCpp:
    """Test whisper.cpp binary detection."""

    def test_whisper_found_at_config_path(self, temp_dir: Path):
        binary = temp_dir / "whisper-cli"
        binary.touch()

        config = {"whisper_binary": str(binary)}

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="--no-gpu", stderr="")
            status = check_whisper_cpp(config)

        assert status.installed is True
        assert "GPU enabled" in status.detail

    def test_whisper_not_found(self, temp_dir: Path):
        """When binary doesn't exist at configured or fallback paths."""
        config = {"whisper_binary": str(temp_dir / "nonexistent")}

        # Mock Path.home so alt paths don't find the real whisper.cpp
        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir / "fakehome"):
            status = check_whisper_cpp(config)

        assert status.installed is False
        assert "not built" in status.error.lower()


# =============================================================================
# Whisper Model Check
# =============================================================================


class TestCheckWhisperModel:
    """Test Whisper model file detection."""

    def test_free_model_found(self, temp_dir: Path):
        """A free-tier weight satisfies the check with no license at all."""
        model = temp_dir / "ggml-base.en.bin"
        model.write_bytes(b"\x00" * 1_600_000)  # 1.6 MB fake model

        config = {"model_path": str(model)}
        status = check_whisper_model(config)
        assert status.installed is True
        assert "base.en" in status.detail

    def test_ultra_model_requires_license(self, temp_dir: Path):
        """An Ultra-gated weight only counts when large_models is licensed.

        License-blind counting made Setup skip the model download while the
        transcriber refused the weight — user ended up dictating into nothing.
        """
        model = temp_dir / "ggml-large-v3-turbo.bin"
        model.write_bytes(b"\x00" * 1_600_000)
        config = {"model_path": str(model)}

        gate = MagicMock()
        gate.has_feature.return_value = False
        with patch("wayfinder.license.get_feature_gate", return_value=gate), \
             patch("wayfinder.core.setup.Path.home", return_value=temp_dir / "fakehome"):
            assert check_whisper_model(config).installed is False

        gate.has_feature.return_value = True
        with patch("wayfinder.license.get_feature_gate", return_value=gate):
            status = check_whisper_model(config)
        assert status.installed is True
        assert "large-v3-turbo" in status.detail

    def test_model_not_found(self, temp_dir: Path):
        """When model doesn't exist at configured path or in model dir."""
        config = {"model_path": str(temp_dir / "nonexistent.bin")}

        # Mock Path.home so it can't find real models
        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir / "fakehome"):
            status = check_whisper_model(config)

        assert status.installed is False
        assert "No usable Whisper model" in status.error

    def test_alternative_model_found(self, temp_dir: Path):
        """If configured model is missing but other models exist, report them."""
        models_dir = temp_dir / "whisper.cpp" / "models"
        models_dir.mkdir(parents=True)
        alt_model = models_dir / "ggml-base.en.bin"
        alt_model.write_bytes(b"\x00" * 466_000)

        config = {"model_path": str(models_dir / "nonexistent.bin")}

        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir):
            status = check_whisper_model(config)

        assert status.installed is True
        assert status.warning != ""
        assert "base" in status.detail.lower()


# =============================================================================
# GPU Vendor Detection
# =============================================================================


class TestDetectGpuVendor:
    """Test GPU vendor auto-detection."""

    @patch("wayfinder.core.setup.sys")
    @patch("wayfinder.core.setup.shutil.which", return_value="/usr/bin/nvidia-smi")
    def test_nvidia_detected_via_smi(self, mock_which, mock_sys):
        mock_sys.platform = "linux"
        vendor = _detect_gpu_vendor()
        assert vendor == "nvidia"

    @patch("wayfinder.core.setup.sys")
    @patch("wayfinder.core.setup.shutil.which", return_value=None)
    @patch("subprocess.run")
    def test_amd_detected_via_lspci(self, mock_run, mock_which, mock_sys):
        mock_sys.platform = "linux"
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="06:00.0 VGA compatible controller: Advanced Micro Devices [AMD/ATI] Navi 31\n",
        )
        with patch.object(Path, "exists", return_value=False):
            vendor = _detect_gpu_vendor()
        assert vendor == "amd"

    @patch("wayfinder.core.setup.sys")
    @patch("wayfinder.core.setup.shutil.which", return_value=None)
    @patch("subprocess.run", side_effect=FileNotFoundError)
    def test_unknown_when_no_tools(self, mock_run, mock_which, mock_sys):
        mock_sys.platform = "linux"
        with patch.object(Path, "exists", return_value=False):
            vendor = _detect_gpu_vendor()
        assert vendor == "unknown"

    def test_macos_apple_silicon(self):
        """On macOS ARM, returns 'apple'."""
        with patch("wayfinder.core.setup.sys") as mock_sys, \
             patch("platform.machine", return_value="arm64"):
            mock_sys.platform = "darwin"
            vendor = _detect_gpu_vendor()
            assert vendor == "apple"


# =============================================================================
# get_dependencies()
# =============================================================================


class TestGetDependencies:
    """Test the dependency list builder."""

    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="nvidia")
    def test_nvidia_includes_cuda_dep(self, mock_vendor, sample_config: dict):
        deps = get_dependencies(sample_config)
        dep_ids = [d.id for d in deps]
        assert "cuda" in dep_ids
        assert "audio" in dep_ids
        assert "ydotool" in dep_ids
        assert "whisper_cpp" in dep_ids
        assert "whisper_model" in dep_ids

    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="amd")
    def test_amd_excludes_cuda_dep(self, mock_vendor, sample_config: dict):
        deps = get_dependencies(sample_config)
        dep_ids = [d.id for d in deps]
        assert "cuda" not in dep_ids

    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="nvidia")
    def test_all_deps_have_check_functions(self, mock_vendor, sample_config: dict):
        deps = get_dependencies(sample_config)
        for dep in deps:
            assert dep._check is not None, f"Dependency '{dep.id}' has no check function"

    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="nvidia")
    def test_required_deps_marked(self, mock_vendor, sample_config: dict):
        deps = get_dependencies(sample_config)
        required_ids = {d.id for d in deps if d.required}
        assert "audio" in required_ids
        assert "ydotool" in required_ids
        assert "whisper_cpp" in required_ids
        assert "whisper_model" in required_ids
        # GPU driver and CUDA are optional
        optional_ids = {d.id for d in deps if not d.required}
        assert "gpu_driver" in optional_ids


# =============================================================================
# Model Catalog
# =============================================================================


class TestModelCatalog:
    """Test the Whisper model catalog."""

    def test_all_models_have_required_fields(self):
        for key, info in WHISPER_MODELS.items():
            assert "label" in info, f"Model '{key}' missing 'label'"
            assert "size" in info, f"Model '{key}' missing 'size'"
            assert "bytes" in info, f"Model '{key}' missing 'bytes'"
            assert "note" in info, f"Model '{key}' missing 'note'"
            assert isinstance(info["bytes"], int)
            assert info["bytes"] > 0

    def test_recommended_model_exists(self):
        model = get_recommended_model()
        assert model in WHISPER_MODELS

    # is_steam_deck() is mocked False so these exercise the GPU-vendor branch
    # deterministically — on real Deck hardware get_recommended_model() short-circuits
    # to base.en regardless of GPU vendor.
    # Turbo Q5 is Ultra-gated (large_models): recommending it to an
    # unlicensed install would leave Setup with a model the transcriber refuses,
    # so the GPU recommendation applies only when the feature gate grants it.
    @patch("wayfinder.core.setup.is_steam_deck", return_value=False)
    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="nvidia")
    def test_nvidia_recommends_large_turbo_when_licensed(self, mock_vendor, mock_deck):
        gate = MagicMock()
        gate.has_feature.return_value = True
        with patch("wayfinder.license.get_feature_gate", return_value=gate):
            assert get_recommended_model() == "large-v3-turbo-q5_0"
        gate.has_feature.assert_called_with("large_models")

    @patch("wayfinder.core.setup.is_steam_deck", return_value=False)
    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="amd")
    def test_amd_recommends_large_turbo_when_licensed(self, mock_vendor, mock_deck):
        gate = MagicMock()
        gate.has_feature.return_value = True
        with patch("wayfinder.license.get_feature_gate", return_value=gate):
            assert get_recommended_model() == "large-v3-turbo-q5_0"

    @patch("wayfinder.core.setup.is_steam_deck", return_value=False)
    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="nvidia")
    def test_gpu_unlicensed_recommends_free_model(self, mock_vendor, mock_deck):
        gate = MagicMock()
        gate.has_feature.return_value = False
        with patch("wayfinder.license.get_feature_gate", return_value=gate):
            assert get_recommended_model() == "base.en"

    @patch("wayfinder.core.setup.is_steam_deck", return_value=False)
    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="unknown")
    def test_cpu_recommends_base_when_unlicensed(self, mock_vendor, mock_deck):
        gate = MagicMock()
        gate.has_feature.return_value = False
        with patch("wayfinder.license.get_feature_gate", return_value=gate):
            assert get_recommended_model() == "base.en"

    def test_download_url_format(self):
        for model_name in WHISPER_MODELS:
            url = f"{MODEL_DOWNLOAD_BASE}/ggml-{model_name}.bin"
            assert url.startswith("https://")
            assert model_name in url

    def test_model_sizes_ordered(self):
        """Models should be listed in increasing size."""
        sizes = [info["bytes"] for info in WHISPER_MODELS.values()]
        assert sizes == sorted(sizes), "Models should be ordered by size"


# =============================================================================
# get_missing_system_packages()
# =============================================================================


class TestGetMissingSystemPackages:
    """Test detection of missing system packages."""

    @patch("wayfinder.core.setup.sys")
    @patch("wayfinder.core.setup.shutil.which")
    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="nvidia")
    def test_all_missing(self, mock_vendor, mock_which, mock_sys):
        mock_sys.platform = "linux"
        mock_which.return_value = None
        pkgs = get_missing_system_packages()
        assert "ydotool" in pkgs
        assert "git" in pkgs
        assert "cmake" in pkgs
        assert "build-essential" in pkgs
        assert "nvidia-cuda-toolkit" in pkgs

    @patch("wayfinder.core.setup.shutil.which")
    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="amd")
    def test_all_installed_amd(self, mock_vendor, mock_which):
        mock_which.side_effect = lambda name: f"/usr/bin/{name}"
        pkgs = get_missing_system_packages()
        assert "nvidia-cuda-toolkit" not in pkgs

    @patch("wayfinder.core.setup.sys")
    @patch("wayfinder.core.setup.shutil.which")
    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="unknown")
    def test_only_ydotool_missing(self, mock_vendor, mock_which, mock_sys):
        mock_sys.platform = "linux"
        def which_side_effect(name):
            if name == "ydotool":
                return None
            return f"/usr/bin/{name}"
        mock_which.side_effect = which_side_effect
        pkgs = get_missing_system_packages()
        assert "ydotool" in pkgs
        assert "git" not in pkgs


# =============================================================================
# install_system_packages() (mocked)
# =============================================================================


@pytest.mark.skipif(sys.platform != "linux", reason="Linux package manager tests")
class TestInstallSystemPackages:
    """Test the system package installation flow (all mocked)."""

    @patch("wayfinder.core.setup._detect_package_manager", return_value="dnf")
    @patch("subprocess.run")
    @patch("subprocess.Popen")
    def test_install_calls_pkexec_success(self, mock_popen, mock_run, mock_pkg_mgr):
        mock_popen.return_value = _mock_popen_success(["Reading...\n", "Done\n"])
        mock_run.return_value = MagicMock(returncode=0)

        log_messages = []
        done_result = {}
        done_event = threading.Event()

        install_system_packages(
            lambda msg: log_messages.append(msg),
            lambda s, d: (done_result.update({"success": s}), done_event.set()),
            packages=["ydotool", "cmake"],
        )
        _wait_done(done_event)

        assert done_result["success"] is True
        cmd_args = mock_popen.call_args[0][0]
        assert cmd_args[0] == "pkexec"

    @patch("subprocess.Popen")
    def test_install_cancelled_by_user(self, mock_popen):
        mock_popen.return_value = _mock_popen_failure(returncode=126)

        done_result = {}
        done_event = threading.Event()

        install_system_packages(
            lambda m: None,
            lambda s, d: (done_result.update({"success": s}), done_event.set()),
            packages=["ydotool"],
        )
        _wait_done(done_event)

        assert done_result["success"] is False

    @patch("wayfinder.core.setup._detect_package_manager", return_value="dnf")
    @patch("subprocess.Popen", side_effect=FileNotFoundError)
    def test_install_pkexec_not_found(self, mock_popen, mock_pkg_mgr):
        done_result = {}
        done_event = threading.Event()

        install_system_packages(
            lambda m: None,
            lambda s, d: (done_result.update({"success": s, "detail": d}), done_event.set()),
            packages=["ydotool"],
        )
        _wait_done(done_event)

        assert done_result["success"] is False
        assert "manual install needed" in done_result["detail"].lower()

    @patch("wayfinder.core.setup._detect_package_manager", return_value="apt")
    @patch("subprocess.run")
    @patch("subprocess.Popen")
    def test_ydotool_daemon_enabled_after_install(self, mock_popen, mock_run, mock_pkg_mgr):
        """After installing ydotool, systemctl enable should be called."""
        mock_popen.return_value = _mock_popen_success(["Done\n"])
        mock_run.return_value = MagicMock(returncode=0)

        log_messages = []
        done_event = threading.Event()

        install_system_packages(
            lambda msg: log_messages.append(msg),
            lambda s, d: done_event.set(),
            packages=["ydotool"],
        )
        _wait_done(done_event)

        # systemctl enable should have been called via subprocess.run. Which call
        # carries it depends on the package manager (apt/dnf bundle it into one pkexec
        # invocation; pacman issues a separate `systemctl --user` call), so scan the
        # whole call list rather than only the last call.
        assert mock_run.called
        all_args = str(mock_run.call_args_list)
        assert "systemctl" in all_args


# =============================================================================
# build_whisper_cpp() (mocked)
# =============================================================================


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows provisions whisper via a prebuilt-binary download, not a from-source build",
)
class TestBuildWhisperCpp:
    """Test the whisper.cpp build flow (all mocked)."""

    @patch("wayfinder.core.setup._run_cmd")
    def test_clone_and_build_cuda(self, mock_run_cmd, temp_dir: Path):
        """Should clone, configure with CUDA, and build."""
        done_result = {}
        done_event = threading.Event()

        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir):
            # Create the expected binary path so the check passes
            binary_path = temp_dir / "whisper.cpp" / "build" / "bin" / "whisper-cli"
            binary_path.parent.mkdir(parents=True, exist_ok=True)
            binary_path.touch()

            build_whisper_cpp(
                lambda m: None,
                lambda s, d: (done_result.update({"success": s, "detail": d}), done_event.set()),
                use_cuda=True,
            )
            _wait_done(done_event)

        assert done_result["success"] is True
        # Verify cmake was called with CUDA flag
        cmake_calls = [c for c in mock_run_cmd.call_args_list
                       if any("cmake" in str(arg) for arg in c[0])]
        assert len(cmake_calls) >= 1
        cmake_args = str(cmake_calls[0])
        assert "GGML_CUDA" in cmake_args

    @patch("wayfinder.core.setup._run_cmd")
    def test_build_vulkan_for_amd(self, mock_run_cmd, temp_dir: Path):
        """AMD GPU should build with Vulkan flag."""
        done_result = {}
        done_event = threading.Event()

        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir):
            binary_path = temp_dir / "whisper.cpp" / "build" / "bin" / "whisper-cli"
            binary_path.parent.mkdir(parents=True, exist_ok=True)
            binary_path.touch()

            build_whisper_cpp(
                lambda m: None,
                lambda s, d: (done_result.update({"success": s}), done_event.set()),
                use_vulkan=True,
            )
            _wait_done(done_event)

        cmake_calls = [c for c in mock_run_cmd.call_args_list
                       if any("cmake" in str(arg) for arg in c[0])]
        cmake_args = str(cmake_calls[0])
        assert "GGML_VULKAN" in cmake_args

    @patch("wayfinder.core.setup._run_cmd", side_effect=subprocess.CalledProcessError(1, ["cmake"]))
    def test_build_failure(self, mock_run_cmd, temp_dir: Path):
        """Build failure should report error."""
        done_result = {}
        done_event = threading.Event()

        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir):
            build_whisper_cpp(
                lambda m: None,
                lambda s, d: (done_result.update({"success": s}), done_event.set()),
            )
            _wait_done(done_event)

        assert done_result["success"] is False


# =============================================================================
# download_whisper_model() (mocked)
# =============================================================================


def _unpin_digest(monkeypatch, model_name="base.en"):
    """Drop a model's pinned sha256 so a stub payload can stand in for weights.

    Setup downloads are digest-verified and size-bounded since the 2026-08-17
    audit; tests that only exercise transport mechanics would otherwise have to
    fake the real 77 MB model byte for byte. Both gates have dedicated coverage
    in TestModelDigestVerification.
    """
    from wayfinder.core.setup import WHISPER_MODELS

    entry = {
        k: v for k, v in WHISPER_MODELS[model_name].items() if k not in ("sha256", "bytes")
    }
    monkeypatch.setitem(WHISPER_MODELS, model_name, entry)


class TestModelDigestVerification:
    """A downloaded model must match its pinned digest before it is installed."""

    @patch("requests.get")
    def test_mismatched_digest_is_not_installed(self, mock_get, temp_dir: Path, monkeypatch):
        import hashlib

        from wayfinder.core.setup import WHISPER_MODELS

        models = temp_dir / "whisper.cpp" / "models"
        models.mkdir(parents=True)
        entry = dict(WHISPER_MODELS["base.en"])
        entry["sha256"] = hashlib.sha256(b"the real weights").hexdigest()
        entry["bytes"] = 12_000_000  # server returns this many bytes, wrong content
        monkeypatch.setitem(WHISPER_MODELS, "base.en", entry)

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-length": "12000000"}
        mock_response.iter_content.return_value = [b"\x00" * 12_000_000]
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        done_result, done_event = {}, threading.Event()
        # The app's own model folder (Windows keeps it under %LOCALAPPDATA%),
        # so the test never writes into the real profile.
        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir), \
                patch("wayfinder.core.setup.get_user_whisper_models_dir",
                      return_value=temp_dir / "whisper.cpp" / "models"):
            download_whisper_model(
                "base.en",
                lambda m: None,
                lambda s, d: (done_result.update({"success": s, "detail": d}), done_event.set()),
            )
            _wait_done(done_event)

        assert done_result["success"] is False
        # The user gets prose and a next step, not two hex digests.
        assert "doesn't match" in done_result["detail"]
        assert "sha256" not in done_result["detail"].lower()
        assert not (models / "ggml-base.en.bin").exists()
        assert not list(models.glob("*.part"))

    @patch("requests.get")
    def test_matching_digest_installs(self, mock_get, temp_dir: Path, monkeypatch):
        import hashlib

        from wayfinder.core.setup import WHISPER_MODELS

        models = temp_dir / "whisper.cpp" / "models"
        models.mkdir(parents=True)
        payload = b"\x00" * 12_000_000
        entry = dict(WHISPER_MODELS["base.en"])
        entry["sha256"] = hashlib.sha256(payload).hexdigest()
        entry["bytes"] = len(payload)
        monkeypatch.setitem(WHISPER_MODELS, "base.en", entry)

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-length": str(len(payload))}
        mock_response.iter_content.return_value = [payload]
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        done_result, done_event = {}, threading.Event()
        # The app's own model folder (Windows keeps it under %LOCALAPPDATA%),
        # so the test never writes into the real profile.
        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir), \
                patch("wayfinder.core.setup.get_user_whisper_models_dir",
                      return_value=temp_dir / "whisper.cpp" / "models"):
            download_whisper_model(
                "base.en",
                lambda m: None,
                lambda s, d: (done_result.update({"success": s, "detail": d}), done_event.set()),
            )
            _wait_done(done_event)

        assert done_result["success"] is True
        assert (models / "ggml-base.en.bin").exists()

    @patch("requests.get")
    def test_transport_failure_retries_once(self, mock_get, temp_dir: Path, monkeypatch):
        """A dropped connection retries automatically; the user sees success."""
        import requests as _requests

        _unpin_digest(monkeypatch)
        (temp_dir / "whisper.cpp" / "models").mkdir(parents=True)

        good = MagicMock()
        good.status_code = 200
        good.headers = {"content-length": "12000000"}
        good.iter_content.return_value = [b"\x00" * 12_000_000]
        good.raise_for_status = MagicMock()
        mock_get.side_effect = [_requests.ConnectionError("reset by peer"), good]

        done_result, done_event = {}, threading.Event()
        # The app's own model folder (Windows keeps it under %LOCALAPPDATA%),
        # so the test never writes into the real profile.
        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir), \
                patch("wayfinder.core.setup.get_user_whisper_models_dir",
                      return_value=temp_dir / "whisper.cpp" / "models"):
            download_whisper_model(
                "base.en",
                lambda m: None,
                lambda s, d: (done_result.update({"success": s, "detail": d}), done_event.set()),
            )
            _wait_done(done_event)

        assert done_result["success"] is True
        assert mock_get.call_count == 2

    @patch("requests.get")
    def test_digest_mismatch_is_not_retried(self, mock_get, temp_dir: Path, monkeypatch):
        """Refetching identical bytes cannot fix a wrong pin — do not spend it."""
        import hashlib

        from wayfinder.core.setup import WHISPER_MODELS

        (temp_dir / "whisper.cpp" / "models").mkdir(parents=True)
        entry = dict(WHISPER_MODELS["base.en"])
        entry["sha256"] = hashlib.sha256(b"the real weights").hexdigest()
        entry["bytes"] = 12_000_000
        monkeypatch.setitem(WHISPER_MODELS, "base.en", entry)

        resp = MagicMock()
        resp.status_code = 200
        resp.headers = {"content-length": "12000000"}
        resp.iter_content.return_value = [b"\x00" * 12_000_000]
        resp.raise_for_status = MagicMock()
        mock_get.return_value = resp

        done_result, done_event = {}, threading.Event()
        # The app's own model folder (Windows keeps it under %LOCALAPPDATA%),
        # so the test never writes into the real profile.
        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir), \
                patch("wayfinder.core.setup.get_user_whisper_models_dir",
                      return_value=temp_dir / "whisper.cpp" / "models"):
            download_whisper_model(
                "base.en",
                lambda m: None,
                lambda s, d: (done_result.update({"success": s, "detail": d}), done_event.set()),
            )
            _wait_done(done_event)

        assert done_result["success"] is False
        assert mock_get.call_count == 1

    def test_setup_urls_are_revision_pinned(self):
        """`main` is mutable — Setup must fetch a fixed revision."""
        from wayfinder.core.setup import LLM_MODELS, MODEL_DOWNLOAD_BASE

        assert "/resolve/main" not in MODEL_DOWNLOAD_BASE
        for key, info in LLM_MODELS.items():
            assert "/resolve/main/" not in info["url"], key


class TestDownloadWhisperModel:
    """Test model download flow (all mocked)."""

    @patch("requests.get")
    def test_successful_download(self, mock_get, temp_dir: Path, monkeypatch):
        _unpin_digest(monkeypatch)
        (temp_dir / "whisper.cpp" / "models").mkdir(parents=True)

        # 12MB payload — must clear the 10MB error-page floor in _download_model_file
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-length": "12000000"}
        mock_response.iter_content.return_value = [b"\x00" * 6_000_000, b"\x00" * 6_000_000]
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        done_result = {}
        progress_calls = []
        done_event = threading.Event()

        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir):
            download_whisper_model(
                "base.en",
                lambda m: None,
                lambda s, d: (done_result.update({"success": s, "detail": d}), done_event.set()),
                progress=lambda dl, tot: progress_calls.append((dl, tot)),
            )
            _wait_done(done_event)

        assert done_result["success"] is True
        assert "base.en" in done_result["detail"]
        # Verify correct URL
        url = mock_get.call_args[0][0]
        assert "ggml-base.en.bin" in url
        assert len(progress_calls) > 0

    @patch("requests.get", side_effect=Exception("Network error"))
    def test_download_failure(self, mock_get, temp_dir: Path, monkeypatch):
        _unpin_digest(monkeypatch)
        (temp_dir / "whisper.cpp" / "models").mkdir(parents=True)

        done_result = {}
        done_event = threading.Event()

        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir):
            download_whisper_model(
                "base.en",
                lambda m: None,
                lambda s, d: (done_result.update({"success": s}), done_event.set()),
            )
            _wait_done(done_event)

        assert done_result["success"] is False

    @patch("requests.get")
    def test_partial_download_cleaned_up(self, mock_get, temp_dir: Path):
        """If download fails mid-stream, the .part file should be removed."""
        models_dir = temp_dir / "whisper.cpp" / "models"
        models_dir.mkdir(parents=True)

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-length": "1000"}
        mock_response.iter_content.side_effect = Exception("Connection lost")
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        done_event = threading.Event()

        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir):
            download_whisper_model("base.en", lambda m: None, lambda s, d: done_event.set())
            _wait_done(done_event)

        part_file = models_dir / "ggml-base.en.bin.part"
        assert not part_file.exists()

    @patch("requests.get")
    def test_truncated_download_rejected(self, mock_get, temp_dir: Path, monkeypatch):
        _unpin_digest(monkeypatch)
        """Fewer bytes than content-length (silent CDN truncation) must fail."""
        models_dir = temp_dir / "whisper.cpp" / "models"
        models_dir.mkdir(parents=True)

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-length": "20000000"}
        mock_response.iter_content.return_value = [b"\x00" * 11_000_000]  # short body
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        done_result = {}
        done_event = threading.Event()
        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir):
            download_whisper_model(
                "base.en",
                lambda m: None,
                lambda s, d: (done_result.update({"success": s, "detail": d}), done_event.set()),
            )
            _wait_done(done_event)

        assert done_result["success"] is False
        assert "incomplete" in done_result["detail"]
        assert not (models_dir / "ggml-base.en.bin").exists()
        assert not (models_dir / "ggml-base.en.bin.part").exists()

    @patch("requests.get")
    def test_error_page_rejected(self, mock_get, temp_dir: Path, monkeypatch):
        _unpin_digest(monkeypatch)
        """A tiny 200 body (HTML error page) must never become a model file."""
        models_dir = temp_dir / "whisper.cpp" / "models"
        models_dir.mkdir(parents=True)

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {}  # no content-length
        mock_response.iter_content.return_value = [b"<html>Service Unavailable</html>"]
        mock_response.raise_for_status = MagicMock()
        mock_get.return_value = mock_response

        done_result = {}
        done_event = threading.Event()
        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir):
            download_whisper_model(
                "base.en",
                lambda m: None,
                lambda s, d: (done_result.update({"success": s, "detail": d}), done_event.set()),
            )
            _wait_done(done_event)

        assert done_result["success"] is False
        assert "too small" in done_result["detail"]
        assert not (models_dir / "ggml-base.en.bin").exists()

    @patch("requests.get")
    def test_rate_limit_message(self, mock_get, temp_dir: Path, monkeypatch):
        _unpin_digest(monkeypatch)
        """HTTP 429 should surface a clear retry-later message."""
        (temp_dir / "whisper.cpp" / "models").mkdir(parents=True)

        mock_response = MagicMock()
        mock_response.status_code = 429
        mock_get.return_value = mock_response

        done_result = {}
        done_event = threading.Event()
        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir):
            download_whisper_model(
                "base.en",
                lambda m: None,
                lambda s, d: (done_result.update({"success": s, "detail": d}), done_event.set()),
            )
            _wait_done(done_event)

        assert done_result["success"] is False
        assert "rate-limiting" in done_result["detail"]


# =============================================================================
# Config Integration (setup_completed flag)
# =============================================================================


class TestSetupConfigIntegration:
    """Test that setup completion is persisted in config."""

    def test_setup_completed_defaults_to_false(self):
        """DEFAULT_CONFIG should have setup_completed set to False."""
        assert DEFAULT_CONFIG.get("setup_completed") is False

    def test_setup_completed_persists(self, temp_config_dir: Path):
        """Setting setup_completed should survive save/load."""
        import wayfinder.config as cfg_mod

        original_dir = cfg_mod.CONFIG_DIR
        original_file = cfg_mod.CONFIG_FILE
        try:
            cfg_mod.CONFIG_DIR = temp_config_dir
            cfg_mod.CONFIG_FILE = temp_config_dir / "config.json"

            config = load_config()
            assert config.get("setup_completed", False) is False

            config["setup_completed"] = True
            save_config(config)

            reloaded = load_config()
            assert reloaded["setup_completed"] is True
        finally:
            cfg_mod.CONFIG_DIR = original_dir
            cfg_mod.CONFIG_FILE = original_file

    @pytest.mark.linux_only
    def test_config_paths_updated_after_setup(self, temp_config_dir: Path):
        """Setup should update whisper_binary and model_path in config."""
        import wayfinder.config as cfg_mod

        original_dir = cfg_mod.CONFIG_DIR
        original_file = cfg_mod.CONFIG_FILE
        try:
            cfg_mod.CONFIG_DIR = temp_config_dir
            cfg_mod.CONFIG_FILE = temp_config_dir / "config.json"

            config = load_config()
            # Real files: load_config() repairs a missing whisper_binary to
            # whatever whisper-cli the host has, which made this host-dependent.
            build = temp_config_dir / "whisper.cpp"
            (build / "build" / "bin").mkdir(parents=True)
            (build / "models").mkdir()
            new_binary = str(build / "build" / "bin" / "whisper-cli")
            new_model = str(build / "models" / "ggml-large-v3-turbo.bin")
            Path(new_binary).write_text("#!/bin/sh\n")
            Path(new_binary).chmod(0o755)
            Path(new_model).write_bytes(b"\x00")

            config["whisper_binary"] = new_binary
            config["model_path"] = new_model
            config["setup_completed"] = True
            save_config(config)

            reloaded = load_config()
            assert reloaded["whisper_binary"] == new_binary
            assert reloaded["model_path"] == new_model
            assert reloaded["setup_completed"] is True
        finally:
            cfg_mod.CONFIG_DIR = original_dir
            cfg_mod.CONFIG_FILE = original_file


# =============================================================================
# Full Setup Flow (E2E with mocks)
# =============================================================================


class TestUltraModelDownloads:
    """Setup fetches Ultra speech models like the app's model manager does: only
    from the Models CDN with the licence bearer, never from a public mirror."""

    def _download(self, model, gate, temp_dir, mock_get):
        done_result, done_event = {}, threading.Event()
        models = temp_dir / "whisper.cpp" / "models"
        models.mkdir(parents=True, exist_ok=True)
        entry = dict(WHISPER_MODELS.get(model, {}))
        entry.pop("sha256", None)
        entry.pop("bytes", None)
        with patch("wayfinder.license.get_feature_gate", return_value=gate), \
                patch("wayfinder.core.setup.get_user_whisper_models_dir", return_value=models), \
                patch.dict(WHISPER_MODELS, {model: entry}):
            download_whisper_model(
                model, lambda m: None,
                lambda s, d: (done_result.update({"success": s, "detail": d}), done_event.set()),
            )
            _wait_done(done_event)
        return done_result

    @staticmethod
    def _ok_response():
        response = MagicMock(status_code=200, headers={"content-length": "12000000"})
        response.iter_content.return_value = [b"\x00" * 12_000_000]
        return response

    @patch("requests.get")
    def test_ultra_model_is_refused_without_a_licence(self, mock_get, temp_dir: Path):
        free = MagicMock(has_feature=lambda f: False, get_bearer_token=lambda: None)
        result = self._download("large-v3-turbo-q5_0", free, temp_dir, mock_get)
        assert result["success"] is False
        assert "requires Wayfinder Ultra" in result["detail"]
        mock_get.assert_not_called()

    @patch("requests.get")
    def test_ultra_model_comes_from_the_cdn_with_the_bearer(self, mock_get, temp_dir: Path,
                                                             monkeypatch):
        monkeypatch.delenv("WAYFINDER_MODELS_CDN_BASE", raising=False)
        mock_get.return_value = self._ok_response()
        ultra = MagicMock(has_feature=lambda f: True, get_bearer_token=lambda: "tok")
        result = self._download("large-v3-turbo-q5_0", ultra, temp_dir, mock_get)
        assert result["success"] is True, result
        url = mock_get.call_args.args[0]
        assert url.endswith("/v1/objects/whisper/ggml-large-v3-turbo-q5_0.bin")
        assert "huggingface" not in url
        assert mock_get.call_args.kwargs["headers"]["Authorization"] == "Bearer tok"

    @patch("requests.get")
    def test_bearer_never_follows_a_redirect_off_the_cdn(self, mock_get, temp_dir: Path,
                                                          monkeypatch):
        monkeypatch.delenv("WAYFINDER_MODELS_CDN_BASE", raising=False)
        hop = MagicMock(status_code=302,
                        url="https://wayfinder-models-cdn.peter-7b5.workers.dev/v1/objects/x",
                        headers={"Location": "https://storage.example.com/ggml.bin"})
        mock_get.side_effect = [hop, self._ok_response()]
        ultra = MagicMock(has_feature=lambda f: True, get_bearer_token=lambda: "tok")
        result = self._download("large-v3-turbo-q5_0", ultra, temp_dir, mock_get)
        assert result["success"] is True, result
        first, second = mock_get.call_args_list
        assert first.kwargs["headers"]["Authorization"] == "Bearer tok"
        assert second.args[0] == "https://storage.example.com/ggml.bin"
        assert "Authorization" not in (second.kwargs["headers"] or {})

    @patch("requests.get")
    def test_free_model_stays_on_the_pinned_public_url(self, mock_get, temp_dir: Path):
        mock_get.return_value = self._ok_response()
        free = MagicMock(has_feature=lambda f: False, get_bearer_token=lambda: None)
        result = self._download("base.en", free, temp_dir, mock_get)
        assert result["success"] is True, result
        url = mock_get.call_args.args[0]
        assert url.startswith("https://huggingface.co/ggerganov/whisper.cpp/resolve/")
        assert "Authorization" not in (mock_get.call_args.kwargs.get("headers") or {})

    def test_only_base_is_free(self):
        from wayfinder.core.setup import whisper_download_info

        for model in WHISPER_MODELS:
            gated = bool(whisper_download_info(model).get("requires_feature"))
            assert gated is (model != "base.en"), model


class TestFullSetupFlow:
    """
    End-to-end test of the complete setup sequence:
    detect -> install packages -> build whisper -> download model -> config saved.
    """

    @patch("wayfinder.core.setup.sys")
    @patch("requests.get")
    @patch("wayfinder.core.setup._run_cmd")
    @patch("subprocess.run")
    @patch("subprocess.Popen")
    @patch("wayfinder.core.setup.shutil.which", return_value=None)
    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="nvidia")
    @patch("wayfinder.core.setup._detect_package_manager", return_value="apt")
    def test_complete_nvidia_setup_flow(
        self, mock_pkg_mgr, mock_vendor, mock_which, mock_popen, mock_sub_run,
        mock_run_cmd, mock_requests, mock_sys, temp_dir: Path, sample_config: dict,
    ):
        mock_sys.platform = "linux"
        mock_sys.executable = sys.executable
        """Simulate full setup on a fresh NVIDIA Ubuntu system."""

        # Step 1: Check — everything missing. On a fresh system whisper.cpp isn't built yet, so
        # Build Tools is surfaced (it's hidden once whisper.cpp exists — nothing left to compile).
        with patch(
            "wayfinder.core.setup.check_whisper_cpp",
            return_value=DependencyStatus(installed=False, error="not built"),
        ):
            deps = get_dependencies(sample_config)
        ydotool_dep = next(d for d in deps if d.id == "ydotool")
        assert ydotool_dep.check().installed is False

        build_dep = next(d for d in deps if d.id == "build_tools")
        assert build_dep.check().installed is False

        # Step 2: Install system packages
        mock_popen.return_value = _mock_popen_success(["Done\n"])
        mock_sub_run.return_value = MagicMock(returncode=0)

        pkg_event = threading.Event()
        pkg_result = {}
        install_system_packages(
            lambda m: None,
            lambda s, d: (pkg_result.update({"success": s}), pkg_event.set()),
            packages=["ydotool", "build-essential", "cmake", "git", "nvidia-cuda-toolkit"],
        )
        _wait_done(pkg_event)
        assert pkg_result["success"] is True

        # Step 3: Build whisper.cpp with CUDA
        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir):
            binary_path = temp_dir / "whisper.cpp" / "build" / "bin" / "whisper-cli"
            binary_path.parent.mkdir(parents=True, exist_ok=True)
            binary_path.touch()

            build_event = threading.Event()
            build_result = {}
            build_whisper_cpp(
                lambda m: None,
                lambda s, d: (build_result.update({"success": s, "detail": d}), build_event.set()),
                use_cuda=True,
            )
            _wait_done(build_event)
        assert build_result["success"] is True

        # Step 4: Download model (16MB — clears the 10MB error-page floor)
        (temp_dir / "whisper.cpp" / "models").mkdir(parents=True, exist_ok=True)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-length": "16000000"}
        mock_response.iter_content.return_value = [b"\x00" * 10_000_000, b"\x00" * 6_000_000]
        mock_response.raise_for_status = MagicMock()
        mock_requests.return_value = mock_response

        from wayfinder.core.setup import WHISPER_MODELS

        unpinned = {
            k: v
            for k, v in WHISPER_MODELS["large-v3-turbo"].items()
            if k not in ("sha256", "bytes")
        }
        ultra = MagicMock(has_feature=lambda f: True, get_bearer_token=lambda: "tok")
        with patch("wayfinder.core.setup.Path.home", return_value=temp_dir), \
             patch("wayfinder.license.get_feature_gate", return_value=ultra), \
             patch.dict(WHISPER_MODELS, {"large-v3-turbo": unpinned}):
            dl_event = threading.Event()
            dl_result = {}
            download_whisper_model(
                "large-v3-turbo",
                lambda m: None,
                lambda s, d: (dl_result.update({"success": s, "path": d}), dl_event.set()),
            )
            _wait_done(dl_event)
        assert dl_result["success"] is True
        assert "large-v3-turbo" in dl_result["path"]

        # Step 5: Config reflects new paths
        config = sample_config.copy()
        config["whisper_binary"] = build_result.get("detail", "")
        config["model_path"] = dl_result.get("path", "")
        config["setup_completed"] = True
        assert config["setup_completed"] is True

    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="amd")
    def test_amd_setup_skips_cuda(self, mock_vendor, sample_config: dict):
        deps = get_dependencies(sample_config)
        dep_ids = [d.id for d in deps]
        assert "cuda" not in dep_ids

    @patch("wayfinder.core.setup._detect_gpu_vendor", return_value="unknown")
    def test_cpu_only_setup_minimal_deps(self, mock_vendor, sample_config: dict):
        deps = get_dependencies(sample_config)
        dep_ids = [d.id for d in deps]
        assert "audio" in dep_ids
        assert "ydotool" in dep_ids
        assert "whisper_cpp" in dep_ids
        assert "whisper_model" in dep_ids
        assert "cuda" not in dep_ids


class TestYdotooldSelfProvision:
    """The zero-terminal typing fix: Setup installs a user-level ydotoold service.

    Contract (2026-07): a bundled/bare ydotool client is never "sufficient";
    provisioning requires host ydotoold + user-writable /dev/uinput + systemd.
    Stale socket files (daemon dead, file left behind) must not count as ready.
    """

    def test_can_self_provision_all_conditions_met(self, monkeypatch):
        from wayfinder.core import setup as s
        monkeypatch.setattr(s, "_find_host_ydotoold", lambda: "/usr/bin/ydotoold")
        monkeypatch.setattr(s.os, "access", lambda p, m: True)
        monkeypatch.setattr(s.shutil, "which", lambda n: "/usr/bin/systemctl")
        monkeypatch.setattr(s.sys, "platform", "linux")
        assert s.can_self_provision_ydotoold() is True

    def test_cannot_without_host_daemon_binary(self, monkeypatch):
        from wayfinder.core import setup as s
        monkeypatch.setattr(s, "_find_host_ydotoold", lambda: None)
        monkeypatch.setattr(s.os, "access", lambda p, m: True)
        monkeypatch.setattr(s.shutil, "which", lambda n: "/usr/bin/systemctl")
        assert s.can_self_provision_ydotoold() is False

    def test_cannot_without_uinput_access(self, monkeypatch):
        from wayfinder.core import setup as s
        monkeypatch.setattr(s, "_find_host_ydotoold", lambda: "/usr/bin/ydotoold")
        monkeypatch.setattr(s.os, "access", lambda p, m: False)
        monkeypatch.setattr(s.shutil, "which", lambda n: "/usr/bin/systemctl")
        assert s.can_self_provision_ydotoold() is False

    @pytest.mark.linux_only
    def test_find_host_ydotoold_skips_appdir(self, monkeypatch, temp_dir):
        from wayfinder.core import setup as s
        appdir = temp_dir / "AppDir"
        bundled = appdir / "usr" / "bin" / "ydotoold"
        bundled.parent.mkdir(parents=True)
        bundled.write_text("#!/bin/sh\n")
        bundled.chmod(0o755)
        hostdir = temp_dir / "hostbin"
        hostdir.mkdir()
        host = hostdir / "ydotoold"
        host.write_text("#!/bin/sh\n")
        host.chmod(0o755)
        monkeypatch.setenv("APPDIR", str(appdir))
        monkeypatch.setenv("PATH", f"{appdir / 'usr' / 'bin'}:{hostdir}")
        assert s._find_host_ydotoold() == str(host)


@pytest.mark.linux_only
class TestStaleYdotoolSocket:
    """A socket file with no listener must not report ready (probe by connect)."""

    def test_stale_socket_not_ready(self, monkeypatch, temp_dir):
        from wayfinder.core import injector as inj

        stale = temp_dir / ".ydotool_socket"
        stale.touch()  # plain file: connect() will fail — exactly a stale socket
        monkeypatch.setattr(inj, "_get_ydotool_binary", lambda: "/usr/bin/ydotool")
        monkeypatch.setattr(
            inj, "_get_ydotool_env", lambda: {"YDOTOOL_SOCKET": str(stale)},
        )
        ready, msg = inj.check_ydotool_ready()
        assert ready is False
        assert "nothing is listening" in msg

    def test_live_socket_ready(self, monkeypatch, temp_dir):
        import socket as socketlib
        from wayfinder.core import injector as inj

        live = temp_dir / "live.sock"
        server = socketlib.socket(socketlib.AF_UNIX, socketlib.SOCK_STREAM)
        try:
            server.bind(str(live))
            server.listen(1)
            monkeypatch.setattr(inj, "_get_ydotool_binary", lambda: "/usr/bin/ydotool")
            monkeypatch.setattr(
                inj, "_get_ydotool_env", lambda: {"YDOTOOL_SOCKET": str(live)},
            )
            ready, msg = inj.check_ydotool_ready()
        finally:
            server.close()
        assert ready is True

    def test_provision_verify_forces_own_socket(self, monkeypatch, temp_dir):
        """The installer must verify against ITS socket, not env-priority ones."""
        from wayfinder.core import setup as s

        seen_env = {}
        real_run = s.subprocess.run

        def fake_run(cmd, **kw):
            if cmd and str(cmd[0]).endswith("ydotool"):
                seen_env.update(kw.get("env") or {})
                m = MagicMock(returncode=0, stdout="", stderr="")
                return m
            return MagicMock(returncode=0, stdout="", stderr="")

        own_sock = Path(f"/run/user/{os.getuid()}/.ydotool_socket")
        monkeypatch.setattr(s.subprocess, "run", fake_run)
        monkeypatch.setattr(s, "_find_host_ydotoold", lambda: "/usr/bin/ydotoold")
        monkeypatch.setattr(s.os, "access", lambda p, m: True)
        monkeypatch.setattr(
            s.os.path, "expanduser",
            lambda p: p.replace("~", str(temp_dir)),
        )
        monkeypatch.setattr(
            "wayfinder.core.injector._get_ydotool_binary", lambda: "/usr/bin/ydotool"
        )
        monkeypatch.setattr(
            "wayfinder.core.injector._get_ydotool_env",
            lambda: {"YDOTOOL_SOCKET": "/run/ydotool/ydotool.sock"},  # decoy priority socket
        )
        monkeypatch.setattr(
            "wayfinder.core.injector._probe_unix_socket",
            lambda p, timeout=1.0: True,
        )
        # No pre-existing user ydotoold.service → the app-owned-unit path runs,
        # which is the branch that must FORCE our socket during verification.
        monkeypatch.setattr(Path, "exists", lambda self: False)
        monkeypatch.setattr(Path, "unlink", lambda self, missing_ok=False: None)

        result = {}
        s.install_ydotoold_user_service(lambda m: None, lambda ok, msg: result.update(ok=ok, msg=msg))
        import time
        for _ in range(40):
            if result:
                break
            time.sleep(0.1)
        assert result.get("ok") is True, result
        assert seen_env.get("YDOTOOL_SOCKET") == str(own_sock)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows prebuilt-binary download path")
@patch("requests.get")
def test_windows_whisper_provision_downloads_prebuilt(mock_get, tmp_path, monkeypatch):
    """On Windows, build_whisper_cpp downloads the prebuilt binaries (no toolchain):
    it extracts whisper-cli.exe, whisper-server.exe, parakeet-cli.exe + DLLs (and
    skips the other bundled tools) to ~/whisper.cpp/build/bin/ and reports success."""
    import io as _io
    import threading as _threading
    import zipfile as _zipfile

    buf = _io.BytesIO()
    with _zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Release/whisper-cli.exe", b"MZ fake")
        zf.writestr("Release/whisper-server.exe", b"MZ fake server")  # instant mode
        zf.writestr("Release/parakeet-cli.exe", b"MZ fake parakeet")
        zf.writestr("Release/ggml.dll", b"dll")
        zf.writestr("Release/bench.exe", b"skip me")  # non-whisper exe must be skipped
    mock_get.return_value = MagicMock(content=buf.getvalue(), raise_for_status=lambda: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    result, done_evt = {}, _threading.Event()
    build_whisper_cpp(
        lambda m: None,
        lambda ok, detail: (result.update(ok=ok, detail=detail), done_evt.set()),
    )
    assert done_evt.wait(10)
    assert result.get("ok") is True, result
    binp = tmp_path / "whisper.cpp" / "build" / "bin"
    assert (binp / "whisper-cli.exe").exists()
    assert (binp / "whisper-server.exe").exists()  # resident-server (instant) mode binary
    assert (binp / "parakeet-cli.exe").exists()    # runs the Parakeet model
    assert (binp / "ggml.dll").exists()            # DLLs are kept (both binaries need them)
    assert not (binp / "bench.exe").exists()       # other tools are not


def test_setup_pane_maps_each_menu_label_to_its_own_model():
    """"Large v3 Turbo" is a prefix of "Large v3 Turbo Q5": matching by prefix
    could download the 1.6 GB model when Q5 was chosen, or the reverse."""
    from types import SimpleNamespace

    from wayfinder.ui.setup_pane import SetupPane

    for key, info in WHISPER_MODELS.items():
        pane = SimpleNamespace(
            _model_var=SimpleNamespace(get=lambda i=info: f"{i['label']} ({i['size']})"),
            _model_choices=dict(WHISPER_MODELS),
        )
        assert SetupPane._get_selected_model(pane) == key
