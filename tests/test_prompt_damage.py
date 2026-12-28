"""A prompt must never cost the user their message.

Whisper primed with a word list sometimes stops after one word of a long
recording, or repeats a phrase to the end (docs/EVAL-2026-12-28-prompts.md).
Aura no longer sends its built-in lists, and hears a recording again without a
prompt when the number of words cannot fit its length.
"""
import wave
from types import SimpleNamespace

import pytest

import wayfinder.license as lic
from wayfinder.core import transcriber as T
from wayfinder.core.chunking import text_outruns_its_audio

SAID = ("Hi Sarah. Thanks for the update. I need three things, the invoice, the signed "
        "contract, and the new address.")
LOOP = ", ".join(["I'm not gonna"] * 44)


@pytest.fixture
def hear(monkeypatch, tmp_path):
    """Dictate *seconds* of audio to a Whisper that answers *primed* with a
    prompt and *plain* without one. Returns (typed text, the prompts it got)."""
    monkeypatch.setattr(lic, "get_feature_gate", lambda *a, **k: SimpleNamespace(
        is_premium=True, has_feature=lambda f: True))
    model = tmp_path / "ggml-base.en.bin"
    model.write_bytes(b"\0")

    def run(primed, plain, seconds=14.6, context="", **config):
        audio = tmp_path / "a.wav"
        with wave.open(str(audio), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\0\0" * int(16000 * seconds))
        prompts = []

        def transcribe(backend, _path, context="", deadline=None):
            prompts.append(T._request_prompt(backend, context, T._fits_one_window(_path)))
            answer = primed if prompts[-1] else plain
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(T.WhisperCppBackend, "transcribe", transcribe)
        text = T.transcribe_with_config(str(audio), {
            "transcription_backend": "whisper_cpp", "model_path": str(model),
            "whisper_server_mode": False, "post_processing_enabled": False,
            "ensure_punctuation": False, "raw_transcription": True,
            "prompt": "Dictation with natural speech.", **config}, context=context)
        return text, prompts
    return run


@pytest.mark.parametrize("broken", ["and", "", LOOP], ids=["one word", "nothing", "a loop"])
def test_a_message_the_prompt_broke_is_heard_again(hear, broken):
    text, prompts = hear(broken, SAID)
    assert text == SAID
    assert len(prompts) == 2 and prompts[0] and prompts[1] == ""


@pytest.mark.parametrize("tone", ["minimal", "professional", "casual", "dev"])
def test_a_message_that_fits_its_length_is_heard_once(hear, tone):
    text, prompts = hear(SAID, "something else", output_tone=tone)
    assert text == SAID and len(prompts) == 1


def test_a_few_words_in_a_long_pause_stay(hear):
    """The second hearing has to be clearly fuller, not merely different."""
    assert hear("Yes, please.", "Yes, please do.", seconds=20)[0] == "Yes, please."


@pytest.mark.parametrize("second", ["", LOOP, T.TranscriptionError("the server stopped")])
def test_a_second_hearing_that_is_no_better_changes_nothing(hear, second):
    assert hear(LOOP, second)[0] == LOOP


def test_a_dictation_retired_during_the_second_hearing_types_nothing(hear):
    with pytest.raises(T.RequestAbandoned):
        hear("and", T.RequestAbandoned("retired"))


def test_languages_without_spaces_are_heard_once(hear):
    text, prompts = hear("明日の会議は午後三時に変更になりましたのでよろしくお願いします", "x " * 40)
    assert text.startswith("明日") and len(prompts) == 1


def test_a_later_chunk_keeps_its_own_check(hear):
    """The app compares a chunk that had context itself; twice would be slow."""
    assert len(hear("and", SAID, context="We were talking about the invoice.")[1]) == 1


def test_a_recording_heard_without_a_prompt_is_not_heard_again(hear):
    """Over 30 seconds none is sent, so a prompt cannot be what went wrong."""
    text, prompts = hear("unused", "and", seconds=31)
    assert text == "and" and prompts == [""]


def test_only_a_text_nobody_could_say_that_fast_is_a_loop():
    assert text_outruns_its_audio("word " * 61, 10)
    assert not text_outruns_its_audio("word " * 60, 10)    # 6 words a second
    assert not text_outruns_its_audio("no no no no", 0.4)  # too short to tell
    assert not text_outruns_its_audio("word " * 61, None)


@pytest.mark.parametrize("tone", ["casual", "dev"])
def test_the_built_in_word_lists_are_not_sent(hear, tone):
    """They correct near misses afterwards; the user's own words are sent."""
    import wayfinder_main

    prompt = hear(SAID, SAID, output_tone=tone, custom_vocabulary=["Arawn"],
                  prompt=wayfinder_main.TONE_PROMPTS[tone])[1][0]
    assert prompt == wayfinder_main.TONE_PROMPTS[tone] + " Arawn"
    assert len(prompt) < 120
    assert T.licensed_style_vocabulary({"output_tone": tone})


def test_every_style_prompt_is_one_short_sentence():
    import wayfinder_main

    for prompt in wayfinder_main.TONE_PROMPTS.values():
        assert prompt.count(".") == 1 and len(prompt) < 100
