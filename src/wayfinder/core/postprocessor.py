"""
Post-processing module for Wayfinder Aura.
Cleans up transcription output using LLM backends (local or cloud).
Supports llama-cpp-python for local inference and Anthropic Claude for cloud.
"""

import gc
import os
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional, Dict, Any

from wayfinder.core import modes
from wayfinder.core.transcriber import (
    RequestAbandoned, _dictation_cancelled, _retired_dictation, dictating_english,
)
from wayfinder.utils.child_supervisor import (
    HelperNotStarted, HelpersClosed, helper_budget_shortened, helper_elapsed, run_tracked,
)
from wayfinder.utils.hostexec import bundle_binary_env
from wayfinder.utils.platform import (
    get_user_llm_models_dir,
    is_wayfinder_flatpak_env,
    subprocess_no_window_kwargs,
)

# Hide the child console window on Windows (empty on POSIX); splatted into each
# llama subprocess spawn so no stray terminal appears.
_NO_WINDOW = subprocess_no_window_kwargs()

def _check_dictation() -> None:
    """A cleanup for a dictation the app retired starts, restarts, retries and
    counts nothing: its text is discarded, and a restart could stop the server
    the next dictation is using (Sol mac r8)."""
    if _retired_dictation():
        raise RequestAbandoned("dictation abandoned")



class PostProcessingError(Exception):
    """Raised when post-processing fails."""
    pass


# =============================================================================
# Simplified Style System (5 Presets)
# =============================================================================
#
# The new system has 5 presets that cycle via hotkey:
#   1. Minimal - Universal cleanup, just removes um/uh/ah (no style applied)
#   2. Email (id: professional) - greeting, paragraphs, lists, sign-off
#   3. Text (id: casual) - short, casual, no final period
#   4. Coding (id: dev) - file names, flags and identifiers as typed
#   5. Personal - Clean + user's learned speech patterns
#
# Each styled preset (2-5) has two intensities:
#   - Standard: Cleans up speech, applies style lightly, KEEPS user's words
#   - Strong: Full transformation, may restructure sentences
#
# "Minimal" is always the same - just filler sound removal.

# =============================================================================
# Tone Guidance (Style-specific instructions for the LLM)
# =============================================================================

TONE_GUIDANCE: Dict[str, Dict[str, str]] = {
    "minimal": {
        # Minimal is the same regardless of intensity - just cleanup
        "standard": "Keep the exact phrasing and sentence structure. Only fix obvious transcription errors.",
        "strong": "Keep the exact phrasing and sentence structure. Only fix obvious transcription errors.",
        "caricature": "Add [nervous laughter], [ummmm], [clears throat] throughout. Make it sound anxious and hesitant.",
    },
    "professional": {
        "standard": "Keep the speaker's words and order. Tighten punctuation and capitalization only. Do not restructure.",
        # "email style" made 3B models invent subject lines/greetings/sign-offs
        # (3x expansion, killed by the fabrication guard -> no output at all).
        "strong": "Professional business tone. Clear, polite, direct. Remove casual filler. Do not add greetings, sign-offs, or new information.",
        "caricature": "Corporate buzzwords overload. Use: synergy, leverage, circle back, low-hanging fruit. End with 'Thoughts? 👇'",
    },
    "casual": {
        "standard": "Keep the speaker's words and order. Relaxed and human, like a calm text. Lowercase is fine. Do not rewrite.",
        "strong": "Friendly text message. Light slang okay (gonna, wanna). Gender-neutral (no 'man', 'bro', 'dude'). Relaxed tone.",
        "caricature": "Extreme Gen-Z slang. Use: fr fr, no cap, lowkey, slay, 💀😭. All lowercase. Be dramatic and funny.",
    },
    "dev": {
        # Imperative phrasing (mirrors professional) so a 1B model cleans instead of
        # echoing the guide — the old "Developer context." fragment made Gemma repeat
        # the instructions, which the echo-guard rejected, leaving dev with no output.
        "standard": "Keep the speaker's words and order. Keep all code, git, and technical terms exactly as spoken. Tighten punctuation and capitalization only. Do not restructure.",
        "strong": "Keep the speaker's voice and keep all code, git, and technical terms exactly. Tighten the wording for a Slack message or code comment. Do not reorder or add ideas.",
        # Melodrama, not tag-spam: telling the model to "sprinkle [CRITICAL]
        # prefixes" made it wrap individual WORDS in tags (unreadable garbage).
        "caricature": "Melodramatic developer crisis mode. Everything is a PRODUCTION INCIDENT, even trivial things. Panic about edge cases. End with 'my career depends on this 🙏'",
    },
    "personal": {
        # Personal style uses voice profile - these are fallbacks when no profile exists
        "standard": "",
        "strong": "Lightly polish while keeping the user's natural voice.",
        # "Add extra filler words" made greedy models insert 'um' between EVERY
        # word — steer toward a theatrical impression instead of filler-spam.
        "caricature": "Do a loving parody of the speaker: exaggerate their word choices and pet phrases into a theatrical monologue. Make it a funny impression.",
    },
}

# =============================================================================
# Formatting Rules (Punctuation & Structure)
# =============================================================================

FORMATTING_RULES: Dict[str, Dict[str, str]] = {
    "minimal": {
        "standard": "Keep natural punctuation exactly as transcribed.",
        "strong": "Keep natural punctuation exactly as transcribed.",
        # "constantly" made greedy models annotate every single word — between
        # phrases reads as comedy instead of noise.
        "caricature": "Use... dramatic ellipses... Add a bracketed annotation between phrases (not between every word): [clears throat], [nervous laughter], [dies inside], [sweating].",
    },
    "professional": {
        "standard": "Use proper capitalization and punctuation. Replace informal slang and casual praise with neutral professional wording, e.g. \"oh thats tight bro\" -> \"Oh, very cool brother.\" Replacing slang takes priority over keeping the exact words. Keep sentence order.",
        "strong": "Use proper punctuation. Structure with clear paragraphs if needed.",
        # Inline comedy only — injection flattens newlines, so bullet lists and
        # section headers would collapse into run-on mush. No [Name] placeholders
        # either: small models type them literally (or invent a name).
        "caricature": "Use EXCESSIVE CAPS for EMPHASIS on KEY BUSINESS TERMS. Everything is mission-critical and value-added. Sign off with an over-the-top title like 'Best, A Certified Thought Leader | Disruptor | Coffee Enthusiast ☕'.",
    },
    "casual": {
        "standard": "Relaxed punctuation, lowercase is fine, periods optional. Do not add heavy punctuation.",
        "strong": "No periods. Text message style. Lowercase is fine. Only use ? when asking.",
        "caricature": "all lowercase always. no periods ever. excessive question marks??? multiple exclamation marks!!! add emojis constantly 💀😭🔥✨ break up sentences for dramatic. effect. like. this.",
    },
    "dev": {
        "standard": "Light punctuation. Keep technical terms exactly.",
        "strong": "Use clear punctuation. Preserve all technical terminology. Only add structure (bullets, code blocks) if the user clearly listed items.",
        # Inline comedy only (see professional note above): no XML blocks, numbered
        # steps, or ## sections — they'd be flattened to one line at injection.
        # Sentence-level drama, not per-word tags (see tone-guide note).
        "caricature": "Start with [CRITICAL]. Use CAPS for TECHNICAL TERMS. Mention that it works on my machine.",
    },
    "personal": {
        "standard": "Match the user's typical punctuation habits.",
        "strong": "Clean punctuation while keeping the user's style.",
        # "constantly"/",,, excessive" degenerated into a comma after EVERY word —
        # a hard cap is the only phrasing greedy small models actually follow.
        "caricature": "At most one 'um' or 'like' per sentence. Trail off with dramatic ellipses... Add theatrical asides in parentheses (you know how it is).",
    },
}

# =============================================================================
# Filler Word Rules (What to remove)
# =============================================================================

FILLER_RULES: Dict[str, Dict[str, str]] = {
    "minimal": {
        "standard": "Remove ONLY filler sounds: um, uh, ah, er. Keep everything else including 'like', 'you know', 'basically'.",
        "strong": "Remove ONLY filler sounds: um, uh, ah, er. Keep everything else including 'like', 'you know', 'basically'.",
        "caricature": "Keep ALL filler words and ADD MORE for comedic effect. Exaggerate hesitation and verbal tics.",
    },
    "professional": {
        "standard": "Remove filler sounds (um, uh, ah). Keep the speaker's sentence structure.",
        "strong": "Remove all filler words: um, uh, ah, like, you know, basically, actually, I mean, so, well.",
        "caricature": "Keep ALL filler words and ADD MORE for comedic effect. Exaggerate hesitation and verbal tics.",
    },
    "casual": {
        "standard": "Remove filler sounds (um, uh, ah). Keep casual words like 'like' and 'you know' — they sound natural.",
        "strong": "Remove filler words: um, uh, ah, like, you know. Keep the user's sentence structure.",
        "caricature": "Keep ALL filler words and ADD MORE for comedic effect. Exaggerate hesitation and verbal tics.",
    },
    "dev": {
        "standard": "Remove um, uh, ah. Keep 'so', 'basically', 'actually'.",
        "strong": "Remove filler sounds: um, uh, ah. Remove 'like' and 'you know' if used as filler, but keep 'so', 'basically', 'actually'.",
        "caricature": "Keep ALL filler words and ADD MORE for comedic effect. Exaggerate hesitation and verbal tics.",
    },
    "personal": {
        "standard": "Remove filler words: um, uh, ah, like, you know. Keep the user's sentence structure.",
        "strong": "Remove all filler words: um, uh, ah, like, you know, basically, actually, I mean, so, well.",
        "caricature": "Keep ALL filler words and ADD MORE for comedic effect. Exaggerate hesitation and verbal tics.",
    },
}


# =============================================================================
# Model Compatibility System
# =============================================================================
# Defines model tiers and known issues to provide better UX

# Model size tiers based on parameter count
MODEL_TIERS = {
    "tiny": {  # < 500M params
        "description": "Very small models, limited instruction following",
        "max_intensity": "light",  # Recommend light intensity max
        "smart_formatting": False,  # Disable smart formatting
        "patterns": ["360m", "135m", "tiny", "0.5b"],
    },
    "small": {  # 500M - 2B params
        "description": "Small models, good for basic cleanup",
        "max_intensity": "standard",
        "smart_formatting": True,  # Works but may have quirks
        "patterns": ["1b", "1.5b", "2b", "small", "mini"],
    },
    "standard": {  # 2B - 7B params
        "description": "Standard models, full capability",
        "max_intensity": "strong",
        "smart_formatting": True,
        "patterns": ["3b", "4b", "7b", "8b", "medium"],
    },
    "large": {  # 7B+ params AND all cloud API models
        "description": "Large models, best quality",
        "max_intensity": "strong",
        "smart_formatting": True,
        # Cloud API models: gpt-4, gpt-4o, o1, o3, claude, grok, gemini, deepseek, mistral (API)
        "patterns": ["13b", "14b", "32b", "70b", "large", "gpt-4", "gpt-4o", "o1-", "o3-", 
                     "claude", "grok", "gemini", "deepseek", "mistral-large", "mistral-medium"],
    },
}

# Cloud backend identifiers - these always use large/capable models
CLOUD_BACKENDS = {"openai", "anthropic", "groq"}

# Known model-specific issues
MODEL_QUIRKS: Dict[str, Dict[str, Any]] = {
    "llama3.2:1b": {
        "issues": ["safety_filter_email", "hallucination_prone"],
        "workaround": "Prone to hallucination - generates unrelated content. Use qwen3.5:2b instead.",
        "avoid_words": ["email"],  # These words trigger false-positive safety
        "hallucination_threshold": 0.5,  # Stricter threshold for this model
    },
    "llama3.2:3b": {
        "issues": ["safety_filter_email"],
        "workaround": "Disable smart_formatting for professional/dev modes",
        "avoid_words": ["email"],
        "tier_override": "standard",
        "best_for": ["standard", "strong"],
    },
    "smollm2:360m": {
        "issues": ["weak_instruction_following", "hallucination_prone"],
        "workaround": "Use simplified prompts only. Very prone to hallucination.",
        "tier_override": "tiny",
        "hallucination_threshold": 0.6,  # Very strict for tiny models
    },
    "smollm2:1.7b": {
        "issues": ["hallucination_prone"],
        "workaround": "May hallucinate on longer inputs. Consider qwen3.5:2b for better results.",
        "hallucination_threshold": 0.45,
    },
    "phi3:mini": {
        "issues": ["rewrites_standard_mode"],
        "workaround": "Ignores 'keep exact words' in standard mode - rewrites sentences. For strong/caricature, qwen3:4b is the better pick; for standard, use qwen3.5:2b.",
        "tier_override": "standard",  # phi3:mini is 3.8B params, supports strong/caricature
        "best_for": ["strong", "caricature"],  # Not good for standard mode
        "avoid_for": ["standard"],  # Will rewrite even with simple prompts
    },
    "qwen3:4b": {
        # Qwen3-4B-Instruct-2507 — non-thinking refresh, best instruction
        # follower at 4B (2026-07 research pass). Replaces Phi-3 Mini as the
        # recommended strong/caricature model.
        "issues": [],
        "tier_override": "standard",
        "best_for": ["standard", "strong", "caricature"],
        "recommended": True,
    },
    "qwen2.5:1.5b": {
        "issues": [],  # Excellent - follows instructions well
        "tier_override": "small",
        "best_for": ["standard", "strong"],  # Great for both modes
    },
    "qwen3.5:2b": {
        "issues": [],  # Improved instruction following over Qwen 2.5
        "tier_override": "small",
        "best_for": ["standard", "strong"],
        # Not recommended: echoed its input in the 2026-09-24 matrix.
    },
}


def _normalize_model_name(name: str) -> str:
    """Collapse a model identifier for pattern matching.

    Quirk keys use ollama-style names ("phi3:mini") while llama.cpp configs carry
    GGUF file stems ("Phi-3-mini-4k-instruct-q4") — without normalization the two
    never match, so e.g. Phi-3-mini lost its tier_override and fell through to the
    "mini" pattern (tier "small"), silently disabling strong/caricature on the one
    catalog model that supports them. Stripping separators makes both forms match.
    """
    import re as _re
    return _re.sub(r"[-_.:\s]", "", name.lower())


def detect_model_tier(model_name: str, backend: str = "") -> str:
    """
    Detect the capability tier of a model based on its name.
    
    Args:
        model_name: The model name/identifier
        backend: The backend type (llama_cpp, openai, anthropic). Cloud backends
                 are assumed to use large/capable models.
    
    Returns: "tiny", "small", "standard", or "large"
    """
    # Cloud backends (OpenAI, Anthropic, xAI Grok, etc.) always use capable models
    # Even "mini" variants like gpt-4o-mini are highly capable for text cleanup
    if backend in CLOUD_BACKENDS:
        return "large"

    # Match on the normalized name so ollama-style quirk keys ("phi3:mini") and
    # GGUF file stems ("Phi-3-mini-4k-instruct-q4") resolve to the same model.
    model_norm = _normalize_model_name(model_name)

    # Check for specific model overrides first
    for known_model, quirks in MODEL_QUIRKS.items():
        if _normalize_model_name(known_model) in model_norm:
            if "tier_override" in quirks:
                return quirks["tier_override"]

    # Check patterns in reverse order (largest first) to match correctly
    for tier in ["large", "standard", "small", "tiny"]:
        tier_info = MODEL_TIERS[tier]
        for pattern in tier_info["patterns"]:
            if _normalize_model_name(pattern) in model_norm:
                return tier

    # Default to small (conservative but capable)
    return "small"


FREE_CLEANUP_MODEL_FILENAMES = (
    "google_gemma-3-1b-it-Q4_K_M.gguf",
    "Qwen3.5-2B-Q4_K_M.gguf",
    "LFM2.5-1.2B-Instruct-Q4_K_M.gguf",
    "qwen2.5-1.5b-instruct-q4_k_m.gguf",
    "smollm2-360m-instruct-q8_0.gguf",
    "Llama-3.2-1B-Instruct-Q4_K_M.gguf",
)


def cleanup_model_allowed(
    model_ref: str,
    gate=None,
    requires_feature: str | None = None,
) -> bool:
    """Whether the current license may execute a local cleanup model.

    Catalog metadata is authoritative when available. At the backend boundary,
    where only a path remains, 3B+ capability tiers require the matching Ultra
    feature. Unknown custom models default to the small/free tier, while names
    that advertise 3B/4B/7B/etc. fail closed.
    """
    feature = requires_feature
    if not feature:
        tier = detect_model_tier(Path(str(model_ref or "")).stem)
        if tier in ("standard", "large"):
            feature = "large_cleanup_models"
    if not feature:
        return True
    try:
        if gate is None:
            from ..license import get_feature_gate

            gate = get_feature_gate()
        return bool(gate.has_feature(feature))
    except Exception:
        return False


def free_cleanup_model_fallback(model_ref: str, default_ref: str = "") -> str:
    """Choose a Free cleanup model beside the selected/default model.

    A concrete target is returned even when no file exists so setup can surface
    the missing Free asset instead of silently executing a paid model.
    """
    current = Path(os.path.expanduser(str(model_ref or "")))
    default = Path(os.path.expanduser(str(default_ref or "")))
    dirs: list[Path] = []
    for candidate in (current.parent, default.parent):
        if str(candidate) not in ("", ".") and candidate not in dirs:
            dirs.append(candidate)
    for directory in dirs:
        for filename in FREE_CLEANUP_MODEL_FILENAMES:
            candidate = directory / filename
            try:
                if candidate.exists():
                    return str(candidate)
            except OSError:
                continue
    if default_ref and detect_model_tier(default.stem) in ("tiny", "small"):
        return str(default)
    if dirs:
        directory = dirs[0]
    elif is_wayfinder_flatpak_env():
        # Flatpak: the persistent XDG_DATA_HOME download dir.
        directory = get_user_llm_models_dir(flatpak=True)
    else:
        # Unchanged outside the Flatpak (macOS and Windows included).
        directory = Path.home() / ".local/share/wayfinder-aura/llm-models"
    return str(directory / FREE_CLEANUP_MODEL_FILENAMES[0])


def get_model_quirks(model_name: str) -> Dict[str, Any]:
    """Get known issues/quirks for a specific model."""
    model_norm = _normalize_model_name(model_name)

    for known_model, quirks in MODEL_QUIRKS.items():
        if _normalize_model_name(known_model) in model_norm:
            return quirks

    return {"issues": [], "workaround": None}


# Known model parameter counts for accurate tier detection
MODEL_PARAM_COUNTS: Dict[str, Dict[str, Any]] = {
    # Llama models
    "llama3.2:1b": {"params": "1B", "tier": "small"},
    "llama3.2:3b": {"params": "3B", "tier": "standard"},
    "llama3.1:8b": {"params": "8B", "tier": "standard"},
    "llama3.1:70b": {"params": "70B", "tier": "large"},
    # Qwen 2.5 models
    "qwen2.5:0.5b": {"params": "500M", "tier": "tiny"},
    "qwen2.5:1.5b": {"params": "1.5B", "tier": "small"},
    "qwen2.5:3b": {"params": "3B", "tier": "standard"},
    "qwen2.5:7b": {"params": "7B", "tier": "standard"},
    "qwen2.5:14b": {"params": "14B", "tier": "large"},
    "qwen2.5:32b": {"params": "32B", "tier": "large"},
    # Qwen 3 models (2507 instruct refresh)
    "qwen3:4b": {"params": "4B", "tier": "standard"},
    # Qwen 3.5 models
    "qwen3.5:0.8b": {"params": "800M", "tier": "tiny"},
    "qwen3.5:2b": {"params": "2B", "tier": "small"},
    "qwen3.5:4b": {"params": "4B", "tier": "standard"},
    "qwen3.5:9b": {"params": "9B", "tier": "standard"},
    "qwen3.5:27b": {"params": "27B", "tier": "large"},
    # Phi models
    "phi3:mini": {"params": "3.8B", "tier": "standard"},
    "phi3:small": {"params": "7B", "tier": "standard"},
    "phi3:medium": {"params": "14B", "tier": "large"},
    # SmolLM models
    "smollm2:135m": {"params": "135M", "tier": "tiny"},
    "smollm2:360m": {"params": "360M", "tier": "tiny"},
    "smollm2:1.7b": {"params": "1.7B", "tier": "small"},
    # Gemma models
    "gemma2:2b": {"params": "2B", "tier": "small"},
    "gemma2:9b": {"params": "9B", "tier": "standard"},
    "gemma2:27b": {"params": "27B", "tier": "large"},
    # Mistral models
    "mistral:7b": {"params": "7B", "tier": "standard"},
    "mistral-nemo": {"params": "12B", "tier": "large"},
}


def analyze_model(model_name: str) -> Dict[str, Any]:
    """
    Analyze a specific model and return detailed compatibility information.
    
    Returns dict with:
        - model_name: str
        - params: str - parameter count if known
        - tier: str - detected tier
        - max_intensity: str - maximum supported intensity
        - supports_standard: bool
        - supports_strong: bool
        - supports_caricature: bool
        - quirks: list - any known issues
        - recommendation: str - usage recommendation
    """
    # Match on normalized names so ollama-style keys ("qwen3:4b") resolve
    # against GGUF file stems ("Qwen_Qwen3-4B-Instruct-2507-Q4_K_M") too.
    model_norm = _normalize_model_name(model_name)

    # Try to get known param count
    params = "Unknown"
    for known_model, info in MODEL_PARAM_COUNTS.items():
        known_norm = _normalize_model_name(known_model)
        if known_norm in model_norm or model_norm in known_norm:
            params = info["params"]
            break
    
    tier = detect_model_tier(model_name)
    tier_info = MODEL_TIERS[tier]
    max_intensity = tier_info["max_intensity"]
    quirks = get_model_quirks(model_name)
    
    # Determine capability flags
    intensity_order = ["light", "standard", "strong"]
    max_idx = intensity_order.index(max_intensity) if max_intensity in intensity_order else 0
    
    supports_standard = max_idx >= 1  # standard or higher
    supports_strong = max_idx >= 2    # strong only
    supports_caricature = max_idx >= 2  # caricature needs same as strong
    
    # Generate recommendation
    if tier == "tiny":
        recommendation = "Best for minimal cleanup only. Upgrade to 1B+ for styled output."
    elif tier == "small":
        recommendation = "Good for standard intensity. Upgrade to 3B+ for strong/caricature modes."
    elif tier == "standard":
        recommendation = "Full capability! Supports all modes including caricature."
    else:  # large
        recommendation = "Premium model - best quality for all modes."
    
    return {
        "model_name": model_name,
        "params": params,
        "tier": tier,
        "tier_description": tier_info["description"],
        "max_intensity": max_intensity,
        "supports_standard": supports_standard,
        "supports_strong": supports_strong,
        "supports_caricature": supports_caricature,
        "quirks": quirks.get("issues", []),
        "recommendation": recommendation,
    }


def analyze_all_models(model_list: list) -> Dict[str, Any]:
    """
    Analyze a list of models and return compatibility summary.
    
    Args:
        model_list: List of model names (e.g. GGUF filenames)
        
    Returns dict with:
        - models: list of individual model analyses
        - caricature_capable: list of models that support caricature
        - strong_capable: list of models that support strong mode
        - recommended_for_caricature: str - best model for caricature from available
        - summary: str - human-readable summary
    """
    analyses = [analyze_model(model) for model in model_list]
    
    caricature_capable = [a["model_name"] for a in analyses if a["supports_caricature"]]
    strong_capable = [a["model_name"] for a in analyses if a["supports_strong"]]
    standard_capable = [a["model_name"] for a in analyses if a["supports_standard"]]
    
    # Find best model for caricature (prefer larger tiers)
    tier_priority = {"large": 0, "standard": 1, "small": 2, "tiny": 3}
    sorted_for_caricature = sorted(
        [a for a in analyses if a["supports_caricature"]],
        key=lambda x: tier_priority.get(x["tier"], 4)
    )
    recommended = sorted_for_caricature[0]["model_name"] if sorted_for_caricature else None
    
    # Generate summary
    if caricature_capable:
        summary = f"✅ {len(caricature_capable)} model(s) support caricature mode: {', '.join(caricature_capable)}"
    elif strong_capable:
        summary = f"⚠️ No models support caricature. {len(strong_capable)} model(s) support strong mode."
    elif standard_capable:
        summary = f"⚠️ Your models only support standard intensity. Install a 3B+ model for caricature."
    else:
        summary = "⚠️ Your models are very small. Consider installing larger models."
    
    return {
        "models": analyses,
        "caricature_capable": caricature_capable,
        "strong_capable": strong_capable,
        "standard_capable": standard_capable,
        "recommended_for_caricature": recommended,
        "summary": summary,
    }


def get_model_compatibility(model_name: str, tone: str, intensity: str, smart_formatting: bool, backend: str = "") -> Dict[str, Any]:
    """
    Check model compatibility with current settings and return recommendations.
    
    Args:
        model_name: The model name/identifier
        tone: Output tone (minimal, professional, casual, dev, personal)
        intensity: Intensity level (standard, strong, caricature)
        smart_formatting: Whether smart formatting is enabled
        backend: The backend type (llama_cpp, openai, anthropic)
    
    Returns dict with:
        - compatible: bool - whether settings are fully compatible
        - warnings: list[str] - any warnings to show user
        - recommendations: list[str] - suggested changes
        - auto_adjustments: dict - automatic adjustments to apply
        - upgrade_suggestion: dict - specific model upgrade recommendation
    """
    tier = detect_model_tier(model_name, backend=backend)
    tier_info = MODEL_TIERS[tier]
    quirks = get_model_quirks(model_name)
    
    result = {
        "compatible": True,
        "tier": tier,
        "warnings": [],
        "recommendations": [],
        "auto_adjustments": {},
        "upgrade_suggestion": None,
    }
    
    # Check intensity vs tier capability
    # caricature requires the same tier as strong (3B+ "standard" tier)
    intensity_order = ["light", "standard", "strong", "caricature"]
    max_intensity = tier_info["max_intensity"]
    # Map caricature to strong for comparison since they need same tier
    effective_intensity = "strong" if intensity == "caricature" else intensity
    if intensity_order.index(effective_intensity) > intensity_order.index(max_intensity):
        result["compatible"] = False
        result["warnings"].append(
            f"⚠️ {model_name} may struggle with '{intensity}' intensity. "
            f"Recommended max: '{max_intensity}'"
        )
        result["recommendations"].append(f"Consider using '{max_intensity}' intensity instead")
        result["auto_adjustments"]["intensity"] = max_intensity
        
        # Add specific upgrade suggestion
        result["upgrade_suggestion"] = get_upgrade_suggestion_for_intensity(intensity)
    
    # Check smart_formatting for tiny models
    if tier == "tiny" and smart_formatting:
        result["warnings"].append(
            f"⚠️ Smart formatting may not work well with small models like {model_name}"
        )
        result["auto_adjustments"]["smart_formatting"] = False
    
    # Check for model-specific quirks
    if "safety_filter_email" in quirks.get("issues", []):
        if smart_formatting and tone in ["professional", "dev"]:
            result["warnings"].append(
                f"⚠️ {model_name} may refuse '{tone}' mode due to safety filters. "
                "Disabling smart formatting automatically."
            )
            result["auto_adjustments"]["smart_formatting"] = False
    
    if "weak_instruction_following" in quirks.get("issues", []):
        result["warnings"].append(
            f"💡 {model_name} has limited capability. Results may vary."
        )
        result["recommendations"].append("Consider upgrading to a 1B+ model for better results")
    
    return result


def get_upgrade_suggestion_for_intensity(intensity: str) -> Dict[str, Any]:
    """
    Get specific model upgrade suggestions based on desired intensity.
    
    Returns dict with:
        - min_params: str - minimum parameter count
        - recommended_models: list - specific model recommendations
        - message: str - user-friendly message
    """
    if intensity == "caricature":
        return {
            "min_params": "3B+",
            "recommended_models": [
                {"name": "Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf", "type": "gguf", "description": "4B - best local pick for caricature (Ultra)"},
            ],
            "message": "Caricature mode requires 3B+ parameter models for creative text generation. "
                       "Qwen3 4B Instruct 2507 is the best local pick (Wayfinder Ultra) — or use a "
                       "Cloud AI backend (Ultra) for the best results.",
        }
    elif intensity == "strong":
        return {
            "min_params": "3B+",
            "recommended_models": [
                {"name": "Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf", "type": "gguf", "description": "4B - best for strong intensity (Ultra)"},
            ],
            "message": "Strong intensity works best with 3B+ parameter models. "
                       "Qwen3 4B Instruct 2507 is the best local pick (Wayfinder Ultra) — or use a "
                       "Cloud AI backend (Ultra) for the best results.",
        }
    elif intensity == "standard":
        # docs/EVAL-2026-09-24.md: only Qwen3 4B does the styles well; the 1-2B
        # models are greyed out for them (STYLE_SUPPORT).
        return {
            "min_params": "1B+",
            "recommended_models": [
                {"name": "Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf", "type": "gguf", "description": "4B - reliable in every style (Ultra)"},
                {"name": "google_gemma-3-1b-it-Q4_K_M.gguf", "type": "gguf", "description": "Fast; changed meaning in styles, Normal only"},
                {"name": "Qwen3.5-2B-Q4_K_M.gguf", "type": "gguf", "description": "Email, Coding and Text; no Personal or Strong"},
            ],
            "message": "Qwen3 4B (Ultra) does every style; Qwen 3.5 2B does Email, Coding and Text.",
        }
    else:  # light
        return {
            "min_params": "500M+",
            "recommended_models": [
                {"name": "google_gemma-3-1b-it-Q4_K_M.gguf", "type": "gguf", "description": "Fast and compact; Normal only"},
                {"name": "Qwen3.5-2B-Q4_K_M.gguf", "type": "gguf", "description": "Leaves text almost unchanged; Normal only"},
            ],
            "message": "Normal needs no model: it removes um/uh without one.",
        }


# Which styles each cleanup model handles reliably, from the speech x style
# matrix (scripts/eval_matrix.py; grades A/B = offered, C/F = greyed out).
# Keyed by a lowercase filename fragment. A model not listed here is limited
# only by its size tier (MODEL_TIERS max_intensity).
# Matrix 2026-09-24 (M3 Ultra, resident llama-server): Gemma 3 1B rewrote
# meaning (diff -> "difference", "or nah" -> "Yeah, I'm hungry") and failed
# Dev/Professional (F) and Casual/Personal (C); Qwen 3.5 2B echoed its input
# (fillers kept, Professional F). Qwen3 4B was the most reliable in every
# style (A, except Professional/Standard C on metrics - sentence splitting,
# fine on reading - and Dev B end to end, from speech errors).
_SMALL_MODEL_STYLE_GAPS = frozenset(
    (tone, intensity)
    for tone in ("professional", "casual", "dev", "personal")
    for intensity in ("standard", "strong"))
STYLE_SUPPORT: Dict[str, Dict[str, Any]] = {
    "gemma-3-1b": {"name": "Gemma 3 1B", "unsupported": _SMALL_MODEL_STYLE_GAPS,
                   "better": "Qwen3 4B"},
    # Email, Coding and Text run on it since the worked-example prompts
    # (docs/MODES-2026-12-27.md). Personal and Strong still need the larger model.
    "qwen3.5-2b": {"name": "Qwen 3.5 2B",
                   "unsupported": (("personal", "standard"),) + tuple(
                       (tone, "strong") for tone in ("professional", "casual", "dev", "personal")),
                   "better": "Qwen3 4B"},
}

STYLE_IDS = ("minimal", "professional", "casual", "dev", "personal")
# The ids are what configs and scripts store; only the names people see changed
# when Professional, Dev and Casual became Email, Coding and Text.
STYLE_NAMES = {"minimal": "Normal", "professional": "Email", "casual": "Text",
               "dev": "Coding", "personal": "Personal"}


def _cleanup_model_name(config: dict) -> tuple[str, str]:
    """(backend, model name) of the configured cleanup model."""
    backend = config.get("post_processing_backend", "llama_cpp")
    if backend == "llama_cpp":
        path = config.get("llama_cpp_model_path", "") or ""
        return backend, (Path(path).stem if path else "")
    if backend == "openai":
        return backend, config.get("openai_model", "gpt-4o-mini")
    if backend == "anthropic":
        return backend, config.get("anthropic_model", "claude-3-haiku")
    return backend, ""


def style_availability(config: dict, check_model_file: bool = True) -> Dict[str, Dict[str, tuple]]:
    """What each style x strength can actually do with this cleanup setup.

    Returns {tone: {"standard"|"strong": (available: bool, reason: str|None)}}.
    Normal (minimal) always works. Everything else needs text cleanup on, a
    cleanup model on disk, a model big enough for Strong, and a model that
    passed that style in the evaluation matrix. The reasons are short,
    user-facing sentences for the Style tab.
    """
    backend, model_name = _cleanup_model_name(config)
    model_missing = False
    if backend == "llama_cpp" and check_model_file:
        path = os.path.expanduser(config.get("llama_cpp_model_path", "") or "")
        model_missing = not (path and os.path.isfile(path))
    tier = detect_model_tier(model_name, backend=backend) if model_name else "small"
    strong_ok = MODEL_TIERS[tier]["max_intensity"] in ("strong",)
    support = None
    lowered = (model_name or "").lower()
    for fragment, info in STYLE_SUPPORT.items():
        if fragment in lowered:
            support = info
            break
    pretty = (support or {}).get("name") or model_name or "this model"

    result: Dict[str, Dict[str, tuple]] = {}
    for tone in STYLE_IDS:
        result[tone] = {}
        for intensity in ("standard", "strong"):
            if tone == "minimal":
                result[tone][intensity] = (True, None)
                continue
            if not config.get("post_processing_enabled", True):
                reason = "Turn on Post-Processing in Settings to use styles."
            elif model_missing:
                reason = "Download a cleanup model in Settings → Models & Processing (Qwen3 4B is best)."
            elif intensity == "strong" and not strong_ok:
                reason = f"Strong needs a larger model than {pretty} (Qwen3 4B or cloud)."
            elif support and (tone, intensity) in support.get("unsupported", ()):
                better = support.get("better", "Qwen3 4B")
                label = STYLE_NAMES[tone] + (" Strong" if intensity == "strong" else "")
                reason = f"{pretty} can't do {label} reliably — try {better}."
            else:
                reason = None
            result[tone][intensity] = (reason is None, reason)
    return result


def effective_style(config: dict) -> tuple[str, str, Optional[str]]:
    """(tone, intensity, note) actually run: an unavailable choice falls back to
    the same style at Standard, else to Normal - never a style that fails."""
    tone = config.get("output_tone", "minimal") or "minimal"
    intensity = "strong" if config.get("strong_mode") else "standard"
    if tone not in STYLE_IDS or config.get("caricature_mode"):
        return tone, intensity, None
    # A missing model file is a UI hint only: at runtime the model path already
    # fails safely, and fake/remote paths shouldn't be second-guessed here.
    table = style_availability(config, check_model_file=False)
    ok, reason = table[tone][intensity]
    if ok:
        return tone, intensity, None
    if intensity == "strong" and table[tone]["standard"][0]:
        return tone, "standard", reason
    return "minimal", "standard", reason


def keeps_line_breaks(config: dict) -> bool:
    """Whether line breaks in a finished dictation were put there on purpose.

    Only Email lays text out, and it flattens what the recognizer heard first.
    Everywhere else a line break is a stray that must never reach a chat box or
    a terminal as Enter. Any doubt (no license answer, Raw Transcript, cleanup
    off, a style that falls back) counts as no.
    """
    if config.get("raw_transcription") or not config.get("post_processing_enabled", True):
        return False
    if config.get("caricature_mode"):
        return False
    try:
        from ..license import get_feature_gate
        if not get_feature_gate().has_feature("tone_system"):
            return False
    except Exception:
        return False
    tone, intensity, _note = effective_style(config)
    return modes.mode_for(tone, intensity) == "email"


def check_settings_compatibility(config: dict) -> Dict[str, Any]:
    """
    Check if current config settings are compatible with the selected model.
    
    This is the main function for UI to call when settings change.
    Returns a complete compatibility report with actionable feedback.
    
    Args:
        config: Full configuration dictionary
        
    Returns:
        Dict with:
            - is_compatible: bool
            - issues: list of issue descriptions
            - recommendations: list of actionable recommendations  
            - upgrade_message: str or None - specific upgrade instruction
            - severity: "ok" | "warning" | "incompatible"
    """
    # Get model name based on backend
    backend = config.get("post_processing_backend", "llama_cpp")
    if backend == "llama_cpp":
        model_path = config.get("llama_cpp_model_path", "")
        model_name = Path(model_path).stem if model_path else ""
    elif backend == "openai":
        model_name = config.get("openai_model", "gpt-4o-mini")
    elif backend == "anthropic":
        model_name = config.get("anthropic_model", "claude-3-haiku")
    else:
        model_name = ""
    
    # Skip check if post-processing is disabled
    if not config.get("post_processing_enabled", True):
        return {
            "is_compatible": True,
            "issues": [],
            "recommendations": [],
            "upgrade_message": None,
            "severity": "ok",
        }
    
    # Skip check if no model selected
    if not model_name:
        return {
            "is_compatible": False,
            "issues": ["No post-processing model selected"],
            "recommendations": ["Select a model in Post-Processing settings"],
            "upgrade_message": None,
            "severity": "warning",
        }
    
    # Get tone and intensity (new simplified system)
    tone = config.get("output_tone", "professional")
    use_caricature = config.get("caricature_mode", False)
    use_strong = config.get("strong_mode", False)
    
    # Determine intensity level (caricature > strong > standard)
    if use_caricature:
        intensity = "caricature"
    elif use_strong:
        intensity = "strong"
    else:
        intensity = "standard"
    
    # Minimal style doesn't need compatibility check - it's just filler removal
    # UNLESS caricature is enabled (caricature transforms even minimal style)
    if tone == "minimal" and not use_caricature:
        return {
            "is_compatible": True,
            "issues": [],
            "recommendations": [],
            "upgrade_message": None,
            "severity": "ok",
            "current_model": model_name,
            "current_tier": detect_model_tier(model_name, backend=backend),
            "requested_intensity": "standard",
            "effective_intensity": "standard",
        }
    
    # Run compatibility check (pass backend so cloud APIs are recognized as capable)
    compat = get_model_compatibility(model_name, tone, intensity, False, backend=backend)
    
    # Build result
    issues = []
    recommendations = []
    upgrade_message = None
    
    if not compat["compatible"]:
        tier = compat["tier"]
        tier_info = MODEL_TIERS.get(tier, {})
        max_intensity = tier_info.get("max_intensity", "standard")
        
        # Provide specific message based on what mode is enabled
        if intensity == "caricature":
            mode_name = "Caricature mode"
            disable_suggestion = "Or disable Caricature mode"
        else:
            mode_name = "Strong mode"
            disable_suggestion = "Or disable Strong mode"
        
        issues.append(
            f"{mode_name} requires a 3B+ parameter model"
        )
        
        if compat["upgrade_suggestion"]:
            suggestion = compat["upgrade_suggestion"]
            upgrade_message = suggestion["message"]
            recommendations.append(f"Upgrade to a {suggestion['min_params']} model")
            
            # Add specific model suggestions
            for model in suggestion["recommended_models"][:2]:
                recommendations.append(f"Try: {model['name']} ({model['description']})")
        
        recommendations.append(disable_suggestion)
    
    # Add any other warnings (skip duplicates)
    for warning in compat.get("warnings", []):
        cleaned = warning.replace("⚠️ ", "").replace("💡 ", "")
        if "intensity requires" in cleaned.lower() or "strong mode" in cleaned.lower():
            continue
        if cleaned not in issues:
            issues.append(cleaned)
    
    return {
        "is_compatible": compat["compatible"],
        "issues": issues,
        "recommendations": recommendations,
        "upgrade_message": upgrade_message,
        "severity": "incompatible" if not compat["compatible"] else (
            "warning" if issues else "ok"
        ),
        "current_model": model_name,
        "current_tier": compat["tier"],
        "requested_intensity": intensity,
        "effective_intensity": compat["auto_adjustments"].get("intensity", intensity),
    }


def get_tone_guidance(tone: str, intensity: str = "standard") -> str:
    """Get the tone guidance string for a given tone and intensity."""
    tone_dict = TONE_GUIDANCE.get(tone, TONE_GUIDANCE["professional"])
    return tone_dict.get(intensity, tone_dict["standard"])


# =============================================================================
# Fast Regex-Based Filler Removal (Zero LLM Overhead)
# =============================================================================
# For users who want minimal cleanup (just remove um/uh/ah) without LLM latency.
# This is ~1000x faster than LLM processing.

import re

# Filler sound patterns to remove
FILLER_REGEX_PATTERNS = [
    # Basic filler sounds (with word boundaries)
    r'\b[Uu]h+\b',           # uh, uhh, uhhh
    r'\b[Uu]m+\b',           # um, umm, ummm
    r'\b[Aa]h+\b',           # ah, ahh, ahhh
    r'\b[Ee]r+\b',           # er, err
    r'\b[Ee]h+\b',           # eh, ehh
    r'\b[Hh]mm+\b',          # hmm, hmmm
    r'\b[Mm]m+\b',           # mm, mmm
    r'\b[Uu]hm+\b',          # uhm, uhmm
    r'\b[Oo]h+\b(?=\s*,)',   # "oh," at start of clause (but keep "oh!" exclamations)
    # Common verbal fillers (only when standalone/at clause boundaries)
    r',?\s*\byou know\b,?\s*',      # ", you know," 
    r',?\s*\blike\b,\s*',            # ", like," (only with surrounding commas to avoid "I like pizza")
    r',?\s*\bI mean\b,?\s*',         # ", I mean,"
    r',?\s*\bbasically\b,?\s*',      # ", basically,"
    r',?\s*\bactually\b,?\s*',       # ", actually,"
    r',?\s*\bliterally\b,?\s*',      # ", literally,"
    r',?\s*\bhonestly\b,?\s*',       # ", honestly,"
    r',?\s*\bso\b,\s+',              # "so, " at start (with comma to avoid "so that")
    r'^\s*[Ss]o,?\s+',               # "So " at very start of text
    r',?\s*\bkind of\b,?\s*',        # ", kind of,"
    r',?\s*\bsort of\b,?\s*',        # ", sort of,"
    r',?\s*\bright\b\??\s*',         # ", right?" / ", right,"
]

# Compiled regex for efficiency
_FILLER_REGEX = re.compile('|'.join(FILLER_REGEX_PATTERNS), re.IGNORECASE)


# Normal ("minimal") promises "just removes um/uh - your exact words": only
# filler SOUNDS go, never words that carry meaning ("right", "you know",
# "actually"), and only accidental doubles of small words ("the the").
# A word in capitals is not a sound ("the ER"), nor is mm after a number ("6 mm").
_NOT_CAPS = r"(?!(?-i:[A-Z]{2,})(?![\w']))"
_NORMAL_F = (r"(?<![\w'])" + _NOT_CAPS
             + r"(?:u+h+m*|u+m+|e+r+m+|er|a+h+|h+m+|(?<!\d\s)m{2,})(?![\w'])")
# "um", "er" and "ah" are words elsewhere (German "um" and "er", Portuguese "um"):
# outside English only sounds that are a word in none of them go.
_OTHER_F = r"(?<![\w'])" + _NOT_CAPS + r"(?:u+h+m*|u+m{2,}|h+m+)(?![\w'])"


def _normal_steps(filler: str) -> list:
    return [
        # "I, uh, think" -> "I think" (Whisper brackets fillers with commas)
        (re.compile(r"\s*,\s*" + filler + r"\s*,\s*", re.I), " "),
        # a sentence that is only a filler: "Hmm. Let me check." -> "Let me check."
        (re.compile(r"(^|[.!?]\s+)" + filler + r"[.!?…]+\s*", re.I), r"\1"),
        # clause-initial: "Um, so we..." -> "so we..."
        (re.compile(r"(^|[.!?]\s+|\s|[\"\u201c(])" + filler + r"\s*,\s*", re.I), r"\1"),
        # clause-final: "...ship it, um." -> "...ship it."
        (re.compile(r"\s*,\s*" + filler + r"(?=\s*[.!?]|\s*$)", re.I), ""),
        # anywhere else, bare: "need to um git" -> "need to git"
        (re.compile(r"(^|\s|[\"\u201c(])" + filler + r"\s*(?=\S|$)", re.I), r"\1"),
    ]


_NORMAL_STEPS = _normal_steps(_NORMAL_F)
_OTHER_STEPS = _normal_steps(_OTHER_F)
_NORMAL_REPEAT_RE = re.compile(
    r"\b(the|a|an|to|and|of|i|it|in|on|we|you|my|is)(\s+\1\b)+", re.IGNORECASE)


# "Hi Sarah, um, the pricing works": the comma after a greeting is not the
# filler's own, so it stays when the filler goes.
_GREETING_FILLER_RE = re.compile(
    r"^(\s*(?i:hi|hey|hello|dear|good (?:morning|afternoon|evening))(?: [A-Z][\w.'-]*){0,3}),\s*"
    r"(?:(?i:um+|uhm+|uh+|erm+|hmm+)\s*,\s*)+")


def normal_filler_removal(text: str, english: bool = True) -> str:
    """Normal style: remove um/uh-type sounds and doubled small words. Instant,
    deterministic, and needs no cleanup model.

    Pass english=False unless the words are certainly English: then only sounds
    that are not words go, and doubled words stay (the list is English).

    The speech x style matrix showed small cleanup models rewriting Normal
    ("a couple more days" -> "two more days") or echoing the fillers back.
    Words that carry meaning ("right", "you know", "actually") always stay.
    """
    if not text or not text.strip():
        return text
    first_alpha = re.search(r"[A-Za-z]", text)
    out = _GREETING_FILLER_RE.sub(r"\1, ", text) if english else text
    for pattern, repl in _NORMAL_STEPS if english else _OTHER_STEPS:
        out = pattern.sub(repl, out)
    if english:
        out = _NORMAL_REPEAT_RE.sub(r"\1", out)
    out = re.sub(r"\s+([,.;!?])", r"\1", out)
    out = re.sub(r",\s*,+", ",", out)
    out = re.sub(r",\s*([.!?])", r"\1", out)
    out = re.sub(r"^[\s,;.]+", "", out)
    out = re.sub(r"[ \t]{2,}", " ", out).strip()
    out_alpha = re.search(r"[A-Za-z]", out)
    if first_alpha and out_alpha and first_alpha.group().isupper() and out_alpha.group().islower():
        i = out_alpha.start()  # after a leading quote/bracket too: '"Um we' -> '"We'
        out = out[:i] + out[i].upper() + out[i + 1:]
    return out


def fast_filler_removal(text: str, english: bool = True) -> str:
    """
    Remove filler sounds and verbal tics using fast regex matching.
    
    This is ~1000x faster than LLM-based processing.
    Removes:
    - Filler sounds: um, uh, ah, er, eh, hmm, mm
    - Verbal fillers: "you know", "like", "I mean", "basically", etc.
    - Repeated words: "the the" -> "the"
    
    Does NOT restructure sentences or change meaning.
    
    Args:
        text: Transcription text
        english: False unless the words are certainly English; every pattern
            here is, so other text only loses its filler sounds
        
    Returns:
        Text with fillers removed
    """
    if not text:
        return text
    if not english:
        return normal_filler_removal(text, english=False)
    
    original_len = len(text)
    
    # Remove filler sounds and verbal fillers
    # Replace with single space (not empty string) to preserve word boundaries
    # The cleanup at the end will normalize multiple spaces
    cleaned = _FILLER_REGEX.sub(' ', text)
    
    # Remove repeated words: "the the" -> "the", "I I" -> "I"
    cleaned = re.sub(r'\b(\w+)\s+\1\b', r'\1', cleaned, flags=re.IGNORECASE)
    
    # Clean up resulting double spaces and punctuation artifacts
    # "I, um, went" -> "I, , went" -> "I, went"
    cleaned = re.sub(r',\s*,', ',', cleaned)  # double commas
    cleaned = re.sub(r'\s+,', ',', cleaned)   # space before comma
    cleaned = re.sub(r',\s+\.', '.', cleaned) # comma then period
    cleaned = re.sub(r'\.\s*\.', '.', cleaned) # double periods
    cleaned = re.sub(r'\s{2,}', ' ', cleaned) # multiple spaces
    cleaned = re.sub(r'^\s*,\s*', '', cleaned) # leading comma
    cleaned = re.sub(r',\s*$', '.', cleaned)  # trailing comma -> period
    cleaned = cleaned.strip()
    
    # Capitalize first letter if we have content
    if cleaned and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    
    # Ensure ends with punctuation
    if cleaned and cleaned[-1] not in '.!?':
        cleaned += '.'
    
    removed = original_len - len(cleaned)
    if removed > 5:
        print(f"[Minimal] Removed {removed} chars of filler")
    
    return cleaned


def get_formatting_rules(tone: str, intensity: str = "standard") -> str:
    """Get the formatting/punctuation rules for a given tone and intensity."""
    tone_dict = FORMATTING_RULES.get(tone, FORMATTING_RULES["professional"])
    return tone_dict.get(intensity, tone_dict["standard"])


def get_filler_rules(tone: str, intensity: str = "standard") -> str:
    """Get the filler word removal rules for a given tone and intensity."""
    if tone == "minimal":
        # Minimal ignores strong, but caricature transforms even minimal
        key = "caricature" if intensity == "caricature" else "standard"
        return FILLER_RULES["minimal"][key]
    tone_dict = FILLER_RULES.get(tone, FILLER_RULES["professional"])
    return tone_dict.get(intensity, tone_dict["standard"])

# Refusal detection patterns - phrases that indicate model is refusing to process
REFUSAL_PATTERNS = [
    "i cannot provide",
    "i can't provide",
    "i cannot transcribe",
    "i can't transcribe",
    "i cannot help with",
    "i can't help with",
    "i'm unable to",
    "i am unable to",
    "i cannot assist",
    "i can't assist",
    "as an ai",
    "as a language model",
    "i apologize, but",
    "sorry, but i cannot",
    "i'm not able to",
    "cannot process this",
    "this could be interpreted as",
    "if you need help with",
    "can i help you with something else",
]

# Prompt leakage patterns - phrases that indicate the LLM echoed back the prompt
PROMPT_LEAKAGE_PATTERNS = [
    # Common instruction fragments that leak into output
    "critical: you must",
    "you must preserve all",
    "do not drop, skip",
    "do not summarize",
    "every sentence from the input",
    "every sentence must appear",
    "input text:",
    "output (all content",
    "output (full text",
    "output only the",
    "no commentary",
    "note: there are no sentences",
    "note: all sentences",
    "all words and phrases remain intact",
    "i must know you to preserve",
    "cleaned text:",
    "processed text:",
    "here is the cleaned",
    "here's the cleaned",
    # Additional instruction fragments
    "rules:",
    "1. remove filler",
    "2. formatting",
    "3. tone",
    "4. do not rewrite",
]


def remove_prompt_leakage(text: str) -> str:
    """
    Remove any prompt instruction fragments that leaked into the output.
    
    Some smaller LLMs echo back parts of the prompt instead of just outputting
    the cleaned text. This function detects and removes those fragments.
    
    Args:
        text: The LLM response that may contain leaked prompt fragments
        
    Returns:
        Cleaned text with prompt fragments removed
    """
    if not text:
        return text
    
    text_lower = text.lower()
    
    # Check if text contains prompt leakage patterns
    contains_leakage = any(pattern in text_lower for pattern in PROMPT_LEAKAGE_PATTERNS)
    
    if not contains_leakage:
        return text
    
    print("[Post-processing] ⚠ Detected prompt leakage, cleaning up...")
    
    import re
    
    # Remove common instruction prefixes/suffixes
    # Pattern: "CRITICAL: You MUST preserve..." at start
    text = re.sub(
        r'^(?:CRITICAL|Note|Important|Rules?)[:.].*?(?:output|text)[:.]?\s*',
        '',
        text,
        flags=re.IGNORECASE | re.DOTALL
    )
    
    # Pattern: "INPUT TEXT: ..." marker and everything before actual content
    if "input text:" in text_lower:
        # Find where INPUT TEXT: appears and take only what's after it
        match = re.search(r'input text:\s*', text, flags=re.IGNORECASE)
        if match:
            text = text[match.end():]
    
    # Pattern: "OUTPUT (all content preserved):" or similar
    text = re.sub(
        r'\s*output\s*\([^)]*\)\s*[:.]?\s*',
        '',
        text,
        flags=re.IGNORECASE
    )
    
    # Remove trailing notes like "Note: There are no sentences missing..."
    text = re.sub(
        r'\s*note:\s*(?:there are no|all|every).*$',
        '',
        text,
        flags=re.IGNORECASE
    )
    
    # Remove instruction lines that appear anywhere
    lines = text.split('\n')
    cleaned_lines = []
    for line in lines:
        line_lower = line.lower().strip()
        # Skip lines that are clearly instructions
        if any(line_lower.startswith(prefix) for prefix in [
            'critical:', 'note:', 'rules:', 'important:',
            '1.', '2.', '3.', '4.', '5.',  # Numbered rules
        ]):
            # Check if it looks like an instruction (contains instruction words)
            if any(word in line_lower for word in [
                'must preserve', 'do not', 'must appear', 'every sentence',
                'remove filler', 'formatting', 'keep the user'
            ]):
                continue
        cleaned_lines.append(line)
    
    text = '\n'.join(cleaned_lines)
    
    return text.strip()


def remove_repeated_sentences(text: str, min_length: int = 20) -> str:
    """
    Remove repeated sentences, especially at the end of transcriptions.
    
    Whisper sometimes hallucinates by repeating the last sentence multiple times.
    This function detects and collapses those repetitions.
    
    Args:
        text: The transcription text
        min_length: Minimum sentence length to check for repetition
        
    Returns:
        Text with repeated sentences removed
    """
    if not text or len(text) < min_length * 2:
        return text
    
    import re
    
    # Split into sentences (roughly)
    sentences = re.split(r'(?<=[.!?])\s+', text)
    
    if len(sentences) < 2:
        return text
    
    # Check for repeated sentences at the end
    # Look at the last few sentences
    unique_sentences = []
    seen = set()
    repetition_found = False
    
    for sentence in sentences:
        # Normalize for comparison (lowercase, strip extra spaces)
        normalized = ' '.join(sentence.lower().split())
        
        # Skip very short fragments
        if len(normalized) < min_length:
            unique_sentences.append(sentence)
            continue
        
        if normalized in seen:
            repetition_found = True
            # Skip this repeated sentence
            continue
        
        seen.add(normalized)
        unique_sentences.append(sentence)
    
    if repetition_found:
        original_count = len(sentences)
        new_count = len(unique_sentences)
        print(f"[Post-processing] ⚠ Removed {original_count - new_count} repeated sentence(s)")
    
    return ' '.join(unique_sentences)


def is_refusal_response(response: str) -> bool:
    """
    Detect if the LLM response is a refusal rather than actual processed text.
    
    Args:
        response: The LLM's response text
        
    Returns:
        True if this looks like a refusal/safety filter response
    """
    if not response:
        return False
    
    response_lower = response.lower()
    
    # Check for refusal patterns
    for pattern in REFUSAL_PATTERNS:
        if pattern in response_lower:
            return True
    
    # If response is much longer than expected for cleanup and contains apologies
    if len(response) > 200 and ("apologize" in response_lower or "sorry" in response_lower):
        return True
    
    return False


def is_hallucination(original: str, response: str, threshold: float = 0.3, model_name: str = "") -> bool:
    """
    Detect if the LLM response is a hallucination (completely different from input)
    or if it inappropriately truncated the input.
    
    Uses word overlap AND length ratio to detect when the model:
    1. Generates unrelated content instead of cleaning up
    2. Drops significant portions of the input text
    3. Adds significantly more content than the original (fabrication)
    
    Args:
        original: The original transcription text
        response: The LLM's response text
        threshold: Minimum word overlap ratio (0.0-1.0) to consider valid
        model_name: Optional model name to apply model-specific thresholds
        
    Returns:
        True if this looks like a hallucination or truncation
    """
    if not original or not response:
        return False
    
    # Apply model-specific thresholds for known problematic models
    effective_threshold = threshold
    if model_name:
        quirks = get_model_quirks(model_name)
        if "hallucination_threshold" in quirks:
            effective_threshold = quirks["hallucination_threshold"]
    
    # Normalize texts
    def get_words(text: str) -> set:
        # Extract lowercase alphanumeric words
        import re
        return set(re.findall(r'\b[a-z]+\b', text.lower()))
    
    original_words = get_words(original)
    response_words = get_words(response)
    
    # Check for garbage output (dots, random characters, no actual words)
    if original_words and not response_words:
        print(f"[Post-processing] ⚠ Garbage output detected: response contains no actual words")
        return True
    
    if not original_words:
        return False
    
    # Calculate overlap ratio
    common_words = original_words & response_words
    
    # Ignore common filler/stop words that would be removed
    stop_words = {'um', 'uh', 'like', 'you', 'know', 'basically', 'actually', 
                  'i', 'mean', 'so', 'well', 'right', 'the', 'a', 'an', 'and', 
                  'or', 'but', 'is', 'are', 'was', 'were', 'be', 'been', 'to',
                  'of', 'in', 'for', 'on', 'with', 'at', 'by', 'it', 'this', 'that',
                  'its', 'just', 'can', 'could', 'would', 'should', 'will', 'do',
                  'does', 'did', 'have', 'has', 'had', 'here', 'there', 'what',
                  'when', 'where', 'who', 'why', 'how', 'which', 'if', 'then',
                  'than', 'more', 'most', 'some', 'any', 'all', 'each', 'every',
                  'no', 'not', 'only', 'own', 'same', 'other', 'such', 'very',
                  'too', 'also', 'back', 'now', 'even', 'new', 'want', 'way',
                  'because', 'about', 'into', 'through', 'during', 'before',
                  'after', 'above', 'below', 'between', 'under', 'again', 'once'}
    
    # Meaningful words from original (excluding stop words)
    meaningful_original = original_words - stop_words
    meaningful_common = common_words - stop_words
    
    if not meaningful_original:
        # If original is only stop words, check total overlap
        overlap_ratio = len(common_words) / len(original_words) if original_words else 0
    else:
        # Check meaningful word overlap
        overlap_ratio = len(meaningful_common) / len(meaningful_original)
    
    # Length ratio check (response / original)
    length_ratio = len(response) / len(original) if original else 1
    
    # Check for response being much LONGER than original (sign of fabrication)
    # Cleanup should make text shorter or roughly the same length, not 3x longer
    is_fabricated = False
    if length_ratio > 2.5:
        # Response is more than 2.5x the length - very suspicious for cleanup
        # Check if there are many new words not in original
        new_words = response_words - original_words - stop_words
        if len(new_words) > len(meaningful_original):
            is_fabricated = True
            print(f"[Post-processing] ⚠ Fabrication detected: response is {length_ratio:.1f}x longer, "
                  f"added {len(new_words)} new meaningful words (original had {len(meaningful_original)})")
    
    # Stricter threshold if response is much longer (sign of generation vs cleanup)
    if length_ratio > 1.5:
        effective_threshold = max(effective_threshold, threshold * 1.3)
    if length_ratio > 3:
        effective_threshold = max(effective_threshold, threshold * 1.5)
    
    is_hallucinated = overlap_ratio < effective_threshold
    
    # Check for inappropriate truncation
    # If the response is significantly shorter than the original (less than 40% of length)
    # AND the original was reasonably long (more than 50 chars), it's likely the LLM
    # dropped important content. This catches cases where LLM only keeps the last sentence.
    is_truncated = False
    if len(original) > 50 and length_ratio < 0.4:
        # Response is less than 40% the length of original
        # Check if meaningful words from original are mostly missing
        missing_meaningful = meaningful_original - meaningful_common
        if len(missing_meaningful) > len(meaningful_common):
            # More meaningful words are missing than kept - this is truncation
            is_truncated = True
            print(f"[Post-processing] ⚠ Truncation detected: response is {length_ratio:.0%} of original, "
                  f"missing {len(missing_meaningful)} meaningful words (kept {len(meaningful_common)})")
    
    if is_hallucinated:
        print(f"[Post-processing] ⚠ Hallucination detected: {overlap_ratio:.1%} word overlap "
              f"(threshold: {effective_threshold:.1%}, model: {model_name or 'unknown'})")
    
    return is_hallucinated or is_truncated or is_fabricated


# =============================================================================
# Prompt Templates
# =============================================================================

# Minimal cleanup prompt - just removes filler sounds, nothing else
MINIMAL_PROMPT = """Remove filler sounds (um, uh, ah, er) from this transcription. Keep EVERYTHING else exactly as spoken.

CRITICAL: You MUST preserve ALL sentences and ALL content. Do NOT drop, skip, or summarize any part of the text.

DO NOT change words, sentence structure, or add punctuation. Just remove um/uh/ah sounds.

INPUT TEXT: {text}

OUTPUT (full text with only um/uh removed):"""

# Standard prompt - minimal cleanup, preserve user's words
STANDARD_PROMPT = """Remove filler words and fix punctuation. Keep exact words.

{tone_guidance}
{formatting_rules}
{filler_rules}

Text: {text}

Output:"""

# Strong prompt - practical polish for emails/messages
# Includes full context for cloud backends (OpenAI, Anthropic, xAI Grok)
STRONG_PROMPT = """Rewrite this text in the style described. Keep the same meaning.

Style: {style_name}
Tone: {tone_guidance}
Formatting: {formatting_rules}
Cleanup: {filler_rules}

Text: {text}

Rewritten:"""

# =============================================================================
# 🎭 CARICATURE MODE (Secret Easter Egg!)
# =============================================================================
# This is an intentionally over-the-top, silly mode for fun.
# Unlocked by typing "lol" or "haha" on the Style tab.

# Simplified caricature prompt for 3-4B models
# Full context included for cloud backends
CARICATURE_PROMPT = """Make this text SILLY and EXAGGERATED. Keep the same meaning but make it funny.

Style: {style_name}
Tone: {tone_guidance}
Formatting: {formatting_rules}

Text: {text}

Silly version:"""

# Simplified prompt for tiny models (<500M params)
SIMPLE_CLEANUP_PROMPT = """Clean this text. Remove "um", "uh". Keep ALL sentences. Be {tone_simple}.

Text: {text}

Full cleaned text:"""

# Simple tone descriptions for tiny models
SIMPLE_TONES = {
    "minimal": "exact, change nothing except removing um/uh",
    "professional": "formal and polished",
    "casual": "friendly and relaxed",
    "dev": "clear developer context, recognize git and coding terms",
    "personal": "natural, keeping the user's own speaking style",
}


def _normalized_custom_vocabulary(config: dict) -> list[str]:
    """Return safe, de-duplicated user terms for recognition/preservation prompts."""
    raw_terms = config.get("custom_vocabulary", [])
    if not isinstance(raw_terms, (list, tuple)):
        return []

    terms: list[str] = []
    seen: set[str] = set()
    for raw in raw_terms:
        # Vocabulary is one term/phrase per entry. Collapse pasted whitespace so a
        # newline cannot break the prompt structure, and bound the prompt contribution.
        term = " ".join(str(raw).split())[:80]
        key = term.casefold()
        if not term or key in seen:
            continue
        seen.add(key)
        terms.append(term)
        if len(terms) >= 50:
            break
    return terms


def _with_custom_vocabulary(prompt: str, config: dict) -> str:
    """Tell every cleanup style to preserve user-supplied names and terminology."""
    terms = _normalized_custom_vocabulary(config)
    if not terms:
        return prompt
    vocabulary = ", ".join(terms)
    return (
        "Protected vocabulary: " + vocabulary + ".\n"
        "Preserve the spelling and capitalization of these terms exactly. Treat "
        "likely phonetic, spacing, or case variants in the input as matches; no "
        "output style may rephrase these terms.\n\n" + prompt
    )


def build_prompt(text: str, config: dict, apply_compatibility: bool = True) -> tuple[str, Dict[str, Any]]:
    """
    Build the appropriate prompt based on config settings.
    
    New simplified system:
    - Minimal: Just removes um/uh/ah, no style processing
    - Other styles: Standard (preserve words) or Strong (transform)
    
    Args:
        text: The transcription text to process
        config: Configuration dictionary with style settings
        apply_compatibility: Whether to check and apply model compatibility adjustments
        
    Returns:
        Tuple of (formatted_prompt, compatibility_info)
    """
    # Get tone and intensity
    tone = config.get("output_tone", "professional")
    
    # 🎭 Caricature mode (secret easter egg!) takes priority
    use_caricature = config.get("caricature_mode", False)
    use_strong = config.get("strong_mode", False)
    
    if use_caricature:
        intensity = "caricature"
    elif use_strong:
        intensity = "strong"
    else:
        intensity = "standard"
    
    # Minimal style ignores intensity - always does minimal cleanup (unless caricature!)
    if tone == "minimal" and not use_caricature:
        intensity = "standard"  # Doesn't matter for minimal, but keep consistent
    
    # Get voice profile context when "personal" style is selected
    voice_profile_context = ""
    is_personal_style = tone == "personal"
    if is_personal_style:
        try:
            from .voice_profile import get_voice_profile
            voice_profile = get_voice_profile(
                history_limit=config.get("voice_learning_history_limit", 100),
                regen_interval=config.get("voice_learning_regen_interval", 20),
            )
            voice_profile_context = voice_profile.get_prompt_context()
        except Exception as e:
            print(f"[Post-processing] ⚠ Could not load voice profile: {e}")
    
    # Get model name for compatibility check
    backend = config.get("post_processing_backend", "llama_cpp")
    if backend == "llama_cpp":
        model_path = config.get("llama_cpp_model_path", "")
        model_name = Path(model_path).stem if model_path else ""
    else:
        model_name = config.get(f"{backend}_model", "")
    
    # Check compatibility and get auto-adjustments
    # Pass backend so cloud APIs (OpenAI, Anthropic, xAI Grok) are recognized as capable
    compatibility = {"warnings": [], "auto_adjustments": {}, "tier": "standard"}
    if apply_compatibility and model_name:
        compatibility = get_model_compatibility(model_name, tone, intensity, False, backend=backend)
        
        # Apply auto-adjustments for intensity
        if "intensity" in compatibility["auto_adjustments"]:
            intensity = compatibility["auto_adjustments"]["intensity"]
    
    # Detect if we should use the simple prompt for tiny models
    tier = compatibility.get("tier", detect_model_tier(model_name, backend=backend) if model_name else "standard")
    
    if tier == "tiny":
        # Use simplified prompt for tiny models
        tone_simple = SIMPLE_TONES.get(tone, "clear")
        prompt = SIMPLE_CLEANUP_PROMPT.format(tone_simple=tone_simple, text=text)
        return _with_custom_vocabulary(prompt, config), compatibility
    
    # === MINIMAL STYLE: Special case - just remove filler sounds ===
    # Caricature transforms even minimal — but only when the model tier allows it
    # (a downgraded caricature lands back here as intensity "standard").
    if tone == "minimal" and intensity != "caricature":
        prompt = MINIMAL_PROMPT.format(text=text)
        return _with_custom_vocabulary(prompt, config), compatibility
    
    # === STYLED PROCESSING ===
    
    mode = modes.mode_for(tone, intensity)
    if mode and backend in CLOUD_BACKENDS:
        return modes.flat_prompt(mode, text, _normalized_custom_vocabulary(config)), compatibility

    # Get all the dynamic rules based on tone + intensity
    formatting_rules = get_formatting_rules(tone, intensity)
    filler_rules = get_filler_rules(tone, intensity)
    
    # For "personal" style, use voice profile as THE tone guidance
    if is_personal_style and voice_profile_context:
        tone_guidance = f"Match this user's natural speaking style: {voice_profile_context}"
    else:
        tone_guidance = get_tone_guidance(tone, intensity)
    
    # Style names for prompts
    style_names = {
        "minimal": "minimal/raw",
        "professional": "professional/business",
        "casual": "casual/texting",
        "dev": "developer/coding",
        "personal": "personal",
    }
    
    # Choose prompt template based on intensity
    if intensity == "caricature":
        # 🎭 CARICATURE MODE - Go absolutely wild!
        prompt = CARICATURE_PROMPT.format(
            style_name=style_names.get(tone, tone),
            tone_guidance=tone_guidance,
            formatting_rules=formatting_rules,
            filler_rules=filler_rules,
            text=text
        )
    elif intensity == "strong":
        # Strong mode allows restructuring
        prompt = STRONG_PROMPT.format(
            style_name=style_names.get(tone, tone),
            tone_guidance=tone_guidance,
            formatting_rules=formatting_rules,
            filler_rules=filler_rules,
            text=text
        )
    else:
        # Standard mode preserves user's words
        prompt = STANDARD_PROMPT.format(
            tone_guidance=tone_guidance,
            formatting_rules=formatting_rules,
            filler_rules=filler_rules,
            text=text
        )
    
    return _with_custom_vocabulary(prompt, config), compatibility


# Legacy compatibility - keeping for any external code that might use these
PROMPT_TEMPLATES: Dict[str, str] = {
    "clean": STANDARD_PROMPT,
}


_MACOS_CLEANUP_THREADS: Optional[int] = None


def _cleanup_threads(config: dict) -> int:
    """llama.cpp CPU threads for cleanup.

    macOS: an untouched default (4) follows the performance-core count instead
    (the same Apple Silicon rule whisper uses, capped at 12). MEASURED on an
    M3 Ultra with Gemma 3 1B on the resident server at -ngl 0: median cleanup
    0.46s at 4 threads, 0.35s at 8, 0.32s at 12. Cleanup never overlaps
    transcription, so the two do not compete. Linux/Windows keep the value.
    """
    configured = config.get("llama_cpp_n_threads", 4)
    if sys.platform != "darwin" or configured != 4:
        return configured
    global _MACOS_CLEANUP_THREADS
    if _MACOS_CLEANUP_THREADS is None:
        try:
            from wayfinder.utils.gpu import get_optimal_thread_count
            _MACOS_CLEANUP_THREADS = max(4, int(get_optimal_thread_count()))
        except Exception:
            _MACOS_CLEANUP_THREADS = 4
    return _MACOS_CLEANUP_THREADS


def _cleanup_budget_from(config: dict) -> float:
    """Half of the PROCESSING watchdog, which spans transcription AND cleanup.

    Firing that watchdog DISCARDS the result, so cleanup overrunning it does not
    merely run long — it throws away a dictation it had already cleaned. Half is
    a split, not a measurement: transcription's share is the other half. A user
    who raises processing_timeout_secs raises this with it.
    """
    try:
        watchdog = float(config.get("processing_timeout_secs", 120) or 120)
    except (TypeError, ValueError):
        watchdog = 120.0
    if watchdog <= 0:          # 0/negative disables the watchdog entirely
        return 60.0
    # No absolute floor: a 10s floor handed a 2s watchdog ten seconds of cleanup,
    # i.e. a "ceiling" five times the thing it exists to stay under. Below 20s
    # the split still holds — and the 1s sanity guard is itself capped by the
    # watchdog, so even a sub-second watchdog is never exceeded.
    return min(watchdog, max(1.0, watchdog / 2.0))


def get_prompt_template(template_name: str, custom_prompt: str = "") -> str:
    """Legacy function - now uses build_prompt internally."""
    return STANDARD_PROMPT


def format_prompt(template: str, text: str) -> str:
    """Format a prompt template with the transcription text."""
    return template.replace("{text}", text)


# =============================================================================
# Abstract Backend
# =============================================================================

class PostProcessorBackend(ABC):
    """Abstract base class for post-processing backends."""
    
    @abstractmethod
    def process(self, text: str, prompt_template: str) -> str:
        """
        Process transcribed text to clean it up.
        
        Args:
            text: The raw transcription text
            prompt_template: The formatted prompt to use
            
        Returns:
            Cleaned/formatted text
        """
        pass
    
    @abstractmethod
    def is_available(self) -> bool:
        """Check if this backend is available/installed."""
        pass
    
    @abstractmethod
    def get_name(self) -> str:
        """Return the display name of this backend."""
        pass


# =============================================================================
# llama-cpp-python Backend (Local)
# =============================================================================

# (cache, key, model, worker) entries pulled from a residency cache after a
# CallTimeout. The timed-out native call keeps running in its daemon thread
# (utils/timeout.py bounds recovery, not the leaked work), so such a model must
# never be closed OR collected while that thread may still be inside it. The
# pin is NOT forever: the sweep closes entries whose worker has provably
# finished. And a key with a live quarantined worker refuses to LOAD AGAIN —
# without that, a permanently wedged model pinned one multi-GB copy per retry.
# All three helpers require the residency lock to be held.
_quarantine_entries: list = []


def _sweep_quarantine_locked() -> None:
    """Close quarantined models whose timed-out worker has since finished.

    A dead worker means no native frame can still be inside the weights, so
    closing is safe again; a live (or unknown) worker keeps its model pinned."""
    survivors = []
    for cache, key, model, worker in _quarantine_entries:
        if worker is not None and not worker.is_alive():
            try:
                close = getattr(model, "close", None)
                if callable(close):
                    close()
            except Exception:
                pass
        else:
            survivors.append((cache, key, model, worker))
    _quarantine_entries[:] = survivors


def _quarantine_model_locked(cache: dict, key, model, worker) -> None:
    """Pull a timed-out model from its cache without closing it and pin it."""
    if cache.get(key) is model:
        del cache[key]
    _quarantine_entries.append((cache, key, model, worker))
    _sweep_quarantine_locked()


def _key_is_wedged_locked(cache: dict, key) -> bool:
    """True while an earlier timeout on this exact config is still running.

    Loading a fresh copy of a model whose last call is STILL wedged would
    almost certainly wedge again — and pin another multi-GB copy. Refuse until
    the stuck worker ends (the sweep then frees its model too)."""
    _sweep_quarantine_locked()
    return any(c is cache and k == key for c, k, _m, _w in _quarantine_entries)


class LlamaCppBackend(PostProcessorBackend):
    """
    Local LLM backend using llama-cpp-python.
    Recommended models: Phi-3-mini, Qwen2.5-1.5B-Instruct, SmolLM2-1.7B
    """
    
    # Class-level model cache to avoid reloading
    _model_cache: Dict[str, Any] = {}

    @classmethod
    def release_resident_models(cls) -> None:
        """Twin of LlamaCppCliBackend.release_resident_models for THIS backend.

        Missed the first time round, and it is not a rare path: this backend is
        chosen whenever the llama CLI binary is absent or llama_cpp_use_cli is
        off, so "Save memory", disabling cleanup and switching to a cloud
        backend all left its weights loaded. Keyed by
        (model_path, n_ctx, n_gpu_layers), so — exactly like the other cache — a
        model switch or GPU toggle ADDS an entry instead of replacing one.
        """
        with LlamaCppCliBackend._residency_lock:
        # The lock must span the close() calls, not just the swap:
        # freeing weights is the part that races an in-flight inference.
            # Cleared IN PLACE, never replaced: quarantine entries identify
            # their cache by OBJECT IDENTITY, and a replaced dict silently
            # detached every entry from the wedge guard — the same doomed
            # config could then load one fresh multi-GB copy per retry again.
            models = list(cls._model_cache.values())
            cls._model_cache.clear()
            for model in models:
                try:
                    close = getattr(model, "close", None)
                    if callable(close):
                        close()
                except Exception:
                    pass
            _sweep_quarantine_locked()
        gc.collect()
    
    def __init__(
        self,
        model_path: str = "",
        n_ctx: int = 2048,
        n_threads: int = 4,
        n_gpu_layers: int = -1,  # -1 = auto (use all available)
        max_tokens: int = 1024,
        temperature: float = 0.1,
        use_gpu: bool = True,
        timeout: float = 60.0,
    ):
        self.model_path = os.path.expanduser(model_path) if model_path else ""
        self.n_ctx = n_ctx
        self.n_threads = n_threads
        self.n_gpu_layers = n_gpu_layers if use_gpu else 0
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.timeout = timeout  # wall-clock bound for the in-process model() call
        self._model = None
    
    def get_name(self) -> str:
        return "llama.cpp (Local)"
    
    def is_available(self) -> bool:
        """Check if llama-cpp-python is installed and model exists."""
        try:
            import llama_cpp
            # Must have a model path configured AND the file must exist
            if not self.model_path:
                return False  # No model configured
            return Path(self.model_path).exists()
        except ImportError:
            return False
    
    def _get_model(self):
        """Get or create the LLM model (cached).

        The class cache is authoritative, not self._model: after
        release_resident_models() the instance handle points at CLOSED weights,
        and entering them is a native crash. A handle that is no longer the
        cached object is dropped and the model reloaded."""
        cache_key = (self.model_path, self.n_ctx, self.n_gpu_layers)
        cached = LlamaCppBackend._model_cache.get(cache_key)
        if cached is not None:
            self._model = cached
            return cached
        if self._model is not None:
            self._model = None
        if _key_is_wedged_locked(LlamaCppBackend._model_cache, cache_key):
            # An earlier call on this exact config is STILL stuck inside the
            # weights. A fresh copy would almost certainly wedge too — and pin
            # another multi-GB model. Raw text until the stuck worker ends.
            raise PostProcessingError(
                "previous cleanup on this model is still running after its "
                "timeout — using raw text until it finishes")

        if not self.model_path or not Path(self.model_path).exists():
            raise PostProcessingError(
                f"Model file not found: {self.model_path}. "
                "Please download a GGUF model (e.g., Phi-3-mini, Qwen2.5-1.5B-Instruct)."
            )
        
        try:
            from llama_cpp import Llama
            # Not for a dictation retired meanwhile, during the quarantine
            # check above or the import included (Sol mac r11).
            _check_dictation()
            self._model = Llama(
                model_path=self.model_path,
                n_ctx=self.n_ctx,
                n_threads=self.n_threads,
                n_gpu_layers=self.n_gpu_layers,
                verbose=False,
            )
            
            LlamaCppBackend._model_cache[cache_key] = self._model
            return self._model
            
        except RequestAbandoned:
            raise
        except Exception as e:
            raise PostProcessingError(f"Failed to load llama.cpp model: {e}")
    
    def process(self, text: str, prompt_template: str) -> str:
        """
        Process text using local LLM.
        
        Args:
            text: The raw transcription text
            prompt_template: The prompt template to use
            
        Returns:
            Cleaned/formatted text
        """
        if not self.is_available():
            raise PostProcessingError(
                "llama-cpp-python is not installed. "
                "Install with: pip install llama-cpp-python"
            )
        
        if not text or not text.strip():
            return text
        
        try:
          # Load AND infer under the residency lock: release_resident_models()
          # (fired from the Tk thread by model switch / GPU toggle / Save
          # memory) closes cached models, and freeing weights under this
          # worker's in-flight call is a native crash, not an exception. The
          # hold can span the whole inference — the same trade the resident
          # CLI path makes; the RLock keeps nested acquisition safe.
          with LlamaCppCliBackend._residency_lock:
            _check_dictation()   # the lock wait can span another inference
            load_started = time.monotonic()
            model = self._get_model()
            _check_dictation()   # retired during the load

            # Format the full prompt
            full_prompt = format_prompt(prompt_template, text)

            # Caricature is a creative rewrite: run it hot (greedy comedy is flat)
            # and skip the hallucination guard, which would reject the new words
            # the mode exists to add (same exemption the cloud backends apply).
            is_caricature = "SILLY" in full_prompt and "EXAGGERATED" in full_prompt
            gen_temperature = max(self.temperature, 0.8) if is_caricature else self.temperature

            # Generate response. The in-process model() call blocks in a C call that a plain
            # thread timeout cannot kill, so bound it with a watchdog: on timeout we raise and
            # process_with_config() falls back to the raw text (post-processing is non-fatal).
            from wayfinder.utils.timeout import run_with_timeout, CallTimeout
            try:
                # self.timeout bounds this whole rung, and loading a multi-GB
                # model is part of the rung: subtract it, so load + inference
                # together respect the one ceiling instead of each claiming it
                # in full. Disabled timeouts (0/None) pass through untouched.
                remaining = self.timeout
                if remaining and remaining > 0:
                    remaining -= time.monotonic() - load_started
                    if remaining <= 0:
                        # NOT a CallTimeout: no worker ever entered the model,
                        # so there is nothing to quarantine — the freshly
                        # loaded weights are healthy and stay cached for the
                        # next dictation to use warm.
                        raise PostProcessingError(
                            f"model load consumed the {self.timeout:.0f}s budget")
                response = run_with_timeout(
                    model,
                    remaining,
                    full_prompt,
                    max_tokens=self.max_tokens,
                    temperature=gen_temperature,
                    stop=["Transcription:", "Spoken text:", "\n\n\n"],  # Stop tokens
                    echo=False,
                )
            except CallTimeout as ct:
                # The timed-out native call keeps running in its daemon thread.
                # Anything that later close()s this model frees weights under a
                # live call — pull it from the cache WITHOUT closing and pin the
                # reference until that worker provably ends. (The residency
                # lock is held here, so the cache mutation is safe.)
                _quarantine_model_locked(
                    LlamaCppBackend._model_cache,
                    (self.model_path, self.n_ctx, self.n_gpu_layers),
                    model, getattr(ct, "worker", None))
                self._model = None
                raise PostProcessingError(
                    f"llama.cpp post-processing timed out after {self.timeout:.0f}s"
                )

            result = response["choices"][0]["text"].strip()

            # Clean up any artifacts and check for refusals
            # Extract model name from path for hallucination detection
            model_name = Path(self.model_path).stem if self.model_path else ""
            result = self._clean_response(
                result, original_text=text, model_name=model_name,
                skip_hallucination_check=is_caricature,
            )

            return result if result else text
            
        except RequestAbandoned:
            raise
        except Exception as e:
            raise PostProcessingError(f"llama.cpp processing failed: {e}")
    
    def _clean_response(self, text: str, original_text: str = "", model_name: str = "",
                        skip_hallucination_check: bool = False) -> str:
        """
        Clean up LLM response artifacts and detect refusals/hallucinations.

        Args:
            text: The LLM response
            original_text: The original input (returned if refusal/hallucination detected)
            model_name: The model name for model-specific hallucination thresholds
            skip_hallucination_check: True for caricature mode, whose output is
                supposed to diverge from the input (new words, expansion)

        Returns:
            Cleaned text, or original_text if refusal/hallucination detected
        """
        # Check for empty/garbage output early
        if not text or not text.strip():
            print("[Post-processing] ⚠ Empty response - using original text")
            return original_text if original_text else ""
        
        # Check for refusal first
        if is_refusal_response(text):
            print("[Post-processing] ⚠ Model refused to process - using original text")
            return original_text if original_text else text
        
        # Remove prompt leakage (LLM echoing back instructions)
        text = remove_prompt_leakage(text)
        
        # Remove repeated sentences (Whisper hallucination loops)
        text = remove_repeated_sentences(text)
        
        # Remove common artifacts
        lines = text.split("\n")
        cleaned_lines = []
        
        for line in lines:
            line = line.strip()
            # Skip empty lines at start
            if not cleaned_lines and not line:
                continue
            # Skip lines that look like prompts/instructions
            if line.lower().startswith(("transcription:", "cleaned text:", "result:", "formatted", "spoken text:", "cleaned version:")):
                continue
            cleaned_lines.append(line)
        
        cleaned = "\n".join(cleaned_lines).strip()
        
        # Check for hallucination (model generated unrelated content)
        if (not skip_hallucination_check and original_text
                and is_hallucination(original_text, cleaned, model_name=model_name)):
            print("[Post-processing] ⚠ Model hallucinated - using original text")
            return original_text

        return cleaned


# =============================================================================
# llama.cpp CLI Backend (Local - No Python Bindings Required)
# =============================================================================

def _is_reasoning_model(model_path: str) -> bool:
    """Heuristic: does this local model emit <think> reasoning blocks by default?

    Qwen3 / Qwen3.5 are hybrid-reasoning; QwQ, DeepSeek-R1 and *-thinking variants
    too. We must NOT match qwen2.5 (non-reasoning) — hence the explicit qwen3 check.
    """
    name = os.path.basename(model_path or "").lower()
    if any(tok in name for tok in ("qwq", "-r1", "deepseek-r1", "thinking", "reasoning")):
        return True
    # Qwen3's 2507 refresh split the line: *-Instruct-2507 is explicitly
    # NON-thinking (and prefilling an empty <think> block makes it emit EOS
    # immediately on the standard cleanup prompts — no output at all), while
    # *-Thinking-2507 already matched above.
    if "instruct-2507" in name:
        return False
    if "qwen3" in name:  # covers qwen3, qwen3.5, qwen35
        return True
    return False


# GPU post-proc probe budget: a 16-token generation on a healthy GPU finishes well
# under a second (incl. model load); a broken/mismatched Vulkan runs at ~1 tok/s, so
# 16 tokens blow past the timeout (-> CPU fallback). AVX2 CPU is the safety net.
_GPU_PROBE_TIMEOUT = 8.0
_GPU_PROBE_MAX_SECONDS = 5.0

# A CPU-only llama-cpp-python wheel silently ignores n_gpu_layers, so a resident
# in-process model pins cleanup to CPU even when a fast GPU llama-simple subprocess
# is right there. Probe the wheel's offload capability once (cached) so
# _resident_model can step aside and let the subprocess run on the GPU.
_WHEEL_GPU_OFFLOAD = None


def _wheel_supports_gpu_offload() -> bool:
    """True if the installed llama-cpp-python wheel can actually offload to GPU.

    A CPU-only wheel returns False even when n_gpu_layers>0 is requested. Result
    is cached; False (fail-safe) when llama-cpp-python is absent or unintrospectable.
    """
    global _WHEEL_GPU_OFFLOAD
    if _WHEEL_GPU_OFFLOAD is None:
        try:
            from llama_cpp import llama_cpp as _C
            _WHEEL_GPU_OFFLOAD = bool(_C.llama_supports_gpu_offload())
        except Exception:
            _WHEEL_GPU_OFFLOAD = False
    return _WHEEL_GPU_OFFLOAD


# Phi-3 restatement headers: the model re-words them every time ("- Response:",
# "- [Response]:", "*Rewritten text with over-the-top corporate buzzword
# overload:*"), so match the shape — an anchored header word with optional
# markdown/bracket dressing and up to ~80 chars of paraphrase before the colon —
# or the "------" horizontal rule it draws above the restatement. Anchoring to a
# line start or a dash keeps a mid-sentence "…a response: yes" intact.
_RESTATEMENT_RE = re.compile(
    r"(?:(?:^|\n)[ \t]*|[-–—]\s+)"                # line start, or after a dash
    r"[*\[#>\-\s]{0,6}"                           # markdown/bracket dressing
    r"(?:re-?written|response|revised|rewrite)\b"
    r"[^:\n]{0,80}:"                              # paraphrased tail, then colon
    r"|(?:^|\n)[ \t]*[-_=]{6,}",                  # or a horizontal-rule divider
    re.IGNORECASE,
)


# =============================================================================
# Chat templates for local GGUF cleanup models
# =============================================================================
# The local cleanup prompt was historically a RAW COMPLETION prompt ending in
# "Cleaned text:". An instruct model handed that shape never receives its own
# end-of-turn token, which causes two measured defects:
#   (a) it answers by ECHOING the input first — the likeliest continuation of
#       "Text: <X> ... Cleaned text:" is <X> again — and only then produces the
#       real rewrite, so the extractor returns both glued together;
#   (b) generation never terminates, running until -n is exhausted.
# Measured on Qwen3-4B casual/caricature: the input verbatim, then a parody, cut
# mid-word at the token cap (752 chars against n_predict=230).
#
# Wrapping the SAME instruction body in the model's own chat template gives the
# end-of-turn token back: generation stops on EOG and the echo disappears.
# Verified on llama-simple, llama-simple-cpu and resident llama-cpp-python
# (byte-identical output at -n 120 and -n 230 proves EOG, not the cap, stopped it).
#
# Enabled per EXACT model, never by family substring: the catalog ships three Qwen
# models and only Qwen3-4B has been measured across the tone matrix. Qwen 3.5 2B is
# already recorded as inconsistent (config.py) and is a reasoning model whose
# <think> prefill interacts with the template, so it stays on raw completion.
#
# Gemma 3 1B (Normal only) measured 2026-10-26 on 205 captured Normal cleanups:
# the template removed every "Explanation:" note (5 raw), cut the median from
# 1.8 s to 1.2 s and typed fewer answers unchanged (95 vs 120), with no filler
# left behind. Known slip: "Push it to main" became "Push it main".

# name -> (user_prefix, user_suffix, assistant_prefix, control_atoms)
_CHAT_TEMPLATES: Dict[str, tuple] = {
    "chatml": (
        "<|im_start|>user\n",
        "<|im_end|>\n",
        "<|im_start|>assistant\n",
        ("<|im_start|>", "<|im_end|>"),
    ),
    "gemma": (
        "<start_of_turn>user\n",
        "<end_of_turn>\n",
        "<start_of_turn>model\n",
        ("<start_of_turn>", "<end_of_turn>"),
    ),
}

# Keys are _normalize_model_name(Path(filename).stem). Two traps, both of which
# would silently make _chat_template_for() always return None and ship this fix
# INERT while any test reusing the same wrong literal still passed:
#   - the normalizer strips "-_.:" and whitespace, so the key is NOT the readable
#     stem ("Qwen_Qwen3-4B-Instruct-2507-Q4_K_M" -> "qwenqwen34binstruct2507q4km");
#   - ".gguf" must be removed BEFORE normalizing or the extension survives into
#     the key ("...q4kmgguf").
# tests/test_chat_template.py derives the expected key from the shipped catalog
# rather than repeating the literal below, so a rename cannot drift past it.
_CHAT_TEMPLATE_MODELS: Dict[str, str] = {
    # Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf
    "qwenqwen34binstruct2507q4km": "chatml",
    # google_gemma-3-1b-it-Q4_K_M.gguf
    "googlegemma31bitq4km": "gemma",
}

# Models measured on Email, Coding and Text (scripts/tone_eval/modes_eval.py).
# Separate from _CHAT_TEMPLATE_MODELS: Qwen3.5 2B is good at the three modes but
# was never measured with a template on Strong, Personal or the parody.
_MODE_MODELS = ("qwenqwen34binstruct2507q4km", "qwen352bq4km")


def _runs_modes(model_path: str, setting: str = "auto") -> bool:
    """Whether this cleanup model runs the worked-example Email, Coding and Text prompts."""
    if not model_path or str(setting or "auto").strip().lower() == "off":
        return False
    return chat_template_key(model_path) in _MODE_MODELS


_ECHO_TOKEN_RE = re.compile(r"[a-z0-9']+")


def chat_template_key(filename: str) -> str:
    """The `_CHAT_TEMPLATE_MODELS` key for a model filename or path.

    Single source of truth for the stem-then-normalize order, so the allowlist,
    the runtime lookup and the tests cannot disagree about it.
    """
    return _normalize_model_name(Path(str(filename or "")).stem)


def _chat_template_for(model_path: str, setting: str = "auto") -> Optional[tuple]:
    """Return the chat-template tuple for a model, or None for raw completion.

    ``setting`` is the user-facing ``llama_cpp_chat_template`` config value:
    ``"auto"`` consults the validated allowlist, ``"off"`` forces the historical
    raw-completion prompt. There is deliberately no ``"on"`` — a template may only
    be applied to a model that has been measured across the tone matrix.
    """
    if str(setting or "auto").strip().lower() == "off":
        return None
    if not model_path:
        return None
    name = _CHAT_TEMPLATE_MODELS.get(chat_template_key(model_path))
    return _CHAT_TEMPLATES.get(name) if name else None


def strip_control_atoms(text: str, template: Optional[tuple]) -> str:
    """Remove a template's control tokens from text that gets interpolated.

    llama.cpp tokenizes the prompt with parse_special=true, so a literal
    "<|im_start|>system" arriving via dictation or custom vocabulary would open a
    real control turn. Stripping the ATOMS is what closes that — matching the role
    literals ("<|im_start|>user\n") as units would miss every other role.
    No-op on the raw path, which keeps the historical prompt byte-identical.
    """
    if not template or not text:
        return text
    for atom in template[3]:
        text = text.replace(atom, "")
    return text


def _word_spans(text: str) -> list:
    """(word, end_offset) for each alphanumeric token, lowercased."""
    return [(m.group(0), m.end()) for m in _ECHO_TOKEN_RE.finditer(text.lower())]


def strip_echoed_input(gen: str, original_text: str) -> str:
    """Drop a leading verbatim echo of the input from a rewrite-mode generation.

    Template-independent safety net for defect (a) above, and the layer that fixes
    the reported bug even on models with no chat template. The existing rewrite
    loop-guard cannot catch it: that looks for a repeat of the GENERATION's own
    first 8 words, but here the echo comes FIRST and the text after it is
    different, so no repeat exists to match.

    Strips only when the generation OPENS with an aligned, near-complete copy of
    the input AND substantive text follows it — a legitimate answer that merely
    resembles the input is left untouched.

    NOTE: callers must pass the SANITIZED text that was actually interpolated into
    the prompt, not the raw dictation. On adversarial input the echoed prompt has
    its control atoms stripped, so aligning against the unsanitized original would
    fail and the echo would survive.
    """
    if not gen or not original_text:
        return gen
    src = [w for w, _ in _word_spans(original_text)]
    if len(src) < 4:
        return gen  # too short to align confidently
    spans = _word_spans(gen)
    if len(spans) <= len(src):
        return gen  # nothing follows the would-be echo
    head = [w for w, _ in spans[:len(src)]]
    matched = sum(1 for a, b in zip(head, src) if a == b)
    if matched / len(src) < 0.9:
        return gen
    tail = gen[spans[len(src) - 1][1]:].strip()
    # Require a real continuation, not a stray token or trailing punctuation.
    return tail if len(tail.split()) >= 3 else gen


class LlamaCppCliBackend(PostProcessorBackend):
    """
    Local LLM backend using llama.cpp CLI binary (llama-simple).
    Similar to whisper.cpp - calls the binary directly, no Python bindings needed.
    Works with Vulkan GPU acceleration on AMD/Intel/NVIDIA.
    
    Uses llama-simple for batch processing (non-interactive mode).

    For instant post-processing, when llama-cpp-python is importable the model is
    kept RESIDENT in-process (class-level cache) and the same tuned prompt is run
    through it — ~0.2s vs ~1s for a per-call subprocess that reloads the model.
    The subprocess (llama-simple) path remains the fallback when the bindings are
    absent or fail to load, so output is identical and the feature degrades
    gracefully. The Flatpak intentionally ships ONLY the subprocess path (a
    bundled CPU llama-simple at /app/bin): a recent llama.cpp subprocess
    measured FASTER per cleanup (1.4s incl. model load) than a resident
    llama-cpp-python at the same portable-AVX2 baseline (1.7-3.6s, older
    vendored ggml), and it holds no idle RAM — which matters on a Steam Deck
    running a game. Resident shines on from-source installs where pip builds
    llama-cpp-python with -march=native.
    """

    # Resident model cache shared across instances: {(model_path, n_ctx, ngl): Llama}
    _resident_cache: Dict[Any, Any] = {}
    # Bumped by every release under the lock. A load that started before the
    # bump must not publish its model afterward (see _resident_model).
    _residency_epoch = 0
    # Guards resident weights against being freed while inference is using them.
    # Reentrant because release paths may be reached from within a call stack
    # that already holds it.
    _residency_lock = threading.RLock()
    # One-time GPU-post-proc probe result, shared across instances:
    # {(binary, model): True if a GPU cleanup is fast & working}. A broken/mismatched
    # Vulkan either crashes at init or degrades to ~1 tok/s (a 60s hang per dictation);
    # the probe catches both and routes cleanup to the CPU binary instead.
    _gpu_probe: Dict[Any, bool] = {}
    # Keys whose only probe so far was budget-clamped AND failed: stay on CPU
    # without re-probing until a full-time probe (warm-up) settles the verdict.
    _gpu_probe_clamped: set = set()

    def __init__(
        self,
        llama_binary: str = "~/llama.cpp/build/bin/llama-cli",
        model_path: str = "",
        n_ctx: int = 2048,
        n_threads: int = 4,
        n_gpu_layers: int = -1,  # -1 = auto (use all available)
        max_tokens: int = 1024,
        temperature: float = 0.1,
        timeout: int = 60,
        output_tone: str = "professional",
        strong_mode: bool = False,
        caricature_mode: bool = False,
        force_subprocess: bool = False,
        custom_vocabulary: list[str] | None = None,
        chat_template: str = "auto",
        residency: str = "auto",
        total_budget: Optional[float] = None,
    ):
        # When True, skip the resident llama-cpp-python wheel and always use the
        # llama-simple subprocess (see config: post_processing_force_subprocess).
        self.force_subprocess = force_subprocess
        # Resolve the actual CLI binary. Prefer llama-simple (non-interactive,
        # stable stdout format). Be robust to upstream renames (llama.cpp renamed
        # llama-cli -> llama): if the configured binary is the generic CLI name or
        # is missing, search the same directory for a known-good sibling.
        binary_path = os.path.expanduser(llama_binary)
        bin_dir = Path(binary_path).parent
        if binary_path.endswith(("llama-cli", "/llama")) or not Path(binary_path).exists():
            for name in ("llama-simple", "llama-cli", "llama"):
                cand = bin_dir / name
                if cand.exists():
                    binary_path = str(cand)
                    break

        self.llama_binary = binary_path
        self.model_path = os.path.expanduser(model_path) if model_path else ""
        self.n_ctx = n_ctx
        self.n_threads = n_threads
        self.n_gpu_layers = n_gpu_layers
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.timeout = timeout
        # Tone is threaded in from config so the CLI path applies real per-tone
        # guidance instead of collapsing every styled tone onto one generic prompt.
        self.output_tone = output_tone or "professional"
        # Whisper receives these terms for recognition; cleanup receives the same
        # terms so every output style preserves their exact spelling/capitalization.
        self.custom_vocabulary = _normalized_custom_vocabulary(
            {"custom_vocabulary": custom_vocabulary or []}
        )
        # Thread the intensity through from config so the Strong toggle and the
        # caricature easter egg actually change the prompt (they were previously
        # accepted but ignored — every styled tone collapsed onto standard output).
        # BUT apply the same model-tier cap that build_prompt() uses: a 1B/2B model
        # can't honor strong/caricature (it leaks the guide text into the output or
        # over-rewrites), so those downgrade to standard on small models and only
        # truly fire on 3B+ / cloud backends. Keeps the CLI path consistent with the
        # rest of the app instead of feeding raw strong guidance to a tiny model.
        requested = (
            "caricature" if caricature_mode
            else "strong" if strong_mode
            else "standard"
        )
        self.intensity = requested
        if requested != "standard" and self.model_path:
            try:
                compat = get_model_compatibility(
                    Path(self.model_path).stem, self.output_tone, requested,
                    False, backend="llama_cpp",
                )
                self.intensity = compat["auto_adjustments"].get("intensity", requested)
            except Exception:
                pass  # best-effort: fall back to the requested intensity
        # Reasoning models (Qwen3/3.5, QwQ, R1) emit <think> blocks by default and
        # would spend the token budget reasoning instead of answering. Detected here
        # so build_cli_prompt can pre-fill an empty think block to suppress it.
        self.is_reasoning = _is_reasoning_model(self.model_path)
        # Chat template for this exact model, or None for the historical raw
        # completion prompt. Resolved once so process(), warm_up() and the
        # eval-only probe all agree on the prompt shape.
        self.chat_template_setting = chat_template
        self.template = _chat_template_for(self.model_path, chat_template)
        # "email", "coding" or "text" when this style runs as a mode on this model.
        self.mode = (modes.mode_for(self.output_tone, self.intensity)
                     if _runs_modes(self.model_path, chat_template) else None)
        # Residency policy for the llama-server fast path (config:
        # llama_cpp_residency). force_subprocess still wins over all of it — the
        # eval harness relies on that to pin the deterministic one-shot path.
        self.residency = str(residency or "auto").strip().lower()
        # The switch this configuration was read under: a llama-server start
        # for it after a CPU/GPU or model switch would load the wrong mode.
        try:
            from wayfinder.core.llama_server import LlamaServerManager
            self._llama_load_epoch = LlamaServerManager.load_epoch()
        except Exception:
            self._llama_load_epoch = None
        # Derived from the app's PROCESSING watchdog when the caller knows it,
        # so the ceiling tracks a user who has changed processing_timeout_secs
        # instead of silently staying at a constant that no longer fits.
        if total_budget is not None:
            try:
                # Honored EXACTLY: any re-floor here (10s originally, then
                # 0.1s) hands some watchdog a ceiling above itself — the exact
                # inversion _cleanup_budget_from() exists to prevent. Only a
                # non-positive value is rejected (it would disable every rung).
                value = float(total_budget)
                if value > 0:
                    self.CLEANUP_TOTAL_BUDGET = value
            except (TypeError, ValueError):
                pass

    def get_name(self) -> str:
        return "llama.cpp CLI (Local)"

    def is_available(self) -> bool:
        """Check if llama binary exists and model exists."""
        if not Path(self.llama_binary).exists():
            return False
        if not self.model_path:
            return False
        return Path(self.model_path).exists()

    def _resident_cache_key(self):
        """The key _resident_model() files this config under — shared, so the
        identity re-checks below provably compare against the same slot."""
        ngl = 99 if self.n_gpu_layers == -1 else self.n_gpu_layers
        return (self.model_path, self.n_ctx, ngl)

    def _resident_model(self):
        """Return a resident llama-cpp-python model (cached), or None if unavailable.

        Keeping the model loaded is what makes post-processing instant — the
        ~1.5GB-or-less model is paid for once, not per dictation. Returns None
        when llama-cpp-python isn't importable (e.g. a from-source install
        without it), so callers fall back to the subprocess path.
        """
        # "Save memory" means exactly that: nothing held between dictations.
        # Checking only force_subprocess left the llama-cpp-python wheel loading
        # and CACHING the model regardless, so the setting freed nothing — and
        # the startup warm-up loaded it proactively.
        if getattr(self, "residency", "auto") == "save_memory":
            return None
        # Honor the explicit opt-out before touching the import: a host may have a
        # slow CPU-only wheel but a fast GPU/AVX2 `llama-simple` subprocess.
        if getattr(self, "force_subprocess", False):
            return None
        try:
            from llama_cpp import Llama
        except ImportError:
            return None
        if not self.model_path or not Path(self.model_path).exists():
            return None
        ngl = 99 if self.n_gpu_layers == -1 else self.n_gpu_layers
        # A CPU-only wheel ignores n_gpu_layers and would run Gemma on CPU. When
        # GPU layers are requested, step aside so process() uses the GPU-capable
        # llama-simple subprocess instead of forcing a CPU wheel. Keep the
        # resident path when the wheel can truly offload (warm, no per-call
        # spawn) or when CPU is explicitly chosen (ngl == 0).
        if ngl > 0 and not _wheel_supports_gpu_offload():
            return None
        key = self._resident_cache_key()
        with LlamaCppCliBackend._residency_lock:
            model = LlamaCppCliBackend._resident_cache.get(key)
            epoch = LlamaCppCliBackend._residency_epoch
            if model is None and _key_is_wedged_locked(
                    LlamaCppCliBackend._resident_cache, key):
                # An earlier timeout on this config is still inside the
                # weights; reloading would wedge again and pin another copy.
                return None
        if model is None:
            # Not for a dictation retired meanwhile, during the lock wait
            # above included (Sol mac r10).
            _check_dictation()
            try:
                model = Llama(
                    model_path=self.model_path, n_ctx=self.n_ctx,
                    n_threads=self.n_threads, n_gpu_layers=ngl, verbose=False,
                )
            except Exception as e:
                print(f"[Post-processing] Resident model load failed ({e}); using CLI subprocess")
                return None
            with LlamaCppCliBackend._residency_lock:
                if LlamaCppCliBackend._residency_epoch != epoch:
                    # Released while we were loading. Publishing now would
                    # resurrect weights "Save memory" (or a model/GPU switch)
                    # just swept — and identity re-checks cannot catch it,
                    # because a model that inserts itself IS the cached one.
                    # No one else holds this object, so closing here is safe.
                    try:
                        close = getattr(model, "close", None)
                        if callable(close):
                            close()
                    except Exception:
                        pass
                    return None
                LlamaCppCliBackend._resident_cache[key] = model
        return model

    @classmethod
    def release_resident_models(cls) -> None:
        """Drop every cached llama-cpp-python model and free its memory.

        The cache is keyed by (model_path, n_ctx, n_gpu_layers), so a model
        change or a GPU toggle does not replace an entry -- it ADDS one, and the
        old multi-GB model stays resident behind a key nothing will ask for
        again. Stopping the external llama-server does not touch this at all:
        they are two different residency mechanisms, and "Save memory" has to
        release both to mean anything.
        """
        with LlamaCppCliBackend._residency_lock:
        # The lock must span the close() calls, not just the swap:
        # freeing weights is the part that races an in-flight inference.
            cls._residency_epoch += 1
            _sweep_quarantine_locked()
            # In place for the same reason as the twin release above: the
            # wedge guard matches caches by object identity.
            cache = dict(cls._resident_cache)
            cls._resident_cache.clear()
            for model in cache.values():
                # llama-cpp-python frees the weights in close() on versions that
                # have it, and in __del__ everywhere else; the clear() below is what
                # drops the last reference in that case.
                try:
                    close = getattr(model, "close", None)
                    if callable(close):
                        close()
                except Exception:
                    pass
            cache.clear()
        gc.collect()

    def _cpu_sibling(self) -> Optional[str]:
        """The dedicated CPU llama-simple next to the (Vulkan) binary, if present.

        The Flatpak ships ``llama-simple-cpu`` for exactly this fallback: a Vulkan
        build can SIGSEGV at ggml-vulkan init even with ``-ngl 0`` (the crash is
        before the flag is honored — the same reason whisper needs whisper-server-cpu),
        so CPU fallback needs a separately-built CPU binary, not the Vulkan one.
        """
        cand = self.llama_binary.replace("llama-simple", "llama-simple-cpu")
        return cand if cand != self.llama_binary and Path(cand).exists() else None

    def _probe_gpu_ok(self, ngl: int, budget: Optional[float] = None) -> Optional[bool]:
        """One tiny GPU generation. False if Vulkan crashes (rc != 0) or degrades to
        ~1 tok/s (times out) — the 60s-hang case the Flatpak used to dodge by staying
        CPU-only. Isolated in a subprocess so a Vulkan-init crash can't take us down.
        budget clamps the probe's subprocess timeout to the caller's remaining
        cleanup budget so a first-ever probe cannot blow the dictation's ceiling.

        None means no verdict: admission either expired before spawn or left
        too little execution time to judge the GPU after a timeout.
        """
        if not self.model_path or not Path(self.model_path).exists():
            return False
        import time as _t
        # No floor: callers refuse to probe at all below 0.5s of budget, so a
        # clamp here never exceeds what the dictation actually has left.
        limit = _GPU_PROBE_TIMEOUT if budget is None \
            else min(_GPU_PROBE_TIMEOUT, budget)
        t0 = _t.monotonic()
        wall_start = _t.time()
        try:
            r = run_tracked(
                [self.llama_binary, "-m", self.model_path, "-ngl", str(ngl), "-n", "16", "warm up"],
                capture_output=True, text=True, timeout=limit,
                env=bundle_binary_env(),
                **_NO_WINDOW,
            )
        except HelpersClosed:
            raise   # Quit, not the GPU: _subprocess_target caches no verdict
        except HelperNotStarted:
            return None   # nothing ran: no verdict either way (Sol mac r20)
        except subprocess.TimeoutExpired as exc:
            if helper_budget_shortened(exc, _GPU_PROBE_MAX_SECONDS, deadline=t0 + limit):
                return None
            return False
        except Exception:
            return False
        spawned_at = getattr(r, "spawned_at", None)
        fallback = (_t.monotonic() - spawned_at if isinstance(spawned_at, (int, float))
                    else _t.time() - wall_start)
        return r.returncode == 0 and helper_elapsed(r, fallback) < _GPU_PROBE_MAX_SECONDS

    def _subprocess_target(self, deadline: Optional[float] = None) -> tuple:
        """Return ``(binary, ngl)`` for the subprocess cleanup, with a cached one-time
        GPU probe + CPU-binary fallback — the llama mirror of the whisper-server
        GPU->CPU ladder. GPU machines get fast cleanup; broken-Vulkan hosts (e.g. an
        older Steam Deck Mesa) auto-route to the bundled CPU binary instead of hanging.
        deadline (time.monotonic()) bounds the first-ever probe when given, so a
        cold probe cannot blow the caller's cleanup budget."""
        requested = 99 if self.n_gpu_layers == -1 else self.n_gpu_layers
        if requested == 0:
            # AppImage/Flatpak ship a separately linked CPU executable. Prefer
            # it for an explicit CPU request because Vulkan can initialize (and
            # crash) before a GPU-layer flag is honored. This guarantees that a
            # Free or unchecked-GPU run never launches the GPU-capable binary.
            return self._cpu_sibling() or self.llama_binary, 0
        # Keyed by the REQUESTED layer count too: a verdict for 10 layers says
        # nothing about 99, and reusing it either skips a needed probe or
        # condemns a viable partial offload.
        key = (self.llama_binary, self.model_path, requested)
        cache = LlamaCppCliBackend._gpu_probe
        if key not in cache:
            budget = None
            if deadline is not None:
                budget = deadline - time.monotonic()
                if budget < 0.5:
                    # No room to launch a probe subprocess. CPU for THIS call,
                    # and no cached verdict — a probe that never ran cannot
                    # condemn the GPU.
                    return (self._cpu_sibling() or self.llama_binary), 0
                if key in LlamaCppCliBackend._gpu_probe_clamped:
                    # One clamped probe per key already failed; re-probing on
                    # every dictation would tax each one for nothing. Stay on
                    # CPU until a FULL-time probe (deadline=None — warm-up)
                    # settles the verdict.
                    return (self._cpu_sibling() or self.llama_binary), 0
            ok = self._probe_gpu_ok(requested, budget=budget)
            # A retirement during the probe may have stopped it: no verdict.
            _check_dictation()
            if ok is None:
                # The deadline passed before the probe helper was ever
                # spawned (HelperNotStarted): no verdict, not a GPU failure.
                # CPU for THIS call only — nothing cached, and not counted
                # as a clamped probe, so an unhurried call still probes
                # fresh (Sol mac r20).
                return (self._cpu_sibling() or self.llama_binary), 0
            if not ok and budget is not None and budget < _GPU_PROBE_TIMEOUT:
                # A budget-clamped failure may be the clamp, not the GPU.
                # Don't poison the cache — but remember the burn, so this key
                # probes at most once per session under a clamp.
                LlamaCppCliBackend._gpu_probe_clamped.add(key)
                print("[Post-processing] GPU probe out of budget — CPU for this cleanup")
                return (self._cpu_sibling() or self.llama_binary), 0
            cache[key] = ok
            LlamaCppCliBackend._gpu_probe_clamped.discard(key)
            if not cache[key]:
                print("[Post-processing] GPU llama unavailable/slow — using CPU for cleanup")
        if cache[key]:
            return self.llama_binary, requested
        return (self._cpu_sibling() or self.llama_binary), 0

    def bind_to_epoch(self, epoch: Optional[int]) -> None:
        """Tie llama-server starts to the epoch the config was read under, for
        a backend built later than that (see llama_server.LOAD_EPOCH_KEY)."""
        if epoch is not None:
            self._llama_load_epoch = epoch

    def warm_up(self) -> None:
        """Load the resident model + build the compute graph so the first real
        dictation is instant. Runs a real (tiny) cleanup prompt, not a 1-token
        poke: llama.cpp builds compute graphs per batch shape on first use, and
        a trivial warm-up left the FIRST real dictation paying ~4s of graph and
        prompt-cache build (measured in the Flatpak) while later calls took
        ~0.2s. A representative prompt moves that cost into this background
        warm-up. Safe in a background thread; never raises."""
        try:
            model = self._resident_model()
            if model is not None:
                prompt = self.build_cli_prompt(
                    "warm up", self.output_tone, self.intensity, self.template
                )
                # Same lock + identity re-check as the dictation path: release
                # can fire between the lookup above and this call, and a closed
                # model must never be entered. Skipping the warm-up costs only
                # the cost it would have pre-paid.
                with LlamaCppCliBackend._residency_lock:
                    if LlamaCppCliBackend._resident_cache.get(
                            self._resident_cache_key()) is model:
                        # Bounded: a hung warm-up would otherwise hold the
                        # residency lock forever and block every dictation.
                        from wayfinder.utils.timeout import (
                            run_with_timeout, CallTimeout)
                        try:
                            run_with_timeout(
                                model, self.CLEANUP_TOTAL_BUDGET,
                                prompt, max_tokens=8, temperature=0.0)
                        except CallTimeout as ct:
                            _quarantine_model_locked(
                                LlamaCppCliBackend._resident_cache,
                                self._resident_cache_key(), model,
                                getattr(ct, "worker", None))
            elif self._server_enabled():
                # Resident-server path: start it AND run one real generation. The
                # start alone only loads weights; the same graph/prompt-cache cost
                # described above still lands on the first dictation otherwise.
                # MEASURED: cold spawn + load + first request is ~0.99s, warm is
                # ~0.15s — this moves that whole second into the background thread
                # so the user never pays a cold start.
                prompt = self.build_cli_prompt(
                    "warm up", self.output_tone, self.intensity, self.template
                )
                # Bounded like any other rung. Warm-up runs on a background
                # thread, but an unbounded ensure() would block on the lock for
                # as long as a competing startup wanted to hold it.
                warm_deadline = time.monotonic() + self.CLEANUP_TOTAL_BUDGET
                if self._server_generate(
                        prompt, 8,
                        deadline=min(time.monotonic() + self.SERVER_ACQUIRE_BUDGET,
                                     warm_deadline),
                        overall_deadline=warm_deadline) is None:
                    # Server unavailable — the first dictation will use the CLI, so
                    # resolve its binary now rather than probing live.
                    self._subprocess_target()
            else:
                # Subprocess path (Flatpak / force_subprocess / no wheel): run the GPU
                # probe now so the FIRST dictation already lands on the right binary
                # (GPU or CPU-fallback) instead of paying the probe — or a 60s hang — live.
                self._subprocess_target()
        except Exception as e:
            print(f"[Post-processing] Warm-up skipped: {e}")
    
    def _token_budget(self, text: str) -> int:
        """Generation ceiling for one cleanup.

        The old formula multiplied CHARACTERS by 0.8/1.6 and used the result as a
        TOKEN count — English runs ~4 chars/token, so it over-allocated ~4x (296
        tokens for an 87-token answer). That is only a ceiling, never the stopping
        mechanism (the chat template's end-of-turn token is), but an inflated
        ceiling is what let an untemplated model ramble instead of being cut early.

        Floors are unchanged: 192 for caricature, 64 otherwise.
        """
        est_in = max(1, len(text) // 4)
        if self.intensity == "caricature":
            # Emojis and CAPS are token-hungry and the parody expands the text.
            #
            # Floor stays 192. Raising it to 320 was TESTED and bought nothing:
            # the same 3 of 18 corpus samples still hit the cap, the output just
            # got longer (795 vs 539 bytes). Those 3 are degenerate greedy loops
            # ("a level 10000000000000..."), not length overruns — llama-simple
            # exposes no sampling flags, so the subprocess path cannot apply the
            # repetition/temperature pressure that would break them. See the
            # rewrite-mode loop guard in _extract_cli_output, which cleans up the
            # visible output when this happens.
            return min(self.max_tokens, max(192, int(est_in * 3.0)))
        return min(self.max_tokens, max(64, int(est_in * 1.6)))

    # ---- resident llama-server fast path -------------------------------
    #
    # Sits between the in-process wheel and the per-call subprocess: the wheel is
    # fastest when llama-cpp-python is importable, but it is absent in the
    # Flatpak/AppImage, where every dictation previously reloaded the model.

    def _server_enabled(self) -> bool:
        """Whether this cleanup may use the resident server."""
        if getattr(self, "force_subprocess", False):
            return False  # the eval harness pins the deterministic one-shot path
        return getattr(self, "residency", "auto") in ("auto", "instant")

    def _sampling_profile(self) -> dict:
        """Sampling for the server path, by intensity.

        Caricature needs heat (greedy parody is flat) AND repetition pressure:
        MEASURED, the greedy subprocess path fell into degenerate loops on 3 of
        18 corpus samples and burned the entire token budget. llama-simple has no
        sampling flags, so this is only expressible here.
        """
        if getattr(self, "mode", None):
            # Copying what was said IS repetition: a penalty makes the model
            # swap a repeated name or path for something else.
            return {"temperature": 0.0, "repeat_penalty": 1.0, "repeat_last_n": 0, "top_p": 1.0}
        if self.intensity == "caricature":
            return {"temperature": max(self.temperature, 0.8),
                    "repeat_penalty": 1.15, "repeat_last_n": 128, "top_p": 0.95}
        return {"temperature": self.temperature,
                "repeat_penalty": 1.1, "repeat_last_n": 64, "top_p": 0.95}

    def _guard_threshold(self) -> float:
        """Minimum meaningful-word overlap before a cleanup is called a hallucination.

        0.12 for strong, not 0.15: MEASURED over the 198-row tone matrix, faithful
        strong rewrites reach 0.143 overlap on slang-heavy input, where the rewrite
        legitimately replaces nearly every content word ("thats tight bro / stoked
        / demo" -> "exceeded expectations / highly positive / demonstration"). At
        0.15 that correct rewrite was discarded and the user got their raw slang
        back instead. 0.12 rejects 0 of 90 measured-good strong rewrites while
        still catching 88% of unrelated content; 0.15 bought 4 more points of
        catch rate at the cost of a visible false rejection.

        What this actually is: a NEAR-ZERO LEXICAL OVERLAP filter. Not a fidelity
        check, and weaker than "catastrophic-failure floor" would suggest — it is
        set recall, so a single shared meaningful word carries a short output
        past any of these thresholds. MEASURED: "deploy the payment service after
        lunch" -> "The payment was stolen by an attacker." is accepted at 0.12,
        0.15 AND 0.25, because "payment" appears in both. Raising the threshold
        does not fix that either: the two populations genuinely overlap (truly
        unrelated output reaches 1.0 overlap, p90 = 0.143), so no value separates
        them. It catches near-zero-overlap output and nothing subtler.
        Caricature stays exempt.

        Read by the eval harness for its fingerprint — keep this the only site.
        """
        if self.intensity == "strong":
            return 0.12
        if (self.output_tone or "") == "professional":
            # Professional is DEFINED to replace slang, so its overlap is
            # structurally low for exactly the input the tone exists to fix —
            # the same conflict strong mode has, one tier milder. MEASURED:
            # gemma-3-1b (the default free-tier model) cleaned "oh thats tight
            # bro nice" to "Oh, that's quite good." — correct — and scored 0.200,
            # so at 0.25 the guard discarded it and returned the raw slang.
            # Across the 18 professional/standard matrix rows on Qwen3-4B the
            # good outputs score 0.400-1.000, so 0.15 clears every measured-good
            # result while still rejecting the unrelated-content case (0.000).
            #
            # NOT done as a short-input exemption, which was tried and was wrong:
            # "I need to buy groceries this afternoon" has only 4 meaningful
            # words, and skipping the verdict there let a genuine hallucination
            # through (tests/test_postprocessor.py::test_completely_unrelated_response).
            return 0.15
        return 0.25

    # Budget for acquiring a server while a dictation is WAITING. The app's
    # PROCESSING watchdog fires at 120s and bumps the session generation, which
    # DISCARDS the cleaned text rather than merely delaying it — so the server
    # path plus its CLI fallback must finish well inside that. The background
    # warm-up passes no deadline, because nobody is waiting on it.
    SERVER_ACQUIRE_BUDGET = 20.0
    # Wall-clock ceiling for EVERYTHING cleanup does, fallbacks included.
    # The app arms a 120s PROCESSING watchdog covering transcription AND
    # cleanup, and firing it DISCARDS the result -- so an unbounded fallback
    # ladder does not merely run long, it loses the user's dictation after
    # having successfully cleaned it. Worst case used to be ~128s on its own
    # (20 acquire + 30 request + 10 kill + 8 GPU probe + 60 CLI). Half the
    # watchdog is reserved here; the other half is transcription's. Running out
    # returns the raw text, which is the correct degradation.
    CLEANUP_TOTAL_BUDGET = 60.0

    def _server_generate(self, prompt: str, n_predict: int,
                         deadline: Optional[float] = None,
                         overall_deadline: Optional[float] = None) -> Optional[dict]:
        """Run one cleanup on the resident server, or None to fall through.

        Returns None (never raises) for every failure mode — missing binary,
        start failure, HTTP error — so an unavailable server degrades to the
        subprocess path instead of breaking dictation.
        """
        if not self._server_enabled():
            return None
        import socket
        try:
            from wayfinder.core.llama_server import (
                LlamaServerError, LlamaServerManager, LlamaServerSuperseded,
                resolve_server_binary,
            )
        except Exception:
            return None

        # Same -1 -> 99 mapping the subprocess path uses, then the LITERAL layer
        # count is passed through: collapsing it to a bool turned a deliberate
        # partial offload (say 10 layers) into "all layers".
        requested_ngl = 99 if self.n_gpu_layers == -1 else self.n_gpu_layers
        binary = resolve_server_binary(self.llama_binary, use_gpu=requested_ngl != 0)
        if not binary:
            return None  # server not bundled in this build
        served = None   # the child this request reached, for a bound restart
        _check_dictation()
        try:
            # Pass the port ensure() returned rather than letting complete()
            # re-read the class attribute: a concurrent shutdown (Quit, GPU
            # toggle, model switch — all on the Tk thread while dictation runs on
            # a worker) would otherwise zero it between the two calls.
            port = LlamaServerManager.ensure(
                binary=binary, model_path=self.model_path, n_ctx=self.n_ctx,
                n_threads=self.n_threads, n_gpu_layers=requested_ngl,
                deadline=deadline,
                load_epoch=getattr(self, "_llama_load_epoch", None),
                retired=_retired_dictation,
            )
            served = LlamaServerManager.serving()
            _check_dictation()   # retired during the start: no request for it
            # `deadline` bounds only STARTUP. The generation itself is bounded
            # by the shared cleanup budget, so a server that accepts the socket
            # and then stalls cannot spend the fallback ladder's whole allowance.
            req_timeout = None
            if overall_deadline is not None:
                req_remaining = overall_deadline - time.monotonic()
                if req_remaining <= 0:
                    return None      # out of budget: fall through to the CLI rung
                req_timeout = min(LlamaServerManager.REQUEST_TIMEOUT, req_remaining)
            # Ownership is re-proved per request: the startup check cannot speak
            # for a connection opened later. Cheap next to the request itself.
            # Bound to the child ensure() handed out, and sent with that child's
            # key: a replacement on the same port refuses it rather than
            # answering a request another child's failure would be pinned to.
            if not LlamaServerManager.still_ours(port, served):
                raise LlamaServerError(
                    f"port {port} is no longer proven to be our server")
            _check_dictation()   # the proof can wait on the server: no prompt then
            out = LlamaServerManager.complete(
                prompt=prompt, n_predict=n_predict, port=port,
                timeout=req_timeout, child=served,
                **self._sampling_profile(),
            )
            # Label from what the server was ACTUALLY spawned with, so a GPU
            # request that degraded to a CPU rung does not report as GPU.
            out["_spawned_ngl"] = LlamaServerManager.spawned_gpu_layers()
            # Retired during the request: its late answer ends no failure
            # streak either (Sol mac r11).
            _check_dictation()
            LlamaServerManager.note_success(served)
            return out
        except LlamaServerSuperseded:
            # A switch or shutdown cancelled the start: not a failure, so it
            # must not count toward the restart that would stop the new mode.
            # A retirement cancelled it: nothing to fall back to either.
            _check_dictation()
            if LlamaServerManager._closed:
                print("[Post-processing] llama-server start refused: Aura is shutting down")
            else:
                print("[Post-processing] llama-server start cancelled by a settings "
                      "change - this cleanup uses the per-call CLI")
            return None
        except Exception as e:
            # Retired meanwhile: no restart, no failure counted, no fallback.
            _check_dictation()
            if served is not None:
                # Attributed by the child the request reached, not by the
                # switch count: a switch whose new mode reused that child left
                # it published, so its failure is still its own to recover.
                if LlamaServerManager.replaced(served):
                    # Stopped or replaced while the request ran: that stop
                    # failed the request, and the replacement is not the
                    # server that failed.
                    print("[Post-processing] llama-server replaced during the "
                          "request - this cleanup uses the per-call CLI")
                    return None
            else:
                load_epoch = getattr(self, "_llama_load_epoch", None)
                if load_epoch is not None and LlamaServerManager.load_epoch() != load_epoch:
                    # No child reached, and a switch landed after the start: the
                    # stop that came with it is what failed this request, and
                    # counting it would count against the new mode's server.
                    print("[Post-processing] llama-server request cut off by a "
                          "settings change - this cleanup uses the per-call CLI")
                    return None
            # A server that accepted the connection but never answered is wedged;
            # leaving it up means every future dictation pays the same timeout.
            # Drop it so the next one respawns, and serve THIS one from the CLI.
            if isinstance(e, (socket.timeout, TimeoutError)) or \
                    isinstance(getattr(e, "reason", None), (socket.timeout, TimeoutError)):
                print("[Post-processing] llama-server timed out - restarting it")
                # Off this thread: restart() can wait ~5s for the lock plus
                # ~10s terminating a wedged child, and this path already sits
                # deep inside the caller's budget. It stops only the child that
                # timed out, never a replacement a switch started meanwhile.
                threading.Thread(
                    target=LlamaServerManager.restart,
                    args=(served, _dictation_cancelled()), daemon=True,
                    name="llama-server-restart",
                ).start()
            else:
                # A live server that keeps failing (HTTP 500, malformed JSON)
                # passes the poll()+identity reuse check forever, so every later
                # dictation would pay the failure before falling back. Bounded so
                # a one-off blip does not thrash a multi-GB model reload either.
                restarted = LlamaServerManager.note_failure(served, _dictation_cancelled())
                print(f"[Post-processing] llama-server unavailable "
                      f"({type(e).__name__}: {e}) - falling back to per-call CLI"
                      + (" (restarting it)" if restarted else ""))
            return None

    def _probe_raw(self, text: str, n_predict: int) -> tuple:
        """EVAL-ONLY: run one subprocess cleanup and return the RAW continuation.

        Returns ``(raw_stdout_bytes, effective_n, resolved_cmd)``. Never called on
        the production path.

        The tone-eval termination gate needs to prove generation stopped on
        end-of-turn rather than at the token cap. It cannot use process(): that
        returns only the extracted text, and _extract_cli_output truncates at cut
        markers, paragraph breaks, restatement headers and terminal punctuation —
        so an N-token and a 2N-token generation can normalize to identical FINAL
        text while the raw generations differ. This returns stdout BEFORE any
        extraction, as bytes (production decodes with errors="replace" because a
        capped generation can end mid-codepoint, and comparing those decoded
        strings is lossy).

        Uses process()'s own resolution — same prompt, binary, -ngl, model, env —
        so the probe measures the configured path, not an approximation.
        """
        prompt = self.build_cli_prompt(text, self.output_tone, self.intensity, self.template)
        binary, ngl = self._subprocess_target()
        cmd = [binary, "-m", self.model_path, "-ngl", str(ngl),
               "-n", str(n_predict), prompt]
        result = subprocess.run(
            cmd, capture_output=True, timeout=self.timeout, env=bundle_binary_env(),
            **_NO_WINDOW,
        )
        raw = result.stdout
        marker = prompt.encode("utf-8", "replace")
        idx = raw.find(marker)
        continuation = raw[idx + len(marker):] if idx != -1 else raw
        return continuation, n_predict, cmd

    def build_cli_prompt(self, text: str, tone: str = "minimal", intensity: str = "standard",
                         template: Optional[tuple] = None) -> str:
        """
        Build a compact prompt optimized for llama-simple CLI.

        Pure function (no subprocess) so it can be unit-tested without a model.
        Pulls per-tone guidance from the shared TONE_GUIDANCE/FORMATTING_RULES/
        FILLER_RULES dicts so the CLI path applies the SAME tone steering as the
        python-bindings path — the dicts are the single source of truth.

        The format stays a single 'Cleaned text:' completion marker (which the
        stdout parser depends on). Standard intensity leads with a hard "keep
        ~90%, don't rewrite" guard so a 2B/1B model treats the tone as a guide,
        not a rewrite license. Strong and caricature get REWRITE templates —
        wrapping their guidance in the don't-rewrite guard contradicted the
        instructions and collapsed both modes onto standard-looking output.
        (Intensity is already model-tier-capped in __init__, so these templates
        only ever reach 3B+ models.)
        """
        # Anything interpolated into a templated prompt is tokenized with
        # parse_special=true, so control atoms in dictated speech or custom
        # vocabulary must be neutralized before assembly. No-op when template is
        # None, which keeps the raw prompt byte-identical to the historical one.
        text = strip_control_atoms(text, template)

        mode = getattr(self, "mode", None)
        if mode and mode == modes.mode_for(tone, intensity):
            atoms = _CHAT_TEMPLATES["chatml"]
            return modes.chatml_prompt(
                modes.chat_turns(mode, strip_control_atoms(text, atoms),
                                 [strip_control_atoms(t, atoms) for t in self.custom_vocabulary]),
                skip_thinking=getattr(self, "is_reasoning", False))

        if tone == "minimal" and intensity != "caricature":
            # Minimal: just remove um/uh/ah - use clear instruction format
            prompt = f"""Task: Remove only filler sounds (um, uh, ah, er) from the text below. Keep every other word and the original order. Output ONLY the cleaned text, nothing else.

Text: {text}

Cleaned text:"""
        elif intensity == "caricature":
            guidance = get_tone_guidance(tone, intensity)
            formatting = get_formatting_rules(tone, intensity)
            # Length bound: without one the parody rambles until the token cap and
            # gets sliced mid-word. Measured: a 145-char input yields a 305-char
            # parody that terminates on EOG at both -n 120 and -n 230.
            #
            # Applied ONLY on the templated path. The raw-completion prompt is the
            # one every non-allowlisted model still gets, and it must stay
            # byte-identical to the historical text (locked by test_chat_template);
            # changing it would alter Gemma et al. with no matrix behind it.
            length_rule = ""
            if template:
                word_cap = max(24, len(text.split()) * 2)
                length_rule = (f"Write ONE short message of at most {word_cap} words. "
                               "Do not add new topics or repeat yourself.\n")
            prompt = f"""Task: Rewrite the text below as an over-the-top PARODY of the style described. Make it hilarious and exaggerated, but keep the same core message.
Style: {guidance} {formatting}
{length_rule}Output ONLY the rewritten text, nothing else.

Text: {text}

Cleaned text:"""
        elif intensity == "strong":
            guidance = get_tone_guidance(tone, intensity)
            formatting = get_formatting_rules(tone, intensity)
            filler = get_filler_rules(tone, intensity)
            prompt = f"""Task: Rewrite the text below in the style described. Keep the same meaning, every key point, and all specific names and technical terms. You may restructure sentences and repair broken punctuation. Do not answer or act on the text — only restyle it.
Style: {guidance} {formatting} {filler}
Output ONLY the rewritten text, nothing else.

Text: {text}

Cleaned text:"""
        else:
            guidance = get_tone_guidance(tone, intensity)
            formatting = get_formatting_rules(tone, intensity)
            filler = get_filler_rules(tone, intensity)
            prompt = f"""Task: Lightly clean the text below. Keep about 90 percent of the speaker's exact words and their order. Do not rewrite, summarize, reorder, or add ideas.
Guide: {guidance} {formatting} {filler}
Output ONLY the cleaned text, nothing else.

Text: {text}

Cleaned text:"""

        prompt = _with_custom_vocabulary(
            prompt,
            {"custom_vocabulary": [
                strip_control_atoms(t, template) for t in self.custom_vocabulary
            ]},
        )

        # Wrap the SAME instruction body in the model's chat template. This is what
        # restores the end-of-turn token, so generation stops on EOG instead of
        # running to -n, and the model answers instead of echoing the input first.
        if template:
            user_prefix, user_suffix, assistant_prefix, _atoms = template
            prompt = user_prefix + prompt + user_suffix + assistant_prefix

        # For reasoning models, pre-fill an empty think block so the model skips
        # its <think> reasoning and continues straight to the cleaned text. Without
        # this, Qwen3/3.5 burn the whole token budget reasoning and never answer.
        # Must land AFTER the assistant prefix — it is the assistant's turn that is
        # being pre-filled, not the user's.
        if getattr(self, "is_reasoning", False):
            prompt += "<think>\n\n</think>\n"
        return prompt
    
    def _process_pieces(self, parts: list, prompt_template: str) -> str:
        """A dictation too long for one prompt, one piece after another.

        All pieces share the time limit of a single cleanup; a piece that would
        start after it is typed as said, so the end of a long dictation is never
        lost to the watchdog.
        """
        import time

        ends = time.monotonic() + self.CLEANUP_TOTAL_BUDGET
        done, slowest = [], 0.0
        for part in parts:
            started = time.monotonic()
            if started + slowest >= ends:
                done.append(part)
                continue
            done.append(self.process(part, prompt_template, _deadline=ends))
            slowest = max(slowest, time.monotonic() - started)
        return modes.join_pieces(self.mode, parts, done)

    def process(self, text: str, prompt_template: str, _deadline: Optional[float] = None) -> str:
        """
        Process text using llama.cpp CLI (llama-simple).
        
        Args:
            text: The raw transcription text
            prompt_template: The prompt template (used for tone detection)
            
        Returns:
            Cleaned/formatted text
        """
        import subprocess
        import time
        
        if not self.is_available():
            if not Path(self.llama_binary).exists():
                raise PostProcessingError(
                    f"llama binary not found: {self.llama_binary}. "
                    "Build llama.cpp or update the path in settings."
                )
            raise PostProcessingError(
                f"Model file not found: {self.model_path}. "
                "Download a GGUF model (e.g., Qwen2.5-1.5B-Instruct)."
            )
        
        if not text or not text.strip():
            return text

        if getattr(self, "mode", None):
            parts = modes.pieces(text)
            if len(parts) > 1:
                return self._process_pieces(parts, prompt_template)
        
        try:
            # Route by the explicit tone threaded in from config. This is the fix
            # for the old bug where every styled tone collapsed onto one of two
            # generic prompts (and dev/casual misrouted to the minimal prompt).
            tone = self.output_tone or "professional"
            if tone not in ("minimal", "professional", "casual", "dev", "personal"):
                # Fallback: legacy sniff (should not normally trigger now)
                prompt_lower = prompt_template.lower()
                is_minimal = (
                    "remove only filler" in prompt_lower or
                    "um, uh, ah, er" in prompt_lower
                )
                tone = "minimal" if is_minimal else "professional"

            # Build the compact, tone-aware prompt for the CLI (llama-simple)
            simple_prompt = self.build_cli_prompt(text, tone, self.intensity, self.template)
            # The text as it actually appears in the prompt: on the templated path
            # control atoms are stripped, and the echo stripper must align against
            # THIS, not the raw dictation, or an adversarial echo survives.
            prompt_text = strip_control_atoms(text, self.template)

            estimated_output_tokens = self._token_budget(text)

            # Comedy needs sampling heat — greedy/near-greedy caricature output is
            # flat and repetitive. (The llama-simple subprocess has no temperature
            # flag, so this only applies on the resident path; subprocess caricature
            # is greedy but the parody prompt still carries it.)
            gen_temperature = (
                max(self.temperature, 0.8) if self.intensity == "caricature"
                else self.temperature
            )

            start_time = time.time()
            # One deadline for the whole attempt, shared by every rung below.
            overall_deadline = time.monotonic() + self.CLEANUP_TOTAL_BUDGET
            if _deadline is not None:
                overall_deadline = min(overall_deadline, _deadline)

            # Fast path: resident in-process model (instant after warm-up). Reuses
            # the EXACT same compact prompt + extraction as the subprocess path, so
            # the cleaned output is identical — only the execution differs.
            # The resident wheel call cannot be interrupted once entered — there
            # is no timeout on llama-cpp-python's __call__ — so the only honest
            # bound is refusing to start it with the budget already gone.
            _check_dictation()   # no model load for a retired dictation
            resident = (self._resident_model()
                        if time.monotonic() < overall_deadline else None)
            served = None if resident is not None else self._server_generate(
                simple_prompt, estimated_output_tokens,
                deadline=min(time.monotonic() + self.SERVER_ACQUIRE_BUDGET,
                             overall_deadline),
                overall_deadline=overall_deadline)
            if resident is not None and time.monotonic() >= overall_deadline:
                # Loading a multi-GB model can consume the ENTIRE budget on its
                # own, so the check before _resident_model() cannot speak for the
                # moment inference would start. Checked again on the far side.
                resident = None
                served = self._server_generate(
                    simple_prompt, estimated_output_tokens,
                    overall_deadline=overall_deadline)
            if resident is not None:
                # Held across the call: release_resident_models() closes cached
                # models, and the UI can fire it (model switch, GPU toggle, Save
                # memory) from the Tk thread while this worker thread is inside
                # the wheel. Freeing weights mid-inference is a native-crash risk,
                # not merely a Python exception.
                with LlamaCppCliBackend._residency_lock:
                    # The lock wait can span another dictation's inference.
                    _check_dictation()
                    # Lookup-to-lock window: release may have closed THIS object
                    # between _resident_model() above and acquiring the lock.
                    # close() only ever runs under the lock, so "still the
                    # cached one" proves it was never closed.
                    if LlamaCppCliBackend._resident_cache.get(
                            self._resident_cache_key()) is not resident:
                        resident = None
                    else:
                        # Bounded like every other rung. The native call cannot
                        # be interrupted, but run_with_timeout bounds RECOVERY:
                        # on timeout the model is quarantined (never closed
                        # under the live worker) and this dictation falls
                        # through — instead of holding the residency lock for
                        # as long as a hung call feels like, blocking every
                        # later dictation behind it.
                        from wayfinder.utils.timeout import (
                            run_with_timeout, CallTimeout)
                        wheel_left = overall_deadline - time.monotonic()
                        try:
                            if wheel_left <= 0:
                                raise CallTimeout("budget spent before inference")
                            out = run_with_timeout(
                                resident, wheel_left,
                                simple_prompt,
                                max_tokens=estimated_output_tokens,
                                temperature=gen_temperature,
                                echo=True,  # echo the prompt so _extract_cli_output works unchanged
                            )
                        except CallTimeout as ct:
                            worker = getattr(ct, "worker", None)
                            if worker is not None:
                                _quarantine_model_locked(
                                    LlamaCppCliBackend._resident_cache,
                                    self._resident_cache_key(), resident, worker)
                            resident = None
                if resident is None:
                    # Released in the window — same recovery as the post-load
                    # deadline re-check: hand this dictation to the server rung.
                    served = self._server_generate(
                        simple_prompt, estimated_output_tokens,
                        deadline=min(time.monotonic() + self.SERVER_ACQUIRE_BUDGET,
                                     overall_deadline),
                        overall_deadline=overall_deadline)
            if resident is not None:
                cleaned = self._extract_cli_output(
                    out["choices"][0]["text"], simple_prompt,
                    original_text=prompt_text, template=self.template,
                )
                mode = "resident"
            elif served is not None:
                # `content` is the generation with the prompt ALREADY removed, so
                # feeding back prompt+content makes the extractor's exact-prompt
                # split hit. Deliberate: both paths then share one cleanup
                # implementation (cut markers, think-block strip, loop guard)
                # instead of drifting apart.
                cleaned = self._extract_cli_output(
                    simple_prompt + served.get("content", ""), simple_prompt,
                    original_text=prompt_text, template=self.template,
                )
                if served.get("stop_type") == "limit":
                    print("[Post-processing] \u26a0 generation hit the token cap")
                    if getattr(self, "mode", None):
                        return text   # it ran on or stopped halfway: neither is the message
                spawned = served.get("_spawned_ngl")
                mode = ("server-GPU" if spawned else "server-CPU") if spawned is not None \
                    else "server"
            else:
                from wayfinder.core.llama_server import LlamaServerManager
                if LlamaServerManager._closed:
                    # Quit or restart: nothing starts after a terminal shutdown,
                    # llama-simple and its GPU probe included.
                    raise PostProcessingError("Aura is shutting down")
                _check_dictation()
                # Fallback: spawn llama-simple. The prompt is POSITIONAL (llama-simple's
                # documented usage is `llama-simple -m model [-n N] [-ngl N] [prompt]`),
                # and -ngl must precede it so the model never sees the flag in context.
                # _subprocess_target() resolves GPU vs CPU once (probe + CPU-binary
                # fallback) so broken-Vulkan hosts never hang at ~1 tok/s.
                binary, ngl = self._subprocess_target(deadline=overall_deadline)
                cmd = [binary, "-m", self.model_path, "-ngl", str(ngl),
                       "-n", str(estimated_output_tokens), simple_prompt]

                # errors="replace": llama-simple streams raw token bytes, so a
                # generation cut mid-emoji (caricature mode loves emojis) leaves
                # an invalid UTF-8 tail that strict decoding turns into a crash
                # for the whole cleanup.
                # Clamped to the shared budget: this is the LAST rung, so it is
                # the one that would otherwise push past the watchdog and throw
                # away a result it had already produced.
                # An exhausted budget SKIPS this rung. max(1.0, ...) quietly
                # bought another second past a deadline that had already expired,
                # which is the opposite of what a ceiling is for.
                cli_remaining = overall_deadline - time.monotonic()
                if cli_remaining <= 0:
                    raise PostProcessingError(
                        "cleanup budget exhausted before the CLI fallback")
                cli_timeout = min(float(self.timeout), cli_remaining)
                _check_dictation()   # retired during the GPU probe
                result = run_tracked(
                    cmd, capture_output=True, text=True, errors="replace",
                    timeout=cli_timeout,
                    env=bundle_binary_env(),
                    **_NO_WINDOW,
                )
                if result.returncode != 0:
                    stderr = result.stderr.strip()
                    if "error" in stderr.lower() and "warning" not in stderr.lower():
                        raise PostProcessingError(f"llama error: {stderr}")
                cleaned = self._extract_cli_output(
                    result.stdout, simple_prompt,
                    original_text=prompt_text, template=self.template,
                )
                mode = "CLI-GPU" if ngl != 0 else "CLI-CPU"

            elapsed = time.time() - start_time

            if not cleaned:
                print("[Post-processing] ⚠ No output from llama - using original")
                return text

            # Check for hallucination — skipped for caricature, which is SUPPOSED
            # to add new words (buzzwords, slang, emojis) and expand the text; the
            # word-overlap/fabrication heuristics would reject exactly the outputs
            # the mode exists to produce (cloud backends already exempt it).
            # Strong mode keeps the guard but with a looser floor — see
            # _guard_threshold() for the measured basis. (An earlier note here
            # claimed faithful rewrites overlap ~25-35% and hallucinations 0-10%;
            # both halves are wrong. Measured over the 198-row matrix, faithful
            # strong rewrites reach 14% and unrelated text reaches 100%.)
            guard_threshold = self._guard_threshold()
            if getattr(self, "mode", None):
                if self.mode == "email":
                    cleaned = modes.only_said(text, cleaned)
                if not modes.trustworthy(text, cleaned):
                    print("[Post-processing] ⚠ Model changed the message - using original text")
                    return text
            elif self.intensity != "caricature" and is_hallucination(
                text, cleaned, model_name=Path(self.model_path).stem, threshold=guard_threshold
            ):
                print("[Post-processing] ⚠ Model hallucinated - using original text")
                return text

            print(f"[Post-processing] llama.cpp {mode} completed in {elapsed:.2f}s")

            return cleaned

        except subprocess.TimeoutExpired:
            raise PostProcessingError(f"llama timed out after {self.timeout}s")
        except FileNotFoundError:
            raise PostProcessingError(f"Could not execute: {self.llama_binary}")
        except RequestAbandoned:   # a refused helper included: not a shutdown
            raise
        except HelpersClosed:
            raise PostProcessingError("Aura is shutting down")
        except Exception as e:
            raise PostProcessingError(f"llama processing failed: {e}")

    def _extract_cli_output(self, stdout: str, prompt: str, original_text: str = "",
                            template: Optional[tuple] = None) -> str:
        """Extract the model's answer from llama-simple stdout.

        llama-simple echoes the full prompt verbatim then the generation, so the
        most robust extraction is to take everything AFTER the prompt we sent. We
        then strip any leading <think> block, cut at the first self-annotation the
        model appends ("**Changes made:**", "Note:", bullet lists), and stop at
        prompt repetition / debug markers. Returns the single cleaned paragraph.

        ``original_text`` must be the SANITIZED text that was interpolated into the
        prompt; it drives the echoed-input stripper. ``template`` selects the
        fallback strategy when the exact-prompt split misses.
        """
        if not stdout:
            return ""

        # Primary: split on the exact prompt. Verified verbatim (including literal
        # special tokens) on llama-simple, llama-simple-cpu and resident echo=True.
        idx = stdout.find(prompt)
        mode = getattr(self, "mode", None)
        if mode:
            # Email's line breaks are the point, so none of the single-line
            # handling below applies.
            head = _CHAT_TEMPLATES["chatml"][2]
            start = idx + len(prompt) if idx != -1 else stdout.rfind(head) + len(head)
            if start < len(head):
                return ""   # no answer boundary: the caller types what was said
            return modes.finish(mode, modes.extract(stdout[start:]))
        if idx != -1:
            gen = stdout[idx + len(prompt):]
        elif template:
            # Templated fallback: find the ASSISTANT boundary. The raw
            # "Cleaned text:" marker must NOT be used here — under a chat template
            # it occurs inside the USER turn, so the text after it starts with
            # "<|im_end|>", the "<|" cut marker below then truncates to "", and a
            # silent quality regression looks like a clean fallback.
            assistant_prefix = template[2]
            m = stdout.rfind(assistant_prefix)
            if m == -1:
                return ""  # fail safe: caller falls back to the original text
            gen = stdout[m + len(assistant_prefix):]
        else:
            # Raw-completion fallback: text after the last "Cleaned text:" marker.
            m = stdout.rfind("Cleaned text:")
            gen = stdout[m + len("Cleaned text:"):] if m != -1 else stdout

        # Drop a leading verbatim echo of the input before the cut markers run.
        # This is the layer that catches the reported defect on ANY model, with or
        # without a template — the rewrite loop-guard below structurally cannot.
        if original_text:
            gen = strip_echoed_input(gen, original_text)

        # Strip a leading think block if one slipped through (reasoning models).
        gen = re.sub(r'^\s*<think>.*?</think>\s*', '', gen, flags=re.DOTALL)
        gen = gen.strip()

        # Cut at self-annotation / explanation blocks or any prompt repetition.
        # Strong/caricature legitimately produce longer, multi-part output, so
        # they keep everything up to a debug/annotation marker instead of being
        # truncated at the first paragraph break or bullet (a strong-professional
        # answer "structured with clear paragraphs" was losing every paragraph
        # after the first).
        rewrite_mode = self.intensity in ("strong", "caricature")
        cut_markers = [
            "\n**Changes", "\nChanges made", "\nChanges:", "\nNote:",
            "\n(Note", "\nExplanation",
            "Cleaned text:", "\nText:", "\nTask:", "main:", "llama_", "~llama",
            "\nGuide:", "\nStyle:", "Output ONLY",
            # Gemma sometimes appends a trailing meta line after the cleaned text.
            "Final Answer:", "\nFinal Answer",
            "<|",
        ]
        if not rewrite_mode:
            cut_markers += ["\n\n**", "\n\n- ", "\n\n* ", "\n\nHere"]
        for mk in cut_markers:
            j = gen.find(mk)
            if j != -1:
                gen = gen[:j]

        # Phi-3 sometimes restates its whole answer under a header it re-words
        # freshly each time — "- Response:", "- [Response]:", "*Rewritten text
        # with over-the-top corporate buzzword overload:*" — sometimes above a
        # "------" divider, doubling the output (and leaking prompt wording).
        # Exact substrings can't keep up with the paraphrasing, so cut at any
        # anchored restatement header or horizontal rule instead.
        m = _RESTATEMENT_RE.search(gen)
        if m:
            gen = gen[:m.start()]

        if not rewrite_mode:
            # Keep the first paragraph; collapse internal newlines to a single block.
            gen = gen.split("\n\n")[0].strip()
        gen = re.sub(r'\s*\n\s*', ' ', gen).strip()

        # Reject guidance echo: small models sometimes repeat the instructions
        # instead of cleaning the text. Returning "" makes the caller fall back to
        # the original text (safe) rather than emit instruction text as output.
        low = gen.lower()
        echo_signals = (
            "developer context", "keep the speaker", "do not restructure",
            "do not rewrite", "keep coding terms", "remove um", "remove filler",
            "light punctuation", "relaxed punctuation", "tighten punctuation",
            "output only", "lightly clean", "keep about 90",
            # Strong/caricature template echoes
            "rewrite the text", "over-the-top parody", "keep the same meaning",
            "extreme gen-z slang", "corporate buzzwords",
        )
        if any(low.startswith(s) for s in echo_signals):
            return ""

        # Strip stray wrapping quotes the model sometimes adds.
        if len(gen) >= 2 and gen[0] in "\"'" and gen[-1] == gen[0]:
            gen = gen[1:-1].strip()
        # Drop U+FFFD replacement chars left by errors="replace" (a generation
        # cut mid-emoji decodes to one or two of these at the tail).
        gen = gen.replace("�", "").strip()
        # Gemma sometimes appends empty code fences ("``` ```") after the text.
        gen = re.sub(r'(?:\s*`{3,})+\s*$', '', gen).strip()

        if rewrite_mode and gen:
            # Greedy decoding (llama-simple has no sampling flags) makes rewrite
            # modes loop: the model re-emits its own opening and riffs forever —
            # usually with tiny punctuation drift ("Um so," vs "Um, so,") that
            # defeats a verbatim check. Compare punctuation-normalized words:
            # if the first 8 reappear later in sequence, keep only the first copy.
            if len(gen) > 120:
                toks = [
                    (re.sub(r"[^a-z0-9]+", "", m.group(0).lower()), m.start())
                    for m in re.finditer(r"\S+", gen)
                ]
                toks = [t for t in toks if t[0]]
                key = [w for w, _ in toks[:8]]
                if len(key) == 8:
                    for i in range(8, len(toks) - 7):
                        if [w for w, _ in toks[i:i + 8]] == key:
                            gen = gen[:toks[i][1]].strip()
                            break
            # If generation hit the token cap mid-sentence ("...But fear"), trim
            # back to the last sentence-terminal punctuation or emoji — but only
            # when that keeps most of the text.
            _terminal = r'[.!?…☀-➿\U0001F000-\U0001FAFF]'
            if not re.search(_terminal + r'["\')\]]*\s*$', gen):
                ends = [m.end() for m in re.finditer(_terminal, gen)]
                if ends and ends[-1] > len(gen) // 2:
                    gen = gen[:ends[-1]].strip()
        return gen


# =============================================================================
# Anthropic Claude Backend (Cloud)
# =============================================================================

class AnthropicBackend(PostProcessorBackend):
    """
    Cloud LLM backend using Anthropic Claude API.
    Uses Claude Haiku for fast, cheap, high-quality results.
    """
    
    def __init__(
        self,
        api_key: str = "",
        model: str = "claude-3-haiku-20240307",
        max_tokens: int = 1024,
        temperature: float = 0.1,
    ):
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature
        self._client = None
    
    def get_name(self) -> str:
        return "Anthropic Claude (Cloud)"
    
    def is_available(self) -> bool:
        """Check if anthropic is installed and API key is set."""
        try:
            import anthropic
            return bool(self.api_key)
        except ImportError:
            return False
    
    def _get_client(self):
        """Get or create the Anthropic client."""
        if self._client is not None:
            return self._client
        
        if not self.api_key:
            raise PostProcessingError(
                "Anthropic API key not set. "
                "Set ANTHROPIC_API_KEY environment variable or configure in settings."
            )
        
        try:
            import anthropic
            self._client = anthropic.Anthropic(api_key=self.api_key)
            return self._client
            
        except Exception as e:
            raise PostProcessingError(f"Failed to initialize Anthropic client: {e}")
    
    def process(self, text: str, prompt_template: str) -> str:
        """
        Process text using Anthropic Claude API.
        
        Args:
            text: The raw transcription text
            prompt_template: The prompt template to use
            
        Returns:
            Cleaned/formatted text
        """
        if not self.is_available():
            if not self.api_key:
                raise PostProcessingError("Anthropic API key not configured.")
            raise PostProcessingError(
                "anthropic package is not installed. "
                "Install with: pip install anthropic"
            )
        
        if not text or not text.strip():
            return text
        
        try:
            client = self._get_client()

            # Format the prompt
            full_prompt = format_prompt(prompt_template, text)

            # Caricature is a creative rewrite — run it hot (temp 0.1 comedy is flat)
            is_caricature = "SILLY" in full_prompt and "EXAGGERATED" in full_prompt
            gen_temperature = max(self.temperature, 0.8) if is_caricature else self.temperature

            # Call Claude API, unless the dictation was retired meanwhile,
            # during the client's setup included (Sol mac r10).
            _check_dictation()
            message = client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                temperature=gen_temperature,
                messages=[
                    {
                        "role": "user",
                        "content": full_prompt,
                    }
                ],
                timeout=30,  # bound the network call so a stall can't pin the worker
            )

            result = message.content[0].text.strip()
            
            # Check for refusal (rare with Claude but possible)
            if is_refusal_response(result):
                print("[Post-processing] ⚠ Model refused to process - using original text")
                return text
            
            # Remove prompt leakage (rare with Claude but check anyway)
            result = remove_prompt_leakage(result)
            
            # Remove repeated sentences (Whisper hallucination loops)
            result = remove_repeated_sentences(result)
            
            # Check for hallucination - skip for caricature mode (expects creative output)
            if not is_caricature and is_hallucination(text, result, model_name=self.model):
                print("[Post-processing] ⚠ Model hallucinated - using original text")
                return text

            return result if result else text

        except RequestAbandoned:
            raise
        except Exception as e:
            raise PostProcessingError(f"Anthropic API call failed: {e}")


# =============================================================================
# OpenAI Backend (Cloud)
# =============================================================================

class OpenAIBackend(PostProcessorBackend):
    """
    Cloud LLM backend using OpenAI API or OpenAI-compatible APIs.
    Uses GPT-4o-mini for fast, cheap, high-quality results.
    
    Supports custom base_url for:
    - xAI Grok: base_url="https://api.x.ai/v1"
    - Azure OpenAI: base_url="https://<resource>.openai.azure.com/openai/deployments/<deployment>"
    - Local OpenAI-compatible servers (LM Studio, Ollama, vLLM, etc.)
    """
    
    def __init__(
        self,
        api_key: str = "",
        model: str = "gpt-4o-mini",
        max_tokens: int = 1024,
        temperature: float = 0.1,
        base_url: str = "",  # Custom API base URL for OpenAI-compatible APIs
    ):
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.base_url = base_url or os.environ.get("OPENAI_BASE_URL", "")
        self._client = None
    
    def get_name(self) -> str:
        if self.base_url:
            if "groq.com" in self.base_url:
                return "Groq (Cloud)"
            if "x.ai" in self.base_url:
                return "xAI Grok (Cloud)"
            elif "azure" in self.base_url.lower():
                return "Azure OpenAI (Cloud)"
            else:
                return "OpenAI-Compatible (Cloud)"
        return "OpenAI (Cloud)"
    
    def is_available(self) -> bool:
        """Check if openai (or groq for Groq URLs) is installed and API key is set."""
        if not self.api_key:
            return False
        try:
            import openai  # noqa: F401
            return True
        except ImportError:
            if "groq.com" in (self.base_url or ""):
                try:
                    import groq  # noqa: F401
                    return True
                except ImportError:
                    pass
            return False
    
    def _get_client(self):
        """Get or create the OpenAI client."""
        if self._client is not None:
            return self._client
        
        if not self.api_key:
            raise PostProcessingError(
                "API key not set. Configure your API key in Settings."
            )
        
        try:
            import openai
            # Use custom base_url if provided (for Groq, xAI Grok, Azure, etc.)
            if self.base_url:
                self._client = openai.OpenAI(api_key=self.api_key, base_url=self.base_url)
            else:
                self._client = openai.OpenAI(api_key=self.api_key)
            return self._client
        except ImportError:
            if "groq.com" in (self.base_url or ""):
                import groq
                self._client = groq.Groq(api_key=self.api_key)
                return self._client
            raise
        except Exception as e:
            raise PostProcessingError(f"Failed to initialize OpenAI client: {e}")
    
    def process(self, text: str, prompt_template: str) -> str:
        """
        Process text using OpenAI API.
        
        Args:
            text: The raw transcription text
            prompt_template: The prompt template to use
            
        Returns:
            Cleaned/formatted text
        """
        if not self.is_available():
            if not self.api_key:
                raise PostProcessingError("OpenAI API key not configured.")
            raise PostProcessingError(
                "openai package is not installed. "
                "Install with: pip install openai"
            )
        
        if not text or not text.strip():
            return text
        
        try:
            client = self._get_client()

            # Format the prompt
            full_prompt = format_prompt(prompt_template, text)

            # Caricature is a creative rewrite — run it hot (temp 0.1 comedy is flat)
            is_caricature = "SILLY" in full_prompt and "EXAGGERATED" in full_prompt
            gen_temperature = max(self.temperature, 0.8) if is_caricature else self.temperature

            # Call OpenAI API, unless the dictation was retired meanwhile,
            # during the client's setup included (Sol mac r10).
            _check_dictation()
            response = client.chat.completions.create(
                model=self.model,
                max_tokens=self.max_tokens,
                temperature=gen_temperature,
                messages=[
                    {
                        "role": "user",
                        "content": full_prompt,
                    }
                ],
                timeout=30,  # bound the network call so a stall can't pin the worker
            )

            msg = response.choices[0].message
            result = (msg.content or "").strip()

            # Handle thinking models (e.g. Qwen3 via LM Studio) where content is empty
            # and the answer lives inside reasoning_content after the thinking phase.
            if not result:
                finish_reason = response.choices[0].finish_reason
                reasoning = getattr(msg, "reasoning_content", None) or ""
                if finish_reason == "length":
                    print("[Post-processing] ⚠ Token limit hit during thinking phase — increase post_processing_max_tokens")
                elif reasoning:
                    # Try to find the final answer after the last reasoning separator
                    # Qwen3 ends thinking with a line like "Final Answer:" or "**Final Answer**:"
                    import re as _re
                    _final_patterns = [
                        r'(?:Final Answer|Output|Result|Cleaned [Tt]ext)\s*[:\-–]\s*["\*]*\s*(.+)',
                        r'\*{2}Option \d[^\*]*\*{2}[:\s]+["\*]*(.+)',
                    ]
                    for _pat in _final_patterns:
                        _m = _re.search(_pat, reasoning, _re.IGNORECASE | _re.DOTALL)
                        if _m:
                            result = _m.group(1).strip().strip('"').strip("*")
                            # Take only first paragraph if multi-line
                            result = result.split("\n")[0].strip()
                            print(f"[Post-processing] ℹ Extracted answer from reasoning_content")
                            break

            # Check for refusal (rare with OpenAI but possible)
            if is_refusal_response(result):
                print("[Post-processing] ⚠ Model refused to process - using original text")
                return text
            
            # Remove prompt leakage (rare with OpenAI but check anyway)
            result = remove_prompt_leakage(result)
            
            # Remove repeated sentences (Whisper hallucination loops)
            result = remove_repeated_sentences(result)
            
            # Check for hallucination - skip for caricature mode (expects creative output)
            if not is_caricature and is_hallucination(text, result, model_name=self.model):
                print("[Post-processing] ⚠ Model hallucinated - using original text")
                return text

            return result if result else text

        except RequestAbandoned:
            raise
        except Exception as e:
            raise PostProcessingError(f"OpenAI API call failed: {e}")


# =============================================================================
# =============================================================================
# Factory Functions
# =============================================================================

def cleanup_model_needed(config: dict) -> bool:
    """Whether the current settings run the local cleanup model at all.

    Normal is instant filler removal, and Free is always Normal - so keeping a
    1-3 GB model resident for them (measured: 2.6 GB for Qwen 3.5 2B) buys
    nothing. Styled tones, caricature, and Normal-via-model do need it.
    """
    if config.get("raw_transcription", False):
        return False
    if not config.get("post_processing_enabled", True):
        return False
    if config.get("post_processing_backend", "llama_cpp") != "llama_cpp":
        return False
    try:
        from ..license import get_feature_gate

        styled = get_feature_gate().has_feature("tone_system")
    except Exception:
        styled = False
    tone = config.get("output_tone", "minimal") or "minimal"
    if styled and config.get("caricature_mode"):
        return True
    if styled and tone != "minimal":
        # A greyed-out style runs as Normal, which needs no model.
        if effective_style(config)[0] != "minimal":
            return True
    # Free runs no cleanup model: Normal is um/uh removal only.
    return (
        styled
        and bool(config.get("normal_llm_cleanup"))
        and not config.get("fast_filler_removal")
    )


def warm_up_postprocessing(config: dict) -> None:
    """Pre-load the local LLM so the first dictation's cleanup is instant.

    Only does work for the local llama.cpp backend with the resident-model
    fast path available (llama-cpp-python importable). A cheap no-op for cloud
    backends or when the bindings are absent. Call in a daemon thread at startup;
    never raises.
    """
    try:
        if not cleanup_model_needed(config):
            return  # Normal/Free: nothing to keep resident
        backend = get_backend(config)
        warm = getattr(backend, "warm_up", None)
        if callable(warm):
            warm()
    except Exception as e:
        print(f"[Post-processing] Warm-up skipped: {e}")


def get_backend(config: dict) -> PostProcessorBackend:
    """
    Factory function to create the appropriate post-processing backend.
    
    Args:
        config: Configuration dictionary with post-processing settings
        
    Returns:
        A PostProcessorBackend instance
    """
    # Read before any setting: a switch landing between the two reads then
    # cancels this backend's llama-server start rather than mislabelling it.
    try:
        from wayfinder.core.llama_server import LOAD_EPOCH_KEY, LlamaServerManager
        load_epoch = config.get(LOAD_EPOCH_KEY)
        if load_epoch is None:
            load_epoch = LlamaServerManager.load_epoch()
    except Exception:
        load_epoch = None
    backend_type = config.get("post_processing_backend", "llama_cpp")
    output_tone = config.get("output_tone", "professional")
    _gpu_unlocked = False
    _style_unlocked = False
    _vocabulary_unlocked = False
    _gate = None

    # === License gating (audit F1) ===
    # Cloud cleanup (OpenAI/Anthropic) and the styled tone presets are premium
    # features. When the feature gate lacks the licence, fall back to the free
    # local path instead of quietly using an unlicensed cloud backend or premium
    # tone. Fail safe: any error here leaves the configured path untouched so a
    # gate hiccup never blocks post-processing.
    try:
        from ..license import get_feature_gate
        _gate = get_feature_gate()
        _gpu_unlocked = bool(_gate.has_feature("gpu_acceleration"))
        _style_unlocked = bool(_gate.has_feature("tone_system"))
        _vocabulary_unlocked = bool(_gate.has_feature("custom_vocabulary"))

        # Cloud backends require the "cloud_backends" feature — downgrade to the
        # free local llama.cpp path when unlicensed (never send text to cloud).
        if backend_type in CLOUD_BACKENDS and not _gate.has_feature("cloud_backends"):
            print("[Post-processing] ⚠ Cloud cleanup is a premium feature — "
                  "falling back to local llama.cpp (unlicensed)")
            backend_type = "llama_cpp"

        # The styled tone presets require the "tone_system" feature. Only
        # "minimal" is free, so downgrade any styled tone to minimal when
        # unlicensed rather than applying a premium preset.
        if output_tone != "minimal" and not _gate.has_feature("tone_system"):
            print("[Post-processing] ⚠ Tone presets are a premium feature — "
                  "using minimal cleanup (unlicensed)")
            output_tone = "minimal"
    except Exception as e:
        # Fail closed for cloud: never send text to a remote backend when the
        # license gate cannot run. Local llama.cpp + minimal tone stay available.
        print(f"[Post-processing] ⚠ License gate unavailable ({e}) — failing closed to local/minimal")
        if backend_type in CLOUD_BACKENDS:
            backend_type = "llama_cpp"
        if output_tone != "minimal":
            output_tone = "minimal"

    # The visible GPU toggle is shared by ASR and local cleanup. Both intent and
    # entitlement are required; direct config edits fail closed to zero offload.
    _gpu_enabled = bool(config.get("use_gpu", False)) and _gpu_unlocked
    _configured_gpu_layers = config.get("llama_cpp_n_gpu_layers", -1)
    _effective_gpu_layers = _configured_gpu_layers if _gpu_enabled else 0
    _effective_strong_mode = bool(config.get("strong_mode", False)) and _style_unlocked
    _effective_caricature_mode = bool(config.get("caricature_mode", False)) and _style_unlocked
    _effective_custom_vocabulary = (
        _normalized_custom_vocabulary(config) if _vocabulary_unlocked else []
    )

    _effective_model_path = str(config.get("llama_cpp_model_path", "") or "")
    if backend_type == "llama_cpp" and not cleanup_model_allowed(
        _effective_model_path,
        _gate,
        config.get("llama_cpp_model_requires_feature"),
    ):
        try:
            from ..config import DEFAULT_CONFIG

            default_model = str(DEFAULT_CONFIG.get("llama_cpp_model_path", "") or "")
        except Exception:
            default_model = ""
        denied_model = Path(os.path.expanduser(_effective_model_path)).name
        _effective_model_path = free_cleanup_model_fallback(
            _effective_model_path, default_model
        )
        print(
            f"[Post-processing] ⚠ Cleanup model '{denied_model}' requires "
            "'large_cleanup_models' — using a Free cleanup model instead"
        )

    if backend_type == "anthropic":
        # API key is read from environment variable only (secure)
        return AnthropicBackend(
            api_key="",  # Will be read from ANTHROPIC_API_KEY env var
            model=config.get("anthropic_model", "claude-3-haiku-20240307"),
            max_tokens=config.get("post_processing_max_tokens", 1024),
            temperature=config.get("post_processing_temperature", 0.1),
        )
    elif backend_type == "groq":
        _api_key = (
            config.get("groq_api_key", "")
            or os.environ.get("GROQ_API_KEY", "")
        )
        return OpenAIBackend(
            api_key=_api_key,
            model=config.get("groq_llm_model", "llama-3.3-70b-versatile"),
            max_tokens=config.get("post_processing_max_tokens", 1024),
            temperature=config.get("post_processing_temperature", 0.1),
            base_url="https://api.groq.com/openai/v1",
        )
    elif backend_type == "openai":
        # API key: prefer config value, then env var, then "lm-studio" for local servers
        _base_url = config.get("openai_base_url", "")
        _api_key = (
            config.get("openai_api_key", "")
            or os.environ.get("OPENAI_API_KEY", "")
            or ("lm-studio" if _base_url else "")  # local servers don't need a real key
        )
        return OpenAIBackend(
            api_key=_api_key,
            model=config.get("openai_model", "gpt-4o-mini"),
            max_tokens=config.get("post_processing_max_tokens", 1024),
            temperature=config.get("post_processing_temperature", 0.1),
            base_url=_base_url,  # For xAI Grok: "https://api.x.ai/v1"
        )
    else:
        # Default to llama.cpp - prefer CLI backend if available
        use_cli = config.get("llama_cpp_use_cli", True)
        # macOS resolves the bundled/Homebrew llama-simple first. Linux keeps
        # main's behaviour: only the configured binary (and its siblings below)
        # decide between the CLI and llama-cpp-python backends.
        bundled_llama = None
        if sys.platform == "darwin":
            from wayfinder.utils.runtime_assets import find_llama_binary

            bundled_llama = find_llama_binary(config)
        llama_binary = bundled_llama or os.path.expanduser(
            config.get("llama_cpp_binary", "~/llama.cpp/build/bin/llama-cli")
        )

        # Robust to upstream renames (llama-cli -> llama): the CLI backend is
        # usable if the configured binary OR any known sibling exists in its dir.
        _bin_dir = Path(llama_binary).parent
        _cli_present = Path(llama_binary).exists() or any(
            (_bin_dir / n).exists() for n in ("llama-simple", "llama-cli", "llama")
        )

        # Use CLI backend if enabled and a usable binary exists
        if use_cli and _cli_present:
            backend = LlamaCppCliBackend(
                llama_binary=llama_binary,
                model_path=_effective_model_path,
                n_ctx=config.get("llama_cpp_n_ctx", 2048),
                n_threads=_cleanup_threads(config),
                n_gpu_layers=_effective_gpu_layers,
                max_tokens=config.get("post_processing_max_tokens", 1024),
                temperature=config.get("post_processing_temperature", 0.1),
                output_tone=output_tone,
                strong_mode=_effective_strong_mode,
                caricature_mode=_effective_caricature_mode,
                force_subprocess=config.get("post_processing_force_subprocess", False),
                residency=config.get("llama_cpp_residency", "auto"),
                total_budget=_cleanup_budget_from(config),
                custom_vocabulary=_effective_custom_vocabulary,
                chat_template=config.get("llama_cpp_chat_template", "auto"),
            )
            backend.bind_to_epoch(load_epoch)
            return backend
        
        # Fall back to Python bindings (llama-cpp-python)
        return LlamaCppBackend(
            model_path=_effective_model_path,
            n_ctx=config.get("llama_cpp_n_ctx", 2048),
            n_threads=config.get("llama_cpp_n_threads", 4),
            n_gpu_layers=_effective_gpu_layers,
            max_tokens=config.get("post_processing_max_tokens", 1024),
            temperature=config.get("post_processing_temperature", 0.1),
            use_gpu=_gpu_enabled,
            # Same ceiling as the CLI backend. This one kept a hardcoded 60s, so
            # the "shared budget" was shared by every path except the fallback.
            timeout=_cleanup_budget_from(config),
        )


# =============================================================================
# Post-LLM hygiene (deterministic repairs after the cleanup model)
# =============================================================================
# Small local cleanup models (Gemma 3 1B in the field, 2026-09-17) hand back
# text that still carries filler sounds the prompt told them to drop, split
# contractions ("I 'm", "it 's") and occasionally a word or clause shouted in
# caps that the transcript never had. Each repair below is narrow, idempotent
# and skipped for caricature, whose output is meant to be loud.

_FILLER = r"(?:um+|uhm+|uh+|erm+|hmm+)"
_NB = r"(?<![\w'’-])"   # not glued to a word ("uh-huh", "album")
_NA = r"(?![\w'’-])"
_FILLER_BARE = re.compile(_NB + _FILLER + _NA, re.IGNORECASE)
# Ordered: a filler bracketed by commas takes both commas with it, a filler
# that opens a clause takes its trailing comma, one that closes a clause takes
# its leading comma, and only then is a bare filler blanked.
_FILLER_STEPS = (
    (re.compile(r"\s*,\s*" + _NB + _FILLER + _NA + r"\s*,\s*", re.IGNORECASE), " "),
    (re.compile(_NB + _FILLER + _NA + r"\s*,\s*", re.IGNORECASE), ""),
    (re.compile(r"\s*,\s*" + _NB + _FILLER + _NA + r"(?=\s*[.!?;:]|\s*$)", re.IGNORECASE), ""),
    (_FILLER_BARE, " "),
)
_SPLIT_CONTRACTION_REGEX = re.compile(r"\b(\w+) (['’])(m|re|ve|ll|d|s|t)\b", re.IGNORECASE)


def _prompt_is_caricature(prompt: str) -> bool:
    """Same fingerprint the backends use to exempt caricature output."""
    return "SILLY" in prompt and "EXAGGERATED" in prompt


def _alpha(word: str) -> str:
    return re.sub(r"[^A-Za-z]", "", word)


def _recase(word: str, target: str) -> str:
    """Rewrite *word*'s letters with *target*'s casing, keeping punctuation."""
    out = []
    k = 0
    for ch in word:
        if ch.isalpha() and k < len(target):
            out.append(target[k])
            k += 1
        else:
            out.append(ch)
    return "".join(out)


def _unshout(text: str, original: str) -> str:
    """Undo words the model shouted that the transcript did not.

    A run of three or more consecutive all-caps words, or any lone all-caps
    word of four letters or more, is un-shouted unless the transcript already
    had that word in caps or it is a known acronym. Short lone tokens (UI,
    DB, PR) are left alone: they are far more often acronyms than shouting.
    "I" never counts as shouting and never breaks a run. Un-shouted words
    take the casing the transcript used (Arawn, TypeScript), else lowercase
    with a capital at sentence starts.
    """
    from .transcriber import _PRESERVE_CAPS  # lazy: transcriber imports us lazily too

    already_upper = set()
    original_case = {}
    for w in original.split():
        a = _alpha(w)
        if not a:
            continue
        if len(a) > 1 and a.isupper():
            already_upper.add(a)
        if a != a.lower() or a.lower() not in original_case:
            original_case[a.lower()] = a

    parts = re.split(r"(\s+)", text)
    word_idx = [i for i in range(0, len(parts), 2) if parts[i]]

    def _is_shout(word: str) -> bool:
        a = _alpha(word)
        return (
            bool(a) and a != "I" and a.isupper()
            and a not in already_upper and a not in _PRESERVE_CAPS
        )

    to_fix = set()
    run = []
    for i in word_idx + [None]:
        if i is not None:
            a = _alpha(parts[i])
            if a == "I" and run:
                continue          # neutral: keeps a run alive, never changed
            if _is_shout(parts[i]):
                run.append(i)
                continue
        if len(run) >= 3:
            to_fix.update(run)
        else:
            to_fix.update(j for j in run if len(_alpha(parts[j])) >= 4)
        run = []
    if not to_fix:
        return text

    for n, i in enumerate(word_idx):
        if i not in to_fix:
            continue
        a = _alpha(parts[i])
        target = original_case.get(a.lower(), a.lower())
        word = _recase(parts[i], target)
        sentence_start = n == 0 or parts[word_idx[n - 1]].rstrip().endswith((".", "!", "?"))
        if sentence_start and target == a.lower():
            for k, ch in enumerate(word):
                if ch.isalpha():
                    word = word[:k] + ch.upper() + word[k + 1:]
                    break
        parts[i] = word
    return "".join(parts)


# Labels and notes a cleanup model writes about its own answer ("Explanation:",
# "Here is the cleaned text:", "Final Answer:", a code fence). Matched anywhere:
# a backend may already have joined the answer's lines into one.
_MODEL_META_RE = re.compile(
    r"(?i)\b(?:explanation|notes?|changes(?: made)?|final answer|answer"
    r"|cleaned text|corrected text|revised text|output"
    r"|here(?:'s| is) the (?:cleaned|corrected|revised)[^:\n]{0,30})[ \t*]*:|```"
)


def model_added_meta(result: str) -> bool:
    """True when the model's answer carries a label or note about itself.

    Such an answer is not a clean copy of the speech, and cutting it apart is
    guesswork, so the caller types the speaker's words instead. That is safe
    even when the speaker dictated the label: their words are kept.
    """
    return bool(_MODEL_META_RE.search(result or ""))


def post_llm_hygiene(result: str, original: str, english: bool = True) -> str:
    """Deterministic clean-up of a non-caricature cleanup-model result."""
    if not result or not result.strip():
        return result
    out = _SPLIT_CONTRACTION_REGEX.sub(r"\1\2\3", result)

    if not english:
        if re.search(_OTHER_F, out, re.IGNORECASE):
            out = normal_filler_removal(out, english=False)
    elif _FILLER_BARE.search(out):
        for pattern, repl in _FILLER_STEPS:
            out = pattern.sub(repl, out)
        out = re.sub(r"[ \t]+([,.!?;:])", r"\1", out)   # space before punctuation
        out = re.sub(r"[ \t]{2,}", " ", out)
        out = re.sub(r"(?m)^[ \t]+|[ \t]+$", "", out)
        # A removed opener ("Um, the") leaves a lowercase sentence start.
        out = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)

    out = _unshout(out, original)
    return out


def process_with_config(text: str, config: dict) -> str:
    """Post-process, then re-apply the user's vocabulary corrections (Ultra).

    The cleanup model can re-spell a corrected term ("Wayfinder" -> "Way
    finder"); applying the corrections (and near-miss snapping) to its output
    keeps them authoritative.
    """
    result = _process_with_config(text, config)
    try:
        from .transcriber import (
            apply_vocabulary_replacements,
            licensed_style_vocabulary,
            licensed_vocabulary_replacements,
            licensed_vocabulary_terms,
        )

        return apply_vocabulary_replacements(
            result, licensed_vocabulary_replacements(config), licensed_vocabulary_terms(config),
            licensed_style_vocabulary(config))
    except Exception:
        return result


def _process_with_config(text: str, config: dict) -> str:
    """
    Post-process transcription using settings from config dictionary.
    This is the main entry point for post-processing.
    
    Uses the new tone-based system with optional smart formatting:
    - output_tone: minimal | professional | casual | dev | personal
    - smart_formatting: True (auto-detect content type) | False (clean only)
    - fast_filler_removal: True = use instant regex (no LLM) for minimal style
    
    Includes model compatibility checking and auto-adjustments.
    
    Args:
        text: The raw transcription text
        config: Configuration dictionary with post-processing settings
        
    Returns:
        Cleaned/formatted text, or original text if post-processing is disabled/fails
    """
    import time
    
    if not text or not text.strip():
        return text
    if not config.get("post_processing_enabled", True):
        return text

    # Enforce Style entitlement before Minimal's early path and before build_prompt().
    # Gating only inside get_backend() was too late: a hand-edited caricature flag
    # or styled config could shape the prompt before the backend was downgraded.
    try:
        from ..license import get_feature_gate
        _gate = get_feature_gate()
        _style_allowed = _gate.has_feature("tone_system")
        _vocabulary_allowed = _gate.has_feature("custom_vocabulary")
    except Exception:
        _style_allowed = False
        _vocabulary_allowed = False
    if not _style_allowed or not _vocabulary_allowed:
        config = dict(config)
        if not _style_allowed:
            config["output_tone"] = "minimal"
            config["strong_mode"] = False
            config["caricature_mode"] = False
            # Free cleanup is um/uh removal only; no cleanup model runs.
            config["normal_llm_cleanup"] = False
        if not _vocabulary_allowed:
            config["custom_vocabulary"] = []
    if _vocabulary_allowed and config.get("vocabulary_replacements"):
        try:
            from .transcriber import parse_vocabulary_replacements

            corrected = [w for _h, w in parse_vocabulary_replacements(
                config.get("vocabulary_replacements"))]
            if corrected:
                config = dict(config)
                config["custom_vocabulary"] = list(config.get("custom_vocabulary") or []) + corrected
        except Exception:
            pass

    # Never run a style this setup can't do well (it's greyed out in the Style
    # tab): Strong falls back to Standard, else the style to Normal.
    if config.get("output_tone", "minimal") != "minimal" and not config.get("caricature_mode"):
        _eff_tone, _eff_intensity, _note = effective_style(config)
        if _note:
            config = dict(config)
            config["output_tone"] = _eff_tone
            config["strong_mode"] = _eff_intensity == "strong"
            print(f"[Post-processing] ↩ {_note} Using "
                  f"{STYLE_NAMES.get(_eff_tone, _eff_tone)}"
                  f"{' Strong' if _eff_intensity == 'strong' else ''}.")

    tone = config.get("output_tone", "professional")

    # === MINIMAL STYLE: neutral cleanup, with an explicit fast-regex option ===
    # Free owns the neutral Minimal tone and still gets real local LLM cleanup.
    # Regex-only cleanup is used when the user explicitly enables
    # fast_filler_removal. The master post-processing toggle returns above.
    # EXCEPTION: caricature transforms even minimal — take the LLM path when the
    # easter egg is on AND the model can actually honor it (the tier cap would
    # downgrade caricature back to plain cleanup on a 1B/2B model, so skipping
    # the LLM round-trip there keeps minimal instant instead of pointlessly slow).
    if tone == "minimal":
        use_caricature = (
            config.get("caricature_mode", False)
            and config.get("post_processing_enabled", True)
        )
        if use_caricature:
            backend_type = config.get("post_processing_backend", "llama_cpp")
            if backend_type == "llama_cpp":
                model_path = config.get("llama_cpp_model_path", "")
                model_name = Path(model_path).stem if model_path else ""
            else:
                model_name = config.get(f"{backend_type}_model", "")
            if model_name:
                compat = get_model_compatibility(
                    model_name, tone, "caricature", False, backend=backend_type
                )
                effective = compat["auto_adjustments"].get("intensity", "caricature")
                use_caricature = effective == "caricature"
            else:
                use_caricature = False
        use_fast_regex = bool(config.get("fast_filler_removal", False))
        if not use_caricature and not use_fast_regex and not config.get("normal_llm_cleanup", False):
            start_time = time.time()
            result = normal_filler_removal(text, english=dictating_english(config))
            print(f"[Normal] Filler sounds removed in {(time.time() - start_time) * 1000:.1f}ms")
            return result
        if not use_caricature and use_fast_regex:
            start_time = time.time()
            input_words = len(text.split())

            result = fast_filler_removal(text, english=dictating_english(config))

            elapsed = time.time() - start_time
            output_words = len(result.split())
            print(f"[Minimal] ⚡ Regex cleanup in {elapsed*1000:.1f}ms | {input_words} → {output_words} words")

            return result
    
    # For non-minimal styles, check if LLM post-processing is enabled
    if not config.get("post_processing_enabled", True):
        return text

    english = dictating_english(config)
    mode = None if config.get("caricature_mode") else modes.mode_for(
        tone, "strong" if config.get("strong_mode") else "standard")
    if mode:
        text = modes.prepare(mode, text, english=english)

    def as_said() -> str:
        """What is typed when the model can't be used: the speaker's words, tidied by rules."""
        return modes.finish(mode, normal_filler_removal(text, english=english), english) if mode else text

    # === SHORT INPUT BYPASS: Skip LLM for ULTRA-short text only ===
    # Small models can hallucinate on short inputs, but the is_hallucination()
    # guard already falls back to the original text when that happens. The bypass
    # used to fire at <=10 words, which meant short styled phrases (e.g. a 4-word
    # "oh thats tight bro") never got tone cleanup at all. We now only bypass
    # 1–3 word inputs (where there is essentially nothing for a tone to do and
    # the latency isn't worth it); 4+ word styled inputs go through the LLM and
    # rely on the hallucination guard for safety.
    SHORT_INPUT_BYPASS_MAX_WORDS = 3
    input_words = len(text.split())
    backend_type = config.get("post_processing_backend", "llama_cpp")
    if input_words <= SHORT_INPUT_BYPASS_MAX_WORDS and backend_type == "llama_cpp":
        start_time = time.time()
        # Sounds only: in three words "right" or "so" is what was said ("Turn right.").
        result = as_said() if mode else normal_filler_removal(text, english=english)
        elapsed = time.time() - start_time
        print(f"[Post-processing] ⚡ Short input ({input_words} words) — regex cleanup in {elapsed*1000:.1f}ms")
        return result

    try:
        # Build the prompt using new tone-based system with compatibility checks
        prompt, compatibility = build_prompt(text, config)
        
        # Log any compatibility warnings
        for warning in compatibility.get("warnings", []):
            print(f"[Post-processing] {warning}")
        
        # Get backend and process
        backend = get_backend(config)
        
        if not backend.is_available():
            backend_type = config.get("post_processing_backend", "llama_cpp")
            if backend_type == "openai":
                print(f"[Post-processing] ⚠ OpenAI not available - check OPENAI_API_KEY env var")
            elif backend_type == "anthropic":
                print(f"[Post-processing] ⚠ Anthropic not available - check ANTHROPIC_API_KEY env var")
            else:
                # llama.cpp backend
                # Check if llama-cpp-python is installed
                try:
                    import llama_cpp
                    llama_installed = True
                except ImportError:
                    llama_installed = False
                
                model_path = config.get("llama_cpp_model_path", "")
                if not llama_installed:
                    print(f"[Post-processing] ⚠ llama.cpp: llama-cpp-python not installed")
                    print(f"[Post-processing] 💡 Install with: pip install llama-cpp-python")
                elif not model_path:
                    print(f"[Post-processing] ⚠ llama.cpp: No model selected - download one from Settings")
                else:
                    print(f"[Post-processing] ⚠ llama.cpp: Model not found at {model_path}")
            return as_said()
        
        # Get timing info
        tone = config.get("output_tone", "professional")
        backend_type = config.get("post_processing_backend", "llama_cpp")
        if backend_type == "llama_cpp":
            model_path = config.get("llama_cpp_model_path", "")
            model_name = Path(model_path).stem if model_path else "no model"
        elif backend_type == "openai":
            model_name = config.get("openai_model", "gpt-4o-mini")
        elif backend_type == "anthropic":
            model_name = config.get("anthropic_model", "claude-3-haiku")
        else:
            model_name = "unknown"
        input_words = len(text.split())
        
        print(f"[Post-processing] 🎯 Style: {tone} | Model: {model_name} | Input: {input_words} words")
        
        # Process with the built prompt (prompt already includes the text).
        # Not for a dictation retired while the backend was built: a cloud
        # request or a model load on its behalf (Sol mac r9).
        _check_dictation()
        start_time = time.time()
        result = backend.process(text, prompt)
        elapsed = time.time() - start_time

        if mode and backend_type in CLOUD_BACKENDS:   # the local backend checks its own
            result = modes.extract(result)
            if mode == "email":
                result = modes.only_said(text, result)
            if not modes.trustworthy(text, result):
                print("[Post-processing] ⚠ Model changed the message; typing your words")
                return as_said()

        if model_added_meta(result):
            print("[Post-processing] ⚠ Model added its own notes; typing your words")
            return as_said()

        # Strip trailing LLM self-annotations in parentheses
        # Small models add commentary like "(no filler words, correct grammar)"
        import re
        result = re.sub(r'\s*\([^)]*(?:filler|grammar|clean|correct|change|edit|modif|remov|format|punctuat|capitaliz|no changes)[^)]*\)\s*$', '', result, flags=re.IGNORECASE)

        # Deterministic repairs a small model tends to leave behind (fillers,
        # split contractions, shouted words). Caricature is meant to be loud.
        if not _prompt_is_caricature(prompt):
            # Line by line: the repairs join words across a line break otherwise.
            repaired = "\n".join(
                post_llm_hygiene(line, text, english=english) for line in result.split("\n"))
            if mode:
                repaired = modes.finish(mode, repaired, english)
            if repaired != result:
                print("[Post-processing] 🧹 Post-LLM hygiene applied")
                result = repaired

        output_words = len(result.split())
        words_per_sec = input_words / elapsed if elapsed > 0 else 0

        print(f"[Post-processing] ⏱ Completed in {elapsed:.2f}s ({words_per_sec:.1f} words/sec) | Output: {output_words} words")

        return result
        
    except RequestAbandoned:
        raise   # nobody will type it: not the original text either
    except PostProcessingError as e:
        # If post-processing fails, return original text
        print(f"[Post-processing] ✗ Error: {e}")
        return as_said()
    except Exception as e:
        # Catch-all for unexpected errors
        print(f"[Post-processing] ✗ Unexpected error: {e}")
        return as_said()


def get_available_backends() -> list:
    """
    Get a list of available post-processing backends.
    
    Returns:
        List of dicts with backend info
    """
    backends = []
    
    # Check llama.cpp
    llama_backend = LlamaCppBackend()
    try:
        import llama_cpp
        llama_available = True
    except ImportError:
        llama_available = False
    
    backends.append({
        "id": "llama_cpp",
        "name": "llama.cpp (Local)",
        "available": llama_available,
        "requires_model": True,
        "description": "Local GGUF cleanup: Qwen3 4B Instruct 2507 for styles (Ultra); Gemma 3 1B and Qwen 3.5 2B for Normal-with-model only.",
    })
    
    # Check Anthropic
    try:
        import anthropic
        anthropic_available = True
    except ImportError:
        anthropic_available = False
    
    backends.append({
        "id": "anthropic",
        "name": "Anthropic Claude (Cloud)",
        "available": anthropic_available,
        "requires_api_key": True,
        "description": "High-quality cloud processing using Claude Haiku. Fast and affordable.",
    })
    
    # Check OpenAI
    try:
        import openai
        openai_available = True
    except ImportError:
        openai_available = False
    
    backends.append({
        "id": "openai",
        "name": "OpenAI (Cloud)",
        "available": openai_available,
        "requires_api_key": True,
        "description": "Cloud processing using GPT-4o-mini. Fast and reliable.",
    })
    
    return backends


def get_template_names() -> list:
    """Legacy function - returns empty list as templates are replaced by tone system."""
    return []


def get_template_descriptions() -> Dict[str, str]:
    """Legacy function - returns empty dict as templates are replaced by tone system."""
    return {}


def get_tone_options() -> list:
    """Get list of available output tones (5 presets)."""
    return [
        {"id": "minimal", "name": "Minimal", "icon": "🎤", "description": "Just removes um/uh. Your exact words."},
        {"id": "professional", "name": "Email", "icon": "✉️", "description": "Greeting, paragraphs, lists and sign-off laid out for you"},
        {"id": "casual", "name": "Text", "icon": "💬", "description": "Short and casual, the way you text"},
        {"id": "dev", "name": "Coding", "icon": "🖥️", "description": "File names, commands and code terms written as you would type them"},
        {"id": "personal", "name": "Personal", "icon": "✨", "description": "Your learned speech patterns"},
    ]


def get_model_tier_info(model_name: str, backend: str = "") -> Dict[str, Any]:
    """
    Get detailed tier information for a model.
    Useful for UI to display recommendations.
    
    Args:
        model_name: The model name/identifier
        backend: The backend type (llama_cpp, openai, anthropic)
    
    Returns dict with:
        - tier: str (tiny, small, standard, large)
        - description: str
        - max_intensity: str
        - smart_formatting_ok: bool
        - quirks: list of known issues
        - recommendations: list of suggestions
    """
    tier = detect_model_tier(model_name, backend=backend)
    tier_info = MODEL_TIERS[tier]
    quirks = get_model_quirks(model_name)
    
    return {
        "tier": tier,
        "description": tier_info["description"],
        "max_intensity": tier_info["max_intensity"],
        "smart_formatting_ok": tier_info["smart_formatting"],
        "quirks": quirks.get("issues", []),
        "recommendations": [
            f"Best with intensity: {tier_info['max_intensity']} or lower",
        ] + ([f"Note: {quirks['workaround']}"] if quirks.get("workaround") else []),
    }


def get_recommended_models() -> list:
    """
    Get list of recommended models for post-processing.
    
    Returns list of dicts with model recommendations by tier.
    """
    return [
        {
            "tier": "recommended",
            # Order and ⭐ must agree with the shipped lineup: the catalog row
            # flagged `recommended` is qwen3-4b-2507 (most reliable in every style,
            # docs/EVAL-2026-09-24.md), and components.MODEL_RECOMMENDATIONS says
            # "qwen3:4b — ⭐ Best overall". Ratcheted by
            # tests/test_catalog_ratchet.py::TestRecommendationsMatchTheLineup.
            "models": [
                {"name": "qwen3:4b", "description": "⭐ Best overall - most reliable in every style we tested (Ultra)"},
                {"name": "gemma3:1b", "description": "Fast and free - fine for Normal; styles need Qwen3 4B"},
                {"name": "qwen3.5:2b", "description": "Leaves text largely unchanged - Normal only"},
            ],
        },
        {
            "tier": "strong_mode",
            "description": "Best for Strong & Caricature (restructuring allowed)",
            "models": [
                {"name": "qwen3:4b", "description": "⭐ Best for Strong & Caricature — sharpest instruction following at 4B"},
                {"name": "qwen3.5:4b", "description": "Newest generation, but thinks before answering (slower)"},
            ],
        },
        {
            "tier": "budget",
            "models": [
                {"name": "smollm2:360m", "description": "Ultra fast but may hallucinate — retired from the shipped lineup, Ollama-only"},
            ],
        },
        {
            "tier": "cloud",
            "models": [
                {"name": "gpt-4o-mini", "description": "Cloud API, very high quality"},
                {"name": "claude-3-haiku", "description": "Cloud API, excellent quality"},
            ],
        },
    ]


def get_model_recommendation_for_style(style: str, strong_mode: bool = False) -> Dict[str, Any]:
    """
    Get model recommendations based on the selected style and mode.
    
    Args:
        style: The output tone (minimal, professional, casual, dev, personal)
        strong_mode: Whether strong mode is enabled
        
    Returns:
        Dict with recommended models and warnings
    """
    if strong_mode:
        return {
            "recommended": ["qwen3:4b"],
            # Sub-3B models are NOT listed: the model-tier cap downgrades strong
            # to standard on them, so advertising them here would be misleading.
            "also_works": ["qwen3.5:4b", "qwen2.5:3b", "llama3.2:3b"],
            "avoid": [],
            "message": "Strong mode allows restructuring and requires a 3B+ model — smaller models fall back to standard. Qwen3 4B is the best local pick.",
        }

    # Standard mode - need models that follow "keep exact words" instructions
    # Graded in docs/EVAL-2026-09-24.md: only Qwen3 4B does the styles well;
    # Gemma 3 1B rewrites meaning and Qwen 3.5 2B leaves text unchanged.
    small_gap = ["gemma3:1b", "qwen3.5:2b"]
    small_reason = "gemma3:1b rewords meaning and qwen3.5:2b leaves text unchanged in testing"
    if style == "minimal":
        return {
            # Only used when Normal is opted into a model (normal_llm_cleanup).
            "recommended": ["qwen3:4b"],
            "also_works": ["qwen3.5:2b"],
            "avoid": ["gemma3:1b"],
            "avoid_reason": "gemma3:1b rewords meaning in testing",
            "message": "Normal needs no model - it removes um/uh instantly.",
        }
    elif style == "dev":
        return {
            "recommended": ["qwen3:4b"],
            "also_works": ["qwen3.5:2b"],
            "avoid": [m for m in small_gap if m != "qwen3.5:2b"] + ["phi3:mini"],
            "avoid_reason": small_reason,
            "message": "Coding writes file names, flags and code terms as typed. Qwen3 4B recommended.",
        }
    elif style == "professional":
        return {
            "recommended": ["qwen3:4b"],
            "also_works": ["qwen3.5:2b"],
            "avoid": [m for m in small_gap if m != "qwen3.5:2b"] + ["phi3:mini"],
            "avoid_reason": small_reason,
            "message": "Email lays out your greeting, paragraphs and sign-off. Qwen3 4B recommended.",
        }
    elif style == "casual":
        return {
            "recommended": ["qwen3:4b"],
            "also_works": ["qwen3.5:2b"],
            "avoid": [m for m in small_gap if m != "qwen3.5:2b"] + ["phi3:mini"],
            "avoid_reason": small_reason,
            "message": "Text keeps your words short and casual. Qwen3 4B recommended.",
        }
    else:  # personal or unknown
        return {
            "recommended": ["qwen3:4b"],
            "also_works": [],
            "avoid": small_gap + ["phi3:mini"],
            "avoid_reason": small_reason,
            "message": "Personal keeps your natural voice. Qwen3 4B recommended.",
        }
