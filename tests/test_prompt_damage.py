"""A prompt must never cost the user their message.

Whisper primed with a word list sometimes stops after one word of a long
recording, or repeats a phrase to the end (docs/EVAL-2026-12-28-prompts.md).
Aura no longer sends its built-in lists, and hears a recording again without a
prompt when the number of words cannot fit what was said.
"""
import array
import wave
from types import SimpleNamespace

import pytest

import wayfinder.license as lic
from wayfinder.core import transcriber as T
from wayfinder.core.chunking import text_is_mostly_one_phrase, text_outruns_its_audio
from wayfinder.core.recorder import wav_speech_seconds

SAID = ("Hi Sarah. Thanks for the update. I need three things, the invoice, the signed "
        "contract, and the new address.")
LOOP = ", ".join(["I'm not gonna"] * 44)


def record(path, seconds, speech=None):
    """*seconds* of sound, the first *speech* (all, by default) loud as a voice."""
    loud = int(16000 * (seconds if speech is None else speech))
    samples = array.array("h", [3000, -3000] * (loud // 2))
    samples.extend([30, -30] * ((int(16000 * seconds) - len(samples)) // 2))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(samples.tobytes())
    return path


@pytest.fixture
def hear(monkeypatch, tmp_path):
    """Dictate *seconds* of audio to a Whisper that answers *primed* with a
    prompt and *plain* without one. Returns (typed text, the prompts it got)."""
    monkeypatch.setattr(lic, "get_feature_gate", lambda *a, **k: SimpleNamespace(
        is_premium=True, has_feature=lambda f: True))
    model = tmp_path / "ggml-base.en.bin"
    model.write_bytes(b"\0")

    def run(primed, plain, seconds=14.6, speech=None, context="", raw_out=None, **config):
        audio = record(tmp_path / "a.wav", seconds, speech)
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
            "prompt": "Dictation with natural speech.", **config},
            context=context, raw_out=raw_out)
        return text, prompts
    return run


@pytest.mark.parametrize("broken", ["and", ", and", LOOP], ids=["one word", "a comma", "a loop"])
def test_a_message_the_prompt_broke_is_heard_again(hear, broken):
    text, prompts = hear(broken, SAID)
    assert text == SAID
    assert len(prompts) == 2 and prompts[0] and prompts[1] == ""


@pytest.mark.parametrize("broken", [LOOP, SAID + " " + LOOP], ids=["at once", "after a sentence"])
def test_a_loop_no_faster_than_speech_is_heard_again_too(hear, broken):
    """Whisper stops at 220 tokens: over 29 s that is no more than speech."""
    assert not text_outruns_its_audio(broken, 29)
    assert hear(broken, SAID, seconds=29)[0] == SAID


@pytest.mark.parametrize("said", [
    SAID, "No, no, no, no, no. " + SAID, "We need to go home. " * 4,
    "Please move this box over there. " * 4 + "Then come back and help me.",
    "ha " * 20 + SAID + " " + SAID,
    " ".join(f"Add {n} eggs to the bowl." for n in range(20))])
def test_repeating_yourself_is_no_loop(said):
    assert not text_is_mostly_one_phrase(said)


@pytest.mark.parametrize("tone", ["minimal", "professional", "casual", "dev"])
def test_a_message_that_fits_its_length_is_heard_once(hear, tone):
    text, prompts = hear(SAID, "something else", output_tone=tone)
    assert text == SAID and len(prompts) == 1


@pytest.mark.parametrize("second, raw", [(SAID, SAID), (LOOP + ", again", LOOP)])
def test_the_app_judges_a_repaired_chunk_by_the_repair(hear, second, raw):
    """It hears a looped chunk once more and drops that hearing if raw_out loops."""
    raw_out = []
    hear(LOOP, second, raw_out=raw_out)
    assert raw_out == [raw]


def test_a_second_hearing_has_to_be_clearly_fuller(hear):
    text, prompts = hear("Yes, please.", "Yes, please do.", seconds=20)
    assert text == "Yes, please." and len(prompts) == 2


def test_a_short_message_with_pauses_is_heard_again_too(hear):
    assert hear("and", SAID, seconds=8, speech=4.5)[0] == SAID


def test_a_few_words_in_a_long_pause_are_heard_once(hear):
    """In a pause Whisper invents whole sentences when nothing primes it."""
    text, prompts = hear("Yes.", "Yes. And that is all we have for today, see you.",
                         seconds=20, speech=1)
    assert text == "Yes." and len(prompts) == 1


@pytest.mark.parametrize("nothing", ["", "[BLANK_AUDIO]", ".", "..."])
def test_a_recording_with_no_words_is_heard_once(hear, nothing):
    text, prompts = hear(nothing, "Please subscribe to my channel, and see you soon.")
    assert text == nothing and len(prompts) == 1


def test_a_silence_phrase_never_replaces_what_was_heard(hear):
    text, prompts = hear("and", "Thank you for watching. Thank you for watching.")
    assert text == "and" and len(prompts) == 2


@pytest.mark.parametrize("speech", [0, 1, 8])
def test_only_the_loud_part_of_a_recording_counts_as_speech(tmp_path, speech):
    heard = wav_speech_seconds(record(tmp_path / "a.wav", 10, speech))
    assert heard == pytest.approx(speech, abs=0.05)


def test_a_knock_does_not_hide_the_speech(tmp_path):
    with wave.open(str(record(tmp_path / "a.wav", 10, 6))) as w:
        params, sound = w.getparams(), array.array("h", w.readframes(w.getnframes()))
    sound = array.array("h", [s // 10 for s in sound])
    sound[128000:130400] = array.array("h", [32000, -32000] * 1200)   # 0.15 s
    with wave.open(str(tmp_path / "a.wav"), "wb") as w:
        w.setparams(params)
        w.writeframes(sound.tobytes())
    assert wav_speech_seconds(tmp_path / "a.wav") == pytest.approx(6.15, abs=0.05)


def test_one_click_in_silence_is_no_speech(tmp_path):
    with wave.open(str(tmp_path / "a.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(array.array("h", [32000, -32000] * 160 + [3, -3] * 80000).tobytes())
    assert wav_speech_seconds(tmp_path / "a.wav") == 0


def test_two_channels_do_not_count_twice(tmp_path):
    record(tmp_path / "a.wav", 10, 4)
    with wave.open(str(tmp_path / "a.wav")) as one, wave.open(str(tmp_path / "b.wav"), "wb") as two:
        two.setparams(one.getparams()._replace(nchannels=2))
        mono = array.array("h", one.readframes(one.getnframes()))
        two.writeframes(array.array("h", [s for s in mono for _ in (0, 1)]).tobytes())
    assert wav_speech_seconds(tmp_path / "b.wav") == pytest.approx(4, abs=0.05)


def test_speech_in_an_unreadable_file_is_unknown(tmp_path):
    (tmp_path / "a.wav").write_bytes(b"no sound")
    assert wav_speech_seconds(tmp_path / "a.wav") is None


@pytest.mark.parametrize("second", ["", LOOP + ", again", "so are you " * 20, T.TranscriptionError("the server stopped")])
def test_a_second_hearing_that_is_no_better_changes_nothing(hear, second):
    assert hear(LOOP, second)[0] == LOOP


def test_a_dictation_retired_during_the_second_hearing_types_nothing(hear):
    with pytest.raises(T.RequestAbandoned):
        hear("and", T.RequestAbandoned("retired"))


def test_a_recording_of_unknown_length_is_heard_once(tmp_path):
    (tmp_path / "a.wav").write_bytes(b"no sound")
    assert T._rehear_what_the_prompt_broke(None, str(tmp_path / "a.wav"), LOOP, None) == LOOP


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
