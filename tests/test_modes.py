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
    ("it goes to slash API slash orders", "it goes to /api/orders"),
    ("look in source slash components slash button dot tsx", "look in source/components/button.tsx"),
    ("rename camel case is loading user to pascal case user state",
     "rename isLoadingUser to UserState"),
    ("index snake case created at in the invoices table", "index created_at in the invoices table"),
    ("a file called rate limiter dot py", "a file called rate_limiter.py"),
    ("a file called date picker dot tsx", "a file called date-picker.tsx"),
    ("Update the dot json file.", "Update the .json file."),
    ("Add dot md and dot txt to the list.", "Add .md and .txt to the list."),
    ("dot gitignore needs dot env", ".gitignore needs .env"),
    ("Rename main dot py to app dot py.", "Rename main.py to app.py."),
    ("Use a forward slash API forward slash users route.", "Use a /api/users route."),
    ("Does it use TCP slash IP or HTTP slash HTTPS?", "Does it use TCP/IP or HTTP/HTTPS?"),
    ("Go to slash API slash v2 slash users.", "Go to /api/v2/users."),
    ("What should slash users return?", "What should /users return?"),
    ("It goes to forward slash jobs.", "It goes to /jobs."),
    ("It goes to slash dashboard instead of slash home.", "It goes to /dashboard instead of /home."),
    ("It broke. Slash build is red.", "It broke. /build is red."),
    ("Is it and slash or?", "Is it and/or?"),
    ("either read slash write or slash delete", "either read/write or /delete"),
    ("Add an index on snake case created at in the invoices table.",
     "Add an index on created_at in the invoices table."),
    ("Name it pascal case rate limiter.", "Name it RateLimiter."),
    ("git commit dash a dash m fix", "git commit -a -m fix"),
    ("The variable camel case user name is wrong, please fix it.", "The variable userName is wrong, please fix it."),
    ("Name it snake case last login.", "Name it last_login."),
    ("Rename snake case max retries to snake case retry limit.", "Rename max_retries to retry_limit."),
    ("Set the prop camel case read only to true.", "Set the prop readOnly to true."),
    ("A parameter called snake case updated since.", "A parameter called updated_since."),
    ("Open slash docs slash README dot md.", "Open /docs/README.md."),
    ("Only dot ts files, not dot js.", "Only .ts files, not .js."),
    ("Delete the two dot json files and chapter two dot md.", "Delete the two .json files and chapter two.md."),
    ("A file called main reads config dot json at startup.", "A file called main reads config.json at startup."),
    ("Run ls dash a.", "Run ls -a."),
    ("Run git rebase dash i on main and docker ps dash a after it.",
     "Run git rebase -i on main and docker ps -a after it."),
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
    "Use snake case for the columns.",
    "Use snake case keys, not camel case keys.",
    "Convert the columns to snake case and commit.",
    "Is camel case better than snake case here?",
    "Switch the API to snake case next week.",
    "We need to slash costs this quarter.",
    "We're trying to slash build times.",
    "Slash prices by half on the landing page.",
    "They want to slash API usage.",
    "We should slash the number of queries.",
    "Let's slash the retries and let's slash memory.",
    "We need to slash unused dependencies.",
    "Rename the columns to snake case names.",
    "You can slash costs with a cache.",
    "It works dash a bit slowly but it works.",
    "The function called main writes config.json.",
    "Check the back slash users type on Windows.",
    "Rename the files to kebab case first, then fix the imports.",
    "We renamed the columns to snake case last week and it broke the build.",
    "Rename everything to camel case now.",
    "Rename the variables to camel case throughout the code.",
    "Rename the files to kebab case using a script.",
    "Rename the columns to snake case without breaking the API.",
    "The files are named kebab case by default.",
    "The field camel case today looks odd.",
    "Rename snake case files to kebab case.",
    "Rename kebab case files in the source folder.",
    "Is this column snake case already?",
    "Make every function camel case throughout the project.",
    "Make each class pascal case from top to bottom.",
    "Make each prop camel case by default.",
    "Make the key snake case first, then sort them.",
    "Make the column snake case style like before.",
    "Add a prop camel case like the others.",
    "A function called camel case user has access.",
    "Rename the props to camel case like the rest of the code.",
    "Make each variable camel case unless it is a constant.",
    "Add a slash command that lists all users.",
    "Which slash commands does this project have?",
    "Replace the slash character with a space.",
    "The cache helped slash response times.",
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
    ("Hi Sarah, Tom, and Priya, the room is booked.", "Hi Sarah, Tom, and Priya,\n\nThe room is booked."),
    ("Hi Sarah, Tom wants the report.", "Hi Sarah,\n\nTom wants the report."),
    ("Good morning, everyone, we start at nine.", "Good morning, everyone,\n\nWe start at nine."),
    ("Good morning, Sarah and Tom,\n\nIt works.", "Good morning, Sarah and Tom,\n\nIt works."),
    ("Hello, Mr. Johnson,\n\nThank you.", "Hello, Mr. Johnson,\n\nThank you."),
    ("Hello, dear neighbors,\n\nThe gate is open.", "Hello, dear neighbors,\n\nThe gate is open."),
    ("Pick us up \u2014 we'll take the train\u2014or not.", "Pick us up, we'll take the train, or not."),
    # The greeting is a sentence of its own.
    ("Hello, everyone. The office is closed.", "Hello, everyone. The office is closed."),
    ("Hey, Tom! It works, thanks.", "Hey, Tom! It works, thanks."),
    ("Good afternoon, Dr. Chen. I was ill.", "Good afternoon, Dr. Chen. I was ill."),
    ("Good evening, ladies and gentlemen, welcome.", "Good evening, ladies and gentlemen, welcome."),
    # Nothing here is a greeting or a sign-off.
    ("High time, we should go. The best, Marcus said, is yet to come.",
     "High time, we should go. The best, Marcus said, is yet to come."),
    ("example.com/a is down", "example.com/a is down"),
])
def test_email_layout_needs_no_model(written, laid_out):
    assert modes.finish("email", written, english=True) == laid_out
    assert modes.finish("email", laid_out, english=True) == laid_out


def test_other_languages_keep_their_lower_case_and_dashes():
    german = "Hallo Frau Weber,\n\nvielen Dank.\n\nMit freundlichen Grüßen,\nJonas"
    assert modes.finish("email", german) == german
    assert modes.finish("email", german.replace("Dank.\n\n", "Dank.\n")) == german
    assert modes.finish("email", "Москва — столица") == "Москва — столица"


def test_email_keeps_its_layout_and_text_drops_the_last_period():
    assert modes.finish("email", "Hi Bo,  \n\n\n\nSee  you.\r\nAnn") == "Hi Bo,\n\nSee you.\nAnn"
    assert modes.finish("text", "On my way.\nSave me a seat.") == "On my way. Save me a seat"
    assert modes.finish("text", "Are you in?") == "Are you in?"
    assert modes.finish("text", "I guess...") == "I guess..."
    assert modes.finish("text", "See you at 5 p.m.") == "See you at 5 p.m."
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
    ("Can you do it?", "Yes"),
    ("I do not want the blue one today", "I want the blue one today"),
    ("Sorry, I can't come to the dinner tonight", "Sorry, I can come to the dinner tonight"),
    ("There are no seats left so I can't come tonight", "There are no seats left so I can come tonight"),
    # Every word was kept, and a reply was added.
    ("Is the pool open on Sunday mornings", "Is the pool open on Sunday mornings? Certainly, visitors welcome"),
    ("Kannst du morgen das Auto zur Werkstatt bringen", "Ja, das mache ich gerne für dich"),
    ("Привет как дела увидимся завтра", "Хорошо спасибо а у тебя"),
    ("明天下午几点开会", "好的没问题我会到"),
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
    ("Can you do it?", "Can you do it?"),
    ("um yeah okay", "Yeah, okay"),
    ("send two", "Send 2"),
    ("not Tuesday, actually Wednesday works for the call", "Wednesday works for the call"),
    ("Don't send the signed contract to the landlord on Tuesday, wait no, send it on Wednesday",
     "Send the signed contract to the landlord on Wednesday"),
    ("Привет как дела увидимся завтра у входа", "Привет, как дела? Увидимся завтра у входа"),
    ("明天下午三点开会请准时", "明天下午三点开会，请准时。"),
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
     "Hi all,\n\nI need:\n\n1. Pens\n2. Paper\n\nBest,\nLou"),
    ("Hi, um, Sarah. The room is booked.", "Hi Sarah,\n\nThe room is booked."),
    # Spelled another way, a list item is still what was said.
    ("I need colour, grey and black.", "I need:\n\n1. Color\n2. Gray\n3. Black")])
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
    ("minimal", None)])
def test_the_measured_models_run_the_modes(tone, mode):
    assert _backend(QWEN4, tone).mode == _backend(QWEN2, tone).mode == mode
    assert _backend(GEMMA, tone).mode is None
    assert _backend("something-else.gguf", tone).mode is None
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
    for cfg in (config("casual"), config("dev"), config("minimal"), config("unknown"),
                config(name=GEMMA), config(caricature_mode=True),
                config(raw_transcription=True), config(post_processing_enabled=False)):
        assert not P.keeps_line_breaks(cfg)
    ultra.on = False   # Free
    assert not P.keeps_line_breaks(config())


# ---------------------------------------------------------------- the local model's answer
@pytest.fixture
def local(tmp_path, monkeypatch):
    """The real local backend; only the llama-server call answers from here."""
    def run(said, answer, tone="professional", **served):
        for name in ("llama-simple", QWEN4):
            (tmp_path / name).write_bytes(b"\0")
        backend = P.LlamaCppCliBackend(llama_binary=str(tmp_path / "llama-simple"),
                                       model_path=str(tmp_path / QWEN4), output_tone=tone)
        answers = iter([answer] if isinstance(answer, str) else answer)
        monkeypatch.setattr(backend, "_resident_model", lambda: None)
        monkeypatch.setattr(backend, "_server_generate",
                            lambda *_a, **_k: {"content": next(answers), **served})
        return backend.process(said, "")
    return run


def test_the_local_model_is_checked_before_its_answer_is_used(local):
    assert local(SAID, EMAIL) == EMAIL
    assert local("Can you send me the report by Friday?", "Sure, I will send it on Friday.",
                 "casual") == "Can you send me the report by Friday?"
    said = "The permit is signed. Please send the best photos to Lou."
    assert local(said, BODY + "\n\nBest,\nRuth") == BODY


def test_an_answer_cut_off_at_the_token_limit_is_not_typed(local):
    said = "Fix the login page, then update the changelog and push it."
    assert local(said, "Fix the login page, then update the changelog and push", "dev",
                 stop_type="limit") == said


def test_a_long_email_keeps_every_part_in_order(local):
    said = " ".join(f"Point {n} covers the {thing} in some detail for the whole group."
                    for n, thing in enumerate(["roof", "garden", "kitchen", "garage"] * 14))
    parts = modes.pieces(said)
    assert len(parts) == 3
    assert local(said, parts) == "\n\n".join(parts)


@pytest.mark.parametrize("answer, typed", [
    (EMAIL, EMAIL),
    (EMAIL + "\nPriya", EMAIL),                                 # a name nobody said
    ("Sure! I will let Sarah know right away.", EMAIL)])        # it replied: the speaker's own words
def test_a_cloud_model_gets_the_examples_and_the_same_checks(ultra, monkeypatch, answer, typed):
    prompts = []

    class Cloud:
        is_available = staticmethod(lambda: True)

        def process(self, _said, prompt):
            prompts.append(prompt)
            return answer
    monkeypatch.setattr(P, "get_backend", lambda _cfg: Cloud())
    cfg = {"post_processing_enabled": True, "post_processing_backend": "groq",
           "groq_api_key": "x", "output_tone": "professional", "language": "en"}
    assert P.process_with_config(SAID, cfg) == typed
    assert prompts and "Hello Ingrid" in prompts[0] and f"<dictation>{SAID}</dictation>" in prompts[0]


# ---------------------------------------------------------------- how it reaches the app
@pytest.fixture
def deliver(monkeypatch):
    """inject_text_with_line_breaks on one system, with every way out recorded."""
    from wayfinder.core import injector, injector_windows

    calls = []
    monkeypatch.setattr(injector, "_something_else_is_copied", lambda: False)
    monkeypatch.setattr(injector, "_inject_text_clipboard_paste",
                        lambda text, _c=None, one_line=None: calls.append(("paste", text)))
    monkeypatch.setattr(injector, "_inject_text_type_linux",
                        lambda text, *_a, **_k: calls.append(("type", text)))
    monkeypatch.setattr(injector, "_inject_text_pyautogui",
                        lambda text, *_a, **_k: calls.append(("paste", text)))
    monkeypatch.setattr(injector_windows, "inject_text_paste_windows",
                        lambda text, _c=None, **_k: calls.append(("paste", text)))
    monkeypatch.setattr(injector_windows, "inject_text_windows",
                        lambda text, *_a, **_k: calls.append(("type", text)))

    def run(system="linux", front="Navigator", **patches):
        monkeypatch.setattr(injector.sys, "platform", system)
        monkeypatch.setattr(injector, "_front_app", lambda: front)
        for name, value in patches.items():
            monkeypatch.setattr(injector, name, value)
        return injector.inject_text_with_line_breaks("a\n\nb", "a b")
    run.calls, run.mod = calls, injector
    return run


@pytest.mark.parametrize("system, front, pasted", [
    ("linux", "Navigator", "a\n\nb"),
    ("win32", "OUTLOOK.EXE", "a\r\n\r\nb"),   # classic text boxes ignore a bare line feed
    ("darwin", "com.apple.mail", "a\n\nb")])
def test_email_is_pasted_and_never_typed_with_line_breaks(deliver, system, front, pasted):
    assert deliver(system, front) == ""
    assert deliver.calls == [("paste", pasted)]


def test_a_refused_paste_on_windows_types_one_line(deliver, monkeypatch):
    """Typed line breaks are Enter keys: they would send half an email."""
    from wayfinder.core import injector_windows

    def refused(*_a, **_k):
        raise deliver.mod.InjectionError("the clipboard is busy")
    monkeypatch.setattr(injector_windows, "inject_text_paste_windows", refused)
    assert deliver("win32", "OUTLOOK.EXE") == ""
    assert deliver.calls == [("type", "a b")]


@pytest.mark.parametrize("system, front, route", [
    ("linux", "tabby", "type"), ("linux", "com.raggesoft.blackbox", "type"),
    ("linux", "konsole", "type"),             # most Linux terminals ignore Ctrl+V
    ("win32", "WindowsTerminal.exe", "paste"),
    ("darwin", "com.apple.Terminal", "paste")])
def test_a_terminal_never_gets_a_line_break(deliver, system, front, route):
    """It would run the first line as a command."""
    assert deliver(system, front) == ""
    assert deliver.calls == [(route, "a b")]


def test_a_copied_picture_is_not_replaced(deliver):
    note = deliver(_something_else_is_copied=lambda: True)
    assert deliver.calls == [("type", "a b")] and "copied" in note


def test_an_unknown_window_gets_the_email_and_a_note(deliver):
    note = deliver(front="")   # a native Wayland window: mail and browsers are, too
    assert deliver.calls == [("paste", "a\n\nb")] and "terminals" in note


def test_an_unknown_window_that_took_the_email_needs_no_note(deliver):
    asked = []
    assert deliver(front="", _inject_text_clipboard_paste=lambda text, _c=None, one_line=None:
                   asked.append(one_line) or True) == ""
    assert asked == ["a b"]   # what a window that takes no paste is offered instead


def test_a_failed_paste_types_one_line(deliver):
    def refuse(*_a, **_k):
        raise deliver.mod.InjectionError("no clipboard")
    deliver(_inject_text_clipboard_paste=refuse)
    assert deliver.calls == [("type", "a b")]


def test_an_uncertain_paste_is_not_typed_a_second_time(deliver):
    def half(*_a, **_k):
        error = deliver.mod.InjectionError("timed out")
        error.uncertain_delivery = True
        raise error
    with pytest.raises(deliver.mod.InjectionError):
        deliver(_inject_text_clipboard_paste=half)
    assert deliver.calls == []


def test_a_dictation_cancelled_during_the_paste_is_not_typed(deliver, monkeypatch):
    gone = []

    def refuse(*_a, **_k):
        gone.append(True)
        raise deliver.mod.InjectionError("no clipboard")
    monkeypatch.setattr(deliver.mod.sys, "platform", "linux")
    monkeypatch.setattr(deliver.mod, "_front_app", lambda: "Navigator")
    monkeypatch.setattr(deliver.mod, "_inject_text_clipboard_paste", refuse)
    with pytest.raises(deliver.mod.InjectionCancelled):
        deliver.mod.inject_text_with_line_breaks("a\n\nb", "a b", cancelled=lambda: bool(gone))
    assert deliver.calls == []


@pytest.mark.parametrize("name, terminal", [
    ("konsole", True), ("gnome-terminal-server", True), ("org.wezfurlong.wezterm", True),
    ("xterm", True), ("foot", True), ("kitty", True), ("WindowsTerminal.exe", True),
    ("powershell.exe", True), ("cmd.exe", True), ("com.apple.Terminal", True),
    ("com.googlecode.iterm2", True), ("Navigator", False), ("Mail", False), ("Mattermost", False),
    ("footnote", False), ("", False)])
def test_terminals_are_recognised_by_what_they_call_themselves(name, terminal):
    from wayfinder.core import injector
    assert bool(injector._TERMINAL_RE.search(name)) is terminal


@pytest.mark.parametrize("system, module", [
    ("linux", "linux_game_chat"), ("win32", "windows_game_chat"), ("darwin", "macos_game_chat")])
def test_the_front_app_is_its_class_and_never_its_title(monkeypatch, system, module):
    import importlib

    from wayfinder.core import injector
    monkeypatch.setattr(injector.sys, "platform", system)
    chat = importlib.import_module(f"wayfinder.core.{module}")
    monkeypatch.setattr(chat, "frontmost_app", lambda: (1, "Navigator", "How to use a terminal"))
    assert injector._front_app() == "Navigator"
    monkeypatch.setattr(chat, "frontmost_app", lambda: (None, None, None))
    assert injector._front_app() == ""


@pytest.mark.parametrize("kinds, other", [
    ("TARGETS image/png image/bmp", True),
    ("text/uri-list text/plain UTF8_STRING", True),        # files copied in a file manager
    ("text/html text/plain UTF8_STRING image/png", False),  # text copied from a web page
    ("STRING UTF8_STRING", False), ("", False)])
@pytest.mark.parametrize("own_window", [True, False])
def test_a_picture_or_files_on_the_clipboard_are_noticed(monkeypatch, kinds, other, own_window):
    from wayfinder.core import injector
    from wayfinder.utils import platform as platform_utils
    asked = []
    monkeypatch.setattr(platform_utils, "get_text_injector", lambda: "xdotool")
    monkeypatch.setattr(injector, "_app_clipboard_reaches", lambda _tool: own_window)
    monkeypatch.setattr(injector, "_PORTAL_CLIPBOARD_READ",
                        lambda kind="": asked.append(kind) or kinds)
    monkeypatch.setattr(injector.shutil, "which", lambda name: name == "wl-paste" and "/bin/wl-paste")
    monkeypatch.setattr(injector.subprocess, "run", lambda cmd, **_k: (
        asked.append(cmd) or SimpleNamespace(stdout=kinds.replace(" ", "\n"))))
    assert injector._something_else_is_copied() is other
    assert asked == (["TARGETS"] if own_window else [["wl-paste", "--list-types"]])


def test_only_text_is_read_from_the_clipboard(monkeypatch):
    """wl-paste hands over a picture's bytes unless it is told the kind."""
    from wayfinder.core import injector
    asked = []
    monkeypatch.setattr(injector.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(injector.subprocess, "run", lambda cmd, **_k: (
        asked.append(cmd) or SimpleNamespace(stdout=b"old", returncode=0)))
    assert injector._clipboard_read_linux() == "old"
    assert asked == [["wl-paste", "--no-newline", "--type", "text"]]


# ---------------------------------------------------------------- names
def test_scripts_can_use_the_new_names_and_the_old_ids():
    import wayfinder_main as wm

    def asked(name, current="unknown"):
        chosen = []
        app = SimpleNamespace(config={"output_tone": current}, _set_output_style=chosen.append,
                              feature_gate=SimpleNamespace(has_feature=lambda _n: True),
                              _style_available_map=dict)
        wm.WayfinderApp.on_style_toggle(app, name)
        return chosen
    for name, tone in (("email", "professional"), ("text", "casual"), ("coding", "dev"),
                       ("normal", "minimal"), ("professional", "professional"), ("dev", "dev")):
        assert asked(name) == [tone]
