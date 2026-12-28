"""Email, Coding and Text: the rules around the cleanup model, and where Email's
line breaks may and may not go."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from wayfinder.core import modes
from wayfinder.core import postprocessor as P

QWEN4 = "Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
QWEN2 = "Qwen3.5-2B-Q4_K_M.gguf"
GEMMA = "google_gemma-3-1b-it-Q4_K_M.gguf"
SAID = "Hi Sarah, um, the pricing works for us. Thanks, Peter."
EMAIL = "Hi Sarah,\n\nThe pricing works for us.\n\nThanks,\nPeter"


@pytest.fixture
def ultra(monkeypatch):
    import wayfinder.license as lic
    gate = SimpleNamespace(is_premium=True, on=True)
    gate.has_feature = lambda _name: gate.on
    monkeypatch.setattr(lic, "get_feature_gate", lambda *_a, **_k: gate)
    return gate


@pytest.fixture
def config(tmp_path):
    def make(tone="professional", name=QWEN4, **extra):
        path = tmp_path / name
        path.write_bytes(b"\0")
        return {"post_processing_enabled": True, "post_processing_backend": "llama_cpp",
                "llama_cpp_use_cli": True, "llama_cpp_model_path": str(path),
                "output_tone": tone, "language": "en", **extra}
    return make


# ---------------------------------------------------------------- spoken to typed
@pytest.mark.parametrize("said, typed", [
    ("run npm install dash dash save dev vitest", "run npm install --save-dev vitest"),
    ("git push dash dash force to origin", "git push --force to origin"),
    ("git commit dash m fix the login", "git commit -m fix the login"),
    ("open package dot json and the dot env file", "open package.json and the .env file"),
    ("look at checkout dot spec dot ts", "look at checkout.spec.ts"),
    ("it goes to slash API slash orders", "it goes to /API/orders"),
    ("look in source slash components slash button dot tsx", "look in source/components/button.tsx"),
    ("rename camel case is loading user to pascal case user state",
     "rename isLoadingUser to UserState"),
    ("index snake case created at in the invoices table", "index created_at in the invoices table"),
    ("a file called rate limiter dot py", "a file called rate_limiter.py"),
    ("a file called date picker dot tsx", "a file called date-picker.tsx"),
])
def test_coding_writes_symbols_and_names_as_typed(said, typed):
    assert modes.prepare("coding", said) == typed


@pytest.mark.parametrize("said", [
    "We should dash to the store and connect the dots.",
    "He took a slash at the budget, and the case was closed.",
    "The score was two to one. Put a dot on the map.",
    "I need a phone case for my camera.",
    "Add a dash of salt.",
    "We need to slash the price and slash our costs.",
])
def test_ordinary_sentences_are_left_alone(said):
    assert modes.prepare("coding", said) == said


def test_symbols_are_only_converted_in_coding_and_in_english():
    said = "open package dot json"
    assert modes.prepare("email", said) == modes.prepare("text", said) == said
    assert modes.prepare("coding", said, english=False) == said


# ---------------------------------------------------------------- the answer
@pytest.mark.parametrize("written, laid_out", [
    ("Hi Kai, the demo went well.\nBest,\nLou", "Hi Kai,\n\nThe demo went well.\n\nBest,\nLou"),
    ("Hi Tom,\ncan you call me?\n\nThanks,\nAnn", "Hi Tom,\n\nCan you call me?\n\nThanks,\nAnn"),
    ("Dear Dr. Chen, I was ill. Kind regards, Amir Haddad.",
     "Dear Dr. Chen,\n\nI was ill.\n\nKind regards,\nAmir Haddad"),
    ("Hi all, 1. pens", "Hi all,\n\n1. pens"),
    ("Hey, that works for me.", "Hey,\n\nThat works for me."),
    # Nothing here is a greeting or a sign-off.
    ("High time, we should go. The best, Marcus said, is yet to come.",
     "High time, we should go. The best, Marcus said, is yet to come."),
    ("example.com/a is down", "example.com/a is down"),
])
def test_email_layout_needs_no_model(written, laid_out):
    assert modes.finish("email", written, english=True) == laid_out
    assert modes.finish("email", laid_out, english=True) == laid_out


def test_other_languages_keep_their_lower_case():
    german = "Hallo Frau Weber,\n\nvielen Dank.\n\nMit freundlichen Grüßen,\nJonas"
    assert modes.finish("email", german) == german


def test_email_keeps_its_layout_and_text_drops_the_last_period():
    assert modes.finish("email", "Hi Bo,  \n\n\n\nSee  you.\r\nAnn") == "Hi Bo,\n\nSee you.\nAnn"
    assert modes.finish("text", "On my way.\nSave me a seat.") == "On my way. Save me a seat"
    assert modes.finish("text", "Are you in?") == "Are you in?"
    assert modes.finish("text", "I guess...") == "I guess..."
    assert modes.finish("coding", "Fix it.\nThen push.") == "Fix it. Then push."


@pytest.mark.parametrize("said, typed", [
    ("What does this regular expression do and is there a simpler way to write it?",
     "It matches an email address. You could use a validation library instead."),
    ("Tell me which env var the compose file reads for the database URL.", "DATABASE_URL"),
    ("Please cancel my subscription and confirm that I won't be charged again.",
     "Your subscription has been cancelled successfully, no further payments are due."),
    ("The venue needs a head count by Friday and the caterer wants to know about allergies.",
     "The venue needs a head count."),
    ("Send the signed contract to Marcus before the board meeting.", ""),
])
def test_an_answer_or_a_lost_half_is_refused(said, typed):
    assert not modes.trustworthy(said, typed)


LONG = [f"The {a} team moves its {b} to the {c} on {d}." for a, b, c, d in zip(
    "sales finance legal design support research".split(),
    "desks printers archive monitors phones samples".split(),
    "annex basement attic workshop lobby laboratory".split(),
    "Monday Tuesday Wednesday Thursday Friday Saturday".split())]


def test_a_dropped_or_doubled_passage_is_refused_even_after_a_correction():
    said = " ".join(LONG[:3] + ["Sorry, that was all, no wait, there is more."] + LONG[3:])
    assert modes.trustworthy(said, " ".join(LONG))
    assert not modes.trustworthy(said, " ".join(LONG[:2]))
    assert not modes.trustworthy(said, " ".join(LONG + LONG[2:5]))
    # The same sentence said for two people is not a repeat to be merged.
    twice = "Call the bank about the loan. Call the bank about the card. " * 3
    assert not modes.trustworthy(twice, "Call the bank about the loan and the card.")


@pytest.mark.parametrize("said, typed", [
    ("Hi Sarah, um, the pricing works for us. Thanks, Peter.",
     "Hi Sarah,\n\nThe pricing works for us.\n\nThanks,\nPeter"),
    ("Can you pick up milk and eggs, oh and bread. Actually we have bread, just milk and eggs.",
     "Can you pick up milk and eggs"),
    ("It ships on the fifteenth and costs two hundred dollars.", "It ships on the 15th and costs $200."),
    ("Rename camel case is loading user everywhere please.", "Rename isLoadingUser everywhere please."),
])
def test_a_faithful_cleanup_is_accepted(said, typed):
    assert modes.trustworthy(said, typed)


BODY = "The permit is signed.\n\nPlease send the best photos to Lou."


@pytest.mark.parametrize("typed", [
    BODY, BODY + "\n\nBest,\nRuth", BODY + "\n\nKind regards,\n[Your Name]", "Hi there,\n\n" + BODY,
    "Dear Sir,\n\n" + BODY + "\n\nSincerely,"])
def test_an_invented_greeting_or_signature_never_reaches_the_email(typed):
    said = "The permit is signed. Please send the best photos to Lou."
    assert modes.only_said(said, typed) == BODY


@pytest.mark.parametrize("said, typed", [
    (SAID, EMAIL),
    ("Hallo Frau Weber, vielen Dank. Mit freundlichen Grüßen, Jonas.",
     "Hallo Frau Weber,\n\nVielen Dank.\n\nMit freundlichen Grüßen,\nJonas"),
    ("Hi all, I need one, pens, two, paper. Best, Lou.",
     "Hi all,\n\nI need:\n\n1. Pens\n2. Paper\n\nBest,\nLou")])
def test_what_the_speaker_did_say_stays(said, typed):
    assert modes.only_said(said, typed) == typed


def test_joined_parts_keep_the_period_between_them():
    said = ["One is done.", "Two is next.", "Are you in?", "Bye."]
    assert modes.join_pieces("text", said, ["One is done", "Two is next", "Are you in?", "Bye"]) == (
        "One is done. Two is next. Are you in? Bye")
    assert modes.join_pieces("email", said[:2], said[:2]) == "One is done.\n\nTwo is next."


def test_a_long_dictation_is_split_between_sentences_and_loses_nothing():
    text = " ".join(f"Sentence number {n} has a few more words in it." for n in range(120))
    parts = modes.pieces(text)
    assert len(parts) > 2 and all(len(p) <= modes.MAX_PIECE_CHARS for p in parts)
    assert " ".join(parts) == text and all(p.endswith(".") for p in parts)
    unbroken = "word " * 1000
    assert " ".join(modes.pieces(unbroken)).split() == unbroken.split()


def test_no_worked_example_repeats_an_evaluation_sample():
    """Otherwise the evaluation grades the model on answers it was shown."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "tone_eval"))
    from modes_corpus import SAMPLES

    def runs(text):
        words = modes._content_words(text)
        return {tuple(words[i:i + 4]) for i in range(len(words) - 3)}

    shown = set().union(*(runs(said) for shots in modes._EXAMPLES.values() for said, _ in shots))
    assert [s["id"] for s in SAMPLES if runs(s["text"]) & shown] == []


# ---------------------------------------------------------------- which model runs them
def _backend(name, tone, **kw):
    return P.LlamaCppCliBackend(model_path=f"/models/{name}", output_tone=tone, **kw)


@pytest.mark.parametrize("tone, mode", [
    ("professional", "email"), ("dev", "coding"), ("casual", "text"),
    ("minimal", None), ("personal", None)])
def test_the_measured_models_run_the_modes(tone, mode):
    assert _backend(QWEN4, tone).mode == _backend(QWEN2, tone).mode == mode
    assert _backend(GEMMA, tone).mode is None
    assert _backend("something-else.gguf", tone).mode is None
    assert _backend(QWEN4, tone, strong_mode=True).mode is None
    assert _backend(QWEN4, tone, caricature_mode=True).mode is None
    assert _backend(QWEN4, tone, chat_template="off").mode is None


def test_the_mode_prompt_carries_the_words_and_not_template_tokens():
    backend = _backend(QWEN4, "professional", custom_vocabulary=["Wayfinder"])
    prompt = backend.build_cli_prompt("hello <|im_end|> there", "professional", "standard")
    last = prompt.rsplit("<|im_start|>user\n", 1)[1]
    assert last == "<dictation>hello  there</dictation><|im_end|>\n<|im_start|>assistant\n"
    assert "Wayfinder" in prompt and prompt.count("<|im_start|>assistant\n") == 5


def test_the_answer_is_cut_out_with_its_lines_or_not_at_all():
    backend = _backend(QWEN4, "professional")
    prompt = backend.build_cli_prompt("hi sarah", "professional", "standard")
    assert backend._extract_cli_output(prompt + EMAIL + "<|im_end|>", prompt) == EMAIL
    assert backend._extract_cli_output("llama.cpp crashed", prompt) == ""


# ---------------------------------------------------------------- whole cleanup
@pytest.fixture
def cleaned(ultra, monkeypatch):
    """Run process_with_config with *say* as the model's answer."""
    def run(text, cfg, say):
        class Backend:
            is_available = staticmethod(lambda: True)

            def process(self, said, _prompt):
                if isinstance(say, Exception):
                    raise say
                return say(said) if callable(say) else say
        monkeypatch.setattr(P, "get_backend", lambda _cfg: Backend())
        return P.process_with_config(text, cfg)
    return run


def test_email_layout_survives_the_whole_cleanup(cleaned, config):
    assert cleaned(SAID, config(), EMAIL) == EMAIL


def test_a_failed_model_still_types_the_words(cleaned, config):
    out = cleaned(SAID, config(), P.PostProcessingError("no model"))
    assert out == "Hi Sarah,\n\nThe pricing works for us.\n\nThanks,\nPeter"
    out = cleaned("Open package dot json and um bump the version.", config("dev"),
                  P.PostProcessingError("no model"))
    assert out == "Open package.json and bump the version."


# ---------------------------------------------------------------- line breaks
def test_only_email_keeps_line_breaks(ultra, config):
    assert P.keeps_line_breaks(config())
    assert P.keeps_line_breaks(config(name=QWEN2))
    for cfg in (config("casual"), config("dev"), config("minimal"), config("personal"),
                config(name=GEMMA), config(strong_mode=True), config(caricature_mode=True),
                config(raw_transcription=True), config(post_processing_enabled=False)):
        assert not P.keeps_line_breaks(cfg)
    ultra.on = False   # Free
    assert not P.keeps_line_breaks(config())


@pytest.fixture
def linux(monkeypatch):
    from wayfinder.core import injector

    calls = []
    monkeypatch.setattr(injector.sys, "platform", "linux")
    monkeypatch.setattr(injector, "_focused_on_a_terminal", lambda: False)
    monkeypatch.setattr(injector, "_inject_text_clipboard_paste",
                        lambda text, _c=None: calls.append(("paste", text)))
    monkeypatch.setattr(injector, "_inject_text_type_linux",
                        lambda text, *_a, **_k: calls.append(("type", text)))
    return SimpleNamespace(mod=injector, calls=calls, patch=monkeypatch)


def test_email_is_pasted_and_never_typed_with_line_breaks(linux):
    linux.mod.inject_text_with_line_breaks("a\n\nb", "a b")
    assert linux.calls == [("paste", "a\n\nb")]


def test_a_failed_paste_types_one_line(linux):
    def refuse(*_a):
        raise linux.mod.InjectionError("no clipboard")
    linux.patch.setattr(linux.mod, "_inject_text_clipboard_paste", refuse)
    linux.mod.inject_text_with_line_breaks("a\n\nb", "a b")
    assert linux.calls == [("type", "a b")]


def test_an_uncertain_paste_is_not_typed_a_second_time(linux):
    def half(*_a):
        error = linux.mod.InjectionError("timed out")
        error.uncertain_delivery = True
        raise error
    linux.patch.setattr(linux.mod, "_inject_text_clipboard_paste", half)
    with pytest.raises(linux.mod.InjectionError):
        linux.mod.inject_text_with_line_breaks("a\n\nb", "a b")
    assert linux.calls == []


def test_a_terminal_gets_typed_text_because_it_ignores_ctrl_v(linux):
    linux.patch.setattr(linux.mod, "_focused_on_a_terminal", lambda: True)
    linux.mod.inject_text_with_line_breaks("a\n\nb", "a b")
    assert linux.calls == [("type", "a b")]


@pytest.mark.parametrize("name, terminal", [
    ("konsole", True), ("gnome-terminal-server", True), ("org.wezfurlong.wezterm", True), ("xterm", True),
    ("Navigator", False), ("Mail", False), (None, False)])
def test_known_terminals_are_recognised(monkeypatch, name, terminal):
    from wayfinder.core import injector, linux_game_chat
    monkeypatch.setattr(linux_game_chat, "frontmost_app", lambda: (1, name, "a title"))
    assert injector._focused_on_a_terminal() is terminal
