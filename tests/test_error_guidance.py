"""The banner names the real problem: a local failure is never blamed on the
internet, a cloud service or a missing model."""

from types import SimpleNamespace

import pytest

import wayfinder_main as wm

LOCAL = {"processing_mode": "local", "transcription_backend": "whisper_cpp"}


def _guidance(message, **config):
    return wm.WayfinderApp._error_guidance(SimpleNamespace(config={**LOCAL, **config}), message)


@pytest.mark.parametrize("message, says", [
    ("Transcription: whisper.cpp binary not found: /x/whisper-cli", "speech engine is missing"),
    ("Transcription: whisper-server transcription failed: [Errno 111] Connection refused",
     "speech engine stopped answering"),
    ("Microphone: Connection failure: Connection refused", "couldn't start the microphone"),
    ("Microphone: Error opening InputStream: Invalid sample rate [PaErrorCode -9997]",
     "couldn't start the microphone"),
    ("Microphone: pw-record connected but delivered no microphone frames within 2.5s; "
     "parec connected but delivered no microphone frames within 2.5s", "microphone did not respond"),
])
def test_local_failures_are_not_blamed_on_the_cloud(message, says):
    text = _guidance(message)
    assert says in text
    for wrong in ("internet", "cloud", "model", "pw-record", "PaErrorCode"):
        assert wrong.lower() not in text.lower()


def test_cloud_and_model_failures_still_say_so():
    remote = {"processing_mode": "remote", "transcription_backend": "groq_whisper"}
    assert "No internet" in _guidance("Transcription: Connection error.", **remote)
    assert "rate-limited" in _guidance("Transcription: Error code: 429", **remote)
    assert "API key" in _guidance("Transcription: Cloud API key was rejected")
    assert "No speech model" in _guidance("Transcription: Model file not found: /x/ggml-base.bin")


def test_a_message_that_already_says_restart_is_kept():
    text = "Microphone could not release a failed stream; restart Aura"
    assert _guidance(f"Microphone: {text}") == text
