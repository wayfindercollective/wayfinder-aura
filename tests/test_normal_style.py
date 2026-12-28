"""Normal style: instant, deterministic filler-sound removal that never
changes meaning (the matrix showed small models rewriting it)."""
from __future__ import annotations

import pytest

from wayfinder.core import postprocessor as P


@pytest.mark.parametrize("text,expected", [
    ("Um, so we should ship it.", "So we should ship it."),
    ("I, uh, think the the plan works.", "I think the plan works."),
    ("Hmm. Let me check.", "Let me check."),
    ("So basically I need to, um, git commit the boolean fix.",
     "So basically I need to git commit the boolean fix."),
    ("We should ship it, um.", "We should ship it."),
    ("The umbrella is uh here.", "The umbrella is here."),
    ("Ah, I see what you mean.", "I see what you mean."),
])
def test_filler_sounds_are_removed(text, expected):
    assert P.normal_filler_removal(text) == expected


@pytest.mark.parametrize("text", [
    "Do you know the right way to turn right?",   # the old regex ate these
    "I think that that is fine.",
    "We had had enough.",
    "We will err on the side of caution.",
    "Mhm, sounds good.",
    "Basically, it actually works, honestly.",
    "I like pizza, you know.",
])
def test_meaningful_words_are_kept(text):
    assert P.normal_filler_removal(text) == text


def test_normal_skips_the_cleanup_model(monkeypatch):
    import wayfinder.license as lic
    from types import SimpleNamespace

    monkeypatch.setattr(lic, "get_feature_gate",
                        lambda *a, **k: SimpleNamespace(is_premium=False, has_feature=lambda f: False))
    monkeypatch.setattr(P, "get_backend", lambda cfg: pytest.fail("Normal must not load a model"))
    cfg = {"post_processing_enabled": True, "output_tone": "minimal"}
    assert P.process_with_config("Um, the the report is ready.", cfg) == "The report is ready."


@pytest.mark.parametrize("ultra", [True, False])
def test_normal_can_opt_into_the_model_on_ultra_only(monkeypatch, ultra):
    # Owner decision 2026-09-30: Free cleanup is um/uh removal with no model.
    import wayfinder.license as lic
    from types import SimpleNamespace

    monkeypatch.setattr(lic, "get_feature_gate",
                        lambda *a, **k: SimpleNamespace(is_premium=ultra, has_feature=lambda f: ultra))
    called = []

    class _Backend:
        def is_available(self):
            return True

        def process(self, text, *args, **kwargs):
            called.append(text)
            return text

    monkeypatch.setattr(P, "get_backend", lambda cfg: _Backend())
    cfg = {"post_processing_enabled": True, "output_tone": "minimal", "normal_llm_cleanup": True}
    P.process_with_config("please send the quarterly report to the whole team", cfg)
    assert bool(called) is ultra


@pytest.mark.parametrize("text,expected", [
    ('"Um we should leave around noon."', '"We should leave around noon."'),
    ("(uh, maybe) tomorrow", "(maybe) tomorrow"),
    # A greeting keeps its comma; mid-sentence both commas belong to the filler.
    ("Hi Sarah, um, the pricing works.", "Hi Sarah, the pricing works."),
    ("Dear Mrs. Novak, um, uh, thank you.", "Dear Mrs. Novak, thank you."),
    ("Hey, um, did you go?", "Hey, did you go?"),
    ("We're, um, starting at eight.", "We're starting at eight."),
])
def test_fillers_after_quotes_and_brackets(text, expected):
    assert P.normal_filler_removal(text) == expected


def _dictate(monkeypatch, heard, **settings):
    """What Aura types for *heard*, through the whole Free text path."""
    from types import SimpleNamespace

    import wayfinder.license as lic
    from wayfinder.core import transcriber as T

    monkeypatch.setattr(lic, "get_feature_gate",
                        lambda *a, **k: SimpleNamespace(is_premium=False, has_feature=lambda f: False))
    monkeypatch.setattr(T, "get_backend",
                        lambda cfg: SimpleNamespace(transcribe=lambda path, context="": heard))
    return T.transcribe_with_config("unused.wav", {
        "post_processing_enabled": True, "output_tone": "minimal",
        "model_path": "ggml-base.bin", **settings})


@pytest.mark.parametrize("language,heard,typed", [
    ("auto", "Er kommt um acht Uhr, um mit uns zu essen.", None),
    ("de", "Ich glaube, er kommt um zehn Uhr.", None),
    ("de", "Ich, uhm, komme um acht.", "Ich komme um acht."),
    ("de", "Hmm. Ich weiß, dass das das Problem ist.", "Ich weiß, dass das das Problem ist."),
    ("pt", "Eu tenho um carro e um filho.", None),
    ("nl", "Er is niemand thuis en er staat een auto.", None),
    ("fr", "C'est un homme avec un chien.", None),
    ("it", "Ho visto i bambini.", None),
    ("auto", "Um, so we should ship it.", None),   # keeping a sound beats losing a word
    ("en", "I was taken to the ER last night.", None),
    ("en", "We need a 6 mm bolt.", None),
    ("en", "Er, I think, um, the the plan works.", "I think the plan works."),
])
def test_cleanup_never_deletes_a_real_word(monkeypatch, language, heard, typed):
    assert _dictate(monkeypatch, heard, language=language) == (typed or heard)


def test_an_english_only_model_is_cleaned_as_english(monkeypatch):
    """It hears English whatever the language setting says; the cloud does not use it."""
    model = {"language": "auto", "model_path": "~/models/ggml-base.en.bin"}
    assert _dictate(monkeypatch, "Um, we ship it.", **model) == "We ship it."
    assert _dictate(monkeypatch, "Er kommt um acht.", **model,
                    transcription_backend="groq_whisper") == "Er kommt um acht."


@pytest.mark.parametrize("language,said,typed", [
    ("en", "Turn right.", "Turn right."),
    ("en", "Um, turn right.", "Turn right."),
    ("de", "Er kommt um", "Er kommt um"),
    ("de", "Er kommt um acht Uhr, uhm, nach Hause.", "Er kommt um acht Uhr nach Hause."),
])
def test_styles_never_delete_a_real_word(monkeypatch, language, said, typed):
    """Up to three words skip the cleanup model; longer text is repaired after it."""
    from types import SimpleNamespace

    import wayfinder.license as lic

    monkeypatch.setattr(lic, "get_feature_gate",
                        lambda *a, **k: SimpleNamespace(is_premium=True, has_feature=lambda f: True))
    monkeypatch.setattr(P, "effective_style", lambda cfg: ("professional", "standard", ""))
    monkeypatch.setattr(P, "get_backend", lambda cfg: SimpleNamespace(
        is_available=lambda: True, process=lambda text, prompt: text))
    assert P.process_with_config(said, {
        "post_processing_enabled": True, "output_tone": "professional", "language": language,
        "model_path": "ggml-base.bin"}) == typed


class TestCleanupResidency:
    """The cleanup model is only kept loaded when the chosen style uses it."""

    @staticmethod
    def _gate(monkeypatch, premium):
        import wayfinder.license as lic
        from types import SimpleNamespace

        monkeypatch.setattr(lic, "get_feature_gate", lambda *a, **k: SimpleNamespace(
            is_premium=premium, has_feature=lambda f: premium))

    def test_normal_needs_no_model(self, monkeypatch):
        self._gate(monkeypatch, True)
        assert P.cleanup_model_needed({"post_processing_enabled": True,
                                       "output_tone": "minimal"}) is False

    def test_raw_never_keeps_a_cleanup_model_resident(self, monkeypatch):
        self._gate(monkeypatch, True)
        assert P.cleanup_model_needed({
            "raw_transcription": True,
            "post_processing_enabled": True,
            "output_tone": "dev",
            "normal_llm_cleanup": True,
        }) is False

    def test_free_never_needs_a_model(self, monkeypatch):
        self._gate(monkeypatch, False)
        assert P.cleanup_model_needed({"post_processing_enabled": True,
                                       "output_tone": "professional"}) is False

    def test_a_working_style_needs_the_model(self, monkeypatch, tmp_path):
        self._gate(monkeypatch, True)
        model = tmp_path / "Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
        model.write_bytes(b"\0")
        assert P.cleanup_model_needed({"post_processing_enabled": True, "output_tone": "dev",
                                       "llama_cpp_model_path": str(model)}) is True

    def test_a_greyed_style_runs_as_normal_and_needs_no_model(self, monkeypatch, tmp_path):
        self._gate(monkeypatch, True)
        model = tmp_path / "google_gemma-3-1b-it-Q4_K_M.gguf"
        model.write_bytes(b"\0")
        assert P.cleanup_model_needed({"post_processing_enabled": True, "output_tone": "dev",
                                       "llama_cpp_model_path": str(model)}) is False

    def test_opting_normal_into_the_model(self, monkeypatch):
        self._gate(monkeypatch, True)
        cfg = {"post_processing_enabled": True, "output_tone": "minimal", "normal_llm_cleanup": True}
        assert P.cleanup_model_needed(cfg) is True
        cfg["fast_filler_removal"] = True
        assert P.cleanup_model_needed(cfg) is False

    def test_free_cannot_opt_normal_into_the_model(self, monkeypatch):
        self._gate(monkeypatch, False)
        cfg = {"post_processing_enabled": True, "output_tone": "minimal", "normal_llm_cleanup": True}
        assert P.cleanup_model_needed(cfg) is False

    def test_warm_up_skips_when_no_model_is_needed(self, monkeypatch):
        self._gate(monkeypatch, False)
        monkeypatch.setattr(P, "get_backend", lambda cfg: pytest.fail("must not load a model"))
        P.warm_up_postprocessing({"post_processing_enabled": True, "output_tone": "minimal"})
