#!/usr/bin/env python3
"""Run Email, Coding, Text and Normal through Aura's own cleanup code and score them.

    python scripts/tone_eval/modes_eval.py --model qwen3-4b.gguf --llama path/to/llama-simple

Each sample goes through process_with_config, so it covers the prompt, the
model, the guards and the fallbacks a real dictation gets. A model may run the
modes when it passes at least 9 in 10 of the "h" and "x" samples with no
invented greeting, name or answer (docs/MODES-2026-12-27.md).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from modes_corpus import SAMPLES, score  # noqa: E402

TONE = {"email": "professional", "coding": "dev", "text": "casual", "normal": "minimal"}


class _EverythingOn:
    """The license gate of an Ultra user; the evaluation is about the writing."""

    def __getattr__(self, _name):
        return lambda *_a, **_k: True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--model", required=True, help="cleanup model (.gguf)")
    parser.add_argument("--llama", required=True, help="llama-simple, with llama-server beside it")
    parser.add_argument("--split", default="thx", help="which samples: any of t, h, x")
    parser.add_argument("--cpu", action="store_true", help="no graphics chip")
    parser.add_argument("--out", type=Path, help="write every result as JSON lines")
    args = parser.parse_args()

    import wayfinder.license as license_module
    license_module.get_feature_gate = lambda *_a, **_k: _EverythingOn()
    from wayfinder.config import DEFAULT_CONFIG
    from wayfinder.core.llama_server import LlamaServerManager
    from wayfinder.core.postprocessor import process_with_config

    config = {**DEFAULT_CONFIG, "post_processing_enabled": True,
              "post_processing_backend": "llama_cpp", "llama_cpp_use_cli": True,
              "llama_cpp_binary": args.llama, "llama_cpp_model_path": args.model,
              "llama_cpp_residency": "instant", "use_gpu": not args.cpu, "custom_vocabulary": []}
    rows = []
    try:
        for sample in (s for s in SAMPLES if s["split"] in args.split):
            log, started = io.StringIO(), time.perf_counter()
            with contextlib.redirect_stdout(log):
                out = process_with_config(
                    sample["text"], {**config, "output_tone": TONE[sample["mode"]]})
            rows.append({"id": sample["id"], "mode": sample["mode"], "split": sample["split"],
                         "seconds": round(time.perf_counter() - started, 3), "out": out,
                         "fails": score(sample, out)})
            if rows[-1]["fails"]:
                print(f"{sample['id']}: {'; '.join(rows[-1]['fails'])}\n    {out!r}")
    finally:
        LlamaServerManager.shutdown()
    if args.out:
        args.out.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    for mode in TONE:
        mine = [r for r in rows if r["mode"] == mode]
        if mine:
            print(f"{mode:7} {sum(not r['fails'] for r in mine)}/{len(mine)}  "
                  f"median {statistics.median(r['seconds'] for r in mine):.2f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
