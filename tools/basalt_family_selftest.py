"""Basalt 三家族自检：这台机器该用哪个引擎、装没装、能不能起、能不能出字。

     python tools/basalt_family_selftest.py            # 只体检（不占显存、不起服务）
     python tools/basalt_family_selftest.py --run      # 体检 + 真起一次引擎 + 发一句话验证出字
     python tools/basalt_family_selftest.py --family ampere   # 假装本机是 30 系，检查解析与报错

体检项：
  1. 本机每块 N 卡的算力（nvidia-smi compute_cap，老驱动用卡名兜底）
  2. 按算力推出来的引擎家族，以及 engines/ 里三个家族各装了什么版本
  3. 当前家族实际会用的引擎目录 / exe / serve / python / 引擎自报版本
  4. 引擎 bin 的 FFmpeg 库是否齐（0.11 发行包不带）
  5. 生成的 basalt-run-8088.json 能不能过引擎自己的 config_check

换机后先跑这一条，比看 basalt-startup.log 快。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PLUGIN_DIR)


def _load_manager():
    """strata_manager 顶层 import folder_paths（ComfyUI 才有），自检时给它一个最小替身。"""
    try:
        import folder_paths  # noqa: F401
    except Exception:
        import types
        stub = types.ModuleType("folder_paths")
        for rel in ("ComfyUI/models", "models", "../models"):
            cand = os.path.normpath(os.path.join(PLUGIN_DIR, "..", "..", rel))
            if os.path.isdir(cand):
                stub.models_dir = cand
                break
        stub.get_folder_paths = lambda *a, **k: [getattr(stub, "models_dir", "")]
        sys.modules["folder_paths"] = stub
    import strata_manager
    return strata_manager


def main(argv=None):
    ap = argparse.ArgumentParser(description="Basalt 三家族自检")
    ap.add_argument("--run", action="store_true", help="真起一次引擎并发一句话验证出字")
    ap.add_argument("--family", default=None, help="临时强制家族（blackwell/ada/ampere），只影响本次")
    ap.add_argument("--ctx", type=int, default=16384)
    args = ap.parse_args(argv)

    if args.family:
        os.environ["BSAI_BASALT_FAMILY"] = args.family

    sm = _load_manager()
    b = sm.BasaltManager
    ok = True

    gpus = sm._basalt_gpus()
    print("== 1. 显卡 ==")
    if not gpus:
        print("  没探测到 N 卡（nvidia-smi 和 torch 都没给出设备）")
    for g in gpus:
        fam = None
        for f in sm.BASALT_FAMILIES:
            if g.get("cc") is not None and any(abs(float(g["cc"]) - c) < 0.05 for c in f["caps"]):
                fam = f
                break
        print(f"  [{g['index']}] {g['name']}  算力 {sm._fmt_cc(g.get('cc'))}  -> "
              f"{(fam or {}).get('label', '不在 Basalt 支持列表')}")

    print("\n== 2. 家族解析 ==")
    fam = b.family()
    print(f"  本机将使用: {b.family_hint(fam) if fam else b.family_hint(None)}")
    print(f"  已装家族  : {b.engine_families_installed() or '无'}")
    for f in sm.BASALT_FAMILIES:
        dirs = b.family_dirs(f)
        mark = "  <- 本机" if fam and f["id"] == fam["id"] else ""
        print(f"    {f['id']:<9} {f['cards']:<18} {dirs if dirs else '未安装'}{mark}")
        for d in dirs:
            marker = os.path.join(b.engines_dir(), d, "BSAI-ENGINE-FAMILY.json")
            if os.path.isfile(marker):
                try:
                    meta = json.load(open(marker, encoding="utf-8"))
                    print(f"              release={meta.get('release')} repo={meta.get('repo')}")
                except Exception:
                    pass

    print("\n== 3. 当前引擎 ==")
    st = b.engine_status()
    for k in ("engine_root", "engine_exe", "version", "packs"):
        print(f"  {k:<12}: {st.get(k)}")
    print(f"  python      : {b.python()}")
    flags = b.engine_flags()
    print(f"  --list-flags: {len(flags) if flags else '不支持（按 0.7 老口径）'}")

    print("\n== 4. FFmpeg 库（图片/视频输入要用） ==")
    root = st.get("engine_root")
    if root and os.path.isdir(os.path.join(root, "bin")):
        have = [f for f in os.listdir(os.path.join(root, "bin")) if f.lower().startswith("avformat")]
        print(f"  {'齐' if have else '缺，启动时会从别的引擎借'} {have}")
    else:
        print("  跳过（没有引擎目录）")

    print("\n== 5. config 自检 ==")
    if st.get("engine_exe") and st.get("packs"):
        pack = b.resolve_pack(None)
        cfg, err = b.build_config(pack, args.ctx, "Auto", 0, vision="cpu")
        if err:
            print(f"  生成失败: {err}")
            ok = False
        else:
            path = os.path.join(PLUGIN_DIR, "tools", ".cache", "basalt-run-8088.selftest.json")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(cfg, fh, ensure_ascii=False, indent=2)
            print(f"  config: {path}")
            print(f"  engine 段: {cfg['engine']}")
            print(f"  serve 额外参数: {b.serve_extra_args(args.ctx)}")
            check = os.path.join(root, "serve", "config_check.py")
            if os.path.isfile(check):
                r = subprocess.run([b.python(), "-m", "serve.config_check", path,
                                    "--engine-bin", st["engine_exe"], "--json"],
                                   cwd=root, capture_output=True, text=True)
                print(f"  config_check rc={r.returncode}")
                if r.returncode != 0:
                    ok = False
                    print((r.stdout or "")[-1500:])
                    print((r.stderr or "")[-800:])
    else:
        print("  跳过（缺引擎或 .basalt 包）")
        ok = False

    if not args.run:
        print("\n结论:", "可跑" if ok else "有阻塞项（见上）")
        return 0 if ok else 1

    print("\n== 6. 真起一次（会占显存，约 1-2 分钟装载） ==")
    good, msg = b.ensure_running(ctx=args.ctx, kv="Auto", wait_timeout=900, vision="cpu")
    print(f"  ensure_running -> {good} / {msg}")
    if not good:
        return 1
    try:
        import urllib.request
        body = json.dumps({"model": (b._model_ids or ["qwen4-35b-a3b"])[0],
                           "messages": [{"role": "user", "content": "用一句话说明你现在跑在什么引擎上"}],
                           "max_tokens": 64, "stream": False}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{sm.BASALT_ENGINE_PORT}/v1/chat/completions",
                                     data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=240) as r:
            out = json.loads(r.read().decode("utf-8", "replace"))
        text = (out.get("choices") or [{}])[0].get("message", {}).get("content", "")
        print(f"  出字: {text.strip()[:200]}")
        print(f"\n结论: {b.family_hint()} 引擎可用")
    finally:
        b._stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
