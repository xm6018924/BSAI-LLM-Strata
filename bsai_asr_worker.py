# -*- coding: utf-8 -*-
"""BSAI Workbench ASR worker.

Runs in a short-lived subprocess so the model's RAM/VRAM is given back the
moment the transcript is done (Basalt keeps ~23 GB of VRAM busy, so a resident
ASR model would starve it).

Usage:  python bsai_asr_worker.py <audio file> [--engine auto|funasr|whisper]
Prints exactly one JSON object on stdout; every library log goes to stderr.

Engines
  funasr   FunASR paraformer-zh + fsmn-vad + ct-punc (CPU, RTF ~0.08, zh/en mixed)
  whisper  openai-whisper large-v3-turbo (CPU fallback, slower, any language)
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import time
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
# 2026-12-22：默认值不再写死本机盘符，换了电脑也指得到（可被环境变量覆盖）
DEFAULT_CACHE = os.environ.get(
    "BSAI_MODELSCOPE_CACHE",
    os.path.normpath(os.path.join(HERE, "_cache", "modelscope")),
)
WHISPER_DIR = os.environ.get(
    "BSAI_WHISPER_DIR",
    os.path.normpath(os.path.join(HERE, "..", "..", "models", "whisper")),
)


def _duration(path: str) -> float | None:
    try:
        with wave.open(path, "rb") as w:
            return round(w.getnframes() / float(w.getframerate()), 2)
    except Exception:
        pass
    try:
        import soundfile as sf
        info = sf.info(path)
        return round(info.frames / float(info.samplerate), 2)
    except Exception:
        return None


def _asr_funasr(path: str) -> dict:
    os.environ.setdefault("MODELSCOPE_CACHE", os.environ.get("BSAI_MODELSCOPE_CACHE", DEFAULT_CACHE))
    from funasr import AutoModel

    t = time.time()
    model = AutoModel(
        model="paraformer-zh",
        vad_model="fsmn-vad",
        punc_model="ct-punc",
        device="cpu",
        disable_update=True,
        disable_pbar=True,
        log_level="ERROR",
    )
    load = round(time.time() - t, 1)
    t = time.time()
    res = model.generate(input=path, batch_size_s=300, hotword="")
    infer = round(time.time() - t, 1)
    text = "".join(str(r.get("text", "")) for r in res).strip()
    return {"engine": "funasr/paraformer-zh", "text": text, "load_s": load, "asr_s": infer}


def _asr_whisper(path: str) -> dict:
    import whisper

    t = time.time()
    model = whisper.load_model("large-v3-turbo", download_root=WHISPER_DIR, device="cpu", in_memory=True)
    load = round(time.time() - t, 1)
    t = time.time()
    res = model.transcribe(path, fp16=False, condition_on_previous_text=False, verbose=False)
    infer = round(time.time() - t, 1)
    return {"engine": "whisper/large-v3-turbo", "text": (res.get("text") or "").strip(),
            "language": res.get("language"), "load_s": load, "asr_s": infer}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("--engine", default="auto", choices=["auto", "funasr", "whisper"])
    args = ap.parse_args()

    if not os.path.isfile(args.audio):
        print(json.dumps({"ok": False, "error": f"no such file: {args.audio}"}, ensure_ascii=False))
        return 2

    out = {"ok": True, "file": os.path.basename(args.audio), "duration": _duration(args.audio)}
    t0 = time.time()
    errors = []
    engines = [args.engine] if args.engine != "auto" else ["funasr", "whisper"]
    for eng in engines:
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):          # library chatter must not break our JSON
                got = _asr_funasr(args.audio) if eng == "funasr" else _asr_whisper(args.audio)
        except Exception as e:                              # noqa: BLE001 - report, then fall back
            errors.append(f"{eng}: {type(e).__name__}: {e}")
            continue
        if got.get("text"):
            out.update(got)
            break
        errors.append(f"{eng}: empty transcript")
    else:
        out.update({"ok": False, "error": "; ".join(errors) or "ASR failed"})
    out["elapsed_s"] = round(time.time() - t0, 1)
    print(json.dumps(out, ensure_ascii=False))
    sys.stdout.flush()
    return 0 if out.get("ok") else 3


if __name__ == "__main__":
    raise SystemExit(main())