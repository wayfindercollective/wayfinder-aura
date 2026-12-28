"""Styles that can't work with the current cleanup setup are unavailable, with
a reason - and are never run (they fall back to Normal)."""
from __future__ import annotations

import pytest

from wayfinder.core import postprocessor as P


@pytest.fixture
def model(tmp_path):
    def make(name):
        path = tmp_path / name
        path.write_bytes(b"\0")
        return str(path)
    return make


def _cfg(model_path, **kw):
    cfg = {"post_processing_enabled": True, "post_processing_backend": "llama_cpp",
           "llama_cpp_model_path": model_path}
    cfg.update(kw)
    return cfg


def test_normal_is_always_available(tmp_path):
    table = P.style_availability({"post_processing_enabled": False})
    assert table["minimal"] == (True, None)


def test_styles_need_cleanup_turned_on(model):
    table = P.style_availability(_cfg(model("google_gemma-3-1b-it-Q4_K_M.gguf"),
                                      post_processing_enabled=False))
    ok, reason = table["professional"]
    assert ok is False and "Turn on Post-Processing" in reason


def test_styles_need_a_cleanup_model_on_disk(tmp_path):
    table = P.style_availability(_cfg(str(tmp_path / "missing.gguf")))
    ok, reason = table["casual"]
    assert ok is False and "Download a cleanup model" in reason


def test_graded_failures_are_unavailable(model, monkeypatch):
    monkeypatch.setitem(P.STYLE_SUPPORT, "tinytest", {
        "name": "Tiny Test", "unsupported": ("professional",), "better": "Gemma 3 1B"})
    table = P.style_availability(_cfg(model("tinytest-1b.gguf")))
    ok, reason = table["professional"]
    assert ok is False and reason == "Tiny Test can't do Email reliably — try Gemma 3 1B."
    assert table["casual"] == (True, None)


def test_effective_style_falls_back_to_normal(model, monkeypatch):
    small = model("Llama-3.2-1B-Instruct-Q4_K_M.gguf")
    assert P.effective_style(_cfg(small, output_tone="dev")) == ("dev", None)
    monkeypatch.setitem(P.STYLE_SUPPORT, "llama-3.2-1b", {
        "name": "Llama 3.2 1B", "unsupported": ("dev",)})
    tone, note = P.effective_style(_cfg(small, output_tone="dev"))
    assert tone == "minimal" and "can't do Coding" in note


def test_gemma_3_1b_only_does_normal(model):
    table = P.style_availability(_cfg(model("google_gemma-3-1b-it-Q4_K_M.gguf")))
    assert table["minimal"] == (True, None)
    for tone in ("professional", "casual", "dev"):
        ok, reason = table[tone]
        assert ok is False and "try Qwen3 4B" in reason


def test_qwen35_2b_does_every_style(model):
    table = P.style_availability(_cfg(model("Qwen3.5-2B-Q4_K_M.gguf")))
    assert table == dict.fromkeys(("minimal", "professional", "casual", "dev"), (True, None))


def test_qwen3_4b_offers_every_style(model):
    table = P.style_availability(_cfg(model("Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf")))
    assert table == dict.fromkeys(P.STYLE_IDS, (True, None))


def test_missing_model_is_a_ui_hint_not_a_runtime_fallback(tmp_path):
    cfg = _cfg(str(tmp_path / "Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf"), output_tone="dev")
    assert P.style_availability(cfg)["dev"][0] is False
    assert P.effective_style(cfg) == ("dev", None)


def test_cleanup_runs_the_effective_style(model, monkeypatch):
    import wayfinder.license as lic
    from types import SimpleNamespace

    monkeypatch.setattr(lic, "get_feature_gate",
                        lambda *a, **k: SimpleNamespace(is_premium=True, has_feature=lambda f: True))
    seen = {}

    class _Backend:
        def process(self, text):
            return text

    def fake_get_backend(cfg):
        seen["tone"] = cfg.get("output_tone")
        return _Backend()

    monkeypatch.setattr(P, "get_backend", fake_get_backend)
    for name, runs in (("Llama-3.2-1B-Instruct-Q4_K_M.gguf", "professional"),
                       ("google_gemma-3-1b-it-Q4_K_M.gguf", "minimal")):
        cfg = _cfg(model(name), output_tone="professional", normal_llm_cleanup=True)
        P.process_with_config("please send the quarterly report to the whole team today", cfg)
        assert seen == {"tone": runs}
