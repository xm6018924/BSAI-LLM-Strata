"""tools/qwen4_tokenizer.py - convert a Qwen4-35B-A3B HF tokenizer.json into the Strata pack tokenizer/ layout.

The Strata engine (serve/server.py) loads four files from the pack's `tokenizer/` directory:
  vocab.json       {token: id}
  merges.txt       one "left right" merge per line, rank order
  token_type.json  per-token GGUF type: 1 ordinary, 3 CONTROL, 4 USER_DEFINED
  tokenizer.json   descriptor: pre / vocab_size / n_merges / special_ids / ignore_merges / pre_pattern

A Qwen4 `.strata` pack that ships only the Hugging Face `tokenizer.json` (+ tokenizer_config.json,
generation_config.json, chat_template.jinja) is missing the three derived files, so the engine exits with
"the model's tokenizer is missing (.../tokenizer/vocab.json)".  This module builds them from the HF files,
the same way tools/ling32_tokenizer.py does for Ling-3.2-Air.

Token types follow the GGUF / Strata convention:
  * 4 (USER_DEFINED)  <think>, <tool_call>, </tool_call>, <tool_response>, </tool_response>  -> matched in text always
  * 3 (CONTROL)       every other added special (<|im_start|>, <|im_end|>, <|endoftext|>, FIM, vision, ...)
  * 1 (NORMAL)        the base byte-level BPE vocabulary

The `pre` kind is "qwen4": the qwen35 split rule with ignore_merges on (llama.cpp tokenizer_pre == "qwen4").
"""
from __future__ import annotations

import json
import pathlib
import sys

_TOOLS = pathlib.Path(__file__).resolve().parent
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

try:
    from strata_tokenizer import QWEN35_PATTERN
except ImportError:  # pragma: no cover - embedded python without the ST package's deps
    QWEN35_PATTERN = (
        r"(?:'[sS]|'[tT]|'[rR][eE]|'[vV][eE]|'[mM]|'[lL][lL]|'[dD])"
        r"|[^\r\n\p{L}\p{N}]?[\p{L}\p{M}]+"
        r"|\p{N}"
        r"| ?[^\s\p{L}\p{M}\p{N}]+[\r\n]*"
        r"|\s*[\r\n]+"
        r"|\s+(?!\S)"
        r"|\s+"
    )

PRE = "qwen4"

# Added tokens the family marks USER_DEFINED (type 4) rather than CONTROL (type 3), matching the
# Qwen3.8-Flash-Next reference pack that shares this vocabulary: inline markers matched even without
# parse_special.  Everything else added is CONTROL (3).
USER_DEFINED_CONTENTS = {
    "<tool_call>", "</tool_call>", "<tool_response>", "</tool_response>", "<think>", "</think>",
}


def _resolve_id(content, content_to_id):
    if content is None:
        return None
    return content_to_id.get(content)


def convert(hf_tokenizer_path, out_dir, *, chat_template_path=None,
            eos_token=None, pad_token=None, bos_token=None,
            generation_config_path=None) -> dict:
    """Write the pack tokenizer/ directory from the HF `tokenizer.json`; returns the descriptor cfg."""
    src = pathlib.Path(hf_tokenizer_path)
    tok = json.loads(src.read_text(encoding="utf-8"))
    model = tok["model"]
    if model.get("type") != "BPE":
        raise ValueError(f"expected a BPE tokenizer.json, got {model.get('type')!r}")

    base = dict(model["vocab"])
    added = tok.get("added_tokens") or []
    size = max(max(base.values()) if base else -1,
               max((a["id"] for a in added), default=-1)) + 1

    tokens: list[str | None] = [None] * size
    types = [1] * size
    for t, i in base.items():
        tokens[i] = t
    content_to_id = dict(base)

    for a in added:
        i, content = a["id"], a["content"]
        if tokens[i] is not None and tokens[i] != content:
            raise ValueError(f"token id {i} is both {tokens[i]!r} and the added {content!r}")
        tokens[i] = content
        content_to_id[content] = i
        if content in USER_DEFINED_CONTENTS:
            types[i] = 4
        else:
            types[i] = 3

    if any(t is None for t in tokens):
        holes = [i for i, t in enumerate(tokens) if t is None]
        raise ValueError(f"tokenizer.json leaves {len(holes)} ids without a token (first {holes[0]})")

    merges = [m if isinstance(m, str) else " ".join(m) for m in model["merges"]]

    # Resolve special ids from explicit args, else generation_config.json / tokenizer_config.json.
    gen_cfg = {}
    if generation_config_path and pathlib.Path(generation_config_path).is_file():
        gen_cfg = json.loads(pathlib.Path(generation_config_path).read_text(encoding="utf-8"))
    tc_path = src.parent / "tokenizer_config.json"
    tc = json.loads(tc_path.read_text(encoding="utf-8")) if tc_path.is_file() else {}

    def _tok_name(v):
        return v.get("content") if isinstance(v, dict) else v

    eos_name = eos_token or _tok_name(tc.get("eos_token"))
    pad_name = pad_token or _tok_name(tc.get("pad_token"))
    bos_name = bos_token or _tok_name(tc.get("bos_token"))

    eos_id = _resolve_id(eos_name, content_to_id)
    pad_id = _resolve_id(pad_name, content_to_id)
    bos_id = _resolve_id(bos_name, content_to_id)
    if eos_id is None and isinstance(gen_cfg.get("eos_token_id"), list) and gen_cfg["eos_token_id"]:
        eos_id = int(gen_cfg["eos_token_id"][0])
    elif eos_id is None and isinstance(gen_cfg.get("eos_token_id"), int):
        eos_id = int(gen_cfg["eos_token_id"])
    if pad_id is None and isinstance(gen_cfg.get("pad_token_id"), int):
        pad_id = int(gen_cfg["pad_token_id"])
    if bos_id is None and isinstance(gen_cfg.get("bos_token_id"), int):
        bos_id = int(gen_cfg["bos_token_id"])

    special_ids = {}
    if eos_id is not None:
        special_ids["tokenizer.ggml.eos_token_id"] = int(eos_id)
    if pad_id is not None:
        special_ids["tokenizer.ggml.padding_token_id"] = int(pad_id)
    if bos_id is not None:
        special_ids["tokenizer.ggml.bos_token_id"] = int(bos_id)

    cfg = {
        "model": "gpt2",
        "pre": PRE,
        "vocab_size": size,
        "n_merges": len(merges),
        "special_ids": special_ids,
        "add_bos_token": bool(tc.get("add_bos_token", False)),
        "ignore_merges": bool(model.get("ignore_merges", False)),
        "pre_pattern": QWEN35_PATTERN,
        "pre_pattern_source": "Qwen4-35B-A3B tokenizer.json pre_tokenizer (qwen4 / QWEN35 split, ignore_merges)",
    }

    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "vocab.json").write_text(json.dumps({t: i for i, t in enumerate(tokens)}, ensure_ascii=False),
                                    encoding="utf-8")
    (out / "merges.txt").write_text("\n".join(merges), encoding="utf-8")
    (out / "token_type.json").write_text(json.dumps(types), encoding="utf-8")
    (out / "tokenizer.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")

    tpl = pathlib.Path(chat_template_path) if chat_template_path else (src.parent / "chat_template.jinja")
    if tpl.is_file():
        (out / "chat_template.jinja").write_text(tpl.read_text(encoding="utf-8"),
                                                 encoding="utf-8", newline="\n")
    return cfg


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Convert a Qwen4 HF tokenizer.json into a Strata pack tokenizer/ dir.")
    ap.add_argument("--hf-tokenizer", required=True, help="HF tokenizer.json path")
    ap.add_argument("--out", required=True, help="pack tokenizer/ output directory")
    ap.add_argument("--generation-config", help="generation_config.json (optional special-id fallback)")
    args = ap.parse_args(argv)
    cfg = convert(args.hf_tokenizer, args.out, generation_config_path=args.generation_config)
    print("tokenizer/: vocab %d, merges %d, pre %s, ignore_merges %s, specials %s"
          % (cfg["vocab_size"], cfg["n_merges"], cfg["pre"], cfg["ignore_merges"], cfg["special_ids"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
