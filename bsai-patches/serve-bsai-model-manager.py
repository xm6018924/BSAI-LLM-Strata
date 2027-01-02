"""
BSAI Strata Model Manager
- Manages Strata engine lifecycle
- Provides HTTP API for model switching
"""
import os
import sys
import json
import time
import mimetypes
import subprocess
import shutil
import threading
import http.server
import socketserver
from html.parser import HTMLParser
from pathlib import Path

# Config
MANAGER_PORT = 8081
STRATA_PORT = 8080   # BSAI Strata 引擎 / BSAI 网页（切换模型时原地重启，保持占用）
FLINT_PORT = 8082    # Flint 40B 独立 llama.cpp 引擎（与 Strata 并行，互不占用端口）
DEEPSEEK_PORT = 8083 # DeepSeek V4.1 独立 strata-dsv41 引擎（与 Strata 并行，互不占用端口）
QWEN4_PORT = 8084    # Qwen4-35B-A3B GGUF，llama.cpp（llama-server）
QWEN4S_PORT = 8086   # Qwen4-35B-A3B .strata，strata-q4-lite 引擎（Strata Control 拉起）
BASALT_PORT = 8087   # Basalt（50/40/30 系自适应引擎家族），读自有 .basalt 包
GLIMMER_PORT = 8089  # Meta Muse-Glimmer 1.5 30B（strata-glimmer 引擎，GGUF + mmproj + DFlash-2）；8085 已归 Nemotron
HY4_PORT = 8090      # 腾讯 Hy4.1-Flash 220B-A12B（strata-hy4 引擎，.strata + Engram + Vision + DFly2.1）
NEMOCHONK_PORT = 8091  # Mistral 5 Nano NemoChonk-95B-A7B（strata-nemochonk 引擎，.strata + DMTP5 + Vision）
SEPPIA_UI_PORT = 8093  # BSAI 工作台（seppia_ui_proxy.py，复用 Strata\serve\web 皮肤，/v1 反代到引擎）
SEPPIA_PORT = 8094     # Seppia 引擎本体（C++/CUDA 单二进制，直读 Qwen4 GGUF）
INSTALL_DIR = Path(__file__).parent
PYTHON_EXE = sys.executable
# 上游组件的角色映射（tools/upstream_sync.py 写）：哪个 control 目录服务哪一档。
# 0.1.82 起官方 retired 了 DeepSeek，8080/8086 走新 control，8083 只能留在最后一个支持的旧 control。
_UPSTREAM_STATE = INSTALL_DIR.parent / "tools" / "upstream_state.json"


def _control_usable(d):
    """control 目录是否可用：必须有 serve/server.py。

    上游下载被中断/被清理后常留下空壳目录（只有 .gitignore），旧代码只判 is_dir()
    就会把角色指到空壳、运行期再退回老源码，于是补丁只命中 4/8。
    """
    try:
        return bool(d) and (d / "serve" / "server.py").is_file()
    except OSError:
        return False


def _control_ver_key(d):
    """排序键：(是否完整 bundle, 版本号)。Strata-0.1.92 > Strata 源码。"""
    import re
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", d.name)
    ver = tuple(int(x) for x in m.groups()) if m else (0, 0, 0)
    is_bundle = (d / "BUNDLE.json").is_file() or (d / "COMMIT").is_file()
    return (1 if is_bundle else 0, ver)


def _fallback_control(role, why):
    """映射不可用时选最新的完整 control，而不是老源码 INSTALL_DIR。

    老源码 control（Strata，0.2.x 源码态）版式与新版不同，serve/server.py 的视觉
    上报补丁只能命中 4/8，等于静默丢掉"能看图"的能力。宁可换一个完整 bundle，
    也不要不吭声地降级。
    """
    base = INSTALL_DIR.parent
    cands = [c for c in base.glob("Strata*")
             if not c.name.endswith("_backup") and _control_usable(c)]
    cands.sort(key=_control_ver_key, reverse=True)
    pick = cands[0] if cands else INSTALL_DIR
    tail = "" if pick != INSTALL_DIR else "（没有完整 control，只能用老源码；建议先跑 upstream_sync.py apply --targets control）"
    print(f"[BSAI Manager] 角色 {role} 的 control {why}，改用最新完整 control {pick.name}{tail}")
    return pick


def _control_dir_for(role):
    """按 upstream_state.json 选 control 目录。

    映射缺失 / 指到空壳 / 目录不完整时，选最新的完整 control，避免回落到版式
    不兼容的老源码再触发"能力补丁 4/8"这类静默降级。
    """
    try:
        st = json.loads(_UPSTREAM_STATE.read_text(encoding="utf-8"))
        cand = INSTALL_DIR.parent / st["roles"][role]["control_dir"]
        if _control_usable(cand):
            return cand
        return _fallback_control(role, f"{cand.name} 不完整")
    except FileNotFoundError:
        return _fallback_control(role, "映射文件不存在")
    except Exception as e:
        return _fallback_control(role, f"映射读取失败: {e}")
# BSAI 工作台静态页（与引擎 8080 同一套皮肤），由常驻管理器 8081 兜底托管，
# 这样任何引擎没起来时，"返回 BSAI 工作台"都有页面可回。
WEB_DIR = INSTALL_DIR / "serve" / "web"


def _find_brand_logo():
    """按多候选顺序找 BSAI 品牌图标，返回存在的第一个 Path，都没有返回 None。

    候选：当前 control 目录 serve/web/、插件根 bsai-patches/、插件根 web/、
    插件根 serve/web/；png 优先，找不到再退 .ico。这样无论管理器跑在源码态
    Strata/ 还是某个 Strata-0.1.9x bundle 里，品牌图标都不会 404 裂图。
    """
    candidates = []
    for base in (INSTALL_DIR, INSTALL_DIR.parent):
        candidates += [
            base / "serve" / "web" / "bsai-logo.png",
            base / "bsai-patches" / "serve-web-bsai-logo.png",
            base / "web" / "bsai-logo.png",
            base / "web" / "bsai-logo.ico",
        ]
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _main_run_configs():
    """主档（Q2_0/IQ2_XS/IQ3_XXS/IQ3_S）的 run config 路径。

    只认 MODELS 里带 json 且不是 deepseek 的那几个：deepseek 的 exe 指向
    engine-dsv41，q4s 的是 shapes/q4_lite，都不能被主引擎绑定覆盖。
    """
    names = {v["json"] for v in MODELS.values()
             if v.get("json") and "deepseek" not in v["json"].lower()}
    return [INSTALL_DIR / n for n in sorted(names) if (INSTALL_DIR / n).is_file()]


def _engine_candidates():
    """现成的主引擎 exe：engines/engine/<ver>-.../strata.exe（新版优先）> Strata/engine/strata.exe。"""
    out = []
    eng_root = INSTALL_DIR.parent / "engines" / "engine"
    if eng_root.is_dir():
        out.extend(sorted(eng_root.glob("*/strata.exe")))

    def key(e):
        import re as _re
        m = _re.search(r"(\d+)\.(\d+)\.(\d+)", e.parent.name)
        return (1, tuple(int(x) for x in m.groups())) if m else (0, (0, 0, 0))

    out.sort(key=key, reverse=True)
    legacy = INSTALL_DIR / "engine" / "strata.exe"
    if legacy.is_file():
        out.append(legacy)
    return out


def repair_engine_bind():
    """run config 的 exe 指向不存在的引擎时，开机自动绑到现成的最新引擎（相对路径）。

    换电脑、或只把 engines/engine/<ver> 整个目录拷进插件时，配置里往往还留着上一台机
    的绝对路径（C:\\BSAI\\...\\Strata\\engine\\strata.exe）或已经不存在的旧 engine\\strata.exe。
    以前要手工跑 upstream_sync.py apply --targets engine 才会改写；现在启动时自愈，
    用户把引擎目录放对、双击启动脚本就能跑。
    """
def _engine_ver(exe):
    """引擎 exe 的版本：优先读同目录 BUILD.json / engine-component.json，退回目录名。"""
    import re as _re
    for meta in ("BUILD.json", "engine-component.json"):
        try:
            v = str(json.loads((exe.parent / meta).read_text(encoding="utf-8-sig")).get("version") or "")
        except Exception:                 # noqa: BLE001
            continue
        m = _re.search(r"(\d+)\.(\d+)\.(\d+)", v)
        if m:
            return tuple(int(x) for x in m.groups())
    m = _re.search(r"(\d+)\.(\d+)\.(\d+)", exe.parent.name)
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def repair_engine_bind():
    """run config 的 exe 缺失、或比现成的最新引擎旧时，开机自动重绑（相对路径）。

    换电脑、或只把 engines/engine/<ver> 整个目录拷进插件时，配置里往往还留着上一台机
    的绝对路径、或指向已经不用的旧 engine\\strata.exe。以前要手工跑
    upstream_sync.py apply --targets engine 才会改写；现在启动时自愈：
    把引擎目录放对、双击启动脚本，就自动用上最新的那份。
    """
    cands = _engine_candidates()
    if not cands:
        print("[BSAI Manager] 引擎绑定: engines/engine 下没有 strata.exe（主档需要引擎包："
              "放到 engines/engine/<ver>-windows-x86_64-cuda-cuda13/ 后重启即可自动绑定）")
        return
    best = cands[0]
    best_ver = _engine_ver(best)
    rel = os.path.relpath(best, INSTALL_DIR)
    fixed = []
    for cfg_path in _main_run_configs():
        try:
            raw = cfg_path.read_text(encoding="utf-8-sig")
            cfg = json.loads(raw)
        except Exception:                 # noqa: BLE001
            continue
        cur = str(cfg.get("exe") or "")
        if not cur:
            continue
        cur_abs = Path(cur) if os.path.isabs(cur) else (INSTALL_DIR / cur)
        if cur_abs.resolve() == best.resolve():
            continue
        if cur_abs.is_file() and _engine_ver(cur_abs) >= best_ver:
            continue                      # 现成的引擎已经不比最新的旧，不动
        backup = cfg_path.with_suffix(cfg_path.suffix + ".bak_before_engine_bind")
        try:
            if not backup.exists():
                backup.write_text(raw, encoding="utf-8")
            cfg["exe"] = rel
            cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=4), encoding="utf-8")
            fixed.append(f"{cfg_path.name} → {rel}")
        except OSError as e:
            print(f"[BSAI Manager] 引擎绑定失败 {cfg_path.name}: {e}")
    if fixed:
        print(f"[BSAI Manager] 引擎绑定已自愈（统一到最新引擎 {best_ver_str(best_ver)}）:")
        for line in fixed:
            print(f"[BSAI Manager]   · {line}")


def _env_bootstrap_for(model_name) -> None:
    """任意启动入口（五个 .bat / ComfyUI 节点）都零操作换机：起服务前先按本机硬件摆对文件。

    入口与档位的对应：IQ* / Q*_* → 主引擎；qwen4s → q4_lite 形状引擎；glimmer → glimmer 形状引擎；
    deepseek / basalt / flint 不吃 Strata 引擎（或另有自己的引擎目录），这里跳过。

    做的事就是 bsai_env_bootstrap.ensure_for：探测本机平台/厂商/算力/驱动，缺引擎按正确变体补装，
    并把 run config 里失效的 exe / 引擎 lib_dirs / 超显存的参数 / 被占端口改回来。
    只碰插件自己目录里的文件；不改启动器、不写环境变量、不动 ComfyUI 主程序。
    """
    low = str(model_name or "").strip().lower()
    if low.startswith("qwen4s") or low.startswith("q4"):
        shape = "q4_lite"
    elif low.startswith("glimmer"):
        shape = "glimmer"
    elif low.startswith("hy4"):
        shape = "hy4"                     # 腾讯 Hy4.1-Flash：strata-hy4 形状引擎
    elif low.startswith(("nemochonk", "mistral")):
        shape = "nemochonk"               # Mistral 5 Nano：strata-nemochonk 形状引擎
    elif low.startswith("deepseek"):
        shape = "dsv41"                   # 引擎在 Strata\engine-dsv41 下，按 dsv41 包补
    elif low.startswith(("seppia", "sfumato")):
        shape = None                      # Seppia 自带 C++ 单二进制，不吃 Strata 引擎
    elif low.startswith(("iq", "q2", "q3", "q4_0", "q5", "q6", "q8", "auto", "q2_0", "q3_")):
        shape = "main"                    # 主档量化标签：IQ2_XS / IQ3_S / Q2_0 …
    else:
        shape = None                      # basalt / flint：不吃 Strata 引擎，只保证 control 在
    try:
        import importlib.util as _ilu
        import pathlib as _pl

        _p = _pl.Path(__file__).resolve().parent.parent / "bsai_env_bootstrap.py"
        if not _p.is_file():
            return
        _spec = _ilu.spec_from_file_location("bsai_env_bootstrap", _p)
        _mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        _ok, _msg = _mod.ensure_entry(shape)
        print(f"[BSAI Manager] 环境自愈[{shape or 'control'}] {'ok' if _ok else '缺件'}：{_msg}")
    except Exception as _e:               # noqa: BLE001
        print(f"[BSAI Manager] 环境自愈跳过：{_e}")


def best_ver_str(v):
    return ".".join(str(x) for x in v)


# Model options
MODELS = {
    "Q2_0": {"json": "strata-q2_0.json", "desc": "最快 / fastest"},
    "IQ2_XS": {"json": "strata-iq2_xs.json", "desc": "略好 / better"},
    "IQ3_XXS": {"json": "strata-iq3_xxs.json", "desc": "更好 / good"},
    "IQ3_S": {"json": "strata-iq3_s.json", "desc": "最好质量 / best quality"},
    "flint": {"json": None, "desc": "Flint 40B 编程模型 / coding"},
    "deepseek": {"json": "strata-deepseek-v4.1-flash-1214-ist-das-2.00bpw.json",
                 "desc": "DeepSeek V4.1-Flash 1214 推理 / reasoning"},
    "qwen4": {"json": None, "desc": "Qwen4-35B-A3B GGUF（llama.cpp 8084）"},
    "qwen4s": {"json": None, "desc": "Qwen4-35B-A3B .strata（strata-q4-lite 8086）"},
    "basalt": {"json": None, "desc": "Basalt（.basalt 包 · 50/40/30 系自适应 8087）"},
    "glimmer": {"json": None, "desc": "Meta Muse-Glimmer 1.5 30B（strata-glimmer 8089）"},
    "glimmer-nsfw": {"json": None,
                     "desc": "Meta Muse-Glimmer 1.5 30B NSFW 最开放版（CHiPS-Abliterated · strata-glimmer 8089）"},
    "hy4": {"json": None, "desc": "腾讯 Hy4.1-Flash 220B-A12B（strata-hy4 8090）"},
    "nemochonk": {"json": None, "desc": "Mistral 5 Nano NemoChonk 95B-A7B（strata-nemochonk 8091）"},
    "seppia": {"json": None,
               "desc": "Qwen4-35B-A3B GGUF（Seppia 引擎 · 8093 工作台 / 8094 引擎）"},
    "ninfer": {"json": None,
               "desc": "⚡ NInfer 2.0 · KVMem（ninfer-actkv-2.0 · 多架构单包 · 只认 v3 产物）"},
}

# ------------------------------------------------------------------
# NInfer 2.0（ninfer-actkv-2.0 · CUDA 13 多架构单包）档位
# 引擎版本 / 产物容器版本 / 启动参数全部由插件侧 NInferManager.preview_profile() 现算，
# 这里不复制一份参数表：2.0 的 KVMem/512K/DFlash2 只在 strata_manager 里维护。
# 端口是引擎自己挑的（管理器占着 8081，8082/8083… 也都被各档占着），
# 所以卡片上的 port 一律取实时值，静态表只做兜底。
NINFER_LABEL = "⚡ NInfer 2.0 · KVMem 512K"
NINFER_FALLBACK_PORT = 8092
#: NInfer 只提供 OpenAI 接口、没有自带网页：切完回管理器工作台，不要跳到引擎端口。
NINFER_HAS_WEB = False
# Meta Muse-Glimmer 1.5 30B 权重目录（strata-glimmer 引擎）
# 规格对齐上游 strata_control/glimmer_family.py：30B dense 多模态，Apache-2.0，
# 默认 128K 上下文（最大 1M），ViT-G/14 mmproj 视觉侧车 + DFlash-2 投机解码侧车。
# 权重只放 models/LLM/glimmer（不进 C 盘）；主模型为 GGUF，侧车文件名以 dflash-/mmproj- 开头。
GLIMMER_FAMILY = "glimmer"
GLIMMER_MODEL_DIR = "glimmer"
GLIMMER_DEFAULT_BUILD = "GSQ-RCO-IQ3_S"
GLIMMER_DEFAULT_CONTEXT = 131_072
GLIMMER_MAX_CONTEXT = 1_048_576
#: 主模型 GGUF：build -> 文件名（与上游 glimmer_family 保持一致）。
GLIMMER_BUILD_FILES = {
    "GSQ-RCO-IQ2_XS": "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ2_XS.gguf",
    "GSQ-RCO-IQ2_S":  "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ2_S.gguf",
    "GSQ-RCO-IQ3_XXS": "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_XXS.gguf",
    "GSQ-RCO-IQ3_S":  "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_S.gguf",
    "NVFP4":          "Muse-Glimmer-1.5-30B-NVFP4.gguf",
    "UD-Q4_K_XL":     "Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf",
    "UD-IQ4_XS":      "Muse-Glimmer-1.5-30B-UD-IQ4_XS.gguf",
    "UD-Q5_K_XL":     "Muse-Glimmer-1.5-30B-UD-Q5_K_XL.gguf",
    "UD-Q6_K_XL":     "Muse-Glimmer-1.5-30B-UD-Q6_K_XL.gguf",
    "Q8_0":           "Muse-Glimmer-1.5-30B-Q8_0.gguf",
    "BF16":           "Muse-Glimmer-1.5-30B-BF16.gguf",
    "INT4-Q4_K":      "Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf",
}
#: 各构建的主模型体积（GiB，上游 glimmer_family.FILE_BYTES / 1024**3），仅用于工作台展示。
GLIMMER_BUILD_GIB = {
    "GSQ-RCO-IQ2_XS": 10.23, "GSQ-RCO-IQ2_S": 10.99, "GSQ-RCO-IQ3_XXS": 11.76,
    "GSQ-RCO-IQ3_S": 12.52, "NVFP4": 15.24, "UD-Q4_K_XL": 14.61, "UD-IQ4_XS": 14.60,
    "UD-Q5_K_XL": 20.28, "UD-Q6_K_XL": 24.44, "Q8_0": 27.58, "BF16": 51.90, "INT4-Q4_K": 14.61,
}
GLIMMER_SIDECAR_PREFIXES = ("dflash-", "mmproj-")
GLIMMER_ENGINE_EXES = ("strata-glimmer.exe", "strata-glimmer")

#: 最开放版（NSFW · CHiPS-Abliterated）：权重单独一个目录，主模型文件名带 CHiPS-Abliterated，
#: 规格对齐上游 glimmer_family.KUJIRACHAN_GSQ_BUILDS / KUJIRACHAN_GSQ_FILES。
#: 引擎、端口、侧车（dflash-/mmproj-）与标准档完全同一套，只是主模型换成 ABLITERATED 对齐。
GLIMMER_NSFW_MODEL_DIR = "Muse-Glimmer-1.5-30B NSFW"
GLIMMER_NSFW_DEFAULT_BUILD = "GSQ-RCO-CHiPS-IQ3_S"
GLIMMER_NSFW_BUILD_FILES = {
    "GSQ-RCO-CHiPS-IQ2_XS":  "Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-IQ2_XS.gguf",
    "GSQ-RCO-CHiPS-IQ2_S":   "Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-IQ2_S.gguf",
    "GSQ-RCO-CHiPS-IQ3_XXS": "Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-IQ3_XXS.gguf",
    "GSQ-RCO-CHiPS-IQ3_S":   "Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-IQ3_S.gguf",
}
GLIMMER_NSFW_BUILD_GIB = {
    "GSQ-RCO-CHiPS-IQ2_XS": 10.23, "GSQ-RCO-CHiPS-IQ2_S": 10.99,
    "GSQ-RCO-CHiPS-IQ3_XXS": 11.76, "GSQ-RCO-CHiPS-IQ3_S": 12.52,
}
GLIMMER_NSFW_LABEL = "Meta Muse-Glimmer 1.5 30B NSFW（最开放版）"
GLIMMER_NSFW_HINT = ("CHiPS-Abliterated 最开放对齐：拒答/收敛层被削掉，内容尺度按模型原样输出；"
                     "多模态编码 + DFlash-2 投机解码，引擎/端口/侧车与标准档同一套，"
                     "默认 128K 上下文（最大 1M）")

#: 档位 -> 变体描述。新增 Glimmer 家族档位只在这里加一项，其余代码全部按 key 取。
GLIMMER_VARIANTS = {
    "glimmer": {
        "model_dir": GLIMMER_MODEL_DIR,
        "default_build": GLIMMER_DEFAULT_BUILD,
        "build_files": GLIMMER_BUILD_FILES,
        "build_gib": GLIMMER_BUILD_GIB,
        "label": "Meta Muse-Glimmer 1.5 30B",
        "hint": ("多模态编码 + 投机解码：主模型 GGUF + mmproj 视觉侧车 + DFlash-2 草稿模型；"
                 "默认 128K 上下文（最大 1M），Apache-2.0"),
        "nsfw": False,
    },
    "glimmer-nsfw": {
        "model_dir": GLIMMER_NSFW_MODEL_DIR,
        "default_build": GLIMMER_NSFW_DEFAULT_BUILD,
        "build_files": GLIMMER_NSFW_BUILD_FILES,
        "build_gib": GLIMMER_NSFW_BUILD_GIB,
        "label": GLIMMER_NSFW_LABEL,
        "hint": GLIMMER_NSFW_HINT,
        "nsfw": True,
    },
}

# ------------------------------------------------------------------
# Strata 0.2.43 / 0.2.44 新增的两条形状引擎档
#   · hy4       —— 腾讯 Hy4.1-Flash（220B-A12B，DFly2.1 无损草稿 + Vision 分片）
#   · nemochonk —— Mistral 5 Nano NemoChonk-Nano-95B-A7B（DMTP-5 草稿 + Vision 分片）
# 规格对齐上游 strata_control/hy4_family.py、nemochonk_family.py：两者都是 .strata 包
# + 独立侧车，引擎程序按形状装在 engines/shapes/<shape>/engine/，run config 里写
# component:strata-hy4 / component:strata-nemochonk。权重只放 models/LLM（本机该目录
# 已联接到 G 盘），不进 C 盘；未下载权重时只上报 ready=false 并点名缺哪几个文件。
HY4_FAMILY = "hy4-flash"
HY4_TAG = "hy4-flash-"
HY4_MODEL_DIR = "Hy4.1-Flash"
HY4_DEFAULT_BUILD = "IQ2_CH"
# 0.2.43 起 Hy4.1-Flash 只发 AngelSlim GGUF：每档两片（shard1 主干+专家 / shard2 共享 Engram，
# 三档同一份 63,360,616,128 B）。旧 Hy4.0 的 SQ-64/96/128 .strata 只做本机兼容读，不再提供下载。
HY4_BUILD_FILES = {
    "IQ2_CH": "Hy4.1-flash-IQ2_CH-00001-of-00002.gguf",
    "IQ2_AH": "Hy4.1-flash-IQ2_AH-00001-of-00002.gguf",
    "Q4_K_M": "Hy4.1-flash-Q4_K_M-00001-of-00002.gguf",
}
HY4_BUILD_EXTRA = {
    build: (f"Hy4.1-flash-{build}-00002-of-00002.gguf",) for build in HY4_BUILD_FILES
}
HY4_BUILD_GIB = {"IQ2_CH": 117.44, "IQ2_AH": 125.73, "Q4_K_M": 156.79}
HY4_SIDECARS = {
    "drafter": "Hy4.1-flash-DFly2.1-Q8_0.gguf",
    "vision": "mmproj-Hy4.1-flash-bf16.gguf",
    "tokenizer": "tokenizer.json",
}
HY4_ENGINE_EXES = ("strata-hy4.exe", "strata-hy4")

NEMOCHONK_FAMILY = "nemochonk"
NEMOCHONK_TAG = "nemochonk-"
NEMOCHONK_MODEL_DIR = "NemoChonk"
NEMOCHONK_DEFAULT_BUILD = "Ultra"
NEMOCHONK_BUILD_FILES = {
    "Ultra": "NemoChonk-Nano-95B-A7B-Ultra.strata",
    "Compact": "NemoChonk-Nano-95B-A7B-Compact.strata",
    "CHiPS-Ultra": "NemoChonk-Nano-95B-A7B-CHiPS-Abliterated-Ultra.strata",
    "CHiPS-Compact": "NemoChonk-Nano-95B-A7B-CHiPS-Abliterated-Compact.strata",
}
NEMOCHONK_BUILD_GIB = {"Ultra": 47.22, "Compact": 35.53,
                       "CHiPS-Ultra": 47.22, "CHiPS-Compact": 35.53}
NEMOCHONK_SIDECARS = {
    "dmtp5": "NemoChonk-Nano-95B-A7B-DMTP5.strata",
    "vision": "NemoChonk-Nano-95B-A7B-Vision.strata",
    "tekken": "tokenizer/tekken.json",
}
NEMOCHONK_ENGINE_EXES = ("strata-nemochonk.exe", "strata-nemochonk")

#: 一条形状档的完整描述：扫描、切档、setup.py 生成配置都读这一张表，避免两处口径漂移。
SHAPE_TIERS = {
    "hy4": {
        "title": "腾讯 Hy4.1-Flash",
        "label": "🔥 腾讯 Hy4.1-Flash · 220B-A12B",
        "family": HY4_FAMILY,
        "tag": HY4_TAG,
        "dir": HY4_MODEL_DIR,
        "default": HY4_DEFAULT_BUILD,
        "build_files": HY4_BUILD_FILES,
        "build_extra": HY4_BUILD_EXTRA,
        "build_gib": HY4_BUILD_GIB,
        "sidecars": HY4_SIDECARS,
        "exes": HY4_ENGINE_EXES,
        "port": HY4_PORT,
        "engine": "strata-hy4",
        # 首次生成配置要跑 iq_pack.py 读 shard1 建 pack（40GB 写盘），给足 2h。
        "setup_timeout": 7200,
        "hint": ("腾讯 220B-A12B MoE（12B 激活）· AngelSlim GGUF 两片装（IQ2_CH 117.4GiB / IQ2_AH 125.7 / Q4_K_M 156.8，"
                 "shard2 三档共享 59GiB）· DFly2.1 草稿 + mmproj-BF16 视觉 · strata-hy4 引擎 · "
                 "默认 128K（可到 1M）· IQ2_CH 需 64GB 内存、12GB 卡即可起，放不下的专家走 SSD"),
    },
    "nemochonk": {
        "title": "Mistral 5 Nano NemoChonk 95B-A7B",
        "label": "🐋 Mistral 5 Nano · NemoChonk 95B-A7B",
        "family": NEMOCHONK_FAMILY,
        "tag": NEMOCHONK_TAG,
        "dir": NEMOCHONK_MODEL_DIR,
        "default": NEMOCHONK_DEFAULT_BUILD,
        "build_files": NEMOCHONK_BUILD_FILES,
        "build_gib": NEMOCHONK_BUILD_GIB,
        "sidecars": NEMOCHONK_SIDECARS,
        "exes": NEMOCHONK_ENGINE_EXES,
        "port": NEMOCHONK_PORT,
        "engine": "strata-nemochonk",
        # 50GB 包要做 size+sha256 校验，慢盘给 1h。
        "setup_timeout": 3600,
        "hint": ("Mistral AI 95.2B / 6.7B 激活 MoE · .strata 包（Ultra 47.2 GiB / Compact 35.5 GiB）"
                 "+ DMTP-5 草稿分片 + Vision 分片 + tokenizer/ · strata-nemochonk 引擎 · "
                 "默认 128K（最大 1M）· 12GB 卡即可起，放不下的专家走内存/SSD"),
    },
}


# 这一份管理器该有的能力（旧版只有四个 Strata 量化档）。补丁没回写、上游重装退回旧文件时，
# 靠这个清单在启动横幅和 Unknown model 报错里直接说出来，而不是留一句看不懂的异常。
MANAGER_CAPABILITIES = ("basalt", "qwen4s", "qwen4", "deepseek", "glimmer", "glimmer-nsfw",
                        "hy4", "nemochonk", "seppia", "switch-lock", "orphan-reap")


def _manager_fingerprint() -> str:
    """正在跑的是哪一份管理器：路径 / 大小 / sha256 头 / 改动时间。

    换电脑、上游重装、补丁没回写时，现场只会看到一句 `Unknown model: basalt`；
    把指纹打出来就能立刻认出「跑的是 8 KB 的旧版」还是「新版没被回写」。
    """
    import hashlib
    p = Path(__file__).resolve()
    try:
        data = p.read_bytes()
        stat = p.stat()
    except OSError as e:                      # noqa: BLE001
        return f"{p}（读不到：{e}）"
    return ("{}（{} B · sha256 {} · 改动于 {}）"
            .format(p, len(data), hashlib.sha256(data).hexdigest()[:12],
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime))))


def _missing_capabilities() -> list:
    """旧版管理器缺哪些能力：basalt 档在不在、切换锁在不在。"""
    p = Path(__file__).resolve()
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return list(MANAGER_CAPABILITIES)
    missing = []
    if "basalt" not in text:
        missing.append("basalt")
    if "_SWITCH_LOCK" not in text:
        missing.append("switch-lock")
    if "_finish_switch" not in text:
        missing.append("orphan-reap")
    if "qwen4s" not in text:
        missing.append("qwen4s")
    if "glimmer" not in text:
        missing.append("glimmer")
    if "hy4" not in text:
        missing.append("hy4")
    if "nemochonk" not in text:
        missing.append("nemochonk")
    if "seppia" not in text:
        missing.append("seppia")
    if "dspark" not in text:
        missing.append("deepseek")
    return missing


def _unknown_model_message(model_name, live_models) -> str:
    """未知档位不该只丢一句 ValueError —— 把「跑的是哪份文件、有哪些档、怎么补」一次说清。"""
    have = ", ".join(sorted(live_models)[:40]) or "（空）"
    lines = [
        f"Unknown model: {model_name}",
        f"  正在运行的管理器: {_manager_fingerprint()}",
        f"  这份管理器认识的档位: {have}",
    ]
    missing = _missing_capabilities()
    if missing:
        lines.append(f"  缺少能力: {', '.join(missing)} —— 这是旧版管理器（补丁没回写）")
        lines.append("  修法（任选一条，都在插件根下执行）:")
        lines.append("    pwsh -File bsai-patches\\apply-patches.ps1          # 只回写 BSAI 补丁")
        lines.append("    python tools\\upstream_sync.py apply                 # 升级 + 回写补丁（会查网）")
        lines.append("  回写后必须重启管理器进程（关卡口重开 bat），引擎不受影响。")
    else:
        lines.append("  补丁看起来是新的；请确认 bat / 命令行传的模型名拼写，"
                     "或该档是否还没安装（缺引擎 / 缺 .basalt 包）。")
    return "\n".join(lines)


# Flint 40B: 独立 llama.cpp 引擎（非 Strata），固定端口 FLINT_PORT=8082，不占用 8080
FLINT_MODEL_CANDIDATES = ("flint-UD-Q3_K_XL.gguf", "flint-UD-Q4_K_XL.gguf")
FLINT_ALIAS = "Flint-40B"


def _integration_root():
    """整合包根（绘世启动器.exe 同级）——相对路径探测，跨盘符可移植。"""
    p = Path(__file__).resolve().parents[4]
    return p


def _pick_engine_dir(base):
    """BSAI-llama.cpp 按显卡算力/驱动选出的子目录（CUDA 13 / CUDA 12.4 双构建）。"""
    sel = base / "engine-selection.json"
    if not sel.is_file():
        return base
    try:
        import json
        rel = str(json.loads(sel.read_text(encoding="utf-8")).get("selected") or ".")
    except Exception:
        return base
    if rel in (".", "", "None", "none"):
        return base
    cand = base / rel
    return cand if (cand / "llama-server.exe").exists() else base


def _find_llama_server():
    """在整合包根下寻找移植的 llama-server.exe（优先 BSAI-llama.cpp）。"""
    root = _integration_root()
    # 本体也可能装在 custom_nodes 下（BSAI-llama.cpp 插件自带 llama-server.exe），
    # 整合包根下没有就直接去插件目录找，否则 Flint 启动线程会抛 FileNotFoundError
    for rel in ("BSAI-llama.cpp", "llama.cpp",
                "ComfyUI/custom_nodes/BSAI-llama.cpp",
                "ComfyUI/custom_nodes/llama.cpp"):
        base = root / rel
        if not base.exists():
            continue
        cand = _pick_engine_dir(base) / "llama-server.exe"
        if cand.exists():
            return str(cand)
    raise FileNotFoundError(
        "llama-server.exe 未找到（整合包根/BSAI-llama.cpp 或 /llama.cpp）: %s" % root)


def _engines_dir():
    """引擎目录：管理器可能跑在插件根，也可能跑在 Strata/ 子目录里。"""
    for base in (INSTALL_DIR, INSTALL_DIR.parent):
        d = base / "engines"
        if d.is_dir():
            return d
    return None


def _ensure_basalt_ffmpeg_dlls():
    """Basalt 读视频要的是 FFmpeg 共享库（avformat-63.dll 等），不是 ffmpeg.exe。

    0.7.1 的归档里带这些 DLL，0.7.3 / 0.11 三家族的 bin 目录只有 exe；引擎启动时按
    exe 同级目录加载，缺库就会在请求时报 "this server cannot read video: no FFmpeg
    libraries found"。目标 bin 必须是“本机算力选中的那份引擎”，不能按目录名排
    （basalt-ada-* / basalt-ampere-* 会排到 basalt-0.x 前面），所以直接问
    BasaltManager 当前解析出来的工程。
    """
    try:
        sm = _import_strata_manager()
        n = sm.BasaltManager.ensure_bin_dlls()
    except Exception as e:
        print(f"[BSAI Manager] basalt ffmpeg dll check skipped: {e}")
        return
    if n:
        print(f"[BSAI Manager] basalt ffmpeg dlls +{n}")


# ---------------------------------------------------------------- local ASR
# 音频没有"原生"多模态通道：Basalt 各档的 input 只有 text/image/video，
# 所以工作台把音频先本地转写成文字，再交给模型做理解/推理。
ASR_MODELSCOPE_CACHE = os.environ.get(
    "BSAI_MODELSCOPE_CACHE",
    # 2026-12-22：不再写死本机盘符。默认落在插件内 _cache/modelscope
    # （本机可放一个指向大容量盘的目录联接，分发到别的电脑则各自下载）。
    os.path.normpath(str(INSTALL_DIR / ".." / "_cache" / "modelscope")),
)
ASR_MAX_BYTES = 300 * 1024 * 1024
_asr_model = None
_asr_lock = threading.Lock()


def _funasr_model():
    """FunASR paraformer-zh（CPU，RTF≈0.08）。首次调用加载约 45 s，之后常驻内存。"""
    global _asr_model
    if _asr_model is None:
        os.environ.setdefault("MODELSCOPE_CACHE", ASR_MODELSCOPE_CACHE)
        from funasr import AutoModel
        _asr_model = AutoModel(model="paraformer-zh", vad_model="fsmn-vad", punc_model="ct-punc",
                               device="cpu", disable_update=True, disable_pbar=True,
                               log_level="ERROR")
    return _asr_model


def _audio_duration(path):
    try:
        import wave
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


def transcribe_audio(path):
    """返回 {ok,text,engine,duration,elapsed_s}；FunASR 失败时退到 whisper 子进程。"""
    t0 = time.time()
    out = {"ok": False, "duration": _audio_duration(path)}
    try:
        with _asr_lock:
            res = _funasr_model().generate(input=path, batch_size_s=300, hotword="")
        text = "".join(str(r.get("text", "")) for r in res).strip()
        if text:
            out.update({"ok": True, "engine": "funasr/paraformer-zh", "text": text,
                        "elapsed_s": round(time.time() - t0, 1)})
            return out
        # VAD 一帧人声都没框到：纯音乐/纯音效。这不是失败，别再去跑 40 s 的 whisper。
        out.update({"ok": True, "engine": "funasr/paraformer-zh", "text": "",
                    "note": "no speech detected (instrumental or sound-only audio)",
                    "elapsed_s": round(time.time() - t0, 1)})
        return out
    except Exception as e:
        out["error"] = f"funasr: {type(e).__name__}: {e}"

    worker = next((b / "bsai_asr_worker.py" for b in (INSTALL_DIR, INSTALL_DIR.parent)
                   if (b / "bsai_asr_worker.py").is_file()), None)
    if worker:
        try:
            env = dict(os.environ, PYTHONIOENCODING="utf-8",
                       MODELSCOPE_CACHE=os.environ.get("MODELSCOPE_CACHE", ASR_MODELSCOPE_CACHE))
            r = subprocess.run([PYTHON_EXE, str(worker), str(path), "--engine", "whisper"],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=1800, env=env)
            line = (r.stdout or "").strip().splitlines()
            j = json.loads(line[-1]) if line else {}
            if j.get("ok"):
                j["elapsed_s"] = round(time.time() - t0, 1)
                return j
            out["error"] += f" | whisper: {j.get('error') or (r.stderr or '')[-300:]}"
        except Exception as e:
            out["error"] += f" | whisper worker: {type(e).__name__}: {e}"
    out["elapsed_s"] = round(time.time() - t0, 1)
    return out


def _resolve_engine_exe(cfg):
    """engine-dsv41 的版本目录名因机器而异（0.1.55 / 0.1.56 / 0.1.59…）。

    run json 里的 exe 写的是某台机器上的具体版本目录，换台机器从 GitHub 拉下来就指空。
    这里在 exe 文件不存在时，到 Strata\\engine-dsv41\\ 下找实际存在的 strata-dsv41.exe
    （目录名倒序=新版本优先），把 exe 与 lib_dirs 一起改过去。
    """
    exe = cfg.get("exe")
    if isinstance(exe, str) and exe.strip():
        p = Path(exe)
        if not p.is_absolute():
            p = INSTALL_DIR / p
        if p.is_file():
            return False
    base = INSTALL_DIR / "engine-dsv41"
    if not base.is_dir():
        return False
    cands = sorted((q for q in base.glob("*/strata-dsv41.exe") if q.is_file()),
                   key=lambda q: q.parent.name, reverse=True)
    if not cands:
        return False
    best = cands[0]
    cfg["exe"] = ".\\engine-dsv41\\" + best.parent.name + "\\strata-dsv41.exe"
    cfg["lib_dirs"] = ["engine-dsv41\\" + best.parent.name]
    print(f"[BSAI Manager] engine exe 指向缺失，已改用 {best.parent.name}")
    return True


def _ensure_pack_model_dir(pack_dir):
    """pack 的 ds4.txt 里 `model_dir` 是绝对路径（本机是 G:\\…\\DeepSeek\\dsv41-1214\\UD-IQ2_XXS）。

    换一台机器、或者权重换了盘符，这个目录就不存在，引擎会把整包读空／直接报错。
    这里按 tensors.txt 的 `file 0` 文件名，在本机 models\\LLM\\DeepSeek 下递归找出真实
    目录，改写 model_dir 这一行（原 ds4.txt 留 .bak_modeldir 备份，只做一次）。
    """
    ds4 = Path(pack_dir) / "ds4.txt"
    tensors = Path(pack_dir) / "tensors.txt"
    if not ds4.is_file() or not tensors.is_file():
        return False
    try:
        lines = ds4.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    except OSError:
        return False
    cur, idx = None, None
    for i, ln in enumerate(lines):
        if ln.startswith("model_dir "):
            cur, idx = ln[len("model_dir "):].strip(), i
            break
    if idx is None:
        return False
    if cur and Path(cur).is_dir():
        return False
    first = None
    try:
        for ln in tensors.read_text(encoding="utf-8", errors="replace").splitlines()[:80]:
            if ln.startswith("file 0 "):
                first = ln.split(None, 2)[2].strip()
                break
    except OSError:
        return False
    if not first:
        return False
    root = _find_models_base() / "LLM" / "DeepSeek"
    if not root.is_dir():
        return False
    hit = None
    for cand in root.rglob(Path(first).name):
        if cand.is_file():
            hit = cand.parent
            break
    if hit is None:
        print(f"[BSAI Manager] pack model_dir 找不到权重: {Path(pack_dir).name} (file 0={Path(first).name})")
        return False
    lines[idx] = "model_dir " + str(hit)
    try:
        bak = ds4.with_name("ds4.txt.bak_modeldir")
        if not bak.exists():
            shutil.copy2(ds4, bak)
        ds4.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as e:
        print(f"[BSAI Manager] pack model_dir 纠正失败: {e}")
        return False
    print(f"[BSAI Manager] pack model_dir 已纠正: {Path(pack_dir).name} -> {hit}")
    return True


def _ensure_slow_engine_timeouts(json_file):
    """DeepSeek 2bpw 的专家跑在 RAM 里：一张图 1-3 分钟，三帧视频 5 分钟起步。

    Strata serve 默认一批静默几秒到几分钟就判「the engine said nothing ... the server
    ended the engine」，图片稍多就白跑。这里把静默上限抬到 30 分钟、首字等待抬到 1 小时；
    只往上抬，不覆盖用户已经设得更大的值。0（=永远等）不采用，卡死时还得能收尸。
    """
    try:
        cfg = json.loads(json_file.read_text(encoding="utf-8-sig"))
    except Exception as e:
        print(f"[BSAI Manager] 慢引擎超时配置跳过: {e}")
        return
    changed = False
    if _resolve_engine_exe(cfg):
        changed = True
    for key, floor in (("engine_silence_s", 1800), ("engine_ready_s", 3600)):
        cur = cfg.get(key)
        if not isinstance(cur, (int, float)) or cur < floor:
            cfg[key] = floor
            changed = True
    if changed:
        json_file.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        print("[BSAI Manager] 慢引擎超时已放宽: engine_silence_s=1800, engine_ready_s=3600")


def _find_flint_model():
    """在 models/LLM/flint/ 下寻找 Flint GGUF（优先 Q3_K_XL）。"""
    try:
        import folder_paths
        base = Path(folder_paths.models_dir)
    except Exception:
        base = _integration_root() / "ComfyUI" / "models"
    for name in FLINT_MODEL_CANDIDATES:
        cand = base / "LLM" / "flint" / name
        if cand.exists():
            return str(cand)
    raise FileNotFoundError(
        "Flint GGUF 未找到（%s 下 %s）" % (base / "LLM" / "flint",
                                     " / ".join(FLINT_MODEL_CANDIDATES)))


# --------- Qwen4 家族：复用插件根目录的 strata_manager（Qwen4Manager / StrataQ4Manager） ----------
_qwen_mgr = None


def _import_strata_manager():
    """把插件里的 strata_manager 导进来——Qwen4 的启动/健康检查逻辑都写在那儿，别在这里重写一份。"""
    global _qwen_mgr
    if _qwen_mgr is not None:
        return _qwen_mgr
    plugin = INSTALL_DIR.parent                 # ...\BSAI-LLM-Strata
    comfyui = INSTALL_DIR.parents[2]            # ...\ComfyUI（folder_paths 在这里）
    for p in (str(plugin), str(comfyui)):
        if p not in sys.path:
            sys.path.insert(0, p)
    import strata_manager as sm
    _qwen_mgr = sm
    return sm


def _stop_qwen4_engines():
    """切回 8080/8083 之前把 8084/8086 放掉，否则它们占着显存，新的引擎起不来。"""
    try:
        sm = _import_strata_manager()
    except Exception as e:
        print(f"[BSAI Manager] Qwen4 管理器导入失败（跳过释放）: {e}")
        return
    for label, mgr, port in (("Qwen4 GGUF", getattr(sm, "Qwen4Manager", None), QWEN4_PORT),
                             ("Qwen4 Strata", getattr(sm, "StrataQ4Manager", None), QWEN4S_PORT),
                             ("Basalt", getattr(sm, "BasaltManager", None), BASALT_PORT)):
        if mgr is None:
            continue
        try:
            if mgr.health(timeout=1.0).get("ok"):
                mgr.stop()
                print(f"[BSAI Manager] 已停止 {label} @{port}")
        except Exception:
            pass
        try:
            free_port(port)
        except Exception:
            pass


# --------- 自动生成缺失的 strata-*.json 配置 ----------
_DEEPSEEK_BUILD_PATTERNS = [
    ("1214-UD-IQ2_XXS", "1214-IST-DAS-2.00bpw"),
    ("GSQ-RCO-IQ2_XXS", "IST-DAS-2.00bpw"),
    ("GSQ-RCO-IQ2_XS",  "IST-DAS-2.25bpw"),
    ("GSQ-RCO-IQ1_M",   "IST-DAS-1.75bpw"),
    ("UD-Q8_K_XL",      "UD-Q8_K_XL"),
]


def _find_models_base():
    """找到 ComfyUI/models/ 根目录。优先 import folder_paths, 失败用相对路径探测。"""
    try:
        import folder_paths
        return Path(folder_paths.models_dir)
    except Exception:
        # bat 直接启动时没 ComfyUI 环境，用相对路径: Strata/ -> custom_nodes/ -> ComfyUI/ -> models/
        cand = Path(__file__).resolve().parents[2] / "models"
        if cand.is_dir():
            return cand
        # 再 fallback: 整合包根下的 ComfyUI/models/
        cand2 = Path(__file__).resolve().parents[4] / "ComfyUI" / "models"
        return cand2


def _detect_deepseek_target():
    """从 models/LLM/DeepSeek 下探测可用的 DeepSeek build label (如 IST-DAS-2.00bpw)。"""
    base = _find_models_base() / "LLM" / "DeepSeek"
    if not base.is_dir():
        return None
    found = set()
    for root, _dirs, files in os.walk(str(base)):
        for f in files:
            low = f.lower()
            if not low.endswith(".gguf"):
                continue
            for pat, label in _DEEPSEEK_BUILD_PATTERNS:
                if pat.lower() in low and "engram" not in low and "mmproj" not in low and "dspark" not in low:
                    found.add(label)
                    break
    order = {"IST-DAS-2.00bpw": 0, "IST-DAS-2.25bpw": 1, "IST-DAS-1.75bpw": 2, "UD-Q8_K_XL": 3}
    if not found:
        return None
    return sorted(found, key=lambda x: order.get(x, 99))[0]


# --------- DeepSeek 多变体：models/LLM/DeepSeek 下有多少构建，工作台就能选多少个 ---------
# 引擎 strata-dsv41 吃的是 pack（ds4.txt + tensors.txt + expert-profile.bin + tokenizer/），
# pack 由 setup.py 从 GGUF 分片 + engram + dspark 生成，默认落在
# models/LLM/Qwen3.8-Flash-Next/Strata-data/packs/。所以「能不能切」看 pack 是否完整，
# 模型目录只用来给名称、体积和来源路径（下载了新档、pack 还没建时也能显示出来）。
DEEPSEEK_PACK_PREFIX = "deepseek-v4.1-flash-"
_DEEPSEEK_PACK_FILES = ("ds4.txt", "tensors.txt", "expert-profile.bin")
# 越靠前越优先；第一个 ready 的档自动成为 "deepseek" 默认档
_DEEPSEEK_ORDER = {
    "1214-ist-das-2.00bpw": 0, "1214-dspark-ist-das-2.00bpw": 0.5,
    "1214-exp4-ist-das-2.00bpw": 0.6, "1214-exp4-stream-ist-das-2.00bpw": 0.7,
    "ist-das-2.00bpw": 1, "ist-das-2.25bpw": 2,
    "ist-das-1.75bpw": 3, "ud-iq1_s": 4, "ud-iq1_m": 5, "ud-q8_k_xl": 9,
}
_DEEPSEEK_VARIANT_CACHE = {"at": 0.0, "items": []}
_DEEPSEEK_VARIANT_TTL = 30.0


def _packs_dir():
    return _find_models_base() / "LLM" / "Qwen3.8-Flash-Next" / "Strata-data" / "packs"


def _pack_ready(pack):
    try:
        p = Path(pack)
        return p.is_dir() and all((p / f).is_file() for f in _DEEPSEEK_PACK_FILES)
    except Exception:
        return False


def _scan_deepseek_builds():
    """扫 models/LLM/DeepSeek，按分片文件名认出每一套构建：{label_lower: {...}}。

    分片命名 ...-0000N-of-0000M.gguf；一套构建的分片可能分散在几个子目录
    （dsv41-1214 的 UD-IQ2_XXS/ 与 engram/），所以按 label 跨目录并集统计。
    """
    import re
    base = _find_models_base() / "LLM" / "DeepSeek"
    agg = {}
    if not base.is_dir():
        return agg
    shard_re = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.I)
    for root, dirs, files in os.walk(str(base)):
        dirs[:] = [d for d in dirs if d != ".cache"]
        label = None
        for f in files:
            low = f.lower()
            if not low.endswith(".gguf") or "engram" in low or "mmproj" in low or "dspark" in low:
                continue
            for pat, pat_label in _DEEPSEEK_BUILD_PATTERNS:
                if pat.lower() in low:
                    label = pat_label
                    break
            if label:
                break
        if not label:
            continue
        key = label.lower()
        e = agg.setdefault(key, {"label": label, "dir": root, "bytes": 0,
                                 "have": set(), "total": 0})
        dir_bytes = 0
        for f in files:
            m = shard_re.search(f)
            if not m:
                continue
            e["have"].add(int(m.group(1)))
            e["total"] = max(e["total"], int(m.group(2)))
            try:
                dir_bytes += (Path(root) / f).stat().st_size
            except OSError:
                pass
        e["bytes"] = max(e.get("bytes", 0), dir_bytes)   # 多目录可能各有一份同分片，取最大不累加
        # 展示目录取分片最多的那个（engram 目录只有一个 file，不当主体）
        if dir_bytes > e.get("_best", 0):
            e["best"] = root
            e["_best"] = dir_bytes
    return agg


def _deepseek_display(label):
    """档位短名（左侧栏/model 按钮上显示的那一列）。

    侧栏按钮宽度有限，一律压成 `DeepSeek V4.1-<版本><档位>`，长句子搬到 hint（悬停可见）：
        1214-...2.00bpw        -> DeepSeek V4.1-1214
        1214-dspark-...        -> DeepSeek V4.1-1214dspark
        1214-exp4-...          -> DeepSeek V4.1-1214pro
        1214-exp4-stream-...   -> DeepSeek V4.1-1214stream
    dspark / 专家档与同代普通档共用权重，只有推理参数不同：短名后仍必须一眼分开，
    否则「同名两档」正是之前版本号混淆的老问题。
    """
    low = label.lower()
    rel = "1214" if low.startswith("1214-") else "1017"
    if "dspark" in low:
        tag = "dspark"
    elif "exp4-stream" in low:
        tag = "stream"
    elif "exp4" in low:
        tag = "pro"
    elif "q8" in low:
        tag = "Q8"
    else:
        tag = ""
    return f"DeepSeek V4.1-{rel}{tag}"


def _deepseek_hint(label):
    """档位用途提示：鼠标悬停/下拉副标题用，一档一句，说清「什么场景该选它」。

    实测口径（同 prompt / temperature=0 / 96 tokens，172.19 机器）：
      1214          prefill 116.8s (0.7 tok/s)，生成 0.77~0.87 tok/s
      1214-dspark   prefill 122.9s (0.6 tok/s)，生成 0.88 tok/s（+7%），
                    接受率 94~100%，但端到端 +15%（prefill 不受益）
      1214-exp4     prefill 大幅提速、生成 1.5 tok/s（15 题短题 13/15 对，
                    短题均 20.7s、长文 192 tok = 1.41 tok/s）
      1214-exp4-stream  PCIe lane 在这台 24GB 卡上是负收益：引擎自己实测
                    66.7 vs 45.8 ms（+45.8%）后主动停用流式，前 5 题被标定拖到 60~87s
      1214-dspark（本轮三档对照）第 5 题起引擎进程直接消失、8083 掉线，未跑完
    """
    low = label.lower()
    if "exp4-stream" in low:
        return ("实验档：4 专家 + DS4_STREAM 单卡流式 decode。本机实测负收益"
                "（引擎自判比纯 CPU lane 慢 20~46% 后自动停用流式），仅作对照保留")
    if "exp4" in low:
        return ("短交互首选：每 token 取 4 个专家（原生 6），读取量 2.451→1.634 GB（-33%）；"
                "实测短题 1.5 tok/s、长文 1.41 tok/s（默认 1214 约 0.7）；质量可能略降，重要任务用默认 1214")
    if "dspark" in low:
        return ("短提示 + 长结构化输出：生成 +7%（0.77→0.88 tok/s）、接受率 94~100%；"
                "但 prefill 不受益（端到端 +15%），且本机 24GB 卡实测易崩，长文请用普通 1214")
    if low.startswith("1214-"):
        return "默认档：长提示词、长文、多轮长上下文都走这档，预填最快（116.8s / 0.7 tok/s）"
    if low.startswith("ist-das"):
        return "1017 代权重：老工作流复现历史效果时用，新任务优先 1214"
    return "DeepSeek V4.1 Flash 其他量化档"


def deepseek_variants(force=False):
    """DeepSeek 可选项清单：pack 齐=可直接切，只有 GGUF=显示但需先建包。"""
    now = time.time()
    if not force and now - _DEEPSEEK_VARIANT_CACHE["at"] < _DEEPSEEK_VARIANT_TTL:
        return _DEEPSEEK_VARIANT_CACHE["items"]

    packs = _packs_dir()
    items = {}
    if packs.is_dir():
        for d in packs.iterdir():
            if not d.is_dir() or not d.name.lower().startswith(DEEPSEEK_PACK_PREFIX):
                continue
            label = d.name[len(DEEPSEEK_PACK_PREFIX):]
            if label.startswith("_"):
                continue
            items[label.lower()] = {"label": label, "pack": d, "ready": _pack_ready(d),
                                    "dir": None, "gb": None, "shards": None, "complete": None}
    for key, b in _scan_deepseek_builds().items():
        e = items.setdefault(key, {"label": b["label"],
                                   "pack": packs / (DEEPSEEK_PACK_PREFIX + key),
                                   "ready": False, "dir": None, "gb": None,
                                   "shards": None, "complete": None})
        complete = bool(b["total"]) and b["have"] >= set(range(1, b["total"] + 1))
        e.update({"dir": b.get("best") or b["dir"], "gb": round(b["bytes"] / (1024 ** 3), 1),
                  "shards": b["total"] or None, "have": len(b["have"]), "complete": complete})
        if not e["ready"]:
            e["ready"] = _pack_ready(e["pack"])

    # 专家档（exp4 / exp4-stream）与普通 1214 共用同一个 pack 目录：按目录扫描只能
    # 产出一个 label，所以这两档按「同 pack、不同 run json」显式注入，面板里才能分开选。
    _base_pack = packs / (DEEPSEEK_PACK_PREFIX + "1214-ist-das-2.00bpw")
    if "1214-ist-das-2.00bpw" in items and _pack_ready(_base_pack):
        for _extra in ("1214-exp4-IST-DAS-2.00bpw", "1214-exp4-stream-IST-DAS-2.00bpw"):
            items.setdefault(_extra.lower(), {"label": _extra, "pack": _base_pack, "ready": True,
                                              "dir": None, "gb": None, "shards": None,
                                              "complete": None})

    ordered = sorted(items.values(), key=lambda v: _DEEPSEEK_ORDER.get(v["label"].lower(), 50))
    default_key = next((v["label"].lower() for v in ordered if v["ready"]), None)
    out = []
    for v in ordered:
        slug = v["label"].lower()
        out.append({
            "label": v["label"],
            "key": "deepseek" if slug == default_key else "deepseek:" + slug,
            "display": _deepseek_display(v["label"]),
            "hint": _deepseek_hint(v["label"]),
            "json": f"strata-deepseek-v4.1-flash-{slug}.json",
            "ready": bool(v["ready"]),
            "shards": v.get("shards"),
            "shards_present": v.get("have"),
            "dir": v["dir"],
            "size_gb": v["gb"],
            "pack": str(v["pack"]),
        })
    _DEEPSEEK_VARIANT_CACHE.update({"at": now, "items": out})
    return out


# ------------------------------------------------------------------ Glimmer 权重扫描
_GLIMMER_CACHE: dict = {}
_GLIMMER_TTL = 30.0


def _glimmer_variant(key="glimmer"):
    """档位 key -> 变体描述；未知 key 一律退回标准档，避免前端拼错就崩。"""
    return GLIMMER_VARIANTS.get(str(key or "glimmer"), GLIMMER_VARIANTS["glimmer"])


def _glimmer_dir(key="glimmer"):
    return _find_models_base() / "LLM" / _glimmer_variant(key)["model_dir"]


def _glimmer_sidecar_present(folder, prefix):
    """目录里是否存在指定前缀的侧车文件（mmproj- / dflash-）。"""
    if not folder.is_dir():
        return False
    for f in folder.iterdir():
        if f.is_file() and f.name.lower().startswith(prefix):
            return True
    return False


def glimmer_model(key="glimmer"):
    """扫 models/LLM/<变体目录> 下的 Muse-Glimmer 1.5 主模型 GGUF（忽略 mmproj-/dflash- 侧车）。

    只有主 GGUF 落地才算 ready；mmproj（视觉）与 DFlash-2（投机解码）作为侧车单独上报，
    工作台据此提示缺哪些附件。缓存 30s 按档位各存一份，与 deepseek 变体一致。
    """
    key = key if key in GLIMMER_VARIANTS else "glimmer"
    v = GLIMMER_VARIANTS[key]
    now = time.time()
    cached = _GLIMMER_CACHE.get(key) or {"at": 0.0, "item": None}
    if cached["item"] is not None and now - cached["at"] < _GLIMMER_TTL:
        return cached["item"]

    folder = _glimmer_dir(key)
    found = {}
    sidecars = {"mmproj": False, "dflash": False}
    if folder.is_dir():
        for f in folder.iterdir():
            if not f.is_file():
                continue
            low = f.name.lower()
            if low.startswith(GLIMMER_SIDECAR_PREFIXES):
                if low.startswith("mmproj-"):
                    sidecars["mmproj"] = True
                else:
                    sidecars["dflash"] = True
                continue
            if not low.endswith(".gguf"):
                continue
            for build, fname in v["build_files"].items():
                if f.name.lower() == fname.lower():
                    found[build] = f
                    break

    ready_build = None
    # 默认档优先；否则取目录里出现的第一个主模型。
    if v["default_build"] in found:
        ready_build = v["default_build"]
    elif found:
        ready_build = sorted(found, key=lambda b: v["build_gib"].get(b, 99))[0]

    model_file = found.get(ready_build) if ready_build else None
    size_gb = v["build_gib"].get(ready_build) if ready_build else None
    item = {
        "label": v["label"],
        "desc": f"{v['label']} · {ready_build or '未下载权重'} · strata-glimmer · {GLIMMER_PORT}",
        "hint": v["hint"],
        "ready": model_file is not None,
        "build": ready_build,
        "model_dir": str(folder) if folder.is_dir() else None,
        "model_file": str(model_file) if model_file else None,
        "size_gb": size_gb,
        "has_mmproj": sidecars["mmproj"],
        "has_dflash": sidecars["dflash"],
        "available_builds": sorted(found.keys()),
        "nsfw": bool(v["nsfw"]),
    }
    _GLIMMER_CACHE[key] = {"at": now, "item": item}
    return item


# ------------------------------------------------------------------ Hy4 / NemoChonk 权重扫描
_SHAPE_TIER_CACHE: dict = {}
_SHAPE_TIER_TTL = 30.0


def _shape_tier_dir(spec):
    return _find_models_base() / "LLM" / spec["dir"]


def shape_tier_model(key):
    """扫 models/LLM/<dir> 下的 .strata 主包与侧车，返回工作台需要的全部字段。

    只有主包落地才算 ready；Engram / Vision / DMTP-5 / tokenizer 作为侧车单独上报，
    工作台据此提示还缺哪几件。缓存 30s，与 Glimmer / DeepSeek 变体一致。
    """
    spec = SHAPE_TIERS[key]
    now = time.time()
    cached = _SHAPE_TIER_CACHE.get(key) or {"at": 0.0, "item": None}
    if cached["item"] is not None and now - cached["at"] < _SHAPE_TIER_TTL:
        return cached["item"]

    folder = _shape_tier_dir(spec)
    found: dict = {}
    sidecars = {name: False for name in spec["sidecars"]}
    if folder.is_dir():
        try:
            files = {f.name.lower(): f for f in folder.iterdir() if f.is_file()}
        except OSError:
            files = {}
        for build, fname in spec["build_files"].items():
            hit = files.get(fname.lower())
            if hit is None:
                continue
            # 多片 GGUF（Hy4 每档两片）必须两片都在才算这一档可用，否则切档会在引擎侧报缺片。
            extra = spec.get("build_extra", {}).get(build, ())
            if not all(x.lower() in files for x in extra):
                continue
            # 半成品保护：下载中间态（hf 的 .incomplete、aria2 预分配的 0 字节占位）不能算 ready，
            # 用「两片合计 ≥ 该档标称体积 90%」做便宜的体积闸门，50GB 级包不做哈希。
            want_gib = float(spec["build_gib"].get(build) or 0)
            if want_gib:
                total = hit.stat().st_size + sum(files[x.lower()].stat().st_size for x in extra)
                if total < want_gib * 0.9 * (1024 ** 3):
                    continue
            found[build] = hit
        for name, fname in spec["sidecars"].items():
            rel = fname.replace("\\", "/")
            if "/" in rel:
                sub, leaf = rel.split("/", 1)
                sidecars[name] = (folder / sub / leaf).is_file()
            else:
                sidecars[name] = rel.lower() in files

    ready_build = None
    if spec["default"] in found:
        ready_build = spec["default"]
    elif found:
        ready_build = sorted(found, key=lambda b: spec["build_gib"].get(b, 999))[0]

    model_file = found.get(ready_build) if ready_build else None
    missing = [n for n, ok in sidecars.items() if not ok]
    item = {
        "label": spec["label"],
        "desc": f"{spec['title']} · {ready_build or '未下载权重'} · {spec['engine']} · {spec['port']}",
        "hint": spec["hint"],
        "ready": model_file is not None,
        "build": ready_build,
        "model_dir": str(folder) if folder.is_dir() else None,
        "model_file": str(model_file) if model_file else None,
        "size_gb": spec["build_gib"].get(ready_build) if ready_build else None,
        "available_builds": sorted(found.keys()),
        "sidecars": sidecars,
        "missing_sidecars": missing,
        "expected_files": ([spec["build_files"][spec["default"]]]
                           + list(spec.get("build_extra", {}).get(spec["default"], ()))
                           + list(spec["sidecars"].values())),
    }
    _SHAPE_TIER_CACHE[key] = {"at": now, "item": item}
    return item


def ninfer_model():
    """NInfer 2.0 档位：引擎/产物/档位参数全部问 NInferManager，不在管理器里重写一份。

    NInferManager.preview_profile() 给的是「现在点下去会发生什么」：
      loadable=False  → 引擎缺失或产物是 v2 容器（2.0 只认 v3），reason 直接给人看；
      live=True       → 引擎已经在跑了，port 是真在听的那个（引擎自选，不是静态表）。
    """
    sm = _import_strata_manager()
    NM = sm.NInferManager
    prof = NM.preview_profile()
    model = prof.get("model") or ""
    port = int(prof.get("port") or 0)
    live = bool(prof.get("live")) and port > 0
    loadable = bool(prof.get("loadable"))
    size_gb = None
    try:
        p = prof.get("model_path")
        if p and os.path.isfile(p):
            size_gb = round(os.path.getsize(p) / (1024 ** 3), 2)
    except Exception:
        pass
    if live:
        desc = f"运行中 @{port} · {prof.get('profile') or '2.x'}"
    elif loadable:
        desc = f"{prof.get('profile') or '2.x'} · 产物 {model}"
    else:
        desc = f"NInfer 2.0 · 不可用：{prof.get('reason') or '未知原因'}"
    argv = list(prof.get("argv") or [])
    return {
        "label": NINFER_LABEL, "desc": desc,
        "hint": ("引擎 {0} · 族 {1} · 容器 v{2} · 端口由引擎自选\n{3}".format(
            prof.get("engine_version") or "?", prof.get("family") or "?",
            prof.get("artifact_version"), " ".join(argv))),
        "ready": bool(live or loadable),
        "model_dir": "ninfer", "model_file": model, "size_gb": size_gb,
        "profile": prof.get("profile"), "port": port, "live": live,
        "loadable": loadable, "reason": prof.get("reason"),
        "engine_version": prof.get("engine_version"),
        "artifact_version": prof.get("artifact_version"),
        "family": prof.get("family"), "argv": argv,
    }


def seppia_model():
    """Seppia 档位：exe / GGUF 主分片 / 草稿模型 / 端口全部问 SeppiaManager。

    ready=False 时 reason 直接给人看（缺引擎 / 缺主分片）；live=True 说明 8094 已经在听。
    参数表只在插件侧维护一份，管理器不复制。
    """
    sm = _import_strata_manager()
    prof = sm.SeppiaManager.profile()
    ready = bool(prof.get("ready"))
    live = bool(prof.get("live"))
    if live:
        desc = f"运行中 @{SEPPIA_PORT} · {prof.get('quant') or 'GGUF'}"
    elif ready:
        desc = (f"{prof.get('quant') or 'GGUF'} · {prof.get('size_gb') or '?'} GB · "
                f"kv={prof.get('kv')} · drafter={prof.get('drafter')}"
                + (" · vision" if prof.get("vision") else " · text only"))
    else:
        desc = f"Seppia · 不可用：{prof.get('reason') or '未知原因'}"
    argv = list(prof.get("argv") or [])
    return {
        "label": "🐚 Seppia · Qwen4-35B-A3B",
        "desc": desc,
        "hint": ("引擎 {0} · 端口 {1}（工作台 {2}）· 上下文 {3} · KV {4} · 视觉 {5}\n{6}".format(
            prof.get("engine_version") or "?", SEPPIA_PORT, SEPPIA_UI_PORT,
            prof.get("ctx"), prof.get("kv"), prof.get("vision_mode") or "off",
            " ".join(argv))),
        "ready": ready, "live": live, "images": bool(prof.get("vision")),
        "model_dir": prof.get("model_dir"), "model_file": prof.get("model_file"),
        "size_gb": prof.get("size_gb"), "quant": prof.get("quant"),
        "drafter": prof.get("drafter"), "engine_version": prof.get("engine_version"),
        "port": SEPPIA_PORT, "ui_port": SEPPIA_UI_PORT,
        "reason": prof.get("reason"), "argv": argv,
    }


def all_models():
    """MODELS + 动态发现的 DeepSeek 变体，结构保持一致，前端直接渲染。"""
    models = {k: dict(v) for k, v in MODELS.items()}
    try:
        variants = deepseek_variants()
    except Exception as e:
        print(f"[BSAI Manager] DeepSeek 变体扫描失败, 退回固定档: {e}")
        variants = []
    for v in variants:
        entry = {"json": v["json"], "desc": v["display"], "label": v["display"],
                 "hint": v.get("hint"), "ready": v["ready"], "deepseek_label": v["label"],
                 "model_dir": v["dir"], "size_gb": v["size_gb"], "pack": v["pack"]}
        if v["key"] == "deepseek":
            base = models.get("deepseek") or {"json": v["json"], "desc": v["display"]}
            base.update(entry)
            models["deepseek"] = base
        else:
            models[v["key"]] = entry

    # Glimmer 家族两档（标准 / NSFW 最开放版）：权重目录各自独立扫描，
    # 扫到主 GGUF 才 ready，附件侧车单独上报。引擎与端口是同一套（8089 互斥复用）。
    for gkey in GLIMMER_VARIANTS:
        try:
            g = glimmer_model(gkey)
            models[gkey].update({
                "label": g["label"], "desc": g["desc"], "hint": g["hint"],
                "ready": g["ready"], "model_dir": g["model_dir"],
                "size_gb": g["size_gb"], "model_file": g["model_file"],
                "build": g["build"], "has_mmproj": g["has_mmproj"],
                "has_dflash": g["has_dflash"], "available_builds": g["available_builds"],
                "nsfw": g["nsfw"],
            })
        except Exception as e:
            print(f"[BSAI Manager] Glimmer[{gkey}] 权重扫描失败, 退回固定档: {e}")

    # Hy4.1-Flash / NemoChonk：同一套形状档扫描，权重目录各自独立。
    for key in SHAPE_TIERS:
        try:
            t = shape_tier_model(key)
            models[key].update({
                "label": t["label"], "desc": t["desc"], "hint": t["hint"],
                "ready": t["ready"], "model_dir": t["model_dir"],
                "model_file": t["model_file"], "size_gb": t["size_gb"],
                "build": t["build"], "available_builds": t["available_builds"],
                "sidecars": t["sidecars"], "missing_sidecars": t["missing_sidecars"],
                "expected_files": t["expected_files"],
            })
        except Exception as e:
            print(f"[BSAI Manager] {key} 权重扫描失败, 退回固定档: {e}")

    # NInfer 2.0：引擎/产物/端口都由 NInferManager 现算。这一档探测失败（缺引擎、
    # 产物不可读）也不能把整个档位列表带崩——宁可显示「不可用 + 原因」。
    try:
        models["ninfer"].update(ninfer_model())
    except Exception as e:
        print(f"[BSAI Manager] NInfer 档位扫描失败, 退回固定档: {e}")
        models["ninfer"].update({"label": NINFER_LABEL, "ready": False,
                                 "reason": f"{type(e).__name__}: {e}"})

    # Seppia：C++/CUDA 单二进制直读 Qwen4 GGUF。同理，探测失败只降级这一档。
    try:
        models["seppia"].update(seppia_model())
    except Exception as e:
        print(f"[BSAI Manager] Seppia 档位扫描失败, 退回固定档: {e}")
        models["seppia"].update({"label": "🐚 Seppia · Qwen4-35B-A3B", "ready": False,
                                 "reason": f"{type(e).__name__}: {e}"})
    return models


def _resolve_model_name(model):
    """前端可能传 deepseek:1214-IST-DAS-2.00bpw / 大小写变体，统一归一化到注册键。"""
    if not isinstance(model, str) or not model:
        return model
    live = all_models()
    if model in live:
        return model
    norm = {k.replace(" ", "").lower(): k for k in live}
    key = model.replace(" ", "").lower()
    # 同一颗引擎的两个 Glimmer 档：允许前端/节点用 glimmer:nsfw / glimmer_nsfw 这类写法。
    alias = {"glimmer:nsfw": "glimmer-nsfw", "glimmer_nsfw": "glimmer-nsfw",
             "glimmernsfw": "glimmer-nsfw", "nsfw": "glimmer-nsfw",
             # Seppia 的几种写法：sfumato（引擎仓库名）/ seppia:qwen4 / seppia_gguf
             "sfumato": "seppia", "sfumato-ai": "seppia", "seppia:qwen4": "seppia",
             "seppia_gguf": "seppia", "seppiagguf": "seppia"}
    return norm.get(key, alias.get(key, model))


def _find_venv_python():
    """找到 Strata 自带 venv 的 python.exe (venv 里已预装 numpy/pyyaml 等 setup.py 依赖)。"""
    venv_py = INSTALL_DIR / ".venv" / "Scripts" / "python.exe"
    if venv_py.is_file():
        return str(venv_py)
    return sys.executable  # fallback


def _ensure_setup_json(model_name, json_file, role="main"):
    """若 strata-*.json 缺失, 自动调 setup.py 生成。成功返回 True, 失败抛异常。"""
    if json_file.exists():
        return True

    venv_py = _find_venv_python()
    # glimmer 等新家族的安装器只在 control bundle 里；源码态 INSTALL_DIR 下的旧
    # setup.py 不认识这些家族，会报 `--family: invalid choice`。新档位走对应角色
    # 的 bundle setup.py；老档位（deepseek / 主档）维持源码 setup.py 不变。
    if model_name in GLIMMER_VARIANTS:
        control_dir = _control_dir_for(role)
        setup_py = control_dir / "setup.py"
        if not setup_py.exists():
            setup_py = INSTALL_DIR / "setup.py"
    else:
        setup_py = INSTALL_DIR / "setup.py"
    if not setup_py.exists():
        raise FileNotFoundError(
            f"Config file not found: {json_file}\n"
            f"setup.py also missing at {setup_py} — cannot auto-generate.")

    models_base = _find_models_base()
    log_path = INSTALL_DIR / f"setup-autogen-{model_name}.log"

    if model_name in GLIMMER_VARIANTS:
        gv = GLIMMER_VARIANTS[model_name]
        entry = all_models().get(model_name) or {}
        target = entry.get("build") or gv["default_build"]
        gguf_dir = str(models_base / "LLM" / gv["model_dir"])
        flags = [
            "--family", GLIMMER_FAMILY,
            "--model", target,
            "--gguf-dir", gguf_dir,
            "--models-dir", str(models_base),
            "--port", str(GLIMMER_PORT),
            "--no-browser",
            "--no-start", "--yes",
        ]
        use_bootstrap = True
        print(f"[BSAI Manager] json 缺失, 自动调 setup.py 生成 Glimmer 配置 "
              f"(档={model_name}, build={target}) ...")
    elif model_name.startswith("deepseek"):
        # 多变体：优先用注册表里这个变体自己的目标 label，再退回自动探测
        entry = all_models().get(model_name) or {}
        target = entry.get("deepseek_label") or _detect_deepseek_target()
        if not target:
            raise FileNotFoundError(
                f"Config file not found: {json_file}\n"
                f"且在 {models_base / 'LLM' / 'DeepSeek'} 下未探测到任何 DeepSeek GGUF 分片, "
                f"setup.py 无法自动生成。请先下载模型。")
        gguf_dir = str(models_base / "LLM" / "DeepSeek")
        flags = [
            "--family", "deepseek41",
            "--model", target,
            "--gguf-dir", gguf_dir,
            "--port", str(DEEPSEEK_PORT),
            "--no-browser",
            "--no-start", "--yes",
        ]
        use_bootstrap = False
        print(f"[BSAI Manager] json 缺失, 自动调 setup.py 生成 DeepSeek 配置 (target={target}) ...")
    else:
        # 普通 Strata 模型: Q2_0 / IQ2_XS / IQ3_XXS / IQ3_S
        gguf_dir = str(models_base / "LLM" / "Qwen3.8-Flash-Next")
        flags = [
            "--yes", "--no-start",
            "--model", model_name,
            "--gguf-dir", gguf_dir,
            "--models-dir", str(models_base),
        ]
        use_bootstrap = False
        print(f"[BSAI Manager] json 缺失, 自动调 setup.py 生成 Strata 配置 (model={model_name}) ...")

    if use_bootstrap:
        # 这台内嵌 Python 是隔离 ._pth 布局：脚本目录与 PYTHONPATH 都不进 sys.path，
        # 而 bundle setup.py 又不像源码那样自插 ROOT，import strata_control 会直接
        # 失败。用 runpy 引导先把 bundle ROOT 塞进 sys.path，再执行 setup.py。
        _root = str(setup_py.parent)
        _sp = str(setup_py)
        bootstrap = (
            "import sys,runpy; "
            f"sys.path.insert(0, r'{_root}'); "
            f"sys.argv=[r'{_sp}']+sys.argv[1:]; "
            f"runpy.run_path(r'{_sp}', run_name='__main__')"
        )
        # 注意: -c 之后的第一项就是 sys.argv[1]，bootstrap 自己会补回脚本路径；
        # 这里若再传一次 _sp，setup.py 的 argparse 会把插件目录当成多余位置参数报
        # "unrecognized arguments: ...\setup.py"。
        cmd = [venv_py, "-c", bootstrap] + flags
    else:
        cmd = [venv_py, str(setup_py)] + flags

    print(f"[BSAI Manager] setup.py: {' '.join(cmd)}")
    # bundle setup.py 的 home() 默认取其自身目录；CONTROL 模式下才认 STRATA_INSTALL_DIR，
    # 让生成的 strata-*.json 与 tokenizer 目录落到管理器 INSTALL_DIR，而不是 bundle 内。
    # STRATA_COMPONENTS_DIR 指到 BSAI 自带 engines 根，安装器才能找到已下载的
    # strata-glimmer 形状引擎，而不是去 feed 重新拉取。
    env = os.environ.copy()
    env["STRATA_INSTALL_DIR"] = str(INSTALL_DIR)
    _eng = _engines_dir()
    if _eng is not None:
        env.setdefault("STRATA_COMPONENTS_DIR", str(_eng))
    if use_bootstrap:
        env["STRATA_CONTROL_INSTALL"] = "1"
    with open(str(log_path), "a", encoding="utf-8", errors="replace") as lf:
        lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} autogen model={model_name} ---\n")
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(INSTALL_DIR), env=env,
                stdout=lf, stderr=subprocess.STDOUT,
            )
            proc.wait(timeout=300)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"setup.py 超时 (300s), 日志: {log_path}")

    if rc != 0:
        try:
            tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]
        except Exception:
            tail = []
        raise RuntimeError(
            f"setup.py 失败 (rc={rc}), 无法生成 {json_file.name}\n"
            f"{'--- 日志末尾 ---'}\n" + "\n".join(tail))

    if not json_file.exists():
        raise FileNotFoundError(
            f"setup.py 跑完了但 {json_file} 仍未出现! 请查看 {log_path}")

    print(f"[BSAI Manager] setup.py 成功, 已生成 {json_file.name}")
    return True


def _via_models_base(val):
    """把指向「另一块盘的 models 真实路径」换成 models 根下的等效路径。

    本机 models/LLM 常是指到 G:/D: 的目录联接，引擎报回的 tokenizer / pack 路径是真实盘，
    与 C 盘的 INSTALL_DIR 跨盘没法相对化；按 ".../models/<tail>" 的尾部在 models 根下重定位
    后就能转成相对路径（junction 两边是同一份文件）。
    """
    s = str(val).replace("\\", "/")
    i = s.lower().find("/models/")
    if i < 0:
        return None
    try:
        cand = _find_models_base() / s[i + len("/models/"):].replace("/", os.sep)
    except Exception:
        return None
    return cand if cand.exists() else None


def _relative(val, want_dir=False):
    """绝对路径 → 相对 INSTALL_DIR 的正斜杠路径（跨盘/不可达时原样保留）。

    已经是相对路径的一律不动：相对路径本身就跟着整包走，不需要重算。
    """
    if not val or not isinstance(val, str) or val.startswith("component:"):
        return val, False
    if not os.path.isabs(val):
        return val, False
    p = Path(val)
    ok = p.is_dir() if want_dir else p.is_file()
    cand = _via_models_base(val)               # 跨盘的 models 真实路径 → junction 等效路径
    if cand is not None:
        p, ok = cand, True
    elif not ok:
        return val, False                      # 本机不存在：留给后续报错点名，别转成假相对
    try:
        rel = os.path.relpath(str(p), str(INSTALL_DIR))
    except ValueError:                         # 跨盘符没法相对化（如 UNC / 另一块盘）
        return val, False
    if os.path.isabs(rel):
        return val, False
    rel = rel.replace(os.sep, "/")
    return rel, (rel != val)


# Hy4 / NemoChonk 的 run config：缺失时同样走 control bundle setup.py 生成。
# 家族名 / 模型名 / 权重目录 / 端口全部取 SHAPE_TIERS，不在两处各写一份口径。
def _ensure_shape_tier_json(key, spec, json_file):
    if json_file.exists():
        return True
    control_dir = _control_dir_for("main")
    setup_py = control_dir / "setup.py"
    if not setup_py.exists():
        setup_py = INSTALL_DIR / "setup.py"
    if not setup_py.exists():
        raise FileNotFoundError(
            f"Config file not found: {json_file}\n"
            f"setup.py also missing at {setup_py} — cannot auto-generate.")
    venv_py = _find_venv_python()
    models_base = _find_models_base()
    entry = all_models().get(key) or {}
    target = entry.get("build") or spec["default"]
    flags = [
        "--family", spec["family"],
        "--model", target,
        "--gguf-dir", str(models_base / "LLM" / spec["dir"]),
        "--models-dir", str(models_base),
        "--port", str(spec["port"]),
        "--no-browser", "--no-start", "--yes",
    ]
    root, sp = str(setup_py.parent), str(setup_py)
    bootstrap = (
        "import sys,runpy; "
        f"sys.path.insert(0, r'{root}'); "
        f"sys.argv=[r'{sp}']+sys.argv[1:]; "
        f"runpy.run_path(r'{sp}', run_name='__main__')"
    )
    # 同上: -c 后不再补 sp，否则 argparse 会收到多余位置参数。
    cmd = [venv_py, "-c", bootstrap] + flags
    log_path = INSTALL_DIR / f"setup-autogen-{key}.log"
    env = os.environ.copy()
    env["STRATA_INSTALL_DIR"] = str(INSTALL_DIR)
    env["STRATA_CONTROL_INSTALL"] = "1"
    _eng = _engines_dir()
    if _eng is not None:
        env.setdefault("STRATA_COMPONENTS_DIR", str(_eng))
    print(f"[BSAI Manager] json 缺失, 自动调 setup.py 生成 {spec['title']} 配置 (build={target}) ...")
    with open(str(log_path), "a", encoding="utf-8", errors="replace") as lf:
        lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} autogen model={key} build={target} ---\n")
        try:
            proc = subprocess.Popen(cmd, cwd=str(INSTALL_DIR), env=env,
                                    stdout=lf, stderr=subprocess.STDOUT)
            # Hy4 的 AngelSlim GGUF 首次要跑 iq_pack.py 读 60GB+ 建 pack，NemoChonk 要校验 50GB 包，
            # 300s 只够 glimmer/main 这类轻档：按 spec 给足超时，超时也要把子进程收掉，别留孤儿 setup。
            timeout_s = int(spec.get("setup_timeout") or 300)
            proc.wait(timeout=timeout_s)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            raise RuntimeError(f"setup.py 超时 ({timeout_s}s), 日志: {log_path}")
    if rc != 0:
        try:
            tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]
        except Exception:
            tail = []
        raise RuntimeError(
            f"setup.py 失败 (rc={rc}), 无法生成 {json_file.name}\n"
            f"{'--- 日志末尾 ---'}\n" + "\n".join(tail))
    if not json_file.exists():
        raise FileNotFoundError(
            f"setup.py 跑完了但 {json_file} 仍未出现! 请查看 {log_path}")
    print(f"[BSAI Manager] setup.py 成功, 已生成 {json_file.name}")
    return True


# Hy4 / NemoChonk run-config 自愈：换机 / 整包拷贝后把旧机绝对路径按本机权重目录重接。
# 与 Glimmer 那份同口径（只在真改了时落盘，留 .bak_before_shape_heal），但侧车参数名
# 不同：hy4 用 --engram / --vision-shard，NemoChonk 用 --mtp / --vision。
# hy4 的路径参数是 --native（shard1 主 GGUF）/ --pack / --vision-shard / --draft-model，
# nemochonk 走 --mtp / --vision；表格里一并列出，没出现的 flag 自然不匹配、不动。
_SHAPE_PATH_FLAGS = ("--model", "--native", "--pack", "--draft", "--draft-model",
                     "--mtp", "--mmproj", "--vision", "--vision-shard", "--engram",
                     "--tokenizer")
# 这些 flag 的值是目录（pack 根 / tokenizer 目录），相对化时按目录判存在。
_SHAPE_DIR_FLAGS = ("--pack", "--tokenizer")

# --- strata-hy4（GGUF 档）参数口径纠正 -------------------------------------------------
# setup.py 在 control 0.1.96 里按上游 0.1.96 的算路写成 `--expert-vram <GiB>` 与
# `--draft dfly2.1`，但 feed 里投递的 hy4 引擎目前只有 0.1.95，两边对不上；实测三处都会把
# 引擎直接顶掉（日志在 Strata\strata-hy4-flash-*.log）：
#   --expert-vram 5.77/10/12/16 → INFO expert_slots=0 → invalid hy4-flash CPU expert configuration
#   --draft dfly2.1             → "--draft dfly2.1: only dfly is supported"（引擎 exit 2）
#   CPU_WORKERS=0（auto）        → 本机 24 核算出 24，引擎上限在 16（16 挂 / 15 过）
# 引擎自己的说法是「omit --expert-host/EXPERT_HOST_GIB，用 --resident-experts 做 GPU/RAM 放置，
# 或者不给就全量宿主预载」，所以这里只删不加：让引擎按实际显存自己算 slots（24GB 卡算得 3173）。
# 换到认 --expert-vram 的新引擎后，这三条一并去掉即可。
HY4_ENGINE_MAX_CPU_WORKERS = 15
HY4_ENGINE_DROP_FLAGS = ("--expert-vram", "--expert-host")
HY4_ENGINE_ARG_RENAMES = {"dfly2.1": "dfly"}


def _hy4_engine_pin_args(cfg):
    """把 hy4 run-config 纠成 0.1.95 引擎真正接受的参数；返回改动说明（空=无需改）。

    只动 args / args_written / auto_args 里的 `--expert-vram|--expert-host`（连值删掉）、
    `dfly2.1 → dfly`，以及 env 里的 CPU_WORKERS（钳到物理核数与引擎上限的较小值）。
    路径、显存/上下文、其余 50 多项 env 一律不碰，相对路径保持不变。
    """
    changed: list = []

    def _fix(args):
        args = [str(a) for a in (args or [])]
        out: list = []
        i = 0
        while i < len(args):
            a = args[i]
            if a in HY4_ENGINE_DROP_FLAGS:
                if i + 1 < len(args) and not str(args[i + 1]).startswith("-"):
                    changed.append(f"删除 {a} {args[i + 1]}（0.1.95 引擎会因此 expert_slots=0）")
                    i += 2
                else:
                    changed.append(f"删除 {a}（0.1.95 引擎不认识）")
                    i += 1
                continue
            renamed = HY4_ENGINE_ARG_RENAMES.get(a)
            if renamed is not None:
                changed.append(f"{a} → {renamed}（0.1.95 引擎只认 {renamed}）")
                out.append(renamed)
            else:
                out.append(a)
            i += 1
        return out

    for key in ("args", "args_written", "auto_args"):
        if isinstance(cfg.get(key), list):
            cfg[key] = _fix(cfg[key])

    env = cfg.get("env")
    if isinstance(env, dict):
        cores = os.cpu_count() or 8
        want = str(max(1, min(int(cores), HY4_ENGINE_MAX_CPU_WORKERS)))
        have = str(env.get("STRATA_HY4_FLASH_CPU_WORKERS", ""))
        if have != want:
            env["STRATA_HY4_FLASH_CPU_WORKERS"] = want
            changed.append(f"STRATA_HY4_FLASH_CPU_WORKERS {have or '未设'} → {want}"
                           f"（引擎上限 <16，auto 在本机算出 {cores}）")
        # IQ2_CH 的 17839 个专家要 pin 37.8 GB 宿主内存；64GB 机器上 pin 完系统只剩 0.2 GiB，
        # 加载会掉进页文件抖动（实测 5~6 分钟才 ready）。置 0 改成按需 mmap，让页缓存可回收。
        if str(env.get("STRATA_HY4_FLASH_PIN_EXPERT_MMAP", "")) != "0":
            changed.append("STRATA_HY4_FLASH_PIN_EXPERT_MMAP → 0（不 pin 37.8GB 专家）")
            env["STRATA_HY4_FLASH_PIN_EXPERT_MMAP"] = "0"
    return changed


def _heal_shape_tier_json(json_file, spec):
    if not json_file.is_file():
        return []
    try:
        cfg = json.loads(json_file.read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    folder = _shape_tier_dir(spec)
    local: dict = {}
    if folder.is_dir():
        for f in folder.iterdir():
            if f.is_file():
                local[f.name.lower()] = f
        tok = folder / "tokenizer"
        if tok.is_dir():
            for f in tok.iterdir():
                if f.is_file():
                    local[f.name.lower()] = f

    def _remap(val):
        if not val or not isinstance(val, str) or val.startswith("component:"):
            return val, False
        if not os.path.isabs(val):
            # 相对路径：落在本档目录就原样保留（否则每次自愈都相对↔绝对来回改写、
            # 每次都写盘），只把指到别档同名文件的接回本档。
            p = Path(INSTALL_DIR) / val.replace("/", os.sep)
            if p.exists():
                pdir = os.path.normcase(os.path.normpath(str(p.parent)))
                if pdir != os.path.normcase(os.path.normpath(str(folder))):
                    cand = local.get(p.name.lower())
                    if cand is not None:
                        return str(cand), True
                return val, False
        if os.path.isabs(val) and Path(val).exists():
            return val, False
        cand = local.get(os.path.basename(val.replace("/", os.sep)).lower())
        if cand is not None:
            return str(cand), True
        return val, False

    changed: list = []

    def _rewrite(args):
        args = [str(a) for a in (args or [])]
        for i, a in enumerate(args):
            if i and args[i - 1] in _SHAPE_PATH_FLAGS:
                nv, ok = _remap(a)
                if ok:
                    args[i] = nv
                    changed.append(f"{args[i-1]} → 本机 {os.path.basename(nv)}")
                rv, rok = _relative(args[i], want_dir=(args[i - 1] in _SHAPE_DIR_FLAGS))
                if rok:
                    args[i] = rv
                    changed.append(f"{args[i-1]} → 相对 {rv}")
        return args

    cfg["args"] = _rewrite(cfg.get("args"))
    cfg["args_written"] = _rewrite(cfg.get("args_written"))
    # auto_args 是 setup.py 记下的"建议参数"，引擎不读，但它也存着上一台机的绝对路径；
    # 一并相对化，免得整份配置里残留盘符让人以为还能换不了机。
    if "auto_args" in cfg:
        cfg["auto_args"] = _rewrite(cfg.get("auto_args"))

    # hy4 的 GGUF 档还要纠参数口径（--expert-vram / dfly2.1 / CPU_WORKERS），
    # 否则 0.1.95 引擎必然起不来——与路径无关，换机同样要纠。
    if spec.get("tag") == HY4_TAG:
        _native = ""
        _a = cfg.get("args") or []
        if "--native" in _a:
            try:
                _native = str(_a[_a.index("--native") + 1]).lower()
            except IndexError:
                _native = ""
        if _native.endswith(".gguf"):
            changed.extend(_hy4_engine_pin_args(cfg))

    # tokenizer 是顶层字段（不在 args 里）：本机存在的绝对路径转相对，失效的绝对路径清空。
    tok = cfg.get("tokenizer")
    if tok and isinstance(tok, str):
        if os.path.isabs(tok) and not Path(tok).is_dir():
            cfg["tokenizer"] = ""
            changed.append("tokenizer 失效绝对路径已清除")
        else:
            rv, rok = _relative(tok, want_dir=True)
            if rok:
                cfg["tokenizer"] = rv
                changed.append(f"tokenizer → 相对 {rv}")

    if str(cfg.get("cwd") or ".") != ".":
        cfg["cwd"] = "."
        changed.append('cwd = "."')
    want_log = str(INSTALL_DIR / (json_file.stem + ".log"))
    if str(cfg.get("log") or "") != want_log:
        cfg["log"] = want_log
        changed.append("log 改回插件根")
    env_gpu = os.environ.get(f"BSAI_{spec['family'].split('-')[0].upper()}_GPU", "").strip()
    if env_gpu and str(cfg.get("gpu") or "0") != env_gpu:
        cfg["gpu"] = int(env_gpu) if env_gpu.isdigit() else env_gpu
        changed.append(f"gpu = {cfg['gpu']}（环境变量）")
    if not changed:
        return changed
    try:
        bak = json_file.with_suffix(json_file.suffix + ".bak_before_shape_heal")
        if not bak.exists():
            shutil.copy2(json_file, bak)
        json_file.write_text(json.dumps(cfg, ensure_ascii=False, indent=4), encoding="utf-8")
    except OSError as e:
        print(f"[BSAI Manager] {spec['title']} 配置写盘失败（本次按内存里改好的用）: {e}")
    return changed


# Glimmer run-config 自愈：换机 / 整包拷贝后，旧 json 里写死的上一台机绝对路径
# （v44 目录、G 盘 pack、旧 bundle cwd）在这里按本机 models 目录与插件根重接。
# 与主档 repair_engine_bind 同口径：只在文件真的改了时落盘，并留 .bak_before_glimmer_heal。
_GLIMMER_PATH_FLAGS = ("--model", "--draft", "--mmproj")


def _heal_glimmer_json(json_file, control_dir=None, model_key="glimmer"):
    """把 Glimmer run config 重接到本机并全部改成相对路径；返回改动说明列表（空=无需改）。

    两步：① 失效的绝对路径按同名文件重映射到本档权重目录（换机/整包拷贝后）；
    ② 所有承载路径的字段统一转成「相对 INSTALL_DIR 的正斜杠路径」——插件根跟着整包走，
    换盘符、换电脑、换版本目录都不用改配置（与「插件内禁止写死盘符」同一口径）。
    """
    if not json_file.is_file():
        return []
    try:
        cfg = json.loads(json_file.read_text(encoding="utf-8-sig"))
    except Exception:
        return []

    glim_dir = _glimmer_dir(model_key)
    local: dict[str, Path] = {}
    if glim_dir.is_dir():
        for f in glim_dir.iterdir():
            if f.is_file():
                local[f.name.lower()] = f

    def _remap(val):
        """返回 (本机可用路径, 是否需要改)；找不到本地同名文件时保留原值并标记缺失。"""
        if not val or not isinstance(val, str) or val.startswith("component:"):
            return val, False
        if not os.path.isabs(val):
            # 相对路径按引擎 cwd（INSTALL_DIR）解析：落在本档目录就原样保留——否则
            # 每次自愈都会「相对→绝对→相对」来回改写，报告永远非空、启动就写盘。
            # 只有指向别档/别目录的同名文件时才重接到本档。
            p = Path(INSTALL_DIR) / val.replace("/", os.sep)
            if p.is_file():
                # parent 里还留着 ..，必须 normpath 后才能和本档目录比较
                pdir = os.path.normcase(os.path.normpath(str(p.parent)))
                if pdir != os.path.normcase(os.path.normpath(str(glim_dir))):
                    cand = local.get(p.name.lower())
                    if cand is not None:
                        return str(cand), True
                return val, False
        if os.path.isabs(val) and Path(val).is_file():
            return val, False                      # 本机仍指得到，不动
        base = os.path.basename(val.replace("/", os.sep)).lower()
        cand = local.get(base)
        if cand is not None:
            return str(cand), True
        return val, False                          # 本地缺权重：原值留给后续报错点名

    # _via_models_base / _relative 已提到模块级（Hy4/NemoChonk 共用同一份口径）
    changed: list[str] = []

    def _rewrite_args(args):
        args = [str(a) for a in (args or [])]
        for i, a in enumerate(args):
            if i and args[i - 1] in _GLIMMER_PATH_FLAGS:
                nv, ok = _remap(a)
                if ok:
                    args[i] = nv
                    changed.append(f"{args[i-1]} → 本机 {os.path.basename(nv)}")
                rv, rok = _relative(args[i])
                if rok:
                    args[i] = rv
                    changed.append(f"{args[i-1]} → 相对 {rv}")
        return args

    cfg["args"] = _rewrite_args(cfg.get("args"))
    cfg["args_written"] = _rewrite_args(cfg.get("args_written"))

    for key in ("glimmer_mmproj", "glimmer_draft"):
        v = cfg.get(key)
        nv, ok = _remap(v)
        if ok:
            cfg[key] = nv
            changed.append(f"{key} → 本机 {os.path.basename(nv)}")
        rv, rok = _relative(cfg.get(key))
        if rok:
            cfg[key] = rv
            changed.append(f"{key} → 相对 {rv}")

    # cwd 固定回 "."：旧配置可能指到别的版本 bundle 目录，server 进程的 cwd 由 Popen 给定。
    if str(cfg.get("cwd") or ".") != ".":
        cfg["cwd"] = "."
        changed.append('cwd = "."')

    # 日志固定落在插件根，跟着包走，不写死上一台机的 Strata 目录。
    # （路径由本机 INSTALL_DIR 现算，属于「运行时解析」而非写死盘符；serve 端要按
    #  dirname 建目录，给相对名反而会被解析到引擎 cwd，所以这里保持绝对路径。）
    want_log = str(INSTALL_DIR / json_file.name.replace(".json", ".log"))
    if str(cfg.get("log") or "") != want_log:
        cfg["log"] = want_log
        changed.append("log 改回插件根")

    # tokenizer：本机存在的绝对路径转成相对路径（跟着整包走）；指向旧盘/旧目录的失效
    # 绝对路径清掉，交给服务端默认。
    tok = cfg.get("tokenizer")
    if tok and isinstance(tok, str):
        if os.path.isabs(tok) and not Path(tok).is_dir():
            cfg["tokenizer"] = ""
            changed.append("tokenizer 失效绝对路径已清除")
        else:
            rv, rok = _relative(tok, want_dir=True)
            if rok:
                cfg["tokenizer"] = rv
                changed.append(f"tokenizer → 相对 {rv}")

    # GPU 编号 / 视觉设备允许环境变量覆盖，避免写死 gpu0 / gpu 视觉绑死特定机型。
    env_gpu = os.environ.get("BSAI_GLIMMER_GPU", "").strip()
    if env_gpu and str(cfg.get("gpu") or "0") != env_gpu:
        cfg["gpu"] = int(env_gpu) if env_gpu.isdigit() else env_gpu
        changed.append(f"gpu = {cfg['gpu']}（环境变量）")
    env_vis = os.environ.get("BSAI_GLIMMER_VISION", "").strip().lower()
    if env_vis in ("gpu", "cpu"):
        if str(cfg.get("glimmer_vision_device") or "") != env_vis:
            cfg["glimmer_vision_device"] = env_vis
            changed.append(f"vision-device = {env_vis}（环境变量）")
        for i, a in enumerate(cfg["args"]):
            if a == "--vision-mode" and i + 1 < len(cfg["args"]):
                if cfg["args"][i + 1] != env_vis:
                    cfg["args"][i + 1] = env_vis
                    changed.append("--vision-mode 跟随环境变量")

    if not changed:
        return changed
    try:
        bak = json_file.with_suffix(json_file.suffix + ".bak_before_glimmer_heal")
        if not bak.exists():
            shutil.copy2(json_file, bak)
        json_file.write_text(json.dumps(cfg, ensure_ascii=False, indent=4), encoding="utf-8")
    except OSError as e:
        print(f"[BSAI Manager] Glimmer 配置写盘失败（本次按内存里改好的用）: {e}")
    return changed


# ------------------------------------------------------------------ BSAI 联网搜索
# 网页里的 SEARCH: 流程调用 GET /api/websearch?q=...；后端抓 Bing（国内可达，
# DuckDuckGo/Google 直连会超时），只用标准库，8 秒超时，失败就返回空结果。
SEARCH_TIMEOUT = 8
SEARCH_HOSTS = ("cn.bing.com", "www.bing.com")
SEARCH_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


class _BingParser(HTMLParser):
    """从 Bing 结果页的 <li class="b_algo"> 里取 标题 / 链接 / 摘要。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results = []
        self._algo = False
        self._h2 = False
        self._cap = False
        self._href = None
        self._buf = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if tag == "li" and "b_algo" in cls:
            self._algo, self._href = True, None
        elif tag == "h2" and self._algo:
            self._h2 = True
        elif tag == "a" and self._h2:
            self._href, self._buf = a.get("href"), []
        elif tag == "div" and "b_caption" in cls and self._algo:
            self._cap = True
        elif tag in ("p", "div") and self._cap:
            self._buf.append(" ")

    def handle_endtag(self, tag):
        if tag == "a" and self._h2:
            title = " ".join("".join(self._buf).split())
            if title and self._href:
                self.results.append({"title": title, "url": self._href, "snippet": ""})
            self._h2, self._href = False, None
        elif tag == "h2":
            self._h2 = False
        elif tag == "div" and self._cap:
            snip = " ".join("".join(self._buf).split())
            if snip and self.results:
                self.results[-1]["snippet"] = (self.results[-1]["snippet"] + " " + snip).strip()[:600]
            self._cap, self._buf = False, []
        elif tag == "li" and self._algo:
            self._algo = self._cap = False
            self._buf = []

    def handle_data(self, data):
        if self._h2 or self._cap:
            self._buf.append(data)


def bing_search(query, count=6):
    """Bing 抓取，无 API Key；cn.bing.com 优先，失败再试 www.bing.com。"""
    import urllib.parse
    import urllib.request
    count = max(1, min(int(count or 6), 10))
    qs = urllib.parse.urlencode({"q": query, "setlang": "zh-CN", "count": str(count + 4)})
    last = None
    for host in SEARCH_HOSTS:
        try:
            req = urllib.request.Request("https://%s/search?%s" % (host, qs), headers={
                "User-Agent": SEARCH_UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            })
            with urllib.request.urlopen(req, timeout=SEARCH_TIMEOUT) as resp:
                html = resp.read().decode("utf-8", "replace")
        except Exception as e:
            last = e
            print(f"[BSAI Manager] websearch {host} 失败: {e}")
            continue
        p = _BingParser()
        try:
            p.feed(html)
        except Exception as e:
            last = e
        out = []
        for r in p.results:
            if not r["url"].startswith("http") or any(o["url"] == r["url"] for o in out):
                continue
            out.append(r)
            if len(out) >= count:
                break
        if out:
            return out
    raise RuntimeError("搜索失败: %s" % (last or "没有解析到结果"))


strata_process = None   # 跑在 8080 的 Strata 引擎
flint_process = None     # 跑在 8082 的 Flint llama.cpp 引擎（独立进程）
deepseek_process = None  # 跑在 8083 的 DeepSeek strata-dsv41 引擎（独立进程）
glimmer_process = None  # 跑在 8089 的 Muse-Glimmer strata-glimmer 引擎（独立进程）
hy4_process = None      # 跑在 8090 的腾讯 Hy4.1-Flash strata-hy4 引擎（独立进程）
nemochonk_process = None  # 跑在 8091 的 Mistral 5 Nano strata-nemochonk 引擎（独立进程）
current_model = None
lock = threading.Lock()

# 一次只允许一个切换在跑。2026-12-19 20:14 的孤儿引擎就是这么来的：DeepSeek 的切换还在
# wait_for_engine 那三五分钟里，Basalt 的切换已经先清理、再启动；DeepSeek 随后才把
# serve\server.py + strata-dsv41.exe 起出来，此时没人认它，白占 19 GB 内存，
# Basalt 一提问就撞 "RAM critical (242 MiB free < 1024 MiB hard floor); request stopped"。
# 锁是非阻塞的：第二次切换立刻回 busy，前端提示「另一次切换正在进行」，不再打架。
_SWITCH_LOCK = threading.Lock()
_SWITCH_TARGET = {"model": None}
_SWITCH_ERROR = {"model": None, "msg": None}   # 最近一次切换的失败原因（前端据此停止傻等）
#: /metrics 的上一帧（判断「刚产出 token」还是「在读 prompt」）与缓存下来的模型名。
#: 工作台每秒拉一次，模型名不必每秒去问引擎，60 s 刷一次就够。
_ENGINE_METRICS_LAST = {"pred": None, "at": 0.0, "model": "", "model_at": 0.0}


def _finish_switch(model_name, port):
    """引擎已就绪：登记当前档，再把别家残骸扫一遍。

    并发/管理器重启留下的孤儿往往是在「本档 wait_for_engine 期间」才冒出来的，
    切换开始时那次清理扫不到它，所以完成时还要补一刀。
    """
    global current_model
    keep = {
        "basalt": ("basalt.exe", "basalt-vision.exe"),
        "deepseek": ("strata-dsv41.exe",),
        "flint": ("llama-server.exe",),
        "qwen4": ("strata.exe", "strata-q4-lite.exe", "llama-server.exe"),
        "qwen4s": ("strata.exe", "strata-q4-lite.exe"),
        "glimmer": ("strata-glimmer.exe", "strata-glimmer"),
        "glimmer-nsfw": ("strata-glimmer.exe", "strata-glimmer"),
        "hy4": ("strata-hy4.exe", "strata-hy4"),
        "nemochonk": ("strata-nemochonk.exe", "strata-nemochonk"),
        "seppia": ("seppia.exe", "seppia"),
        "ninfer": ("ninfer-serve.exe",),
    }.get(str(model_name).split(":")[0], ())
    current_model = model_name
    try:
        _import_strata_manager().clear_orphan_engines(wait=False, exclude_names=keep)
    except Exception as e:
        print(f"[BSAI Manager] post-switch reap skipped: {e}")
    print(f"[BSAI Manager] Model {model_name} is now active on port {port}!")


def _current_engine_port():
    """当前档真正在听的端口。NInfer 是引擎自选端口（8081 被管理器占着），
    只能现问 NInferManager，不能查静态端口表——查表必然指到别人的端口上。"""
    tier = str(current_model or "").split(":")[0]
    if tier == "ninfer":
        try:
            return int(_import_strata_manager().NInferManager._active_port or 0)
        except Exception:
            return 0
    return {"flint": FLINT_PORT, "deepseek": DEEPSEEK_PORT, "qwen4": QWEN4_PORT,
            "qwen4s": QWEN4S_PORT, "basalt": BASALT_PORT,
            "glimmer": GLIMMER_PORT, "glimmer-nsfw": GLIMMER_PORT,
            "hy4": HY4_PORT, "nemochonk": NEMOCHONK_PORT,
            # Seppia：对外是 8093 的 BSAI 工作台（/v1 反代到 8094），与 Basalt 的 8087 同构
            "seppia": SEPPIA_UI_PORT}.get(tier, STRATA_PORT)


def _pids_listening_on(port):
    """返回正在 LISTEN 指定 TCP 端口的 PID 集合。"""
    pids = set()
    try:
        # 中文 Windows 的 netstat 以 GBK/OEM 输出；本机 PYTHONUTF8=1 时 text=True 会按 UTF-8
        # 解码而抛 UnicodeDecodeError（读取线程异常后 stdout 变成 None，进而 AttributeError）。
        # 这里显式给 encoding + errors="replace"：Windows 用 OEM 代码页，其余用 locale。
        enc = "oem" if os.name == "nt" else "utf-8"
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"],
                             capture_output=True, text=True,
                             encoding=enc, errors="replace").stdout
    except Exception:
        try:
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"],
                                 capture_output=True, text=True,
                                 errors="replace").stdout
        except Exception:
            return pids
    if not out:
        return pids
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING":
            if parts[1].rsplit(":", 1)[-1] == str(port):
                try:
                    pids.add(int(parts[4]))
                except ValueError:
                    pass
    return pids


def free_port(port, timeout=15):
    """杀掉占用指定端口的残留进程并等待端口释放。

    管理器重启后 deepseek_process/flint_process 等内存变量会丢失，无法据此杀旧实例；
    上一实例/孤儿进程仍占着固定端口时，server.py 会直接报
    "port already in use" 退出。启动前统一按端口清理可根治该报错。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        pids = _pids_listening_on(port)
        if not pids:
            return True
        for pid in pids:
            try:
                subprocess.run(["taskkill", "/f", "/t", "/pid", str(pid)], capture_output=True)
            except Exception:
                pass
        time.sleep(1)
    return not _pids_listening_on(port)


def _serving_model_ids(port, timeout=2.0):
    """端口上引擎 /v1/models 的 id 列表；没起/不健康返回 []。

    只做只读探测，用于「同一档已经在跑就别重起」的判定——不能只看端口有没有监听，
    因为 glimmer 标准档与 NSFW 档共用 8089，端口活着不代表端口上就是你想要的那一档。
    """
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=timeout) as r:
            if r.status != 200:
                return []
            data = json.loads(r.read().decode("utf-8", "replace") or "{}")
    except Exception:
        return []
    return [str(d.get("id") or "") for d in (data.get("data") or []) if d.get("id")]


def _glimmer_ids_match_tier(ids, model_key):
    """端口上的模型 id 是否就是该 Glimmer 档：CHiPS-Abliterated 两档靠 id 里的 chips 区分。"""
    if not ids:
        return False
    want_nsfw = bool(_glimmer_variant(model_key).get("nsfw"))
    return all(("chips" in i.lower()) == want_nsfw for i in ids)


def _free_ram_mib():
    """当前可用物理内存（MiB）；ctypes 读取，无 psutil 依赖。失败返回 -1。"""
    try:
        import ctypes

        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        ms = _MEMORYSTATUSEX()
        ms.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
        return int(ms.ullAvailPhys // (1024 * 1024))
    except Exception:
        return -1


def stop_idle_comfyui():
    """DeepSeek-1214 要独占 RAM 与 VRAM（专家池与显存驻留直接决定 tok/s）。

    ComfyUI 常态占 15–30 GB RAM + 十几 GB 显存，留给 DeepSeek 的池子会被压到 20 GB 上下、
    VRAM 只剩 3 GB，tok/s 直接掉一半。这里在切到 DeepSeek 前停掉**空闲**的 ComfyUI：
    先查它的 /queue，有任务在跑就不动（只打印提示），空闲才 taskkill。
    返回被停掉的端口列表。
    """
    import re as _re
    import urllib.request as _url

    try:
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
              "Where-Object { $_.CommandLine -like '*ComfyUI\\main.py*' } | "
              "ForEach-Object { \"{0}|{1}\" -f $_.ProcessId, $_.CommandLine }")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=40).stdout
    except Exception:
        return []
    stopped = []
    for line in out.splitlines():
        if "|" not in line:
            continue
        pid_s, cmd = line.split("|", 1)
        pid_s = pid_s.strip()
        if not pid_s.isdigit():
            continue
        m = _re.search(r"--port\s+(\d+)", cmd)
        port = int(m.group(1)) if m else 8188
        busy = True
        try:
            with _url.urlopen(f"http://127.0.0.1:{port}/queue", timeout=4) as resp:
                q = json.loads(resp.read().decode("utf-8", "replace"))
            busy = bool(q.get("queue_running") or q.get("queue_pending"))
        except Exception:
            busy = True  # 查不到状态就当在忙，绝不误杀
        if busy:
            print(f"[BSAI Manager] ComfyUI@{port} 有任务在跑，不停它（DeepSeek 会慢，建议空闲时再切）")
            continue
        subprocess.run(["taskkill", "/f", "/t", "/pid", pid_s], capture_output=True)
        stopped.append(port)
    return stopped


def trim_idle_ram(min_mib=2048):
    """把空闲大内存进程的工作集压回 standby，给专家池腾物理内存（进程不停、仍可继续用）。

    DeepSeek-1214 的 157 GB 专家只有一小部分能驻留 RAM，其余每 token 从盘上现读；
    本机 63.5 GB 内存里 ComfyUI 常白占 30 GB+，直接决定 tok/s。
    EmptyWorkingSet 只把页挪到 standby/页文件，ComfyUI 下次用模型时再从 standby 拉回，
    不做任何功能性改动，也不会触发 kano 的自动重启（与直接 kill 不同）。

    返回 (释放前可用 MiB, 释放后可用 MiB, 处理进程数)。
    """
    import ctypes
    from ctypes import wintypes

    class _PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

    psapi = ctypes.WinDLL("psapi")
    kernel32 = ctypes.WinDLL("kernel32")
    before = _free_ram_mib()
    touched = 0
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True,
                             text=True, timeout=15).stdout
    except Exception:
        return before, before, 0
    skip = {os.getpid()}
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) < 5:
            continue
        name, pid_s, mem_s = parts[0], parts[1], parts[4].replace(",", "").replace(" K", "")
        if not (name.lower().startswith(("python", "comfy", "node"))):
            continue
        try:
            pid, worked = int(pid_s), int(mem_s)
        except ValueError:
            continue
        if pid in skip or worked < min_mib * 1024:
            continue
        h = kernel32.OpenProcess(0x1F0FFF, False, pid)
        if not h:
            continue
        try:
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            if psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                if psapi.EmptyWorkingSet(h):
                    touched += 1
        finally:
            kernel32.CloseHandle(h)
    if touched:
        time.sleep(2)
    return before, _free_ram_mib(), touched


def _wait_free_ram(target_mib=6144, timeout=30):
    """轮询等待可用物理内存回升到 target_mib 以上；超时返回 False。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        free = _free_ram_mib()
        if free >= 0 and free >= target_mib:
            return True
        time.sleep(2)
    return False


def _free_vram_mib():
    """当前 GPU 空闲显存（MiB）；nvidia-smi 不可用时返回 -1。"""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total",
                              "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        used, total = [int(x) for x in out.splitlines()[0].split(",")]
        return total - used
    except Exception:
        return -1


def _wait_free_vram(target_mib=7000, timeout=90):
    """轮询等显存真正回收：引擎退出后 WDDM 要几十秒才把显存还给系统。"""
    deadline = time.time() + timeout
    best = -1
    while time.time() < deadline:
        free = _free_vram_mib()
        if free > best:
            best = free
        if free >= target_mib or free < 0:
            return True
        time.sleep(2)
    print(f"[BSAI Manager] 显存回收等待超时：仍只剩 {best} MiB 空闲")
    return False


# 每个档固定的端口。切换时按端口清，管理器重启丢了进程句柄也能清干净。
_ENGINE_PORTS = {
    "strata": (STRATA_PORT,),
    "flint": (FLINT_PORT,),
    "deepseek": (DEEPSEEK_PORT,),
    "qwen4": (QWEN4_PORT,),
    "qwen4s": (QWEN4S_PORT,),
    "basalt": (BASALT_PORT, BASALT_PORT + 1),   # 8087 工作台代理 + 8088 引擎
    "glimmer": (GLIMMER_PORT,),
    "glimmer-nsfw": (GLIMMER_PORT,),   # 与标准档同一颗引擎：30B 独占显存，两档互斥复用 8089
    "hy4": (HY4_PORT,),
    "nemochonk": (NEMOCHONK_PORT,),
    "seppia": (SEPPIA_UI_PORT, SEPPIA_PORT),   # 8093 工作台代理 + 8094 引擎
}
# 目标引擎自己的镜像名：兜底清理时不能把马上要启动/正在启动的自家引擎一起清掉。
_TARGET_ENGINE_EXES = {
    "strata": ("strata.exe", "strata-vision.exe"),
    "flint": ("llama-server.exe",),
    "deepseek": ("strata-dsv41.exe", "strata-vision.exe"),
    "qwen4": ("llama-server.exe",),
    "qwen4s": ("strata-q4-lite.exe", "strata-vision.exe"),
    "basalt": ("basalt.exe", "basalt-vision.exe"),
    "glimmer": ("strata-glimmer.exe", "strata-glimmer"),
    "glimmer-nsfw": ("strata-glimmer.exe", "strata-glimmer"),
    "hy4": ("strata-hy4.exe", "strata-hy4"),
    "nemochonk": ("strata-nemochonk.exe", "strata-nemochonk"),
    "seppia": ("seppia.exe", "seppia"),
    "ninfer": ("ninfer-serve.exe",),
}


def _unload_other_models(target):
    """切换前先卸载旧模型的驻留：同一时刻只允许一个引擎占显存/内存。

    三步按顺序做，缺一不可：
    1. 有进程句柄的直接 taskkill /t（连同子进程）；
    2. 没有句柄的按固定端口清（覆盖管理器重启后的孤儿）；
    3. 镜像级兜底 clear_orphan_engines（排除目标档自家镜像），再等显存回到可用水位。
    Basalt 的 19.7 GB 权重还要靠 RAM，所以切 Basalt 时额外等可用内存。
    """
    tier_target = str(target or "").split(":")[0]   # deepseek:<variant> 与 deepseek 同属一档
    if target not in all_models():
        return
    # NInfer 的进程句柄在插件侧 NInferManager 里（不是本文件的全局变量），这里单独收一刀：
    # 它不占固定端口，靠端口清理扫不到，留着就攥着 14+ GiB 显存让下一个档起不来。
    if tier_target != "ninfer":
        try:
            _NM = _import_strata_manager().NInferManager
            if getattr(_NM, "_proc", None) is not None or _NM.health(timeout=0.3).get("ok"):
                _NM.stop()
                print("[BSAI Manager] 切换前卸载旧模型: ninfer-serve")
        except Exception as e:
            print(f"[BSAI Manager] NInfer 卸载跳过: {e}")
    # Seppia 的进程句柄同样在插件侧（SeppiaManager._proc / _proxy_proc），占着 8093+8094
    # 和一份 PLE 的主机内存；切去别的档要显式停，端口清理只能看到监听、杀不掉它的代理壳。
    if tier_target != "seppia":
        try:
            _SP = _import_strata_manager().SeppiaManager
            if (getattr(_SP, "_proc", None) is not None
                    or getattr(_SP, "_proxy_proc", None) is not None
                    or _SP.health(timeout=0.3).get("ok")):
                _SP.stop()
                print("[BSAI Manager] 切换前卸载旧模型: seppia")
        except Exception as e:
            print(f"[BSAI Manager] Seppia 卸载跳过: {e}")
    # 同一颗引擎服务多个变体档的，按族归并：glimmer / glimmer-nsfw 共用 glimmer_process，
    # 目标落在同一族里就不能"顺手"把它杀掉（那是自己）。
    _PROC_TIER = (("strata_process", ("strata",)), ("flint_process", ("flint",)),
                  ("deepseek_process", ("deepseek",)),
                  ("glimmer_process", ("glimmer", "glimmer-nsfw")),
                  ("hy4_process", ("hy4",)), ("nemochonk_process", ("nemochonk",)))
    for attr, tiers in _PROC_TIER:
        if tier_target in tiers:
            continue
        proc = globals().get(attr)
        if not proc:
            continue
        try:
            subprocess.run(["taskkill", "/f", "/t", "/pid", str(proc.pid)],
                           capture_output=True, timeout=20)
            print(f"[BSAI Manager] 切换前卸载旧模型: {tier} (pid {proc.pid})")
        except Exception:
            pass
        globals()[attr] = None

    # 硬规则：不管切到哪一档，都要先把旧引擎从它自己的端口上摘下来再起新的。
    # 以前这里对「同档重切」直接 continue，靠各分支自己 free_port；现在统一在这里做，
    # 免得新加分支忘了清端口、旧实例还攥着显存/内存。
    for tier, ports in _ENGINE_PORTS.items():
        for port in ports:
            if tier != tier_target and _pids_listening_on(port):
                print(f"[BSAI Manager] 切换前释放 {tier} @{port}")
            free_port(port, timeout=12)

    try:
        sm = _import_strata_manager()
        sm.clear_orphan_engines(wait=False,
                                exclude_names=_TARGET_ENGINE_EXES.get(tier_target, ()))
    except Exception as e:
        print(f"[BSAI Manager] 切换前引擎兜底清理跳过: {e}")

    # 引擎进程退出后显存由 WDDM 异步回收；不等它，新引擎会把 KV/专家缓存算成 0
    # 例外：目标档自己已经在跑（同档重切 / 启动器再点一次）。这时显存本来就该被它占着，
    # 再等 7 GiB 空闲只会白等 90 秒，还会打印一条「显存回收超时」的假警报。
    if tier_target == "ninfer":
        try:
            if _import_strata_manager().NInferManager.health(timeout=0.5).get("ok"):
                print("[BSAI Manager] NInfer 已在运行，跳过显存回收等待")
                return
        except Exception:
            pass
    if tier_target in ("basalt", "seppia"):
        # Seppia 的 PLE 表用 --embed-host 挂在主机内存上（Qwen4 两片装第二片 ~10.7 GB），
        # 和 Basalt 一样要先等到可用内存，否则引擎会按“内存不够”直接拒载。
        _wait_free_ram(6144, timeout=60)
    else:
        _wait_free_vram(7000, timeout=90)
    time.sleep(2)


def restore_ui_patches():
    """Strata 引擎目录被更新覆盖后，启动时自动把 BSAI 工作台界面补回来。

    补丁源在插件根 bsai-patches/（strata_manager.apply_bsai_patches 同源）。
    只补 web 界面文件；serve/server.py 保留引擎更新后的版本。
    """
    patches_dir = INSTALL_DIR.parent / "bsai-patches"
    if not patches_dir.is_dir():
        return
    import shutil
    targets = [INSTALL_DIR] + [p.parent.parent for p in _serve_server_copies()]
    for name, rel in (("serve-web-index.html", Path("serve") / "web" / "index.html"),
                      ("serve-web-app.js", Path("serve") / "web" / "app.js"),
                      ("serve-web-bsai-logo.png", Path("serve") / "web" / "bsai-logo.png")):
        src = patches_dir / name
        if not src.is_file():
            continue
        for base in dict.fromkeys(targets):
            dst = base / rel
            if not dst.parent.is_dir():
                # 换机/轻量包可能连 serve/web 目录都没落地：这里补建目录，
                # 否则 logo / 界面被整段跳过，加载页只剩裂图。
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                except OSError:
                    continue
            if not dst.exists() or dst.stat().st_size != src.stat().st_size:
                shutil.copy2(src, dst)
                print(f"[BSAI Manager] UI 补丁已恢复: {name} -> {base.name}")
    _patch_serve_server_modal()
    # run json 模板（vision/experts/超时这些参数都在里面）：只补缺失的，
    # 不覆盖用户已经在用的 json —— 否则面板里 exp4 档点一下就会退成 6 专家 + text-only。
    run_json_dir = patches_dir / "run-json"
    if run_json_dir.is_dir():
        for src in sorted(run_json_dir.glob("*.json")):
            dst_json = INSTALL_DIR / src.name
            if dst_json.exists():
                continue
            try:
                shutil.copy2(src, dst_json)
                print(f"[BSAI Manager] run json 补回: {src.name}")
            except Exception as e:
                print(f"[BSAI Manager] run json 补回失败 {src.name}: {e}")


# serve/server.py 的能力上报只认 cfg["vision"]（侧车编码器）。q4_lite 是引擎自己吃
# --vision <Vision.strata>（实测能识图），服务层却始终报 text-only，工作台就把图片
# 拦在浏览器里，用户看到"这一档没有开视觉通道"。这里给 server.py 打一个幂等补丁：
# 按 run config 的 --vision 参数置 svc.native_vision，并让 health / models / live /
# MCP 四处能力上报都认它。引擎升级覆盖 server.py 后，管理器启动时会自动重打。
_SERVE_MODAL_MARKER = "# BSAI: native vision advertising"


def _serve_server_copies():
    """运行中的 Strata 可能装在 Strata-0.1.78 这类版本目录，不只是 Strata。"""
    base = INSTALL_DIR.parent
    seen = set()
    for cand in [INSTALL_DIR] + sorted(base.glob("Strata*")):
        if cand.name.endswith("_backup") or cand in seen:
            continue
        seen.add(cand)
        p = cand / "serve" / "server.py"
        if p.is_file():
            yield p


def _patch_serve_server_modal():
    live = _live_control_dirs()
    for server_py in _serve_server_copies():
        _patch_one_serve_server(server_py, is_live=server_py.parent.parent.resolve() in live)
    _patch_serve_hy4_pictures()


def _live_control_dirs():
    """这台机真正会被拉起的 control（角色映射里完整可用的那些）。

    用来区分"在用 control 补丁失败"（必须报）和"磁盘上的历史副本版式不同"（一句话即可），
    避免每次启动都甩一条看不懂的 4/8 告警。注意 INSTALL_DIR（Strata 目录）只是管理器
    落地的地方，角色不再指向它时就属于历史副本，不算在用。
    """
    live = set()
    try:
        roles = (json.loads(_UPSTREAM_STATE.read_text(encoding="utf-8")).get("roles") or {})
    except Exception:
        roles = {}
    for info in roles.values():
        d = INSTALL_DIR.parent / str(info.get("control_dir") or "")
        if _control_usable(d):
            live.add(d.resolve())
    if not live:
        # 映射全不可用：运行期会走 _fallback_control，这里按同一规则算，保持口径一致
        base = INSTALL_DIR.parent
        cands = [c for c in base.glob("Strata*")
                 if not c.name.endswith("_backup") and _control_usable(c)]
        cands.sort(key=_control_ver_key, reverse=True)
        live.add((cands[0] if cands else INSTALL_DIR).resolve())
    return live


def _patch_one_serve_server(server_py, is_live=True):
    try:
        text = server_py.read_text(encoding="utf-8")
    except OSError as e:
        print(f"[BSAI Manager] server.py 能力补丁跳过（读取失败）: {e}")
        return
    if _SERVE_MODAL_MARKER in text:
        return
    native = "(self.vision is not None or getattr(self, 'native_vision', False))"
    native_svc = "(svc.vision is not None or getattr(svc, 'native_vision', False))"
    edits = [
        ('self.model_arch = None                        # the config\'s family',
         "self.native_vision = False                   " + _SERVE_MODAL_MARKER + "\n"
         "        self.model_arch = None                        # the config's family"),
        ('svc.model_arch = cfg.get("arch") or "qwen4exp"',
         'svc.model_arch = cfg.get("arch") or "qwen4exp"\n'
         '        svc.native_vision = any(str(_a) == "--vision" for _a in (cfg.get("args") or []))'
         '   ' + _SERVE_MODAL_MARKER),
    ]
    # 0.1.78 起能力判断收口到 Service.has_vision()；更早的版本各处直接写 self.vision is not None。
    if "def has_vision(self)" in text:
        edits.append((
            '        if self.vision is not None:\n            return True\n        return bool((self.hy4',
            '        if self.vision is not None or getattr(self, "native_vision", False):   '
            + _SERVE_MODAL_MARKER + '\n            return True\n        return bool((self.hy4'))
    else:
        edits += [
            ('engine = {"model": self.model, "max_context": self.reported_ctx(), "images": self.vision is not None',
             'engine = {"model": self.model, "max_context": self.reported_ctx(), "images": ' + native),
            ('"vision": svc.vision is not None} if r.get("images") else {}',
             '"vision": ' + native_svc + '} if r.get("images") else {}'),
            ('results.append(r.get("model_content", r["text"]) if svc.vision is not None else r["text"])',
             'results.append(r.get("model_content", r["text"]) if ' + native_svc + ' else r["text"])'),
            ('"images": svc.vision is not None, "api_key": bool(svc.api_key)',
             '"images": ' + native_svc + ', "api_key": bool(svc.api_key)'),
            ('"input_modalities": ["text", "image"] if svc.vision is not None else ["text"]',
             '"input_modalities": ["text", "image"] if ' + native_svc + ' else ["text"]'),
            ('"modalities": {"vision": svc.vision is not None}',
             '"modalities": {"vision": ' + native_svc + '}'),
        ]
    changed = 0
    missed = []
    for old, new in edits:
        if old in text:
            text = text.replace(old, new, 1)
            changed += 1
        else:
            missed.append(old)
    if changed < len(edits):
        # 历史副本（已被换代、不再被角色映射选中的 control）版式不同是正常的，
        # 只记一句；真正在用的 control 打不上，才需要报警并给出下一步。
        ctrl = server_py.parent.parent
        if not is_live:
            print(f"[BSAI Manager] 历史 control {ctrl.name} 版式不同（命中 {changed}/{len(edits)}），"
                  f"不是在用 control，跳过")
            return
        print(f"[BSAI Manager] 在用 control {ctrl.name} 的 server.py 视觉上报补丁只命中 "
              f"{changed}/{len(edits)} 处，未匹配锚点：")
        for old in missed:
            print(f"[BSAI Manager]   · {old.splitlines()[0][:70]}")
        print("[BSAI Manager] 该 control 版式太老，无法打视觉上报补丁（图片会被工作台拦成 text-only）。"
              "下一步：python tools/upstream_sync.py apply --targets control")
        return
    try:
        backup = server_py.with_suffix(".py.bak_before_native_vision")
        if not backup.exists():
            backup.write_text(server_py.read_text(encoding="utf-8"), encoding="utf-8")
        server_py.write_text(text, encoding="utf-8")
        print(f"[BSAI Manager] server.py 已补丁：视觉得分按引擎自带 --vision 上报（{changed} 处）")
    except OSError as e:
        print(f"[BSAI Manager] server.py 能力补丁写入失败: {e}")


# Hy4-Flash 0.1.95 的引擎里已经有完整的原生视觉（帮助里有 --vision-shard mmproj.gguf /
# --vision-mode，二进制带 SigLIP2 编码器、GENI 图片包与 "HY4_FLASH_VISION encoded ..." 行）；
# 上游 control 也为它写好了编码器 serve/hy4_flash_pictures.py，并且在 cfg 带 --vision-shard 时
# 就把 svc.vision 挂成 Hy4FlashPictures（server.py 约 12286 行）。可发图路径又被一句
# `if images and (self.hy4 or ...)` 整段拦进"in-process 引擎自己读图"分支：那里要求引擎
# `--info` 的 kv 行写 images=1，而 0.1.95 的 --info 还只有人类可读表格（没有 arch=... 这行），
# probe 取不到 images，于是回 "this Hy4-Flash engine does not read images yet"，图片连
# Hy4FlashPictures.build 都走不到。这里把"已挂 Hy4FlashPictures"的 hy4 从那个分支里摘出来，
# 让它落到 build → DSI1 → GENI 的原生视觉路径。引擎升级覆盖 server.py 后管理器启动时自动重打。
_SERVE_HY4_PICTURES_MARKER = "# BSAI: hy4 engine pictures"


def _patch_one_serve_hy4(server_py, is_live=True):
    try:
        text = server_py.read_text(encoding="utf-8")
    except OSError as e:
        print(f"[BSAI Manager] hy4 图片闸门补丁跳过（读取失败）: {e}")
        return
    if _SERVE_HY4_PICTURES_MARKER in text:
        return
    anchor = "if images and (self.hy4 or self.inkling"
    lines = text.splitlines(keepends=True)
    hits = [i for i, line in enumerate(lines) if anchor in line]
    if len(hits) != 1:
        if is_live:
            print(f"[BSAI Manager] 在用 control 的 hy4 图片分支锚点命中 {len(hits)} 处（版式变了），"
                  "hy4 发图仍会被回 'does not read images yet'")
        return
    i = hits[0]
    old_line = lines[i]
    new_line = old_line.replace(
        anchor,
        "if images and ((self.hy4 and not isinstance(self.vision, Hy4FlashPictures)) or self.inkling", 1)
    new_line = new_line.rstrip("\r\n") + "   " + _SERVE_HY4_PICTURES_MARKER + "\n"
    lines[i] = new_line
    text = "".join(lines)
    try:
        backup = server_py.with_suffix(".py.bak_before_hy4_pictures")
        if not backup.exists():
            backup.write_text(server_py.read_text(encoding="utf-8"), encoding="utf-8")
        server_py.write_text(text, encoding="utf-8")
        print(f"[BSAI Manager] server.py 已补丁：hy4 走 Hy4FlashPictures 原生识图（第 {i + 1} 行）")
    except OSError as e:
        print(f"[BSAI Manager] hy4 图片闸门补丁写入失败: {e}")


def _patch_serve_hy4_pictures():
    live = _live_control_dirs()
    for server_py in _serve_server_copies():
        _patch_one_serve_hy4(server_py, is_live=server_py.parent.parent.resolve() in live)


def _start_shape_tier(model_name):
    """Hy4.1-Flash / NemoChonk 共用一条启动链。

    两者都是 95B/220B 级：先把别的引擎（含 8084/8086/8087 常驻）全部让位，再按扫描到的
    build 生成/自愈 run config，最后用 control 的 serve/server.py 拉起 engines/shapes/
    <shape>/engine 下那份形状引擎。引擎 exe 在配置里是 component:strata-hy4 /
    component:strata-nemochonk，靠 STRATA_COMPONENTS_DIR 指向插件 engines 根才能解析。
    """
    global hy4_process, nemochonk_process
    spec = SHAPE_TIERS[model_name]
    info = shape_tier_model(model_name)
    if not info["ready"]:
        raise FileNotFoundError(
            f"未检测到 {spec['title']} 主模型：{_shape_tier_dir(spec)}\n"
            f"需要这些文件：{', '.join(info['expected_files'])}\n"
            f"（主包与侧车都放进该目录后再切档；文件名不要改）")
    build = info["build"] or spec["default"]
    proc_attr = "hy4_process" if model_name == "hy4" else "nemochonk_process"
    port = spec["port"]

    _stop_qwen4_engines()
    with lock:
        for attr in ("strata_process", "deepseek_process", "flint_process", "glimmer_process",
                     "hy4_process", "nemochonk_process"):
            if attr == proc_attr:
                continue
            proc = globals().get(attr)
            if proc:
                try:
                    subprocess.run(["taskkill", "/f", "/t", "/pid", str(proc.pid)],
                                   capture_output=True)
                    proc.wait(timeout=5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                globals()[attr] = None
        try:
            subprocess.run(["taskkill", "/f", "/im", "strata.exe"], capture_output=True)
        except Exception:
            pass
        time.sleep(3)

    free_port(port)
    json_file = INSTALL_DIR / f"strata-{spec['tag']}{build.lower()}.json"
    _ensure_shape_tier_json(model_name, spec, json_file)
    healed = _heal_shape_tier_json(json_file, spec)
    if healed:
        print(f"[BSAI Manager] {spec['title']} 配置已按本机自愈:")
        for line in healed:
            print(f"[BSAI Manager]   · {line}")
    server_py = _control_dir_for("main") / "serve" / "server.py"
    _vp = _find_venv_python()
    env = os.environ.copy()
    _eng = _engines_dir()
    if _eng is not None:
        env.setdefault("STRATA_COMPONENTS_DIR", str(_eng))
    with lock:
        proc = subprocess.Popen(
            [_vp, str(server_py), "--engine", "strata", "--config", str(json_file),
             "--port", str(port)],
            cwd=str(INSTALL_DIR), env=env,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
        globals()[proc_attr] = proc
    print(f"[BSAI Manager] Started {spec['title']} on port {port} (build={build})")
    if not wait_for_engine(port, timeout=1800):
        raise RuntimeError(
            f"{spec['title']} 引擎在 {port} 上 30 分钟没应答，切换中止"
            f"（查 {json_file.stem}.log）")
    _finish_switch(model_name, port)
    return


def start_strata(model_name):
    """Start engine. Strata 固定占用 8080；Flint 独立占用 8082；DeepSeek 独立占用 8083。"""
    global strata_process, flint_process, deepseek_process, glimmer_process, current_model

    model_name = _resolve_model_name(model_name)
    live_models = all_models()
    if model_name not in live_models:
        raise ValueError(_unknown_model_message(model_name, live_models))

    # 每次拉起引擎前再自愈一次：引擎包是启动管理器之后才拷进来的，也能直接用
    repair_engine_bind()

    # 切换前先卸载旧模型驻留（句柄杀 -> 端口清 -> 镜像兜底 -> 等显存/内存回收），
    # 只留下目标档；否则旧引擎攥着 16~24 GB 显存，新档要么起不来要么被算成 0 专家缓存。
    # Glimmer 两档例外：同一档已经在 8089 上应答就直接认账——启动器（BSAI_glimmer*.bat）
    # 与工作台都会对「当前档」再点一次，30B 重载一次要 5~8 分钟且中途整段不可用。
    # 判定必须看 /v1/models 的 id（chips = NSFW 档），不能只看端口是否在听：
    # 标准档与 NSFW 档共用 8089，端口活着不代表就是本档。
    if model_name in GLIMMER_VARIANTS:
        _gport = (_ENGINE_PORTS.get(model_name) or (GLIMMER_PORT,))[0]
        _gids = _serving_model_ids(_gport)
        if _glimmer_ids_match_tier(_gids, model_name):
            print(f"[BSAI Manager] {GLIMMER_VARIANTS[model_name]['label']} 已在 {_gport} 上运行"
                  f"（{','.join(_gids)}），跳过重启")
            _finish_switch(model_name, _gport)
            return

    # --- NInfer 2.0（ninfer-actkv-2.0 · KVMem）：多架构单包，引擎自选端口，只认 v3 产物 ---
    # 顺序很关键：先把「引擎在不在 / 产物是不是 v3 / 会用哪套参数」问清楚，再动手卸旧引擎。
    # 反过来的话，产物是 v2 时会先把 Strata/Glimmer 杀了、然后 ninfer 在加载权重前退出，
    # 用户白等一次重载（glimmer 一次 5~8 分钟）。preview_profile() 就是给这道闸门用的。
    if model_name == "ninfer":
        sm = _import_strata_manager()
        _NM = sm.NInferManager
        _pf = _NM.preview_profile()
        if not _pf.get("loadable"):
            raise RuntimeError(f"NInfer 档不可用：{_pf.get('reason')}")
        print(f"[BSAI Manager] NInfer 档位: {_pf.get('profile')} | {_pf.get('model')}")
        _unload_other_models(model_name)
        ok, msg = _NM.ensure_running(wait_timeout=1800)
        if not ok:
            raise RuntimeError(f"NInfer 启动失败：{msg}")
        _nport = int(_NM._active_port or 0)
        print(f"[BSAI Manager] NInfer 就绪: {msg} @{_nport}")
        _finish_switch(model_name, _nport)
        return

    _unload_other_models(model_name)

    # --- Flint 40B：独立 llama.cpp 引擎，端口 8082，不影响 8080 上的 Strata ---
    if model_name == "flint":
        with lock:
            # 只重启旧的 Flint 进程；Strata 引擎保持运行
            if flint_process:
                try:
                    # Kill entire process tree on Windows
                    subprocess.run(["taskkill", "/f", "/t", "/pid", str(flint_process.pid)],
                                 capture_output=True)
                    flint_process.wait(timeout=5)
                except:
                    try:
                        flint_process.kill()
                    except:
                        pass
            time.sleep(2)

            exe = _find_llama_server()
            model = _find_flint_model()
            args = [exe, "-m", model, "--host", "127.0.0.1",
                    "--port", str(FLINT_PORT),
                    "-c", "65536", "-fa", "auto", "--jinja", "--parallel", "1",
                    "--alias", FLINT_ALIAS, "--temp", "0.6", "--top-p", "0.95",
                    "--top-k", "20", "--repeat-penalty", "1.05", "-ngl", "99",
                    "-n", "65536"]
            # 启动前先释放端口: 杀掉残留的 llama-server, 否则新实例无法绑定 8082
            free_port(FLINT_PORT)

            flint_process = subprocess.Popen(
                args,
                cwd=str(Path(exe).parent),
                creationflags=subprocess.CREATE_NEW_CONSOLE
            )
            print(f"[BSAI Manager] Started Flint 40B (llama.cpp) on port {FLINT_PORT}: {model}")
        if not wait_for_engine(FLINT_PORT):
            raise RuntimeError(f"flint 引擎在 {FLINT_PORT} 上 10 分钟没应答，切换中止")
        _finish_switch(model_name, FLINT_PORT)
        return

    # --- DeepSeek V4.1：独立 strata-dsv41 引擎，端口 8083，停掉 8080 的 Strata 以释放显存 ---
    # model_name 可能是 deepseek / deepseek:<variant>，变体共用同一引擎与端口，只换 run config。
    if model_name == "deepseek" or model_name.startswith("deepseek:"):
        with lock:
            # 停掉 8080 上的 Strata（DeepSeek 与 Qwen 同占大显存，不并行）
            if strata_process:
                try:
                    subprocess.run(["taskkill", "/f", "/t", "/pid", str(strata_process.pid)],
                                 capture_output=True)
                    strata_process.wait(timeout=5)
                except:
                    try:
                        strata_process.kill()
                    except:
                        pass
                strata_process = None
            try:
                subprocess.run(["taskkill", "/f", "/im", "strata.exe"], capture_output=True)
            except:
                pass
            # 重启旧的 DeepSeek 进程
            if deepseek_process:
                try:
                    subprocess.run(["taskkill", "/f", "/t", "/pid", str(deepseek_process.pid)],
                                 capture_output=True)
                    deepseek_process.wait(timeout=5)
                except:
                    try:
                        deepseek_process.kill()
                    except:
                        pass
            time.sleep(3)

            json_file = INSTALL_DIR / live_models[model_name]["json"]
            _pack = live_models[model_name].get("pack")
            if _pack and not _pack_ready(_pack):
                raise RuntimeError(
                    f"DeepSeek 变体 {model_name} 还没建 pack（{_pack}），先在插件目录跑 "
                    f"setup.py 建包，再回来切这一档。")
            _ensure_setup_json(model_name, json_file)
            _ensure_slow_engine_timeouts(json_file)
            if _pack and Path(_pack).is_dir():
                _ensure_pack_model_dir(_pack)

            # 启动前先释放端口: 杀掉上一实例/孤儿进程(可能不是本管理器启动的), 否则 server.py 报 port already in use
            free_port(DEEPSEEK_PORT)

            # DeepSeek-1214 的 tok/s 由「能驻留多少专家」决定：先把空闲的 ComfyUI 停掉
            # （它占十几 GB 显存 + 十几 GB 内存），再把剩余空闲进程的工作集压回 standby，
            # 专家池才能按真实空闲内存撑满。ComfyUI 空闲才停，有任务在跑就不动。
            _stopped = stop_idle_comfyui()
            if _stopped:
                print(f"[BSAI Manager] 已停空闲 ComfyUI（端口 {_stopped}），释放 RAM+VRAM 给 DeepSeek")
            _b, _a, _n = trim_idle_ram()
            if _n:
                print(f"[BSAI Manager] 已压缩 {_n} 个空闲进程工作集：可用 RAM {_b} MiB -> {_a} MiB")

            server_py = _control_dir_for("deepseek") / "serve" / "server.py"
            _vp = _find_venv_python()
            deepseek_process = subprocess.Popen(
                [_vp, str(server_py), "--engine", "strata", "--config", str(json_file),
                 "--port", str(DEEPSEEK_PORT)],
                cwd=str(INSTALL_DIR),
                creationflags=subprocess.CREATE_NEW_CONSOLE
            )
            print(f"[BSAI Manager] Started DeepSeek V4.1 on port {DEEPSEEK_PORT}")

        if not wait_for_engine(DEEPSEEK_PORT):
            raise RuntimeError(f"DeepSeek 引擎在 {DEEPSEEK_PORT} 上 10 分钟没应答，切换中止（查 strata-deepseek-*.log）")
        _finish_switch(model_name, DEEPSEEK_PORT)
        return

    # --- Qwen4-35B-A3B：8084 GGUF（llama.cpp）或 8086 .strata（strata-q4-lite） ---
    # 两者都是 35B 级，必须独占显存：切过来先把 8080 的 Strata 和 8083 的 DeepSeek 关掉。
    if model_name in ("qwen4", "qwen4s"):
        with lock:
            if strata_process:
                try:
                    subprocess.run(["taskkill", "/f", "/t", "/pid", str(strata_process.pid)],
                                 capture_output=True)
                    strata_process.wait(timeout=5)
                except Exception:
                    try:
                        strata_process.kill()
                    except Exception:
                        pass
                strata_process = None
            try:
                subprocess.run(["taskkill", "/f", "/im", "strata.exe"], capture_output=True)
            except Exception:
                pass
            if deepseek_process:
                try:
                    subprocess.run(["taskkill", "/f", "/t", "/pid", str(deepseek_process.pid)],
                                 capture_output=True)
                    deepseek_process.wait(timeout=5)
                except Exception:
                    pass
                deepseek_process = None
            if flint_process:
                try:
                    subprocess.run(["taskkill", "/f", "/t", "/pid", str(flint_process.pid)],
                                 capture_output=True)
                    flint_process.wait(timeout=5)
                except Exception:
                    pass
                flint_process = None
            time.sleep(3)

        sm = _import_strata_manager()
        if model_name == "qwen4":
            ok, msg = sm.Qwen4Manager.ensure_running(wait_timeout=1800)
            port = QWEN4_PORT
        else:
            ok, msg = sm.StrataQ4Manager.ensure_running(tier="Compact", ple="Auto",
                                                       use_mtp=True, wait_timeout=1800)
            port = QWEN4S_PORT
        print(f"[BSAI Manager] {model_name} -> {ok} / {msg}")
        if not ok:
            raise RuntimeError(f"{model_name} 启动失败: {msg}")
        if not wait_for_engine(port, timeout=1800):
            raise RuntimeError(f"{model_name} 引擎在 {port} 上 30 分钟没应答，切换中止")
        _finish_switch(model_name, port)
        return

    # --- Seppia：8093 BSAI 工作台 + 8094 引擎（C++/CUDA 单二进制，直读 Qwen4 GGUF）---
    # 与 Basalt 同构：代理在前、引擎在后。参数只在插件侧 SeppiaManager 里维护一份，
    # 这里只负责「先确认权重在、再让它起来、再等端口应答」。
    if model_name == "seppia":
        info = seppia_model()
        if not info.get("ready"):
            raise FileNotFoundError(
                f"Seppia 不可用：{info.get('reason') or '未知原因'}。\n"
                f"需要两件东西：engines/seppia-<ver>/seppia.exe（发布包解压到插件 engines/ 下）"
                f"与 models/LLM/Qwen4-35B-A3B-Seppia/ 里的 GGUF 主分片（-00001-of-00002）。")
        print(f"[BSAI Manager] Seppia 档: {info.get('desc')}")
        ok, msg = _import_strata_manager().SeppiaManager.ensure_running(wait_timeout=1800)
        print(f"[BSAI Manager] seppia -> {ok} / {msg}")
        if not ok:
            raise RuntimeError(f"seppia 启动失败: {msg}")
        if not wait_for_engine(SEPPIA_PORT, timeout=1800):
            raise RuntimeError(f"seppia 引擎在 {SEPPIA_PORT} 上没应答，切换中止（查 _logs/seppia-*.log）")
        _finish_switch(model_name, SEPPIA_UI_PORT)
        return

    # --- Glimmer 1.5 30B：8089 strata-glimmer（GGUF + mmproj 视觉 + DFlash-2 投机解码）---
    # 标准档 glimmer 与最开放档 glimmer-nsfw 共用同一套引擎/端口/侧车：30B 级独占显存，
    # 两档互斥（切哪档就把另一档卸掉），所以端口都落在 8089，区别只有主模型权重目录。
    if model_name in GLIMMER_VARIANTS:
        g = glimmer_model(model_name)
        if not g["ready"]:
            raise FileNotFoundError(
                f"未检测到 {GLIMMER_VARIANTS[model_name]['label']} 主模型 GGUF：{_glimmer_dir(model_name)}。\n"
                f"请先把主模型 GGUF、mmproj-* 视觉侧车、dflash-* 投机解码侧车放到该目录，再切档。")
        build = g["build"] or GLIMMER_VARIANTS[model_name]["default_build"]
        # 30B 级独占显存：先停掉 8084/8086/8087 常驻，再收掉 8080/8083/8082 旧进程。
        _stop_qwen4_engines()
        with lock:
            for proc_attr in ("strata_process", "deepseek_process", "flint_process"):
                proc = globals().get(proc_attr)
                if proc:
                    try:
                        subprocess.run(["taskkill", "/f", "/t", "/pid", str(proc.pid)],
                                       capture_output=True)
                        proc.wait(timeout=5)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    globals()[proc_attr] = None
            try:
                subprocess.run(["taskkill", "/f", "/im", "strata.exe"], capture_output=True)
            except Exception:
                pass
            # 同族另一档（标准 <-> 最开放版）跑在 glimmer_process 里，_unload 阶段会刻意跳过
            # 同族，这里必须自己收掉，否则 8089 上会留两颗 30B 引擎抢显存。
            _old_glm = globals().get("glimmer_process")
            if _old_glm is not None:
                try:
                    subprocess.run(["taskkill", "/f", "/t", "/pid", str(_old_glm.pid)],
                                   capture_output=True)
                    _old_glm.wait(timeout=5)
                except Exception:
                    try:
                        _old_glm.kill()
                    except Exception:
                        pass
                globals()["glimmer_process"] = None
                print("[BSAI Manager] 切换前收掉上一档 Glimmer 引擎（同族互斥）")
            time.sleep(3)

        free_port(GLIMMER_PORT)
        json_file = INSTALL_DIR / f"strata-glimmer-{build.lower()}.json"
        _ensure_setup_json(model_name, json_file, role="main")
        _healed = _heal_glimmer_json(json_file, _control_dir_for("main"), model_name)
        if _healed:
            print(f"[BSAI Manager] Glimmer[{model_name}] 配置已按本机自愈:")
            for line in _healed:
                print(f"[BSAI Manager]   · {line}")
        server_py = _control_dir_for("main") / "serve" / "server.py"
        _vp = _find_venv_python()
        # 配置 exe 是 component:strata-glimmer，服务端要靠 STRATA_COMPONENTS_DIR
        # 指到 BSAI 自带 engines 根，才能在 shapes/glimmer 下解析到已下载引擎。
        _glm_env = os.environ.copy()
        _eng = _engines_dir()
        if _eng is not None:
            _glm_env.setdefault("STRATA_COMPONENTS_DIR", str(_eng))
        # BSAI: --lazy 让 8089 只是一层工作台界面（UI 立刻可用、不吃显存），
        # 30B 引擎和视觉编码器等第一次真正的请求才加载。画布入口不该为了「有个页面」
        # 先吃掉 19 GB 显存 —— 那会把 Seppia / ComfyUI 渲染挤到起不来。
        glimmer_process = subprocess.Popen(
            [_vp, str(server_py), "--engine", "strata", "--config", str(json_file),
             "--port", str(GLIMMER_PORT), "--lazy"],
            cwd=str(INSTALL_DIR), env=_glm_env,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
        print(f"[BSAI Manager] Started Muse-Glimmer 1.5 on port {GLIMMER_PORT} "
              f"(tier={model_name}, build={build})")
        if not wait_for_engine(GLIMMER_PORT, timeout=1800):
            raise RuntimeError(
                f"Glimmer 引擎在 {GLIMMER_PORT} 上 30 分钟没应答，切换中止（查 strata-glimmer-*.log）")
        _finish_switch(model_name, GLIMMER_PORT)
        return

    # --- 腾讯 Hy4.1-Flash（8090）/ Mistral 5 Nano NemoChonk（8091）：两条形状引擎档 ---
    if model_name in SHAPE_TIERS:
        _start_shape_tier(model_name)
        return

    # --- Basalt（50/40/30 系自适应，8087）：独立引擎，自己一套 .basalt 包 ---
    if model_name == "basalt":
        with lock:
            for proc_attr in ("strata_process", "deepseek_process", "flint_process"):
                proc = globals().get(proc_attr)
                if proc:
                    try:
                        subprocess.run(["taskkill", "/f", "/t", "/pid", str(proc.pid)],
                                       capture_output=True)
                        proc.wait(timeout=5)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    globals()[proc_attr] = None
            try:
                subprocess.run(["taskkill", "/f", "/im", "strata.exe"], capture_output=True)
            except Exception:
                pass
            # 8084 Qwen4 GGUF / 8086 Qwen4 .strata 常驻会占 18~33 GB 内存，
            # Basalt 需要一次性把 19.7 GB 权重规划进 RAM，必须先让位
            _stop_qwen4_engines()
            # 兜底孤儿清理：管理器重启后进程句柄已丢，仅按内存变量 / strata.exe
            # 杀不到残留的 strata-dsv41 / flint 等；这里按镜像名 + BSAI 端口双门
            # 清掉其他档残骸（排除 Basalt 自家 basalt.exe / basalt-vision.exe）。
            try:
                sm = _import_strata_manager()
                sm.clear_orphan_engines(wait=False,
                                        exclude_names=("basalt.exe", "basalt-vision.exe"))
            except Exception as e:
                print(f"[BSAI Manager] orphan reap skipped: {e}")
            # 等可用 RAM 回升：Basalt 18.4G 权重 + CPU 视觉编码器需要足够空闲内存，
            # 否则图片请求会被引擎以 "RAM critical ... hard floor" 拒绝。
            _wait_free_ram(6144, timeout=30)
            time.sleep(3)

        sm = _import_strata_manager()
        # Basalt 自带视觉通道（服务端 --vision 走 FFmpeg 抽帧），本机 FFmpeg 已就位就默认打开；
        # 想关掉设 BSAI_BASALT_VISION=0
        # Basalt 视觉编码器默认放 CPU：24 GB 卡上 18.4 GiB 权重 + 16 GiB cuda 分配已经吃满，
        # vision=gpu0 会把 KV 池挤成 0 MiB（"the KV pool's 0 MiB ..."）。想试 GPU 版设
        # BSAI_BASALT_VISION=gpu0；关掉视觉设 BSAI_BASALT_VISION=0
        _vision_env = os.environ.get("BSAI_BASALT_VISION", "cpu").strip()
        if not _vision_env:
            _vision_env = "cpu"  # 空/空白视同未设，禁止把空串传给 --vision
        _want_vision = _vision_env != "0"
        if _want_vision and not shutil.which("ffmpeg"):
            _want_vision = False
        _vision_arg = _vision_env if _want_vision else False
        _ensure_basalt_ffmpeg_dlls()
        print(f"[BSAI Manager] basalt vision={_vision_arg} (ffmpeg={shutil.which('ffmpeg')})")
        # 三家族自适应：这里把“按哪块卡选了哪个家族、用的哪个引擎目录”打出来，
        # 换机后看服务窗口就知道是不是选对了，不用翻 basalt-startup.log。
        try:
            _st = sm.BasaltManager.engine_status()
            print(f"[BSAI Manager] basalt {sm.BasaltManager.family_hint()} "
                  f"engine={(os.path.basename(_st.get('engine_root') or '') or '未安装')} "
                  f"ver={_st.get('version')} 已装家族={_st.get('installed_families')}")
        except Exception as e:
            print(f"[BSAI Manager] basalt family probe failed: {e}")
        # 上下文：8192 装不下任何一段视频（引擎默认视频预算就是 8192 image tokens），
        # 用户发视频会直接撞 "leaves no room to answer"。默认 16384，可用 BSAI_BASALT_CTX 调；
        # KV 池不够时 BasaltManager 会自动减半重试并把上限记进 _kv_ceiling。
        try:
            _ctx = int(os.environ.get("BSAI_BASALT_CTX", "16384") or 16384)
        except ValueError:
            _ctx = 16384
        print(f"[BSAI Manager] basalt ctx={_ctx}")
        ok, msg = sm.BasaltManager.ensure_running(
            model_label=os.environ.get("BSAI_BASALT_PACK") or None,
            ctx=_ctx, kv="Auto", wait_timeout=1800, vision=_vision_arg)
        print(f"[BSAI Manager] basalt -> {ok} / {msg}")
        if not ok:
            raise RuntimeError(f"basalt 启动失败: {msg}")
        if not wait_for_engine(BASALT_PORT + 1, timeout=1800):
            raise RuntimeError(f"basalt 引擎在 {BASALT_PORT + 1} 上 30 分钟没应答，切换中止")
        _finish_switch(model_name, BASALT_PORT)
        return

    # --- Strata 模型：原地重启 8080 上的 Strata 引擎；停掉 DeepSeek(8083) 释放显存；Flint(8082) 不受影响 ---
    with lock:
        # 8084/8086 的 Qwen4 也要让位
        _stop_qwen4_engines()
        # 停掉 8083 上的 DeepSeek（Qwen 与 DeepSeek 同占大显存，不并行）
        if deepseek_process:
            try:
                subprocess.run(["taskkill", "/f", "/t", "/pid", str(deepseek_process.pid)],
                             capture_output=True)
                deepseek_process.wait(timeout=5)
            except:
                try:
                    deepseek_process.kill()
                except:
                    pass
            deepseek_process = None

        # Stop existing Strata process (kill entire process tree)
        if strata_process:
            try:
                # Kill entire process tree on Windows
                subprocess.run(["taskkill", "/f", "/t", "/pid", str(strata_process.pid)],
                             capture_output=True)
                strata_process.wait(timeout=5)
            except:
                try:
                    strata_process.kill()
                except:
                    pass

        # Also kill any remaining strata.exe processes
        try:
            subprocess.run(["taskkill", "/f", "/im", "strata.exe"], capture_output=True)
        except:
            pass

        # Wait a bit for ports and GPU to release
        time.sleep(3)

        json_file = INSTALL_DIR / MODELS[model_name]["json"]
        _ensure_setup_json(model_name, json_file)
        
        # BSAI: C 盘独立 —— models\LLM_C 下有同量化副本时，把配置里的模型路径切到 C，
        # 这样即使 ComfyUI 侧旧代码把配置刷回 models\LLM，启动前也会自动纠正。
        try:
            _mb = _find_models_base()
            _q = json_file.stem.replace("strata-", "").upper()
            _c_quant = _mb / "LLM_C" / "Qwen3.8-Flash-Next" / _q
            if _c_quant.is_dir():
                _txt = json_file.read_text(encoding="utf-8-sig")
                _old = r"..\\..\\..\\models\\LLM\\Qwen3.8-Flash-Next"
                _new = r"..\\..\\..\\models\\LLM_C\\Qwen3.8-Flash-Next"
                if _old in _txt and _new not in _txt:
                    json_file.write_text(_txt.replace(_old, _new), encoding="utf-8")
                    print("[BSAI Manager] 配置模型路径已切到 C 盘 LLM_C")
        except Exception as e:
            print(f"[BSAI Manager] C 路径切换跳过: {e}")

        # BSAI: 联网搜索 MCP 自包含注入 —— 不依赖任何外部 shim。
        # 运行卡 json 无 mcp_servers 时，用当前 python 补一个 Bing websearch 工具；
        # 任何电脑装好插件后（tools/ddg_websearch_mcp.py 就位）即可联网搜索。
        try:
            cfg_m = json.loads(json_file.read_text(encoding="utf-8-sig"))
            mcp_now = cfg_m.get("mcp_servers")
            if not isinstance(mcp_now, dict) or not mcp_now:
                mcp_now = {}
                cfg_m["mcp_servers"] = mcp_now
            _py = sys.executable
            try:
                _py = os.path.relpath(_py, str(INSTALL_DIR))
            except Exception:
                pass
            _added = []
            for _key, _fname in (("websearch", "ddg_websearch_mcp.py"),
                                 ("web-fetch", "web_fetch_mcp.py")):
                if _key in mcp_now:
                    continue
                _tool = INSTALL_DIR / "tools" / _fname
                if not _tool.is_file():
                    continue
                _entry = {
                    "command": _py,
                    "args": ["-u", os.path.join("tools", _fname)],
                    "env": {},
                    "cwd": ".",
                }
                if _key == "web-fetch":
                    _entry["env"] = {"WEB_FETCH_SKILL": os.path.join("skills", "web-fetch")}
                mcp_now[_key] = _entry
                _added.append(_key)
            if _added:
                json_file.write_text(
                    json.dumps(cfg_m, indent=4, ensure_ascii=False),
                    encoding="utf-8")
                print(f"[BSAI Manager] MCP 已注入: {', '.join(_added)}")
        except Exception as e:
            print(f"[BSAI Manager] MCP 注入跳过: {e}")
        
        # 启动前先释放端口: 杀掉残留/孤儿实例, 否则 server.py 报 port already in use
        free_port(STRATA_PORT)

        # 8084 / 8086 / 8087 上的引擎会攥住 18~24 GB 显存，切到 8080 的 Strata 前必须让位，
        # 否则引擎算出来的专家缓存/上下文会被压到 0，启动直接失败或极慢
        try:
            _sm = _import_strata_manager()
            _sm.clear_orphan_engines(wait=True, need_free_mib=2000, timeout=60)
        except Exception as e:
            print(f"[BSAI Manager] 切 Strata 前的显存清理跳过: {e}")

        server_py = _control_dir_for("main") / "serve" / "server.py"
        _vp = _find_venv_python()

        strata_process = subprocess.Popen(
            [_vp, str(server_py), "--engine", "strata", "--config", str(json_file), "--port", str(STRATA_PORT)],
            cwd=str(INSTALL_DIR),
            creationflags=subprocess.CREATE_NEW_CONSOLE
        )
        print(f"[BSAI Manager] Started Strata with model: {model_name}")

    if not wait_for_engine(STRATA_PORT):
        raise RuntimeError(f"Strata 引擎在 {STRATA_PORT} 上 10 分钟没应答，切换中止")

    # Only set current_model after engine is fully ready
    _finish_switch(model_name, STRATA_PORT)


def port_listening(port, timeout=0.8):
    """TCP 层面探测某端口是否真的在 listen。

    为什么要单独有这一层：等待页最终要跳到「落地端口」（basalt 是 8087 上的
    BSAI 工作台代理）。那个代理是在引擎就绪之后才挂上去的，如果只看引擎
    8088 就跳转，浏览器会正好撞进代理还没 listen 的几秒空窗，看到
    ERR_CONNECTION_REFUSED，用户以为启动失败顺手关掉。TCP connect 成功
    才算「跳过去一定能打开页面」。
    """
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex(("127.0.0.1", int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def engine_ready(port, timeout=2.5):
    """服务端探测引擎是否真的就绪（/v1/models 返回 200）。

    等待页由浏览器直接探测会被 no-cors 的 opaque 响应骗过（503 也会当成功），
    所以统一走这里，由 8081 同源转发。
    """
    import urllib.request
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/models")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def wait_for_engine(port, timeout=600):
    """Wait for engine on given port to be ready"""
    import urllib.request
    start_time = time.time()
    while time.time() - start_time < timeout:
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/models")
            with urllib.request.urlopen(req, timeout=2) as resp:
                if resp.status == 200:
                    print(f"[BSAI Manager] Engine ready!")
                    return True
        except:
            pass
        time.sleep(2)
    print(f"[BSAI Manager] Engine wait timeout!")
    return False


class ManagerHandler(http.server.BaseHTTPRequestHandler):
    def send_json(self, data, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())
    
    def send_html(self, html, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def _proxy_engine_get(self, port, path, timeout=3):
        """按当前模型把引擎的 GET 响应透传给管理器页面（用于 /health 能力探测）。"""
        import urllib.request
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
                body = r.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            self.send_json({"status": "error", "images": False,
                            "error": f"{type(e).__name__}: {e}"}, 502)

    def _proxy_engine(self, method, path, body=None, timeout=1800):
        """把 /v1/* 原样转给当前引擎，响应流式回传。

        工作台前端用的是相对路径（`v1/chat/completions`）：页面从 8080/8089 打开时请求
        直接落在引擎上；从 /workbench（8081 管理器）打开时就会打到管理器，不代就是 HTTP 404。
        NInfer 这一档只能停在工作台（引擎没有自带网页），所以这条代管是它能不能聊天的前提。
        """
        import http.client
        port = _current_engine_port()
        if port <= 0:
            self.send_json({"error": {"message": "No engine is running yet.",
                                      "type": "service_unavailable",
                                      "code": "no_engine"}}, 503)
            return
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
            hdrs = {"Content-Type": self.headers.get("Content-Type") or "application/json"}
            for k in ("Accept", "Authorization"):
                v = self.headers.get(k)
                if v:
                    hdrs[k] = v
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
        except Exception as e:
            self.send_json({"error": {"message": f"engine @{port} unreachable: {e}",
                                      "type": "service_unavailable"}}, 502)
            return
        try:
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                # 逐块转发：长度/连接头交给本连接自己管，否则 SSE 会被 header 里的
                # Content-Length 卡死（首包就断），或 chunked 与 HTTP/1.0 打架。
                if k.lower() in ("transfer-encoding", "connection", "content-length"):
                    continue
                self.send_header(k, v)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            while True:
                chunk = resp.read(8192)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except Exception:
            pass                     # 客户端点了停止/关页，属正常中断
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _engine_metrics(self):
        """给工作台状态灯一份 /metrics（NInfer 档专用翻译层）。

        工作台每秒 `fetch("metrics")`（相对路径，页面在 /workbench，就打到 8081），
        连续 3 次失败就 `setPill("error","Server not reachable")`。Strata 各档的 serve
        自己带 /metrics JSON，NInfer 引擎只有 Prometheus 文本（llamacpp:* / ninfer:*），
        管理器也没有这个路由，于是状态灯永远显示"服务器不可达"——档其实是好的。
        这里把 Prometheus 文本翻成工作台认识的 JSON；缺的键前端都有默认值，不会抛。
        """
        import urllib.request
        out = {"live": {"state": "idle", "tok_s": None, "queued": 0},
               "engine": {}, "hardware": {}, "hardware_static": {},
               "history": {}, "requests": [], "totals": None}
        port = _current_engine_port()
        if port <= 0:
            out["error"] = "no engine is running"
            self.send_json(out)
            return
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5) as r:
                text = r.read().decode("utf-8", "replace")
        except Exception as e:
            out["error"] = f"{type(e).__name__}: {e}"
            self.send_json(out)
            return

        vals = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                name, value = line.rsplit(" ", 1)
                vals[name.split("{", 1)[0]] = float(value)
            except ValueError:
                continue

        proc = int(vals.get("llamacpp:requests_processing", 0) or 0)
        pred = float(vals.get("llamacpp:tokens_predicted_total", 0.0) or 0.0)
        prev = _ENGINE_METRICS_LAST.get("pred")
        moved = prev is not None and pred > prev
        state = "idle"
        if proc > 0:
            state = "generating" if moved else "reading"
        _ENGINE_METRICS_LAST["pred"] = pred
        _ENGINE_METRICS_LAST["at"] = time.time()

        out["live"].update({
            "state": state,
            "tok_s": vals.get("llamacpp:predicted_tokens_seconds"),
            "queued": int(vals.get("llamacpp:requests_deferred", 0) or 0),
        })
        out["engine"] = {
            "model": _ENGINE_METRICS_LAST.get("model") or current_model,
            "version": "NInfer 2.0",
            "kv_tokens": vals.get("llamacpp:kv_cache_tokens"),
            "kv_ratio": vals.get("llamacpp:kv_cache_usage_ratio"),
            "uptime_s": vals.get("ninfer:uptime_seconds"),
            "requests": vals.get("ninfer:requests_total"),
            "draft_tokens": vals.get("ninfer:draft_tokens_total"),
            "draft_accepted": vals.get("ninfer:draft_accepted_tokens_total"),
        }
        out["history"] = {
            "prompt_tokens": vals.get("llamacpp:prompt_tokens_total"),
            "output_tokens": pred,
            "prompt_tok_s": vals.get("llamacpp:prompt_tokens_seconds"),
            "decode_tok_s": vals.get("llamacpp:predicted_tokens_seconds"),
        }
        # 模型名 60 s 问一次就够，别每秒打 /v1/models
        now = time.time()
        if now - float(_ENGINE_METRICS_LAST.get("model_at") or 0) > 60:
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/v1/models", timeout=5) as r:
                    data = (json.loads(r.read().decode("utf-8", "replace")) or {}).get("data") or []
                _ENGINE_METRICS_LAST["model"] = str((data[0] or {}).get("id") or "")
            except Exception:
                pass
            _ENGINE_METRICS_LAST["model_at"] = now
        out["engine"]["model"] = _ENGINE_METRICS_LAST.get("model") or out["engine"]["model"]
        self.send_json(out)

    def _engine_health(self):
        """给工作台一份「当前档到底能干什么」。

        工作台按 /health 的 images 决定图片要不要真发给模型，按 model 填请求体的 model 字段。
        Strata 各档把这两样写在 /health，NInfer 只写 status/version、模型名与输入模态在
        /v1/models —— 两边都读一遍再合，缺了就补，别让有视觉的档被当成纯文本，
        也别让请求体里的 model 落成 "strata" 换来一个 model_not_found。
        """
        import urllib.request
        port = _current_engine_port()
        out = {"status": "ok", "model": "", "images": False, "video": False,
               "audio": True, "max_context": 0}
        if port <= 0:
            out.update({"status": "error", "error": "no engine is running"})
            self.send_json(out, 502)
            return

        def _get(path):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                return json.loads(r.read().decode("utf-8", "replace"))

        try:
            h = _get("/health")
            if isinstance(h, dict):
                out["model"] = str(h.get("model") or "")
                if isinstance(h.get("images"), bool):
                    out["images"] = h["images"]
                for k, v in h.items():
                    if k not in ("model", "images", "video"):
                        out[k] = v
        except Exception:
            pass
        try:
            m = _get("/v1/models")
            data = (m or {}).get("data") or []
            if data:
                d0 = data[0] if isinstance(data[0], dict) else {}
                out["model"] = out["model"] or str(d0.get("id") or "")
                mods = ((d0.get("architecture") or {}).get("input_modalities")
                        or d0.get("input_modalities")
                        or (d0.get("modalities") or {}).get("input") or [])
                mods = [str(x).lower() for x in (mods or [])]
                if any("image" in x for x in mods):
                    out["images"] = True
                if any("video" in x for x in mods):
                    out["video"] = True
                ctx = (d0.get("context_length") or d0.get("max_model_len")
                       or out.get("max_context") or 0)
                try:
                    out["max_context"] = int(ctx)
                except (TypeError, ValueError):
                    pass
        except Exception:
            pass
        self.send_json(out)

    def _serve_web_file(self, rel):
        """安全吐出 WEB_DIR 下的 BSAI 工作台静态资源（/workbench 与 /web/<rel>）。"""
        if any(c in rel for c in ("\\", ":", "%", "\0")) or ".." in rel:
            self.send_json({"error": "forbidden"}, 403)
            return
        web_root = WEB_DIR.resolve()
        full = (WEB_DIR / rel).resolve()
        if not str(full).startswith(str(web_root)):
            self.send_json({"error": "forbidden"}, 403)
            return
        if full.is_dir():
            full = full / "index.html"
        if not full.is_file():
            self.send_json({"error": "not found"}, 404)
            return
        ctype = mimetypes.guess_type(str(full))[0] or "application/octet-stream"
        if full.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif full.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif full.suffix in (".html", ".svg"):
            ctype = "text/html; charset=utf-8" if full.suffix == ".html" else "image/svg+xml"
        try:
            raw = full.read_bytes()
        except OSError:
            self.send_json({"error": "read error"}, 500)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    
    def do_GET(self):
        from urllib.parse import urlparse, parse_qs
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        target_model = qs.get("model", [""])[0]
        # 常驻管理器兜底托管 BSAI 工作台静态页（引擎全挂时也能回得来）
        if parsed.path == "/workbench":
            self._serve_web_file("index.html")
            return
        if parsed.path.startswith("/web/"):
            self._serve_web_file(parsed.path[len("/web/"):])
            return
        # 上游自动更新状态（只读）：工作台/排查用，不触发任何下载
        if parsed.path in ("/upstream", "/upstream/status"):
            self.send_json(_autoupdate_state())
            return
        # Flint -> 等 8082；DeepSeek（含 deepseek:<variant>）-> 等 8083；其余（Strata）-> 等 8080
        _tier = str(target_model or "").split(":")[0]
        if _tier == "flint":
            wait_port = FLINT_PORT
        elif _tier == "deepseek":
            wait_port = DEEPSEEK_PORT
        elif _tier == "qwen4":
            wait_port = QWEN4_PORT
        elif _tier == "qwen4s":
            wait_port = QWEN4S_PORT
        elif _tier == "basalt":
            wait_port = BASALT_PORT
        elif _tier in ("glimmer", "glimmer-nsfw"):
            wait_port = GLIMMER_PORT
        elif _tier == "hy4":
            wait_port = HY4_PORT
        elif _tier == "nemochonk":
            wait_port = NEMOCHONK_PORT
        elif _tier == "seppia":
            # 落地 8093 工作台代理（/v1 反代 8094），探针同样打 8093 的 /v1/models
            wait_port = SEPPIA_UI_PORT
        elif _tier == "ninfer":
            # 引擎自选端口，且只有 OpenAI 接口没有自带网页：探针打真实端口，落地回工作台
            wait_port = _current_engine_port() or NINFER_FALLBACK_PORT
        else:
            wait_port = STRATA_PORT
        if parsed.path == "/" or parsed.path == "/wait":
            # Waiting page: auto-redirect when target engine is ready
            # 8087 是 basalt 的代理页，引擎没起来它也回 200，
            # 所以探测要打真正的引擎端口（BASALT_ENGINE_PORT，默认 8088）
            probe_port = (BASALT_PORT + 1) if _tier == "basalt" else wait_port
            # 落地端口 = 浏览器要被送去的那一端。basalt 的 8087 代理是
            # 「引擎就绪之后」才由 strata_manager 挂上去的，只盯 8088 会抢在
            # 代理 listen 之前跳转，浏览器直接吃 ERR_CONNECTION_REFUSED，
            # 用户以为启动失败就把窗口关了。所以要求「引擎 HTTP 就绪 + 落地端口
            # TCP 能连上」两个条件都满足才跳。
            land_port = BASALT_PORT if _tier == "basalt" else 0
            check_url = f"http://127.0.0.1:{probe_port}/v1/models"
            # 破缓存：每次跳转带时间戳，确保浏览器拿到最新的 BSAI 工作台页面
            # NInfer 没有自带网页，落地要回管理器工作台（否则跳到 809x 只会看到空白）
            redirect_url = (f"http://127.0.0.1:{MANAGER_PORT}/workbench?_={int(time.time() * 1000)}"
                            if _tier == "ninfer"
                            else f"http://127.0.0.1:{wait_port}/?_={int(time.time() * 1000)}")
            html = '''<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <title>BSAI Strata - Loading</title>
  <style>
    body { background: #1a1a2e; color: white; display: flex; flex-direction: column; align-items: center; justify-content: center; height: 100vh; margin: 0; font-family: Arial, sans-serif; }
    .logo { width: 96px; height: 96px; margin-bottom: 20px; border-radius: 50%; animation: pulse 2s infinite; }
    @keyframes pulse { 0%, 100% { transform: scale(1); } 50% { transform: scale(1.1); } }
    .title { font-size: 24px; margin-bottom: 10px; }
    .sub { font-size: 16px; color: #888; }
  </style>
</head>
<body>
  <img src="/logo.png" class="logo" alt="BSAI Logo">
  <div class="title">BSAI Strata 正在加载...</div>
  <div class="sub" id="sub">首次启动需要 1-2 分钟，请耐心等待，页面会自动跳转</div>
  <script>
    let n = 0;
    const t0 = Date.now();
    async function checkReady() {
      n++;
      // 300 次 × 2 秒 ≈ 10 分钟还没起来：多半是模型包缺失/引擎报错，给条回工作台的路，别让人干等
      if (n > 300) {
        const s = document.getElementById("sub");
        s.innerHTML = '仍然没有就绪。可能是 .basalt / .strata 模型包缺失或引擎启动失败，'
          + '看插件目录下的 *-startup.log。<br><a style="color:#6ee7b7" href="http://127.0.0.1:8081/workbench">← 返回 BSAI 工作台</a>';
        return;
      }
      try {
        // 由 8081 同源转发探测，避免浏览器 no-cors 把 503 当成“已就绪”提前跳转；
        // land 非 0 时服务端会再确认落地端口真的能连上，避免跳到还没起来的端口上。
        const r = await fetch('/api/ready?port=__PORT__&land=__LAND__', {cache: 'no-store'});
        const j = await r.json();
        if (j && j.ready) {
          window.location.href = "__REDIRECT_URL__";
          return;
        }
      } catch (e) {}
      const sec = Math.round((Date.now() - t0) / 1000);
      const s = document.getElementById("sub");
      if (s) { s.textContent = '首次启动需要 1-2 分钟，请耐心等待，页面会自动跳转（已等待 ' + sec + ' 秒）'; }
      setTimeout(checkReady, 2000);
    }
    checkReady();
  </script>
</body>
</html>'''
            html = (html.replace("__PORT__", str(probe_port))
                        .replace("__LAND__", str(land_port))
                        .replace("__REDIRECT_URL__", redirect_url))
            self.send_html(html)
        elif self.path == "/logo.png":
            # BSAI logo：按「control 目录 → 插件根 bsai-patches → 插件根 web」多候选回退，
            # 不再依赖某一层固定目录（换机 / 只拷源码态 Strata/ 时也不会裂图）。
            logo_path = _find_brand_logo()
            if logo_path is not None:
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.end_headers()
                with open(logo_path, "rb") as f:
                    self.wfile.write(f.read())
            else:
                self.send_response(404)
                self.end_headers()
        elif parsed.path == "/api/ready":
            try:
                port = int(qs.get("port", ["0"])[0])
            except ValueError:
                port = 0
            try:
                land = int(qs.get("land", ["0"])[0])
            except ValueError:
                land = 0
            if port <= 0:
                # port=0 表示「问管理器要当前档真正在听的端口」：NInfer 是引擎自选端口，
                # 前端在切换那一刻还不知道它会挑到哪一个，只能由管理器现答。
                port = _current_engine_port()
            if port <= 0:
                self.send_json({"ready": False, "error": "bad port"}, 400)
                return
            ready = engine_ready(port)
            # land>0：还要确认浏览器即将跳过去的那个端口真的在 listen，
            # 否则等待页会在 basalt 的 8087 代理还没挂上时提前跳转 → 浏览器报
            # ERR_CONNECTION_REFUSED。
            land_ok = port_listening(land) if (ready and land > 0) else None
            if land_ok is not None:
                ready = bool(ready and land_ok)
            self.send_json({"port": port, "land": land, "land_ok": land_ok, "ready": ready})
        elif self.path == "/api/models":
            # 前端靠这里的 models + 每个档的 label/ready 渲染下拉；
            # deepseek_variants 单独给一份，方便排查 pack 是否建好。
            self.send_json({
                "current": current_model,
                "models": all_models(),
                "deepseek_variants": deepseek_variants(),
            })
        elif self.path == "/api/current":
            self.send_json({"current": current_model,
                            "port": _current_engine_port(),
                            "switching": _SWITCH_TARGET["model"],
                            "switch_error": _SWITCH_ERROR.get("msg"),
                            "switch_error_model": _SWITCH_ERROR.get("model")})
        elif parsed.path == "/health":
            # 停留在 8081 工作台的页面也要拿到当前引擎的模型名与视觉能力：
            # NInfer 的 /health 里没有这两样（在 /v1/models），这里合成一份统一的。
            self._engine_health()
        elif parsed.path == "/metrics":
            # 工作台状态灯每秒拉 /metrics；NInfer 引擎给的是 Prometheus 文本，
            # 管理器没有这个路由时页面会误报 "Server not reachable"。
            self._engine_metrics()
        elif parsed.path.startswith("/v1/"):
            # 工作台页面里的相对路径请求（v1/chat/completions、v1/models…）代给当前引擎
            self._proxy_engine("GET", self.path)
        elif parsed.path == "/api/websearch":
            q = (qs.get("q", [""])[0] or "").strip()
            if not q:
                self.send_json({"error": "缺少 q 参数", "results": []}, 400)
                return
            try:
                self.send_json({"query": q, "results": bing_search(q, 6)})
            except Exception as e:
                print(f"[BSAI Manager] websearch 失败: {e}")
                self.send_json({"query": q, "results": [], "error": str(e)})
        else:
            self.send_json({"error": "Not found"}, 404)
    
    def _handle_transcribe(self, parsed):
        """POST /api/transcribe?name=clip.mp3，请求体就是音频原始字节。

        浏览器不能把本地路径交给服务端，所以直接上传字节；落盘到临时目录、
        本地 ASR 出文字、删临时文件，返回 {"ok": true, "text": ...}。
        """
        import tempfile
        import uuid
        from urllib.parse import parse_qs
        qs = parse_qs(parsed.query)
        name = (qs.get("name") or ["audio"])[0]
        ext = os.path.splitext(str(name))[1].lower()
        if ext not in (".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".wma", ".webm", ".mp4", ".opus"):
            ext = ".wav"
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            self.send_json({"ok": False, "error": "empty body"}, 400)
            return
        if n > ASR_MAX_BYTES:
            self.send_json({"ok": False, "error": f"audio too large: {n} bytes"}, 413)
            return
        tmpdir = os.path.join(tempfile.gettempdir(), "bsai-asr")
        os.makedirs(tmpdir, exist_ok=True)
        path = os.path.join(tmpdir, uuid.uuid4().hex + ext)
        try:
            with open(path, "wb") as f:
                left = n
                while left > 0:
                    chunk = self.rfile.read(min(1 << 20, left))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
            print(f"[BSAI Manager] ASR {name} ({n/1048576:.1f} MB) ...")
            t = time.time()
            res = transcribe_audio(path)
            print(f"[BSAI Manager] ASR -> {res.get('ok')} {round(time.time()-t,1)}s "
                  f"{res.get('engine') or res.get('error')}")
            res["name"] = name
            self.send_json(res)
        except Exception as e:
            self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def do_POST(self):
        from urllib.parse import urlparse
        parsed = urlparse(self.path)
        if parsed.path.startswith("/v1/"):
            # 聊天/续写/视觉请求：整包转给当前引擎（含 SSE 流式）
            n = int(self.headers.get("Content-Length") or 0)
            self._proxy_engine("POST", self.path, self.rfile.read(n) if n > 0 else None)
            return
        if parsed.path == "/api/transcribe":
            self._handle_transcribe(parsed)
            return
        if self.path == "/api/switch":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            data = json.loads(body)
            model = data.get("model")
            # 前端/脚本常把 Q2_0 写成 q2_0；DeepSeek 变体也按大小写/空格归一化
            model = _resolve_model_name(model)
            # 同一时刻只放一个切换进 start_strata：否则后一次的清理发生在前一次引擎还没起来之前，
            # 前一次随后把引擎起出来就成了孤儿（占满内存，当前档一问就 RAM critical）。
            if not _SWITCH_LOCK.acquire(blocking=False):
                self.send_json({"error": "另一次切换正在进行（引擎正在启动或停止），等它完成后重试。",
                                "busy": True, "current": current_model}, 409)
                return
            _SWITCH_TARGET["model"] = model
            _SWITCH_ERROR.update({"model": None, "msg": None})
            try:
                def _run():
                    try:
                        start_strata(model)
                    except Exception as e:
                        _SWITCH_ERROR.update({"model": model, "msg": str(e)})
                        print(f"[BSAI Manager] switch -> {model} failed: {e}")
                    finally:
                        _SWITCH_TARGET["model"] = None
                        _SWITCH_LOCK.release()
                # Start in background thread
                threading.Thread(target=_run, daemon=True).start()
                self.send_json({"status": "switching", "model": model})
            except Exception as e:
                _SWITCH_TARGET["model"] = None
                _SWITCH_LOCK.release()
                self.send_json({"error": str(e)}, 500)
        else:
            self.send_json({"error": "Not found"}, 404)
    
    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
    
    def log_message(self, format, *args):
        # Suppress logs
        pass


# ---------------------------------------------------------------- 上游自动更新（Strata 有新版就自动跟上）
# 口径：只做「下载 → 解包 → 打 BSAI 补丁 → 重绑 run config → 校验」，
#   绝不启动、绝不重启、绝不杀任何进程；引擎按版本并存目录，新版本解到新目录，
#   正在跑的引擎/渲染进程完全不受影响（新引擎与角色映射都在下一次启动才生效）。
# 总开关与间隔都由本文件默认值 + 环境变量提供，不依赖任何外部启动脚本。
_UPSTREAM_AUTOUPDATE_ENABLED = str(os.environ.get("BSAI_STRATA_AUTOUPDATE", "1") or "1").strip().lower() \
    not in ("0", "false", "no", "off")
try:
    _UPSTREAM_AUTOUPDATE_HOURS = max(1.0, float(os.environ.get("BSAI_STRATA_AUTOUPDATE_HOURS") or 6))
except (TypeError, ValueError):
    _UPSTREAM_AUTOUPDATE_HOURS = 6.0
try:
    _UPSTREAM_AUTOUPDATE_DELAY = max(10.0, float(os.environ.get("BSAI_STRATA_AUTOUPDATE_DELAY") or 120))
except (TypeError, ValueError):
    _UPSTREAM_AUTOUPDATE_DELAY = 120.0


def _plugin_root() -> Path:
    """插件根（管理器从 Strata\\ 里跑时就是上一级）。"""
    p = Path(__file__).resolve().parent
    return p.parent if p.name.lower() == "strata" else p


def _autoupdate_tool() -> Path:
    return _plugin_root() / "tools" / "upstream_autoupdate.py"


def _autoupdate_state() -> dict:
    """给工作台/排查用的只读状态：上次跑的结果 + 当前 feed 口径。"""
    out = {"enabled": _UPSTREAM_AUTOUPDATE_ENABLED,
           "hours": _UPSTREAM_AUTOUPDATE_HOURS,
           "tool": str(_autoupdate_tool()),
           "tool_ok": _autoupdate_tool().is_file(),
           "last": None,
           "state": None}
    try:
        out["last"] = json.loads((_plugin_root() / "_logs" / "upstream_autoupdate_last.json")
                                 .read_text(encoding="utf-8"))
    except Exception:                      # noqa: BLE001 - 还没跑过
        pass
    try:
        st = json.loads((_plugin_root() / "tools" / "upstream_state.json").read_text(encoding="utf-8"))
        out["state"] = {"checked_at": st.get("checked_at"),
                        "feed_app": (st.get("feed") or {}).get("app"),
                        "verify_ok": (st.get("verify") or {}).get("ok"),
                        "roles": st.get("roles")}
    except Exception:                      # noqa: BLE001
        pass
    return out


def _autoupdate_python() -> str:
    """跑自动更新脚本用的解释器。

    管理器若被打成 exe（PyInstaller，见 启动BSAI_Strata服务.spec），sys.executable 指向
    管理器本体，拿它去跑脚本等于再起一个管理器 —— 必须换成整合包自带 python。
    """
    if not getattr(sys, "frozen", False):
        return sys.executable
    kano_root = _plugin_root().parent.parent.parent
    for cand in (kano_root / "python" / "python.exe",
                 kano_root / "python_embeded" / "python.exe"):
        if cand.is_file():
            return str(cand)
    return ""


def _upstream_autoupdate_once() -> None:
    tool = _autoupdate_tool()
    if not tool.is_file():
        print("[BSAI Manager] 自动更新: 缺 tools\\upstream_autoupdate.py，跳过")
        return
    py = _autoupdate_python()
    if not py:
        print("[BSAI Manager] 自动更新: 打包态下找不到整合包 python，本轮跳过（避免重复拉管理器）")
        return
    flags = 0x08000000 if os.name == "nt" else 0     # CREATE_NO_WINDOW：别再弹一个黑窗
    try:
        proc = subprocess.run([py, str(tool), "run", "--quiet"],
                              cwd=str(_plugin_root()), capture_output=True, text=True,
                              timeout=6 * 3600, creationflags=flags)
    except Exception as e:                 # noqa: BLE001 - 自动任务不许把管理器带崩
        print(f"[BSAI Manager] 自动更新失败: {type(e).__name__}: {e}")
        return
    tail = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()][-6:]
    for ln in tail:
        print("[BSAI Manager] " + ln)
    if proc.returncode != 0:
        print(f"[BSAI Manager] 自动更新退出码 {proc.returncode}")
        for ln in (proc.stderr or "").splitlines()[-4:]:
            print("[BSAI Manager]   " + ln)


def _start_upstream_autoupdate() -> None:
    """后台线程：启动后延迟一轮，之后按间隔检查 feed，有新版就装上（不停任何服务）。"""
    if not _UPSTREAM_AUTOUPDATE_ENABLED:
        print("[BSAI Manager] 自动更新: BSAI_STRATA_AUTOUPDATE=0，已关闭")
        return
    if not _autoupdate_tool().is_file():
        print("[BSAI Manager] 自动更新: 缺 tools\\upstream_autoupdate.py，跳过")
        return

    def _loop():
        time.sleep(_UPSTREAM_AUTOUPDATE_DELAY)
        while True:
            try:
                _upstream_autoupdate_once()
            except Exception as e:         # noqa: BLE001
                print(f"[BSAI Manager] 自动更新异常: {type(e).__name__}: {e}")
            time.sleep(_UPSTREAM_AUTOUPDATE_HOURS * 3600)

    print(f"[BSAI Manager] 自动更新: 已开（每 {_UPSTREAM_AUTOUPDATE_HOURS:g} 小时查一次，"
          f"{_UPSTREAM_AUTOUPDATE_DELAY:g}s 后首查；只装不停服务）")
    threading.Thread(target=_loop, daemon=True, name="upstream-autoupdate").start()


def main():
    global current_model

    # Get initial model from command line
    initial_model = sys.argv[1] if len(sys.argv) > 1 else "IQ3_XXS"

    # 五个 .bat 与 ComfyUI 节点都从这里进：先按本机显卡把引擎/配置摆对，再谈启动
    _env_bootstrap_for(initial_model)
    restore_ui_patches()
    # 引擎包放对位置后就不用再手工 bind：配置里指向不存在引擎的 exe 在开机时自愈
    repair_engine_bind()

    print(f"[BSAI Manager] Starting with model: {initial_model}")
    print(f"[BSAI Manager] 管理器文件: {_manager_fingerprint()}")
    _missing = _missing_capabilities()
    print(f"[BSAI Manager] 能力自检: "
          + (f"缺 {', '.join(_missing)} —— 旧版管理器，先跑 bsai-patches\\apply-patches.ps1"
             if _missing else "basalt/qwen4s/deepseek/switch-lock/orphan-reap 全在"))
    print(f"[BSAI Manager] 认识档位: {', '.join(sorted(all_models()))}")
    print(f"[BSAI Manager] 整合包根: {_integration_root()}")
    print(f"[BSAI Manager] Waiting page: http://127.0.0.1:{MANAGER_PORT}/")
    print(f"[BSAI Manager] Web UI will open automatically when ready")
    
    # Start HTTP manager server first (so waiting page is available)
    # 线程化：联网搜索最长 8 秒，不能把模型切换 / 状态轮询一起堵住
    # 先清理占用管理器端口的残留/孤儿进程，否则重启时绑定会报 WinError 10048。
    free_port(MANAGER_PORT)
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", MANAGER_PORT), ManagerHandler)
    httpd.daemon_threads = True
    httpd.allow_reuse_address = True
    manager_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    manager_thread.start()

    # 上游自动更新（Strata 出新版就装上；只装不停服务，下一轮启动吃到新引擎/新工作台）
    _start_upstream_autoupdate()
    
    # Open waiting page immediately（带目标模型参数：Flint 会跳 8082，Strata 跳 8080）
    # BSAI：画布启动器只想要 8089 的画布页，不要多弹一个 8081 的 /wait 标签页。
    #   BSAI_SUPPRESS_UI_OPEN=1 → 完全不弹（由中转页/启动器负责落点）
    #   BSAI_UI_URL 有值        → 改弹这个地址（例如 http://127.0.0.1:8089/?page=canvas）
    import webbrowser
    _suppress = str(os.environ.get("BSAI_SUPPRESS_UI_OPEN", "") or "").strip().lower() in ("1", "true", "yes", "on")
    _ui_url = str(os.environ.get("BSAI_UI_URL", "") or "").strip()
    if _suppress:
        print("[BSAI Manager] BSAI_SUPPRESS_UI_OPEN=1: skip opening the /wait page")
    else:
        webbrowser.open(_ui_url or f"http://127.0.0.1:{MANAGER_PORT}/wait?model={initial_model}")
    # Start Strata engine in background
    threading.Thread(target=start_strata, args=(initial_model,), daemon=True).start()
    
    print(f"[BSAI Manager] Ready! Waiting for engine to load...")
    
    # Keep main thread alive
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        httpd.shutdown()


if __name__ == "__main__":
    main()
