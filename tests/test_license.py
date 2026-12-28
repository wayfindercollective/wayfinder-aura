"""
Tests for the license management module.
"""

from pathlib import Path
from unittest.mock import patch

import json

import pytest

SAMPLE_LICENSE_KEY = "WF-TEST-ONLINE-ACTIVATION"


class TestMachineId:
    """Test machine ID generation."""

    def test_get_machine_id_returns_string(self):
        """Test that get_machine_id returns a string."""
        from wayfinder.license import get_machine_id

        machine_id = get_machine_id()

        assert isinstance(machine_id, str)
        assert len(machine_id) > 0

    def test_get_machine_id_is_consistent(self):
        """Test that machine ID is consistent across calls."""
        from wayfinder.license import get_machine_id

        id1 = get_machine_id()
        id2 = get_machine_id()

        assert id1 == id2

    def test_get_machine_id_format(self):
        """Test that machine ID has expected format."""
        from wayfinder.license import get_machine_id

        machine_id = get_machine_id()

        # Should be 16 uppercase hex characters
        assert len(machine_id) == 16
        assert machine_id.isupper()
        assert all(c in "0123456789ABCDEF" for c in machine_id)


class TestLicenseStorage:
    """Test license storage functionality."""

    def test_get_license_path(self, temp_config_dir: Path):
        """Test license path generation."""
        from wayfinder.license import get_license_path

        path = get_license_path()

        assert path.name == "license.json"
        assert "wayfinder-aura" in str(path)

    def test_store_and_load_license(self, temp_config_dir: Path, mock_online_license):
        """Test storing and loading a license."""
        from wayfinder.license import store_license, load_stored_license

        key = SAMPLE_LICENSE_KEY
        store_result = store_license(key)

        assert store_result.is_valid

        loaded = load_stored_license()

        assert loaded.is_valid
        assert loaded.license_key == key

    @pytest.mark.linux_only
    def test_existing_license_permissions_are_repaired(self, temp_config_dir: Path, mock_online_license):
        """Existing token files are tightened to owner-only permissions on load."""
        import json
        import os
        from wayfinder.license import get_license_path, load_stored_license

        path = get_license_path()
        path.write_text(json.dumps({
            "license_key": SAMPLE_LICENSE_KEY,
            "machine_id": "MACHINE123",
            "token": "TEST.TOKEN",
            "activated_date": "2026-07-06T00:00:00",
        }))
        os.chmod(path, 0o644)

        loaded = load_stored_license()

        assert loaded.is_valid
        assert (path.stat().st_mode & 0o777) == 0o600

    def test_remove_license(self, temp_config_dir: Path, mock_online_license):
        """Test removing a stored license."""
        from wayfinder.license import (
            store_license,
            remove_license,
            load_stored_license,
        )

        key = SAMPLE_LICENSE_KEY
        store_license(key)
        remove_license()

        loaded = load_stored_license()

        assert not loaded.is_valid
        assert "No license" in loaded.error_message


class TestVerifyToken:
    """Real Ed25519 crypto coverage for _verify_token (the paid offline gate).

    These tests deliberately do NOT use the mock_online_license fixture (which
    stubs _verify_token out); they generate a throwaway Ed25519 keypair, point
    the module's public key at it via monkeypatch, and sign real tokens so the
    actual verify/expiry/machine-binding branches run.
    """

    @staticmethod
    def _make_token(private_key, payload: dict) -> str:
        """Build a token exactly as the licensing service does: base64url(JSON
        payload) '.' base64url(Ed25519 sig over the payload_b64 ASCII bytes)."""
        import base64
        import json

        payload_b64 = (
            base64.urlsafe_b64encode(json.dumps(payload).encode())
            .rstrip(b"=")
            .decode()
        )
        sig = private_key.sign(payload_b64.encode())
        sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode()
        return f"{payload_b64}.{sig_b64}"

    @pytest.fixture
    def signing_key(self, monkeypatch: pytest.MonkeyPatch):
        """Generate a test keypair and trust its public key in the module."""
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization

        private_key = Ed25519PrivateKey.generate()
        pub_hex = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        ).hex()
        monkeypatch.setattr("wayfinder.license.LICENSE_PUBLIC_KEY_HEX", pub_hex)
        return private_key

    def test_valid_token_returns_payload(self, signing_key):
        """A correctly-signed, unexpired, machine-matched token verifies."""
        import time
        from wayfinder.license import _verify_token

        now = int(time.time())
        payload = {"plan": "pro", "machineId": "MACHINE123", "iat": now, "exp": now + 3600, "v": 1}
        token = self._make_token(signing_key, payload)

        result = _verify_token(token, machine_id="MACHINE123")

        assert result is not None
        assert result["plan"] == "pro"
        assert result["machineId"] == "MACHINE123"

    def test_valid_token_without_machine_id(self, signing_key):
        """When no machine_id is supplied, binding is not enforced."""
        import time
        from wayfinder.license import _verify_token

        now = int(time.time())
        payload = {"plan": "pro", "machineId": "MACHINE123", "iat": now, "exp": now + 3600}
        token = self._make_token(signing_key, payload)

        result = _verify_token(token)

        assert result is not None
        assert result["machineId"] == "MACHINE123"

    def test_tampered_signature_rejected(self, signing_key):
        """A token whose signature is corrupted fails verification."""
        import time
        from wayfinder.license import _verify_token

        now = int(time.time())
        payload = {"plan": "pro", "machineId": "MACHINE123", "iat": now, "exp": now + 3600}
        token = self._make_token(signing_key, payload)

        payload_b64, sig_b64 = token.split(".", 1)
        # Flip a character in the signature segment.
        tampered_sig = ("A" if sig_b64[0] != "A" else "B") + sig_b64[1:]
        tampered = f"{payload_b64}.{tampered_sig}"

        assert _verify_token(tampered, machine_id="MACHINE123") is None

    def test_tampered_payload_rejected(self, signing_key):
        """Editing the payload after signing invalidates the signature."""
        import base64
        import json
        import time
        from wayfinder.license import _verify_token

        now = int(time.time())
        payload = {"plan": "free", "machineId": "MACHINE123", "iat": now, "exp": now + 3600}
        token = self._make_token(signing_key, payload)
        _, sig_b64 = token.split(".", 1)

        # Attacker swaps in an upgraded payload but keeps the original signature.
        forged_payload = {"plan": "pro", "machineId": "MACHINE123", "iat": now, "exp": now + 3600}
        forged_b64 = (
            base64.urlsafe_b64encode(json.dumps(forged_payload).encode())
            .rstrip(b"=")
            .decode()
        )
        forged = f"{forged_b64}.{sig_b64}"

        assert _verify_token(forged, machine_id="MACHINE123") is None

    def test_expired_token_rejected(self, signing_key):
        """A validly-signed token past its exp is rejected (grace elapsed)."""
        import time
        from wayfinder.license import _verify_token

        now = int(time.time())
        payload = {"plan": "pro", "machineId": "MACHINE123", "iat": now - 7200, "exp": now - 3600}
        token = self._make_token(signing_key, payload)

        assert _verify_token(token, machine_id="MACHINE123") is None

    def test_wrong_machine_id_rejected(self, signing_key):
        """A token bound to a different machine is rejected."""
        import time
        from wayfinder.license import _verify_token

        now = int(time.time())
        payload = {"plan": "pro", "machineId": "MACHINE123", "iat": now, "exp": now + 3600}
        token = self._make_token(signing_key, payload)

        assert _verify_token(token, machine_id="OTHERMACHINE") is None

    def test_malformed_token_rejected(self, signing_key):
        """Empty / dot-less tokens are rejected without raising."""
        from wayfinder.license import _verify_token

        assert _verify_token("") is None
        assert _verify_token("no-dot-here") is None

    def test_wrong_public_key_rejected(self, signing_key):
        """A token signed by a different key does not verify against the trusted key."""
        import time
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from wayfinder.license import _verify_token

        now = int(time.time())
        payload = {"plan": "pro", "machineId": "MACHINE123", "iat": now, "exp": now + 3600}
        # Sign with an untrusted key (signing_key fixture trusts a different pubkey).
        attacker_key = Ed25519PrivateKey.generate()
        token = self._make_token(attacker_key, payload)

        assert _verify_token(token, machine_id="MACHINE123") is None


class TestFeatureGate:
    """Test feature gating functionality."""

    def test_feature_gate_initialization(self, temp_config_dir: Path):
        """Test FeatureGate can be initialized."""
        from wayfinder.license import FeatureGate

        gate = FeatureGate()

        assert gate is not None
        assert hasattr(gate, "is_premium")

    def test_free_features_available(self, temp_config_dir: Path):
        """Test that free features are available without license."""
        from wayfinder.license import FeatureGate, FREE_FEATURES

        gate = FeatureGate()

        for feature_id in FREE_FEATURES:
            assert gate.has_feature(feature_id), f"Free feature {feature_id} should be available"

    def test_premium_features_locked(self, temp_config_dir: Path):
        """Test that premium features are locked without license."""
        from wayfinder.license import FeatureGate, PREMIUM_FEATURES

        gate = FeatureGate()

        for feature_id in PREMIUM_FEATURES:
            if not gate.is_premium:
                assert not gate.has_feature(feature_id), f"Premium feature {feature_id} should be locked"

    def test_activate_license(self, temp_config_dir: Path, mock_online_license):
        """Test activating a license."""
        from wayfinder.license import FeatureGate, PREMIUM_FEATURES

        gate = FeatureGate()
        key = SAMPLE_LICENSE_KEY

        result = gate.activate(key)

        assert result.is_valid
        assert gate.is_premium

        # Premium features should now be available
        for feature_id in PREMIUM_FEATURES:
            assert gate.has_feature(feature_id)

    def test_deactivate_license(self, temp_config_dir: Path, mock_online_license):
        """Test deactivating a license."""
        from wayfinder.license import FeatureGate

        gate = FeatureGate()
        key = SAMPLE_LICENSE_KEY
        gate.activate(key)
        gate.deactivate()

        assert not gate.is_premium

    def test_get_upgrade_message(self, temp_config_dir: Path):
        """Test upgrade message generation."""
        from wayfinder.license import FeatureGate

        gate = FeatureGate()
        message = gate.get_upgrade_message("faster_whisper")

        assert "Ultra" in message  # paid tier branding (renamed from Premium)
        assert "Faster" in message or "Whisper" in message

    def test_new_premium_features_exist(self, temp_config_dir: Path):
        """Test that new premium features are defined."""
        from wayfinder.license import PREMIUM_FEATURES

        expected = ["faster_whisper", "large_models", "cloud_backends",
                    "chunked_recording", "tone_system",
                    "custom_vocabulary", "gpu_acceleration", "large_cleanup_models"]
        for feat in expected:
            assert feat in PREMIUM_FEATURES, f"Missing premium feature: {feat}"
        # Paper tigers removed — free by honesty, not marketed as Ultra-only.
        for removed in ("high_beam_search", "typing_speeds", "advanced_preprocessing",
                        "voice_profiles"):   # the Personal style, removed
            assert removed not in PREMIUM_FEATURES

    def test_gpu_is_premium(self, temp_config_dir: Path):
        """Full GPU (all models) remains a PREMIUM feature id."""
        from wayfinder.license import FREE_FEATURES, PREMIUM_FEATURES

        assert "gpu_acceleration" in PREMIUM_FEATURES
        assert "gpu_acceleration" not in FREE_FEATURES

    def test_free_transcription_model_is_exactly_base(self, temp_config_dir: Path):
        """Free may run Base/Base.en only; substring tricks and Tiny/Small fail."""
        from wayfinder.license import is_free_transcription_model

        assert is_free_transcription_model("~/models/ggml-base.en.bin")
        assert is_free_transcription_model("ggml-base.bin")
        assert is_free_transcription_model("base.en")
        assert is_free_transcription_model("base")
        assert not is_free_transcription_model("ggml-tiny.en.bin")
        assert not is_free_transcription_model("ggml-small.en.bin")
        assert not is_free_transcription_model("ggml-medium.en.bin")
        assert not is_free_transcription_model("ggml-large-v3-turbo.bin")
        assert not is_free_transcription_model("/home/user/base-station/ggml-small.en.bin")
        assert not is_free_transcription_model("my-base-large-hack.bin")

    def test_gpu_allowed_free_is_always_false(self, temp_config_dir: Path):
        """Free user cannot enable GPU, including with the Base model."""
        from wayfinder.license import FeatureGate, gpu_allowed_for_model

        free = FeatureGate()
        assert not free.is_premium
        assert gpu_allowed_for_model("ggml-base.en.bin", free) is False
        assert gpu_allowed_for_model("ggml-tiny.en.bin", free) is False
        assert gpu_allowed_for_model("ggml-small.en.bin", free) is False

    def test_transcription_models_base_free_others_ultra(self, temp_config_dir: Path):
        from wayfinder.license import FeatureGate, transcription_model_allowed

        free = FeatureGate()
        assert transcription_model_allowed("ggml-base.en.bin", free) is True
        assert transcription_model_allowed("ggml-tiny.en.bin", free) is False
        assert transcription_model_allowed("ggml-small.en.bin", free) is False

    def test_gpu_allowed_ultra_all_models(
        self, temp_config_dir: Path, mock_online_license
    ):
        from wayfinder.license import FeatureGate, gpu_allowed_for_model

        gate = FeatureGate()
        gate.activate(SAMPLE_LICENSE_KEY)
        assert gate.is_premium
        assert gpu_allowed_for_model("ggml-small.en.bin", gate) is True
        assert gpu_allowed_for_model("ggml-large-v3-turbo.bin", gate) is True

    def test_token_feature_list_gates_unknown_premium_ids(
        self, temp_config_dir: Path, mock_online_license
    ):
        """Signed features list is authoritative: not every string is Ultra."""
        from wayfinder.license import FeatureGate

        gate = FeatureGate()
        gate.activate(SAMPLE_LICENSE_KEY)
        assert gate.has_feature("large_models")
        assert gate.has_feature("large_cleanup_models")
        assert gate.get_bearer_token() == "TEST.TOKEN"

    def test_activate_online_rejects_unsigned_valid_response(self, temp_config_dir: Path):
        """Forged {valid:true} JSON without a verifiable token must not unlock Ultra."""
        from unittest.mock import MagicMock, patch
        from wayfinder.license import activate_online

        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {
            "valid": True,
            "plan": "pro",
            "features": ["large_models", "gpu_acceleration"],
            "token": "NOT.SIGNED",
        }
        with patch("requests.post", return_value=fake):
            info, token, reachable = activate_online("WF-FAKE", "MACHINE123", mode="activate")
        assert reachable is True
        assert token is None
        assert info.is_valid is False
        assert info.is_premium is False

    def test_activate_online_rejects_v1_payload_even_with_features(
        self, temp_config_dir: Path
    ):
        """Desktop must match Worker: v>=2 required (features alone is not enough)."""
        from unittest.mock import MagicMock, patch
        from wayfinder.license import activate_online

        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"valid": True, "token": "signed.example"}
        with patch("requests.post", return_value=fake), patch(
            "wayfinder.license._verify_token",
            return_value={"v": 1, "plan": "pro", "features": ["large_models"]},
        ):
            info, token, reachable = activate_online("WF-TEST", "MACHINE", mode="activate")
        assert reachable is True
        assert info.is_premium is False
        assert token is None

    @pytest.mark.parametrize(
        ("reason", "expected_message"),
        # Every message now names support; most also ask for the order number
        # (missing_fields does not — it signals an app bug, not a key
        # problem). A bare "License key not found" could not tell a typo from a
        # key issued against a different deployment, a dead end for someone who
        # has already paid.
        [
            ("not_found", "isn't recognized by the license server"),
            (
                "activation_limit",
                "Contact support@wayfindercoaching.net with your order number",
            ),
            ("revoked", "revoked"),
            ("refunded", "no longer active"),
            # Unknown codes are NOT echoed: unrecognised server input cannot be
            # proven non-secret, so it never reaches the UI.
            ("unexpected_reason", "the license server sent an unexpected response"),
        ],
    )
    def test_activate_online_returns_actionable_invalid_reason(
        self,
        temp_config_dir: Path,
        reason: str,
        expected_message: str,
    ):
        from unittest.mock import MagicMock, patch
        from wayfinder.license import activate_online

        fake = MagicMock()
        fake.status_code = 400
        fake.json.return_value = {"valid": False, "reason": reason}
        with patch("requests.post", return_value=fake):
            info, token, reachable = activate_online("WF-TEST", "MACHINE", mode="activate")

        assert reachable is True
        assert token is None
        assert info.is_valid is False
        assert expected_message in (info.error_message or "")

    def test_activate_online_reports_offline_without_invalidating_cached_flow(
        self, temp_config_dir: Path
    ):
        from unittest.mock import patch
        from wayfinder.license import activate_online

        with patch("requests.post", side_effect=OSError("network unavailable")):
            info, token, reachable = activate_online("WF-TEST", "MACHINE", mode="activate")

        assert reachable is False
        assert token is None
        assert "Couldn't reach the license server" in info.error_message

    @pytest.mark.parametrize(("status", "body", "message"), [
        (503, {"valid": False}, "temporarily unavailable"),
        (429, {"valid": False}, "temporarily unavailable"),
        (200, ["unexpected"], "unexpected response"),
        (200, {"valid": "false"}, "unexpected response"),
    ])
    def test_activation_service_failures_preserve_offline_grace(self, status, body, message):
        from unittest.mock import Mock, patch
        from wayfinder.license import activate_online

        response = Mock(status_code=status)
        response.json.return_value = body
        with patch("requests.post", return_value=response):
            info, token, reachable = activate_online("WF-TEST", "MACHINE", mode="activate")
        assert not reachable and token is None and not info.is_valid
        assert message in info.error_message

    def test_activation_timeout_gets_its_own_message(self):
        from unittest.mock import patch
        from requests import Timeout
        from wayfinder.license import activate_online

        with patch("requests.post", side_effect=Timeout):
            info, token, reachable = activate_online("WF-TEST", "MACHINE", mode="activate")
        assert not reachable and token is None and not info.is_valid
        assert "took too long" in info.error_message

    def test_premium_user_has_all_features(self, temp_config_dir: Path, mock_online_license):
        """Test that premium user can access all premium features."""
        from wayfinder.license import FeatureGate, PREMIUM_FEATURES

        gate = FeatureGate()
        key = SAMPLE_LICENSE_KEY
        gate.activate(key)

        for feat_id in PREMIUM_FEATURES:
            assert gate.has_feature(feat_id), f"Premium user should have {feat_id}"

    def test_free_user_blocked_from_premium(self, temp_config_dir: Path):
        """Test that free user cannot access premium features."""
        from wayfinder.license import FeatureGate, PREMIUM_FEATURES

        gate = FeatureGate()
        assert not gate.is_premium

        for feat_id in PREMIUM_FEATURES:
            assert not gate.has_feature(feat_id), f"Free user should not have {feat_id}"

    def test_force_refresh_feature_gate(self, temp_config_dir: Path, mock_online_license):
        """Test that force_refresh creates a new FeatureGate instance."""
        import wayfinder.license as lic
        from wayfinder.license import get_feature_gate, store_license

        # Non-premium baseline against the (empty) temp config dir; conftest's
        # reset_feature_gate keeps an earlier test's gate out of the singleton.
        gate1 = get_feature_gate(force_refresh=True)
        assert not gate1.is_premium

        key = SAMPLE_LICENSE_KEY
        store_license(key)

        # Without force_refresh, should return cached instance
        gate2 = get_feature_gate()
        assert gate2 is gate1

        # With force_refresh, should return new instance
        gate3 = get_feature_gate(force_refresh=True)
        assert gate3 is not gate1
        assert gate3.is_premium

    def test_default_gate_starts_free_and_isolated(self):
        """conftest's reset_feature_gate: every test starts with no cached gate, and
        the default gate never reads the real CONFIG_DIR/license.json."""
        import wayfinder.config as cfg
        import wayfinder.license as lic

        assert lic._feature_gate is None
        assert lic.get_license_path().parent != cfg.CONFIG_DIR
        assert not lic.get_feature_gate().is_premium


class TestMachineIdDerivation:
    """Pin each platform's machine-ID inputs: a changed ID costs users an activation."""

    @staticmethod
    def _fake_paths(monkeypatch, contents):
        import wayfinder.license as lic

        class FakePath:
            def __init__(self, path):
                self.path = str(path)

            def exists(self):
                return self.path in contents

            def read_text(self):
                return contents[self.path]

        monkeypatch.setattr(lic, "Path", FakePath)
        return lic

    @staticmethod
    def _expected(*parts):
        import hashlib

        return hashlib.sha256(":".join(parts).encode()).hexdigest()[:16].upper()

    def test_linux_keeps_hostname_with_machine_id_and_dmi(self, monkeypatch):
        lic = self._fake_paths(
            monkeypatch,
            {"/etc/machine-id": "abc123\n", "/sys/class/dmi/id/product_uuid": "dmi-uuid\n"},
        )
        monkeypatch.setattr(lic.platform, "system", lambda: "Linux")
        monkeypatch.setattr(lic.platform, "node", lambda: "steamdeck")
        monkeypatch.setattr(lic.platform, "machine", lambda: "x86_64")

        assert lic.get_machine_id() == self._expected("abc123", "dmi-uuid", "steamdeck", "x86_64")

    def test_mac_hardware_uuid_replaces_hostname(self, monkeypatch):
        import types

        lic = self._fake_paths(monkeypatch, {})
        monkeypatch.setattr(lic.platform, "system", lambda: "Darwin")
        monkeypatch.setattr(lic.platform, "node", lambda: "Peters-Mac-Studio")
        monkeypatch.setattr(lic.platform, "machine", lambda: "arm64")
        monkeypatch.setattr(
            lic.subprocess,
            "run",
            lambda *a, **k: types.SimpleNamespace(
                returncode=0, stdout='  "IOPlatformUUID" = "ABCD-1234"\n'
            ),
        )

        assert lic.get_machine_id() == self._expected("mac:abcd-1234", "arm64")

    def test_mac_without_hardware_uuid_falls_back_to_hostname(self, monkeypatch):
        lic = self._fake_paths(monkeypatch, {})
        monkeypatch.setattr(lic.platform, "system", lambda: "Darwin")
        monkeypatch.setattr(lic.platform, "node", lambda: "Peters-Mac-Studio")
        monkeypatch.setattr(lic.platform, "machine", lambda: "arm64")

        def fail(*a, **k):
            raise OSError("no ioreg")

        monkeypatch.setattr(lic.subprocess, "run", fail)

        assert lic.get_machine_id() == self._expected("Peters-Mac-Studio", "arm64")


class TestDeferredRefresh:
    """A license that could not be checked grants nothing and resets nothing."""

    @staticmethod
    def _store_expired(monkeypatch):
        import json

        import wayfinder.license as lic

        lic.get_license_path().write_text(json.dumps({
            "license_key": SAMPLE_LICENSE_KEY,
            "machine_id": "MACHINE123",
            "token": "EXPIRED.TOKEN",
        }))
        monkeypatch.setattr(lic, "_verify_token", lambda token, machine_id=None: None)
        return lic

    def test_offline_read_marks_refresh_deferred_and_grants_nothing(
        self, temp_config_dir: Path, monkeypatch
    ):
        lic = self._store_expired(monkeypatch)

        def must_not_call(*a, **k):
            raise AssertionError("offline-first read must not go online")

        monkeypatch.setattr(lic, "activate_online", must_not_call)

        info = lic.load_stored_license(refresh_online=False)
        gate = lic.FeatureGate(refresh_online=False)

        assert info.refresh_deferred is True
        assert info.is_valid is False and info.is_premium is False
        assert gate.refresh_pending is True
        assert gate.is_premium is False

    @pytest.mark.parametrize("answer,kept", [
        (OSError("offline"), True),
        ((503, {"code": "InternalServerError"}), True),
        ((200, {"valid": True, "token": "NOT.SIGNED"}), True),   # e.g. a wrong clock
        ((200, {"valid": False, "reason": "revoked"}), False),
    ])
    def test_only_an_answer_from_the_server_costs_settings(
        self, temp_config_dir: Path, monkeypatch, answer, kept
    ):
        """Offline past the license's grace, every Ultra setting was reset for good."""
        import copy
        from types import SimpleNamespace

        import requests

        import wayfinder_main as wm
        from wayfinder.config import DEFAULT_CONFIG

        lic = self._store_expired(monkeypatch)

        def post(*_args, **_kwargs):
            if isinstance(answer, Exception):
                raise answer
            return SimpleNamespace(status_code=answer[0], json=lambda: answer[1])

        monkeypatch.setattr(requests, "post", post)
        gate = lic.FeatureGate()
        assert gate.is_premium is False and gate.has_feature("gpu_acceleration") is False
        assert gate.refresh_pending is kept

        ultra = {"use_gpu": True, "output_tone": "dev", "caricature_mode": True, "chunked_mode": "auto",
                 "model_path": "/m/ggml-large-v3-turbo-q5_0.bin"}
        config = {**copy.deepcopy(DEFAULT_CONFIG), **ultra}
        queued = []
        app = SimpleNamespace(
            feature_gate=gate, config=config, log=lambda *_: None,
            event_queue=SimpleNamespace(put=queued.append),
            **{name: lambda: None for name in (
                "_apply_ultra_defaults", "_rebuild_header", "_refresh_entitlement_ui",
                "_render_license_tile", "_write_status_breadcrumb")})
        monkeypatch.setattr(wm, "save_config", lambda _cfg: None)
        monkeypatch.setattr(wm.threading, "Thread", lambda target, **_k: SimpleNamespace(start=target))
        monkeypatch.setattr(lic, "_feature_gate", None)
        wm.WayfinderApp._refresh_license_background(app)
        queued[0][1]()

        assert ({key: config[key] for key in ultra} == ultra) is kept
        assert config["use_gpu"] is kept

    def test_ultra_model_that_cannot_be_checked_falls_back_to_base_in_another_folder(
        self, temp_config_dir: Path, tmp_path: Path, monkeypatch
    ):
        """Base was looked for only beside the Ultra model, so dictation stopped."""
        import copy

        from wayfinder import config as cfg
        from wayfinder.core.transcriber import get_backend

        lic = self._store_expired(monkeypatch)
        monkeypatch.setattr(lic, "_feature_gate", lic.FeatureGate(refresh_online=False))
        assert lic.get_feature_gate().refresh_pending is True

        turbo = tmp_path / "ext" / "ggml-large-v3-turbo-q5_0.bin"
        base = tmp_path / "models" / "ggml-base.en.bin"
        for model in (turbo, base):
            model.parent.mkdir()
            model.touch()
        monkeypatch.setattr(cfg, "_user_whisper_model_dirs", lambda: [base.parent])
        config = {**copy.deepcopy(cfg.DEFAULT_CONFIG), "model_path": str(turbo),
                  "whisper_server_mode": False}
        before = copy.deepcopy(config)

        assert str(get_backend(config).model_path) == str(base)
        assert config == before

    def test_recording_is_not_refused_when_the_engine_would_use_the_bundled_base(
        self, temp_config_dir: Path, tmp_path: Path, monkeypatch
    ):
        """The recording check looked only in the download folder, so a Flatpak whose
        license could not be checked refused every dictation."""
        from wayfinder import config as cfg
        from wayfinder.core.setup import check_whisper_model

        lic = self._store_expired(monkeypatch)
        monkeypatch.setattr(lic, "_feature_gate", lic.FeatureGate(refresh_online=False))
        assert lic.get_feature_gate().refresh_pending is True

        turbo = tmp_path / "downloads" / "ggml-large-v3-turbo-q5_0.bin"
        base = tmp_path / "bundled" / "ggml-base.en.bin"
        for model in (turbo, base):
            model.parent.mkdir()
            model.touch()
        monkeypatch.setattr(cfg, "_user_whisper_model_dirs", lambda: [base.parent])

        assert check_whisper_model({"model_path": str(turbo)}).installed is True
        # A missing model the license does allow is not swapped by the engine.
        missing = str(tmp_path / "gone" / "ggml-base.en.bin")
        assert check_whisper_model({"model_path": missing}).installed is False

    def test_an_unreadable_license_file_costs_no_settings(self, temp_config_dir: Path):
        import wayfinder.license as lic

        lic.get_license_path().write_text('{"license_key": "WV-')
        gate = lic.FeatureGate()
        assert gate.is_premium is False and gate.refresh_pending is True

    def test_replaced_device_clears_cached_token_and_keeps_the_message(
        self, temp_config_dir: Path, monkeypatch
    ):
        lic = self._store_expired(monkeypatch)
        calls = []

        def post(url, json=None, timeout=None):
            calls.append(json)
            return _Resp(200, {"valid": False, "reason": "device_replaced"})

        monkeypatch.setattr("requests.post", post)
        info = lic.load_stored_license()
        assert calls == [{"key": SAMPLE_LICENSE_KEY, "machineId": "MACHINE123", "mode": "refresh"}]
        assert info.error_code == "device_replaced"
        assert not json.loads(lic.get_license_path().read_text()).get("token")
        cached = lic.load_stored_license(refresh_online=False)
        assert not cached.is_premium and cached.error_code == "device_replaced"

    def test_manual_activation_requests_replacement_and_surfaces_the_result(
        self, temp_config_dir: Path, monkeypatch
    ):
        import wayfinder.license as lic

        calls = []

        def post(url, json=None, timeout=None):
            calls.append(json)
            return _Resp(200, {"valid": True, "token": "TEST.TOKEN", "replacedDevice": True})

        monkeypatch.setattr("requests.post", post)
        monkeypatch.setattr(lic, "get_machine_id", lambda: "MACHINE123")
        monkeypatch.setattr(lic, "_verify_token", lambda token, machine: {
            "v": 2, "features": ["gpu_acceleration"], "plan": "pro",
        })
        result = lic.store_license(SAMPLE_LICENSE_KEY)
        assert result.is_premium and result.replaced_device
        assert calls == [{"key": SAMPLE_LICENSE_KEY, "machineId": "MACHINE123", "mode": "activate"}]



# ---------------------------------------------------------------- releasing a slot
class _Resp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _post(status, body, calls=None):
    def post(url, json=None, timeout=None):
        if calls is not None:
            calls.append((url, json))
        return _Resp(status, body)
    return post


class TestReleaseLicense:
    """Remove license frees this computer's activation slot (deactivate_online)."""

    def test_deactivate_url_sits_beside_activation(self):
        from wayfinder.license import LICENSE_API_URL, LICENSE_DEACTIVATE_URL, _sibling_endpoint

        assert LICENSE_DEACTIVATE_URL == _sibling_endpoint(LICENSE_API_URL, "deactivate")
        assert _sibling_endpoint("https://x.convex.site/activate", "deactivate") == (
            "https://x.convex.site/deactivate")

    @pytest.mark.parametrize("status, body, expected", [
        (200, {"released": True}, "released"),
        (200, {"released": False, "reason": "not_active"}, "released"),  # already free
        (200, {"released": False, "reason": "not_found"}, "rejected"),
        (404, ValueError("No matching routes found"), "unsupported"),  # server not updated yet
        (502, ValueError("bad gateway"), "offline"),
    ])
    def test_server_answers(self, monkeypatch, status, body, expected):
        import requests

        from wayfinder import license as L

        calls = []
        monkeypatch.setattr(requests, "post", _post(status, body, calls))
        assert L.deactivate_online("KEY-1", "machine-1", "tok") == expected
        assert calls == [(L.LICENSE_DEACTIVATE_URL,
                          {"key": "KEY-1", "machineId": "machine-1", "token": "tok"})]

    def test_unreachable_server_is_offline(self, monkeypatch):
        import requests

        from wayfinder import license as L

        def boom(*a, **k):
            raise requests.ConnectionError("down")
        monkeypatch.setattr(requests, "post", boom)
        assert L.deactivate_online("KEY-1", "machine-1") == "offline"

    @pytest.mark.parametrize("status, released, says", [
        ("released", True, "free again"),
        ("unsupported", False, "still counted"),
        ("offline", False, "couldn't be reached"),
    ])
    def test_release_always_removes_the_local_license(self, temp_config_dir: Path, monkeypatch,
                                                       status, released, says):
        from wayfinder import license as L

        path = L.get_license_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"license_key": "KEY-1", "machine_id": "machine-1",
                                    "token": "tok"}))
        seen = []
        monkeypatch.setattr(L, "deactivate_online",
                            lambda key, mid, token=None: seen.append((key, mid, token)) or status)

        result = L.release_license()

        assert seen == [("KEY-1", "machine-1", "tok")]
        assert not path.exists()
        assert result.released is released
        assert says in result.message

    def test_release_without_a_license_makes_no_request(self, temp_config_dir: Path, monkeypatch):
        from wayfinder import license as L

        monkeypatch.setattr(L, "deactivate_online", lambda *a, **k: pytest.fail("no request"))
        assert L.release_license().released is True
