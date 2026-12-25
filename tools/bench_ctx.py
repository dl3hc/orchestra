"""Benchmark: response speed of Ollama models at different context lengths.

Measures per (model, num_ctx, prompt size): load time, prompt processing (tok/s), generation (tok/s),
time to first token and whether the model fits entirely in VRAM (size_vram == size).
num_ctx is set per request — nothing is changed permanently on the server.

    uv run python tools/bench_ctx.py --host http://localhost:11434 --models qwen4:latest --ctx 131072 65536
"""
from __future__ import annotations

import argparse
import json
import time
import uuid

import httpx

FILLER = ("The following section is context material from a codebase. "
          "def process(item):\n    return transform(item) if item.valid else None\n")


def prompt_of(tokens: int) -> str:
    # ~4 characters per token; at the end a short, unique task
    body = (FILLER * (tokens * 4 // len(FILLER) + 1))[: tokens * 4]
    # unique start so that Ollama's prompt cache (KV reuse) does not skew the measurement
    return f"Run {uuid.uuid4()}\n" + body +"\n\nTask: Name in exactly one sentence what the material is about."


def run(host: str, model: str, num_ctx: int, tokens: int) -> dict:
    t0 = time.time()
    r = httpx.post(f"{host}/api/generate", timeout=1800, json={
        "model": model, "prompt": prompt_of(tokens), "stream": False, "keep_alive": "10m",
        "options": {"num_ctx": num_ctx, "num_predict": 200, "temperature": 0}, "think": False})
    r.raise_for_status()
    d = r.json()
    wall = time.time() - t0
    ps = httpx.get(f"{host}/api/ps", timeout=30).json().get("models", [])
    m = next((x for x in ps if x["name"] == model), {})
    ns = 1e9
    return {
        "model": model, "num_ctx": num_ctx, "prompt_tokens": d.get("prompt_eval_count"),
        "load_s": round(d.get("load_duration", 0) / ns, 1),
        "prompt_tok_s": round(d.get("prompt_eval_count", 0) / max(d.get("prompt_eval_duration", 1) / ns, 1e-9), 1),
        "gen_tok_s": round(d.get("eval_count", 0) / max(d.get("eval_duration", 1) / ns, 1e-9), 1),
        "first_token_s": round((d.get("load_duration", 0) + d.get("prompt_eval_duration", 0)) / ns, 1),
        "wall_s": round(wall, 1),
        "vram_gb": round(m.get("size_vram", 0) / 1e9, 1), "total_gb": round(m.get("size", 0) / 1e9, 1),
        "fully_on_gpu": m.get("size_vram") == m.get("size"),
        "loaded_ctx": m.get("context_length"),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="http://localhost:11434")
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--ctx", nargs="+", type=int, default=[131072])
    ap.add_argument("--sizes", nargs="+", type=int, default=[2000, 30000, 60000, 110000])
    ap.add_argument("--out", default="bench_ctx.jsonl")
    a = ap.parse_args()
    with open(a.out, "a", encoding="utf-8") as fh:
        for model in a.models:
            for ctx in a.ctx:
                for size in [s for s in a.sizes if s < ctx * 0.9]:
                    try:
                        res = run(a.host, model, ctx, size)
                    except Exception as exc:
                        res = {"model": model, "num_ctx": ctx, "target_tokens": size, "error": str(exc)}
                    print(json.dumps(res, ensure_ascii=False), flush=True)
                    fh.write(json.dumps(res, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
