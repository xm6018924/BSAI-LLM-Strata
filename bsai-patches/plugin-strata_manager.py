"""BSAI-LLM-Strata: local Strata (Qwen3.8-Flash-Next 125B MoE) integration for ComfyUI.

Exposes:
  - StrataManager: process lifecycle + health probe (auto-detect running Strata at 127.0.0.1:8080)
  - BSAI_LLM_Call: chat completion node
  - BSAI_LLM_VisionDescribe: image -> text (uses mmproj)
  - BSAI_LLM_PromptEnhance: prompt enhancement
  - Web routes: /bsai/strata/health, /bsai/strata/config
"""
import os
import re
import sys
import json
import time
import shutil
import socket as _socket
import http.client as _http_client
import subprocess
import urllib.request
import urllib.error
from urllib.parse import urlparse as _urlparse
import threading

import folder_paths


# ---------------------------------------------------------------------------
# Blocking-socket HTTP helper (avoids WinError 10035 under Python 3.14 asyncio)
# ---------------------------------------------------------------------------
def _blocking_get_json(url, timeout=5.0, headers=None):
    """GET a JSON URL using an explicit blocking socket (bypasses urllib)."""
    p = _urlparse(url)
    host, port = p.hostname, p.port or 80
    s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.setblocking(True)
    s.connect((host, port))
    try:
        conn = _http_client.HTTPConnection(host, port, timeout=timeout)
        conn.sock = s
        h = {"Accept": "application/json"}
        if headers:
            h.update(headers)
        conn.request("GET", p.path or "/", headers=h)
        r = conn.getresponse()
        body = r.read().decode("utf-8", "replace")
        return r.status, body
    finally:
        try:
            s.close()
        except Exception:
            pass


def _blocking_post_json(url, body_bytes, timeout=60.0, headers=None):
    """POST JSON using an explicit blocking socket."""
    p = _urlparse(url)
    host, port = p.hostname, p.port or 80
    s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.setblocking(True)
    s.connect((host, port))
    try:
        conn = _http_client.HTTPConnection(host, port, timeout=timeout)
        conn.sock = s
        h = {"Content-Type": "application/json", "Content-Length": str(len(body_bytes))}
        if headers:
            h.update(headers)
        conn.request("POST", p.path or "/", body=body_bytes, headers=h)
        r = conn.getresponse()
        body = r.read().decode("utf-8", "replace")
        return r.status, body
    finally:
        try:
            s.close()
        except Exception:
            pass

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
def _env_guard(shape: str) -> tuple[bool, str]:
    """起引擎前的最后一道换机自愈：本机缺引擎 / 算力或驱动不匹配时，先补再起。

    只在引擎真的不可用时才走网络（正常机器是几次本地文件读，几十毫秒），
    失败也只返回 (False, 原因)，绝不改写调用方传入的档位/采样参数。
    `BSAI_STRATA_AUTOHEAL_DOWNLOAD=0` 可以关掉这里的自动下载（只报原因）。
    """
    try:
        try:
            from .bsai_env_bootstrap import ensure_for       # 插件内正常路径
        except Exception:                                    # 被 importlib 单独加载时
            import importlib.util as _ilu
            import pathlib as _pl

            _p = _pl.Path(__file__).resolve().parent / "bsai_env_bootstrap.py"
            _spec = _ilu.spec_from_file_location("bsai_env_bootstrap", _p)
            _mod = _ilu.module_from_spec(_spec)
            _spec.loader.exec_module(_mod)
            ensure_for = _mod.ensure_for
        return ensure_for(shape)
    except Exception as _e:                                  # noqa: BLE001
        return True, f"env-guard 跳过: {_e}"


DEFAULT_STRATA_HOST = "127.0.0.1"
DEFAULT_STRATA_PORT = 8080
DEFAULT_STRATA_BASE_URL = f"http://{DEFAULT_STRATA_HOST}:{DEFAULT_STRATA_PORT}/v1"
DEFAULT_STRATA_MODEL = "qwen3.8-flash-next"

# Upstream engine source: the official repository only, pinned to the v0.2.20 release
# commit. The checkout is verified against STRATA_REPO_PIN, and any artifact the pinned
# setup pulls down is checked against a pinned hash before it is used.
STRATA_REPO_URL = "https://github.com/Niko1221/Strata.git"
STRATA_REPO_PIN = "a34979fc94f3d126b9bb8210f4ad311345688b52"   # upstream tag v0.2.20
STRATA_RELEASE_TAG = "v0.2.20"
STRATA_RELEASE_BASE = (
    "https://github.com/Niko1221/Strata/releases/download/" + STRATA_RELEASE_TAG + "/"
)
STRATA_SUMS_URL = STRATA_RELEASE_BASE + "SHA256SUMS.txt"

# Hashes for the bootstrap package the pinned upstream setup downloads, taken from
# releases/download/v0.2.20/install-manifest.txt (one entry per platform).
_PINNED_ARTIFACT_SHA256 = {
    "strata-control-0.1.66-windows-x86_64.zip":
        "2130761067a1c83a6066027866d1dde087402a820859e4008b113a3e5f758122",
    "strata-control-0.1.66-linux-x86_64.tar.gz":
        "5bd662d293ab4dc8b71156daafbb42995bddbb765dbeac48c5fd74165dfb2d0d",
    "strata-control-0.1.66-linux-aarch64.tar.gz":
        "4d53d7cf560373b277762f15b0119ce53eeec08fcf628fce0c2a8ffc6aa23ff4",
    "strata-control-0.1.66-macos-arm64.tar.gz":
        "ca350cd719e9d3ab14317273b55107342abaa8dcac451380b35e4b7bd5f9a047",
}

# Where the user may have cloned https://github.com/Niko1221/Strata
# Priority 0: the bundled copy shipped with this plugin (one-stop install).
_PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
_STRATA_SEARCH_PATHS = [
    os.path.join(_PLUGIN_DIR, "Strata"),  # bundled runtime（随插件走，相对路径）
    # 整合包根下的 Strata（相对定位，随目录整体搬迁仍有效）
    os.path.join(_PLUGIN_DIR, "..", "..", "..", "..", "Strata"),
    os.path.join(_PLUGIN_DIR, "..", "..", "..", "..", "BSAI", "Strata"),
    os.path.expanduser(r"~\Strata"),
    os.path.expanduser(r"~\ProgramMine\Strata"),
]

# Where the model GGUFs live (already on disk per user)
STRATA_MODEL_DIR = os.path.join(folder_paths.models_dir, "LLM", "Qwen3.8-Flash-Next")
# Pre-converted Strata runtime data (packs, tokenizer, MTP) — lives in model dir
# 路径：ComfyUI/models/LLM/Qwen3.8-Flash-Next/Strata-data/
STRATA_DATA_DIR = os.path.join(STRATA_MODEL_DIR, "Strata-data")

# Map quant names → run-*.bat filenames (must match files on disk)
QUANT_OPTIONS = {
    "Auto (auto)":             None,  # resolved by detect_best_quant()
    "Q2_0 (fastest)":          "run-q2_0.bat",
    "IQ2_XS (better)":         "run-iq2_xs.bat",
    "IQ3_XXS (good)":          "run-iq3_xxs.bat",
    "IQ3_S (best quality)":    "run-iq3_s.bat",
}
DEFAULT_QUANT_LABEL = "Auto (auto)"

# Earlier builds and saved workflows persisted the old Chinese quant labels.
# They are only mapped onto the current English labels on read; nothing new writes them.
_LEGACY_QUANT_LABELS = {
    "Auto (自动适配)": "Auto (auto)",
    "Q2_0 (最快 / fastest)": "Q2_0 (fastest)",
    "IQ2_XS (略好 / better)": "IQ2_XS (better)",
    "IQ3_XXS (更好 / good)": "IQ3_XXS (good)",
    "IQ3_S (最好 / best quality)": "IQ3_S (best quality)",
}


def normalize_quant_label(label):
    """Accepted value guard: map a legacy (Chinese) quant label to the English one."""
    if not isinstance(label, str):
        return label
    return _LEGACY_QUANT_LABELS.get(label, label)


# Hardware tiers for auto-select: (min_vram_gb, min_ram_gb, label)
_QUANT_TIERS = [
    (32, 64, "IQ3_S (best quality)"),
    (24, 48, "IQ3_XXS (good)"),
    (16, 40, "IQ2_XS (better)"),
    (0,  0,  "Q2_0 (fastest)"),  # always fits
]

# Global preferred-quant state file
_PREF_QUANT_FILE = os.path.join(_PLUGIN_DIR, ".preferred_quant.txt")


# ---------------------------------------------------------------------------
# StrataManager
# ---------------------------------------------------------------------------
def _bsai_engine_dir(base):
    """按 BSAI-llama.cpp 的 engine-selection.json 返回选中的 llama.cpp 引擎目录。

    BSAI-llama.cpp 会按“显卡算力 + 驱动版本”在 CUDA 13 与 CUDA 12.4 两套构建之间
    选择，并把结果写进 engine-selection.json。这里读取它，避免 Strata 侧在不同代次
    显卡上写死同一个构建（30 系 / 20 系老驱动机器需要 CUDA 12.4 构建）。
    """
    import json as _json
    sel = os.path.join(base, "engine-selection.json")
    if not os.path.isfile(sel):
        return base
    try:
        with open(sel, "r", encoding="utf-8") as f:
            data = _json.load(f)
        rel = str(data.get("selected") or ".")
    except Exception:
        return base
    if rel in (".", "", "None", "none"):
        return base
    cand = os.path.join(base, rel)
    if os.path.isfile(os.path.join(cand, "llama-server.exe")):
        return cand
    return base


# ---------------------------------------------------------------------------
# serve/web 静态白名单自愈（工作台 logo / favicon 一直 404 的根因）
# ---------------------------------------------------------------------------
# 上游 control 的 /web/ 静态路由只放行 .css/.js/.svg：
#     if path.startswith("/web/"):
#         types = {".css": ..., ".js": ..., ".svg": "image/svg+xml"}
# 而工作台 index.html 引用的是 web/bsai-logo.png（favicon 也是它），于是图片一律
# 404，浏览器只剩 alt 文字 —— 看起来就是"BSAI 的 logo 不显示"。
# 这里给每个 control 打一个幂等标记补丁，只往 types 字典补 .png/.jpg/.jpeg/.woff2，
# 别的一行不动（server.py 是上游代码，整文件覆盖会把新版 control 冻结成旧代码）。
_WEB_TYPES_MARKER = "# BSAI: web asset types (logo/favicon)"
_WEB_TYPES_RE = re.compile(r'^([ \t]*)types[ \t]*=[ \t]*\{([^{}]*)\}', re.M)
_WEB_SECTION = 'path.startswith("/web/")'


def _heal_serve_web_types(verbose=True):
    r"""给 <插件>\Strata*\serve\server.py 的 /web/ 白名单补图片类型（幂等）。

    返回本次实际改写的 control 目录名列表。只碰紧跟 /web/ 分支的那个 types 字典。
    """
    changed = []
    try:
        names = sorted(os.listdir(_PLUGIN_DIR))
    except OSError:
        return changed
    for name in names:
        if not name.startswith("Strata") or name.endswith("_backup"):
            continue
        server_py = os.path.join(_PLUGIN_DIR, name, "serve", "server.py")
        if not os.path.isfile(server_py):
            continue
        try:
            with open(server_py, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        pos = text.find(_WEB_SECTION)
        if pos < 0:
            continue
        m = _WEB_TYPES_RE.search(text, pos)
        if not m or m.start() - pos > 400:      # 只认紧跟 /web/ 分支的那个字典
            continue
        body = m.group(2)
        if '".css"' not in body or '".svg"' not in body:
            continue
        if _WEB_TYPES_MARKER in text or '".png"' in body:
            continue                            # 已打补丁，或本来就放行 png
        ind = m.group(1)
        pad = " " * (len(ind) + len("types = {"))
        head = (ind + 'types = {".css": "text/css; charset=utf-8", '
                     '".js": "text/javascript; charset=utf-8",')
        mid = pad + '".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",'
        tail = pad + '".jpeg": "image/jpeg", ".woff2": "font/woff2"}   ' + _WEB_TYPES_MARKER
        new = head + "\n" + mid + "\n" + tail
        try:
            bak = server_py + ".bak_before_web_types"
            if not os.path.exists(bak):
                with open(bak, "w", encoding="utf-8") as fh:
                    fh.write(text)
            with open(server_py, "w", encoding="utf-8") as fh:
                fh.write(text[:m.start()] + new + text[m.end():])
        except OSError:
            continue
        changed.append(name)
    if changed and verbose:
        print("[BSAI-LLM-Strata] serve/web 白名单自愈: 已给 " + ", ".join(changed)
              + " 的 /web/ 补上 png/jpg/jpeg/woff2（重启该档 control 后生效）")
    return changed


# 插件加载即执行：pull 到新代码 + 重启 ComfyUI 就把 logo 修好，不需要额外命令。
try:
    _heal_serve_web_types()
except Exception as _e:                          # 自愈失败不影响插件其余功能
    print(f"[BSAI-LLM-Strata] serve/web 白名单自愈跳过: {type(_e).__name__}: {_e}")


class StrataManager:
    """Lightweight manager: probe health, optionally spawn Strata if a
    run-<quant>.bat script is found. We do NOT auto-spawn by default because
    loading a 125B MoE takes 1-3 minutes and locks VRAM/RAM."""

    _lock = threading.Lock()
    _proc = None
    _detected_install = None

    # ---------- quant preference ----------
    @staticmethod
    def detect_best_quant():
        """Auto-detect the best fitting quant based on VRAM and RAM.

        Returns a quant label string from QUANT_OPTIONS.
        """
        vram_gb = 0.0
        ram_gb = 0.0
        # VRAM via nvidia-smi
        try:
            import subprocess as _sp
            out = _sp.run(
                ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5,
            )
            lines = [l.strip() for l in out.stdout.strip().splitlines() if l.strip()]
            if lines:
                vram_gb = float(lines[0]) / 1024.0  # MiB → GiB
        except Exception:
            pass
        # RAM via psutil (falls back to os if psutil missing)
        try:
            import psutil
            ram_gb = psutil.virtual_memory().total / (1024 ** 3)
        except Exception:
            try:
                import ctypes
                class MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullExtendedVirtual", ctypes.c_ulonglong),
                    ]
                stat = MEMORYSTATUSEX()
                stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
                ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
                ram_gb = stat.ullTotalPhys / (1024 ** 3)
            except Exception:
                ram_gb = 32.0  # conservative default

        for min_vram, min_ram, label in _QUANT_TIERS:
            if vram_gb >= min_vram and ram_gb >= min_ram:
                print(f"[BSAI-LLM-Strata] Auto-select: VRAM={vram_gb:.1f}GB RAM={ram_gb:.1f}GB → {label}")
                return label
        return "Q2_0 (fastest)"

    @classmethod
    def get_preferred_quant(cls):
        """Read the user's preferred quant label (defaults to Auto)."""
        try:
            with open(_PREF_QUANT_FILE, "r", encoding="utf-8") as f:
                label = normalize_quant_label(f.read().strip())
            if label in QUANT_OPTIONS:
                return label
        except Exception:
            pass
        return DEFAULT_QUANT_LABEL

    @classmethod
    def set_preferred_quant(cls, label):
        """Persist the preferred quant label."""
        label = normalize_quant_label(label)
        if label not in QUANT_OPTIONS:
            return False
        try:
            with open(_PREF_QUANT_FILE, "w", encoding="utf-8") as f:
                f.write(label)
            return True
        except Exception:
            return False

    @classmethod
    def _bat_for_quant(cls, label):
        """Resolve a quant label to a full run-*.bat path. 'Auto' is resolved."""
        label = normalize_quant_label(label)
        if label == "Auto (auto)":
            label = cls.detect_best_quant()
        if label not in QUANT_OPTIONS:
            return None
        install = cls.find_install()
        if not install:
            return None
        bat_name = QUANT_OPTIONS.get(label)
        if not bat_name:
            return None
        path = os.path.join(install, bat_name)
        return path if os.path.exists(path) else None

    # ---------- discovery ----------
    @classmethod
    def ensure_strata_installed(cls):
        """Install the engine source into the plugin's Strata/ folder from the official
        repository at the pinned commit, verified after checkout.

        Only an explicit install action inside this plugin's own setup routine calls this
        (the `setup` helper / START-HERE.bat run by the user outside the server); no web
        route and no plugin load touches the network. Returns the path or None."""
        target = os.path.join(_PLUGIN_DIR, "Strata")
        # Already there? Only a copy that matches the pin may be used.
        if os.path.isdir(target) and os.path.exists(os.path.join(target, "setup.py")):
            ok_pin, msg_pin = cls._verify_install_pin(target)
            if not ok_pin:
                print(f"[BSAI-LLM-Strata] Refusing the existing Strata copy: {msg_pin}")
                return None
            # Apply BSAI custom patches (video analysis, UI improvements, etc.)
            cls.apply_bsai_patches(target)
            return target
        try:
            os.makedirs(target, exist_ok=True)
            print(f"[BSAI-LLM-Strata] Installing Strata source at the pinned commit {STRATA_REPO_PIN[:8]} …")
            subprocess.run(
                ["git", "clone", "--no-checkout", "--filter=blob:none", STRATA_REPO_URL, target],
                check=True, timeout=600,
            )
            subprocess.run(
                ["git", "-C", target, "fetch", "--depth", "1", "origin", STRATA_REPO_PIN],
                check=True, timeout=600,
            )
            subprocess.run(
                ["git", "-C", target, "checkout", "--detach", STRATA_REPO_PIN],
                check=True, timeout=180,
            )
            head = subprocess.run(
                ["git", "-C", target, "rev-parse", "HEAD"],
                capture_output=True, text=True, timeout=60,
            ).stdout.strip()
            if head != STRATA_REPO_PIN:
                raise RuntimeError(f"checked-out commit {head} does not match the pin {STRATA_REPO_PIN}")
            print(f"[BSAI-LLM-Strata] Strata source verified at {head[:8]}.")
            cls._write_pin_marker(target)
            cls.apply_bsai_patches(target)
            return target
        except Exception as e:
            print(f"[BSAI-LLM-Strata] Strata source install failed: {e}")
            shutil.rmtree(target, ignore_errors=True)
            return None

    @staticmethod
    def apply_bsai_patches(strata_dir):
        """Apply BSAI custom patches to Strata submodule (video analysis, UI improvements, etc.)"""
        patches_dir = os.path.join(_PLUGIN_DIR, "bsai-patches")
        if not os.path.isdir(patches_dir):
            return
        # Patch file mapping: (source_patch_file, target_relative_path)
        patches = [
            ("serve-web-app.js", os.path.join("serve", "web", "app.js")),
            ("serve-web-index.html", os.path.join("serve", "web", "index.html")),
            ("serve-web-bsai-logo.png", os.path.join("serve", "web", "bsai-logo.png")),
            ("serve-server.py", os.path.join("serve", "server.py")),
            ("serve-ds-pictures.py", os.path.join("serve", "ds_pictures.py")),
            ("serve-bsai-model-manager.py", "bsai_model_manager.py"),
        ]
        applied = 0
        for patch_name, target_rel in patches:
            patch_path = os.path.join(patches_dir, patch_name)
            target_path = os.path.join(strata_dir, target_rel)
            if not os.path.exists(patch_path):
                continue
            try:
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                shutil.copy2(patch_path, target_path)
                applied += 1
            except Exception as e:
                print(f"[BSAI-LLM-Strata] 应用补丁 {patch_name} 失败: {e}")
        if applied > 0:
            print(f"[BSAI-LLM-Strata] 已应用 {applied} 个 BSAI 自定义补丁。")
        # run json（DeepSeek 各档的 run config）：同样只补缺失。这些 json 里带着
        # --vision on / --experts 4 / --reserve-mib 这类档位语义，缺了面板档位就退化成
        # setup.py 的官方默认参数。用户改过的现有 json 一律不动。
        run_json_dir = os.path.join(patches_dir, "run-json")
        if os.path.isdir(run_json_dir):
            restored = 0
            for name in sorted(os.listdir(run_json_dir)):
                if not name.lower().endswith(".json"):
                    continue
                src = os.path.join(run_json_dir, name)
                dst = os.path.join(strata_dir, name)
                if os.path.exists(dst) or not os.path.isfile(src):
                    continue
                try:
                    shutil.copy2(src, dst)
                    restored += 1
                except Exception as e:
                    print(f"[BSAI-LLM-Strata] run json 补回失败 {name}: {e}")
            if restored:
                print(f"[BSAI-LLM-Strata] 已补回 {restored} 份 run json（缺失的档位配置）。")
            # 已有的 run json 不覆盖，但 --reserve-mib 低于 3072 的必须提到 3072：
            # 1536 在这台 24 GB 卡 + ComfyUI 常驻 2.3 GB 时只剩 ~800 MiB 空闲，
            # prefill 的临时 buffer 分配失败会让 router 的 gate 输入变 NaN（"the model's
            # numbers went non-finite"），单图/纯文本请求都会整单失败。3072 留 ~1.9 GB，
            # 实测文本 624 token、单图 529 token、三帧拼图 1397 token 全部正常。
            _raised = 0
            for name in sorted(os.listdir(run_json_dir)):
                if not name.lower().endswith(".json"):
                    continue
                dst = os.path.join(strata_dir, name)
                if not os.path.isfile(dst):
                    continue
                try:
                    with open(dst, "r", encoding="utf-8") as f:
                        cfg = json.load(f)
                    changed = False
                    for key in ("args", "args_written"):
                        a = cfg.get(key) or []
                        if "--reserve-mib" in a:
                            i = a.index("--reserve-mib")
                            if i + 1 < len(a):
                                try:
                                    if int(a[i + 1]) < 3072:
                                        a[i + 1] = "3072"
                                        changed = True
                                except (TypeError, ValueError):
                                    pass
                    if changed:
                        shutil.copy2(dst, dst + ".bak_reserve")
                        with open(dst, "w", encoding="utf-8") as f:
                            json.dump(cfg, f, ensure_ascii=False, indent=2)
                        _raised += 1
                except Exception as e:
                    print(f"[BSAI-LLM-Strata] run json reserve-mib 提升失败 {name}: {e}")
            if _raised:
                print(f"[BSAI-LLM-Strata] 已把 {_raised} 份 run json 的 --reserve-mib 提到 3072（防 router NaN）。")
            # DS4_STREAM=1（单 GPU 解码走 PCIe 流式）+ exp4-stream 档显式 --dspark on。
            # 实测（5090 Laptop 24 GB / 63.5 GB RAM / 权重在 0.4 GB/s 外置盘）：
            #   关流式 70.45 s / 25 tok -> 流式 22.46 s -> 流式+DSpark 11.4-12.7 s（约 5.3 倍）。
            # --dspark auto 在本机自判不加载（验证轮要读 3.3 倍字节，盘速撑不住），
            # 只有显式 on 才真正加载；代价是显存专家从 1045 降到 593，靠流式补回来。
            # RAM store 随之从 21.3 GB 升到 26-33 GB，启动后前 2-3 个请求是预热期。
            _stream_fixed = 0
            for name in sorted(os.listdir(run_json_dir)):
                if not name.lower().endswith(".json"):
                    continue
                dst = os.path.join(strata_dir, name)
                if not os.path.isfile(dst):
                    continue
                try:
                    with open(dst, "r", encoding="utf-8") as f:
                        cfg = json.load(f)
                    changed = False
                    env = cfg.get("env")
                    if not isinstance(env, dict):
                        env = {}
                        cfg["env"] = env
                    if str(env.get("DS4_STREAM", "")) != "1":
                        env["DS4_STREAM"] = "1"
                        changed = True
                    if "exp4-stream" in name.lower():
                        for key in ("args", "args_written"):
                            a = cfg.get(key) or []
                            if "--dspark" in a:
                                i = a.index("--dspark")
                                if i + 1 < len(a) and a[i + 1] != "on":
                                    a[i + 1] = "on"
                                    changed = True
                    if changed:
                        shutil.copy2(dst, dst + ".bak_stream")
                        with open(dst, "w", encoding="utf-8") as f:
                            json.dump(cfg, f, ensure_ascii=False, indent=2)
                        _stream_fixed += 1
                except Exception as e:
                    print(f"[BSAI-LLM-Strata] run json DS4_STREAM 补齐失败 {name}: {e}")
            if _stream_fixed:
                print(f"[BSAI-LLM-Strata] 已把 {_stream_fixed} 份 run json 的 DS4_STREAM 设为 1（exp4-stream 同时 --dspark on）。")

    @staticmethod
    def _find_system_python():
        """Find a system Python 3.10+ that supports venv creation.
        ComfyUI embedded Python may not have venv.__main__."""
        candidates = []
        # py launcher
        try:
            r = subprocess.run(["py", "-3", "-c", "import sys; print(sys.executable)"],
                             capture_output=True, text=True, timeout=5)
            if r.returncode == 0 and r.stdout.strip():
                candidates.append(r.stdout.strip())
        except Exception:
            pass
        # python on PATH
        try:
            r = subprocess.run(["python", "-c", "import sys; print(sys.executable)"],
                             capture_output=True, text=True, timeout=5)
            if r.returncode == 0 and r.stdout.strip():
                candidates.append(r.stdout.strip())
        except Exception:
            pass
        # Common install paths
        local_appdata = os.environ.get("LOCALAPPDATA", "")
        for ver in ("313", "312", "311", "310"):
            p = os.path.join(local_appdata, "Programs", "Python", f"Python{ver}", "python.exe")
            if os.path.exists(p):
                candidates.append(p)
        # Validate each candidate can run venv
        for p in candidates:
            try:
                r = subprocess.run([p, "-c", "import venv; print('venv OK')"],
                                 capture_output=True, text=True, timeout=5)
                if r.returncode == 0:
                    return p
            except Exception:
                continue
        return None

    @classmethod
    def _python_runtime_ok(cls, p):
        """校验解释器可执行且带 pip。本流程直接用解释器、不建虚拟环境，因此不再要求 venv 模块
        （整合包嵌入式 Python 常缺 venv.__main__，但 pip 与依赖齐全即可直接运行）。"""
        try:
            if not p or not os.path.isfile(p):
                return False
            r = subprocess.run([p, "-c", "import sys, pip; print('runtime OK')"],
                               capture_output=True, text=True, timeout=10)
            return r.returncode == 0
        except Exception:
            return False

    @classmethod
    def _find_bundled_python(cls):
        """优先返回整合包内置 Python：先取正在运行 ComfyUI 的解释器（通常即包内 python.exe），
        再按候选相对路径在包根内探测；找不到返回 None。"""
        root = cls._package_root()
        try:
            exe = sys.executable
            if exe and os.path.isfile(exe):
                if not root or os.path.normcase(os.path.abspath(exe)).startswith(
                        os.path.normcase(os.path.abspath(root))):
                    return exe
        except Exception:
            pass
        if root:
            rel = cls._find_python_rel(root)
            if rel:
                p = os.path.join(root, rel)
                if os.path.isfile(p):
                    return p
        return None

    @classmethod
    def ensure_strata_venv(cls):
        """优先使用整合包内置 Python 运行 Strata；内置不可用时回退系统 Python。No venv needed."""
        install = cls.find_install()
        if not install:
            return None
        # 优先整合包内置 Python（随 ComfyUI 一起启动的解释器 / 包内 python\python.exe）
        sys_python = None
        py_label = "系统"
        bundled = cls._find_bundled_python()
        if bundled and cls._python_runtime_ok(bundled):
            sys_python = bundled
            py_label = "整合包"
        else:
            sys_python = cls._find_system_python()
        if not sys_python:
            print("[BSAI-LLM-Strata] 找不到可用的 Python 3.10+（整合包内置 / 系统均不可用）。")
            print("[BSAI-LLM-Strata] 请确认整合包 python\\python.exe 完整，或手动安装 Python 3.10+ 后重启 ComfyUI。")
            return None
        # Verify deps are installed
        try:
            r = subprocess.run(
                [sys_python, "-c", "import numpy, jinja2, yaml, requests, PIL, tqdm, psutil, regex, markupsafe, colorama; print('deps OK')"],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode == 0:
                print(f"[BSAI-LLM-Strata] 使用{py_label} Python: {sys_python}")
                return sys_python
            else:
                # Auto-install missing dependencies (default pip index — no mirror override)
                print("[BSAI-LLM-Strata] 检测到缺少依赖，正在自动安装 ...")
                deps = "numpy jinja2 pyyaml tqdm requests cmake ninja pillow psutil markupsafe certifi charset-normalizer idna urllib3 colorama regex".split()
                r2 = subprocess.run(
                    [sys_python, "-m", "pip", "install", deps],
                    capture_output=True, text=True, timeout=300,
                )
                if r2.returncode == 0:
                    print("[BSAI-LLM-Strata] 依赖安装完成。")
                    return sys_python
                else:
                    print(f"[BSAI-LLM-Strata] 依赖安装失败: {r2.stderr[-300:]}")
                    return None
        except Exception as e:
            print(f"[BSAI-LLM-Strata] 检查依赖失败: {e}")
            return None

    @staticmethod
    def _detect_available_quants():
        """Scan model directory and find which quants are already downloaded.
        Returns list of (quant_name, gguf_dir) tuples, sorted by quality ascending."""
        if not os.path.isdir(STRATA_MODEL_DIR):
            return []
        found = []
        # Check root directory and all subdirectories
        search_dirs = [STRATA_MODEL_DIR]
        for d in os.listdir(STRATA_MODEL_DIR):
            sub = os.path.join(STRATA_MODEL_DIR, d)
            if os.path.isdir(sub):
                search_dirs.append(sub)
        # Scan each directory for GGUF files
        for d in search_dirs:
            try:
                files = os.listdir(d)
            except Exception:
                continue
            # Look for quant patterns in filenames
            for f in files:
                low = f.lower()
                if not low.endswith(".gguf"):
                    continue
                # Detect quant type
                if "iq3_s" in low or "iq3-s" in low:
                    quant = "IQ3_S"
                elif "iq3_xxs" in low or "iq3-xxs" in low:
                    quant = "IQ3_XXS"
                elif "iq2_xs" in low or "iq2-xs" in low:
                    quant = "IQ2_XS"
                elif "q2_0" in low or "q2-0" in low:
                    quant = "Q2_0"
                elif "q4_xs" in low or "q4-xs" in low:
                    quant = "Q4_XS"
                else:
                    continue
                # Make sure it's a model GGUF (not mmproj, not mtp)
                if "mmproj" in low or "mtp" in low:
                    continue
                # Only add once per quant
                if not any(q == quant for q, _ in found):
                    found.append((quant, d))
                break  # one file per dir is enough to confirm
        # Sort by quality: IQ3_S highest quality first, Q2_0 fastest last
        order = {"IQ3_S": 0, "IQ3_XXS": 1, "IQ2_XS": 2, "Q2_0": 3, "Q4_XS": 4}
        found.sort(key=lambda x: order.get(x[0], 99))
        return found

    @staticmethod
    def _sha256_file(path, chunk=1 << 20):
        import hashlib
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(chunk), b""):
                h.update(block)
        return h.hexdigest()

    @classmethod
    def _verify_release_artifacts(cls, install):
        """Check downloaded release archives against pinned hashes.

        Hashes come from _PINNED_ARTIFACT_SHA256 (install-manifest.txt of the pinned release)
        and, as a fallback, from the SHA256SUMS.txt of that same tag. Returns
        ("ok" | "none" | "mismatch", message): a mismatch must stop the install, while
        "none" only means the pinned upstream setup already verified the archive against
        the digest of the pinned release and then deleted it."""
        candidates = []
        for root, _dirs, files in os.walk(install):
            for f in files:
                if f.lower().endswith((".zip", ".tar.gz", ".tgz")):
                    candidates.append(os.path.join(root, f))
        if not candidates:
            return "none", "no downloaded archive left to hash"
        sums = dict(_PINNED_ARTIFACT_SHA256)
        try:
            with urllib.request.urlopen(STRATA_SUMS_URL, timeout=60) as r:
                for line in r.read().decode("utf-8", "replace").splitlines():
                    parts = line.split()
                    if len(parts) == 2:
                        sums.setdefault(parts[1].lstrip("*"), parts[0].lower())
        except Exception as e:
            print(f"[BSAI-LLM-Strata] Could not read the pinned SHA256SUMS.txt: {e}")
        verified = 0
        for path in candidates:
            name = os.path.basename(path)
            want = sums.get(name)
            if not want:
                print(f"[BSAI-LLM-Strata] No pinned checksum for {name}; not verified.")
                continue
            got = cls._sha256_file(path)
            if got != want:
                return "mismatch", f"checksum mismatch for {name} ({got} != {want})"
            verified += 1
            print(f"[BSAI-LLM-Strata] SHA256 verified: {name}")
        if verified == 0:
            return "none", "no downloaded artifact matched a pinned checksum"
        return "ok", f"{verified} release archive(s) verified"

    @classmethod
    def ensure_strata_engine(cls):
        """Auto-run setup.py to download engine binary and prepare model data.
        Auto-detects available quants and uses the best one.
        Auto-retries once on failure.
        Returns True on success, False on failure."""
        install = cls.find_install()
        if not install:
            return False
        # Use system Python directly, no venv
        venv_python = cls.ensure_strata_venv()
        if not venv_python:
            return False
        # Engine binaries found in the model directory are not used: they are not covered
        # by the pinned release digest, so they are neither copied nor executed here.
        for model_engine_dir in (os.path.join(STRATA_MODEL_DIR, "engine"),
                                 os.path.join(STRATA_DATA_DIR, "engine")):
            if os.path.isdir(model_engine_dir) and os.path.exists(
                    os.path.join(model_engine_dir, "strata.exe")):
                print(f"[BSAI-LLM-Strata] Ignoring {model_engine_dir}: engine files must come from the "
                      f"pinned release {STRATA_RELEASE_TAG}, not from an unverified copy.")

        # Check if run-*.bat already exists (engine already set up)
        existing_runs = [f for f in os.listdir(install) if f.startswith("run-") and f.endswith(".bat")]
        if existing_runs:
            return True
        # Check if engine binary already exists (e.g. copied manually)
        # Check both common locations: engine/strata.exe and ./strata.exe
        strata_exe_paths = [
            os.path.join(install, "engine", "strata.exe"),
            os.path.join(install, "strata.exe"),
        ]
        strata_exe = None
        for p in strata_exe_paths:
            if os.path.exists(p):
                strata_exe = p
                break
        if strata_exe:
            print("[BSAI-LLM-Strata] 检测到引擎二进制已存在，跳过下载步骤 …")
            # Auto-detect available quants and generate json config + run-*.bat
            available = cls._detect_available_quants()
            if available:
                best_quant, best_dir = available[0]
                print(f"[BSAI-LLM-Strata] 检测到已有的量化模型: {best_quant}")
                # Generate json config
                ok_gen, msg_gen = cls._refresh_json_config(best_quant)
                if ok_gen:
                    print(f"[BSAI-LLM-Strata] 配置文件生成完成。")
                    # Generate run-*.bat
                    bat_name = f"run-{best_quant.lower().replace('_', '_')}.bat"
                    # Map quant name to bat filename
                    quant_map = {"Q2_0": "run-q2_0.bat", "IQ2_XS": "run-iq2_xs.bat",
                                 "IQ3_XXS": "run-iq3_xxs.bat", "IQ3_S": "run-iq3_s.bat"}
                    bat_name = quant_map.get(best_quant, f"run-{best_quant.lower()}.bat")
                    bat_path = os.path.join(install, bat_name)
                    if not os.path.exists(bat_path):
                        bat_content = f'''@echo off
title BSAI Strata {best_quant}
cd /d "{install}"
"{venv_python}" "bsai_model_manager.py" "{best_quant}"
if errorlevel 1 pause
'''
                        with open(bat_path, "w", encoding="utf-8") as f:
                            f.write(bat_content)
                        print(f"[BSAI-LLM-Strata] 启动脚本已生成: {bat_name}")
                    return True
                else:
                    print(f"[BSAI-LLM-Strata] 配置文件生成失败: {msg_gen}")
            else:
                print("[BSAI-LLM-Strata] 未检测到已有量化模型，需要运行 setup.py 准备模型数据。")
        # Auto-detect available quants
        available = cls._detect_available_quants()
        if available:
            # Pick the fastest available quant (first in sorted list)
            best_quant, best_dir = available[0]
            print(f"[BSAI-LLM-Strata] 检测到已有的量化模型: {best_quant}")
            print(f"[BSAI-LLM-Strata] 模型目录: {best_dir}")
        else:
            # No pre-downloaded models, let setup.py download default
            best_quant = None
            best_dir = None
            print("[BSAI-LLM-Strata] 未检测到已有模型，setup.py 将自动下载默认模型 …")
        # Auto-install all dependencies (default pip index — no mirror override)
        print("[BSAI-LLM-Strata] 正在自动安装 Strata 依赖包 ...")
        deps_list = ["numpy", "jinja2", "regex", "pyyaml", "tqdm", "requests", "pillow", "psutil", "markupsafe", "certifi", "charset-normalizer", "idna", "urllib3", "colorama"]
        r_deps = subprocess.run(
            [venv_python, "-m", "pip", "install"] + deps_list,
            capture_output=True, text=True, timeout=300,
        )
        print(f"[BSAI-LLM-Strata] pip install stdout: {r_deps.stdout[-500:]}")
        print(f"[BSAI-LLM-Strata] pip install stderr: {r_deps.stderr[-500:]}")
        if r_deps.returncode == 0:
            print("[BSAI-LLM-Strata] 依赖包安装完成。")
        else:
            print(f"[BSAI-LLM-Strata] 依赖包安装失败，继续尝试运行 setup.py ...")
        # Build setup.py args
        args = [venv_python, "setup.py", "--yes", "--no-start"]
        if best_quant:
            args.extend(["--model", best_quant])
        if best_dir:
            args.extend(["--gguf-dir", best_dir])
        args.extend(["--models-dir", STRATA_MODEL_DIR])
        # Any archive already on disk has to match the pinned digest before setup.py is
        # allowed to unpack it; a mismatch stops the run.
        status_pre, msg_pre = cls._verify_release_artifacts(install)
        if status_pre == "mismatch":
            print(f"[BSAI-LLM-Strata] Refusing to run setup.py: {msg_pre}")
            return False
        # Run setup.py with one retry; only the pinned release URL is ever offered.
        max_retries = 2
        for attempt in range(1, max_retries + 1):
            try:
                if attempt == 1:
                    print("[BSAI-LLM-Strata] 首次使用，正在自动下载 Strata 引擎二进制并准备模型数据 …")
                    print("[BSAI-LLM-Strata] 这可能需要几分钟到十几分钟，请耐心等待 …")
                else:
                    print(f"[BSAI-LLM-Strata] 第 {attempt} 次重试自动安装引擎 …")
                    # Clean up corrupted download files before retrying
                    for f in ["strata-windows-x64.zip", "strata-windows-x64.zip.part"]:
                        p = os.path.join(install, f)
                        if os.path.exists(p):
                            print(f"[BSAI-LLM-Strata] 清理损坏的下载文件: {f}")
                            try:
                                os.remove(p)
                            except Exception:
                                pass
                # Pinned release only: no third-party proxy mirrors, no `latest`.
                env = os.environ.copy()
                env["STRATA_PREBUILT_URL"] = STRATA_RELEASE_BASE
                r = subprocess.run(
                    args,
                    cwd=install,
                    capture_output=True, text=True, timeout=1800,  # 30 min timeout
                    env=env,
                )
                if r.returncode != 0:
                    print(f"[BSAI-LLM-Strata] setup.py 失败 (exit {r.returncode}):")
                    print(f"[BSAI-LLM-Strata] stdout: {r.stdout[-500:] if r.stdout else '(empty)'}")
                    print(f"[BSAI-LLM-Strata] stderr: {r.stderr[-500:] if r.stderr else '(empty)'}")
                    raise subprocess.CalledProcessError(r.returncode, args, output=r.stdout, stderr=r.stderr)
                # Verify run-*.bat was created
                new_runs = [f for f in os.listdir(install) if f.startswith("run-") and f.endswith(".bat")]
                if new_runs:
                    status, msg_verify = cls._verify_release_artifacts(install)
                    if status == "mismatch":
                        print(f"[BSAI-LLM-Strata] Release verification failed: {msg_verify}")
                        return False
                    if status == "ok":
                        print(f"[BSAI-LLM-Strata] Strata 引擎安装完成并通过校验（{msg_verify}）。")
                    else:
                        print("[BSAI-LLM-Strata] Strata 引擎安装完成（引擎包已由固定版本的上游 setup.py "
                              "按 release 摘要校验后解包，本地无残留包可再校验）。")
                    return True
                else:
                    print("[BSAI-LLM-Strata] setup.py 运行完成，但未找到 run-*.bat，可能未完全成功。")
                    return False
            except Exception as e:
                print(f"[BSAI-LLM-Strata] 自动安装引擎失败 (尝试 {attempt}/{max_retries}): {e}")
                if attempt < max_retries:
                    print("[BSAI-LLM-Strata] 等待 10 秒后自动重试 …")
                    import time
                    time.sleep(10)
        print("[BSAI-LLM-Strata] 自动安装引擎失败，请手动运行 START-HERE.bat 完成安装。")
        return False

    _PIN_MARKER_NAME = ".bsai-pin"

    @staticmethod
    def _engine_entrypoint_present(base, entrypoint="strata.exe"):
        """Return True if `base` holds a readable component manifest + its entrypoint,
        or a plain entrypoint executable (the legacy layout)."""
        if not base or not os.path.isdir(base):
            return False
        comp = os.path.join(base, "engine-component.json")
        if os.path.isfile(comp):
            try:
                with open(comp, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                entry = str(meta.get("entrypoint") or entrypoint)
                return os.path.isfile(os.path.join(base, entry))
            except Exception:
                return False
        return os.path.isfile(os.path.join(base, entrypoint))

    @classmethod
    def _fallback_engine_dirs(cls, install):
        """Candidate engine directories, matching the runtime self-heal layout.

        Runtime never copies engines into `Strata/engine`; the main engine lives in
        `engines/engine/<ver>-.../` and shape engines in
        `engines/shapes/<shape>/engine/<ver>-.../`, both resolved by relative path.
        """
        plugin = _PLUGIN_DIR
        yield os.path.join(install, "engine")  # legacy bundled layout
        main_eng = os.path.join(plugin, "engines", "engine")
        if os.path.isdir(main_eng):
            for root, _dirs, files in os.walk(main_eng):
                if "strata.exe" in files or "engine-component.json" in files:
                    yield root
        shapes = os.path.join(plugin, "engines", "shapes")
        if os.path.isdir(shapes):
            for root, _dirs, files in os.walk(shapes):
                if "strata.exe" in files or "engine-component.json" in files:
                    yield root

    @classmethod
    def _verify_engine_artifacts_present(cls, install):
        """Fallback integrity gate for offline / unpinned installs.

        When the pinned commit is unreachable (mirror 403, GitHub unreachable) the git
        HEAD cannot be re-checked out to STRATA_REPO_PIN. Instead of refusing to launch
        the working local copy, require the runtime that StrataManager actually spawns
        to be present: a start script plus a valid engine component manifest pointing
        at an existing entrypoint. Missing one of these fails closed; present them and
        the copy is treated as usable.

        The engine lookup matches the runtime self-heal layout: in addition to the
        legacy bundled `engine/` next to the install, engines already staged under
        `engines/engine/` and `engines/shapes/<shape>/engine/` are accepted as the
        offline fallback, so a copied install does not need its own engine copy."""
        if not install or not os.path.isdir(install):
            return False, "install folder missing"
        has_script = any(
            os.path.exists(os.path.join(install, f))
            for f in ("START-HERE.bat", "setup.py")
        )
        if not has_script:
            return False, "no START-HERE.bat / setup.py in install"
        for eng_dir in cls._fallback_engine_dirs(install):
            if cls._engine_entrypoint_present(eng_dir):
                return True, f"local engine artifacts present (offline fallback: {os.path.basename(eng_dir)})"
        return False, "engine/strata.exe missing (not in Strata/engine, engines/engine or shapes)"

    @classmethod
    def _verify_install_pin(cls, install):
        """Verify the install before every use.

        A git checkout has to sit on STRATA_REPO_PIN; a copied install has to carry a
        `.bsai-pin` marker written at install time. When the pinned commit cannot be
        fetched (offline / mirror blocked), a local copy whose engine artifacts are
        intact is accepted through `_verify_engine_artifacts_present` instead of being
        refused outright."""
        if not install:
            return False, ("No Strata install found. Install the engine from the pinned commit "
                           f"{STRATA_REPO_PIN[:8]} outside ComfyUI, then restart ComfyUI.")
        if os.path.isdir(os.path.join(install, ".git")):
            try:
                head = subprocess.run(
                    ["git", "-C", install, "rev-parse", "HEAD"],
                    capture_output=True, text=True, timeout=30,
                ).stdout.strip()
            except Exception as e:
                return False, f"Could not read the checkout commit of {install}: {e}"
            if head == STRATA_REPO_PIN:
                return True, f"pinned checkout {STRATA_REPO_PIN[:8]}"
            # HEAD diverged from the pin. Accept only when the local engine runtime
            # is intact; the commit check itself could not be re-verified offline.
            ok_fb, msg_fb = cls._verify_engine_artifacts_present(install)
            if ok_fb:
                print(f"[BSAI-LLM-Strata] NOTE: git HEAD {head[:8]} != pin {STRATA_REPO_PIN[:8]} "
                      f"(pin unreachable offline); accepting local engine artifacts: {msg_fb}.")
                return True, f"unpinned local copy, engine artifacts present ({msg_fb})"
            return False, (f"The Strata checkout at {install} is at {head or '?'} but the pinned "
                           f"commit is {STRATA_REPO_PIN}, and local engine artifacts are incomplete "
                           f"({msg_fb}). Re-install the engine from the pinned commit outside ComfyUI.")
        marker = os.path.join(install, cls._PIN_MARKER_NAME)
        if os.path.isfile(marker):
            try:
                with open(marker, "r", encoding="utf-8") as f:
                    pin = f.read().strip()
            except Exception as e:
                return False, f"Could not read {cls._PIN_MARKER_NAME} in {install}: {e}"
            if pin != STRATA_REPO_PIN:
                ok_fb, msg_fb = cls._verify_engine_artifacts_present(install)
                if ok_fb:
                    print(f"[BSAI-LLM-Strata] NOTE: pin marker records {pin[:8]} != "
                          f"{STRATA_REPO_PIN[:8]}; accepting local engine artifacts: {msg_fb}.")
                    return True, f"unpinned copy, engine artifacts present ({msg_fb})"
                return False, (f"{cls._PIN_MARKER_NAME} in {install} records {pin or '?'} but the pinned "
                               f"commit is {STRATA_REPO_PIN}, and engine artifacts are incomplete.")
            return True, f"pinned copy {STRATA_REPO_PIN[:8]}"
        # No marker and no .git: fall back to engine-artifact presence check.
        ok_fb, msg_fb = cls._verify_engine_artifacts_present(install)
        if ok_fb:
            print(f"[BSAI-LLM-Strata] NOTE: no {cls._PIN_MARKER_NAME} marker; accepting local "
                  f"engine artifacts: {msg_fb}.")
            return True, f"unpinned copy, engine artifacts present ({msg_fb})"
        return False, (f"The Strata copy at {install} carries no {cls._PIN_MARKER_NAME} marker, so it "
                       f"cannot be pinned to {STRATA_REPO_PIN[:8]}, and engine artifacts are "
                       f"incomplete ({msg_fb}). Re-install the engine from the pinned commit outside "
                       f"ComfyUI and restart ComfyUI.")

    @classmethod
    def _write_pin_marker(cls, install):
        """Record the verified commit next to a copied install."""
        try:
            with open(os.path.join(install, cls._PIN_MARKER_NAME), "w", encoding="utf-8") as f:
                f.write(STRATA_REPO_PIN + "\n")
        except Exception as e:
            print(f"[BSAI-LLM-Strata] Could not write the pin marker: {e}")

    @classmethod
    def find_install(cls):
        """Return an install folder verified against the pin; re-verified on every call."""
        if cls._detected_install is not None:
            ok_pin, msg_pin = cls._verify_install_pin(cls._detected_install)
            if ok_pin:
                return cls._detected_install
            print(f"[BSAI-LLM-Strata] Ignoring {cls._detected_install}: {msg_pin}")
            cls._detected_install = None
        for p in _STRATA_SEARCH_PATHS:
            if os.path.isdir(p) and (
                os.path.exists(os.path.join(p, "START-HERE.bat"))
                or os.path.exists(os.path.join(p, "setup.py"))
            ):
                ok_pin, msg_pin = cls._verify_install_pin(p)
                if not ok_pin:
                    print(f"[BSAI-LLM-Strata] Ignoring {p}: {msg_pin}")
                    continue
                cls._detected_install = p
                return p
        # Not found. Detection only: an install runs from an explicit user action
        # (`ensure_strata_installed`), never as a side effect of a health request.
        return None

    @classmethod
    def list_run_scripts(cls):
        install = cls.find_install()
        if not install:
            return []
        out = []
        for f in os.listdir(install):
            low = f.lower()
            if low.startswith("run-") and low.endswith(".bat"):
                out.append(os.path.join(install, f))
        return sorted(out)

    @classmethod
    def stop(cls, timeout=15.0):
        """Terminate the running Strata server (run-*.bat + child processes)."""
        proc = cls._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout)
                except Exception:
                    pass
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=10)
                except Exception:
                    pass
        cls._proc = None
        return {"ok": True}

    @classmethod
    def base_url(cls):
        return DEFAULT_STRATA_BASE_URL

    # ---------- health ----------
    @classmethod
    def health(cls, timeout=1.5):
        url = f"http://{DEFAULT_STRATA_HOST}:{DEFAULT_STRATA_PORT}/v1/models"
        try:
            status, body = _blocking_get_json(url, timeout=timeout)
            data = json.loads(body)
            return {"ok": True, "models": [m.get("id", "?") for m in data.get("data", [])]}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    # ---------- BSAI_Strata服务.bat launcher (regenerated every ComfyUI start) ----------
    _LAUNCHER_BAT_NAME = "BSAI_Strata服务.bat"

    # 不同整合包的 Python 相对候选（按优先级）
    _PY_CANDIDATES_REL = (
        r"python_embeded_cuda\python.exe",   # BSAI Pro 新整合包（G 盘）
        r"python\python.exe",                # 绘世/BSAI 旧整合包（C 盘）
        r"python_embeded\python.exe",        # 标准嵌入式整合包
    )

    @classmethod
    def _package_root(cls):
        """ComfyUI 整合包根目录（绘世启动器.exe 同级）。

        custom_nodes 的上级是 ComfyUI，再上一级即整合包根。
        """
        try:
            cand = os.path.dirname(os.path.dirname(_CUSTOM_NODES_ROOT))
            if os.path.isdir(cand) and (
                os.path.isfile(os.path.join(cand, "绘世启动器.exe"))
                or os.path.isdir(os.path.join(cand, "ComfyUI", "custom_nodes"))
            ):
                return cand
        except Exception:
            pass
        return None

    @classmethod
    def _find_python_rel(cls, root):
        """在整合包根内探测可用的 python.exe，返回相对 root 的路径；找不到返回 None。

        兼容不同环境包：python_embeded_cuda / python / python_embeded / python_envs 多环境目录。
        """
        for rel in cls._PY_CANDIDATES_REL:
            if os.path.isfile(os.path.join(root, rel)):
                return rel
        envs = os.path.join(root, "python_envs")
        if os.path.isdir(envs):
            try:
                for d in sorted(os.listdir(envs)):
                    p = os.path.join(envs, d, "Scripts", "python.exe")
                    if os.path.isfile(p):
                        return os.path.relpath(p, root)
            except Exception:
                pass
        return None

    @classmethod
    def _json_native_ok(cls, install, low):
        """校验 strata-<low>.json 的 --native 主模型文件真实存在（跨机器一致性，
        与 manager available_models 对齐）。"""
        jp = os.path.join(install, f"strata-{low}.json")
        if not os.path.isfile(jp):
            return False
        try:
            with open(jp, "r", encoding="utf-8-sig") as f:
                cfg = json.load(f)
            args = cfg.get("args") or []
            for i, a in enumerate(args):
                if a == "--native" and i + 1 < len(args):
                    return os.path.isfile(args[i + 1])
            return True
        except Exception:
            return False

    @classmethod
    def _pick_quant(cls, install):
        """选择本机实际可用的 quant：优先 preferred/detect，但 json 与
        --native 主模型文件都必须真实存在；否则回退到验证通过的 strata-*.json。

        Returns (quant_upper, quant_lower) e.g. ("IQ3_S", "iq3_s").
        """
        label = cls.get_preferred_quant()
        label = normalize_quant_label(label)
        if label == "Auto (auto)":
            label = cls.detect_best_quant()
        pair = cls._QUANT_JSON_MAP.get(label)
        if not pair:
            pair = ("Q2_0", "Q2_0")
        lower, upper = pair[0], pair[1]
        if cls._json_native_ok(install, lower):
            return upper, lower
        # 现有可用 json 兜底（json + 模型文件都真实存在才算可用）
        try:
            jsons = sorted(f for f in os.listdir(install) if f.startswith("strata-") and f.endswith(".json"))
            for jn in jsons:
                low = jn[len("strata-"):-len(".json")]
                if not cls._json_native_ok(install, low):
                    continue
                for (l2, u2) in cls._QUANT_JSON_MAP.values():
                    if l2 == low:
                        return u2, l2
        except Exception:
            pass
        return upper, lower

    @classmethod
    def ensure_bsai_launcher(cls):
        """每次 ComfyUI 启动时调用：在整合包根（绘世启动器.exe 旁）覆盖生成
        BSAI_Strata服务.bat，内容全部为相对路径（基于 %~dp0），Python 与 quant
        按本机环境包自动探测。

        该启动器只等待用户双击运行；插件节点不再自动拉起 Strata。
        """
        try:
            root = cls._package_root()
            if not root:
                print("[BSAI-LLM-Strata] 未定位整合包根目录，跳过启动器生成。")
                return None
            install = cls.find_install()
            if not install:
                print("[BSAI-LLM-Strata] Strata 运行时未安装，跳过启动器生成。")
                return None
            py_rel = cls._find_python_rel(root)
            if not py_rel:
                # 整合包内无 Python：回退到 PATH 中的 python 命令（非相对，极端情况）
                py_rel = "python"
                print("[BSAI-LLM-Strata] 整合包内未找到 python.exe，启动器将使用 PATH 中的 python 命令。")
            # 跨机器/自由切换：为本机所有已下载模型的 quant 自动生成 strata-<quant>.json。
            # 模型 gguf 真实存在的 quant 才会生成成功；未下载的自动跳过。
            # 这样任何用户装好模型后，前端 /api/models 与启动器都能自由切换。
            available_ups = []
            seen = set()
            for label, (low, up) in cls._QUANT_JSON_MAP.items():
                if up in seen:
                    continue
                seen.add(up)
                jp = os.path.join(install, f"strata-{low}.json")
                if os.path.isfile(jp) and cls._json_native_ok(install, low):
                    available_ups.append(up)
                    continue
                try:
                    ok, _msg = cls._refresh_json_config(label)
                    if ok and cls._json_native_ok(install, low):
                        available_ups.append(up)
                except Exception:
                    pass
            if available_ups:
                print(f"[BSAI-LLM-Strata] 可用模型配置: {', '.join(available_ups)}")
            else:
                print("[BSAI-LLM-Strata] 未检测到已下载的 Strata 模型（请先将模型 gguf 放入 "
                      "ComfyUI/models/LLM/Qwen3.8-Flash-Next/<QUANT>/ 目录）")
            # 全部 json 就绪后再选 bat 默认 quant（preferred 优先，模型文件校验通过）
            quant_upper, quant_lower = cls._pick_quant(install)
            bat = os.path.join(root, cls._LAUNCHER_BAT_NAME)
            template = (
                "@echo off\r\n"
                "chcp 65001 >nul\r\n"
                "title BSAI Strata 服务 - 双击启动\r\n"
                "echo ======================================\r\n"
                "echo    BSAI Strata LLM Service\r\n"
                "echo ======================================\r\n"
                "echo.\r\n"
                "\r\n"
                "set \"PKG=%~dp0\"\r\n"
                "set \"PY=%PKG%{PY}\"\r\n"
                "set \"STRATA=%PKG%{STRATA}\"\r\n"
                "\r\n"
                "if not exist \"%PY%\" (\r\n"
                "    echo [BSAI] 未找到 Python: %PY%\r\n"
                "    pause\r\n"
                "    exit /b 1\r\n"
                ")\r\n"
                "if not exist \"%STRATA%\" (\r\n"
                "    echo [BSAI] 未找到 Strata 运行时: %STRATA%\r\n"
                "    echo [BSAI] 请先完成 Strata 引擎安装\r\n"
                "    pause\r\n"
                "    exit /b 1\r\n"
                ")\r\n"
                "\r\n"
                "cd /d \"%STRATA%\"\r\n"
                "echo [BSAI] 正在启动 Strata 服务 ({QUANT}) ...\r\n"
                "echo [BSAI] 首次加载 125B 模型可能需要 1-3 分钟，请耐心等待\r\n"
                "\"%PY%\" \"bsai_model_manager.py\" \"{QUANT}\"\r\n"
                "if errorlevel 1 (\r\n"
                "    echo.\r\n"
                "    echo [BSAI] Strata 服务启动失败，请查看上方日志\r\n"
                "    pause\r\n"
                ")\r\n"
            ).format(PY=py_rel, STRATA=os.path.relpath(install, root), QUANT=quant_upper)
            # UTF-8 编码 + bat 首行 chcp 65001：保证中文提示不乱码
            with open(bat, "w", encoding="utf-8", errors="replace") as f:
                f.write(template)
            print(f"[BSAI-LLM-Strata] 已生成启动器 {bat}（Python={py_rel}, quant={quant_upper}；双击启动 Strata 服务；未启动则节点不自动拉起）")
            return bat
        except Exception as e:
            print(f"[BSAI-LLM-Strata] 生成 BSAI_Strata服务.bat 失败: {e}")
            return None

    # ---------- ensure running (manual launcher mode: never auto-spawn) ----------
    @classmethod
    def ensure_running(cls, wait_timeout=420.0, poll_interval=3.0, quant_label=None):
        """Block until Strata is reachable, auto-starting the service when needed.

        Returns (ok, message). Called by any BSAI node before hitting /v1.

        wait_timeout defaults to 420s: a 125B MoE cold start after another big engine
        (e.g. DeepSeek V4.1) has just released VRAM/RAM can take 3-4 minutes
        (profile prefill + pinned RAM copy + vision warm-up), so the old 240s window
        reported a spurious timeout while the engine was still loading in the
        background. The internal model-manager wait_for_engine allows 600s, so 420s
        stays well within it.
        """
        h = cls.health(timeout=1.0)
        if h.get("ok"):
            return True, "already_running"

        _env_ok, _env_msg = _env_guard("main")      # 换机后第一次起引擎：缺引擎就地补
        if not _env_ok:
            return False, _env_msg

        # The launcher only ever starts a pinned install.
        ok_pin, msg_pin = cls._verify_install_pin(cls.find_install())
        if not ok_pin:
            return False, msg_pin

        # Not up — keep config fresh so the launcher starts with correct paths.
        label = normalize_quant_label(quant_label or cls.get_preferred_quant())
        if label == "Auto (auto)":
            label = cls.detect_best_quant()
        ok_gen, msg_gen = cls._refresh_json_config(label)
        if not ok_gen:
            print(f"[BSAI-LLM-Strata] Warning: json config refresh failed: {msg_gen}")
        launcher = os.path.join(cls._package_root() or "", cls._LAUNCHER_BAT_NAME)
        if not (launcher and os.path.exists(launcher)):
            return False, "Strata is not running and the BSAI_Strata service launcher was not found. Please check the plugin install."
        # The launcher starts the manager, which spawns server.py + strata.exe. A cold
        # 125B MoE load after another big engine released VRAM/RAM can exceed 240s;
        # poll until wait_timeout (see the default in the signature).
        if not (cls._proc is not None and cls._proc.poll() is None):
            import subprocess as _sp
            flags = _sp.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0
            try:
                cls._proc = _sp.Popen(
                    ["cmd.exe", "/c", launcher],
                    cwd=os.path.dirname(launcher),
                    creationflags=flags,
                    close_fds=True,
                )
                print(f"[BSAI-LLM-Strata] Strata 服务未运行，已自动启动: {launcher} (pid {cls._proc.pid})")
            except Exception as e:
                return False, f"auto-starting Strata failed: {type(e).__name__}: {e}"
        import time as _t
        deadline = _t.time() + wait_timeout
        while _t.time() < deadline:
            _t.sleep(poll_interval)
            if cls.health(timeout=1.0).get("ok"):
                return True, "auto_started"
        return False, ("Strata was auto-started but did not become ready within "
                        f"{int(wait_timeout)}s. The engine is still loading in the background "
                        "(a 125B MoE cold start after another large engine can take 3-4 min); "
                        "do not restart it — wait a moment and re-run this node once the "
                        "8080 service reports /v1/models as loaded.")

    # ---------- spawn ----------
    @classmethod
    def start(cls, run_script=None):
        """Launch one of this install's own run-<quant>.bat files in a detached console.

        Only names returned by `list_run_scripts()` (a scan of the install folder) are
        accepted. Anything else - an absolute path, a UNC share, or a path coming from a
        /prompt request - is ignored and the default script is used. Non-blocking.
        """
        with cls._lock:
            h = cls.health(timeout=0.5)
            if h.get("ok"):
                return {"ok": True, "already_running": True}
            scripts = cls.list_run_scripts()
            if not scripts:
                return {"ok": False, "error": "no run-*.bat found in the Strata install folder"}
            chosen = None
            if run_script:
                name = os.path.basename(os.path.normpath(str(run_script))).lower()
                for s in scripts:
                    if os.path.basename(s).lower() == name:
                        chosen = s
                        break
            if chosen is None:
                chosen = scripts[0]
            creationflags = 0
            if sys.platform == "win32":
                # CREATE_NEW_CONSOLE 与 DETACHED_PROCESS 互斥，不能同时用（WinError 87）
                creationflags = subprocess.CREATE_NEW_CONSOLE
            try:
                cls._proc = subprocess.Popen(
                    ["cmd.exe", "/c", chosen],
                    cwd=os.path.dirname(chosen),
                    creationflags=creationflags,
                    close_fds=True,
                )
                return {"ok": True, "pid": cls._proc.pid, "script": chosen}
            except Exception as e:
                return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    # ---------- auto-generate json config (fix hardcoded paths) ----------
    _QUANT_JSON_MAP = {
        "Q2_0":            ("q2_0", "Q2_0"),
        "Q2_0 (fastest)":  ("q2_0", "Q2_0"),
        "IQ2_XS":          ("iq2_xs", "IQ2_XS"),
        "IQ2_XS (better)": ("iq2_xs", "IQ2_XS"),
        "IQ3_XXS":         ("iq3_xxs", "IQ3_XXS"),
        "IQ3_XXS (good)":  ("iq3_xxs", "IQ3_XXS"),
        "IQ3_S":           ("iq3_s", "IQ3_S"),
        "IQ3_S (best quality)": ("iq3_s", "IQ3_S"),
    }

    @classmethod
    def _refresh_json_config(cls, quant_label):
        """Regenerate strata-<quant>.json with dynamically-resolved paths.
        Fixes hardcoded G:\\... paths so the plugin works on any machine."""
        install = cls.find_install()
        if not install:
            return False, "Strata install not found"

        quant_label = normalize_quant_label(quant_label)
        if quant_label not in cls._QUANT_JSON_MAP:
            return False, f"unknown quant: {quant_label}"

        quant_lower, quant_upper = cls._QUANT_JSON_MAP[quant_label]
        json_path = os.path.join(install, f"strata-{quant_lower}.json")

        # Locate gguf files: use _detect_available_quants to find the actual directory
        available = cls._detect_available_quants()
        gguf_dir = None
        for q, d in available:
            if q == quant_upper:
                gguf_dir = d
                break
        if not gguf_dir:
            # Fallback to expected subdir
            gguf_dir = os.path.join(STRATA_MODEL_DIR, quant_upper)
        # C 盘独立副本优先：models\LLM_C\<模型名>\<量化> 里有 gguf 就用它，
        # 这样配置里的模型路径全部落在 C 盘，不依赖 G 盘目录联接。
        c_model_root = os.path.join(folder_paths.models_dir, "LLM_C",
                                    os.path.basename(STRATA_MODEL_DIR))
        c_quant_dir = os.path.join(c_model_root, quant_upper)
        if os.path.isdir(c_quant_dir) and any(
                f.endswith(".gguf") and not f.startswith("mmproj-")
                for f in os.listdir(c_quant_dir)):
            gguf_dir = c_quant_dir

        if not os.path.isdir(gguf_dir):
            return False, f"gguf dir not found: {gguf_dir}"
        model_root = os.path.dirname(gguf_dir)
        data_root = os.path.join(model_root, "Strata-data")
        if not os.path.isdir(data_root):
            data_root = STRATA_DATA_DIR
        ggufs = sorted([f for f in os.listdir(gguf_dir)
                        if f.endswith(".gguf") and not f.startswith("mmproj-")
                        and not f.endswith(".done")])
        if not ggufs:
            return False, f"no gguf files in {gguf_dir}"
        gguf1 = os.path.join(gguf_dir, ggufs[0])
        gguf2 = os.path.join(gguf_dir, ggufs[1]) if len(ggufs) >= 2 else gguf1

        # Locate mmproj
        mmproj = None
        for f in os.listdir(model_root):
            if f.startswith("mmproj-") and f.endswith(".gguf"):
                mmproj = os.path.join(model_root, f)
                break

        # Build paths
        pack_dir = os.path.join(data_root, "packs", quant_lower)
        expert_profile = os.path.join(install, "data", "expert-profile.bin")
        mtp_dir = os.path.join(data_root, "mtp", "rt")
        tokenizer_dir = os.path.join(pack_dir, "tokenizer")
        strata_exe = os.path.join(install, "engine", "strata.exe")
        strata_vision_exe = os.path.join(install, "engine", "strata-vision.exe")
        log_path = os.path.join(install, f"strata-{quant_lower}.log")
        # Auto-detect CUDA libraries: prefer ComfyUI's embedded Python (already has CUDA libs)
        # fallback to .venv if we installed them manually
        import sys
        cuda_lib_dirs = []
        # ComfyUI embedded Python site-packages
        comfy_site = os.path.join(sys.prefix, "Lib", "site-packages")
        for sub in ["nvidia", "nvidia", "nvidia"]:
            for ver_dir in ["cu12", "cu13", "cu11"]:
                p = os.path.join(comfy_site, sub, ver_dir, "bin", "x86_64")
                if os.path.isdir(p):
                    cuda_lib_dirs.append(p)
                    break
        # Also check .venv
        venv_cuda = os.path.join(install, ".venv", "Lib", "site-packages",
                                 "nvidia", "cu13", "bin", "x86_64")
        if os.path.isdir(venv_cuda):
            cuda_lib_dirs.append(venv_cuda)
        # 引擎目录自带 cublas64_13/cublasLt64_13，实测 `strata.exe --version` 可独立运行；
        # 作为不依赖任何 venv 的兜底，永远把它排在最后
        cuda_lib_dirs.append(os.path.join(install, "engine"))
        # Deduplicate
        cuda_lib_dirs = list(dict.fromkeys(cuda_lib_dirs))
        if not cuda_lib_dirs:
            # Fallback to the engine directory
            cuda_lib_dirs = [os.path.join(install, "engine")]

        # Read existing json to preserve user-tuned args
        cfg = {}
        if os.path.exists(json_path):
            try:
                with open(json_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
            except Exception:
                cfg = {}

        # Extract tuned args from existing config (spec, kv-resident, vram-reserve, max-context)
        existing_args = cfg.get("args", [])
        def _get_arg(flag, default):
            try:
                i = existing_args.index(flag)
                if i + 1 < len(existing_args):
                    return existing_args[i + 1]
            except (ValueError, IndexError):
                pass
            return default

        spec_val = _get_arg("--spec", "8")
        kv_resident_val = _get_arg("--kv-resident", "8192")
        vram_reserve_val = _get_arg("--vram-reserve-mib", "2000")
        max_context_val = _get_arg("--max-context", "65536")
        resident_budget_val = _get_arg("--resident-budget-gib", "")

        # Auto-detect system RAM to set resident-budget-gib (leave ~8GB for OS/ComfyUI)
        if not resident_budget_val:
            try:
                import psutil
                total_ram_gb = psutil.virtual_memory().total / (1024 ** 3)
                resident_budget_val = str(max(8, int(total_ram_gb - 8)))
            except Exception:
                resident_budget_val = "24"

        # Build new args with correct paths + preserved tuning
        new_args = [
            "--pack", pack_dir,
            "--native", gguf1,
            "--ple-gguf", gguf2,
            "--expert-profile", expert_profile,
            "--expert-cache", "auto",
            "--prefill", "auto",
            "--spec", spec_val, "--spec-min-p", "0.5",
            "--mtp", mtp_dir,
            "--max-context", max_context_val,
            "--kv", "q4_0",
            "--kv-resident", kv_resident_val,
            "--vram-reserve-mib", vram_reserve_val,
            "--mmap-experts",
            "--kv-grow",
            "--resident-budget-gib", resident_budget_val,
        ]

        new_cfg = {
            "fit_max_tokens": True,
            "args": new_args,
            "port": cfg.get("port", 8080),
            "vision": {
                "gpu": True,
                "model": gguf1,
                "exe": strata_vision_exe,
                "mmproj": mmproj or "",
                "max_tokens": 1024,
            },
            "cwd": install,
            "gpus_asked": True,
            "model_name": f"qwen3.8-flash-next-{quant_lower}",
            "exe": strata_exe,
            "log": log_path,
            "tokenizer": tokenizer_dir,
            "gpu": 0,
            "lib_dirs": cuda_lib_dirs,
        }

        # 保留已有 MCP 工具（websearch / web-fetch 等），刷新配置时不能把它们丢掉
        mcp = cfg.get("mcp_servers")
        if not isinstance(mcp, dict):
            mcp = {}
        _tools = os.path.join(install, "tools")
        try:
            _py_rel = os.path.relpath(sys.executable, install)
        except Exception:
            _py_rel = sys.executable
        if "websearch" not in mcp and os.path.isfile(os.path.join(_tools, "ddg_websearch_mcp.py")):
            mcp["websearch"] = {
                "command": _py_rel,
                "args": ["-u", os.path.join("tools", "ddg_websearch_mcp.py")],
                "env": {},
                "cwd": ".",
            }
        if "web-fetch" not in mcp and os.path.isfile(os.path.join(_tools, "web_fetch_mcp.py")):
            mcp["web-fetch"] = {
                "command": _py_rel,
                "args": ["-u", os.path.join("tools", "web_fetch_mcp.py")],
                "env": {"WEB_FETCH_SKILL": os.path.join("skills", "web-fetch")},
                "cwd": ".",
            }
        new_cfg["mcp_servers"] = mcp

        # ---- 全部改成相对路径：整包换盘/换目录后仍可直接启动 ----
        # 整合包根 = Strata 往上 4 层（Strata → BSAI-LLM-Strata → custom_nodes → ComfyUI → 包根）
        pkg_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(install))))

        def _rel(p):
            if not isinstance(p, str) or not p or p.startswith("-"):
                return p
            try:
                ap = os.path.abspath(p)
                if os.path.isabs(p) and ap.startswith(pkg_root + os.sep):
                    r = os.path.relpath(ap, install)
                    return "." if r == "." else r
            except Exception:
                pass
            return p

        new_cfg["args"] = [_rel(a) for a in new_args]
        new_cfg["cwd"] = _rel(install)
        new_cfg["exe"] = _rel(strata_exe)
        new_cfg["log"] = _rel(log_path)
        new_cfg["tokenizer"] = _rel(tokenizer_dir)
        new_cfg["lib_dirs"] = [_rel(x) for x in cuda_lib_dirs]
        for _k in ("model", "exe", "mmproj"):
            if new_cfg["vision"].get(_k):
                new_cfg["vision"][_k] = _rel(new_cfg["vision"][_k])

        try:
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(new_cfg, f, indent=4, ensure_ascii=False)
            print(f"[BSAI-LLM-Strata] Auto-generated config: {json_path}")
            return True, json_path
        except Exception as e:
            return False, f"write failed: {e}"

    # ---------- one-time setup ----------
    @classmethod
    def setup(cls, quant="Q2_0", context=65536, kv="q4_0"):
        """Run setup.py against the discovered Strata install + the BSAI model dir.
        This is the equivalent of:
          python setup.py --family qwen --model <quant> \
                --gguf-dir <STRATA_MODEL_DIR> --context <context> --kv <kv> \
                --no-start --yes
        """
        install = cls.find_install()
        if not install:
            return {"ok": False, "error": "Strata source not found (no START-HERE.bat)."}
        if not os.path.isdir(STRATA_MODEL_DIR):
            return {"ok": False, "error": f"Model dir missing: {STRATA_MODEL_DIR}"}
        setup_py = os.path.join(install, "setup.py")
        if not os.path.exists(setup_py):
            return {"ok": False, "error": f"setup.py not found at {setup_py}"}
        args = [
            sys.executable, setup_py,
            "--family", "qwen",
            "--model", str(quant),
            "--gguf-dir", STRATA_MODEL_DIR,
            "--context", str(context),
            "--kv", str(kv),
            "--no-start", "--yes",
        ]
        try:
            p = subprocess.Popen(
                args, cwd=install,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
            )
            out, _ = p.communicate(timeout=600)
            return {"ok": p.returncode == 0, "returncode": p.returncode, "output": out[-4000:]}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    # ---------- HTTP call ----------
    @staticmethod
    def chat(messages, model=DEFAULT_STRATA_MODEL, max_tokens=16384,
             temperature=0.7, timeout=600):
        url = f"{DEFAULT_STRATA_BASE_URL}/chat/completions"
        body = json.dumps({
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }).encode("utf-8")
        status, raw = _blocking_post_json(
            url, body, timeout=timeout,
            headers={"Authorization": "Bearer strata"},
        )
        if status >= 400:
            raise RuntimeError(f"Strata HTTP {status}: {raw[:300]}")
        return json.loads(raw)


# ---------------------------------------------------------------------------
# NInferManager — local NInfer reverse engine
#
# The NInfer runtime (engine/ninfer-sm120|ninfer-sm89/ninfer-serve.exe, ported
# from the original ComfyUI-AIManzi-MultimodalPrompt plugin) is NOT shipped with
# any BSAI plugin — the binaries are too large for git. NInferManager.engine_dir()
# resolves it from $BSAI_NINFER_ENGINE_DIR, this plugin's own engine/, the
# upstream AIManzi plugin, or any sibling custom_nodes plugin that carries one.
# It consumes *.ninfer models from ComfyUI/models/LLM. BSAI plugins talk to it
# through the same OpenAI-compatible protocol as Strata.
#
# Port policy: NInfer listens on a DYNAMIC port starting at NINFER_PORT.
# 起始端口不能是 8081/8082：BSAI 工作台的管理器自己占 8081，Flint 固定 8082，
# Glimmer 8089 / Hy4 8090 / NemoChonk 8091 —— 从 8082 起扫会把引擎塞进别人的固定口，
# 等那个档一启动就直接撞端口。所以默认从各档之后（8092）开始扫，可用
# BSAI_NINFER_PORT 覆盖。All BSAI plugins must call NInferManager
# (via ensure_running / chat / base_url) instead of hard-coding a port.
# ---------------------------------------------------------------------------
NINFER_HOST = "127.0.0.1"
try:
    NINFER_PORT = int(os.environ.get("BSAI_NINFER_PORT", "8092"))
except ValueError:
    NINFER_PORT = 8092
NINFER_PORT_RANGE = 100  # 扫 8092..8191：Windows 会把成段端口留给 Hyper-V/WSL（排除范围），
                         # 落在排除段里 bind 会直接失败，窗口放宽才能绕开
NINFER_BASE_URL = f"http://{NINFER_HOST}:{NINFER_PORT}/v1"

# NInfer 2.0（ninfer-actkv-2.0，CUDA 13.4 多架构单包 sm_75/80/86/89/120a）带来的
# KVMem 能力：16G 卡也能跑 Muse-Glimmer 1.5 30B 的 512K 上下文，Qwen4-35B 走
# 自动 prefill chunk（1024）把预填充拉到 2-3 倍。2.x 只认 v3 产物（.ninfer 头
# 第 7 字节 = 3），1.x 的 v2 产物会直接拒绝启动，所以下面按引擎版本分支组参数。
NINFER_ARTIFACT_MIN_VERSION = 3
#: 通用档（Qwen4 / 其它 MoE）逻辑上下文；KVMem 设备窗口另由 --kvmem-budget 决定。
NINFER_CTX = int(os.environ.get("BSAI_NINFER_CTX", "262144"))
#: Muse-Glimmer 1.5 30B 档逻辑上下文（512K KVMem 配方）。
NINFER_MUSE_CTX = int(os.environ.get("BSAI_NINFER_MUSE_CTX", "512000"))
#: Muse 的 Host KV 页预算（MiB），16G 配方 12288；大显存/大内存可调高。
NINFER_MUSE_HOST_KV_MIB = int(os.environ.get("BSAI_NINFER_MUSE_HOST_KV_MIB", "12288"))
#: 默认关思考（ComfyUI 内的提示词/视觉节点都要快），要开就设 BSAI_NINFER_THINKING=1。
NINFER_THINKING = os.environ.get("BSAI_NINFER_THINKING", "").strip() == "1"

# ---------------------------------------------------------------------------
# NemotronManager — local llama.cpp engine for NVIDIA Nemotron 3.5 Bolt 74B-A9B
#
# 与 Strata / NInfer 并列的第三个本地 LLM 引擎选项（所有 BSAI 插件通用）：
#   - 引擎: llama.cpp (llama-server.exe, 需要 v0.7.0+，已内置 Nemotron Bolt 支持)
#   - 模型: 用户自行下载到 ComfyUI/models/LLM/Nemotron/
#           NVIDIA-Nemotron-3.5-Bolt-74B-A9B-24GB.gguf (+ mmproj-*.gguf 视觉投影)
#   - 端口: 8085 (避开 Strata 8080 / NInfer 8081)
# 所有 BSAI 插件必须通过 NemotronManager (ensure_running / chat / base_url)
# 调用，而不是硬编码端口。
# ---------------------------------------------------------------------------
NEMOTRON_HOST = "127.0.0.1"
NEMOTRON_PORT = 8085
NEMOTRON_BASE_URL = f"http://{NEMOTRON_HOST}:{NEMOTRON_PORT}/v1"
NEMOTRON_MODEL_DIR = os.path.join(folder_paths.models_dir, "LLM", "Nemotron")
NEMOTRON_DEFAULT_ALIAS = "Nemotron-3.5-Bolt-74B-A9B"
# 提示词增强场景上下文需求很小（system+user 几百 token，输出几百 token），
# 64K 上下文会让 KV 缓存占满显存被迫走 CPU，速度暴跌。8K 足够且释放大量显存。
# 可用环境变量 BSAI_NEMOTRON_CTX 覆盖。
NEMOTRON_DEFAULT_CONTEXT = int(os.environ.get("BSAI_NEMOTRON_CTX", "8192"))

# ---------------------------------------------------------------------------
# Flint 40B：与 Strata / NInfer / Nemotron 并列的第四个本地 LLM 引擎选项。
#   - 引擎: llama.cpp (llama-server.exe)
#   - 模型: 用户自行下载到 ComfyUI/models/LLM/flint/  (*.gguf)
#   - 端口: 8082 (避开 Strata 8080 / NInfer 8081 / Nemotron 8085)
# 所有 BSAI 插件必须通过 FlintManager (ensure_running / chat / base_url) 调用。
# ---------------------------------------------------------------------------
FLINT_HOST = "127.0.0.1"
FLINT_PORT = 8082
FLINT_BASE_URL = f"http://{FLINT_HOST}:{FLINT_PORT}/v1"
FLINT_MODEL_DIR = os.path.join(folder_paths.models_dir, "LLM", "flint")
FLINT_DEFAULT_ALIAS = "Flint-40B"
# Flint 主打长上下文编程，默认 64K；可用环境变量 BSAI_FLINT_CTX 覆盖。
FLINT_DEFAULT_CONTEXT = int(os.environ.get("BSAI_FLINT_CTX", "65536"))

# ComfyUI custom_nodes root: this file lives in <root>/BSAI-LLM-Strata/
_CUSTOM_NODES_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _decode_console_bytes(raw):
    """Decode Windows CLI output that may be emitted in the console code page.

    中文 Windows 的 nvidia-smi / netstat / tasklist 会按 GBK 输出；ComfyUI 以
    UTF-8 模式运行时，subprocess 的 text=True 会让读取线程抛 UnicodeDecodeError
    并直接死掉，输出丢失后调用方只能走到 except 分支（例如按错误架构选引擎）。
    """
    if not raw:
        return ""
    if isinstance(raw, str):
        return raw
    for _enc in ("utf-8", "gbk", "cp936"):
        try:
            return raw.decode(_enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


class NInferManager:
    """Auto-discover the bundled ninfer-serve.exe + first *.ninfer model,
    start it with --vision on a free local port, and health-check /v1/models."""

    _lock = threading.Lock()
    _proc = None
    _detected_engine = None
    _detected_model = None
    _model_ids = []
    _active_port = None  # resolved free port for this session
    _active_model_path = None  # absolute path of the model currently loaded
    _engine_version = None  # cached (major, minor) from --version
    _engine_cap = 0  # compute capability * 10, e.g. 120
    _active_profile = ""  # human-readable launch profile, for logs / /health

    # ---------- port resolution ----------
    @classmethod
    def base_url(cls):
        """URL of the session's NInfer server (dynamic port)."""
        if cls._active_port:
            return f"http://{NINFER_HOST}:{cls._active_port}/v1"
        return NINFER_BASE_URL

    @staticmethod
    def _port_free(port, timeout=0.3):
        try:
            s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect((NINFER_HOST, port))
            s.close()
            return False  # something is listening -> occupied
        except Exception:
            return True

    @staticmethod
    def _port_bindable(port):
        """True only if we could actually bind 127.0.0.1:port right now.

        A failed connect() does NOT mean the port is usable: Windows reserves
        blocks of ports for Hyper-V/WSL (netsh int ipv4 show excludedportrange),
        and binding inside such a block fails with WSAEACCES while nothing is
        listening on it. Only a real bind tells the truth — otherwise the
        engine dies with "cannot bind 127.0.0.1:8081".
        """
        s = None
        try:
            s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
            s.bind((NINFER_HOST, int(port)))
            return True
        except Exception:
            return False
        finally:
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass

    @classmethod
    def _resolve_free_port(cls):
        if cls._active_port and cls._port_bindable(cls._active_port):
            return cls._active_port
        for p in range(NINFER_PORT, NINFER_PORT + NINFER_PORT_RANGE):
            if cls._port_bindable(p):
                cls._active_port = p
                return p
        # Nothing in our window is bindable (excluded ranges can be wider than
        # the scan window): ask the OS for an ephemeral port and use that.
        try:
            s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
            s.bind((NINFER_HOST, 0))
            p = s.getsockname()[1]
            s.close()
            cls._active_port = p
            return p
        except Exception:
            pass
        cls._active_port = NINFER_PORT
        return NINFER_PORT

    # ---------- discovery ----------
    @classmethod
    def model_engine_dirs(cls):
        """models/LLM 下直接带 ninfer-serve.exe 的子目录（引擎与模型同放）。

        自建引擎（例如 4090 上为 IQ3_XXS 布局重编的 sm89 构建）没有 smXX 子目录，
        通常和它专属的 .ninfer 产物放在同一个模型目录里，这里作为最高优先级来源。
        """
        out = []
        llm_root = os.path.join(folder_paths.models_dir, "LLM")
        try:
            for name in sorted(os.listdir(llm_root)):
                d = os.path.join(llm_root, name)
                if os.path.isdir(d) and os.path.exists(os.path.join(d, "ninfer-serve.exe")):
                    out.append(d)
        except OSError:
            pass
        return out

    @classmethod
    def engine_dir(cls):
        """Return the directory holding the NInfer engine, or None.

        The engine binaries are too large for git, so they are not redistributed
        with any BSAI plugin. Look for them in order:
          1) $BSAI_NINFER_ENGINE_DIR
          2) ComfyUI/models/LLM/<dir>/  (self-built engine living next to its model)
          3) BSAI-FLUX3-ComfyUI/engine/   (bundled copy, when present)
          4) ComfyUI-AIManzi-MultimodalPrompt/engine/  (upstream source)
          5) any custom_nodes/*/engine/ that already contains ninfer-serve.exe
        A candidate qualifies when it holds ninfer-serve.exe directly, or in a
        versioned profile subdirectory (ninfer-2.0/ from the upstream
        ninfer-actkv 2.0 multi-arch zip, or the older ninfer-sm89/ · sm120/).
        Versioned subdirectories are sorted, so ninfer-2.0 wins over ninfer-sm120.
        """
        cands = []
        env_dir = os.environ.get("BSAI_NINFER_ENGINE_DIR", "").strip()
        if env_dir:
            cands.append(env_dir)
        cands.extend(cls.model_engine_dirs())
        cands.append(os.path.join(_CUSTOM_NODES_ROOT, "BSAI-FLUX3-ComfyUI", "engine"))
        cands.append(os.path.join(_CUSTOM_NODES_ROOT,
                                  "ComfyUI-AIManzi-MultimodalPrompt", "engine"))
        try:
            for name in sorted(os.listdir(_CUSTOM_NODES_ROOT)):
                cands.append(os.path.join(_CUSTOM_NODES_ROOT, name, "engine"))
        except OSError:
            pass
        for d in cands:
            if os.path.exists(os.path.join(d, "ninfer-serve.exe")):
                return d
            try:
                subs = sorted(os.listdir(d))
            except OSError:
                continue
            for sub in subs:
                subp = os.path.join(d, sub)
                if os.path.isdir(subp) and os.path.exists(
                        os.path.join(subp, "ninfer-serve.exe")):
                    return subp
        return None

    @staticmethod
    def _probe_exe_version(exe):
        """(major, minor) of a ninfer-serve.exe, or (0, 0) when it can't be read.

        `--version` prints e.g. `ninfer-serve 2.0+ninfer-actkv-2.0 (nvcc 13.4.59,
        75 80 86 89 120a)`; 1.x builds print a bare semver. The call is cached by
        the caller, it costs one process start (CUDA init) per session.
        """
        try:
            out = subprocess.run([exe, "--version"], capture_output=True, timeout=30)
            text = _decode_console_bytes(out.stdout) + _decode_console_bytes(out.stderr)
            m = re.search(r"(\d+)\.(\d+)", text)
            if m:
                return (int(m.group(1)), int(m.group(2)))
        except Exception:
            pass
        return (0, 0)

    @classmethod
    def engine_version(cls):
        """Cached (major, minor) of the engine this session would launch."""
        if cls._engine_version is None:
            exe = cls.find_engine()
            cls._engine_version = cls._probe_exe_version(exe) if exe else (0, 0)
        return cls._engine_version

    @staticmethod
    def _scan_manifest(f, limit=64 * 1024 * 1024):
        """Find and decode the plain-JSON manifest of a v4 container.

        v4 (converter "ninfer-v4") keeps the object-name table and TOC right after
        the 32-byte header, so the manifest offset varies per artifact; it is still
        plain UTF-8 JSON though, starting at `{"components"`. Scan the header
        region and let the JSON decoder find the object end.
        """
        f.seek(0)
        blob = f.read(limit)
        idx = blob.find(b'{"components"')
        if idx < 0:
            return None
        text = blob[idx:].decode("utf-8", "replace")
        man, _end = json.JSONDecoder().raw_decode(text)
        return man

    @staticmethod
    def artifact_info(path):
        """Read a .ninfer container header: format version, model id, components.

        Layout: b"NINFER" + 0x00 + 1 version byte, then the manifest length as a
        little-endian uint64, then the UTF-8 manifest JSON. v2 artifacts (version
        byte 2) are refused by the 2.x engine; v3 adds the KVMem layouts and the
        Muse vision/dflash2 components, which is what the launch profile needs to
        know before deciding on --vision / --spec.
        """
        info = {"version": 0, "model_id": "", "metadata_name": "", "components": set(),
                "arch": "", "is_moe": False, "error": None}
        try:
            with open(path, "rb") as f:
                head = f.read(32)
                if len(head) < 16 or head[:6] != b"NINFER":
                    info["error"] = "not a NInfer container (magic mismatch)"
                    return info
                info["version"] = head[7]
                man = None
                if info["version"] >= 4:
                    # v4 把 manifest 藏在名字表/TOC 之后（偏移不再固定），并带
                    # converter="ninfer-v4"。它在文件头部几 MB 内仍是一段明文 JSON，
                    # 所以直接扫描 `{"components"` 再按长度解析，别按固定偏移硬读。
                    man = NInferManager._scan_manifest(f)
                    if man is None:
                        info["error"] = "v4 manifest not found in the header region"
                        return info
                if man is None:
                    jlen = int.from_bytes(head[8:16], "little")
                    if jlen <= 0 or jlen > 64 * 1024 * 1024:
                        info["error"] = f"manifest length out of range ({jlen})"
                        return info
                    # v3 在长度字段之后多出 16 字节内容摘要，JSON 从偏移 32 开始；
                    # v2 没有摘要，JSON 紧接偏移 16。读错偏移会把整段 manifest 解析成乱码，
                    # 表现为 "components 为空 / model_id 为空 / 族判定落到 generic"。
                    off = 32 if info["version"] >= 3 else 16
                    if len(head) < off:
                        head += f.read(off - len(head))
                    f.seek(off)
                    raw = f.read(jlen)
                    man = json.loads(raw.decode("utf-8", "replace"))
            info["metadata_name"] = str((man.get("metadata") or {}).get("name") or "")
            info["model_id"] = str((man.get("identity") or {}).get("model_id") or "")
            comps = set()
            cdict = man.get("components")
            if isinstance(cdict, dict):          # v3：{"components": {"text": {...}}}
                comps.update(str(k) for k in cdict)
            for obj in man.get("objects") or ():
                name = str(obj.get("name") or "")
                if "/" in name:
                    comps.add(name.split("/", 1)[0])
            info["components"] = comps
            # v3 把文本塔配置放在 components.text.config；用来区分 MoE 与稠密：
            # MoE 走 --expert-residency/--kv-resident，稠密给这些参数没有意义。
            cfg = {}
            if isinstance(cdict, dict) and isinstance(cdict.get("text"), dict):
                _t = cdict["text"].get("config")
                if isinstance(_t, dict):
                    cfg = _t
            if not cfg and isinstance(man.get("config"), dict):
                cfg = man["config"]
            tc = cfg.get("text_config") if isinstance(cfg.get("text_config"), dict) else cfg
            info["arch"] = str(tc.get("model_type") or "")
            info["is_moe"] = bool(tc.get("num_experts") or tc.get("num_local_experts")
                                  or tc.get("moe_intermediate_size"))
        except Exception as e:
            info["error"] = f"{type(e).__name__}: {e}"
        return info


    @classmethod
    def find_engine(cls):
        """Return the ninfer-serve.exe path for this GPU, or None.

        A 2.x multi-arch build (sm_75/80/86/89/120a in one binary, shipped as the
        ninfer-2.0 profile directory) runs on every supported card and wins.
        Otherwise the legacy per-architecture profile (ninfer-sm89 / sm120) must
        match this GPU's compute capability — an sm120 binary aborts on Ada with
        "requires compute capability 12.0", and an sm89 one aborts on Ampere.
        """
        if cls._detected_engine:
            return cls._detected_engine
        engine_root = cls.engine_dir()
        if not engine_root:
            return None
        cap = None
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"],
                capture_output=True, timeout=5,
            )
            caps = _decode_console_bytes(out.stdout).strip().splitlines()
            cap = float(caps[0].strip())
        except Exception:
            pass
        # 算力 → profile 名（12.0 -> ninfer-sm120, 8.6 -> ninfer-sm86 ...）。
        sm = int(round(cap * 10)) if cap is not None else 0
        cls._engine_cap = sm
        direct = os.path.join(engine_root, "ninfer-serve.exe")
        if os.path.exists(direct):
            # 多架构 2.x 单包：一份二进制覆盖 20/30/40/50 系，直接用它。
            if cls._probe_exe_version(direct) >= (2, 0):
                cls._detected_engine = direct
                return direct
            # 1.x：目录里直接放的引擎是作者按自己卡编译的自建构建，只能当兜底。
        candidates = []
        if sm:
            exact = os.path.join(engine_root, "ninfer-sm%d" % sm, "ninfer-serve.exe")
            if os.path.exists(exact):
                candidates.append(exact)
        if os.path.exists(direct) and direct not in candidates:
            candidates.append(direct)
        # 没有本卡算力的 profile 时，绝不跨代硬跑：sm89 二进制在 30 系 (8.6) 上
        # 会以 "requires compute capability 8.9" 直接 abort，且报错很晚才出现。
        if candidates:
            cls._detected_engine = candidates[0]
            return cls._detected_engine
        return None

    @classmethod
    def find_model(cls):
        """Return a *.ninfer model under ComfyUI/models/LLM, or None.

        Models sitting in the engine's own directory win the auto pick: a
        self-built engine is placed next to the artifact it was compiled for,
        while other artifacts in models/LLM may need a layout or architecture
        this engine cannot decode (nvfp4 needs SM120, PQ2 needs the ternary
        build, etc.).
        """
        if cls._detected_model:
            return cls._detected_model
        lst = cls.list_models()
        if not lst:
            return None
        engine_root = cls.engine_dir()
        if engine_root:
            try:
                root_abs = os.path.abspath(engine_root).lower()
            except Exception:
                root_abs = ""
            for _rel, abs_p in lst:
                try:
                    bar = os.path.abspath(abs_p).lower()
                except Exception:
                    continue
                if root_abs and os.path.dirname(bar).startswith(root_abs):
                    cls._detected_model = abs_p
                    return abs_p
        # 2.x 只认 v3 产物：先把手上的 v2 滤掉，别让默认档落在一个必然启动失败的
        # 文件上（老的三元/早期 .ninfer 都是 v2）。同族里优先 Muse，其次按路径。
        if cls.engine_version() >= (2, 0):
            v3 = []
            for rel, abs_p in lst:
                info = cls.artifact_info(abs_p)
                if not info.get("version") or info["version"] >= NINFER_ARTIFACT_MIN_VERSION:
                    v3.append((rel, abs_p,
                               0 if cls.model_family(abs_p, info) == "muse" else 1))
            if v3:
                v3.sort(key=lambda t: (t[2], t[0]))
                cls._detected_model = v3[0][1]
                return cls._detected_model
        cls._detected_model = lst[0][1]
        return cls._detected_model

    @classmethod
    def list_models(cls):
        """Return [(display_rel_path, absolute_path), ...] for every *.ninfer
        model under ComfyUI/models/LLM (recursive, sorted)."""
        out = []
        llm_root = os.path.join(folder_paths.models_dir, "LLM")
        if not os.path.isdir(llm_root):
            return out
        for root, _dirs, files in os.walk(llm_root):
            for f in sorted(files):
                if f.lower().endswith(".ninfer"):
                    abs_p = os.path.join(root, f)
                    rel = os.path.relpath(abs_p, llm_root).replace("\\", "/")
                    out.append((rel, abs_p))
        return out

    @classmethod
    def resolve_model(cls, model_path):
        """Accept a display rel path or absolute path; return absolute path."""
        if not model_path:
            return cls.find_model()
        p = str(model_path).replace("/", os.sep)
        if os.path.isabs(p):
            return p if os.path.exists(p) else None
        cand = os.path.join(folder_paths.models_dir, "LLM", p)
        return cand if os.path.exists(cand) else None

    @classmethod
    def _stop(cls, timeout=15.0):
        """Terminate the running ninfer-serve process (used for model switch)."""
        proc = cls._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout)
                except Exception:
                    pass
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    import subprocess as _sp
                    _sp.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                            capture_output=True, timeout=10)
                except Exception:
                    pass
        cls._proc = None
        cls._model_ids = []
        cls._active_profile = ""

    @classmethod
    def stop(cls):
        cls._stop()
        return {"ok": True}

    # ---------- health ----------
    @classmethod
    def health(cls, timeout=1.5):
        url = f"{cls.base_url()}/models"
        try:
            status, body = _blocking_get_json(url, timeout=timeout)
            data = json.loads(body)
            cls._model_ids = [m.get("id", "?") for m in data.get("data", [])]
            out = {"ok": True, "models": cls._model_ids}
            try:
                out.update(cls.profile())
            except Exception:
                pass
            return out
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @classmethod
    def models(cls):
        """Return model ids served by the (running) NInfer server."""
        h = cls.health(timeout=1.0)
        return h.get("models") or cls._model_ids

    # ---------- launch profile ----------
    @staticmethod
    def model_family(model_path, info=None):
        """'muse' / 'qwen' / 'generic' from the artifact identity or file name.

        v3 容器把模型名放在 metadata.name、架构放在 components.text.config.model_type，
        identity 一般是 null；只看 identity 会让 Bonsai/Qwen 系全落到 generic 档。
        """
        info = info or {}
        ident = " ".join(str(info.get(k) or "") for k in ("model_id", "metadata_name"))
        name = (ident + " " + os.path.basename(model_path or "")).lower()
        arch = str(info.get("arch") or "").lower()
        if "muse" in name or "glimmer" in name:
            return "muse"
        if ("qwen" in name or "qwen" in arch or arch.startswith("qwen")
                or "bonsai" in name or "ternary" in name):
            return "qwen"
        return "generic"

    @classmethod
    def artifact_compat(cls, model):
        """Can this engine version actually load this .ninfer artifact?

        Returns (ok, message). 1.x engines only know v2 containers; 2.x only
        loads v3 (a v2 file aborts with "NInfer v2 artifact is not supported"
        before any weights are touched). Callers use this to refuse up-front
        and to keep the workbench from advertising an unloadable model.
        """
        if not model:
            return False, "No *.ninfer model found."
        info = cls.artifact_info(model)
        ver = info.get("version")
        if not ver:
            return False, (f"{os.path.basename(model)} is not a readable NInfer container "
                           "(missing the NINFER header/manifest).")
        eng = cls.engine_version()
        name = os.path.basename(model)
        if eng >= (2, 0) and ver < NINFER_ARTIFACT_MIN_VERSION:
            return False, (f"{name} is a v{ver} NInfer artifact; the {eng[0]}.{eng[1]} engine "
                           f"only loads v{NINFER_ARTIFACT_MIN_VERSION}. Re-convert the GGUF with "
                           "the gguf-ninfer-tool 2.2 that ships with the 2.0 release "
                           "(upgrade_ninfer_v2_to_v3.py only covers the seven official v2 "
                           "inputs). The artifact was left untouched.")
        if eng and eng < (2, 0) and ver > 2:
            return False, (f"{name} is a v{ver} NInfer artifact; the {eng[0]}.{eng[1]} engine "
                           "only loads v2. Drop the 2.0 engine into engine/ninfer-2.0/.")
        return True, ""

    @classmethod
    def preview_profile(cls, model=None):
        """What profile would start now? For /api/models cards and logs."""
        model = model or cls.find_model()
        info = cls.artifact_info(model) if model else {}
        ok, msg = cls.artifact_compat(model) if model else (False, "No *.ninfer model found.")
        engine = cls.find_engine()
        label = ""
        argv = []
        if not engine:
            ok, msg = False, ("ninfer-serve.exe not found. Drop the 2.0 multi-arch package into "
                              "custom_nodes/BSAI-FLUX3-ComfyUI/engine/ninfer-2.0/ or set "
                              "BSAI_NINFER_ENGINE_DIR.")
        if ok and engine:
            try:
                argv, label = cls.launch_profile(engine, model, cls._active_port or 0)
            except Exception as e:
                ok, msg = False, f"launch_profile failed: {e}"
        return {
            "engine_version": ".".join(str(v) for v in cls.engine_version()),
            "model": os.path.basename(model) if model else "",
            "model_path": str(model) if model else None,
            "artifact_version": info.get("version"),
            "family": cls.model_family(model, info) if model else "",
            "loadable": ok,
            "reason": msg,
            "profile": label,
            "argv": argv,
            "port": cls._active_port or 0,
            "live": bool(cls._active_port and cls._proc is not None
                         and cls._proc.poll() is None),
        }

    @classmethod
    def launch_profile(cls, engine, model, port):
        """Build (argv, profile_label) for this engine version + artifact.

        2.x profiles come straight from the upstream ninfer-actkv 2.0 recipes:
          - Muse-Glimmer 1.5 30B: 512K context, int8 KV + KVMem (36,834-token
            device window + 12 GiB host tier), DFlash2 7 drafts, vision and the
            token embedding in mapped host RAM — the "16G 卡跑 512K" recipe.
          - Qwen4-35B-A3B: host experts with an auto GPU cache, rk8v4 KV,
            4096 KV positions resident, DFlash2 4 drafts, automatic prefill
            chunk (1024 in 2.0, up from the fixed 256 of 1.9).
          - generic: safe defaults plus whatever components the artifact carries.
        1.x keeps the historical 32K fp8 argument set — its CLI has no KVMem,
        no --expert-residency and no dflash2.
        """
        info = cls.artifact_info(model)
        fam = cls.model_family(model, info)
        comps = info.get("components") or set()
        has_vision = "vision" in comps
        has_dflash2 = "dflash2" in comps
        has_mtp = "mtp" in comps
        # v3 的 identity 为 null，模型名在 metadata.name（如 ternary-bonsai-2-27b）；
        # 用它当 --model-id，/v1/models 里看到的就是真名，而不是笼统的 bsai-qwen。
        model_id = (info.get("model_id") or info.get("metadata_name")
                    or ("bsai-" + fam))
        ver = cls.engine_version()
        args = [engine, model, "--host", NINFER_HOST, "--port", str(port),
                "--model-id", model_id]
        if ver < (2, 0):
            args += ["--max-context", "32768", "--kv-capacity", "32768",
                     "--max-concurrency", "1", "--kv-dtype", "fp8",
                     "--default-max-tokens", "32768"]
            if has_vision:
                args.append("--vision")
            if not NINFER_THINKING:
                args.append("--no-thinking")
            return args, f"1.x/{fam}"
        if fam == "muse":
            args += ["--max-context", str(NINFER_MUSE_CTX),
                     "--kv-dtype", "int8",
                     "--kvmem-budget", "36834", "--kvmem-gen-reserve", "2048",
                     "--kvmem-host-mib", str(NINFER_MUSE_HOST_KV_MIB), "--kvmem-keep",
                     "--embedding-residency", "host", "--device-state-slots", "0"]
            # prefill 分块：上游 16G 配方固定 256（128 的整数倍）。大显存机器可以
            # 用 BSAI_NINFER_PREFILL_CHUNK=1024 换预填充速度，峰值显存也会更高。
            _chunk = os.environ.get("BSAI_NINFER_PREFILL_CHUNK", "").strip() or "256"
            if _chunk.isdigit():
                args += ["--prefill-chunk", _chunk]
            if has_vision:
                args += ["--vision", "--vision-residency", "overlay",
                         "--vision-max-merged", "16384"]
            if has_dflash2:
                args += ["--spec", "dflash2", "--draft-tokens", "7",
                         "--draft-kv-dtype", "bf16"]
            elif has_mtp:
                args += ["--spec", "mtp", "--draft-tokens", "3"]
            args += ["--temperature", "1.0", "--top-p", "0.95", "--top-k", "64",
                     "--min-p", "0.0"]
            if not NINFER_THINKING:
                args.append("--no-thinking")
            return args, ("2.x/muse/512K" + ("/vision" if has_vision else "")
                          + ("/dflash2" if has_dflash2 else ""))
        if fam == "qwen":
            # 稠密（如 Ternary-Bonsai-2 27B / PQ2 三元）：没有专家可驻留，
            # --expert-residency / --expert-cache-mib / --kv-resident 全部无意义，
            # 硬塞只会让引擎按 MoE 口径分配显存。给 int8 KV + 自动容量即可。
            if not info.get("is_moe"):
                args += ["--max-context", str(NINFER_CTX), "--kv-dtype", "int8"]
                if has_vision:
                    args += ["--vision", "--vision-residency", "overlay",
                             "--vision-max-merged", "16384"]
                if has_dflash2:
                    args += ["--spec", "dflash2", "--draft-tokens", "4",
                             "--draft-kv-dtype", "bf16"]
                elif has_mtp:
                    args += ["--spec", "mtp", "--draft-tokens", "3"]
                args += ["--temperature", "0.7", "--top-p", "0.9", "--top-k", "20",
                         "--min-p", "0.0"]
                if not NINFER_THINKING:
                    args.append("--no-thinking")
                return args, ("2.x/qwen-dense/int8KV" + ("/vision" if has_vision else "")
                              + ("/dflash2" if has_dflash2 else ""))
            args += ["--max-context", str(NINFER_CTX),
                     "--expert-residency", "host", "--expert-cache-mib", "auto",
                     "--kv-dtype", "rk8v4",
                     "--kv-resident", "4096", "--host-kv-mib", "8192",
                     # 专家挂在主机内存时 Windows 上默认是 eager 解码，--cuda-graph
                     # 才会把 decode 也套上 CUDA Graph（2.0 的提速主要靠这一步）。
                     "--cuda-graph"]
            if has_vision:
                args += ["--vision", "--vision-residency", "overlay",
                         "--vision-max-merged", "16384"]
            if has_dflash2:
                args += ["--spec", "dflash2", "--draft-tokens", "4",
                         "--draft-kv-dtype", "bf16"]
            elif has_mtp:
                args += ["--spec", "mtp", "--draft-tokens", "3"]
            args += ["--temperature", "0.9", "--top-p", "0.95", "--top-k", "20",
                     "--min-p", "0.0", "--presence-penalty", "0.3"]
            if not NINFER_THINKING:
                args.append("--no-thinking")
            return args, ("2.x/qwen/KVMem" + ("/vision" if has_vision else "")
                          + ("/dflash2" if has_dflash2 else ""))
        args += ["--max-context", str(min(NINFER_CTX, 32768)),
                 "--default-max-tokens", str(min(NINFER_CTX, 32768))]
        if has_vision:
            args += ["--vision", "--vision-residency", "overlay"]
        if has_dflash2:
            args += ["--spec", "dflash2", "--draft-tokens", "4"]
        elif has_mtp:
            args += ["--spec", "mtp", "--draft-tokens", "3"]
        if not NINFER_THINKING:
            args.append("--no-thinking")
        return args, ("2.x/generic" + ("/vision" if has_vision else ""))

    @classmethod
    def profile(cls):
        """Current launch profile label + engine version, for the workbench."""
        vers = ".".join(str(v) for v in (cls._engine_version or (0, 0)))
        return {
            "engine_version": vers,
            "profile": cls._active_profile,
            "model": os.path.basename(cls._active_model_path or ""),
            "port": cls._active_port,
        }

    # ---------- ensure running (auto-start + wait) ----------
    @classmethod
    def ensure_running(cls, wait_timeout=180.0, poll_interval=2.0, model_path=None):
        """Block until our NInfer server is reachable; spawn it if needed.
        model_path: optional absolute (or LLM-relative) path to a specific
        .ninfer model; switching to a different model restarts the engine."""
        target = cls.resolve_model(model_path)
        if target is None:
            target = cls.find_model()
        # If we already own a port with a live service and the same model, done.
        if (cls._active_port and cls._active_model_path == target
                and cls.health(timeout=1.0).get("ok")):
            return True, f"already_running @{cls._active_port} ({os.path.basename(target)})"
        with cls._lock:
            # Re-probe under the lock (avoid double spawn).
            if (cls._active_port and cls._active_model_path == target
                    and cls.health(timeout=1.0).get("ok")):
                return True, f"already_running @{cls._active_port} ({os.path.basename(target)})"
            engine = cls.find_engine()
            if not engine:
                sm = getattr(cls, "_engine_cap", 0) or 0
                if sm and 75 <= sm <= 89 and not os.path.exists(os.path.join(
                        cls.engine_dir() or "", "ninfer-sm%d" % sm, "ninfer-serve.exe")):
                    return False, ("This GPU has compute capability sm_%d, but only legacy NInfer 1.x "
                                   "per-architecture builds (ninfer-sm89 / ninfer-sm120) were found, and a "
                                   "cross-generation binary aborts right after loading. Drop the 2.0 "
                                   "multi-arch package (engine/ninfer-2.0/, sm_75/80/86/89/120a in one "
                                   "binary) into custom_nodes/BSAI-FLUX3-ComfyUI/engine/, or use the "
                                   "'llama.cpp (local GGUF)' backend of the BSAI Qwen/Prompt nodes."
                                   % sm)
                return False, ("ninfer-serve.exe not found. The NInfer engine is too large to ship with the "
                               "plugin: install the ComfyUI-AIManzi-MultimodalPrompt plugin (it bundles "
                               "engine/), or put the engine/ folder into "
                               "custom_nodes/BSAI-FLUX3-ComfyUI/engine, or set BSAI_NINFER_ENGINE_DIR to it.")
            model = target or cls.find_model()
            if not model:
                return False, "No *.ninfer model found. Put the .ninfer model under ComfyUI/models/LLM."
            # 2.x 只认 v3 产物：v2 会以 "NInfer v2 artifact is not supported" 在
            # 加载权重前就退出，这里先读容器头把话说清楚，别让用户等一次崩溃再看日志。
            _ok, _why = cls.artifact_compat(model)
            if not _ok:
                return False, _why
            # Switching models: stop the current engine first.
            if cls._proc is not None and cls._proc.poll() is None:
                if cls._active_model_path != model:
                    print(f"[BSAI-LLM-Strata] NInfer 切换模型: "
                          f"{os.path.basename(cls._active_model_path or '?')} -> {os.path.basename(model)}")
                    cls._stop()
                    time.sleep(2)
            port = cls._resolve_free_port()
            # Kill any leftover ninfer from a previous ComfyUI session that is
            # still holding VRAM (otherwise the new launch fails with OOM).
            cls._kill_orphans()
            cls._release_comfy_vram()
            command, profile = cls.launch_profile(engine, model, port)
            cls._active_profile = profile
            cls._active_model_path = model
            print(f"[BSAI-LLM-Strata] NInfer 启动档位: {profile} | {os.path.basename(model)}")
            engine_root = cls.engine_dir() or ""
            env = os.environ.copy()
            env["PATH"] = (os.path.dirname(engine) + os.pathsep
                           + os.path.join(engine_root, "runtime") + os.pathsep
                           + env.get("PATH", ""))
            log_path = os.path.join(_PLUGIN_DIR, "ninfer-startup.log")
            try:
                with open(log_path, "a", encoding="utf-8") as lf:
                    lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} BSAI start @{port} "
                             f"model={os.path.basename(model)} ---\n")
                    cls._proc = subprocess.Popen(
                        command, cwd=engine_root or os.path.dirname(engine), env=env,
                        stdout=lf, stderr=subprocess.STDOUT,
                    )
            except Exception as e:
                return False, f"failed to start ninfer: {type(e).__name__}: {e}"
            deadline = time.time() + wait_timeout
            while time.time() < deadline:
                time.sleep(poll_interval)
                h = cls.health(timeout=2.0)
                if h.get("ok"):
                    print(f"[BSAI-LLM-Strata] NInfer 引擎就绪 @{port}: {h.get('models')}")
                    return True, f"started_and_ready @{port}"
                if cls._proc.poll() is not None:
                    try:
                        tail = open(log_path, encoding="utf-8", errors="replace").read().splitlines()[-15:]
                    except Exception:
                        tail = []
                    return False, "The NInfer process exited. Engine log:\n" + "\n".join(tail)
            return False, f"timed out waiting for NInfer to start ({wait_timeout:.0f}s)"

    @staticmethod
    def _kill_orphans():
        """Kill any leftover ninfer-serve.exe from our engine directory.

        ComfyUI restarts don't terminate child processes; a previous session's
        ninfer can still hold 7-15 GB VRAM and cause the next launch to fail
        with 'model weights require X bytes but only Y free'. We only kill
        processes whose exe lives under our engine dir, never user services.
        """
        try:
            import psutil  # type: ignore
        except ImportError:
            return
        engine_root = NInferManager.engine_dir()
        if not engine_root:
            return
        killed = []
        for proc in psutil.process_iter(["name", "exe"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if name != "ninfer-serve.exe":
                    continue
                exe = proc.info.get("exe") or ""
                if engine_root.lower() in exe.lower():
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except Exception:
                        proc.kill()
                        proc.wait(timeout=10)
                    killed.append(proc.pid)
            except Exception:
                continue
        if killed:
            print(f"[BSAI-LLM-Strata] NInfer orphan processes killed: {killed}")
            time.sleep(1.0)

    @staticmethod
    def _release_comfy_vram():
        """Unload ComfyUI models so the ~16GB ninfer runtime can load."""
        try:
            import comfy.model_management as mm
            mm.unload_all_models()
            try:
                mm.soft_empty_cache(True)
            except TypeError:
                mm.soft_empty_cache()
        except Exception:
            pass
        try:
            import gc
            gc.collect()
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                try:
                    torch.cuda.ipc_collect()
                except Exception:
                    pass
        except Exception:
            pass

    # ---------- HTTP call ----------
    @staticmethod
    def chat(messages, model=None, max_tokens=8192, temperature=0.7, timeout=600):
        """POST /v1/chat/completions to the local NInfer server (OpenAI-compatible)."""
        if not model:
            mids = NInferManager.models()
            model = mids[0] if mids else "default"
        url = f"{NInferManager.base_url()}/chat/completions"
        body = json.dumps({
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }).encode("utf-8")
        status, raw = _blocking_post_json(url, body, timeout=timeout)
        if status >= 400:
            raise RuntimeError(f"NInfer HTTP {status}: {raw[:300]}")
        return json.loads(raw)


# ---------------------------------------------------------------------------
# NemotronManager — local llama.cpp engine for NVIDIA Nemotron 3.5 Bolt 74B-A9B
#
# 与 Strata / NInfer 并列的第三个本地 LLM 引擎选项。llama.cpp (v0.7.0+) 已内置
# Nemotron Bolt / Nemotron Super 3.5 VL 支持；模型 GGUFs 由用户自行下载到
# ComfyUI/models/LLM/Nemotron/。本管理器自动发现 llama-server.exe 与模型文件，
# 在 127.0.0.1:8085 启动 OpenAI 兼容服务。
# ---------------------------------------------------------------------------
class NemotronManager:
    """Auto-discover llama-server.exe + Nemotron GGUF model, start it on
    127.0.0.1:8085 and health-check /v1/models. OpenAI-compatible protocol,
    same as Strata / NInfer — any BSAI node can route to it."""

    _lock = threading.Lock()
    _proc = None
    _detected_engine = None
    _detected_model = None
    _detected_mmproj = None
    _model_ids = []
    _active_model_path = None

    # ---------- discovery ----------
    @classmethod
    def llama_dir(cls):
        """Directory that contains llama-server.exe (bundled, next to models,
        or the shared custom_nodes/BSAI-llama.cpp runtime)."""
        bundled = os.path.join(_PLUGIN_DIR, "Nemotron", "llama.cpp")
        if os.path.isdir(bundled):
            return bundled
        model_side = os.path.join(NEMOTRON_MODEL_DIR, "llama.cpp")
        if os.path.isdir(model_side):
            return model_side
        # 整合包共享 llama.cpp：custom_nodes/BSAI-llama.cpp 或 custom_nodes/llama.cpp
        for rel in ("BSAI-llama.cpp", "llama.cpp"):
            cand = os.path.join(_CUSTOM_NODES_ROOT, rel)
            if os.path.isdir(cand):
                return _bsai_engine_dir(cand)
        return bundled

    @classmethod
    def find_engine(cls):
        """Return the llama-server.exe path, or None."""
        if cls._detected_engine:
            return cls._detected_engine
        exe = os.path.join(cls.llama_dir(), "llama-server.exe")
        if os.path.exists(exe):
            cls._detected_engine = exe
            return exe
        return None

    @classmethod
    def list_models(cls):
        """Return [(display_rel_path, absolute_path, kind), ...] for every
        *.gguf under models/LLM/Nemotron. kind: 'model' or 'mmproj'."""
        out = []
        if not os.path.isdir(NEMOTRON_MODEL_DIR):
            return out
        for root, _dirs, files in os.walk(NEMOTRON_MODEL_DIR):
            for f in sorted(files):
                if not f.lower().endswith(".gguf"):
                    continue
                low = f.lower()
                abs_p = os.path.join(root, f)
                rel = os.path.relpath(abs_p, NEMOTRON_MODEL_DIR).replace("\\", "/")
                if "mmproj" in low:
                    out.append((rel, abs_p, "mmproj"))
                else:
                    out.append((rel, abs_p, "model"))
        return out

    @classmethod
    def find_model(cls):
        """Return the first non-mmproj GGUF (the main model), or None."""
        if cls._detected_model:
            return cls._detected_model
        for rel, abs_p, kind in cls.list_models():
            if kind == "model":
                cls._detected_model = abs_p
                return abs_p
        return None

    @classmethod
    def find_mmproj(cls):
        """Return the mmproj-*.gguf vision projector, or None."""
        if cls._detected_mmproj:
            return cls._detected_mmproj
        for rel, abs_p, kind in cls.list_models():
            if kind == "mmproj":
                cls._detected_mmproj = abs_p
                return abs_p
        return None

    # ---------- health ----------
    @classmethod
    def health(cls, timeout=1.5):
        url = f"http://{NEMOTRON_HOST}:{NEMOTRON_PORT}/v1/models"
        try:
            status, body = _blocking_get_json(url, timeout=timeout)
            data = json.loads(body)
            cls._model_ids = [m.get("id", "?") for m in data.get("data", [])]
            return {"ok": True, "models": cls._model_ids}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @classmethod
    def models(cls):
        """Return model ids served by the (running) Nemotron server."""
        h = cls.health(timeout=1.0)
        return h.get("models") or cls._model_ids

    @classmethod
    def base_url(cls):
        return NEMOTRON_BASE_URL

    @classmethod
    def resolve_model(cls, model_path):
        """Resolve a display name inside models/LLM/Nemotron; anything else is refused.

        Absolute paths, drive-rooted text, network shares and `..` segments are rejected
        before any filesystem call, and the resolved realpath has to stay under
        NEMOTRON_MODEL_DIR, so a caller can never point llama-server at an arbitrary file."""
        if not model_path:
            return cls.find_model()
        raw = str(model_path).strip()
        if not raw:
            return cls.find_model()
        norm = raw.replace("/", os.sep)
        low = norm.lower()
        blocked = (
            norm.startswith(("\\", "/"))          # UNC share or rooted path
            or low.startswith("\\\\")
            or (len(low) > 1 and low[1] == ":")   # drive-rooted
            or ".." in norm.split(os.sep)         # traversal
            or os.path.isabs(norm)
        )
        if blocked:
            print(f"[BSAI-LLM-Strata] Nemotron model {raw!r} rejected: only a name inside "
                  f"models/LLM/Nemotron may be selected.")
            return None
        cand = os.path.join(NEMOTRON_MODEL_DIR, norm)
        try:
            base = os.path.realpath(NEMOTRON_MODEL_DIR)
            real = os.path.realpath(cand)
            if os.path.commonpath([base, real]) != base:
                print(f"[BSAI-LLM-Strata] Nemotron model {raw!r} rejected: it resolves outside "
                      f"{NEMOTRON_MODEL_DIR}.")
                return None
        except Exception:
            return None
        return real if os.path.isfile(real) else None

    # ---------- ensure running (auto-start + wait) ----------
    @classmethod
    def ensure_running(cls, wait_timeout=300.0, poll_interval=2.0, model_path=None):
        """Block until the Nemotron llama.cpp server is reachable on 8085;
        spawn llama-server.exe if not running (auto-detect model + mmproj).
        model_path: optional rel/abs GGUF path; switching restarts the server."""
        target = cls.resolve_model(model_path)
        if target is None:
            target = cls.find_model()
        # If already serving the requested model, done.
        _h = cls.health(timeout=1.0)
        if (cls._proc is not None and cls._proc.poll() is None
                and cls._active_model_path == target
                and _h.get("ok") and _h.get("models")):
            return True, f"already_running ({os.path.basename(target or '?')})"
        with cls._lock:
            _h2 = cls.health(timeout=1.0)
            if (cls._proc is not None and cls._proc.poll() is None
                    and cls._active_model_path == target
                    and _h2.get("ok") and _h2.get("models")):
                return True, f"already_running ({os.path.basename(target or '?')})"
            engine = cls.find_engine()
            if not engine:
                return False, ("llama-server.exe not found. Put the llama.cpp runtime into "
                               "BSAI-LLM-Strata/Nemotron/llama.cpp/ (or models/LLM/Nemotron/llama.cpp/).")
            model = target or cls.find_model()
            if not model:
                return False, ("No Nemotron GGUF model found. Download the model into "
                               "ComfyUI/models/LLM/Nemotron/ (for example NVIDIA-Nemotron-3.5-Bolt-74B-A9B-24GB.gguf).")
            mmproj = cls.find_mmproj()
            # Switching model / restart: stop the current server first.
            if cls._proc is not None and cls._proc.poll() is None:
                if cls._active_model_path != model:
                    print(f"[BSAI-LLM-Strata] Nemotron 切换模型: "
                          f"{os.path.basename(cls._active_model_path or '?')} -> {os.path.basename(model)}")
                    cls._stop()
                    time.sleep(2)
            command = [
                engine,
                "-m", model,
                "--host", NEMOTRON_HOST,
                "--port", str(NEMOTRON_PORT),
                "-c", str(NEMOTRON_DEFAULT_CONTEXT),
                "-ngl", "99",
                # Flash Attention：RTX 50 系（Blackwell）上自动选择最快实现
                "-fa", "on",
                # KV 缓存 8bit 量化：KV 显存减半、带宽压力大降，提速最明显
                "-ctk", "q8_0",
                "-ctv", "q8_0",
                # 更大的批/微批大小加速 prompt 预填充阶段
                "-b", "4096",
                "-ub", "2048",
                "--jinja",
                "--parallel", "1",
                "--alias", NEMOTRON_DEFAULT_ALIAS,
            ]
            if mmproj:
                command += ["--mmproj", mmproj]
            cls._active_model_path = model
            env = os.environ.copy()
            env["PATH"] = (os.path.dirname(engine) + os.pathsep + env.get("PATH", ""))
            log_path = os.path.join(_PLUGIN_DIR, "nemotron-startup.log")
            try:
                with open(log_path, "a", encoding="utf-8") as lf:
                    lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} BSAI Nemotron start @{NEMOTRON_PORT} "
                             f"model={os.path.basename(model)} "
                             f"mmproj={os.path.basename(mmproj) if mmproj else 'none'} ---\n")
                    cls._proc = subprocess.Popen(command, cwd=os.path.dirname(engine), env=env,
                                                 stdout=lf, stderr=subprocess.STDOUT)
            except Exception as e:
                return False, f"failed to start llama-server: {type(e).__name__}: {e}"
            deadline = time.time() + wait_timeout
            while time.time() < deadline:
                time.sleep(poll_interval)
                h = cls.health(timeout=2.0)
                if h.get("ok") and h.get("models"):
                    print(f"[BSAI-LLM-Strata] Nemotron 引擎就绪 @{NEMOTRON_PORT}: {h.get('models')}")
                    return True, f"started_and_ready @{NEMOTRON_PORT}"
                if cls._proc.poll() is not None:
                    try:
                        tail = open(log_path, encoding="utf-8", errors="replace").read().splitlines()[-15:]
                    except Exception:
                        tail = []
                    return False, "The llama-server process exited. Engine log:\n" + "\n".join(tail)
            return False, f"timed out waiting for Nemotron to start ({wait_timeout:.0f}s). See nemotron-startup.log."

    @classmethod
    def _stop(cls, timeout=15.0):
        """Terminate the running llama-server process."""
        proc = cls._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout)
                except Exception:
                    pass
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=10)
                except Exception:
                    pass
        cls._proc = None
        cls._model_ids = []

    @classmethod
    def stop(cls):
        cls._stop()
        return {"ok": True}

    # ---------- HTTP call ----------
    @staticmethod
    def chat(messages, model=None, max_tokens=4096, temperature=0.7, timeout=600):
        """POST /v1/chat/completions to the local Nemotron server (OpenAI-compatible)."""
        if not model:
            mids = NemotronManager.models()
            model = mids[0] if mids else NEMOTRON_DEFAULT_ALIAS
        url = f"{NEMOTRON_BASE_URL}/chat/completions"
        body = json.dumps({
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }).encode("utf-8")
        status, raw = _blocking_post_json(url, body, timeout=timeout)
        if status >= 400:
            raise RuntimeError(f"Nemotron HTTP {status}: {raw[:300]}")
        return json.loads(raw)


class FlintManager:
    """Auto-discover llama-server.exe + Flint GGUF model, start it on
    127.0.0.1:8082 and health-check /v1/models. OpenAI-compatible protocol,
    same as Strata / NInfer / Nemotron — any BSAI node can route to it."""

    _lock = threading.Lock()
    _proc = None
    _detected_engine = None
    _detected_model = None
    _model_ids = []
    _active_model_path = None

    # ---------- discovery ----------
    @classmethod
    def llama_dir(cls):
        """Directory that contains llama-server.exe.

        Lookup order:
          1) BSAI-LLM-Strata/flint/llama.cpp/        (bundled with this plugin)
          2) models/LLM/flint/llama.cpp/              (next to the model files)
          3) custom_nodes/BSAI-llama.cpp/             (整合包共享 llama.cpp)
          4) custom_nodes/llama.cpp/
          5) <integration root>/BSAI-llama.cpp/
          6) <integration root>/llama.cpp/
        """
        bundled = os.path.join(_PLUGIN_DIR, "flint", "llama.cpp")
        if os.path.isdir(bundled):
            return bundled
        model_side = os.path.join(FLINT_MODEL_DIR, "llama.cpp")
        if os.path.isdir(model_side):
            return model_side
        # 整合包共享 llama.cpp：custom_nodes/BSAI-llama.cpp 或 custom_nodes/llama.cpp
        for rel in ("BSAI-llama.cpp", "llama.cpp"):
            cand = os.path.join(_CUSTOM_NODES_ROOT, rel)
            if os.path.isdir(cand):
                return _bsai_engine_dir(cand)
        # 整合包根：本文件位于 <root>/ComfyUI/custom_nodes/BSAI-LLM-Strata/strata_manager.py
        integration_root = os.path.dirname(os.path.dirname(os.path.dirname(_PLUGIN_DIR)))
        for rel in ("BSAI-llama.cpp", "llama.cpp"):
            cand = os.path.join(integration_root, rel)
            if os.path.isdir(cand):
                return _bsai_engine_dir(cand)
        return bundled

    @classmethod
    def find_engine(cls):
        """Return the llama-server.exe path, or None."""
        if cls._detected_engine:
            return cls._detected_engine
        exe = os.path.join(cls.llama_dir(), "llama-server.exe")
        if os.path.exists(exe):
            cls._detected_engine = exe
            return exe
        return None

    @classmethod
    def list_models(cls):
        """Return [(display_rel_path, absolute_path), ...] for every *.gguf
        model under models/LLM/flint (recursive, sorted)."""
        out = []
        if not os.path.isdir(FLINT_MODEL_DIR):
            return out
        for root, _dirs, files in os.walk(FLINT_MODEL_DIR):
            for f in sorted(files):
                if not f.lower().endswith(".gguf"):
                    continue
                if "mmproj" in f.lower():
                    continue
                abs_p = os.path.join(root, f)
                rel = os.path.relpath(abs_p, FLINT_MODEL_DIR).replace("\\", "/")
                out.append((rel, abs_p))
        return out

    @classmethod
    def find_model(cls):
        """Return the first GGUF model, or None."""
        if cls._detected_model:
            return cls._detected_model
        for rel, abs_p in cls.list_models():
            cls._detected_model = abs_p
            return abs_p
        return None

    # ---------- health ----------
    @classmethod
    def health(cls, timeout=1.5):
        url = f"http://{FLINT_HOST}:{FLINT_PORT}/v1/models"
        try:
            status, body = _blocking_get_json(url, timeout=timeout)
            data = json.loads(body)
            cls._model_ids = [m.get("id", "?") for m in data.get("data", [])]
            return {"ok": True, "models": cls._model_ids}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @classmethod
    def models(cls):
        """Return model ids served by the (running) Flint server."""
        h = cls.health(timeout=1.0)
        return h.get("models") or cls._model_ids

    @classmethod
    def base_url(cls):
        return FLINT_BASE_URL

    @classmethod
    def resolve_model(cls, model_path):
        """Accept a display rel path or absolute path; return absolute path."""
        if not model_path:
            return cls.find_model()
        p = str(model_path).replace("/", os.sep)
        if os.path.isabs(p):
            return p if os.path.exists(p) else None
        cand = os.path.join(FLINT_MODEL_DIR, p)
        return cand if os.path.exists(cand) else None

    # ---------- ensure running (auto-start + wait) ----------
    @classmethod
    def ensure_running(cls, wait_timeout=300.0, poll_interval=2.0, model_path=None):
        """Block until the Flint llama.cpp server is reachable on 8082;
        spawn llama-server.exe if not running.
        model_path: optional rel/abs GGUF path; switching restarts the server."""
        target = cls.resolve_model(model_path)
        if target is None:
            target = cls.find_model()
        _h = cls.health(timeout=1.0)
        if (cls._proc is not None and cls._proc.poll() is None
                and cls._active_model_path == target
                and _h.get("ok") and _h.get("models")):
            return True, f"already_running ({os.path.basename(target or '?')})"
        with cls._lock:
            _h2 = cls.health(timeout=1.0)
            if (cls._proc is not None and cls._proc.poll() is None
                    and cls._active_model_path == target
                    and _h2.get("ok") and _h2.get("models")):
                return True, f"already_running ({os.path.basename(target or '?')})"
            engine = cls.find_engine()
            if not engine:
                return False, ("llama-server.exe not found. Put the llama.cpp runtime into "
                               "BSAI-LLM-Strata/flint/llama.cpp/, models/LLM/flint/llama.cpp/, "
                               "or BSAI-llama.cpp/ / llama.cpp/ at the portable package root.")
            model = target or cls.find_model()
            if not model:
                return False, ("No Flint GGUF model found. Download the model into "
                               "ComfyUI/models/LLM/flint/ (for example flint-UD-Q4_K_XL.gguf).")
            if cls._proc is not None and cls._proc.poll() is None:
                if cls._active_model_path != model:
                    print(f"[BSAI-LLM-Strata] Flint 切换模型: "
                          f"{os.path.basename(cls._active_model_path or '?')} -> {os.path.basename(model)}")
                    cls._stop()
                    time.sleep(2)
            command = [
                engine,
                "-m", model,
                "--host", FLINT_HOST,
                "--port", str(FLINT_PORT),
                "-c", str(FLINT_DEFAULT_CONTEXT),
                "-ngl", "99",
                "-fa", "auto",
                "--jinja",
                "--parallel", "1",
                "--alias", FLINT_DEFAULT_ALIAS,
                "--temp", "0.6", "--top-p", "0.95", "--top-k", "20",
                "--repeat-penalty", "1.05",
                "-n", str(FLINT_DEFAULT_CONTEXT),
            ]
            cls._active_model_path = model
            env = os.environ.copy()
            env["PATH"] = (os.path.dirname(engine) + os.pathsep + env.get("PATH", ""))
            log_path = os.path.join(_PLUGIN_DIR, "flint-startup.log")
            try:
                with open(log_path, "a", encoding="utf-8") as lf:
                    lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} BSAI Flint start @{FLINT_PORT} "
                             f"model={os.path.basename(model)} ---\n")
                    cls._proc = subprocess.Popen(command, cwd=os.path.dirname(engine), env=env,
                                                 stdout=lf, stderr=subprocess.STDOUT)
            except Exception as e:
                return False, f"failed to start llama-server: {type(e).__name__}: {e}"
            deadline = time.time() + wait_timeout
            while time.time() < deadline:
                time.sleep(poll_interval)
                h = cls.health(timeout=2.0)
                if h.get("ok") and h.get("models"):
                    print(f"[BSAI-LLM-Strata] Flint 引擎就绪 @{FLINT_PORT}: {h.get('models')}")
                    return True, f"started_and_ready @{FLINT_PORT}"
                if cls._proc.poll() is not None:
                    try:
                        tail = open(log_path, encoding="utf-8", errors="replace").read().splitlines()[-15:]
                    except Exception:
                        tail = []
                    return False, "The llama-server process exited. Engine log:\n" + "\n".join(tail)
            return False, f"timed out waiting for Flint to start ({wait_timeout:.0f}s). See flint-startup.log."

    @classmethod
    def _stop(cls, timeout=15.0):
        """Terminate the running llama-server process."""
        proc = cls._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout)
                except Exception:
                    pass
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=10)
                except Exception:
                    pass
        cls._proc = None
        cls._model_ids = []

    @classmethod
    def stop(cls):
        cls._stop()
        return {"ok": True}

    # ---------- HTTP call ----------
    @staticmethod
    def chat(messages, model=None, max_tokens=4096, temperature=0.7, timeout=600):
        """POST /v1/chat/completions to the local Flint server (OpenAI-compatible)."""
        if not model:
            mids = FlintManager.models()
            model = mids[0] if mids else FLINT_DEFAULT_ALIAS
        url = f"{FLINT_BASE_URL}/chat/completions"
        body = json.dumps({
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }).encode("utf-8")
        status, raw = _blocking_post_json(url, body, timeout=timeout)
        if status >= 400:
            raise RuntimeError(f"Flint HTTP {status}: {raw[:300]}")
        return json.loads(raw)


# ---------------------------------------------------------------------------
# Qwen4-35B-A3B: 第六个本地 LLM 引擎（llama.cpp 原生，qwen4exp 架构 + MTP）。
#
#   - 模型: ComfyUI/models/LLM 下的 Qwen4 *.gguf（分片只扫 00001-of-）
#   - 引擎: BSAI-llama.cpp 的 llama-server.exe，必须是 b12977 及以上
#           （b12969 之后才合并 qwen4exp 的 chat template / 混合 SSM 图）
#   - 端口: 127.0.0.1:8084
#   - MTP: --spec-type draft-mtp --spec-draft-n-max 2（n-max 3 在 CPU 专家
#          下沉时会多验一个 token，实测负优化）
# 所有 BSAI 插件必须通过 Qwen4Manager (ensure_running / chat / base_url) 调用。
# ---------------------------------------------------------------------------
QWEN4_HOST = "127.0.0.1"
QWEN4_PORT = int(os.environ.get("BSAI_QWEN4_PORT", "8084"))
QWEN4_BASE_URL = f"http://{QWEN4_HOST}:{QWEN4_PORT}/v1"
QWEN4_LLM_DIR = os.path.join(folder_paths.models_dir, "LLM")
QWEN4_DEFAULT_ALIAS = "Qwen4-35B-A3B"
QWEN4_DEFAULT_CONTEXT = int(os.environ.get("BSAI_QWEN4_CTX", "32768"))
# 32 GB 权重放进 24 GB 卡：留 14 层专家在 CPU，线程开满，MTP 才能翻正收益
QWEN4_NGL = int(os.environ.get("BSAI_QWEN4_NGL", "99"))
QWEN4_NCMOE = int(os.environ.get("BSAI_QWEN4_NCMOE", "14"))
QWEN4_THREADS = int(os.environ.get("BSAI_QWEN4_THREADS", "20"))
QWEN4_MTP = os.environ.get("BSAI_QWEN4_MTP", "1") not in ("0", "false", "False", "off")
QWEN4_DRAFT_MAX = int(os.environ.get("BSAI_QWEN4_DRAFT_MAX", "2"))
# 8084 的页面必须是 BSAI 工作台，而不是 llama.cpp 自带的 Chat UI：
# 用 --path 指到同一套 BSAI 皮肤，/v1 仍由 llama-server 原生提供
QWEN4_WEB_DIR = os.path.join(_PLUGIN_DIR, "Strata", "serve", "web")
# llama-server 的 --path 只能把目录挂在站点根上，而工作台的 index.html / app.js
# 里资源都写成 "web/xxx"（那是给 Strata 引擎 /web/ 挂载点用的）。直接指过去
# /web/tokens.css 就会 404，页面变成没有样式的裸 HTML。这里生成一份去掉前缀的副本。
QWEN4_LLAMA_WEB_DIR = os.path.join(_PLUGIN_DIR, "Strata", "serve", "web_llama")
# 8084 上的页面读不到 llama-server 的 /health 里有没有视觉能力，
# 启动时把状态写成 bsai-capabilities.json 放进静态目录，页面读它
QWEN4_VISION_STATE = {"images": False, "model": ""}


def build_llama_web_dir(force=False):
    """从完整 BSAI 皮肤目录生成 llama-server 专用静态目录（资源前缀去掉 'web/'）。"""
    src = _resolve_bsai_web_dir() or QWEN4_WEB_DIR
    dst = QWEN4_LLAMA_WEB_DIR
    if not os.path.isdir(src):
        return None
    # 记录派生目录来自哪份皮肤；源目录切换（残缺常驻目录 → 完整 bundle）时清空重建，
    # 否则旧残缺文件/旧前缀会残留，页面依旧裸奔。
    mark = os.path.join(dst, ".web_src")
    src_key = os.path.abspath(src)
    try:
        same_src = os.path.isfile(mark) and \
            open(mark, encoding="utf-8").read().strip() == src_key
    except OSError:
        same_src = False
    need = force or not os.path.isdir(dst) or not same_src
    if not need:
        for root, _dirs, files in os.walk(src):
            for fn in files:
                s = os.path.join(root, fn)
                d = os.path.join(dst, os.path.relpath(s, src))
                if not os.path.isfile(d) or os.path.getmtime(s) > os.path.getmtime(d):
                    need = True
                    break
            if need:
                break
    if need:
        import shutil
        if os.path.isdir(dst) and not same_src:
            shutil.rmtree(dst)
        os.makedirs(dst, exist_ok=True)
        for name in os.listdir(src):
            s, d = os.path.join(src, name), os.path.join(dst, name)
            try:
                if os.path.isdir(s):
                    shutil.copytree(s, d, dirs_exist_ok=True)
                else:
                    shutil.copy2(s, d)
            except OSError as e:
                print(f"[strata] copy {name} -> web_llama failed: {e}")
        for name in ("index.html", "app.js", "monitor.html", "chats-ui.js"):
            p = os.path.join(dst, name)
            if not os.path.isfile(p):
                continue
            try:
                with open(p, "r", encoding="utf-8") as fh:
                    txt = fh.read()
            except OSError:
                continue
            new = txt.replace('"web/', '"').replace("'web/", "'")
            if new != txt:
                try:
                    with open(p, "w", encoding="utf-8", newline="") as fh:
                        fh.write(new)
                except OSError as e:
                    print(f"[strata] rewrite {name} failed: {e}")
        try:
            with open(mark, "w", encoding="utf-8") as fh:
                fh.write(src_key)
        except OSError:
            pass
        print(f"[strata] llama web dir ready: {dst}")
    try:
        import json as _json
        with open(os.path.join(dst, "bsai-capabilities.json"), "w", encoding="utf-8") as fh:
            _json.dump({"images": bool(QWEN4_VISION_STATE.get("images")),
                        "model": QWEN4_VISION_STATE.get("model") or ""}, fh)
    except OSError:
        pass
    return dst


class Qwen4Manager:
    """Auto-discover llama-server.exe + Qwen4 GGUF, start it on 127.0.0.1:8084
    with MTP speculative decoding enabled, health-check /v1/models."""

    # ---------- discovery ----------
    @classmethod
    def find_mmproj(cls, model=None):
        """Qwen4 的视觉投影 mmproj-*.gguf：先看模型同目录，再看
        models/LLM/Qwen4-35B-A3B-Strata/，最后才是 LLM 根（优先文件名带 qwen4 的）。"""
        env = os.environ.get("BSAI_QWEN4_MMPROJ")
        if env:
            return env if os.path.isfile(env) else None
        roots = []
        md = os.path.dirname(model or cls._active_model_path or "")
        if md:
            roots.append(md)
        roots += [os.path.join(QWEN4_LLM_DIR, "Qwen4-35B-A3B-Strata"), QWEN4_LLM_DIR]
        for root in roots:
            if not root or not os.path.isdir(root):
                continue
            try:
                cands = [f for f in os.listdir(root)
                         if f.lower().startswith("mmproj") and f.lower().endswith(".gguf")]
            except OSError:
                continue
            # 名字里带 qwen4 的排前面，别拿别的模型的视觉塔硬套
            cands.sort(key=lambda f: (0 if "qwen4" in f.lower() else 1, len(f)))
            if cands:
                return os.path.join(root, cands[0])
        return None

    _lock = threading.Lock()
    _proc = None
    _detected_engine = None
    _detected_model = None
    _model_ids = []
    _active_model_path = None
    _active_ctx = None
    _adopted = False          # 引擎是别的进程拉起来的，本进程只借用、不负责杀

    # ---------- discovery ----------
    @classmethod
    def llama_dir(cls):
        """Directory that contains llama-server.exe.

        Lookup order:
          1) models/LLM/UD-Q4_K_S/llama.cpp/   (next to the model files)
          2) custom_nodes/BSAI-llama.cpp/      (整合包共享引擎，应已是 b12977+)
          3) custom_nodes/llama.cpp/
          4) <integration root>/BSAI-llama.cpp/
          5) <integration root>/llama.cpp/
        """
        model_side = os.path.join(QWEN4_LLM_DIR, "UD-Q4_K_S", "llama.cpp")
        if os.path.isdir(model_side):
            return model_side
        for rel in ("BSAI-llama.cpp", "llama.cpp"):
            cand = os.path.join(_CUSTOM_NODES_ROOT, rel)
            if os.path.isdir(cand):
                return _bsai_engine_dir(cand)
        integration_root = os.path.dirname(os.path.dirname(os.path.dirname(_PLUGIN_DIR)))
        for rel in ("BSAI-llama.cpp", "llama.cpp"):
            cand = os.path.join(integration_root, rel)
            if os.path.isdir(cand):
                return _bsai_engine_dir(cand)
        return os.path.join(_CUSTOM_NODES_ROOT, "BSAI-llama.cpp")

    @classmethod
    def find_engine(cls):
        """Return the llama-server.exe path, or None."""
        if cls._detected_engine:
            return cls._detected_engine
        exe = os.path.join(cls.llama_dir(), "llama-server.exe")
        if os.path.exists(exe):
            cls._detected_engine = exe
            return exe
        return None

    @classmethod
    def list_models(cls):
        """models/LLM 下所有 Qwen4 主模型（排除 mmproj 与 00002-of- 分片）。"""
        out = []
        if not os.path.isdir(QWEN4_LLM_DIR):
            return out
        for root, _dirs, files in os.walk(QWEN4_LLM_DIR):
            # .strata pack 目录是给 8086 的（strata-q4-lite），里面的 PLE/MTP gguf 不是主模型
            if any(f.lower().endswith(".strata") for f in files):
                _dirs[:] = []
                continue
            for f in sorted(files):
                low = f.lower()
                if not low.endswith(".gguf") or "mmproj" in low:
                    continue
                if any(k in low for k in ("ple", "mtp", "vision", "loop")):
                    continue
                if "qwen4" not in low:
                    continue
                # 分片只列第一片，llama.cpp 会自动顺着 index 找下一片
                if "-00002-of-" in low or "-00003-of-" in low:
                    continue
                abs_p = os.path.join(root, f)
                rel = os.path.relpath(abs_p, QWEN4_LLM_DIR).replace("\\", "/")
                out.append((rel, abs_p))
        return out

    @classmethod
    def find_model(cls):
        """Return the first Qwen4 GGUF model, or None."""
        if cls._detected_model:
            return cls._detected_model
        for _rel, abs_p in cls.list_models():
            cls._detected_model = abs_p
            return abs_p
        return None

    # ---------- health ----------
    @classmethod
    def health(cls, timeout=1.5):
        url = f"http://{QWEN4_HOST}:{QWEN4_PORT}/v1/models"
        try:
            status, body = _blocking_get_json(url, timeout=timeout)
            data = json.loads(body)
            cls._model_ids = [m.get("id", "?") for m in data.get("data", [])]
            return {"ok": True, "models": cls._model_ids}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @classmethod
    def models(cls):
        h = cls.health(timeout=1.0)
        return h.get("models") or cls._model_ids

    @classmethod
    def base_url(cls):
        return QWEN4_BASE_URL

    @classmethod
    def resolve_model(cls, model_path):
        """Accept a display rel path or absolute path; return absolute path."""
        if not model_path:
            return cls.find_model()
        p = str(model_path).replace("/", os.sep)
        if os.path.isabs(p):
            return p if os.path.exists(p) else None
        cand = os.path.join(QWEN4_LLM_DIR, p)
        return cand if os.path.exists(cand) else None

    @classmethod
    def spec_flags(cls):
        """MTP 参数；纯 CPU（NGL=0）时不开，投机只会更慢。"""
        if not QWEN4_MTP or QWEN4_NGL == 0:
            return []
        return ["--spec-type", "draft-mtp", "--spec-draft-n-max", str(max(1, QWEN4_DRAFT_MAX))]

    # ---------- ensure running (auto-start + wait) ----------
    @classmethod
    def ensure_running(cls, wait_timeout=600.0, poll_interval=2.0, model_path=None, n_ctx=None):
        """n_ctx：节点里填的 context_length。传了就按它启动（变了会重启引擎），
        否则用 BSAI_QWEN4_CTX / 32768。此前这个值完全没被使用，用户调大上下文是无效的。"""
        # 切到 GGUF 前同样要清掉 Strata 残骸 + 等显存回收（18.5 GB 权重，抢显存就会起不来）；
        # 自家 llama-server.exe 排除，避免把待复用的 GGUF 引擎一起清掉。
        clear_orphan_engines(exclude_names=("llama-server.exe",))
        try:
            want_ctx = int(n_ctx) if n_ctx and int(n_ctx) >= 512 else None
        except (TypeError, ValueError):
            want_ctx = None
        target = cls.resolve_model(model_path)
        if target is None:
            target = cls.find_model()
        _h = cls.health(timeout=1.0)
        # 端口上已经有引擎（通常是另一个 ComfyUI 进程/另一个脚本拉起来的）就直接复用。
        # 以前这里不管有没有外人，照旧往下走 -> 新进程绑不上端口秒退，然后靠 health
        # 误判成"启动成功"，最后 stop() 又把别人的引擎杀掉，对方请求直接 ConnectionReset。
        if (cls._proc is None and _h.get("ok") and _h.get("models")
                and (cls._active_model_path in (None, target))):
            if not cls._adopted:
                cls._adopted = True
                cls._active_model_path = target
                cls._active_ctx = want_ctx
                print(f"[BSAI-LLM-Strata] 复用已在运行的 Qwen4 引擎 @{QWEN4_PORT}"
                      f"（非本进程启动；本进程停止时不会杀它）")
            return True, "already_running (external)"
        if (cls._proc is not None and cls._proc.poll() is None
                and cls._active_model_path == target
                and (want_ctx is None or cls._active_ctx == want_ctx)
                and _h.get("ok") and _h.get("models")):
            return True, f"already_running ({os.path.basename(target or '?')})"
        with cls._lock:
            _h2 = cls.health(timeout=1.0)
            if (cls._proc is not None and cls._proc.poll() is None
                    and cls._active_model_path == target
                    and (want_ctx is None or cls._active_ctx == want_ctx)
                    and _h2.get("ok") and _h2.get("models")):
                return True, f"already_running ({os.path.basename(target or '?')})"
            engine = cls.find_engine()
            if not engine:
                return False, ("llama-server.exe not found. Put the llama.cpp runtime into "
                               "custom_nodes/BSAI-llama.cpp/ (b12977 or newer) or "
                               "models/LLM/UD-Q4_K_S/llama.cpp/.")
            model = target or cls.find_model()
            if not model:
                return False, ("No Qwen4 GGUF found. Download Qwen4-35B-A3B into "
                               "ComfyUI/models/LLM/UD-Q4_K_S/ (Q4_K_S shards).")
            ctx = want_ctx or QWEN4_DEFAULT_CONTEXT
            # 视觉塔：Qwen4-35B-A3B 自带 mmproj（models/LLM/Qwen4-35B-A3B-Strata/ 或 LLM 根下），
            # 有就挂上 --mmproj，8084 才真的能读图
            mmproj = cls.find_mmproj(model)
            QWEN4_VISION_STATE["images"] = bool(mmproj)
            QWEN4_VISION_STATE["model"] = os.path.basename(model or "")
            if cls._proc is not None and cls._proc.poll() is None:
                if cls._active_model_path != model or cls._active_ctx != ctx:
                    print(f"[BSAI-LLM-Strata] Qwen4 重启引擎: "
                          f"{os.path.basename(cls._active_model_path or '?')}@{cls._active_ctx} -> "
                          f"{os.path.basename(model)}@{ctx}")
                    cls._stop()
                    time.sleep(2)
            command = [
                engine,
                "-m", model,
                "--host", QWEN4_HOST,
                "--port", str(QWEN4_PORT),
                "-c", str(ctx),
                "-ngl", str(QWEN4_NGL),
                "-t", str(QWEN4_THREADS),
                "--n-cpu-moe", str(QWEN4_NCMOE),
                "--jinja",
                "--parallel", "1",
                "--path", (build_llama_web_dir() or QWEN4_WEB_DIR),
                "--alias", QWEN4_DEFAULT_ALIAS,
            ]
            command += cls.spec_flags()
            if mmproj:
                command += ["--mmproj", mmproj]
            cls._active_model_path = model
            cls._active_ctx = ctx
            env = os.environ.copy()
            env["PATH"] = (os.path.dirname(engine) + os.pathsep + env.get("PATH", ""))
            log_path = os.path.join(_PLUGIN_DIR, "qwen4-startup.log")
            try:
                with open(log_path, "a", encoding="utf-8") as lf:
                    lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} BSAI Qwen4 start @{QWEN4_PORT} "
                             f"model={os.path.basename(model)} mtp={bool(cls.spec_flags())} ---\n")
                    cls._proc = subprocess.Popen(command, cwd=os.path.dirname(engine), env=env,
                                                 stdout=lf, stderr=subprocess.STDOUT)
            except Exception as e:
                return False, f"failed to start llama-server: {type(e).__name__}: {e}"
            deadline = time.time() + wait_timeout
            while time.time() < deadline:
                time.sleep(poll_interval)
                h = cls.health(timeout=2.0)
                if h.get("ok") and h.get("models"):
                    print(f"[BSAI-LLM-Strata] Qwen4 引擎就绪 @{QWEN4_PORT}: {h.get('models')} "
                          f"(MTP {'on' if cls.spec_flags() else 'off'})")
                    return True, f"started_and_ready @{QWEN4_PORT}"
                if cls._proc.poll() is not None:
                    try:
                        tail = open(log_path, encoding="utf-8", errors="replace").read().splitlines()[-15:]
                    except Exception:
                        tail = []
                    return False, ("The llama-server process exited. Engine log:\n" + "\n".join(tail) +
                                   "\n(Qwen4 requires llama.cpp b12977 or newer; older engines report: unknown architecture qwen4exp)")
            return False, f"timed out waiting for Qwen4 to start ({wait_timeout:.0f}s). See qwen4-startup.log."

    @classmethod
    def _stop(cls, timeout=15.0):
        if cls._adopted:
            # 引擎不是本进程拉起来的：只断开引用、绝不杀，否则会把别的 ComfyUI
            # 会话正在跑的请求打断成 ConnectionReset。
            print(f"[BSAI-LLM-Strata] Qwen4 引擎由其他进程持有，只释放引用、不终止进程 @{QWEN4_PORT}")
            cls._adopted = False
            cls._proc = None
            cls._active_model_path = None
            cls._active_ctx = None
            return
        proc = cls._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout)
                except Exception:
                    pass
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=10)
                except Exception:
                    pass
        cls._proc = None
        cls._active_model_path = None

    @classmethod
    def stop(cls):
        cls._stop()
        return {"ok": True}

    # ---------- HTTP call ----------
    @staticmethod
    def chat(messages, model=None, max_tokens=4096, temperature=0.7, timeout=600,
             enable_thinking=False):
        """POST /v1/chat/completions to the local Qwen4 server (OpenAI-compatible)."""
        if not model:
            mids = Qwen4Manager.models()
            model = mids[0] if mids else QWEN4_DEFAULT_ALIAS
        url = f"{QWEN4_BASE_URL}/chat/completions"
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if not enable_thinking:
            # Qwen4 默认会先吐一屏思考链，可能把 max_tokens 全吃掉、正文为空
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        body = json.dumps(payload).encode("utf-8")
        status, raw = _blocking_post_json(url, body, timeout=timeout)
        if status >= 400:
            raise RuntimeError(f"Qwen4 HTTP {status}: {raw[:300]}")
        return json.loads(raw)


# ---------------------------------------------------------------------------
# Qwen4-35B-A3B 「无审查」Strata 版（.strata v1.2 三个档位 + strata-q4-lite 引擎）。
#
# 和上面 8084 那套（GGUF + llama.cpp）是两条完全独立的链路：
#   - 模型: models/LLM/<任意目录>/Qwen4-35B-A3B-{Compact,Balanced,Ultra}.strata
#            + PLE-Q4.gguf 或 PLE-Q8_0.gguf（必需）
#            + MTP.strata / Vision.strata / Loop.safetensors（可选）+ tokenizer/
#   - 引擎: strata-q4-lite.exe（Strata 0.2.26 起 q4_lite 组件，版本号 0.1.74）
#   - 服务: Strata Control 的 serve/server.py --config <run config>，
#           由它用 `strata-q4-lite --serve` 拉起引擎并暴露 OpenAI /v1
#   - 端口: 127.0.0.1:8086（8084 是 GGUF，别混）
#   - 能力: 文本 + MTP 投机（--mtp X --spec 2）+ Loop（可选，慢 1/3）；
#           Vision 目前引擎还没实现（--features 没有 vision=1），
#           视觉节点会自动降级成纯文本并打一行日志。
#
# 所有 BSAI 插件必须通过 StrataQ4Manager (ensure_running / chat / base_url) 调用。
# ---------------------------------------------------------------------------
QWEN4S_HOST = "127.0.0.1"
QWEN4S_PORT = int(os.environ.get("BSAI_QWEN4S_PORT", "8086"))
QWEN4S_BASE_URL = f"http://{QWEN4S_HOST}:{QWEN4S_PORT}/v1"
QWEN4S_LLM_DIR = QWEN4_LLM_DIR
QWEN4S_DIRNAME = os.environ.get("BSAI_QWEN4S_DIR", "Qwen4-35B-A3B 无审查 Strata版")
QWEN4S_DEFAULT_CTX = int(os.environ.get("BSAI_QWEN4S_CTX", "32768"))
QWEN4S_MAX_CTX = int(os.environ.get("BSAI_QWEN4S_MAX_CTX", "262144"))
QWEN4S_DEFAULT_ALIAS = "qwen4-35b-a3b-balanced"
QWEN4S_TIERS = ("Compact", "Balanced", "Ultra")
QWEN4S_TIER_GB = {"Compact": 11.49, "Balanced": 22.64, "Ultra": 28.08}
QWEN4S_PLE_FILES = {"Q4": "Qwen4-35B-A3B-PLE-Q4.gguf", "Q8_0": "Qwen4-35B-A3B-PLE-Q8_0.gguf"}
QWEN4S_MTP_FILE = "Qwen4-35B-A3B-MTP.strata"
QWEN4S_VISION_FILE = "Qwen4-35B-A3B-Vision.strata"
QWEN4S_LOOP_FILE = "Qwen4-35B-A3B-Loop.safetensors"
# ASCII sibling junction for a pack whose folder name has non-ASCII characters.  The native
# strata-q4-lite engine opens the PLE/MTP files through a narrow ANSI argv and cannot resolve a
# Chinese / spaced parent path (Windows error 3, path-not-found); a same-folder junction keeps the
# full file names and extensions intact and survives a package move (recreated if dangling).
QWEN4S_ASCII_ALIAS = "Qwen4-35B-A3B-Strata"
QWEN4S_ENGINE_MIN = "0.1.74"


def _is_ascii_text(text):
    try:
        str(text).encode("ascii")
        return True
    except (UnicodeEncodeError, UnicodeDecodeError):
        return False


def _ascii_pack_path(pack_dir):
    """Return an ASCII-only path for the pack, via a sibling junction when the name has non-ASCII
    characters.  Falls back to the original path if the junction cannot be created."""
    if not pack_dir or _is_ascii_text(pack_dir):
        return pack_dir
    parent = os.path.dirname(pack_dir.rstrip(os.sep))
    alias = os.path.join(parent, QWEN4S_ASCII_ALIAS)
    if os.path.isdir(alias):
        return alias
    try:
        subprocess.run(["cmd", "/c", "mklink", "/J", alias, pack_dir],
                       capture_output=True, timeout=15)
        if os.path.isdir(alias):
            return alias
    except Exception:
        pass
    return pack_dir


_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _is_reparse_point(path):
    """判断目录是否为联接/符号链接（重解析点）。

    普通真实目录即使目录名等于 ASCII 别名也应被当作独立 pack；
    只有真正的 junction/link 才需要在枚举时跳过，避免重复条目。
    """
    try:
        attrs = os.stat(path).st_file_attributes
        return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)
    except (OSError, AttributeError):
        return False


def _qwen4s_tier_file(tier):
    return f"Qwen4-35B-A3B-{tier}.strata"


def _qwen4s_find_tier_file(pack_dir, tier):
    """在 pack 目录里找该档位的 .strata。

    官方名是 Qwen4-35B-A3B-Balanced.strata，无审查版实际叫
    Qwen4-35B-A3B-Balanced-abliterated.strata，所以按前缀匹配，
    并排除还在下载的 *.qkdownloading。
    """
    if not pack_dir or not os.path.isdir(pack_dir):
        return None
    pref = f"qwen4-35b-a3b-{tier.lower()}".lower()
    best = None
    for f in os.listdir(pack_dir):
        low = f.lower()
        if not low.endswith(".strata") or low.endswith(".qkdownloading"):
            continue
        if not low.startswith(pref):
            continue
        # "Balanced" 的匹配不能把 "Balanced-foo" 之外的档位带进来；
        # 前缀后面必须是 "-"、"." 或结尾，避免 Compact 匹配到 CompactX
        rest = low[len(pref):]
        if rest and not (rest.startswith("-") or rest.startswith(".")):
            continue
        p = os.path.join(pack_dir, f)
        if best is None or os.path.getsize(p) > os.path.getsize(best):
            best = p
    return best


def _qwen4s_gpu_vram_gb():
    """显卡显存（GB）：能问 torch 就问，问不到返回 0（Auto 档就退回 Balanced）。"""
    try:
        import torch
        if torch.cuda.is_available():
            return torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
    except Exception:
        pass
    return 0.0


class StrataQ4Manager:
    """Qwen4-35B-A3B 的 .strata 版：自动找 pack / Control / strata-q4-lite，
    写 run config，起 Control 的 serve/server.py，健康检查 /v1/models。"""

    _lock = threading.Lock()
    _proc = None
    _adopted = False          # Control 是别的进程拉起来的：只借用，不杀
    _active_key = None        # pack|tier|ple|mtp|loop|ctx
    _model_ids = []
    _control = None
    _engine = None

    # ---------- discovery ----------
    @classmethod
    def list_packs(cls):
        """models/LLM 下凡是带 Qwen4-35B-A3B-{Tier}.strata 的目录，返回 [(名字, 绝对路径)]。"""
        out = []
        if not os.path.isdir(QWEN4S_LLM_DIR):
            return out
        for name in sorted(os.listdir(QWEN4S_LLM_DIR)):
            d = os.path.join(QWEN4S_LLM_DIR, name)
            if not os.path.isdir(d):
                continue
            # 仅当别名条目是真正的联接/链接时才跳过；若真实包本身就用
            # ASCII 别名命名（去中文改名后的布局），不能把它误判成重复条目。
            if name == QWEN4S_ASCII_ALIAS and _is_reparse_point(d):
                continue
            if any(_qwen4s_find_tier_file(d, t) for t in QWEN4S_TIERS):
                out.append((name, d))
        return out

    @classmethod
    def resolve_pack(cls, label=None):
        packs = cls.list_packs()
        if not packs:
            return None
        if not label or str(label).startswith("(Auto"):
            prefer = os.path.join(QWEN4S_LLM_DIR, QWEN4S_DIRNAME)
            raw = prefer if os.path.isdir(prefer) else packs[0][1]
        else:
            s = str(label).replace("/", os.sep)
            raw = None
            for name, d in packs:
                if s in (name, d):
                    raw = d
                    break
            if raw is None:
                cand = os.path.join(QWEN4S_LLM_DIR, s)
                raw = cand if os.path.isdir(cand) else packs[0][1]
        return _ascii_pack_path(raw)

    @classmethod
    def pack_info(cls, pack_dir):
        """一个 pack 目录里有什么、还缺什么（含“正在下载”的 qkdownloading 占位）。"""
        info = {"dir": pack_dir or "", "name": os.path.basename(pack_dir or ""),
                "tiers": {}, "ple": {}, "mtp": None, "vision": None, "loop": None,
                "tokenizer": None, "downloading": [], "missing": []}
        if not pack_dir or not os.path.isdir(pack_dir):
            info["missing"].append("pack directory does not exist")
            return info
        for t in QWEN4S_TIERS:
            p = _qwen4s_find_tier_file(pack_dir, t)
            if p:
                info["tiers"][t] = p
        for k, f in QWEN4S_PLE_FILES.items():
            p = os.path.join(pack_dir, f)
            if os.path.isfile(p):
                info["ple"][k] = p
        for key, f in (("mtp", QWEN4S_MTP_FILE), ("vision", QWEN4S_VISION_FILE),
                       ("loop", QWEN4S_LOOP_FILE)):
            p = os.path.join(pack_dir, f)
            if os.path.isfile(p):
                info[key] = p
        tok = os.path.join(pack_dir, "tokenizer")
        if os.path.isfile(os.path.join(tok, "tokenizer.json")):
            info["tokenizer"] = tok
        for f in os.listdir(pack_dir):
            if f.lower().endswith(".qkdownloading"):
                info["downloading"].append(f)
        if not info["tiers"]:
            info["missing"].append("none of the three .strata tiers is present yet")
        if not info["ple"]:
            info["missing"].append("PLE tables (PLE-Q4.gguf / PLE-Q8_0.gguf) are missing")
        if not info["tokenizer"]:
            info["missing"].append("tokenizer/ directory is missing")
        return info

    @classmethod
    def pick_tier(cls, info, tier="Auto"):
        """Auto：显存 ≥20 GB 且有 Balanced 就 Balanced，否则 Compact（再不行第一个能用的）。"""
        tiers = info.get("tiers") or {}
        if not tiers:
            return None
        t = str(tier or "Auto")
        if t in tiers:
            return t
        vram = _qwen4s_gpu_vram_gb()
        # 权重之外还要留 KV cache / 计算区 / WDDM 预留（约 5 GB）：
        # Ultra 28.1 GB -> 40 GB 卡，Balanced 22.6 GB -> 32 GB 卡，
        # Compact 11.5 GB -> 16 GB 卡。25.6 GB 的 5090 Laptop 走 Compact 才稳。
        if "Ultra" in tiers and vram >= 40:
            return "Ultra"
        if "Balanced" in tiers and vram >= 32:
            return "Balanced"
        if "Compact" in tiers:
            return "Compact"
        for cand in ("Balanced", "Ultra"):
            if cand in tiers:
                return cand
        return sorted(tiers)[0]

    @classmethod
    def pick_ple(cls, info, ple="Auto"):
        have = info.get("ple") or {}
        if not have:
            return None, None
        key = str(ple or "Auto")
        if key in have:
            return key, have[key]
        for cand in ("Q8_0", "Q4"):
            if cand in have:
                return cand, have[cand]
        k = sorted(have)[0]
        return k, have[k]

    @classmethod
    def find_control(cls):
        """找能跑 .strata 的 Control（0.1.75+：serve/server.py 里认得 q4s）。

        顺序：环境变量 -> 插件目录下任意带 serve/server.py 的子目录（优先认得 q4s 的）
              -> pack 目录里的 Strata/。
        """
        if cls._control and os.path.isfile(os.path.join(cls._control, "serve", "server.py")):
            return cls._control
        cands = []
        env = os.environ.get("BSAI_QWEN4S_CONTROL")
        if env:
            cands.append(env)
        try:
            for name in sorted(os.listdir(_PLUGIN_DIR)):
                d = os.path.join(_PLUGIN_DIR, name)
                if os.path.isdir(d) and os.path.isfile(os.path.join(d, "serve", "server.py")):
                    cands.append(d)
        except OSError:
            pass
        for _n, d in cls.list_packs():
            for sub in ("Strata", "control", "Strata-control"):
                p = os.path.join(d, sub)
                if os.path.isfile(os.path.join(p, "serve", "server.py")):
                    cands.append(p)
        good, any_ok = [], None
        for d in cands:
            srv = os.path.join(d, "serve", "server.py")
            if not os.path.isfile(srv):
                continue
            any_ok = any_ok or d
            try:
                with open(srv, encoding="utf-8", errors="ignore") as fh:
                    head = fh.read(400000)
            except OSError:
                continue
            if "q4s_engine" in head or "qwen4_kind" in head:
                good.append(d)
        # 多个 Control 都能跑 q4s 时按版本号取最高，别被 sorted() 的字典序把旧版顶上来
        # （Strata 排在 Strata-0.1.78 前面这条老 bug）。
        if good:
            def _vkey(p):
                m = re.search(r"(\d+)\.(\d+)\.(\d+)", os.path.basename(p.rstrip("\\/")))
                return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)
            cls._control = max(good, key=_vkey)
        else:
            cls._control = any_ok
        return cls._control

    @classmethod
    def find_engine(cls, control=None):
        """strata-q4-lite.exe：环境变量 -> Control 目录 -> pack/engine -> 插件 engines/。"""
        if cls._engine and os.path.isfile(cls._engine):
            return cls._engine
        env = os.environ.get("BSAI_QWEN4S_ENGINE")
        if env and os.path.isfile(env):
            cls._engine = env
            return env
        roots = []
        if control:
            roots.append(control)
        for _n, d in cls.list_packs():
            roots.append(os.path.join(d, "engine"))
        roots.append(os.path.join(_PLUGIN_DIR, "engines"))
        candidates = []
        for root in roots:
            if not os.path.isdir(root):
                continue
            base_depth = root.rstrip("\\/").count(os.sep)
            for cur, dirs, files in os.walk(root):
                if cur.count(os.sep) - base_depth > 4:
                    dirs[:] = []
                    continue
                for f in files:
                    if f.lower() == "strata-q4-lite.exe":
                        candidates.append(os.path.join(cur, f))
        if not candidates:
            return None

        def _ver_key(exe):
            mf = os.path.join(os.path.dirname(exe), "engine-component.json")
            try:
                with open(mf, encoding="utf-8") as fh:
                    v = str(json.load(fh).get("version", "0.0.0"))
                return tuple(int(x) if x.isdigit() else 0 for x in v.split("."))
            except Exception:
                return (0, 0, 0)

        candidates.sort(key=_ver_key, reverse=True)
        cls._engine = candidates[0]
        return cls._engine

    @classmethod
    def find_tokenizer_fallback(cls):
        """pack 里没 tokenizer/ 时，用 HF 同名仓库那份（用户机器上可能已经补过）。"""
        for _n, d in cls.list_packs():
            tok = os.path.join(d, "tokenizer")
            if os.path.isfile(os.path.join(tok, "tokenizer.json")):
                return tok
        return None

    # ---------- health ----------
    @classmethod
    def health(cls, timeout=1.5):
        url = f"http://{QWEN4S_HOST}:{QWEN4S_PORT}/v1/models"
        try:
            status, body = _blocking_get_json(url, timeout=timeout)
            data = json.loads(body)
            cls._model_ids = [m.get("id", "?") for m in data.get("data", [])]
            return {"ok": True, "models": cls._model_ids}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @classmethod
    def models(cls):
        h = cls.health(timeout=1.0)
        return h.get("models") or cls._model_ids

    @classmethod
    def base_url(cls):
        return QWEN4S_BASE_URL

    # ---------- run config ----------
    @classmethod
    def _lib_dirs(cls, control, engine):
        dirs = [os.path.dirname(engine)]
        for rel in ("cuda/bin", "cuda/x64", "lib", "runtime"):
            p = os.path.join(os.path.dirname(engine), rel)
            if os.path.isdir(p):
                dirs.append(p)
        if control:
            for rel in (r"python\Lib\site-packages\nvidia\cu13\bin\x86_64", "lib"):
                p = os.path.join(control, rel)
                if os.path.isdir(p):
                    dirs.append(p)
        return dirs

    # ---------- 主引擎路线 run config 的跨机自愈 ----------
    @classmethod
    def _newest_q4_engine(cls):
        """插件里最新一版 q4_lite 引擎的 strata.exe（0.1.81+ 已经没有 strata-q4-lite.exe）。"""
        root = os.path.join(_PLUGIN_DIR, "engines", "shapes", "q4_lite", "engine")
        try:
            names = os.listdir(root)
        except OSError:
            return None

        def _vk(n):
            m = re.search(r"(\d+(?:\.\d+)+)", n)
            return tuple(int(x) for x in m.group(1).split(".")) if m else (0,)

        for n in sorted(names, key=_vk, reverse=True):
            exe = os.path.join(root, n, "strata.exe")
            if os.path.isfile(exe):
                return exe
        return None

    # ---------- 相对路径口径（2026-12-22）----------
    # 分发包 / 仓库里不允许出现任何本机绝对路径（C:\BSAI\... 之类）：run config 与模型元数据
    # 一律写「相对 control 目录」的值，由 serve/server.py 在 cwd="."（= control 目录）下解析。
    # control 恒为 <插件>\<名字>（深度 1），所以这些字符串在任何机器、任何 control 版本上都一样。
    # 上游自己的 strata-q2_0.json 就是这套写法（cwd="." / exe="..\engines\engine\...\strata.exe"）。
    @classmethod
    def _ctl_base(cls):
        """相对路径的基准目录 = 将要读这份 run config 的 control 目录。"""
        try:
            c = cls.find_control()
        except Exception:
            c = None
        return c or os.path.join(_PLUGIN_DIR, "_control_")

    @classmethod
    def _rel(cls, path):
        """本机绝对路径 -> 相对 control 目录（server.py 的 cwd="." 基准）。"""
        if not path or not isinstance(path, str):
            return path
        p = path.replace("/", "\\")
        if p.startswith("component:") or not os.path.isabs(p):
            return p
        try:
            return os.path.relpath(p, cls._ctl_base()).replace("/", "\\")
        except ValueError:                      # 不同盘符：relpath 无法跨盘，原样返回
            return p

    @classmethod
    def _abs(cls, path):
        """相对 control 目录的值 -> 本机绝对路径（给本进程自己用：PATH / 读日志 / 存在性判断）。"""
        if not path or not isinstance(path, str):
            return path
        p = path.replace("/", "\\")
        if p.startswith("component:") or os.path.isabs(p):
            return p
        return os.path.normpath(os.path.join(cls._ctl_base(), p))

    @classmethod
    def _heal_main_pack(cls, pack_dir):
        """模型侧元数据自愈：experts.txt 的 strata_file、compat-bf16.json 的 source 一律改相对。

        上游 iq_pack / qwen4_mtp_strata_rt 是用 os.path.abspath 写进去的，换机就指空；
        引擎读 experts.txt 时按 control 目录解析相对值（已实测），所以这里就地改成相对并校验。
        返回改动清单（空表示本来就是相对、不用动）。
        """
        changed = []
        root = os.path.join(pack_dir, "main")
        if not os.path.isdir(root):
            return changed
        for tier in sorted(os.listdir(root)):
            mp = os.path.join(root, tier)
            if not os.path.isdir(mp):
                continue
            # ① mtp/rt/experts.txt 的 strata_file
            ef = os.path.join(mp, "mtp", "rt", "experts.txt")
            if os.path.isfile(ef):
                try:
                    lines = open(ef, encoding="utf-8", errors="replace").read().splitlines()
                except OSError:
                    lines = []
                out, touched = [], False
                for line in lines:
                    parts = line.strip().split(None, 1)
                    if len(parts) == 2 and parts[0] == "strata_file":
                        val = parts[1].strip()
                        cand = os.path.normpath(cls._abs(val)) if not os.path.isabs(val) else val
                        if not os.path.isfile(cand):
                            sib = os.path.join(pack_dir, os.path.basename(val))
                            if os.path.isfile(sib):
                                cand = sib
                        if os.path.isfile(cand):
                            new = cls._rel(cand)
                        else:
                            new = val
                        if new != val:
                            line = f"strata_file {new}"
                            touched = True
                            changed.append(f"{tier}/experts.txt strata_file → 相对")
                    out.append(line)
                if touched:
                    try:
                        with open(ef, "w", encoding="utf-8", newline="\n") as fh:
                            fh.write("\n".join(out) + "\n")
                    except OSError as e:
                        print(f"[BSAI-LLM-Strata] experts.txt 写盘失败: {e}")
            # ② pack/compat-bf16.json 的 source
            cf = os.path.join(mp, "pack", "compat-bf16.json")
            if os.path.isfile(cf):
                try:
                    doc = json.load(open(cf, encoding="utf-8"))
                except (OSError, ValueError):
                    doc = None
                src = doc.get("source") if isinstance(doc, dict) else None
                if isinstance(src, str) and (os.path.isabs(src) or "\\" in src or "/" in src):
                    doc["source"] = os.path.basename(src.replace("/", "\\"))
                    try:
                        with open(cf, "w", encoding="utf-8") as fh:
                            json.dump(doc, fh, ensure_ascii=False, indent=2)
                        changed.append(f"{tier}/compat-bf16.json source → 文件名")
                    except OSError as e:
                        print(f"[BSAI-LLM-Strata] compat-bf16.json 写盘失败: {e}")
            # ③ GGUF 元数据 qwen4exp.strata_experts：绝对路径 -> 相对 GGUF 目录（原地等长改写）
            try:
                ggs = [n for n in os.listdir(mp) if n.lower().endswith(".gguf")]
            except OSError:
                ggs = []
            for g in ggs:
                msg = cls._heal_gguf_experts_path(os.path.join(mp, g))
                if msg:
                    changed.append(f"{tier}/{msg}")
            # ④ pack 的 q4s 修好标记：缺了说明下载漏文件（提示，不改）
            if not os.path.isfile(os.path.join(mp, "pack", ".strata-q4s-pack-fixed")):
                changed.append(f"{tier}/pack 缺 .strata-q4s-pack-fixed（可能下载不完整）")
        if changed:
            print("[BSAI-LLM-Strata] main 包元数据自愈: " + "；".join(changed[:5]))
        return changed

    @classmethod
    def _heal_gguf_experts_path(cls, gguf):
        r"""把 GGUF 里 `qwen4exp.strata_experts` 的绝对路径改写成相对 GGUF 目录的等长值。

        引擎按 `--native` 所在目录拼接这个值（2026-12-22 实测），所以相对值能跨机生效。
        GGUF 的字符串是长度前缀：改长度会挪动后面所有张量偏移，所以用 `.\` 冗余段把相对值
        补齐到与原值等长，原地覆盖（原字节备份进 _logs/gguf_kv_backup.bin）。
        返回提示串；None 表示不用改 / 改不了。
        """
        import struct
        key = b"qwen4exp.strata_experts"
        try:
            with open(gguf, "rb") as fh:
                head = fh.read(192 << 20)
        except OSError:
            return None
        at = head.find(key)
        if at < 0:
            return None
        p = at + len(key)
        try:
            vtype = struct.unpack_from("<I", head, p)[0]
            n = struct.unpack_from("<Q", head, p + 4)[0]
        except Exception:
            return None
        if vtype != 8 or not 0 < n < 8192:
            return None
        off = p + 12
        cur = head[off:off + n].decode("utf-8", "replace")
        name = os.path.basename(cur.replace("/", "\\"))
        gguf_dir = os.path.dirname(gguf)
        target = None
        for cand in (os.path.normpath(os.path.join(gguf_dir, "..", "..", name)),
                     os.path.normpath(os.path.join(gguf_dir, "..", name))):
            if os.path.isfile(cand):
                target = cand
                break
        if not target:
            return None                          # 源 .strata 不在这台机器上：留原值，交给启动报错说明
        # 已经是「指向同一个文件」的写法（相对或补齐过的相对）就不用再改，保证幂等
        try:
            if os.path.normcase(os.path.normpath(os.path.join(gguf_dir, cur.replace("/", "\\")))) \
                    == os.path.normcase(os.path.normpath(target)):
                return None
        except (OSError, ValueError):
            pass
        rel = os.path.relpath(target, gguf_dir).replace("/", "\\")
        if cur.replace("/", "\\") == rel:
            return None                          # 已经是相对值
        if len(rel) > n:
            return f"strata_experts 相对值比原值长 {len(rel) - n} 字节，改不了（{os.path.basename(gguf)}）"
        if len(rel) < n:                         # 用 .\ 冗余段补齐，余 1 字节就把第一个 \ 写成 \\
            head_part, _, tail = rel.rpartition("\\")
            k, r = divmod(n - len(rel), 2)
            rel = (head_part + "\\" if head_part else "") + (".\\" * k) + tail
            if r:
                rel = rel.replace("\\", "\\\\", 1)
        data = rel.encode("utf-8")
        if len(data) != n:
            return f"strata_experts 补齐后长度不符（{len(data)}!={n}）"
        try:
            os.makedirs(os.path.join(_PLUGIN_DIR, "_logs"), exist_ok=True)
            with open(os.path.join(_PLUGIN_DIR, "_logs", "gguf_kv_backup.bin"), "ab") as b:
                b.write(gguf.encode("utf-8") + b"\x00" + struct.pack("<QQ", off, n)
                        + cur.encode("utf-8"))
            with open(gguf, "r+b") as fh:
                fh.seek(off)
                fh.write(data)
        except OSError as e:
            return f"strata_experts 写盘失败: {e}"
        return f"{os.path.basename(gguf)} strata_experts → 相对"

    @classmethod
    def _free_vram_mib(cls):
        """本机单卡最大空闲显存（MiB）；取不到就返回 0（按保守档处理）。"""
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total,memory.used",
                                  "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=20).stdout
        except Exception:
            return 0
        best = 0
        for line in (out or "").splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                best = max(best, int(parts[0]) - int(parts[1]))
        return best

    @classmethod
    def _main_route_config(cls, pack_dir, tier, ctx, gpu=0, use_mtp=True, use_loop=False,
                           ple_path=None):
        """0.1.81+ 的主引擎形态（--serve --pack …）配置：pack/main/<tier>/ 就绪时返回它，否则 None。

        新机器从仓库拉下来时磁盘上没有 run config（它在 .gitignore 里），只能由这里现场生成：
        以前 build_config 只会拼 q4-lite 的 --model 形态，而 0.1.81+ 的引擎包里已经没有
        strata-q4-lite.exe，于是 8086 直接起不来。这里按显存自动选 PLE 档与上下文，
        并把所有路径写成相对 control 目录（分发到任何机器都不用改）。
        """
        mp = os.path.join(pack_dir, "main", str(tier).lower())
        if not os.path.isdir(mp):
            return None
        try:
            ggufs = [n for n in os.listdir(mp) if n.lower().endswith(".gguf")]
        except OSError:
            return None
        if not ggufs or not os.path.isfile(os.path.join(mp, "pack", "index.txt")):
            return None
        prof = os.path.join(mp, "profile.bin")
        if not os.path.isfile(prof):
            return None
        tokenizer = os.path.join(mp, "pack", "tokenizer")
        if not os.path.isfile(os.path.join(tokenizer, "tokenizer.json")):
            return None
        engine = cls._newest_q4_engine()          # 0.1.81+ 只有 strata.exe，没有 strata-q4-lite.exe
        if not engine:
            return None
        gguf = os.path.join(mp, sorted(ggufs)[0])

        # PLE 与上下文按显存自适应：24 GB 卡上 Q8_0(20 GB) 会把 32K 上下文的 KV 挤爆
        free = cls._free_vram_mib()
        ple = ple_path if (ple_path and os.path.isfile(ple_path)) else None
        if not ple:
            for cand in ("Qwen4-35B-A3B-PLE-Q8_0.gguf", "Qwen4-35B-A3B-PLE-Q4.gguf"):
                if free and free < 22000 and "Q8_0" in cand:
                    continue
                p = os.path.join(pack_dir, cand)
                if os.path.isfile(p):
                    ple = p
                    break
        if not ple:
            try:
                for n in sorted(os.listdir(pack_dir)):
                    if n.lower().startswith("qwen4-35b-a3b-ple") and n.lower().endswith(".gguf"):
                        ple = os.path.join(pack_dir, n)
                        break
            except OSError:
                pass
        if not ple or not os.path.isfile(ple):
            return None

        big = (not free) or free >= 22000
        want_ctx = int(ctx) if ctx else (32768 if big else 16384)
        if not big:
            want_ctx = min(want_ctx, 16384)

        args = ["--pack", cls._rel(os.path.join(mp, "pack")),
                "--native", cls._rel(gguf),
                "--native-dense-gguf", cls._rel(gguf),
                "--ple-gguf", cls._rel(ple),
                "--expert-profile", cls._rel(prof),
                "--ple-io", "direct",
                "--expert-cache", "auto",
                "--kv-grow",
                "--prefill", str(4096 if big else 2048),
                "--kv", "int8",
                "--max-context", str(int(want_ctx))]
        vis = os.path.join(mp, "vision")
        ve = os.path.join(os.path.dirname(engine), "strata-vision.exe")
        mm = None
        if os.path.isdir(vis):
            try:
                mm = next((os.path.join(vis, n) for n in sorted(os.listdir(vis))
                           if n.lower().endswith(".gguf")), None)
            except OSError:
                mm = None
        cfg = {
            "exe": cls._rel(engine),
            "args": args,
            "cwd": ".",
            "tokenizer": cls._rel(tokenizer),
            "model_name": f"qwen4-35b-a3b-{str(tier).lower()}",
            "log": cls._rel(os.path.join(_PLUGIN_DIR, "strata-q4-engine.log")),
            "lib_dirs": [cls._rel(d) for d in cls._lib_dirs(cls.find_control(), engine)],
            "port": QWEN4S_PORT,
            "backend": "cuda",
            "fit_max_tokens": True,
            "env": {"STRATA_PREFILL_CPU_SHARE": "auto"},
        }
        if use_mtp and os.path.isdir(os.path.join(mp, "mtp", "rt")):
            args += ["--spec", "2"]
            cfg["qwen4_mtp"] = cls._rel(os.path.join(mp, "mtp", "rt"))
            cfg["qwen4_mtp_mode"] = "auto"
        if mm and os.path.isfile(ve):
            args += ["--vision"]
            cfg["vision"] = {"exe": cls._rel(ve), "mmproj": cls._rel(mm),
                             "model": cls._rel(gguf), "gpu": bool(big), "max_tokens": 1024}
            if not big:                            # 小显存卡把视觉塔放 CPU，别抢 KV
                cfg["vision"]["gpu"] = False
        cfg["args"] = args
        return cfg

    @classmethod
    def _remap_to_models(cls, path):
        """把别的机器上的绝对路径按本机重接：先按 models_dir 的 LLM\\ 段，再按插件内的 engines\\ 段。"""
        if not path or not isinstance(path, str):
            return path
        if os.path.isfile(path) or os.path.isdir(path):
            return path
        norm = path.replace("/", "\\")
        for anchor in ("\\models\\LLM\\", "\\LLM\\"):
            i = norm.find(anchor)
            if i >= 0:
                cand = os.path.join(folder_paths.models_dir, "LLM", norm[i + len(anchor):])
                if os.path.exists(cand):
                    return cand
        i = norm.find("\\engines\\")
        if i >= 0:                            # 引擎/视觉塔等插件内文件：换盘符后按本插件重接
            cand = os.path.join(_PLUGIN_DIR, norm[i + 1:])
            if os.path.exists(cand):
                return cand
        return path

    @classmethod
    def _heal_log_path(cls, log):
        """日志路径写死别的盘（E:/…）时改回本插件目录，否则引擎启动就写不了日志。"""
        if not log or not isinstance(log, str):
            return log
        d = os.path.dirname(log.replace("/", "\\"))
        if os.path.isdir(d):
            return log
        return os.path.join(_PLUGIN_DIR, "strata-q4-engine.log").replace("\\", "/")

    @classmethod
    def _heal_main_route_cfg(cls, cfg, cfg_path=None):
        """把 run config 里的路径统一成「相对 control 目录」，并校验它在本机是否真的指得到文件。

        2026-12-22 起分发出去的包不带任何绝对路径：老配置里写死的 C:\\BSAI\\… / E:\\… 在这里
        一次性改写成相对值（cwd="."、exe=..\\engines\\…、--pack ..\\..\\..\\models\\…），与上游
        strata-q2_0.json 同款口径。相对值只做存在性校验：缺哪个文件就按名字点名，不再静默退回
        q4-lite 形态（0.1.81+ 没有 strata-q4-lite.exe，一退回档位就直接起不来）。
        写盘只在真的改了时发生，并留 .bak_before_heal。
        """
        changed, missing = [], []

        def fix(v, kind="file", label="path"):
            """把值改成本机相对路径：老绝对路径先按 models_dir/插件重接，再转相对；仍缺就点名。"""
            if not v or not isinstance(v, str) or v.startswith("component:"):
                return v
            rel = cls._rel(v)
            a = cls._abs(rel)
            ok = os.path.isdir(a) if kind == "dir" else os.path.isfile(a)
            if not ok and os.path.isabs(a):
                r2 = cls._remap_to_models(a)
                if r2 != a:
                    rel2 = cls._rel(r2)
                    a2 = cls._abs(rel2)
                    if (os.path.isdir(a2) if kind == "dir" else os.path.isfile(a2)):
                        return rel2
            if not ok:
                missing.append(f"{label}={os.path.basename(a) or a}")
            return rel

        exe = str(cfg.get("exe") or "")
        if exe and not exe.startswith("component:") and not os.path.isfile(cls._abs(exe)):
            new = cls._newest_q4_engine()          # 引擎版本目录跟着插件里的实际版本走
            if new:
                cfg["exe"] = cls._rel(new)
                changed.append(f"exe → {os.path.basename(os.path.dirname(new))}/strata.exe")
            else:
                missing.append("exe=引擎")
        elif exe:
            rel = cls._rel(exe)
            if rel != exe:
                cfg["exe"] = rel
                changed.append("exe 改相对")

        if str(cfg.get("cwd") or "") != ".":       # 引擎的 cwd 固定在 control 目录，相对值才有基准
            cfg["cwd"] = "."
            changed.append('cwd = "."')

        for key, kind in (("tokenizer", "dir"), ("qwen4_mtp", "dir"), ("qwen4_loop", "file")):
            v = cfg.get(key)
            if v is None:
                continue
            nv = fix(v, kind, key)
            if nv != v:
                cfg[key] = nv
                changed.append(f"{key} 改相对")

        want_log = cls._rel(os.path.join(_PLUGIN_DIR, "strata-q4-engine.log"))
        if str(cfg.get("log") or "") != want_log:  # 日志固定落在插件根，跟着包走
            cfg["log"] = want_log
            changed.append("log 改相对")

        args = [str(a) for a in (cfg.get("args") or [])]
        flag_kind = {"--pack": "dir", "--native": "file", "--native-dense-gguf": "file",
                     "--ple-gguf": "file", "--expert-profile": "file", "--model": "file",
                     "--ple": "file"}
        for i, a in enumerate(args):
            if i and args[i - 1] in flag_kind:
                nv = fix(a, flag_kind[args[i - 1]], args[i - 1].lstrip("-"))
                if nv != a:
                    args[i] = nv
                    changed.append(f"{args[i - 1]} 改相对")
        cfg["args"] = args

        # 引擎 cwd 不再是引擎目录后，DLL 必须靠 lib_dirs 找到：把引擎目录补进去
        edir = os.path.dirname(cls._abs(str(cfg.get("exe") or "")))
        dirs = [str(d) for d in (cfg.get("lib_dirs") or [])]
        dirs = [fix(d, "dir", "lib_dirs") for d in dirs]
        if edir and os.path.isdir(edir):
            known = {os.path.normcase(os.path.normpath(cls._abs(d))) for d in dirs}
            if os.path.normcase(os.path.normpath(edir)) not in known:
                dirs.insert(0, cls._rel(edir))
                changed.append("lib_dirs += 引擎目录")
        if dirs != [str(d) for d in (cfg.get("lib_dirs") or [])]:
            cfg["lib_dirs"] = dirs
            changed.append("lib_dirs 改相对")

        vis = cfg.get("vision")
        if isinstance(vis, dict):
            for k in ("exe", "mmproj", "model"):
                v = vis.get(k)
                nv = fix(v, "file", f"vision.{k}")
                if nv != v:
                    vis[k] = nv
                    changed.append(f"vision.{k} 改相对")
            # 视觉塔必须跟主 exe 同一版本目录，否则 0.1.84 的 vision 配 0.1.89 的引擎会握手失败
            v = str(vis.get("exe") or "")
            if edir and v and os.path.dirname(cls._abs(v)) != edir:
                cand = os.path.join(edir, os.path.basename(v))
                if os.path.isfile(cand):
                    vis["exe"] = cls._rel(cand)
                    changed.append("vision.exe 跟随主 exe")
        if changed and cfg_path:
            try:
                bak = cfg_path + ".bak_before_heal"
                if not os.path.exists(bak):
                    shutil.copy2(cfg_path, bak)
                with open(cfg_path, "w", encoding="utf-8") as fh:
                    json.dump(cfg, fh, ensure_ascii=False, indent=2)
            except OSError as e:
                print(f"[BSAI-LLM-Strata] run config 写盘失败（本次按内存里改好的用）: {e}")
        if changed:
            print("[BSAI-LLM-Strata] q4 主引擎 run config 改相对: " + "；".join(changed[:6]))
        if missing:
            print("[BSAI-LLM-Strata] run config 指向的文件在本机缺失: " + "；".join(missing[:8]))
        return cfg

    @classmethod
    def build_config(cls, pack_dir, tier, ple_path, ctx, use_mtp=True, use_loop=False, gpu=0):
        """按 Strata 的 run config 规范拼一份（serve/server.py --config 读它）。

        先试主引擎形态（pack/main/<tier>/ 已转换好时）：0.1.81+ 的引擎包里没有
        strata-q4-lite.exe，只有主形态能起来；主形态没就绪才退回 q4-lite 的 --model 形态。
        """
        main_cfg = cls._main_route_config(pack_dir, tier, ctx, gpu, use_mtp, use_loop,
                                          ple_path=ple_path)
        if main_cfg:
            return main_cfg, None
        info = cls.pack_info(pack_dir)
        control = cls.find_control()
        engine = cls.find_engine(control)
        if not engine:
            return None, "strata-q4-lite.exe not found (requires the q4_lite component of Strata 0.2.26+)"
        tokenizer = info.get("tokenizer") or cls.find_tokenizer_fallback()
        if not tokenizer:
            return None, "no tokenizer/ in the pack directory (Qwen4 needs tokenizer.json and its 3 companion files)"
        args = ["--model", cls._rel(info["tiers"][tier]),
                "--ple-gguf", cls._rel(ple_path),
                "--max-ctx", str(int(ctx)),
                "--device", str(int(gpu))]
        if info.get("vision"):
            # 图片请求在 q4-lite 上只能单请求跑（引擎报 "a picture request runs as a single
            # request (GEN) while no other request is running"）：不指定时引擎按显存开 16 个 slot，
            # 发图必被拒；给 1 个 slot 才能读图（顺带把 KV 显存压下来留给 MTP）
            par = os.environ.get("BSAI_QWEN4S_PARALLEL")
            args += ["--vision", cls._rel(info["vision"]), "--parallel", str(int(par) if par else 1)]
        # 全部写相对 control 目录的值（cwd="."）：分发包换任何机器、任何盘符都不用改一个字节。
        cfg = {
            "exe": cls._rel(engine),
            "args": args,
            "cwd": ".",
            "tokenizer": cls._rel(tokenizer),
            "model_name": f"qwen4-35b-a3b-{tier.lower()}",
            "log": cls._rel(os.path.join(_PLUGIN_DIR, "strata-q4-engine.log")),
            "lib_dirs": [cls._rel(d) for d in cls._lib_dirs(control, engine)],
            "port": QWEN4S_PORT,
            "backend": "cuda",
            "fit_max_tokens": True,
        }
        if use_mtp and info.get("mtp"):
            cfg["qwen4_mtp"] = cls._rel(info["mtp"])
            cfg["qwen4_mtp_mode"] = "auto"
        if use_loop and info.get("loop"):
            cfg["qwen4_loop"] = cls._rel(info["loop"])
        return cfg, None

    # ---------- 主引擎路线（Strata 0.2.32+）----------
    @classmethod
    def _reuse_main_cfg(cls, cfg_path, tier, want_ctx):
        """Strata 0.2.32 起 NVIDIA 上没有 strata-q4-lite.exe 了：Qwen4 的 Compact/Balanced/Ultra
        .strata 档改成由统一 strata.exe 以 --serve --pack ... 起（一次性本地转换由
        setup.py --move-to-main 完成）。磁盘上的 run config 已经是这个形态时直接沿用，
        否则 build_config 会用 q4-lite 的 --model 形态把转换结果覆盖掉。
        返回 cfg 或 None（不是主引擎形态 / 档位不符 / 读不了 -> 交回 build_config）。"""
        try:
            with open(cfg_path, encoding="utf-8-sig") as fh:
                cfg = json.load(fh)
        except (OSError, ValueError):
            return None
        cfg = cls._heal_main_route_cfg(cfg, cfg_path)
        args = [str(a) for a in (cfg.get("args") or [])]
        if "--pack" not in args or "--native" not in args:
            return None                       # 还是 q4-lite 的 --model 形态
        exe = str(cfg.get("exe") or "")
        if not exe:
            return None
        if not exe.startswith("component:") and not os.path.isfile(cls._abs(exe)):
            return None                       # component:<id> 由 Control 自己解析，别的必须是真实路径
        if str(cfg.get("model_name") or "") != f"qwen4-35b-a3b-{str(tier).lower()}":
            return None                       # 换了档位：主引擎形态得重做
        if want_ctx:                          # 上下文是启动参数，就地改，不为它退回 q4-lite
            for i, a in enumerate(args[:-1]):
                if a == "--max-context":
                    if str(args[i + 1]) != str(int(want_ctx)):
                        args[i + 1] = str(int(want_ctx))
                        cfg["args"] = args
                    break
            else:
                cfg["args"] = args + ["--max-context", str(int(want_ctx))]
        print(f"[BSAI-LLM-Strata] 沿用主引擎路线 run config: {os.path.dirname(cls._abs(exe))}")
        return cfg

    # ---------- ensure running ----------
    @classmethod
    def ensure_running(cls, wait_timeout=1200.0, poll_interval=2.0, model_label=None,
                       tier="Auto", ple="Auto", ctx=None, use_mtp=True, use_loop=False, gpu=0):
        _env_ok, _env_msg = _env_guard("q4_lite")   # 8086 的引擎缺失/不适配本机显卡时先补
        if not _env_ok:
            return False, _env_msg
        try:
            want_ctx = int(ctx) if ctx and int(ctx) >= 512 else QWEN4S_DEFAULT_CTX
        except (TypeError, ValueError):
            want_ctx = QWEN4S_DEFAULT_CTX
        want_ctx = max(2048, min(want_ctx, QWEN4S_MAX_CTX))

        pack = cls.resolve_pack(model_label)
        if pack:                                  # 模型侧元数据先归一到相对，免得带着别机的绝对路径起引擎
            try:
                cls._heal_main_pack(pack)
            except Exception as e:                # 自愈失败不该拦住启动
                print(f"[BSAI-LLM-Strata] main 包元数据自愈跳过: {type(e).__name__}: {e}")
        info = cls.pack_info(pack)
        chosen = cls.pick_tier(info, tier)
        ple_key, ple_path = cls.pick_ple(info, ple)
        key = f"{pack}|{chosen}|{ple_key}|{bool(use_mtp)}|{bool(use_loop)}|{want_ctx}"

        _h = cls.health(timeout=1.2)
        if cls._proc is None and _h.get("ok") and _h.get("models") and cls._active_key in (None, key):
            if not cls._adopted:
                cls._adopted = True
                cls._active_key = key
                print(f"[BSAI-LLM-Strata] 复用已在运行的 Qwen4 Strata 服务 @{QWEN4S_PORT}"
                      f"（非本进程启动；本进程停止时不会杀它）")
            return True, "already_running (external)"
        if (cls._proc is not None and cls._proc.poll() is None
                and cls._active_key == key and _h.get("ok") and _h.get("models")):
            return True, f"already_running ({chosen})"

        with cls._lock:
            _h2 = cls.health(timeout=1.2)
            if (cls._proc is not None and cls._proc.poll() is None
                    and cls._active_key == key and _h2.get("ok") and _h2.get("models")):
                return True, f"already_running ({chosen})"

            if not pack:
                return False, (f"Qwen4-35B-A3B .strata model not found. Please put "
                               f"Compact/Balanced/Ultra.strata plus the PLE tables under "
                               f"models/LLM/{QWEN4S_DIRNAME}/.")
            if not chosen:
                extra = ""
                if info.get("downloading"):
                    extra = " (still downloading: " + ", ".join(info["downloading"][:5]) + ")"
                return False, ("this pack has no usable .strata tier yet" + extra)
            if not ple_path:
                extra = ""
                if info.get("downloading"):
                    extra = " (still downloading: " + ", ".join(info["downloading"][:5]) + ")"
                return False, "PLE tables (PLE-Q4.gguf or PLE-Q8_0.gguf) are missing" + extra
            control = cls.find_control()
            if not control:
                return False, ("Strata Control not found (requires the 0.2.28 strata-control package, "
                               "whose serve/server.py must recognize q4s). Point BSAI_QWEN4S_CONTROL at it.")
            cfg_path = os.path.join(_PLUGIN_DIR, f"strata-q4-run-{QWEN4S_PORT}.json")
            cfg = cls._reuse_main_cfg(cfg_path, chosen, want_ctx)
            if cfg is None:
                cfg, err = cls.build_config(pack, chosen, ple_path, want_ctx, use_mtp, use_loop, gpu)
                if err:
                    return False, err

            try:
                with open(cfg_path, "w", encoding="utf-8") as fh:
                    json.dump(cfg, fh, ensure_ascii=False, indent=2)
            except OSError as e:
                return False, f"failed to write the run config: {type(e).__name__}: {e}"

            if cls._proc is not None and cls._proc.poll() is None:
                print(f"[BSAI-LLM-Strata] Qwen4 Strata 切换: {cls._active_key} -> {key}")
                cls._stop()
                time.sleep(2)

            # 自有 tracked 进程已停；再兜底清掉上一轮没被句柄回收的 Strata /
            # q4-lite / llama-server 残骸（管理器重启后丢句柄时的孤儿），并等显存回收。
            clear_orphan_engines()

            py = os.path.join(control, "python", "python.exe")
            if not os.path.isfile(py):
                py = sys.executable
            server_py = os.path.join(control, "serve", "server.py")
            env = os.environ.copy()
            # run config 里是相对 control 目录的 lib_dirs：PATH 必须用本机绝对路径
            path_parts = [cls._abs(p) for p in (cfg.get("lib_dirs") or [])] + [env.get("PATH", "")]
            env["PATH"] = os.pathsep.join([p for p in path_parts if p])
            env.setdefault("STRATA_ARENA_PIN_GIB", "auto")
            env.setdefault("STRATA_PIN_BY_NEED", "1")
            env.setdefault("STRATA_PCIE_MIN1", "1")
            env.setdefault("STRATA_COMPONENTS_DIR", os.path.join(_PLUGIN_DIR, "engines"))
            log_path = os.path.join(_PLUGIN_DIR, "strata-q4-startup.log")
            try:
                with open(log_path, "a", encoding="utf-8") as lf:
                    lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} BSAI Qwen4-Strata start "
                             f"@{QWEN4S_PORT} tier={chosen} ple={ple_key} ctx={want_ctx} "
                             f"mtp={bool(use_mtp and info.get('mtp'))} loop={bool(use_loop and info.get('loop'))} ---\n")
                    cls._proc = subprocess.Popen([py, server_py, "--engine", "strata",
                                                  "--config", cfg_path,
                                                  "--port", str(QWEN4S_PORT)],
                                                 cwd=control, env=env,
                                                 stdout=lf, stderr=subprocess.STDOUT)
            except Exception as e:
                return False, f"failed to start Strata Control: {type(e).__name__}: {e}"

            cls._active_key = key
            deadline = time.time() + wait_timeout
            while time.time() < deadline:
                time.sleep(poll_interval)
                h = cls.health(timeout=3.0)
                if h.get("ok") and h.get("models"):
                    print(f"[BSAI-LLM-Strata] Qwen4 Strata 就绪 @{QWEN4S_PORT}: {h.get('models')} "
                          f"({chosen}/{ple_key}, ctx={want_ctx})")
                    return True, f"started_and_ready @{QWEN4S_PORT}"
                if cls._proc.poll() is not None:
                    tail = []
                    for lp in (log_path, cls._abs(cfg.get("log"))):
                        try:
                            tail += open(lp, encoding="utf-8", errors="replace").read().splitlines()[-12:]
                        except Exception:
                            pass
                    return False, ("Strata Control exited. Log tail:\n" + "\n".join(tail)
                                   + "\n(common causes: engine older than 0.1.74 / not enough VRAM / pack or PLE still downloading)")
            return False, (f"timed out waiting for Qwen4 Strata to start ({wait_timeout:.0f}s). "
                           f"See strata-q4-startup.log and strata-q4-engine.log.")

    @classmethod
    def _stop(cls, timeout=20.0):
        if cls._adopted:
            print(f"[BSAI-LLM-Strata] Qwen4 Strata 服务由其他进程持有，只释放引用、不终止 @{QWEN4S_PORT}")
            cls._adopted = False
            cls._proc = None
            cls._active_key = None
            return
        proc = cls._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout)
                except Exception:
                    pass
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=10)
                except Exception:
                    pass
        cls._proc = None
        cls._active_key = None

    @classmethod
    def stop(cls):
        cls._stop()
        return {"ok": True}

    # ---------- HTTP call ----------
    @staticmethod
    def chat(messages, model=None, max_tokens=4096, temperature=0.7, timeout=1200,
             enable_thinking=False):
        """POST /v1/chat/completions（Strata Control 的 OpenAI 兼容口）。"""
        if not model:
            mids = StrataQ4Manager.models()
            model = mids[0] if mids else QWEN4S_DEFAULT_ALIAS
        url = f"{QWEN4S_BASE_URL}/chat/completions"
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if not enable_thinking:
            # Strata 的 Qwen4 模板：reasoning_effort=none 才是真关思考
            payload["reasoning_effort"] = "none"
        body = json.dumps(payload).encode("utf-8")
        status, raw = _blocking_post_json(url, body, timeout=timeout)
        if status >= 400 and not enable_thinking:
            # 老一点的 Control 不认 reasoning_effort：去掉重试一次
            payload.pop("reasoning_effort", None)
            body = json.dumps(payload).encode("utf-8")
            status, raw = _blocking_post_json(url, body, timeout=timeout)
        if status >= 400:
            raise RuntimeError(f"Qwen4-Strata HTTP {status}: {raw[:300]}")
        return json.loads(raw)


# ---------------------------------------------------------------------------
# DeepSeek-V4.1-Flash: the fifth local LLM engine option (Strata-based).
#
# DeepSeek-V4.1-Flash-1017 GGUF 不支持 llama.cpp，但 Strata 引擎原生支持
# (setup.py 的 deepseek41 family, 自带 strata-dsv41 引擎)。
#   - 模型: 用户自行下载到 ComfyUI/models/LLM/DeepSeek/  (*.gguf 分片)
#   - 引擎: 复用 Strata 安装 (与 Qwen3.8-Flash-Next 同一套 runtime)
#   - 端口: 127.0.0.1:8083
# 所有 BSAI 插件必须通过 DeepSeekManager (ensure_running / chat / base_url) 调用。
# ---------------------------------------------------------------------------
DEEPSEEK_MODEL_DIR = os.path.join(folder_paths.models_dir, "LLM", "DeepSeek")
DEEPSEEK_HOST = "127.0.0.1"
DEEPSEEK_PORT = 8083
DEEPSEEK_BASE_URL = f"http://{DEEPSEEK_HOST}:{DEEPSEEK_PORT}/v1"
DEEPSEEK_DEFAULT_ALIAS = "deepseek-v4.1-flash"

# 按 shard 文件名前缀识别 build → setup.py 的 --model 值
# (setup.py deepseek41 family 接受的 model 名)
#
# 2026-12-16: 增加 1214 版。上游 Strata 在 0.2.13 之后已不再支持 DeepSeek，
# 1214 没有官方 setup.py 通道，pack 由 tools/dsv41/pack_gguf.py 手工打（权重是
# unsloth 的 1214 UD 集），引擎本体（strata-dsv41 0.1.56）与 ds4.txt 几何原样复用。
# 可见性由 pack 是否打好决定：pack 没就绪时 1214 不出现在 build 列表里，仍走 1017。
_DEEPSEEK_1214_LABEL = "1214-IST-DAS-2.00bpw"
_DEEPSEEK_1214_PACK = "deepseek-v4.1-flash-1214-ist-das-2.00bpw"
_DEEPSEEK_1214_JSON = "strata-deepseek-v4.1-flash-1214-ist-das-2.00bpw.json"
# 2026-12-19: 1214 的 dspark 变体档。同一套权重，另复制一份 pack 目录 + 一份
# --dspark on 的 run json，工作台里与 1214 并列，切换即换推理参数。
# 实测（同 prompt / temperature=0 / 96 tokens）：生成段 0.81 → 0.87 tok/s（+7%，
# 最好一段 +14%），prefill 不受益（本机 1.1 tok/s 的预填它帮不上），端到端在长
# 提示词场景反而慢 15%。所以定位是「短提示 + 长结构化输出」专用档，默认档仍是 1214。
_DEEPSEEK_1214_DSPARK_LABEL = "1214-dspark-IST-DAS-2.00bpw"
_DEEPSEEK_1214_DSPARK_PACK = "deepseek-v4.1-flash-1214-dspark-ist-das-2.00bpw"
_DEEPSEEK_1214_DSPARK_JSON = "strata-deepseek-v4.1-flash-1214-dspark-ist-das-2.00bpw.json"
# 2026-12-19: 专家档（T8 同思路的 A 档）。1214 原生 40 层 × 384 专家、每 token 取 6 个；
# --pack-info 实测 6 专家 = 2.451 GB/token。24GB 卡只装得下 896~1293 个专家，其余全走
# CPU lane/磁盘 → 降专家数几乎是线性提速。与 dspark 档不同，这两档与普通 1214 **共用
# 同一个 pack 目录**，只差 run json 里的 --experts / DS4_STREAM，所以不需要复制 pack。
_DEEPSEEK_1214_EXP4_LABEL = "1214-exp4-IST-DAS-2.00bpw"
_DEEPSEEK_1214_EXP4_JSON = "strata-deepseek-v4.1-flash-1214-exp4-ist-das-2.00bpw.json"
_DEEPSEEK_1214_EXP4_STREAM_LABEL = "1214-exp4-stream-IST-DAS-2.00bpw"
_DEEPSEEK_1214_EXP4_STREAM_JSON = "strata-deepseek-v4.1-flash-1214-exp4-stream-ist-das-2.00bpw.json"
DEEPSEEK_PACKS_DIR = os.path.join(folder_paths.models_dir, "LLM", "Qwen3.8-Flash-Next",
                                  "Strata-data", "packs")
# label → pack 目录名（run json 的 --pack 也指向同一目录）
_DEEPSEEK_PACK_NAMES = {
    _DEEPSEEK_1214_LABEL: _DEEPSEEK_1214_PACK,
    _DEEPSEEK_1214_DSPARK_LABEL: _DEEPSEEK_1214_DSPARK_PACK,
    _DEEPSEEK_1214_EXP4_LABEL: _DEEPSEEK_1214_PACK,
    _DEEPSEEK_1214_EXP4_STREAM_LABEL: _DEEPSEEK_1214_PACK,
    "IST-DAS-2.00bpw": "deepseek-v4.1-flash-ist-das-2.00bpw",
    "IST-DAS-2.25bpw": "deepseek-v4.1-flash-ist-das-2.25bpw",
    "IST-DAS-1.75bpw": "deepseek-v4.1-flash-ist-das-1.75bpw",
    "UD-Q8_K_XL": "deepseek-v4.1-flash-ud-q8_k_xl",
}

_DEEPSEEK_BUILD_PATTERNS = [
    ("1214-UD-IQ2_XXS", _DEEPSEEK_1214_LABEL),
    ("GSQ-RCO-IQ2_XXS", "IST-DAS-2.00bpw"),
    ("GSQ-RCO-IQ2_XS",  "IST-DAS-2.25bpw"),
    ("GSQ-RCO-IQ1_M",   "IST-DAS-1.75bpw"),
    ("UD-Q8_K_XL",      "UD-Q8_K_XL"),
]

# ---------------------------------------------------------------------------
# Meta Muse-Glimmer 1.5 30B（strata-glimmer，8089）：GGUF 主模型 + mmproj 视觉侧车
# + DFlash-2 投机解码草稿侧车。规格对齐上游 strata_control/glimmer_family.py。
# 权重只放 models/LLM/glimmer（不进 C 盘）。
# ---------------------------------------------------------------------------
GLIMMER_HOST = "127.0.0.1"
GLIMMER_PORT = 8089
GLIMMER_BASE_URL = f"http://{GLIMMER_HOST}:{GLIMMER_PORT}/v1"
GLIMMER_MODEL_DIR = os.path.join(folder_paths.models_dir, "LLM", "glimmer")
GLIMMER_FAMILY = "glimmer"
GLIMMER_DEFAULT_BUILD = "GSQ-RCO-IQ3_S"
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
#: 各构建的主模型体积（GiB，仅用于候选排序）。
GLIMMER_BUILD_GIB = {
    "GSQ-RCO-IQ2_XS": 10.23, "GSQ-RCO-IQ2_S": 10.99, "GSQ-RCO-IQ3_XXS": 11.76,
    "GSQ-RCO-IQ3_S": 12.52, "NVFP4": 15.24, "UD-Q4_K_XL": 14.61, "UD-IQ4_XS": 14.60,
    "UD-Q5_K_XL": 20.28, "UD-Q6_K_XL": 24.44, "Q8_0": 27.58, "BF16": 51.90, "INT4-Q4_K": 14.61,
}
GLIMMER_SIDECAR_PREFIXES = ("dflash-", "mmproj-")
GLIMMER_ENGINE_EXES = ("strata-glimmer.exe", "strata-glimmer")

#: 同一颗 strata-glimmer 引擎上的两个档位（8090/8091 已被 hy4/nemochonk 占用，30B 也放不下两套）：
#:   glimmer      —— 标准 Meta 对齐（models/LLM/glimmer）
#:   glimmer-nsfw —— 最开放版 CHiPS-Abliterated（models/LLM/Muse-Glimmer-1.5-30B NSFW）
#: 两档共用端口 / 侧车 / 引擎，只有主模型目录与 build 表不同，切换时互斥。
GLIMMER_NSFW_MODEL_SUBDIR = "Muse-Glimmer-1.5-30B NSFW"
GLIMMER_NSFW_MODEL_DIR = os.path.join(folder_paths.models_dir, "LLM", GLIMMER_NSFW_MODEL_SUBDIR)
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
GLIMMER_TIERS = {
    "glimmer": {"dir": "glimmer", "default": GLIMMER_DEFAULT_BUILD,
                "files": GLIMMER_BUILD_FILES, "gib": GLIMMER_BUILD_GIB,
                "label": "Meta Muse-Glimmer 1.5 30B"},
    "glimmer-nsfw": {"dir": GLIMMER_NSFW_MODEL_SUBDIR, "default": GLIMMER_NSFW_DEFAULT_BUILD,
                     "files": GLIMMER_NSFW_BUILD_FILES, "gib": GLIMMER_NSFW_BUILD_GIB,
                     "label": "Meta Muse-Glimmer 1.5 30B NSFW（最开放版）"},
}


def _glimmer_tier(tier="glimmer"):
    """档位 key -> 变体描述；未知 key 一律退回标准档（节点传错不至于崩）。"""
    return GLIMMER_TIERS.get(str(tier or "glimmer"), GLIMMER_TIERS["glimmer"])


def _glimmer_tier_dir(tier="glimmer"):
    return os.path.join(folder_paths.models_dir, "LLM", _glimmer_tier(tier)["dir"])


def _glimmer_tier_of_ids(model_ids):
    """从 /v1/models 的 id 判当前是哪一档（serve 端 id = 配置里的 model_name）。

    标准档 id 形如 glimmer-gsq-rco-iq3_s；最开放版形如 glimmer-gsq-rco-chips-iq3_s。
    判不出来返回 None（外部自定义配置）。
    """
    for i in (model_ids or []):
        s = str(i).strip().lower()
        if "chips" in s or "nsfw" in s:
            return "glimmer-nsfw"
        if s.startswith("glimmer"):
            return "glimmer"
    return None


def _glimmer_control_dir():
    """找带 serve/server.py 的 control bundle（优先完整 bundle + 版本号最高）。

    与主管理器 _control_dir_for("main") 同口径：源码态 Strata/ 版式旧，
    新版 control（Strata-0.1.9x）才认得 muse-glimmer 家族。
    """
    cands = []
    try:
        for name in os.listdir(_PLUGIN_DIR):
            d = os.path.join(_PLUGIN_DIR, name)
            if os.path.isdir(d) and os.path.isfile(os.path.join(d, "serve", "server.py")):
                cands.append(d)
    except OSError:
        pass

    def _vkey(p):
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", os.path.basename(p.rstrip("\\/")))
        return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)

    def _is_bundle(p):
        return (os.path.isfile(os.path.join(p, "BUNDLE.json"))
                or os.path.isfile(os.path.join(p, "COMMIT")))

    if not cands:
        return None
    return max(cands, key=lambda d: (1 if _is_bundle(d) else 0, _vkey(d)))


# 判定一份前端皮肤是否完整：除 index.html/app.js 外，三份 CSS 必须都在，
# 否则浏览器拿到的就是只有 HTML+JS、没有样式的裸页面（卡片灰框、布局错位）。
_WEB_REQUIRED = ("index.html", "app.js", "app.css", "components.css", "tokens.css")


def _resolve_bsai_web_dir():
    """解析完整 BSAI 工作台皮肤目录（关键 CSS/JS 齐全）。

    对齐 pin 后 `Strata/serve/web` 可能只剩残缺残留（缺全部 CSS）；完整 BSAI
    皮肤在最新 control bundle 的 serve/web，pin 源码 terminal/serve/web 是上游
    stock 兜底。bundle 排在 Strata/serve/web 之前，避免先命中残缺的常驻目录。
    全部相对 _PLUGIN_DIR 解析，不写盘符/版本目录。
    """
    cands = []
    env_web = os.environ.get("BSAI_BSAI_WEB", "") or os.environ.get("BSAI_BASALT_WEB", "")
    if env_web:
        cands.append(env_web)
    # 所有 Strata-<ver> control bundle，按版本号倒序：升级出新版本自动排前，
    # 不写死具体版本号，也不依赖单一选目录函数；全部相对 _PLUGIN_DIR 解析。
    def _bundle_vkey(p):
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", os.path.basename(p.rstrip("\\/")))
        return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)
    bundle_dirs = []
    try:
        for name in os.listdir(_PLUGIN_DIR):
            d = os.path.join(_PLUGIN_DIR, name)
            if os.path.isdir(d) and re.match(r"^Strata-\d+\.\d+\.\d+", name):
                bundle_dirs.append(d)
    except OSError:
        pass
    bundle_dirs.sort(key=_bundle_vkey, reverse=True)
    for b in bundle_dirs:
        cands.append(os.path.join(b, "serve", "web"))
    cands.append(os.path.join(_PLUGIN_DIR, "Strata", "serve", "web"))
    cands.append(os.path.join(_PLUGIN_DIR, "Strata", "terminal", "serve", "web"))

    def _complete(d):
        return os.path.isdir(d) and all(
            os.path.isfile(os.path.join(d, f)) for f in _WEB_REQUIRED)

    for d in cands:
        if _complete(d):
            return d
    for d in cands:
        if os.path.isdir(d):
            return d
    return cands[0] if cands else ""


def _resolve_basalt_web_dir():
    """8087 BSAI 工作台静态根（委托通用皮肤解析）。"""
    return _resolve_bsai_web_dir()


def _local_strata_dir():
    """插件内本地 Strata 目录（run json 落点 + 启动 cwd），不做 git-pin 校验。

    glimmer / 1214 这类「engine 走 engines/ 组件、control 出 serve/server.py」的
    启动通道，只需要一个带 setup.py 或 START-HERE.bat 的工作目录；pin 校验只约束
    setup.py 自编译通道。引擎真的缺失由 _env_guard(shape) 拦，不靠这条兜底。
    """
    p = os.path.join(_PLUGIN_DIR, "Strata")
    if os.path.isdir(p) and (os.path.isfile(os.path.join(p, "setup.py"))
                             or os.path.isfile(os.path.join(p, "START-HERE.bat"))):
        return p
    return None


# Glimmer run-config 自愈：换机 / 整包拷贝后，旧 json 里写死的上一台机绝对路径
# （旧版本目录、别的盘符 pack、旧 bundle cwd）按本机 models 目录与插件根重接。
# 与主档 _heal_main_route_cfg 同口径：只在文件真的改了时落盘，并留 .bak_before_glimmer_heal。
_GLIMMER_PATH_FLAGS = ("--model", "--draft", "--mmproj")


def _heal_glimmer_json_cfg(json_file, model_dir=None):
    """把 Glimmer run config 里的失效绝对路径重接到本机；返回改动说明列表（空=无需改）。

    model_dir 为空时按标准档目录扫；最开放版传它自己的权重目录，两档各扫各的。
    已经是相对路径的字段一律不动：管理器侧会把它们统一写成「相对 Strata/」的形式，
    这里再改回绝对路径就会两边来回打架。
    """
    if not os.path.isfile(json_file):
        return []
    try:
        with open(json_file, encoding="utf-8-sig") as fh:
            cfg = json.load(fh)
    except Exception:
        return []

    local = {}
    scan_dir = model_dir or GLIMMER_MODEL_DIR
    if os.path.isdir(scan_dir):
        for name in os.listdir(scan_dir):
            p = os.path.join(scan_dir, name)
            if os.path.isfile(p):
                local[name.lower()] = p

    # run json 所在目录就是引擎 cwd，相对路径一律按它解析；改写后也按它写回相对路径，
    # 保证本文件永远不会把相对配置改成绝对路径（否则整包换机必废）。
    root = os.path.dirname(os.path.abspath(json_file))

    def _as_rel(p):
        try:
            return os.path.relpath(p, root).replace(os.sep, "/")
        except ValueError:      # Windows 跨盘符无公共前缀
            return p

    def _remap(val):
        if not val or not isinstance(val, str) or val.startswith("component:"):
            return val, False
        if os.path.isabs(val):
            if os.path.isfile(val):
                return val, False        # 本机有效绝对路径不动
        else:
            resolved = os.path.normpath(os.path.join(root, val.replace("/", os.sep)))
            if os.path.isfile(resolved):
                # 相对路径已能落到本档目录 → 原样保留，绝不动
                if os.path.normcase(os.path.dirname(resolved)) == os.path.normcase(scan_dir):
                    return val, False
                base = os.path.basename(resolved).lower()
                cand = local.get(base)
                return (_as_rel(cand), True) if cand else (val, False)
        base = os.path.basename(val.replace("/", os.sep)).lower()
        cand = local.get(base)
        return (_as_rel(cand), True) if cand else (val, False)

    changed = []

    def _rewrite_args(args):
        args = [str(a) for a in (args or [])]
        for i, a in enumerate(args):
            if i and args[i - 1] in _GLIMMER_PATH_FLAGS:
                nv, ok = _remap(a)
                if ok:
                    args[i] = nv
                    changed.append(f"{args[i-1]} → 本机 {os.path.basename(nv)}")
        return args

    cfg["args"] = _rewrite_args(cfg.get("args"))
    cfg["args_written"] = _rewrite_args(cfg.get("args_written"))

    for key in ("glimmer_mmproj", "glimmer_draft"):
        v = cfg.get(key)
        nv, ok = _remap(v)
        if ok:
            cfg[key] = nv
            changed.append(f"{key} → 本机 {os.path.basename(nv)}")

    if str(cfg.get("cwd") or ".") != ".":
        cfg["cwd"] = "."
        changed.append('cwd = "."')

    # 日志落在插件内 Strata/ 目录，与管理器（bsai_model_manager.py）同一口径：
    # 两边都按本机路径现算，不写死盘符；口径不同会导致每次启动互相改写这个字段。
    want_log = os.path.join(_local_strata_dir() or _PLUGIN_DIR,
                            os.path.basename(json_file).replace(".json", ".log"))
    if str(cfg.get("log") or "") != want_log:
        cfg["log"] = want_log
        changed.append("log 改回插件内 Strata 目录")

    tok = cfg.get("tokenizer")
    if tok and isinstance(tok, str) and os.path.isabs(tok) and not os.path.isdir(tok):
        cfg["tokenizer"] = ""
        changed.append("tokenizer 失效绝对路径已清除")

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
        bak = json_file + ".bak_before_glimmer_heal"
        if not os.path.exists(bak):
            shutil.copy2(json_file, bak)
        with open(json_file, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=4)
    except OSError as e:
        print(f"[BSAI-LLM-Strata] Glimmer 配置写盘失败（本次按内存里改好的用）: {e}")
    return changed


class DeepSeekManager:
    """Auto-discover DeepSeek-V4.1-Flash GGUF shards under models/LLM/DeepSeek,
    run Strata's setup.py with --family deepseek41, start the strata-dsv41
    server on 127.0.0.1:8083, and health-check /v1/models."""

    _lock = threading.Lock()
    _proc = None
    _model_ids = []
    _active_build = None

    @classmethod
    def pack_ready(cls, label):
        """pack 目录里 tensors.txt + tokenizer/vocab.json 都在，引擎才认这一套权重。"""
        name = _DEEPSEEK_PACK_NAMES.get(label)
        if not name:
            return False
        base = os.path.join(DEEPSEEK_PACKS_DIR, name)
        return (os.path.isfile(os.path.join(base, "tensors.txt"))
                and os.path.isfile(os.path.join(base, "tokenizer", "vocab.json")))

    # ---------- discovery ----------
    @classmethod
    def list_builds(cls):
        """Return [build_label, ...] for every build whose shards exist
        under models/LLM/DeepSeek (recursive)."""
        found = set()
        if not os.path.isdir(DEEPSEEK_MODEL_DIR):
            return []
        for root, _dirs, files in os.walk(DEEPSEEK_MODEL_DIR):
            for f in files:
                low = f.lower()
                if not low.endswith(".gguf"):
                    continue
                for pat, label in _DEEPSEEK_BUILD_PATTERNS:
                    if pat.lower() in low and "engram" not in low and "mmproj" not in low and "dspark" not in low:
                        found.add(label)
                        break
        # 1214 只有在自建 pack 就绪后才进入候选（否则会抢走默认档却没得跑）
        if _DEEPSEEK_1214_LABEL in found and not cls.pack_ready(_DEEPSEEK_1214_LABEL):
            found.discard(_DEEPSEEK_1214_LABEL)
        # dspark 变体与 1214 共用权重，只有推理参数不同；它自己的 pack 目录就绪才出现
        if (_DEEPSEEK_1214_LABEL in found
                and cls.pack_ready(_DEEPSEEK_1214_DSPARK_LABEL)):
            found.add(_DEEPSEEK_1214_DSPARK_LABEL)
        # 专家档与 1214 共用同一个 pack 目录（run json 里多 --experts / DS4_STREAM），
        # pack 就绪即出现，不需要额外复制权重目录。
        if _DEEPSEEK_1214_LABEL in found:
            found.add(_DEEPSEEK_1214_EXP4_LABEL)
            found.add(_DEEPSEEK_1214_EXP4_STREAM_LABEL)
        # 优先级: 1214 (最新) > 1214-dspark > 1214-exp4 > 1214-exp4-stream > 2.00bpw > 2.25 > 1.75 > UD-Q8
        order = {_DEEPSEEK_1214_LABEL: 0, _DEEPSEEK_1214_DSPARK_LABEL: 0.5,
                 _DEEPSEEK_1214_EXP4_LABEL: 0.6, _DEEPSEEK_1214_EXP4_STREAM_LABEL: 0.7,
                 "IST-DAS-2.00bpw": 1,
                 "IST-DAS-2.25bpw": 2, "IST-DAS-1.75bpw": 3, "UD-Q8_K_XL": 4}
        return sorted(found, key=lambda x: order.get(x, 99))

    @classmethod
    def detect_build(cls):
        builds = cls.list_builds()
        return builds[0] if builds else None

    @classmethod
    def has_engram(cls):
        if not os.path.isdir(DEEPSEEK_MODEL_DIR):
            return False
        for root, _dirs, files in os.walk(DEEPSEEK_MODEL_DIR):
            for f in files:
                if "engram" in f.lower() and f.lower().endswith(".gguf"):
                    return True
        return False

    # ---------- health ----------
    @classmethod
    def health(cls, timeout=1.5):
        url = f"http://{DEEPSEEK_HOST}:{DEEPSEEK_PORT}/v1/models"
        try:
            status, body = _blocking_get_json(url, timeout=timeout)
            data = json.loads(body)
            cls._model_ids = [m.get("id", "?") for m in data.get("data", [])]
            return {"ok": True, "models": cls._model_ids}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @classmethod
    def models(cls):
        h = cls.health(timeout=1.0)
        return h.get("models") or cls._model_ids

    @classmethod
    def base_url(cls):
        return DEEPSEEK_BASE_URL

    # ---------- run script ----------
    @classmethod
    def _find_run_script(cls, install):
        """Pick the deepseek run-*.bat generated by setup.py."""
        if not install or not os.path.isdir(install):
            return None
        cands = []
        for f in os.listdir(install):
            low = f.lower()
            if low.startswith("run-") and low.endswith(".bat"):
                # deepseek build names contain these tokens
                if any(tok in low for tok in ("deepseek", "ist-das", "ud-q8", "2.00bpw", "2.25bpw", "1.75bpw")):
                    cands.append(os.path.join(install, f))
        if cands:
            cands.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            return cands[0]
        # fallback: 任何 run-*.bat (单模型环境)
        for f in os.listdir(install):
            low = f.lower()
            if low.startswith("run-") and low.endswith(".bat"):
                return os.path.join(install, f)
        return None

    # ---------- ensure running ----------
    @classmethod
    def ensure_running(cls, wait_timeout=600.0, poll_interval=3.0, model_build=None):
        _env_ok, _env_msg = _env_guard("glimmer")   # 8089 的引擎缺失/不适配本机显卡时先补
        if not _env_ok:
            return False, _env_msg
        target = model_build or cls.detect_build()
        _h = cls.health(timeout=1.0)
        # BSAI 2026-11-01: 端口上已有健康且带模型的服务就直接认账 —— 不论这个进程
        # 是否是本模块实例自己启动的。原判定要求 cls._proc 不为 None, 而任何用
        # importlib 重新加载本文件的调用方(如 BSAI_QwenNodes 的 HTTP backend)拿到的是
        # 全新模块, _proc=None, 于是把已就绪的引擎杀掉重来: setup.py ~5 分钟 + 引擎
        # 加载 ~5 分钟, 白白丢掉一个正在服务的实例。唯一不短路的情况是本模块确实
        # 持有另一个 build 的活进程 —— 那是真正的切换, 交给下面的 _stop 分支。
        if (_h.get("ok") and _h.get("models")
                and not (cls._proc is not None and cls._proc.poll() is None
                         and cls._active_build not in (None, target))):
            return True, f"already_running ({cls._active_build or target or '?'})"

        if not target:
            return False, ("No DeepSeek-V4.1-Flash GGUF shards found. Download the model into "
                           "ComfyUI/models/LLM/DeepSeek/ (for example the four IQ2_XXS shards plus the Engram file).")

        with cls._lock:
            _h2 = cls.health(timeout=1.0)
            if (cls._proc is not None and cls._proc.poll() is None
                    and cls._active_build == target
                    and _h2.get("ok") and _h2.get("models")):
                return True, f"already_running ({target})"

            # 1214 系档走 run json 通道（install 只做 json 落点与 cwd，dsv41 引擎在
            # Strata/engine-dsv41 里），不受源码 checkout 的 git-pin 校验限制；
            # 老 setup.py 通道仍要求 pin 通过的完整 install。
            is_json_launch = target in (_DEEPSEEK_1214_LABEL, _DEEPSEEK_1214_DSPARK_LABEL,
                                        _DEEPSEEK_1214_EXP4_LABEL, _DEEPSEEK_1214_EXP4_STREAM_LABEL)
            install = StrataManager.find_install() or (_local_strata_dir() if is_json_launch else None)
            if not install:
                return False, ("No Strata engine install found. Run the Qwen3.8-Flash-Next "
                               "backend once to install the Strata runtime, or check BSAI-LLM-Strata/Strata/.")
            venv_py = StrataManager.ensure_strata_venv()
            setup_py = os.path.join(install, "setup.py")
            if not is_json_launch and not os.path.exists(setup_py):
                return False, f"setup.py not found at {setup_py}"

            # 若切换 build, 先停掉旧进程
            if cls._proc is not None and cls._proc.poll() is None and cls._active_build != target:
                print(f"[BSAI-LLM-Strata] DeepSeek 切换模型: {cls._active_build} -> {target}")
                cls._stop()
                time.sleep(2)

            # 1214 与 1214-dspark 没有官方 setup.py 通道：直接按各自的 run json 起引擎
            # （与 8081 管理器同一条路）；两者只差 --dspark 与 pack 目录名。
            if is_json_launch:
                return cls._launch_via_json(install, wait_timeout=wait_timeout,
                                            poll_interval=poll_interval, label=target)

            log_path = os.path.join(_PLUGIN_DIR, "deepseek-setup.log")
            args = [
                venv_py or sys.executable, setup_py,
                "--family", "deepseek41",
                "--model", target,
                "--gguf-dir", DEEPSEEK_MODEL_DIR,
                "--port", str(DEEPSEEK_PORT),
                "--no-browser",
                "--no-start", "--yes",
            ]
            print(f"[BSAI-LLM-Strata] 准备 DeepSeek-V4.1-Flash ({target}) ...")
            try:
                with open(log_path, "a", encoding="utf-8", errors="replace") as lf:
                    lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} DeepSeek setup "
                             f"model={target} ---\n")
                    p = subprocess.Popen(
                        args, cwd=install,
                        stdout=lf, stderr=subprocess.STDOUT,
                    )
                    p.wait(timeout=wait_timeout)
                    rc = p.returncode
            except subprocess.TimeoutExpired:
                return False, f"setup.py timed out ({wait_timeout:.0f}s). See deepseek-setup.log."
            except Exception as e:
                return False, f"failed to start setup.py: {type(e).__name__}: {e}"

            if rc != 0:
                try:
                    tail = open(log_path, encoding="utf-8", errors="replace").read().splitlines()[-25:]
                except Exception:
                    tail = []
                return False, "setup.py failed. Engine log:\n" + "\n".join(tail)

            run_script = cls._find_run_script(install)
            if not run_script:
                return False, "setup.py finished but produced no run-*.bat. See deepseek-setup.log."

            creationflags = 0
            if sys.platform == "win32":
                creationflags = subprocess.CREATE_NEW_CONSOLE
            try:
                cls._proc = subprocess.Popen(
                    ["cmd.exe", "/c", run_script],
                    cwd=os.path.dirname(run_script),
                    creationflags=creationflags,
                    close_fds=True,
                )
            except Exception as e:
                return False, f"failed to start {os.path.basename(run_script)}: {type(e).__name__}: {e}"

            deadline = time.time() + wait_timeout
            while time.time() < deadline:
                time.sleep(poll_interval)
                h = cls.health(timeout=2.0)
                if h.get("ok") and h.get("models"):
                    cls._active_build = target
                    print(f"[BSAI-LLM-Strata] DeepSeek 引擎就绪 @{DEEPSEEK_PORT}: {h.get('models')}")
                    return True, f"started_and_ready @{DEEPSEEK_PORT}"
                if cls._proc.poll() is not None:
                    try:
                        tail = open(log_path, encoding="utf-8", errors="replace").read().splitlines()[-20:]
                    except Exception:
                        tail = []
                    return False, "The DeepSeek service process exited. Log:\n" + "\n".join(tail)
            return False, f"timed out waiting for DeepSeek to start ({wait_timeout:.0f}s). See deepseek-setup.log."

    @classmethod
    def _launch_via_json(cls, install, wait_timeout=1800.0, poll_interval=3.0,
                         label=None):
        """起 1214 系档：Strata 自带 serve/server.py + run json（exe/args/port/env 都在 json 里）。
        setup.py 只认 1017 的固定文件名与 sha256，1214 的权重名完全不同，所以绕开它。
        label 缺省=普通 1214；传 dspark 标签则用 --dspark on 的那份 json/pack。"""
        label = label or _DEEPSEEK_1214_LABEL
        if label == _DEEPSEEK_1214_DSPARK_LABEL:
            cfg_name, pack_name = _DEEPSEEK_1214_DSPARK_JSON, _DEEPSEEK_1214_DSPARK_PACK
        elif label == _DEEPSEEK_1214_EXP4_LABEL:
            cfg_name, pack_name = _DEEPSEEK_1214_EXP4_JSON, _DEEPSEEK_1214_PACK
        elif label == _DEEPSEEK_1214_EXP4_STREAM_LABEL:
            cfg_name, pack_name = _DEEPSEEK_1214_EXP4_STREAM_JSON, _DEEPSEEK_1214_PACK
        else:
            cfg_name, pack_name = _DEEPSEEK_1214_JSON, _DEEPSEEK_1214_PACK
        cfg = os.path.join(install, cfg_name)
        server_py = os.path.join(install, "serve", "server.py")
        pack = os.path.join(DEEPSEEK_PACKS_DIR, pack_name)
        if not os.path.isfile(os.path.join(pack, "tensors.txt")):
            return False, f"1214 pack 未就绪: {pack}"
        if not (os.path.isfile(cfg) and os.path.isfile(server_py)):
            return False, f"缺少 run json 或 serve/server.py: {install}"

        py = StrataManager.ensure_strata_venv() or sys.executable
        try:
            cls._stop()
        except Exception:
            pass
        log_path = os.path.join(_PLUGIN_DIR, "deepseek-1214-engine.log")
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        print(f"[BSAI-LLM-Strata] 启动 DeepSeek-V4.1-Flash {label} (run json) ...")
        try:
            with open(log_path, "a", encoding="utf-8", errors="replace") as lf:
                lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} launch 1214 ---\n")
                cls._proc = subprocess.Popen(
                    [py, server_py, "--engine", "strata", "--config", cfg,
                     "--port", str(DEEPSEEK_PORT)],
                    cwd=install, creationflags=creationflags,
                    stdout=lf, stderr=subprocess.STDOUT,
                )
        except Exception as e:
            return False, f"启动 1214 引擎失败: {type(e).__name__}: {e}"

        deadline = time.time() + wait_timeout
        while time.time() < deadline:
            time.sleep(poll_interval)
            h = cls.health(timeout=2.0)
            if h.get("ok") and h.get("models"):
                cls._active_build = label
                print(f"[BSAI-LLM-Strata] DeepSeek {label} 就绪 @{DEEPSEEK_PORT}: {h.get('models')}")
                return True, f"started_and_ready @{DEEPSEEK_PORT}"
            if cls._proc is not None and cls._proc.poll() is not None:
                try:
                    tail = open(log_path, encoding="utf-8", errors="replace").read().splitlines()[-20:]
                except Exception:
                    tail = []
                return False, "1214 服务进程已退出。日志:\n" + "\n".join(tail)
        return False, f"等待 1214 引擎超时 ({wait_timeout:.0f}s)，见 deepseek-1214-engine.log"

    @classmethod
    def _stop(cls, timeout=15.0):
        proc = cls._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout)
                except Exception:
                    pass
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=10)
                except Exception:
                    pass
        cls._proc = None
        cls._model_ids = []

    @classmethod
    def stop(cls):
        cls._stop()
        return {"ok": True}

    # ---------- HTTP call ----------
    @staticmethod
    def chat(messages, model=None, max_tokens=8192, temperature=0.7, timeout=600):
        if not model:
            mids = DeepSeekManager.models()
            model = mids[0] if mids else DEEPSEEK_DEFAULT_ALIAS
        url = f"{DEEPSEEK_BASE_URL}/chat/completions"
        body = json.dumps({
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }).encode("utf-8")
        status, raw = _blocking_post_json(url, body, timeout=timeout)
        if status >= 400:
            raise RuntimeError(f"DeepSeek HTTP {status}: {raw[:300]}")
        return json.loads(raw)


# ---------------------------------------------------------------------------
# GlimmerManager — local Muse-Glimmer 1.5 30B (strata-glimmer @127.0.0.1:8089)
# 所有 BSAI 插件必须通过 GlimmerManager (ensure_running / models / base_url /
# stop) 调用；配置由 control bundle setup.py 生成，引擎走 Control serve/server.py。
# ---------------------------------------------------------------------------
class GlimmerManager:
    """Auto-discover the Muse-Glimmer 1.5 30B GGUF under models/LLM/glimmer,
    generate the run config via the control bundle setup.py, and start the
    strata-glimmer server through the Control serve/server.py on 8089.
    Health-checks /v1/models like the other Strata-family managers."""

    _lock = threading.Lock()
    _proc = None
    _model_ids = []
    _active_build = None
    _active_tier = None

    # ---------- discovery ----------
    @classmethod
    def _scan(cls, tier="glimmer"):
        """Return (build, gguf_path) for the main model GGUF; mmproj-/dflash-
        sidecars are ignored. (None, None) when no main model is on disk."""
        spec = _glimmer_tier(tier)
        model_dir = _glimmer_tier_dir(tier)
        if not os.path.isdir(model_dir):
            return None, None
        found = {}
        try:
            names = os.listdir(model_dir)
        except OSError:
            return None, None
        for f in names:
            low = f.lower()
            if low.startswith(GLIMMER_SIDECAR_PREFIXES) or not low.endswith(".gguf"):
                continue
            for build, fname in spec["files"].items():
                if f.lower() == fname.lower():
                    found[build] = os.path.join(model_dir, f)
                    break
        if not found:
            return None, None
        if spec["default"] in found:
            return spec["default"], found[spec["default"]]
        build = sorted(found, key=lambda b: spec["gib"].get(b, 99))[0]
        return build, found[build]

    # ---------- health ----------
    @classmethod
    def health(cls, timeout=1.5):
        url = f"http://{GLIMMER_HOST}:{GLIMMER_PORT}/v1/models"
        try:
            _status, body = _blocking_get_json(url, timeout=timeout)
            data = json.loads(body)
            cls._model_ids = [m.get("id", "?") for m in data.get("data", [])]
            return {"ok": True, "models": cls._model_ids}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @classmethod
    def models(cls):
        h = cls.health(timeout=1.0)
        return h.get("models") or cls._model_ids

    @classmethod
    def base_url(cls):
        return GLIMMER_BASE_URL

    # ---------- config generation ----------
    @classmethod
    def _ensure_config(cls, install, control, build, tier="glimmer"):
        """Ensure strata-glimmer-<build>.json exists in the install dir; if
        missing, generate it through the control bundle setup.py (runpy
        bootstrap, because the embedded Python is isolated .pth layout)."""
        model_dir = _glimmer_tier_dir(tier)
        json_file = os.path.join(install, f"strata-glimmer-{build.lower()}.json")
        if os.path.isfile(json_file):
            _heal_glimmer_json_cfg(json_file, model_dir)
            return json_file

        setup_py = os.path.join(control, "setup.py")
        if not os.path.isfile(setup_py):
            setup_py = os.path.join(install, "setup.py")
        if not os.path.isfile(setup_py):
            raise FileNotFoundError(f"setup.py not found for Glimmer config: {setup_py}")

        venv_py = StrataManager.ensure_strata_venv() or sys.executable
        log_path = os.path.join(_PLUGIN_DIR, "glimmer-setup.log")
        root = os.path.dirname(setup_py)
        # 隔离 .pth 下 bundle setup.py 不自插 ROOT，runpy 引导先把 bundle ROOT 塞进 sys.path。
        bootstrap = (
            "import sys,runpy; "
            f"sys.path.insert(0, r'{root}'); "
            f"sys.argv=[r'{setup_py}']+sys.argv[1:]; "
            f"runpy.run_path(r'{setup_py}', run_name='__main__')"
        )
        cmd = [
            venv_py, "-c", bootstrap, setup_py,
            "--family", GLIMMER_FAMILY, "--model", build,
            "--gguf-dir", model_dir, "--models-dir", folder_paths.models_dir,
            "--port", str(GLIMMER_PORT), "--no-browser", "--no-start", "--yes",
        ]
        env = os.environ.copy()
        # bundle home() 只在 CONTROL 模式认 STRATA_INSTALL_DIR；配置/tokenizer 落 install。
        env["STRATA_INSTALL_DIR"] = install
        env["STRATA_CONTROL_INSTALL"] = "1"
        # component:strata-glimmer 要靠它在 engines/shapes/glimmer 下解析到本机引擎。
        env.setdefault("STRATA_COMPONENTS_DIR", os.path.join(_PLUGIN_DIR, "engines"))
        with open(log_path, "a", encoding="utf-8", errors="replace") as lf:
            lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} glimmer setup build={build} ---\n")
            try:
                p = subprocess.Popen(cmd, cwd=install, env=env,
                                     stdout=lf, stderr=subprocess.STDOUT)
                p.wait(timeout=300)
                rc = p.returncode
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"setup.py 超时 (300s), 日志: {log_path}")
        if rc != 0:
            raise RuntimeError(f"setup.py failed rc={rc}, see {log_path}")
        if not os.path.isfile(json_file):
            raise FileNotFoundError(f"setup.py finished but no config: {json_file}")
        return json_file

    # ---------- ensure running ----------
    @classmethod
    def ensure_running(cls, wait_timeout=1800.0, poll_interval=3.0, tier="glimmer"):
        """tier: "glimmer" = 标准档；"glimmer-nsfw" = CHiPS-Abliterated 最开放版。

        两档共用 8089 与同一颗 strata-glimmer 引擎，只能存在一个：端口上已经有健康服务
        且记录的档位与本次请求不同时，先停掉再起（否则会把另一档的模型当成本档返回）。
        """
        tier = tier if tier in GLIMMER_TIERS else "glimmer"
        target, _gguf = cls._scan(tier)
        _h = cls.health(timeout=1.0)
        cur_tier = _glimmer_tier_of_ids(_h.get("models")) or cls._active_tier
        # 端口上已有健康且带模型的服务就认账，不论进程是不是本实例拉起的；
        # 但已在跑的是另一档时不能认（NSFW / 标准档会互相串），交给下面释放端口重起。
        if (_h.get("ok") and _h.get("models")
                and cur_tier in (None, tier)
                and not (cls._proc is not None and cls._proc.poll() is None
                         and cls._active_build not in (None, target))):
            return True, f"already_running ({cur_tier or '?'}/{cls._active_build or target or '?'})"

        if not target:
            return False, (f"No {_glimmer_tier(tier)['label']} main GGUF found under "
                           f"{_glimmer_tier_dir(tier)}{os.sep}. "
                           "Download the main GGUF plus mmproj- and dflash- sidecars there first.")

        with cls._lock:
            _h2 = cls.health(timeout=1.0)
            if (cls._proc is not None and cls._proc.poll() is None
                    and cls._active_build == target and cls._active_tier == tier
                    and _h2.get("ok") and _h2.get("models")):
                return True, f"already_running ({target})"

            # install 只做 run json 落点与启动 cwd；引擎 exe 走 engines/shapes/glimmer 的
            # component。所以不再用 find_install() 的 git-pin 校验把整条链路卡死，
            # 退到本地 Strata/ 或 control bundle 都能起。
            install = StrataManager.find_install() or _local_strata_dir()
            control = _glimmer_control_dir()
            if not control:
                return False, "No Strata Control bundle with serve/server.py found."
            if not install:
                install = control

            try:
                json_file = cls._ensure_config(install, control, target, tier)
                healed = _heal_glimmer_json_cfg(json_file, _glimmer_tier_dir(tier))
                if healed:
                    print(f"[BSAI-LLM-Strata] Glimmer[{tier}] 配置已按本机自愈:")
                    for line in healed:
                        print(f"[BSAI-LLM-Strata]   · {line}")
            except Exception as e:
                return False, f"Glimmer config generation failed: {type(e).__name__}: {e}"

            # 切换档位/构建时先停旧实例，释放端口与显存。
            if cls._proc is not None and cls._proc.poll() is None and (
                    cls._active_build != target or cls._active_tier != tier):
                print(f"[BSAI-LLM-Strata] Glimmer 切换: "
                      f"{cls._active_tier or '?'}/{cls._active_build} -> {tier}/{target}")
                cls._stop()
                time.sleep(2)
            # 8089 上还有别的实例（管理器起的同族服务 / 本插件上一轮遗留 / 另一档）也要先让位：
            # 两个 30B 不能并存，端口被旧实例占着 serve/server.py 会直接退出。
            _cur2 = _glimmer_tier_of_ids(_h2.get("models")) or cls._active_tier
            if _pids_listening_on(GLIMMER_PORT):
                print(f"[BSAI-LLM-Strata] 8089 上已有实例（{_cur2 or '未知'}，本次要 {tier}），"
                      f"起新实例前先释放端口")
                cls._release_port()

            server_py = os.path.join(control, "serve", "server.py")
            if not os.path.isfile(server_py):
                return False, f"serve/server.py missing in control: {control}"
            venv_py = StrataManager.ensure_strata_venv() or sys.executable

            env = os.environ.copy()
            env.setdefault("STRATA_COMPONENTS_DIR", os.path.join(_PLUGIN_DIR, "engines"))
            creationflags = subprocess.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0
            try:
                cls._proc = subprocess.Popen(
                    [venv_py, server_py, "--engine", "strata", "--config", json_file,
                     "--port", str(GLIMMER_PORT)],
                    cwd=install, env=env, creationflags=creationflags, close_fds=True,
                )
            except Exception as e:
                return False, f"failed to start strata-glimmer: {type(e).__name__}: {e}"

            deadline = time.time() + wait_timeout
            while time.time() < deadline:
                time.sleep(poll_interval)
                h = cls.health(timeout=2.0)
                if h.get("ok") and h.get("models"):
                    cls._active_build = target
                    cls._active_tier = tier
                    print(f"[BSAI-LLM-Strata] Glimmer[{tier}] 引擎就绪 "
                          f"@{GLIMMER_PORT}: {h.get('models')}")
                    return True, f"started_and_ready @{GLIMMER_PORT}"
                if cls._proc.poll() is not None:
                    return False, ("The Glimmer service process exited. "
                                   "See glimmer-setup.log / strata-glimmer-*.log.")
            return False, f"timed out waiting for Glimmer to start ({wait_timeout:.0f}s)."

    # ---------- process control ----------
    @classmethod
    def _stop(cls, timeout=15.0):
        proc = cls._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout)
                except Exception:
                    pass
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=10)
                except Exception:
                    pass
        cls._proc = None
        cls._model_ids = []

    @classmethod
    def stop(cls):
        cls._stop()
        return {"ok": True}

    @classmethod
    def _release_port(cls):
        """收掉 8089 上不属于本实例的 Glimmer 服务（另一档 / 管理器起的同族服务）。

        只认命令行里带 strata-glimmer / serve.server 的进程，避免误杀端口上的其它程序。
        """
        killed = []
        for pid in _pids_listening_on(GLIMMER_PORT):
            try:
                import psutil  # type: ignore
                cmd = " ".join(psutil.Process(pid).cmdline() or []).lower()
            except Exception:
                continue
            if not ("strata-glimmer" in cmd or "serve.server" in cmd or "serve\\server.py" in cmd):
                continue
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                               capture_output=True, timeout=15)
                killed.append(pid)
            except Exception:
                pass
        if killed:
            print(f"[BSAI-LLM-Strata] 已释放 8089 旧实例: {killed}")
            time.sleep(1.5)
        return killed


# ---------------------------------------------------------------------------
# Hy4.1-Flash / NemoChonk 形状档：
#   strata-hy4 @8090        —— 腾讯 Hy4.1-Flash 220B-A12B（.strata + Engram + Vision + DFly2.1）
#   strata-nemochonk @8091  —— Mistral 5 Nano NemoChonk-95B-A7B（.strata + DMTP-5 + Vision）
# 两者都是「形状引擎」：引擎程序在 engines/shapes/<shape>/engine/，run config 里写
# component:strata-hy4 / component:strata-nemochonk，由 control 的 serve/server.py 拉起。
# 所有 BSAI 插件统一走 Hy4Manager / NemoChonkManager 的
# ensure_running / models / base_url / health / stop。
# ---------------------------------------------------------------------------
HY4_HOST = "127.0.0.1"
HY4_PORT = 8090
HY4_BASE_URL = f"http://{HY4_HOST}:{HY4_PORT}/v1"
HY4_MODEL_DIR = os.path.join(folder_paths.models_dir, "LLM", "Hy4.1-Flash")
HY4_FAMILY = "hy4-flash"
HY4_TAG = "hy4-flash-"
HY4_DEFAULT_BUILD = "IQ2_CH"
#: 0.2.43 起 Hy4.1-Flash 只发 AngelSlim GGUF：每档两片（shard1 主干+专家 / shard2 共享 Engram）。
HY4_BUILD_FILES = {
    "IQ2_CH": "Hy4.1-flash-IQ2_CH-00001-of-00002.gguf",
    "IQ2_AH": "Hy4.1-flash-IQ2_AH-00001-of-00002.gguf",
    "Q4_K_M": "Hy4.1-flash-Q4_K_M-00001-of-00002.gguf",
}
HY4_BUILD_EXTRA = {b: (f"Hy4.1-flash-{b}-00002-of-00002.gguf",) for b in HY4_BUILD_FILES}
HY4_BUILD_GIB = {"IQ2_CH": 117.44, "IQ2_AH": 125.73, "Q4_K_M": 156.79}
HY4_SIDECARS = {
    "drafter": "Hy4.1-flash-DFly2.1-Q8_0.gguf",
    "vision": "mmproj-Hy4.1-flash-bf16.gguf",
    "tokenizer": "tokenizer.json",
}

NEMOCHONK_HOST = "127.0.0.1"
NEMOCHONK_PORT = 8091
NEMOCHONK_BASE_URL = f"http://{NEMOCHONK_HOST}:{NEMOCHONK_PORT}/v1"
NEMOCHONK_MODEL_DIR = os.path.join(folder_paths.models_dir, "LLM", "NemoChonk")
NEMOCHONK_FAMILY = "nemochonk"
NEMOCHONK_TAG = "nemochonk-"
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

#: run config 里带路径的参数：换机后按本机权重目录重接（hy4 用 --engram/--vision-shard，
#: NemoChonk 用 --mtp/--vision；多写几个名字对不上的参数没有副作用）。
_SHAPE_JSON_PATH_FLAGS = ("--model", "--draft", "--mtp", "--mmproj", "--vision",
                          "--vision-shard", "--engram", "--tokenizer")


def _heal_shape_json_cfg(json_file, model_dir, label="shape"):
    """把旧 run config 里的失效绝对路径重接到本机；返回改动说明（空=无需改）。"""
    if not os.path.isfile(json_file):
        return []
    try:
        with open(json_file, "r", encoding="utf-8-sig") as fh:
            cfg = json.load(fh)
    except Exception:
        return []

    local = {}
    if os.path.isdir(model_dir):
        for name in os.listdir(model_dir):
            p = os.path.join(model_dir, name)
            if os.path.isfile(p):
                local[name.lower()] = p
        tok = os.path.join(model_dir, "tokenizer")
        if os.path.isdir(tok):
            for name in os.listdir(tok):
                p = os.path.join(tok, name)
                if os.path.isfile(p):
                    local[name.lower()] = p

    def _remap(val):
        if not val or not isinstance(val, str) or val.startswith("component:"):
            return val, False
        if os.path.isabs(val) and os.path.exists(val):
            return val, False
        cand = local.get(os.path.basename(val.replace("/", os.sep)).lower())
        if cand is not None:
            return cand, True
        return val, False

    changed = []

    def _rewrite(args):
        args = [str(a) for a in (args or [])]
        for i, a in enumerate(args):
            if i and args[i - 1] in _SHAPE_JSON_PATH_FLAGS:
                nv, ok = _remap(a)
                if ok:
                    args[i] = nv
                    changed.append(f"{args[i-1]} → 本机 {os.path.basename(nv)}")
        return args

    cfg["args"] = _rewrite(cfg.get("args"))
    cfg["args_written"] = _rewrite(cfg.get("args_written"))
    if str(cfg.get("cwd") or ".") != ".":
        cfg["cwd"] = "."
        changed.append('cwd = "."')
    want_log = os.path.join(_PLUGIN_DIR, os.path.basename(json_file).replace(".json", ".log"))
    if str(cfg.get("log") or "") != want_log:
        cfg["log"] = want_log
        changed.append("log 改回插件根")
    if not changed:
        return changed
    try:
        bak = json_file + ".bak_before_shape_heal"
        if not os.path.exists(bak):
            shutil.copy2(json_file, bak)
        with open(json_file, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=4)
    except OSError as e:
        print(f"[BSAI-LLM-Strata] {label} 配置写盘失败（本次按内存里改好的用）: {e}")
    return changed


class _ShapeTierManager:
    """形状档公共实现：扫权重 → 生成/自愈 run config → control serve/server.py 拉起。

    子类只需声明家族常量（KEY/TITLE/FAMILY/TAG/PORT/...），生命周期与 Glimmer 一致：
    端口上已有健康服务就认账；缺配置才跑 bundle setup.py；起不来回明确原因。
    """

    _lock = threading.Lock()
    _proc = None
    _model_ids = []
    _active_build = None

    KEY = ""
    TITLE = ""
    HOST = "127.0.0.1"
    PORT = 0
    BASE_URL = ""
    FAMILY = ""
    TAG = ""
    MODEL_DIR = ""
    DEFAULT_BUILD = ""
    BUILD_FILES: dict = {}
    BUILD_EXTRA: dict = {}
    BUILD_GIB: dict = {}
    SIDECARS: dict = {}

    # ---------- discovery ----------
    @classmethod
    def _scan(cls):
        """Return (build, main_pack_path) for the .strata pack on disk."""
        if not os.path.isdir(cls.MODEL_DIR):
            return None, None
        found = {}
        try:
            names = os.listdir(cls.MODEL_DIR)
        except OSError:
            return None, None
        lower = {n.lower(): n for n in names}

        def _size(name):
            try:
                return os.path.getsize(os.path.join(cls.MODEL_DIR, lower[name.lower()]))
            except (KeyError, OSError):
                return -1

        for build, fname in cls.BUILD_FILES.items():
            if fname.lower() not in lower:
                continue
            # 多片 GGUF（Hy4 每档两片）两片齐了才算这一档完整。
            extra = cls.BUILD_EXTRA.get(build, ())
            if not all(x.lower() in lower for x in extra):
                continue
            # 体积闸门：半成品（0 字节占位 / 没下完）不给 ComfyUI 当可用档。
            want_gib = float(cls.BUILD_GIB.get(build) or 0)
            if want_gib:
                total = _size(fname) + sum(_size(x) for x in extra)
                if total < want_gib * 0.9 * (1024 ** 3):
                    continue
            found[build] = os.path.join(cls.MODEL_DIR, lower[fname.lower()])
        if not found:
            return None, None
        if cls.DEFAULT_BUILD in found:
            return cls.DEFAULT_BUILD, found[cls.DEFAULT_BUILD]
        build = sorted(found, key=lambda b: cls.BUILD_GIB.get(b, 999))[0]
        return build, found[build]

    # ---------- health ----------
    @classmethod
    def health(cls, timeout=1.5):
        url = f"http://{cls.HOST}:{cls.PORT}/v1/models"
        try:
            _status, body = _blocking_get_json(url, timeout=timeout)
            data = json.loads(body)
            cls._model_ids = [m.get("id", "?") for m in data.get("data", [])]
            return {"ok": True, "models": cls._model_ids}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @classmethod
    def models(cls):
        h = cls.health(timeout=1.0)
        return h.get("models") or cls._model_ids

    @classmethod
    def base_url(cls):
        return cls.BASE_URL

    # ---------- config generation ----------
    @classmethod
    def _ensure_config(cls, install, control, build):
        json_file = os.path.join(install, f"strata-{cls.TAG}{build.lower()}.json")
        if os.path.isfile(json_file):
            _heal_shape_json_cfg(json_file, cls.MODEL_DIR, cls.TITLE)
            return json_file
        setup_py = os.path.join(control, "setup.py")
        if not os.path.isfile(setup_py):
            setup_py = os.path.join(install, "setup.py")
        if not os.path.isfile(setup_py):
            raise FileNotFoundError(f"setup.py not found for {cls.TITLE}: {setup_py}")
        venv_py = StrataManager.ensure_strata_venv() or sys.executable
        log_path = os.path.join(_PLUGIN_DIR, f"{cls.KEY}-setup.log")
        root = os.path.dirname(setup_py)
        bootstrap = (
            "import sys,runpy; "
            f"sys.path.insert(0, r'{root}'); "
            f"sys.argv=[r'{setup_py}']+sys.argv[1:]; "
            f"runpy.run_path(r'{setup_py}', run_name='__main__')"
        )
        cmd = [
            venv_py, "-c", bootstrap, setup_py,
            "--family", cls.FAMILY, "--model", build,
            "--gguf-dir", cls.MODEL_DIR, "--models-dir", folder_paths.models_dir,
            "--port", str(cls.PORT), "--no-browser", "--no-start", "--yes",
        ]
        env = os.environ.copy()
        env["STRATA_INSTALL_DIR"] = install
        env["STRATA_CONTROL_INSTALL"] = "1"
        env.setdefault("STRATA_COMPONENTS_DIR", os.path.join(_PLUGIN_DIR, "engines"))
        with open(log_path, "a", encoding="utf-8", errors="replace") as lf:
            lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} {cls.KEY} setup build={build} ---\n")
            try:
                p = subprocess.Popen(cmd, cwd=install, env=env,
                                     stdout=lf, stderr=subprocess.STDOUT)
                p.wait(timeout=300)
                rc = p.returncode
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"setup.py 超时 (300s), 日志: {log_path}")
        if rc != 0:
            raise RuntimeError(f"setup.py failed rc={rc}, see {log_path}")
        if not os.path.isfile(json_file):
            raise FileNotFoundError(f"setup.py finished but no config: {json_file}")
        return json_file

    # ---------- ensure running ----------
    @classmethod
    def ensure_running(cls, wait_timeout=1800.0, poll_interval=3.0):
        target, _pack = cls._scan()
        _h = cls.health(timeout=1.0)
        if (_h.get("ok") and _h.get("models")
                and not (cls._proc is not None and cls._proc.poll() is None
                         and cls._active_build not in (None, target))):
            return True, f"already_running ({cls._active_build or target or '?'})"

        if not target:
            need = ([cls.BUILD_FILES[cls.DEFAULT_BUILD]]
                    + list(cls.BUILD_EXTRA.get(cls.DEFAULT_BUILD, ()))
                    + list(cls.SIDECARS.values()))
            return False, (f"No {cls.TITLE} main pack found under {cls.MODEL_DIR}/. "
                           f"Expected: {', '.join(need)}")

        with cls._lock:
            _h2 = cls.health(timeout=1.0)
            if (cls._proc is not None and cls._proc.poll() is None
                    and cls._active_build == target and _h2.get("ok") and _h2.get("models")):
                return True, f"already_running ({target})"

            install = StrataManager.find_install() or _local_strata_dir()
            control = _glimmer_control_dir()
            if not control:
                return False, "No Strata Control bundle with serve/server.py found."
            if not install:
                install = control

            try:
                json_file = cls._ensure_config(install, control, target)
                healed = _heal_shape_json_cfg(json_file, cls.MODEL_DIR, cls.TITLE)
                if healed:
                    print(f"[BSAI-LLM-Strata] {cls.TITLE} 配置已按本机自愈:")
                    for line in healed:
                        print(f"[BSAI-LLM-Strata]   · {line}")
            except Exception as e:
                return False, f"{cls.TITLE} config generation failed: {type(e).__name__}: {e}"

            if cls._proc is not None and cls._proc.poll() is None and cls._active_build != target:
                print(f"[BSAI-LLM-Strata] {cls.TITLE} 切换模型: {cls._active_build} -> {target}")
                cls._stop()
                time.sleep(2)

            server_py = os.path.join(control, "serve", "server.py")
            if not os.path.isfile(server_py):
                return False, f"serve/server.py missing in control: {control}"
            venv_py = StrataManager.ensure_strata_venv() or sys.executable
            env = os.environ.copy()
            env.setdefault("STRATA_COMPONENTS_DIR", os.path.join(_PLUGIN_DIR, "engines"))
            creationflags = subprocess.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0
            try:
                cls._proc = subprocess.Popen(
                    [venv_py, server_py, "--engine", "strata", "--config", json_file,
                     "--port", str(cls.PORT)],
                    cwd=install, env=env, creationflags=creationflags, close_fds=True,
                )
            except Exception as e:
                return False, f"failed to start {cls.TITLE}: {type(e).__name__}: {e}"

            deadline = time.time() + wait_timeout
            while time.time() < deadline:
                time.sleep(poll_interval)
                h = cls.health(timeout=2.0)
                if h.get("ok") and h.get("models"):
                    cls._active_build = target
                    print(f"[BSAI-LLM-Strata] {cls.TITLE} 引擎就绪 @{cls.PORT}: {h.get('models')}")
                    return True, f"started_and_ready @{cls.PORT}"
                if cls._proc.poll() is not None:
                    return False, (f"The {cls.TITLE} service process exited. "
                                   f"See {cls.KEY}-setup.log / strata-{cls.TAG}*.log.")
            return False, f"timed out waiting for {cls.TITLE} to start ({wait_timeout:.0f}s)."

    # ---------- process control ----------
    @classmethod
    def _stop(cls, timeout=15.0):
        proc = cls._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout)
                except Exception:
                    pass
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=10)
                except Exception:
                    pass
        cls._proc = None
        cls._model_ids = []

    @classmethod
    def stop(cls):
        cls._stop()
        return {"ok": True}


class Hy4Manager(_ShapeTierManager):
    """腾讯 Hy4.1-Flash 220B-A12B（strata-hy4 @127.0.0.1:8090）."""
    _proc = None
    KEY = "hy4"
    TITLE = "Tencent Hy4.1-Flash"
    HOST = HY4_HOST
    PORT = HY4_PORT
    BASE_URL = HY4_BASE_URL
    FAMILY = HY4_FAMILY
    TAG = HY4_TAG
    MODEL_DIR = HY4_MODEL_DIR
    DEFAULT_BUILD = HY4_DEFAULT_BUILD
    BUILD_FILES = HY4_BUILD_FILES
    BUILD_EXTRA = HY4_BUILD_EXTRA
    BUILD_GIB = HY4_BUILD_GIB
    SIDECARS = HY4_SIDECARS


class NemoChonkManager(_ShapeTierManager):
    """Mistral 5 Nano NemoChonk-Nano-95B-A7B（strata-nemochonk @127.0.0.1:8091）."""
    _proc = None
    KEY = "nemochonk"
    TITLE = "Mistral 5 Nano NemoChonk 95B-A7B"
    HOST = NEMOCHONK_HOST
    PORT = NEMOCHONK_PORT
    BASE_URL = NEMOCHONK_BASE_URL
    FAMILY = NEMOCHONK_FAMILY
    TAG = NEMOCHONK_TAG
    MODEL_DIR = NEMOCHONK_MODEL_DIR
    DEFAULT_BUILD = NEMOCHONK_DEFAULT_BUILD
    BUILD_FILES = NEMOCHONK_BUILD_FILES
    BUILD_GIB = NEMOCHONK_BUILD_GIB
    SIDECARS = NEMOCHONK_SIDECARS


# ---------------------------------------------------------------------------
# ComfyUI nodes
# ---------------------------------------------------------------------------
class BSAI_LLM_Call:
    """One-shot chat completion via local Strata or NInfer."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "engine": (["BSAI Strata (Qwen3.8-Flash-Next @8080)",
                            "BSAI Nemotron (llama.cpp @8085)",
                            "BSAI NInfer (local captioning @8081)"],
                           {"default": "BSAI Strata (Qwen3.8-Flash-Next @8080)",
                            "tooltip": "Engine: Strata (125B MoE, GGUF) / Nemotron (llama.cpp, 74B-A9B) / NInfer (.ninfer vision model)"}),
                "prompt": ("STRING", {"multiline": True, "dynamicPrompts": False,
                                      "tooltip": "User prompt"}),
                "system": ("STRING", {"multiline": True, "default": "You are a helpful assistant.",
                                     "tooltip": "System prompt"}),
                "quant": (list(QUANT_OPTIONS.keys()), {"default": DEFAULT_QUANT_LABEL,
                           "tooltip": "Strata engine only: which quant to auto-start (if not running)"}),
                "max_tokens": ("INT", {"default": 1024, "min": 64, "max": 32768, "step": 64}),
                "temperature": ("FLOAT", {"default": 0.7, "min": 0.0, "max": 2.0, "step": 0.05}),
            },
            "optional": {
                "model": ("STRING", {"default": "",
                                    "tooltip": "Optional model name override (default: server-reported id)"}),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)
    FUNCTION = "execute"
    CATEGORY = "BSAI/LLM"
    DESCRIPTION = "Call local Qwen3.8-Flash-Next via Strata, or local NInfer (OpenAI-compatible)"

    def execute(self, engine, prompt, system, quant, max_tokens, temperature, model=""):
        msgs = [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ]
        if str(engine).startswith("BSAI Strata"):
            tag = "Strata"
        elif str(engine).startswith("BSAI Nemotron"):
            tag = "Nemotron"
        else:
            tag = "NInfer"
        try:
            if tag == "Strata":
                ok, msg = StrataManager.ensure_running(quant_label=quant)
                if not ok:
                    return (f"[BSAI-LLM-Strata] Strata failed to start: {msg}",)
                mid = model or DEFAULT_STRATA_MODEL
                r = StrataManager.chat(msgs, model=mid, max_tokens=max_tokens,
                                       temperature=temperature)
            elif tag == "Nemotron":
                ok, msg = NemotronManager.ensure_running()
                if not ok:
                    return (f"[BSAI-LLM-Strata] Nemotron failed to start: {msg}",)
                r = NemotronManager.chat(msgs, model=model or None, max_tokens=max_tokens,
                                         temperature=temperature)
            else:
                ok, msg = NInferManager.ensure_running()
                if not ok:
                    return (f"[BSAI-LLM-Strata] NInfer failed to start: {msg}",)
                r = NInferManager.chat(msgs, model=model or None, max_tokens=max_tokens,
                                       temperature=temperature)
            text = r["choices"][0]["message"]["content"]
        except Exception as e:
            text = f"[BSAI-LLM-Strata {tag} ERROR] {type(e).__name__}: {e}\n" \
                   f"Is the engine running? Strata: /bsai/strata/health, Nemotron: /bsai/nemotron/health, NInfer: /bsai/ninfer/health."
        return (text,)


class BSAI_LLM_VisionDescribe:
    """Image -> text description. Sends base64 data URL to Strata mmproj or NInfer vision."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "engine": (["BSAI Strata (Qwen3.8-Flash-Next @8080)",
                            "BSAI Nemotron (llama.cpp @8085)",
                            "BSAI NInfer (local captioning @8081)"],
                           {"default": "BSAI Strata (Qwen3.8-Flash-Next @8080)",
                            "tooltip": "Engine: Strata (mmproj) / Nemotron (llama.cpp --mmproj) / NInfer (--vision)"}),
                "image": ("IMAGE",),
                "prompt": ("STRING", {"multiline": True, "default": "Describe this image in detail.",
                                     "tooltip": "Question/description prompt"}),
                "max_tokens": ("INT", {"default": 512, "min": 64, "max": 8192, "step": 64}),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("description",)
    FUNCTION = "execute"
    CATEGORY = "BSAI/LLM"
    DESCRIPTION = "Vision: ask Qwen3.8-Flash-Next / NInfer about an input image"

    def execute(self, engine, image, prompt, max_tokens):
        import base64
        import io
        import numpy as np
        from PIL import Image as PILImage

        # ComfyUI IMAGE is [B,H,W,C] float0..1; take frame 0
        arr = (np.clip(image[0].cpu().numpy(), 0.0, 1.0) * 255).astype(np.uint8)
        pil = PILImage.fromarray(arr)
        buf = io.BytesIO()
        pil.save(buf, format="JPEG", quality=85)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        data_url = f"data:image/jpeg;base64,{b64}"

        msgs = [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }]
        if str(engine).startswith("BSAI Strata"):
            tag = "Strata"
        elif str(engine).startswith("BSAI Nemotron"):
            tag = "Nemotron"
        else:
            tag = "NInfer"
        try:
            if tag == "Strata":
                StrataManager.ensure_running()
                r = StrataManager.chat(msgs, max_tokens=max_tokens, temperature=0.2)
            elif tag == "Nemotron":
                NemotronManager.ensure_running()
                r = NemotronManager.chat(msgs, max_tokens=max_tokens, temperature=0.2)
            else:
                NInferManager.ensure_running()
                r = NInferManager.chat(msgs, max_tokens=max_tokens, temperature=0.2)
            text = r["choices"][0]["message"]["content"]
        except Exception as e:
            text = f"[BSAI-LLM-Strata {tag} Vision ERROR] {type(e).__name__}: {e}"
        return (text,)


class BSAI_LLM_PromptEnhance:
    """Wrap a rough prompt into a richer cinematic prompt via local Strata or NInfer."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "engine": (["BSAI Strata (Qwen3.8-Flash-Next @8080)",
                            "BSAI Nemotron (llama.cpp @8085)",
                            "BSAI NInfer (local captioning @8081)"],
                           {"default": "BSAI Strata (Qwen3.8-Flash-Next @8080)",
                            "tooltip": "Engine: Strata / Nemotron / NInfer"}),
                "raw_prompt": ("STRING", {"multiline": True, "dynamicPrompts": False}),
                "style": (["cinematic", "anime", "photoreal", "advertisement", "documentary"],),
                "language": (["zh", "en", "zh+en"],),
                "max_tokens": ("INT", {"default": 320, "min": 64, "max": 2048, "step": 32}),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("enhanced",)
    FUNCTION = "execute"
    CATEGORY = "BSAI/LLM"

    def execute(self, engine, raw_prompt, style, language, max_tokens):
        sys = (
            "You are a master visual prompt engineer for video generation. "
            "Rewrite the user's rough idea into a dense, concrete, cinematic prompt. "
            "Add camera, lighting, subject detail, mood, and negative aspects. "
            "Do not explain, output only the rewritten prompt."
        )
        user = f"Style: {style}. Language: {language}.\nRough idea: {raw_prompt}"
        if str(engine).startswith("BSAI Strata"):
            tag = "Strata"
        elif str(engine).startswith("BSAI Nemotron"):
            tag = "Nemotron"
        else:
            tag = "NInfer"
        try:
            if tag == "Strata":
                StrataManager.ensure_running()
                r = StrataManager.chat(
                    [{"role": "system", "content": sys},
                     {"role": "user", "content": user}],
                    max_tokens=max_tokens, temperature=0.8,
                )
            elif tag == "Nemotron":
                NemotronManager.ensure_running()
                r = NemotronManager.chat(
                    [{"role": "system", "content": sys},
                     {"role": "user", "content": user}],
                    max_tokens=max_tokens, temperature=0.8,
                )
            else:
                NInferManager.ensure_running()
                r = NInferManager.chat(
                    [{"role": "system", "content": sys},
                     {"role": "user", "content": user}],
                    max_tokens=max_tokens, temperature=0.8,
                )
            text = r["choices"][0]["message"]["content"].strip()
        except Exception as e:
            text = f"[BSAI-LLM-Strata {tag} Enhance ERROR] {type(e).__name__}: {e}"
        return (text,)


# ---------------------------------------------------------------------------
# Web routes
# ---------------------------------------------------------------------------
async def _web_health(request):
    from aiohttp import web
    h = StrataManager.health()
    install = StrataManager.find_install()
    return web.json_response({
        "ok": h.get("ok"),
        "detail": h,
        "install_dir": install,
        "run_scripts": StrataManager.list_run_scripts(),
        "model_dir": STRATA_MODEL_DIR,
        "model_dir_exists": os.path.isdir(STRATA_MODEL_DIR),
        "endpoint": DEFAULT_STRATA_BASE_URL,
        "preferred_quant": StrataManager.get_preferred_quant(),
        "auto_detected_quant": StrataManager.detect_best_quant(),
        "quant_options": list(QUANT_OPTIONS.keys()),
    })


async def _web_start(request):
    from aiohttp import web
    # The quant label only selects one of the install's own run-*.bat files; a path
    # supplied by the caller is never accepted.
    quant = request.query.get("quant")
    script = StrataManager._bat_for_quant(quant) if quant else None
    r = StrataManager.start(run_script=script)
    return web.json_response(r)


async def _web_set_quant(request):
    from aiohttp import web
    label = request.query.get("quant", "")
    ok = StrataManager.set_preferred_quant(label)
    return web.json_response({"ok": ok, "preferred": StrataManager.get_preferred_quant()})


async def _web_ninfer_health(request):
    from aiohttp import web
    h = NInferManager.health()
    return web.json_response({
        "ok": h.get("ok"),
        "detail": h,
        "endpoint": NInferManager.base_url(),
        "engine": NInferManager.find_engine(),
        "model": NInferManager.find_model(),
    })


async def _web_ninfer_start(request):
    from aiohttp import web
    ok, msg = NInferManager.ensure_running()
    return web.json_response({"ok": ok, "message": msg, "endpoint": NINFER_BASE_URL})


async def _web_ninfer_models(request):
    from aiohttp import web
    return web.json_response({"models": NInferManager.models()})


async def _web_nemotron_health(request):
    from aiohttp import web
    h = NemotronManager.health()
    return web.json_response({
        "ok": h.get("ok"),
        "detail": h,
        "endpoint": NemotronManager.base_url(),
        "engine": NemotronManager.find_engine(),
        "model": NemotronManager.find_model(),
        "mmproj": NemotronManager.find_mmproj(),
    })


async def _web_nemotron_start(request):
    from aiohttp import web
    ok, msg = NemotronManager.ensure_running()
    return web.json_response({"ok": ok, "message": msg, "endpoint": NEMOTRON_BASE_URL})


async def _web_nemotron_models(request):
    from aiohttp import web
    return web.json_response({"models": NemotronManager.models()})


async def _web_nemotron_stop(request):
    from aiohttp import web
    return web.json_response(NemotronManager.stop())


def setup_web_routes(app):
    app.router.add_get("/bsai/strata/health", _web_health)
    app.router.add_get("/bsai/strata/start", _web_start)
    app.router.add_get("/bsai/strata/set_quant", _web_set_quant)
    app.router.add_get("/bsai/ninfer/health", _web_ninfer_health)
    app.router.add_get("/bsai/ninfer/start", _web_ninfer_start)
    app.router.add_get("/bsai/ninfer/models", _web_ninfer_models)
    app.router.add_get("/bsai/nemotron/health", _web_nemotron_health)
    app.router.add_get("/bsai/nemotron/start", _web_nemotron_start)
    app.router.add_get("/bsai/nemotron/models", _web_nemotron_models)
    app.router.add_get("/bsai/nemotron/stop", _web_nemotron_stop)


# ---------------------------------------------------------------------------
# ComfyUI registration
# ---------------------------------------------------------------------------
NODE_CLASS_MAPPINGS = {
    "BSAI_LLM_Call": BSAI_LLM_Call,
    "BSAI_LLM_VisionDescribe": BSAI_LLM_VisionDescribe,
    "BSAI_LLM_PromptEnhance": BSAI_LLM_PromptEnhance,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BSAI_LLM_Call": "BSAI LLM Call (Strata / Qwen3.8-Flash-Next)",
    "BSAI_LLM_VisionDescribe": "BSAI LLM Vision Describe (Strata mmproj)",
    "BSAI_LLM_PromptEnhance": "BSAI LLM Prompt Enhance (Strata)",
}

# ---------------------------------------------------------------------------
# Basalt 0.7.x — Blackwell-only (sm_120) 引擎，Strata 的 fork
#
#   - 只认 .basalt 打包（HF 上的 jesdga/*-Basalt 仓库），不读 .gguf / .strata；
#   - 自己一套二进制：engines/basalt-0.7.1/bin/basalt.exe + serve/server.py，
#     启动 `basalt.exe serve --config x.json --python <venv python>`；
#   - 端口 8087（避开 8080 Strata / 8081 管理器 / 8082 Flint / 8083 DeepSeek /
#     8084 Qwen4 GGUF / 8085 Nemotron / 8086 Qwen4 .strata）；
#   - 配置是 version 2 结构：models[{model,alias,kv,gpu}] + engine{} + server{}。
#
# 与 Strata 的关系：同一个作者谱系（Basalt fork 自 Strata），但模型包、引擎、
# 配置格式都不通用，所以这里单独一个 manager，和 StrataQ4Manager 并列。
# ---------------------------------------------------------------------------
BASALT_HOST = "127.0.0.1"
BASALT_PORT = int(os.environ.get("BSAI_BASALT_PORT", "8087"))
# 引擎自己跑在 8088，8087 留给 BSAI 工作台代理（basalt_ui_proxy.py）：
# 浏览器要看到的是 BSAI 那套皮肤，不是 basalt 自带的监控面板。
BASALT_ENGINE_PORT = int(os.environ.get("BSAI_BASALT_ENGINE_PORT", str(BASALT_PORT + 1)))
BASALT_BASE_URL = f"http://{BASALT_HOST}:{BASALT_PORT}/v1"
BASALT_ENGINE_URL = f"http://{BASALT_HOST}:{BASALT_ENGINE_PORT}/v1"
BASALT_LLM_DIR = os.path.join(folder_paths.models_dir, "LLM")
BASALT_ENGINE_ENV = "BSAI_BASALT_ENGINE"
# 8192 装不下一段视频反推：引擎的默认视频预算就是 8192 image tokens，
# 光帧就吃满整个上下文，服务端会直接回 "prompt (9767 tokens) leaves no room to answer"。
# 默认抬到 16384（KV 池不够会自动减半重试，见 ensure_running 的 _kv_ceiling 逻辑），
# 并用 BSAI_BASALT_CTX 覆盖。
BASALT_DEFAULT_CTX = int(os.environ.get("BSAI_BASALT_CTX", "16384") or 16384)
BASALT_MAX_CTX = 262144
BASALT_DEFAULT_ALIAS = "basalt-local"

# 文件名关键字 → (家族 id, 默认别名, 建议 KV 类型)
# 27B 这个包 19.7 GB：int8 KV 下 16K 要 938 MiB，权重装完池子只剩 200~530 MiB，
# 直接拒载（实测反复复现）。nvfp4 是 int8 的一半（约 470 MiB），24 GB 卡才装得下。
_BASALT_FAMILIES = (
    ("qwen4", "qwen4-35b-a3b", "int8"),
    ("qwen3.8-fn", "qwen3.8-flash-next", "int8"),
    ("qwen3.8-flash-next", "qwen3.8-flash-next", "int8"),
    ("qwen3.6", "qwen3.6-35b-a3b", "int8"),
    ("qwen3.8-27b", "qwen3.8-27b", "nvfp4"),
    ("gemma", "gemma-4", "fp16"),
    ("deepseek", "deepseek-v4.1-flash", "fp8"),
    ("inkling", "inkling-2-mini", "int8"),
    ("hy4", "hy4-flash", "fp16"),
    ("ernie", "ernie-5.5-flash", "fp8"),
    ("glm", "glm-5.3-flash", "fp16"),
)


# ---------------------------------------------------------------------------
# Basalt 引擎家族：同一份 .basalt 包，按 N 卡算力换引擎二进制
#
#   50 系 Blackwell sm_120/121（含 B200 sm_100）-> engines/basalt-<ver>         jesdga95/basalt
#   40 系 Ada       sm_89                      -> engines/basalt-ada-<ver>     KurrynDev13/Basalt-Ada
#   30 系 Ampere    sm_80/86/87                -> engines/basalt-ampere-<ver>  dunkman/Basalt-Ampere
#
# 三者的 .basalt 包格式、serve 参数、config v2 完全一致，差别只在编译进去的 CUDA
# 架构：装错家族时引擎照样能启动，但一 alloc 就报 no kernel image / invalid device
# function，用户只会看到“点了没反应”。所以家族必须按本机算力挑，不能按版本号挑。
# BASALT_FAMILY_ENV 可以强制指定（auto 是默认），排查时用得上。
# ---------------------------------------------------------------------------
BASALT_FAMILY_ENV = "BSAI_BASALT_FAMILY"
BASALT_FAMILIES = (
    {"id": "blackwell", "prefix": "basalt-", "caps": (10.0, 12.0, 12.1),
     "label": "Basalt 上游（Blackwell sm_120）", "repo": "jesdga95/basalt",
     "cards": "RTX 50 系 / B200"},
    {"id": "ada", "prefix": "basalt-ada-", "caps": (8.9,),
     "label": "Basalt-Ada（Ada sm_89）", "repo": "KurrynDev13/Basalt-Ada",
     "cards": "RTX 40 系"},
    {"id": "ampere", "prefix": "basalt-ampere-", "caps": (8.0, 8.6, 8.7),
     "label": "Basalt-Ampere（Ampere sm_86）", "repo": "dunkman/Basalt-Ampere",
     "cards": "RTX 30 系 / A100"},
)
# nvidia-smi 太老、查不到 compute_cap 时按卡名兜底（只用于家族判定）
_BASALT_NAME_CAPS = (
    (("rtx 50", "5090", "5080", "5070", "5060", "5050"), 12.0),
    (("b200", "b100", "gb200"), 10.0),
    (("rtx 40", "rtx 40", "4090", "4080", "4070", "4060", "l40", "rtx ada"), 8.9),
    (("rtx 30", "3090", "3080", "3070", "3060", "a100", "a40", "a10", "a6000"), 8.6),
)

# 本整合包自带/托管的本地 LLM 引擎二进制（小写）。兜底清理只在这些镜像名上做，
# 绝不误杀用户自己起的服务。
BSAI_ENGINE_EXES = (
    "strata.exe", "strata-vision.exe", "strata-q4-lite.exe", "strata-dsv41.exe",
    "llama-server.exe", "ninfer-serve.exe", "basalt.exe", "basalt-vision.exe",
    "strata-glimmer.exe", "strata-hy4.exe", "strata-nemochonk.exe", "seppia.exe",
)
# BSAI 本地 LLM 占用端口：8080 Strata GGUF / 8082 Flint / 8083 DeepSeek /
# 8084 Qwen4 GGUF / 8085 Nemotron / 8086 Qwen4 .strata / 8087 Basalt 代理 / 8088 Basalt 引擎 /
# 8089 Muse-Glimmer / 8090 Hy4.1-Flash / 8091 NemoChonk /
# 8093 Seppia 工作台代理 / 8094 Seppia 引擎。
BSAI_LLM_PORTS = (8080, 8082, 8083, 8084, 8085, 8086, 8087, 8088, 8089, 8090, 8091,
                  8093, 8094)


def _ourside_exe(exe):
    """True 当且仅当 exe 位于本整合包的 custom_nodes / 插件目录之下。"""
    if not exe:
        return False
    low = os.path.normcase(exe.lower())
    return low.startswith(os.path.normcase(_PLUGIN_DIR.lower())) or \
        low.startswith(os.path.normcase(_CUSTOM_NODES_ROOT.lower()))


def _pids_listening_on(port):
    """监听指定 TCP 端口的 PID 集合（psutil，locale 无关；psutil 缺失返回空集）。"""
    try:
        import psutil  # type: ignore
    except ImportError:
        return set()
    pids = set()
    try:
        for conn in psutil.net_connections(kind="tcp"):
            if conn.status == psutil.CONN_LISTEN and conn.laddr \
                    and int(conn.laddr.port) == int(port):
                pids.add(conn.pid)
    except Exception:
        return set()
    return pids


def _pid_is_bsai_engine(pid):
    """按 PID 反查镜像名/命令行，确认属于 BSAI 引擎清单（防误杀端口上的其它程序）。

    basalt 的 8088 是被 `python -m serve.server --engine-bin ...basalt.exe` 的
    serve 包装进程占着的，真引擎 basalt.exe 是它的子进程：只认镜像名会把包装进程
    漏掉，结果 stop 之后端口还在、16 GB 显存也不放。
    """
    try:
        import psutil  # type: ignore
        p = psutil.Process(pid)
        name = (p.name() or "").lower()
        if name in BSAI_ENGINE_EXES:
            return True
        try:
            cmd = " ".join(p.cmdline() or []).lower()
        except Exception:
            return False
        return (("serve.server" in cmd or "basalt serve" in cmd or "basalt_ui_proxy" in cmd)
                and "basalt" in cmd)
    except Exception:
        return False


def _free_comfyui_vram(port=8181, timeout=6.0):
    """让同机 ComfyUI 把缓存的模型吐出来（只在它完全空闲时才动手）。

    Basalt 的 27B 包本身要吃 ~19 GB 显存；ComfyUI 只要还留着上一轮的视频/图像
    模型缓存，KV 池就只剩两三百 MiB，引擎必然拒载。队列里有任务时绝不清，
    否则会把用户正在跑的画/视频打断。
    关掉这个行为：设环境变量 BSAI_BASALT_AUTO_FREE=0。
    """
    if os.environ.get("BSAI_BASALT_AUTO_FREE", "1") == "0":
        return False
    base = f"http://127.0.0.1:{int(port)}"
    try:
        _status, q_body = _blocking_get_json(f"{base}/queue", timeout=timeout)
        q = json.loads(q_body)
        if (q.get("queue_running") or q.get("queue_pending")):
            print(f"[BSAI-LLM-Strata] ComfyUI @{port} 队列还在跑，跳过显存清理")
            return False
    except Exception:
        return False
    try:
        req = urllib.request.Request(f"{base}/free",
                                     data=json.dumps({"unload_models": True,
                                                      "free_memory": True}).encode(),
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=timeout).read()
        print(f"[BSAI-LLM-Strata] 已请 ComfyUI @{port} 释放模型缓存（队列空闲）")
        time.sleep(3)
        return True
    except Exception as e:
        print(f"[BSAI-LLM-Strata] 清理 ComfyUI 显存失败（忽略）: {type(e).__name__}")
        return False


def clear_orphan_engines(wait=True, need_free_mib=12000, timeout=90, exclude_names=()):
    """清掉没人管的本地 LLM 引擎残骸，并等显存真正回收。

    切模型/重启后管理器会丢失引擎进程句柄，strata.exe / strata-vision.exe /
    strata-q4-lite.exe / llama-server.exe / basalt.exe 等有时会变成孤儿：
    端口已经没了，但显存还被它们攥着（实测能占 19 GB）。下一个引擎再要 16 GB
    时就会 alloc 失败 —— 表现为「点了模型没反应」或
    「the KV pool's 0 MiB do not hold one conversation」。

    兜底双门：镜像名 ∈ BSAI_ENGINE_EXES，且 exe 在自家目录之下 **或** 监听
    BSAI LLM 端口之一；psutil 不可用时回退 tasklist 按镜像名匹配。
    `exclude_names` 是当前启动档自家引擎镜像名（小写），避免把待复用/待启动的
    本档引擎一起清掉。
    """
    import subprocess as _sp
    killed = 0
    our_exes = set(BSAI_ENGINE_EXES) - {n.lower() for n in exclude_names}

    try:
        import psutil  # type: ignore
        have_psutil = True
    except ImportError:
        have_psutil = False

    if have_psutil:
        for proc in psutil.process_iter(["name", "exe"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if name not in our_exes:
                    continue
                exe = proc.info.get("exe") or ""
                ports = set()
                try:
                    for conn in proc.net_connections(kind="tcp"):
                        if conn.status == psutil.CONN_LISTEN and conn.laddr:
                            ports.add(int(conn.laddr.port))
                except Exception:
                    ports = set()
                if not (_ourside_exe(exe) or bool(ports & set(BSAI_LLM_PORTS))):
                    continue
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except Exception:
                    pass
                if proc.is_running():
                    proc.kill()
                    proc.wait(timeout=10)
                killed += 1
            except Exception:
                continue
    else:
        try:
            out = _sp.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                          text=True, timeout=20).stdout
        except Exception:
            out = ""
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) < 2 or parts[0].lower() not in our_exes:
                continue
            try:
                _sp.run(["taskkill", "/F", "/T", "/PID", parts[1]], capture_output=True, timeout=15)
                killed += 1
            except Exception:
                pass

    if killed:
        print(f"[strata] cleared {killed} orphan engine process(es) holding VRAM")
    if not wait:
        return killed
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            q = _sp.run(["nvidia-smi", "--query-gpu=memory.used,memory.total",
                         "--format=csv,noheader,nounits"],
                        capture_output=True, text=True, timeout=10).stdout.strip()
            used, total = [int(x) for x in q.splitlines()[0].split(",")]
        except Exception:
            return killed
        if total - used >= need_free_mib:
            return killed
        time.sleep(4)
    print("[strata] VRAM still tight after waiting, starting anyway")
    return killed


def _basalt_gpus():
    """可见 N 卡的 [{index, name, cc}]。nvidia-smi 优先，torch 兜底，都没有返回 []。

    cc 拿不到（老驱动 nvidia-smi 没有 compute_cap 列、或者机器只有 torch）时按卡名兜底，
    仍然拿不到就留 None，交给上层按“未知 → 上游 Blackwell”处理。
    """
    out = []
    try:
        run = subprocess.run(["nvidia-smi", "--query-gpu=index,name,compute_cap",
                              "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=20)
        for line in (run.stdout or "").splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 3:
                continue
            try:
                cc = float(parts[2])
            except (TypeError, ValueError):
                cc = None
            out.append({"index": int(parts[0]) if parts[0].isdigit() else len(out),
                        "name": parts[1], "cc": cc})
    except Exception:
        out = []
    if not out:
        try:
            import torch as _torch
            if _torch.cuda.is_available():
                for i in range(_torch.cuda.device_count()):
                    major, minor = _torch.cuda.get_device_capability(i)
                    out.append({"index": i, "name": _torch.cuda.get_device_name(i),
                                "cc": float(f"{major}.{minor}")})
        except Exception:
            out = []
    for g in out:
        if g.get("cc") is None:
            g["cc"] = _basalt_cc_from_name(g.get("name") or "")
    return out


def _basalt_cc_from_name(name):
    low = str(name or "").lower()
    for keys, cc in _BASALT_NAME_CAPS:
        if any(k in low for k in keys):
            return cc
    return None


def _fmt_cc(cc):
    try:
        return f"sm_{int(round(float(cc) * 10))}"
    except (TypeError, ValueError):
        return "sm_?"


def _basalt_version_key(dirname, prefix):
    """basalt-0.11.0 / basalt-ada-0.11.0 → (0, 11, 0)，用于“同家族里取最新”。"""
    tail = str(dirname)[len(prefix):] if str(dirname).lower().startswith(prefix.lower()) else str(dirname)
    nums = [int(n) for n in re.findall(r"\d+", tail)]
    return tuple(nums)


class BasaltManager:
    """Basalt 引擎（50/40/30 系自适应）：找引擎 / 找 .basalt 包 / 写 config / 起服务。"""

    _lock = threading.Lock()
    _proc = None
    _proxy_proc = None
    _active_key = None
    _model_ids = []
    # pack -> 实测能装下的最大上下文：KV 池被权重挤小后（ComfyUI 还占着显存），
    # 16384 会直接拒载；把降级结果记住，后续直接按这个值启动，不再白等一次失败。
    _kv_ceiling = {}
    # 探测缓存：本机显卡、解析出来的家族、每个 exe 自己列的 --flag
    _gpu_cache = None
    _family_cache = None
    _flags_cache = {}

    # ---------- GPU / engine family ----------
    @classmethod
    def gpu(cls):
        """本机拿来跑 Basalt 的那块卡：{"index", "name", "cc", "sm"}。

        多卡时取算力最高的那块：引擎默认 --gpu 0，但家族必须按“能跑这张”的算力选，
        否则双卡机器（5090 + 3060）会按 0 号卡编好的家族去跑，另一张卡直接报
        no kernel image。
        """
        if cls._gpu_cache is None:
            gpus = _basalt_gpus()
            if gpus:
                best = max(gpus, key=lambda g: (g.get("cc") or 0))
                cls._gpu_cache = {"index": best.get("index", 0), "name": best.get("name") or "",
                                  "cc": best.get("cc"), "sm": _fmt_cc(best.get("cc")),
                                  "count": len(gpus)}
            else:
                cls._gpu_cache = {"index": 0, "name": "", "cc": None, "sm": "sm_?", "count": 0}
        return dict(cls._gpu_cache)

    @classmethod
    def family(cls):
        """本机该用哪个家族：环境变量 BSAI_BASALT_FAMILY 优先，否则按算力推。"""
        if cls._family_cache is not None:
            return cls._family_cache
        want = (os.environ.get(BASALT_FAMILY_ENV, "auto") or "auto").strip().lower()
        fam = None
        if want and want != "auto":
            for f in BASALT_FAMILIES:
                if want in (f["id"], f["prefix"].strip("-"), f["label"].lower()):
                    fam = f
                    break
            if fam is None:
                print(f"[BSAI-LLM-Strata] {BASALT_FAMILY_ENV}={want} 不认识，"
                      f"可选 {[f['id'] for f in BASALT_FAMILIES]}；改回自动选择")
        if fam is None:
            cc = cls.gpu().get("cc")
            if cc is None:
                # 探测不到算力：按上游跑，至少不会静默换到别的家族
                fam = BASALT_FAMILIES[0]
            else:
                for f in BASALT_FAMILIES:
                    if any(abs(float(cc) - c) < 0.05 for c in f["caps"]):
                        fam = f
                        break
        cls._family_cache = fam
        return fam

    @classmethod
    def engine_families_installed(cls):
        """engines/ 里已装的家族 id（排掉 .updates / shapes / engine 这些非引擎目录）。"""
        base = cls.engines_dir()
        found = []
        if not os.path.isdir(base):
            return found
        for f in BASALT_FAMILIES:
            if cls.family_dirs(f):
                found.append(f["id"])
        return found

    @classmethod
    def family_dirs(cls, family):
        """某家族已装的引擎目录名，按版本从新到旧。

        blackwell 的前缀是 basalt-，必须先排掉 basalt-ada- / basalt-ampere-，
        否则 40/30 系的包会被当成上游版本号更大的那一份。
        """
        base = cls.engines_dir()
        if not os.path.isdir(base) or not family:
            return []
        pref = family["prefix"].lower()
        out = []
        for name in os.listdir(base):
            low = name.lower()
            if not low.startswith(pref) or not os.path.isdir(os.path.join(base, name)):
                continue
            if family["id"] == "blackwell" and (
                    low.startswith("basalt-ada-") or low.startswith("basalt-ampere-")):
                continue
            out.append(name)
        out.sort(key=lambda n: _basalt_version_key(n, family["prefix"]), reverse=True)
        return out

    @classmethod
    def family_hint(cls, family=None):
        """家族 + 本机显卡的一行说明，日志和报错都用它。"""
        fam = family or cls.family()
        g = cls.gpu()
        if fam is None:
            return (f"本机显卡 {g['name'] or '?'} 算力 {g['sm']} 不在 Basalt 支持的家族里"
                    f"（50 系 sm_120 / 40 系 sm_89 / 30 系 sm_86）")
        return (f"{fam['label']} <- {g['name'] or '未知显卡'} ({g['sm']})"
                + (f" [强制 {os.environ.get(BASALT_FAMILY_ENV)}]" if (os.environ.get(BASALT_FAMILY_ENV, "auto") or "auto").strip().lower() not in ("", "auto") else ""))

    # ---------- discovery ----------
    @classmethod
    def engines_dir(cls):
        return os.path.join(_PLUGIN_DIR, "engines")

    @classmethod
    def engine_root(cls, family=None):
        env = os.environ.get(BASALT_ENGINE_ENV, "").strip()
        if env:
            return _bsai_engine_dir(env) if os.path.isdir(env) else env
        fam = family or cls.family()
        names = cls.family_dirs(fam) if fam else []
        if not names:
            return None
        return os.path.join(cls.engines_dir(), names[0])

    @classmethod
    def engine_exe(cls):
        root = cls.engine_root()
        if not root:
            return None
        for rel in (os.path.join("bin", "basalt.exe"), os.path.join("bin", "basalt")):
            p = os.path.join(root, rel)
            if os.path.isfile(p):
                return p
        return None

    @classmethod
    def find_engine(cls):
        return cls.engine_exe()

    @classmethod
    def engine_flags(cls):
        """引擎自己认的 --flag 集合（`basalt.exe --list-flags`，不碰 GPU）。

        0.11 起 serve 启动时会拿这份清单校验 config 的 engine 段，写进去一个它不认的
        flag（比如 0.7 时代的 fit-max-tokens / video-max-tokens）会直接拒绝启动，
        所以 config 只按这个集合生成。查询失败返回 None（旧引擎，按老口径全写）。
        """
        exe = cls.engine_exe()
        if not exe:
            return None
        if exe in cls._flags_cache:
            return cls._flags_cache[exe]
        flags = None
        try:
            out = subprocess.run([exe, "--list-flags"], capture_output=True, text=True,
                                 timeout=30, encoding="utf-8", errors="replace")
            got = {ln.strip() for ln in (out.stdout or "").splitlines()
                   if ln.strip().startswith("--")}
            flags = got or None
        except Exception:
            flags = None
        cls._flags_cache[exe] = flags
        return flags

    @classmethod
    def server_py(cls):
        root = cls.engine_root()
        if not root:
            return None
        p = os.path.join(root, "serve", "server.py")
        return p if os.path.isfile(p) else None

    @classmethod
    def python(cls):
        """Basalt 的 HTTP 服务端是 Python 3.12+，用引擎自带的 venv。

        0.11 的发行包不再随包带 venv（只给 pyproject.toml + uv.lock），所以按
        “本家族自带 → 别的 basalt 引擎自带（0.7.3 那份 venv 依赖齐全）→ 本进程 python”
        的顺序找，换机解压后不用手工 uv sync 也能起。
        """
        root = cls.engine_root()
        cands = []
        if root:
            for rel in (os.path.join("python", "Scripts", "python.exe"),
                        os.path.join("python", "python.exe"),
                        os.path.join("python", "bin", "python"),
                        os.path.join(".venv", "Scripts", "python.exe"),
                        os.path.join(".venv", "bin", "python")):
                cands.append(os.path.join(root, rel))
        # 0.11 的 serve 会拿引擎目录里的 uv.lock 卡版本（pillow 必须是 13.0.0），
        # 随包固定一份对齐过的运行时，换机解压即用，不用手工 uv sync。
        # 该运行时是 python-build-standalone 便携解释器（不是 venv），
        # 不指向任何机器上的用户目录，整包搬盘/换机都能直接用。
        base = cls.engines_dir()
        for rel in (os.path.join("_basalt_runtime", "python", "python.exe"),
                    os.path.join("_basalt_runtime", "python", "bin", "python"),
                    os.path.join("_basalt_runtime", "python", "Scripts", "python.exe")):
            cands.append(os.path.join(base, rel))
        if os.path.isdir(base):
            for name in sorted(os.listdir(base), reverse=True):
                if not name.lower().startswith("basalt-"):
                    continue
                p = os.path.join(base, name)
                if not os.path.isdir(p):
                    continue
                for rel in (os.path.join("python", "Scripts", "python.exe"),
                            os.path.join(".venv", "Scripts", "python.exe")):
                    cands.append(os.path.join(p, rel))
        for p in cands:
            if os.path.isfile(p):
                return p
        return sys.executable

    @classmethod
    def version(cls):
        exe = cls.engine_exe()
        if not exe:
            return None
        try:
            out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20)
            txt = (out.stdout or out.stderr or "").strip().splitlines()
            return txt[-1].strip() if txt else None
        except Exception:
            return None

    @classmethod
    def list_packs(cls):
        """models/LLM 下所有 *.basalt，返回 [(相对路径用 / 分隔, 绝对路径)]。"""
        out = []
        if not os.path.isdir(BASALT_LLM_DIR):
            return out
        for root, _dirs, files in os.walk(BASALT_LLM_DIR):
            for f in sorted(files):
                low = f.lower()
                if not low.endswith(".basalt") or low.endswith(".qkdownloading"):
                    continue
                abs_p = os.path.join(root, f)
                rel = os.path.relpath(abs_p, BASALT_LLM_DIR).replace("\\", "/")
                out.append((rel, abs_p))
        return out

    @classmethod
    def resolve_pack(cls, label=None):
        packs = cls.list_packs()
        if not packs:
            return None
        if not label or str(label).startswith("(Auto"):
            return packs[0][1]
        s = str(label).replace("\\", "/")
        for rel, abs_p in packs:
            if s in (rel, abs_p, os.path.basename(abs_p)):
                return abs_p
        cand = os.path.join(BASALT_LLM_DIR, s.replace("/", os.sep))
        if os.path.isfile(cand):
            return cand
        return packs[0][1]

    @classmethod
    def family_of(cls, pack_path):
        name = os.path.basename(str(pack_path or "")).lower()
        for key, alias, kv in _BASALT_FAMILIES:
            if key in name:
                return alias, kv
        return BASALT_DEFAULT_ALIAS, ""

    @classmethod
    def support_matrix(cls):
        """本机哪些家族已经有 .basalt 包 -> [(家族别名, 相对路径)]。"""
        seen = []
        for rel, abs_p in cls.list_packs():
            alias, _kv = cls.family_of(abs_p)
            seen.append((alias, rel))
        return seen

    # ---------- health ----------
    @classmethod
    def health(cls, timeout=1.5):
        url = f"{BASALT_BASE_URL}/models"
        try:
            status, body = _blocking_get_json(url, timeout=timeout)
            data = json.loads(body)
            cls._model_ids = [m.get("id", "?") for m in data.get("data", [])]
            return {"ok": True, "models": cls._model_ids}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @classmethod
    def models(cls):
        h = cls.health(timeout=1.0)
        return h.get("models") or cls._model_ids

    @classmethod
    def base_url(cls):
        return BASALT_BASE_URL

    # ---------- run config ----------
    @classmethod
    def build_config(cls, pack_path, ctx, kv="Auto", gpu=0, alias=None, vision="off",
                     max_running=1):
        if not pack_path or not os.path.isfile(pack_path):
            return None, f".basalt package does not exist: {pack_path}"
        fam_alias, fam_kv = cls.family_of(pack_path)
        entry = {"model": pack_path, "alias": alias or fam_alias, "gpu": str(gpu)}
        kv_val = (kv or "Auto")
        if kv_val and str(kv_val).lower() != "auto":
            entry["kv"] = str(kv_val)
        elif fam_kv:
            entry["kv"] = fam_kv
        # 引擎段的 flag 必须是这个二进制自己认的：0.11 起 serve 会拿 --list-flags
        # 校一遍，塞进去它不认的键（0.7 时代的 fit-max-tokens / video-max-tokens）
        # 会直接拒绝启动。所以先按清单过滤，被刷掉的口径改由 serve 命令行传
        # （见 serve_extra_args，0.7 / 0.11 两个 serve 都认这两个服务器级参数）。
        engine_cfg = {
            "max-context": int(ctx),
            "expert-cache": "auto",
            # 700 MiB 的保留在 24 GB 卡上会把 KV 池挤到 751 MiB，
            # 16K 上下文需要 938 MiB 而直接拒载；降到 256 MiB 让 KV 池够用
            "vram-reserve-mib": 256,
            # 引擎按 slot 预留 KV：max-running=2 时 16384 ctx 要 ~2466 MiB，
            # 24 GB 卡被权重占掉后常常只剩 3 GB 可借，直接拒载；
            # 单 slot 只需一半，配合 ctx 自适应基本不会起不来。
            "max-running": max(1, int(max_running or 1)),
            "fit-max-tokens": True,
            # 视频预算：引擎默认给 8192 image tokens，正好等于原来的 8192 上下文，
            # 一帧视频就把回复空间挤没了。按上下文的 55% 封顶，剩下的留给提示词和回答。
            "video-max-tokens": max(1024, min(262144, int(int(ctx) * 0.55))),
        }
        known = cls.engine_flags()
        dropped = []
        if known:
            dropped = [k for k in engine_cfg if f"--{k}" not in known]
            for k in dropped:
                engine_cfg.pop(k)
        cfg = {
            "version": 2,
            "models": [entry],
            "engine": engine_cfg,
            "server": {"host": BASALT_HOST, "port": int(BASALT_ENGINE_PORT)},
        }
        # 视觉：basalt 0.7.x 只认配置里的 vision（off/dynamic/cpu/GPU 序号），
        # 命令行 `--vision <值>` 会被 serve 吞掉、引擎端仍是 images=off。
        # dynamic：编码器按请求临时借 expert cache，静止时不占显存。
        _vis = str(vision or "off").strip()
        if _vis.lower() not in ("", "off", "0", "false", "none"):
            if known and "--vision" not in known:
                print("[BSAI-LLM-Strata] Basalt 这版引擎不认 --vision，视觉通道关闭")
            else:
                cfg["engine"]["vision"] = _vis
        return cfg, None

    @classmethod
    def serve_extra_args(cls, ctx):
        """serve 命令行上的服务器级参数（0.7 / 0.11 的 serve 都认）。

        视频预算和“把 max_tokens 夹到剩余上下文”在 0.11 里不再是引擎 flag，
        写进 config 的 engine 段会被校验拒绝，所以统一走命令行。
        """
        budget = max(1024, min(262144, int(int(ctx) * 0.55)))
        return ["--fit-max-tokens", "--video-max-tokens", str(budget)]

    @classmethod
    def ensure_bin_dlls(cls):
        """给当前引擎 bin 补齐 FFmpeg 共享库（av*/sw*.dll）。

        0.11 的三个家族发行包 bin 里只有 exe：读图片/视频要的 libav* 得从别的
        basalt bin（0.7.1/0.7.3 那份）或整合包的 llama.cpp 目录借。缺库时引擎能起，
        但一发图片就报 "no FFmpeg libraries found"，所以启动前先补。
        返回补齐的文件数（0 表示本来就齐或没源可借）。
        """
        root = cls.engine_root()
        if not root:
            return 0
        target = os.path.join(root, "bin")
        if not os.path.isdir(target):
            return 0
        if any(f.lower().startswith("avformat-") for f in os.listdir(target)):
            return 0
        sources = []
        base = cls.engines_dir()
        if os.path.isdir(base):
            for name in sorted(os.listdir(base), reverse=True):
                p = os.path.join(base, name, "bin")
                if os.path.isdir(p) and os.path.normcase(p) != os.path.normcase(target):
                    sources.append(p)
        try:
            integration_root = os.path.dirname(os.path.dirname(os.path.dirname(_PLUGIN_DIR)))
            for rel in ("BSAI-llama.cpp", "llama.cpp"):
                p = os.path.join(integration_root, rel)
                if os.path.isdir(p):
                    sources.append(p)
                    sources.append(os.path.join(p, "bin"))
        except Exception:
            pass
        for src in sources:
            try:
                dlls = [f for f in os.listdir(src)
                        if f.lower().endswith(".dll")
                        and f.lower().startswith(("avcodec", "avformat", "avutil",
                                                  "swresample", "swscale"))]
            except OSError:
                continue
            if not any(f.lower().startswith("avformat") for f in dlls):
                continue
            copied = 0
            for f in dlls:
                dst = os.path.join(target, f)
                if os.path.isfile(dst):
                    continue
                try:
                    shutil.copy2(os.path.join(src, f), dst)
                    copied += 1
                except OSError:
                    pass
            if copied:
                print(f"[BSAI-LLM-Strata] Basalt bin 补齐 FFmpeg 库 {copied} 个 <- {src}")
            return copied
        return 0

    @classmethod
    def engine_status(cls):
        """一行自检：显卡 / 家族 / 引擎目录 / 版本 / 包数。给启动器、节点和排障脚本用。"""
        fam = cls.family()
        root = cls.engine_root()
        g = cls.gpu()
        return {
            "gpu": g.get("name"), "sm": g.get("sm"), "cc": g.get("cc"), "gpu_count": g.get("count"),
            "family": (fam or {}).get("id"), "family_label": (fam or {}).get("label"),
            "family_forced": (os.environ.get(BASALT_FAMILY_ENV, "auto") or "auto").strip(),
            "engine_root": root,
            "engine_exe": cls.engine_exe(),
            "version": cls.version() if cls.engine_exe() else None,
            "installed_families": cls.engine_families_installed(),
            "packs": len(cls.list_packs()),
        }

    # ---------- process control ----------
    @staticmethod
    def _kill_port(port):
        # psutil 优先：按端口找监听 PID，且只杀 BSAI 引擎镜像，避开中文 netstat
        # 固定列序解析在 GBK 输出下漏杀/误杀的问题。
        pids = _pids_listening_on(port)
        for pid in pids:
            if not _pid_is_bsai_engine(pid):
                continue
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                               capture_output=True, timeout=15)
            except Exception:
                pass
        if pids:
            return
        # 回退：netstat 正则（locale 无关，不依赖列序），仍按 BSAI 镜像门控。
        try:
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                                 text=True, timeout=20).stdout
        except Exception:
            return
        import re as _re
        for line in out.splitlines():
            if "LISTENING" not in line.upper():
                continue
            if not _re.search(rf":{int(port)}\b", line):
                continue
            parts = line.split()
            if not parts or not parts[-1].isdigit():
                continue
            if not _pid_is_bsai_engine(parts[-1]):
                continue
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", parts[-1]],
                               capture_output=True, timeout=15)
            except Exception:
                pass

    @classmethod
    def ensure_running(cls, wait_timeout=1800.0, poll_interval=3.0, model_label=None,
                       ctx=None, kv="Auto", gpu=0, vision=False, max_running=1):
        # 先把上一轮切走时留下的 Strata 引擎残骸（strata.exe / strata-vision.exe）
        # 清掉并等显存真正回收：WDDM 下它们退出后显存要几十秒才释放，
        # 不清就会出现 "the KV pool's 0 MiB do not hold one conversation" 或引擎直接不起。
        # 自家 basalt.exe / basalt-vision.exe 排除，避免把待复用的 Basalt 引擎一起清掉。
        clear_orphan_engines(exclude_names=("basalt.exe", "basalt-vision.exe"))
        try:
            want_ctx = int(ctx) if ctx and int(ctx) >= 512 else BASALT_DEFAULT_CTX
        except (TypeError, ValueError):
            want_ctx = BASALT_DEFAULT_CTX
        want_ctx = max(2048, min(want_ctx, BASALT_MAX_CTX))

        pack = cls.resolve_pack(model_label)
        # 之前这个 pack 因为 KV 池装不下被降过上下文：直接按记下来的上限起步
        _ceil = cls._kv_ceiling.get(pack)
        if _ceil and want_ctx > _ceil:
            print(f"[BSAI-LLM-Strata] Basalt：{os.path.basename(pack or '')} 上次 KV 池只够 {_ceil}，"
                  f"本次按 {_ceil} 启动（要更大上下文请先腾显存）")
            want_ctx = _ceil
        # 视觉模式归一化：True -> dynamic；False/None -> off；字符串原样（dynamic/cpu/GPU 序号）。
        if vision is True:
            vision_val = "dynamic"
        elif vision in (None, False, "", "off", "0", "false", "False", "none"):
            vision_val = "off"
        else:
            vision_val = str(vision)
        key = f"{pack}|{want_ctx}|{kv}|{vision_val}|{int(max_running or 1)}"
        mock = os.environ.get("BSAI_BASALT_MOCK", "") == "1"

        _h = cls.health(timeout=1.2)
        if (cls._proc is not None and cls._proc.poll() is None
                and cls._active_key == key and _h.get("ok") and _h.get("models")):
            return True, f"already_running ({os.path.basename(pack or "mock")})"
        if cls._proc is None and _h.get("ok") and _h.get("models"):
            cls._active_key = key
            return True, "already_running (external)"

        with cls._lock:
            if not pack and not mock:
                return False, ("No .basalt model package found. Basalt only reads its own .basalt format (not .gguf / .strata); "
                               "download the matching -Basalt repo from https://huggingface.co/jesdga and put it under "
                               "ComfyUI/models/LLM/<any subdirectory>/.")
            exe = cls.engine_exe()
            if not exe:
                fam = cls.family()
                if fam is None:
                    return False, ("basalt: " + cls.family_hint(None) +
                                   "；换成 50/40/30 系显卡，或装一份能跑的家族。")
                pref = fam["prefix"]
                return False, (f"basalt engine not found for this GPU: {cls.family_hint(fam)}. "
                               f"Expected engines/{pref}<version>/bin/basalt.exe "
                               f"(or set {BASALT_ENGINE_ENV} to the unpacked engine directory). "
                               f"Release: https://github.com/{fam['repo']}/releases")
            if mock:
                cfg = {"version": 2,
                       "models": [{"model": "mock.basalt", "alias": "mock"}],
                       "engine": {"max-context": want_ctx},
                       "server": {"host": BASALT_HOST, "port": int(BASALT_ENGINE_PORT)}}
            else:
                cfg, err = cls.build_config(pack, want_ctx, kv, gpu, vision=vision_val,
                                            max_running=max_running)
                if err:
                    return False, err
            cfg_path = os.path.join(_PLUGIN_DIR, f"basalt-run-{BASALT_PORT}.json")
            try:
                with open(cfg_path, "w", encoding="utf-8") as fh:
                    json.dump(cfg, fh, ensure_ascii=False, indent=2)
            except OSError as e:
                return False, f"failed to write the basalt config: {type(e).__name__}: {e}"

            if cls._proc is not None and cls._proc.poll() is None:
                print(f"[BSAI-LLM-Strata] Basalt 切换: {cls._active_key} -> {key}")
                cls._stop()
                time.sleep(2)
            else:
                # 端口上可能躺着上一次会话留下的 orphan
                cls._kill_port(BASALT_PORT)
                cls._kill_port(BASALT_ENGINE_PORT)

            # 27B 包要 ~19 GB 显存：先让同机空闲的 ComfyUI 把模型缓存吐出来，
            # 否则 KV 池只剩两三百 MiB，引擎一定拒载（队列有任务时不会动它）。
            _free_comfyui_vram()
            # 0.11 的发行包 bin 不带 FFmpeg 库，先把 av*/sw*.dll 借齐再起（缺库只影响图片/视频）
            cls.ensure_bin_dlls()
            root = cls.engine_root()
            args = [exe, "serve", "--config", cfg_path, "--python", cls.python()]
            args += cls.serve_extra_args(want_ctx)
            # 视觉开关走 config 的 engine.vision，不再往命令行塞 --vision <值>
            # （0.7.x 的 serve 只把 --vision 当布尔，值会被丢弃，引擎端仍是 images=off）。
            if mock:
                args.append("--mock-engine")
            log_path = os.path.join(_PLUGIN_DIR, "basalt-startup.log")
            try:
                with open(log_path, "a", encoding="utf-8") as lf:
                    lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} BSAI Basalt start "
                             f"@{BASALT_PORT} pack={os.path.basename(pack or "mock")} ctx={want_ctx} "
                             f"kv={kv} vision={vision_val} family={(cls.family() or {}).get('id')} "
                             f"engine={os.path.basename(root or '')} gpu={cls.gpu().get('name')} ---\n")
                    cls._proc = subprocess.Popen(args, cwd=root, stdout=lf,
                                                 stderr=subprocess.STDOUT)
            except Exception as e:
                return False, f"failed to start basalt: {type(e).__name__}: {e}"

            cls._active_key = key
            deadline = time.time() + wait_timeout
            engine_ready = False
            while time.time() < deadline:
                time.sleep(poll_interval)
                h = cls._health_at(BASALT_ENGINE_PORT, timeout=3.0)
                if h.get("ok") and h.get("models"):
                    engine_ready = True
                    break
                # 引擎在“装载权重”阶段就把 KV 不足写进日志了；别等 serve 自己重试 3 次
                # （每次 ~90 s），看到就立刻按减半上下文重起。
                try:
                    with open(log_path, encoding="utf-8", errors="replace") as _f:
                        _f.seek(max(0, os.path.getsize(log_path) - 4000))
                        _tail_txt = _f.read()
                except Exception:
                    _tail_txt = ""
                if ("do not hold one conversation" in _tail_txt or "KV pool" in _tail_txt):
                    if want_ctx > 4096:
                        new_ctx = max(4096, int(want_ctx) // 2)
                        print(f"[BSAI-LLM-Strata] Basalt：KV 池装不下 {want_ctx} 上下文，"
                              f"自动降到 {new_ctx} 重启重试")
                        cls._kv_ceiling[pack] = new_ctx
                        cls._stop()
                        time.sleep(3)
                        return cls.ensure_running(wait_timeout=wait_timeout,
                                                  poll_interval=poll_interval,
                                                  model_label=model_label, ctx=new_ctx,
                                                  kv=kv, gpu=gpu, vision=vision, max_running=max_running)
                    return False, (f"The Basalt KV pool cannot hold even a 4096 context ({want_ctx}). "
                                   f"Close VRAM-heavy nodes/renders first, or switch to a smaller .basalt pack.")
                if cls._proc.poll() is not None:
                    try:
                        tail = open(log_path, encoding="utf-8", errors="replace").read().splitlines()[-15:]
                    except Exception:
                        tail = []
                    blob = "\n".join(tail)
                    # KV 池装不下整段上下文（权重先把显存吃掉，池子只剩几百 MiB）：
                    # 上下文减半重起，并把结果记进 _kv_ceiling 供后续直接复用。
                    if ("do not hold one conversation" in blob or "KV pool" in blob) and want_ctx > 4096:
                        new_ctx = max(4096, int(want_ctx) // 2)
                        print(f"[BSAI-LLM-Strata] Basalt：KV 池装不下 {want_ctx} 上下文，"
                              f"自动降到 {new_ctx} 重启重试")
                        cls._kv_ceiling[pack] = new_ctx
                        cls._stop()
                        time.sleep(3)
                        return cls.ensure_running(wait_timeout=wait_timeout,
                                                  poll_interval=poll_interval,
                                                  model_label=model_label, ctx=new_ctx,
                                                  kv=kv, gpu=gpu, vision=vision, max_running=max_running)
                    return False, ("basalt process exited. Log tail:\n" + "\n".join(tail)
                                   + f"\n(engine={os.path.basename(root or '')}, 本机 {cls.family_hint()};"
                                   + " 常见原因：引擎家族和显卡算力对不上 / venv 缺依赖 / 包不完整)")
            if not engine_ready:
                return False, (f"timed out waiting for Basalt to start ({wait_timeout:.0f}s); see basalt-startup.log.")

            # 引擎就绪：再把 BSAI 工作台代理挂到 8087 上（浏览器看到的是 BSAI 皮肤）
            if not cls._start_ui_proxy():
                return False, "basalt engine is ready, but the BSAI workbench proxy did not come up (see basalt-ui.log)"
            deadline2 = time.time() + 60
            while time.time() < deadline2:
                time.sleep(1.0)
                if cls.health(timeout=3.0).get("ok"):
                    print(f"[BSAI-LLM-Strata] Basalt 就绪 @{BASALT_PORT}（BSAI 工作台页）: "
                          f"{cls._model_ids} ({os.path.basename(pack or 'mock')}, ctx={want_ctx}, "
                          f"{cls.family_hint()})")
                    return True, f"started_and_ready @{BASALT_PORT}"
            return False, "the BSAI workbench proxy was not ready within 60 s (see basalt-ui.log)"

    # ---------- helpers ----------
    @classmethod
    def _health_at(cls, port, timeout=1.5):
        try:
            _status, body = _blocking_get_json(f"http://{BASALT_HOST}:{port}/v1/models",
                                               timeout=timeout)
            data = json.loads(body)
            return {"ok": True, "models": [m.get("id", "?") for m in data.get("data", [])]}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @classmethod
    def _start_ui_proxy(cls):
        """8087 上挂 BSAI 工作台静态页 + /v1 反代到引擎（8088）。"""
        if cls._proxy_proc is not None and cls._proxy_proc.poll() is None:
            return True
        script = os.path.join(_PLUGIN_DIR, "basalt_ui_proxy.py")
        if not os.path.isfile(script):
            print(f"[BSAI-LLM-Strata] 缺 {script}，8087 只能直连引擎原生页面")
            return False
        env = os.environ.copy()
        env["BSAI_BASALT_ENGINE_PORT"] = str(BASALT_ENGINE_PORT)
        env["BSAI_BASALT_UI_PORT"] = str(BASALT_PORT)
        env["BSAI_BASALT_WEB"] = _resolve_basalt_web_dir()
        logf = os.path.join(_PLUGIN_DIR, "basalt-ui.log")
        try:
            with open(logf, "a", encoding="utf-8") as lf:
                lf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} BSAI basalt-ui @{BASALT_PORT} "
                         f"-> engine @{BASALT_ENGINE_PORT} ---\n")
                cls._proxy_proc = subprocess.Popen([cls.python(), script], cwd=_PLUGIN_DIR,
                                                   env=env, stdout=lf, stderr=subprocess.STDOUT)
            return True
        except Exception as e:
            print(f"[BSAI-LLM-Strata] 启动 basalt-ui 失败: {type(e).__name__}: {e}")
            return False

    @classmethod
    def _stop(cls, timeout=20.0):
        proc = cls._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout)
                except Exception:
                    pass
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=15)
                except Exception:
                    pass
        cls._proc = None
        cls._active_key = None
        proxy = cls._proxy_proc
        if proxy is not None and proxy.poll() is None:
            try:
                proxy.terminate()
                proxy.wait(8)
            except Exception:
                pass
        cls._proxy_proc = None
        cls._kill_port(BASALT_PORT)
        cls._kill_port(BASALT_ENGINE_PORT)

    @classmethod
    def stop(cls):
        cls._stop()
        return {"ok": True}

    # ---------- HTTP call ----------
    @staticmethod
    def chat(messages, model=None, max_tokens=4096, temperature=0.7, timeout=1800,
             enable_thinking=False):
        if not model:
            mids = BasaltManager.models()
            model = mids[0] if mids else BASALT_DEFAULT_ALIAS
        url = f"{BASALT_BASE_URL}/chat/completions"
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if not enable_thinking:
            payload["reasoning_effort"] = "none"
        body = json.dumps(payload).encode("utf-8")
        status, raw = _blocking_post_json(url, body, timeout=timeout)
        if status >= 400 and not enable_thinking and "reasoning_effort" in raw:
            payload.pop("reasoning_effort", None)
            status, raw = _blocking_post_json(url, json.dumps(payload).encode("utf-8"),
                                              timeout=timeout)
        if status >= 400:
            raise RuntimeError(f"Basalt HTTP {status}: {raw[:300]}")
        return json.loads(raw)


# ---------------------------------------------------------------------------
# Seppia（sfumato-ai/seppia · C++20 + CUDA 单二进制 · 直读 Qwen4 GGUF）
#
# 与其它档的结构差异：它没有 Python 服务层、没有 control bundle、没有
# .strata / .basalt 包 —— `seppia.exe serve <第 1 片 gguf>` 一个进程就把
# OpenAI 兼容 API（/v1）和内置页面全给了。Qwen4 的 GGUF 是两片装，两片必须
# 放同一目录、启动只传第 1 片；PLE 表用 --embed-host 挂主机内存（不占显存）。
#
# 端口：8093 = BSAI 工作台（seppia_ui_proxy.py 复用 Strata\serve\web 皮肤，
#             /v1、/health 反代到引擎）
#       8094 = 引擎本体
# 与 Basalt 一样「代理在前、引擎在后」：浏览器看到的始终是 BSAI 那套界面。
#
# 权重：models/LLM/Qwen4-35B-A3B-Seppia（UD-IQ4_XS 两片 + DFlash2/ 草稿模型），
#      没有该目录时回落到 models/LLM/UD-Q4_K_S（本机已有的 Qwen4 两片装）。
#      权重只放 models/LLM（本机已联接到 G 盘），不进 C 盘。
# ---------------------------------------------------------------------------
SEPPIA_HOST = "127.0.0.1"
SEPPIA_UI_PORT = int(os.environ.get("BSAI_SEPPIA_UI_PORT", "8093"))
SEPPIA_PORT = int(os.environ.get("BSAI_SEPPIA_PORT", "8094"))
SEPPIA_ENGINE_ENV = "BSAI_SEPPIA_ENGINE"
SEPPIA_ENGINE_URL = f"http://{SEPPIA_HOST}:{SEPPIA_PORT}/v1"
SEPPIA_BASE_URL = f"http://{SEPPIA_HOST}:{SEPPIA_UI_PORT}/v1"
SEPPIA_LLM_DIR = os.path.join(folder_paths.models_dir, "LLM")
SEPPIA_MODEL_DIRNAME = "Qwen4-35B-A3B-Seppia"
#: 权重目录候选：先 Seppia 专属目录（UD-IQ4_XS + DFlash2），再本机已有的 UD-Q4_K_S。
SEPPIA_MODEL_DIRS = (SEPPIA_MODEL_DIRNAME, "UD-Q4_K_S")
#: 默认上下文：24 GB 卡上实测 32768 能把专家全驻留 VRAM（~187 tok/s），
#: 131072 只能驻留 73/256 槽、专家每步翻页（~35 tok/s）。长文档要 128K 时用
#: BSAI_SEPPIA_CTX=131072 显式抬高，别改这里。
SEPPIA_DEFAULT_CTX = int(os.environ.get("BSAI_SEPPIA_CTX", "32768") or 32768)
SEPPIA_MAX_CTX = 1048576
SEPPIA_KV_QUANT = (os.environ.get("BSAI_SEPPIA_KV", "seal2") or "seal2").strip()
SEPPIA_DRAFTER = (os.environ.get("BSAI_SEPPIA_DRAFTER", "auto") or "auto").strip()
#: 视觉：Qwen4-35B-A3B 本身是 VLM，视觉塔走独立 mmproj-*.gguf 侧车（本机复用
#: Qwen4-35B-A3B-Strata 目录里那份 BF16 mmproj，不重复下载）。BSAI_SEPPIA_VISION=off
#: 可纯文本启动；BSAI_SEPPIA_VISION_PATH 可直接指到侧车文件。模式默认 dynamic（按需
#: 流式，不常驻 VRAM）；resident 把视觉塔常驻显存。
SEPPIA_VISION_ENV = "BSAI_SEPPIA_VISION"
SEPPIA_VISION_PATH_ENV = "BSAI_SEPPIA_VISION_PATH"
SEPPIA_VISION_MODE = (os.environ.get("BSAI_SEPPIA_VISION_MODE", "dynamic") or "dynamic").strip()
#: 视觉塔加载时量化：上游 24GB 卡带视觉实测走 W4A8（整机 20.6 GiB）。BF16 侧车 861MB
#: 直接常驻/上显存会在发图 prefill 时撞 vram_reclaim 准入门。off/bf16/auto 表示不压量化。
#: 可选：auto,bf16,fp8,mxfp8,int8,nvfp4,int4,w4a8。
SEPPIA_VISION_QUANT = (os.environ.get("BSAI_SEPPIA_VISION_QUANT", "w4a8") or "w4a8").strip()
SEPPIA_VISION_DIRS = ("Qwen4-35B-A3B-Strata", "UD-Q4_K_S", SEPPIA_MODEL_DIRNAME)
#: PLE n-gram 表（10.73 GiB）I/O：ram 要逐片 pin 进 host，启动约 42s；mmap 按需映射，
#: 实测 2026-12-31 本机 5090 Laptop：PLE 阶段 0.4s（ram 42s），ready 89.4s（ram 121s），
#: tok/s 162.2（ram ~135），owned 19.34GB（ram 19.88GB），未掉速。可选 auto/direct/mmap/ram。
SEPPIA_PLE_IO = (os.environ.get("BSAI_SEPPIA_PLE_IO", "mmap") or "mmap").strip().lower()
SEPPIA_PLE_IO_CHOICES = ("auto", "direct", "mmap", "ram")
# ---------------------------------------------------------------------------
# 启动提速（2027-01-02）
#   本机 ComfyUI\models\LLM 联接到 G 盘（USB 外置盒）：实测顺序读 372–441 MB/s，
#   4 线程并发各 ~110 MB/s、合计仍 441 MB/s（链路已饱和）。21.10 GiB 主分片冷读
#   固定要 ~57–73s，这就是启动日志里 `moe-cache 18.39 GiB` 那 73s 的来源。
#   内部盘（YMTC NVMe）写入实测 1269 MB/s，同一段文件读到页面缓存后复读 6716 MB/s。
#   所以这里只做两件事，都在插件内部、不改启动器、不改引擎参数口径：
#   1) 显存回收等待分段化：不再一上来就空等 240s 再报「显存不够」；
#      超时就按「现场真实空闲」算预算直接起（引擎不会再去抢满 22.6 GB）。
#   2) 拉起前先把主分片顺序读进页面缓存：这段 I/O 与「等显存回收」全程并行，
#      命中缓存后 moe-cache 阶段的磁盘读从 73s 掉到几秒。
#: 首次等显储存量回收的秒数（上一档刚被杀时 WDDM 异步释放，通常 5–40s 内到位）
SEPPIA_WAIT_FREE_S = float(os.environ.get("BSAI_SEPPIA_WAIT_FREE_S", "30") or 30)
#: 重试轮的最长等待（超过就降预算直接起，绝不空等到 4 分钟再失败）
SEPPIA_WAIT_FREE_MAX_S = float(os.environ.get("BSAI_SEPPIA_WAIT_FREE_MAX_S", "90") or 90)
#: 降到多少 MiB 空闲就不再硬起（低于这条线起了也会被显存准入拒掉）
SEPPIA_MIN_START_MIB = int(os.environ.get("BSAI_SEPPIA_MIN_START_MIB", "6144") or 6144)
#: 页面缓存预热开关（0 关掉）
SEPPIA_PREFETCH = ((os.environ.get("BSAI_SEPPIA_PREFETCH", "1") or "1").strip().lower()
                   not in ("0", "off", "false", "no", "none"))
#: 预热前要求的可用物理内存（GiB）：低于这条线说明引擎的 18.39 GiB pin 会把整机拖进换页
SEPPIA_PREFETCH_MIN_FREE_GB = float(os.environ.get("BSAI_SEPPIA_PREFETCH_MIN_FREE_GB", "18") or 18)
#: CUDA graph 捕获开关：开着解码快，但启动期要为 draft/commit 图做捕获；off 可换启动时间
SEPPIA_CUDA_GRAPHS = (os.environ.get("BSAI_SEPPIA_CUDA_GRAPHS", "on") or "on").strip().lower()
#: 草稿模型量化档（引擎 --quant drafter=int4|int8|bf16）；留空=引擎默认 int8/int4。
#: bf16 省掉加载期的量化/换算，但草稿步更吃显存与算力。
SEPPIA_QUANT_DRAFTER = (os.environ.get("BSAI_SEPPIA_QUANT_DRAFTER") or "").strip()
#: 就绪后在后台把主分片重新写回页面缓存（下次切回来 moe-cache 直接走内存）。
#: 只在「没人渲染」且内存够时做，避免和 ComfyUI 抢同一条 G 盘 USB 链路。
SEPPIA_KEEPWARM = ((os.environ.get("BSAI_SEPPIA_KEEPWARM", "1") or "1").strip().lower()
                   not in ("0", "off", "false", "no", "none"))


def _free_ram_gib():
    """可用物理内存（GiB）；拿不到返回 None，不猜。"""
    try:
        import ctypes

        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        st = _MS()
        st.dwLength = ctypes.sizeof(st)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return None
        return st.ullAvailPhys / float(1 << 30)
    except Exception:
        return None
SEPPIA_DEFAULT_ALIAS = "qwen4-35b-a3b"
SEPPIA_ENGINE_EXES = ("seppia.exe", "seppia")


def _seppia_cache_root():
    r"""引擎派生缓存（KV 停放 / 量化权重 qcache）的落点：默认不放 C 盘。

    和权重一样守「不进系统盘」这条线：BSAI_SEPPIA_CACHE 显式指定优先，
    否则 G:\seppia-cache → D:\seppia-cache，最后才回落到插件的 _cache。
    """
    env = (os.environ.get("BSAI_SEPPIA_CACHE") or "").strip()
    if env:
        return env
    for drv in ("G:\\", "D:\\"):
        try:
            if os.path.isdir(drv):
                return os.path.join(drv, "seppia-cache")
        except OSError:
            pass
    return os.path.join(_PLUGIN_DIR, "_cache", "seppia")


SEPPIA_CACHE_ROOT = _seppia_cache_root()


def _seppia_tcp_open(port, timeout=0.5):
    """端口是否在听（不依赖 psutil，代理刚起时也能立刻判断）。"""
    try:
        with _socket.create_connection((SEPPIA_HOST, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


class SeppiaManager:
    """Seppia 引擎：找 exe / 找 GGUF / 拼 argv / 起引擎 + 工作台代理 / 健康探针。"""

    _lock = threading.Lock()
    _proc = None
    _proxy_proc = None
    _last_error = ""
    _model_ids = []
    _log_path = ""
    _active_quant = ""
    #: 启动预热线程（把主分片灌进 Windows 页面缓存），与「等显存回收」并行
    _prefetch_th = None
    _prefetch_stop = None
    _prefetch_total = 0
    _prefetch_bytes = 0
    _prefetch_state = ""
    #: 就绪后的后台回填线程
    _keepwarm_th = None

    # ---------- 引擎发现 ----------
    @classmethod
    def engines_dir(cls):
        return os.path.join(_PLUGIN_DIR, "engines")

    @classmethod
    def engine_versions(cls):
        base = cls.engines_dir()
        out = []
        if os.path.isdir(base):
            for name in os.listdir(base):
                if name.lower().startswith("seppia") and os.path.isdir(os.path.join(base, name)):
                    out.append(name)
        out.sort(key=lambda n: [int(x) for x in re.findall(r"\d+", n)], reverse=True)
        return out

    @classmethod
    def engine_exe(cls):
        env = (os.environ.get(SEPPIA_ENGINE_ENV) or "").strip()
        if env:
            if os.path.isfile(env):
                return env
            if os.path.isdir(env):
                for rel in ("seppia.exe", os.path.join("bin", "seppia.exe"), "seppia"):
                    p = os.path.join(env, rel)
                    if os.path.isfile(p):
                        return p
            return None
        base = cls.engines_dir()
        for ver in cls.engine_versions():
            root = os.path.join(base, ver)
            for rel in ("seppia.exe", os.path.join("bin", "seppia.exe"), "seppia"):
                p = os.path.join(root, rel)
                if os.path.isfile(p):
                    return p
        return None

    @classmethod
    def engine_version(cls):
        exe = cls.engine_exe()
        if not exe:
            return None
        for cand in (os.path.dirname(exe), os.path.dirname(os.path.dirname(exe))):
            m = re.search(r"(\d+\.\d+\.\d+)", cand)
            if m:
                return m.group(1)
        return None

    # ---------- 权重发现 ----------
    @classmethod
    def model_dir(cls):
        env = (os.environ.get("BSAI_SEPPIA_MODEL_DIR") or "").strip()
        if env and os.path.isdir(env):
            return env
        for name in SEPPIA_MODEL_DIRS:
            d = os.path.join(SEPPIA_LLM_DIR, name)
            if cls.main_gguf(d):
                return d
        return os.path.join(SEPPIA_LLM_DIR, SEPPIA_MODEL_DIRNAME)

    @classmethod
    def main_gguf(cls, d=None):
        """主分片：只认 -00001-of-；单文件包退而取第一个；侧车（mmproj/dflash/mtp-）一律排除。"""
        d = d or cls.model_dir()
        if not os.path.isdir(d):
            return None
        others = []
        singles = []
        for name in sorted(os.listdir(d)):
            low = name.lower()
            if not low.endswith(".gguf"):
                continue
            if "mmproj" in low or "dflash" in low or "draft" in low or low.startswith("mtp"):
                continue
            p = os.path.join(d, name)
            m = re.search(r"-(\d{5})-of-(\d{5})\.gguf$", low)
            if m:
                if m.group(1) == "00001":
                    return p
                others.append(p)
                continue
            singles.append(p)
        return singles[0] if singles else (others[0] if others else None)

    @classmethod
    def drafter_dir(cls):
        """DFlash2 草稿模型目录（config.json + model.safetensors 缺一不可）。"""
        for d in (cls.model_dir(), os.path.join(SEPPIA_LLM_DIR, SEPPIA_MODEL_DIRNAME)):
            cand = os.path.join(d, "DFlash2")
            if os.path.isfile(os.path.join(cand, "config.json")):
                return cand
        return None

    # ---------- 视觉侧车 ----------
    @classmethod
    def vision_path(cls):
        """mmproj-*.gguf 视觉投影文件；找不到返回 None。

        顺序：BSAI_SEPPIA_VISION_PATH 直给 → 模型同目录 → Seppia 专属目录 →
        UD-Q4_K_S → Qwen4-35B-A3B-Strata（本机复用那份 BF16 mmproj）。
        .strata 是 Strata 引擎私有格式，seppia 读不了，一律排除。
        """
        env = (os.environ.get(SEPPIA_VISION_PATH_ENV) or "").strip()
        if env:
            return env if os.path.isfile(env) else None
        roots = []
        md = cls.model_dir()
        if md:
            roots.append(md)
        for name in SEPPIA_VISION_DIRS:
            roots.append(os.path.join(SEPPIA_LLM_DIR, name))
        for root in roots:
            if not root or not os.path.isdir(root):
                continue
            try:
                cands = [f for f in os.listdir(root)
                         if f.lower().startswith("mmproj") and f.lower().endswith(".gguf")]
            except OSError:
                continue
            cands.sort(key=lambda f: (0 if "qwen4" in f.lower() else 1, len(f)))
            if cands:
                return os.path.join(root, cands[0])
        return None

    @classmethod
    def vision_enabled(cls):
        """是否挂视觉塔：BSAI_SEPPIA_VISION=off/0 强制关，否则有侧车才算开。"""
        env = (os.environ.get(SEPPIA_VISION_ENV, "auto") or "auto").strip().lower()
        if env in ("off", "none", "0", "false"):
            return False
        return bool(cls.vision_path())

    @classmethod
    def vision_label(cls):
        if not cls.vision_enabled():
            return "off"
        return SEPPIA_VISION_MODE

    @classmethod
    def quant_label(cls, path=None):
        p = path or cls.main_gguf()
        if not p:
            return ""
        base = os.path.basename(p).upper()
        for key in ("UD-IQ4_XS", "UD-IQ3_XXS", "UD-IQ2_M", "UD-Q4_K_S", "UD-Q4_K_XL",
                    "UD-Q5_K_XL", "UD-Q6_K_XL", "IQ2_XS", "IQ2_S", "IQ3_XXS", "IQ3_S",
                    "Q4_K_S", "Q8_0", "BF16"):
            if key in base:
                return key
        return re.sub(r"-\d{5}-OF-\d{5}", "", base).replace(".GGUF", "")[-12:]

    # ---------- 启动参数 ----------
    @classmethod
    def build_argv(cls, ctx=None, port=None, vram_budget_mib=None):
        exe = cls.engine_exe()
        gguf = cls.main_gguf()
        if not exe or not gguf:
            return []
        try:
            ctx = int(ctx or SEPPIA_DEFAULT_CTX)
        except (TypeError, ValueError):
            ctx = SEPPIA_DEFAULT_CTX
        ctx = max(2048, min(ctx, SEPPIA_MAX_CTX))
        port = int(port or SEPPIA_PORT)
        args = [exe, "serve", gguf,
                "--host", SEPPIA_HOST,
                "--port", str(port),
                "--embed-host",
                "--quant", f"kv={SEPPIA_KV_QUANT}",
                "--ctx", str(ctx),
                "--max-queue", "32"]
        # PLE 表 I/O：默认 mmap（省 host 钉装时间）；ram 回退用 BSAI_SEPPIA_PLE_IO=ram。
        if SEPPIA_PLE_IO in SEPPIA_PLE_IO_CHOICES:
            args += ["--ple-io", SEPPIA_PLE_IO]
        if SEPPIA_CACHE_ROOT:
            # 量化权重缓存跟着 Cache Root 走（本机 G 盘），别默认落 C:\Users\...\.cache
            args += ["--qcache-dir", os.path.join(SEPPIA_CACHE_ROOT, "qcache")]
        # 显存预算必须显式给：引擎按「当前空闲」自己规划专家槽时，会把 22.6 GB 全部吃满，
        # 到 admission 检查时自己差 18 MB 被拒（本机 2026-12-28 23:03 现场：
        # owned=21.97 GB, free=1.458 GB, floor=1.476 GB）。留出 floor + ComfyUI 余量就不会。
        budget_mib = vram_budget_mib
        if budget_mib is None:
            raw = (os.environ.get("BSAI_SEPPIA_VRAM_BUDGET") or "").strip().lower()
            if raw in ("off", "none", "0"):
                budget_mib = 0
            elif raw.isdigit():
                budget_mib = int(raw)
            else:
                free = cls._gpu_free_mib()
                reserve = int(os.environ.get("BSAI_SEPPIA_VRAM_RESERVE_MIB", "2048") or 2048)
                budget_mib = (free - reserve) if free else None
        try:
            budget_mib = int(budget_mib or 0)
        except (TypeError, ValueError):
            budget_mib = 0
        if budget_mib >= 8 * 1024:
            args += ["--vram-budget", f"{budget_mib // 1024}gb"]
        # 视觉塔：有 mmproj 侧车就挂 --vision <mode> + --vision-path；没有侧车绝不硬开。
        if cls.vision_enabled():
            vpath = cls.vision_path()
            args += ["--vision", SEPPIA_VISION_MODE]
            if vpath:
                args += ["--vision-path", vpath]
            # 视觉塔加载时量化（w4a8/fp8/int8…）；BF16 塔在 24GB 卡上发图会撞显存准入门。
            vq = SEPPIA_VISION_QUANT.lower()
            if vq and vq not in ("off", "bf16", "auto", "none"):
                args += ["--quant", f"vision={vq}"]
        want = (SEPPIA_DRAFTER or "auto").lower()
        dft = cls.drafter_dir()
        if want == "none":
            args += ["--drafter", "none"]
        elif want == "mtp":
            args += ["--drafter", "mtp"]
        elif dft:
            args += ["--drafter", "dflash2", "--drafter-path", dft]
        # 草稿模型量化档（启动提速：bf16 不走上台量化；int8/int4 省显存）
        if SEPPIA_QUANT_DRAFTER and want in ("auto", "dflash2"):
            args += ["--quant", f"drafter={SEPPIA_QUANT_DRAFTER}"]
        # CUDA graph：默认开（解码快）；BSAI_SEPPIA_CUDA_GRAPHS=off 换启动时间
        if SEPPIA_CUDA_GRAPHS in ("0", "off", "false", "no", "none"):
            args += ["--cuda-graphs", "off"]
        return args

    @classmethod
    def drafter_label(cls):
        want = (SEPPIA_DRAFTER or "auto").lower()
        if want == "none":
            return "none"
        if want == "mtp":
            return "mtp"
        return "dflash2" if cls.drafter_dir() else "none"

    # ---------- 探针 ----------
    @classmethod
    def health(cls, timeout=2.0):
        """引擎端口优先；引擎没起时再看工作台代理（代理会把 /health 反代回去）。"""
        for base in (f"http://{SEPPIA_HOST}:{SEPPIA_PORT}", f"http://{SEPPIA_HOST}:{SEPPIA_UI_PORT}"):
            for path in ("/health", "/healthz"):
                try:
                    status, body = _blocking_get_json(base + path, timeout=timeout)
                    if 200 <= int(status) < 300:
                        return {"ok": True, "status": int(status), "body": body}
                except Exception:
                    continue
        return {"ok": False}

    @classmethod
    def models(cls):
        if cls._model_ids:
            return list(cls._model_ids)
        for base in (f"http://{SEPPIA_HOST}:{SEPPIA_PORT}", f"http://{SEPPIA_HOST}:{SEPPIA_UI_PORT}"):
            try:
                status, body = _blocking_get_json(base + "/v1/models", timeout=2.5)
                if int(status) != 200:
                    continue
                data = json.loads(body)
                ids = [d.get("id") for d in (data.get("data") or []) if d.get("id")]
                if ids:
                    cls._model_ids = ids
                    return ids
            except Exception:
                continue
        return []

    @classmethod
    def base_url(cls):
        """节点/客户端统一指向 8093（BSAI 工作台代理），与其它档的“用户端口”一致。"""
        return SEPPIA_BASE_URL

    @classmethod
    def engine_base_url(cls):
        return SEPPIA_ENGINE_URL

    @classmethod
    def profile(cls):
        """这一档「现在点下去会发生什么」：工作台卡片与节点报错共用。"""
        exe = cls.engine_exe()
        gguf = cls.main_gguf()
        dft = cls.drafter_dir()
        size_gb = None
        if gguf:
            try:
                size_gb = round(os.path.getsize(gguf) / (1024 ** 3), 2)
            except OSError:
                size_gb = None
        live = bool(cls.health(timeout=0.6).get("ok"))
        info = {
            "ready": bool(exe and gguf),
            "engine": exe,
            "engine_version": cls.engine_version(),
            "model_path": gguf,
            "model_dir": cls.model_dir(),
            "model_file": os.path.basename(gguf) if gguf else None,
            "quant": cls.quant_label(gguf),
            "size_gb": size_gb,
            "drafter": cls.drafter_label(),
            "drafter_dir": dft,
            "vision": cls.vision_enabled(),
            "vision_mode": cls.vision_label(),
            "vision_path": cls.vision_path(),
            "vision_quant": SEPPIA_VISION_QUANT,
            "ctx": SEPPIA_DEFAULT_CTX,
            "kv": SEPPIA_KV_QUANT,
            "port": SEPPIA_PORT,
            "ui_port": SEPPIA_UI_PORT,
            "live": live,
            "model_ids": cls.models() if live else [],
            "argv": cls.build_argv(),
            "log": cls._log_path,
            "reason": None,
        }
        if not exe:
            info["reason"] = (f"engines/seppia-<ver>/ 里没有 seppia.exe"
                              f"（{cls.engines_dir()}）")
        elif not gguf:
            info["reason"] = (f"没找到 Qwen4 GGUF 主分片：{cls.model_dir()}"
                              f"（两片 -00001/-00002 必须同目录）")
        elif not live and cls._last_error:
            info["reason"] = cls._last_error
        return info

    # ---------- 进程 ----------
    @classmethod
    def _tail_log(cls, lines=14):
        p = cls._log_path
        if not p or not os.path.isfile(p):
            return ""
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as fh:
                return "".join(fh.readlines()[-lines:]).strip()
        except OSError:
            return ""

    @classmethod
    def _kill_ports(cls):
        for port in (SEPPIA_UI_PORT, SEPPIA_PORT):
            try:
                _stop_port_orphan(port)
            except Exception:
                pass

    @classmethod
    def _ensure_proxy(cls):
        """8093 的 BSAI 工作台代理：复用 Strata\\serve\\web 皮肤，/v1 反代引擎。"""
        if cls._proxy_proc is not None and cls._proxy_proc.poll() is None:
            return True
        if _seppia_tcp_open(SEPPIA_UI_PORT):
            # 管理器重启前起的代理还在听：直接用，别抢端口
            try:
                status, _b = _blocking_get_json(
                    f"http://{SEPPIA_HOST}:{SEPPIA_UI_PORT}/health", timeout=1.5)
                if 200 <= int(status) < 300:
                    return True
            except Exception:
                pass
            cls._kill_ports()
        proxy = os.path.join(_PLUGIN_DIR, "seppia_ui_proxy.py")
        if not os.path.isfile(proxy):
            print("[BSAI-LLM-Strata] seppia_ui_proxy.py 缺失，工作台页面不可用（/v1 仍可用）")
            return False
        env = os.environ.copy()
        env["BSAI_SEPPIA_ENGINE_PORT"] = str(SEPPIA_PORT)
        env["BSAI_SEPPIA_UI_PORT"] = str(SEPPIA_UI_PORT)
        env["BSAI_SEPPIA_IMAGES"] = "1" if cls.vision_enabled() else "0"
        try:
            cls._proxy_proc = subprocess.Popen(
                [sys.executable, proxy], cwd=_PLUGIN_DIR, env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            print(f"[BSAI-LLM-Strata] seppia 工作台代理启动失败: {e}")
            return False
        for _ in range(40):
            if _seppia_tcp_open(SEPPIA_UI_PORT):
                print(f"[BSAI-LLM-Strata] Seppia 工作台已挂上: http://{SEPPIA_HOST}:{SEPPIA_UI_PORT}")
                return True
            time.sleep(0.4)
        return _seppia_tcp_open(SEPPIA_UI_PORT)

    @classmethod
    def _gpu_free_mib(cls):
        """当前显卡空闲显存（MiB）。拿不到就返回 None，不猜。"""
        try:
            r = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                               capture_output=True, timeout=10)
            line = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
            return int(float(line[0])) if line else None
        except Exception:
            return None

    @classmethod
    def _prefetch_targets(cls, gguf=None):
        """要预热的文件：主分片（会被 moe-cache 整片 pin 进 host）+ 草稿模型权重。

        PLE 表走 mmap 按需映射，预热 10.73 GiB 只会白占内存，不带进来。
        """
        out = []
        gguf = gguf or cls.main_gguf()
        if gguf and os.path.isfile(gguf):
            out.append(gguf)
        dft = cls.drafter_dir()
        if dft and os.path.isdir(dft):
            for name in sorted(os.listdir(dft)):
                p = os.path.join(dft, name)
                if name.lower().endswith((".safetensors", ".gguf", ".bin")) and os.path.isfile(p):
                    out.append(p)
        return out

    @classmethod
    def _prefetch_worker(cls, paths):
        buf = bytearray(8 << 20)
        view = memoryview(buf)
        done = 0
        try:
            for p in paths:
                if cls._prefetch_stop is not None and cls._prefetch_stop.is_set():
                    break
                try:
                    with open(p, "rb", buffering=0) as fh:
                        while cls._prefetch_stop is None or not cls._prefetch_stop.is_set():
                            n = fh.readinto(view)
                            if not n:
                                break
                            done += n
                            cls._prefetch_bytes = done
                except OSError:
                    continue
        finally:
            cls._prefetch_state = ("done" if done >= cls._prefetch_total else "stopped")

    @classmethod
    def prefetch(cls, gguf=None):
        """把主分片顺序读进 Windows 页面缓存（daemon 线程，可随时叫停）。"""
        if not SEPPIA_PREFETCH:
            return None
        th = cls._prefetch_th
        if th is not None and th.is_alive():
            return th
        paths = cls._prefetch_targets(gguf)
        if not paths:
            return None
        try:
            total = sum(os.path.getsize(p) for p in paths)
        except OSError:
            return None
        # 内存不够就不预热：引擎自己要 pin 18.39 GiB 进 host，再拿 21 GiB 灌页面缓存会把整机拖进换页
        free_gib = _free_ram_gib()
        if free_gib is not None and free_gib < SEPPIA_PREFETCH_MIN_FREE_GB:
            print(f"[BSAI-LLM-Strata] 跳过预热：可用内存只有 {free_gib:.1f} GiB"
                  f"（门槛 {SEPPIA_PREFETCH_MIN_FREE_GB:.0f} GiB），交给引擎自己读")
            return None
        cls._prefetch_stop = threading.Event()
        cls._prefetch_total = total
        cls._prefetch_bytes = 0
        cls._prefetch_state = "running"
        th = threading.Thread(target=cls._prefetch_worker, args=(paths,),
                              name="seppia-prefetch", daemon=True)
        cls._prefetch_th = th
        th.start()
        print(f"[BSAI-LLM-Strata] Seppia 预热：{len(paths)} 个文件 / {total / (1 << 30):.2f} GiB 进页面缓存"
              f"（与显存回收并行，命中后 moe-cache 阶段直接走内存）")
        return th

    @classmethod
    def prefetch_progress(cls):
        """(完成比例 0–1, 状态, 已读 GiB)"""
        total = cls._prefetch_total or 0
        if not total:
            return 0.0, "off", 0.0
        return (min(1.0, (cls._prefetch_bytes or 0) / total),
                cls._prefetch_state or "idle",
                (cls._prefetch_bytes or 0) / (1 << 30))

    @classmethod
    def keepwarm(cls, gguf=None):
        """就绪后在后台把主分片重新写回 Windows 页面缓存。

        为什么要这步：引擎起来时会把 18.39 GiB 专家表 pin 进 host RAM，这一步本身会把
        刚读进来的页面缓存挤掉一部分；等用户下次「切走再切回」时 moe-cache 又得从 USB
        重读 21 GiB（cold 48–73s）。趁模型正在用、没人渲染的空档把它读回缓存，
        下次启动 moe-cache 只剩 8s 级拷贝。

        三条退让线：没人渲染（GPU 利用率低）、内存够（≥ 门槛）、随时可被叫停。
        """
        import threading as _th

        paths = cls._prefetch_targets(gguf)
        if not paths:
            return None

        def _worker():
            try:
                time.sleep(8.0)  # 让首轮对话先跑起来，别跟 prefill 抢
                free_gib = _free_ram_gib()
                if free_gib is None or free_gib < SEPPIA_PREFETCH_MIN_FREE_GB:
                    print(f"[BSAI-LLM-Strata] 跳过回填缓存：可用内存 {free_gib} GiB 不够")
                    return
                try:
                    r = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu",
                                        "--format=csv,noheader,nounits"],
                                       capture_output=True, timeout=10)
                    util = int(float((r.stdout or b"0").decode("utf-8", "replace").strip().splitlines()[0]))
                except Exception:
                    util = 0
                if util >= 25:
                    print(f"[BSAI-LLM-Strata] 跳过回填缓存：显卡利用率 {util}%（有人在渲染，不抢 G 盘）")
                    return
                total = 0
                got = 0
                t0 = time.time()
                for p in paths:
                    try:
                        total += os.path.getsize(p)
                    except OSError:
                        pass
                for p in paths:
                    try:
                        with open(p, "rb", buffering=0) as fh:
                            while True:
                                buf = fh.read(8 << 20)
                                if not buf:
                                    break
                                got += len(buf)
                    except OSError:
                        continue
                print(f"[BSAI-LLM-Strata] 回填缓存完成：{got / (1 << 30):.2f} GiB / {time.time() - t0:.1f}s"
                      f"（下次切回本档 moe-cache 直接走内存）")
            except Exception as e:
                print(f"[BSAI-LLM-Strata] 回填缓存异常（忽略）: {e}")

        th = _th.Thread(target=_worker, name="seppia-keepwarm", daemon=True)
        th.start()
        cls._keepwarm_th = th
        return th

    @classmethod
    def _prefetch_stop_wait(cls):
        if cls._prefetch_stop is not None:
            cls._prefetch_stop.set()
        th = cls._prefetch_th
        if th is not None and th.is_alive():
            th.join(timeout=2.0)

    @classmethod
    def _wait_gpu_free(cls, want_mib=None, timeout=240.0):
        """等显存真的回收再加载；等不到就明确说不够。

        两个坑合并在这里：
        1. WDDM 下进程被杀之后显存是异步释放的（可能几分钟）：上一档引擎刚退出就
           起 seppia，它会按「只剩 1 GB 空闲」去规划专家槽，最后走到
           `memory admission denied` 直接退出。
        2. ComfyUI 正在渲染时也占着几 GB：这时硬起 seppia 会把对面顶掉。
           两件事都只该给一句人话，而不是让引擎崩在日志里。
        """
        want = int(want_mib or os.environ.get("BSAI_SEPPIA_MIN_FREE_MIB", "20000") or 20000)
        deadline = time.time() + timeout
        t0 = time.time()
        last = None
        next_note = 10.0
        while True:
            free = cls._gpu_free_mib()
            if free is None:
                return None
            last = free
            if free >= want:
                return free
            elapsed = time.time() - t0
            if time.time() >= deadline:
                return last
            # 等的这段时间正好给预热用：报进度，别让用户看着页面干等
            if elapsed >= next_note:
                pct, st, gb = cls.prefetch_progress()
                print(f"[BSAI-LLM-Strata] 等显存回收 {int(elapsed)}s/{int(timeout)}s"
                      f"（现空闲 {free} MiB / 需要 {want} MiB）；预热 {gb:.1f} GiB"
                      f"（{pct * 100:.0f}% {st}）")
                next_note += 15.0
            time.sleep(2.0)

    @classmethod
    def ensure_running(cls, ctx=None, wait_timeout=1800):
        exe = cls.engine_exe()
        gguf = cls.main_gguf()
        if not exe:
            return False, f"seppia 引擎缺失：{cls.engines_dir()}\\seppia-<ver>\\seppia.exe"
        if not gguf:
            return False, f"没找到 Qwen4 GGUF 主分片：{cls.model_dir()}"

        if cls.health(timeout=1.2).get("ok"):
            ids = ",".join(cls.models()) or "no ids"
            print(f"[BSAI-LLM-Strata] Seppia 已在 {SEPPIA_PORT} 上运行（{ids}），复用")
            cls._ensure_proxy()
            return True, f"seppia already running @{SEPPIA_PORT}"

        cls._last_error = ""
        cls._model_ids = []
        cwd = os.path.dirname(exe)
        with cls._lock:
            cls._kill_ports()
            log_dir = os.path.join(_PLUGIN_DIR, "_logs")
            try:
                os.makedirs(log_dir, exist_ok=True)
            except OSError:
                log_dir = _PLUGIN_DIR
            cls._active_quant = cls.quant_label(gguf) or "qwen4"
            cls._log_path = os.path.join(log_dir, f"seppia-{cls._active_quant.lower()}.log")

        ok = False
        detail = ""
        want = int(os.environ.get("BSAI_SEPPIA_MIN_FREE_MIB", "20000") or 20000)
        min_start = int(SEPPIA_MIN_START_MIB)
        # 只有「真要等显存回收」时才预热：这段时间本来就没活干。
        # 显存一次到位（不用等）就不预热——否则只是和引擎抢同一条 USB 链路。
        free_now = cls._gpu_free_mib()
        if free_now is not None and free_now < want:
            cls.prefetch(gguf)
        for attempt in (1, 2):
            wait_s = SEPPIA_WAIT_FREE_S if attempt == 1 else SEPPIA_WAIT_FREE_MAX_S
            free = cls._wait_gpu_free(timeout=wait_s)
            budget_mib = None
            if free is not None and free < want:
                if free < min_start:
                    cls._prefetch_stop_wait()
                    return False, (f"显存不够：当前只有 {free} MiB 空闲，Seppia 至少要 {min_start} MiB 才能起。"
                                   f"先停掉正在渲染的 ComfyUI 或其它引擎，再切这一档。")
                # 不再空等到 240s 再报错：按现场真实空闲算预算直接起，
                # 少驻留几层专家总比「5 分钟什么都没发生」强。
                budget_mib = free - int(os.environ.get("BSAI_SEPPIA_VRAM_RESERVE_MIB", "2048") or 2048)
                print(f"[BSAI-LLM-Strata] 显存没回收到 {want} MiB（现 {free} MiB），"
                      f"不等了：按现场空闲降预算直接起（--vram-budget {max(0, budget_mib) // 1024}gb）")
            args = cls.build_argv(ctx=ctx, vram_budget_mib=budget_mib)
            # 起引擎前收掉预热线程：能藏的已经藏进页面缓存了，剩下交给引擎自己读，
            # 两边同时读同一条 USB 链路只会互相拖慢（且会多占 21 GiB 页面缓存）。
            pct, _st, gb = cls.prefetch_progress()
            if cls._prefetch_th is not None and cls._prefetch_th.is_alive():
                cls._prefetch_stop_wait()
                print(f"[BSAI-LLM-Strata] 预热收线：已读 {gb:.1f} GiB（{pct * 100:.0f}%），"
                      f"这部分 moe-cache 阶段直接走内存")
            with cls._lock:
                print(f"[BSAI-LLM-Strata] Seppia 启动（第 {attempt} 次）: {' '.join(args)}")
                print(f"[BSAI-LLM-Strata] Seppia 日志: {cls._log_path}")
                env = os.environ.copy()
                env["BSAI_SEPPIA_ENGINE_PORT"] = str(SEPPIA_PORT)
                if SEPPIA_CACHE_ROOT:
                    kv_dir = os.path.join(SEPPIA_CACHE_ROOT, "kv")
                    try:
                        os.makedirs(kv_dir, exist_ok=True)
                        os.makedirs(os.path.join(SEPPIA_CACHE_ROOT, "qcache"), exist_ok=True)
                        env["SEPPIA_KV_DISK_DIR"] = kv_dir
                    except OSError as e:
                        print(f"[BSAI-LLM-Strata] Seppia 缓存目录不可写，回落默认：{e}")
                try:
                    logf = open(cls._log_path, "ab", buffering=0)
                    logf.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n".encode("utf-8"))
                    cls._proc = subprocess.Popen(
                        args, cwd=cwd, stdout=logf, stderr=logf, stdin=subprocess.DEVNULL,
                        env=env,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except Exception as e:
                    cls._last_error = f"seppia 进程拉不起来：{e}"
                    return False, cls._last_error

            deadline = time.time() + wait_timeout
            while time.time() < deadline:
                if cls._proc is not None and cls._proc.poll() is not None:
                    cls._last_error = cls._tail_log(16)
                    detail = f"seppia 启动后立即退出：{cls._last_error[:500]}"
                    break
                if cls.health(timeout=2.0).get("ok"):
                    ok = True
                    break
                time.sleep(3)
            if ok:
                break
            if not detail:
                cls._last_error = cls._tail_log(16)
                detail = f"seppia {wait_timeout}s 内未就绪：{cls._last_error[:500]}"
            # 显存没回收干净会以「memory admission denied / insufficient VRAM」收场：
            # 停掉残骸、等回收、再来一次，这正是这台机器上最常见的失败形态。
            retryable = ("memory admission denied" in cls._last_error
                         or "insufficient VRAM" in cls._last_error)
            if attempt == 1 and retryable:
                print("[BSAI-LLM-Strata] 显存准入被拒，等回收后重试一次…")
                try:
                    cls._proc.terminate()
                except Exception:
                    pass
                cls._kill_ports()
                time.sleep(5)
                detail = ""
                continue
            break

        if not ok:
            return False, detail or cls._last_error or "seppia 未就绪"
        cls.models()
        cls._ensure_proxy()
        # 就绪后趁没人渲染，把主分片回填页面缓存 → 下次切回来 moe-cache 直接走内存
        if SEPPIA_KEEPWARM:
            cls.keepwarm(gguf)
        return True, (f"seppia 就绪 @{SEPPIA_PORT}"
                      f"（quant={cls._active_quant}, kv={SEPPIA_KV_QUANT},"
                      f" drafter={cls.drafter_label()}）")

    @classmethod
    def stop(cls):
        cls._prefetch_stop_wait()
        proc, cls._proc = cls._proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(20)
                except Exception:
                    pass
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=15)
                except Exception:
                    pass
        proxy, cls._proxy_proc = cls._proxy_proc, None
        if proxy is not None and proxy.poll() is None:
            try:
                proxy.terminate()
                proxy.wait(8)
            except Exception:
                pass
        cls._kill_ports()
        cls._model_ids = []
        return {"ok": True}

    # ---------- HTTP call ----------
    @staticmethod
    def chat(messages, model=None, max_tokens=4096, temperature=0.7, timeout=1800,
             enable_thinking=False):
        if not model:
            mids = SeppiaManager.models()
            model = mids[0] if mids else SEPPIA_DEFAULT_ALIAS
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if not enable_thinking:
            # Qwen4 默认思考模式：工作流里要的是直接答案，关掉能省掉几千个思考 token
            payload["reasoning_effort"] = "off"
        body = json.dumps(payload).encode("utf-8")
        status, raw = _blocking_post_json(SEPPIA_ENGINE_URL + "/chat/completions", body,
                                          timeout=timeout)
        if status >= 400 and not enable_thinking and "reasoning_effort" in raw:
            payload.pop("reasoning_effort", None)
            status, raw = _blocking_post_json(SEPPIA_ENGINE_URL + "/chat/completions",
                                              json.dumps(payload).encode("utf-8"),
                                              timeout=timeout)
        if status >= 400:
            raise RuntimeError(f"Seppia HTTP {status}: {raw[:300]}")
        return json.loads(raw)


# ---------------------------------------------------------------------------
# 公共卸载：停掉所有在运行的本地 HTTP LLM 引擎 + 清 ComfyUI 缓存
# 供各提示词增强节点 / 电影工厂在推理输出后、进入渲染前统一调用。
# ---------------------------------------------------------------------------
def _stop_port_orphan(port, timeout=15.0):
    """按监听端口兜底 taskkill 占用进程及其整棵子进程树。

    Manager.stop() 对外部 adopted（非本进程拉起）的实例只释放引用、不杀进程；
    残留实例仍占着端口和显存/内存，这里按 netstat 监听端口补齐兜底。
    """
    if not port:
        return False
    try:
        net = subprocess.run(["netstat", "-ano", "-p", "TCP"],
                             capture_output=True, timeout=timeout)
        text = net.stdout.decode("utf-8", "replace") if net.stdout else ""
        killed = False
        for line in text.splitlines():
            if f":{port}" in line and "LISTENING" in line.upper():
                pid = line.split()[-1]
                if pid.isdigit():
                    subprocess.run(["taskkill", "/F", "/T", "/PID", pid],
                                   capture_output=True, timeout=timeout)
                    killed = True
        return killed
    except Exception:
        return False


# 工作台页面就长在这些端口上（8089 = Glimmer 的 serve/server.py，它同时 serve BSAI Workbench）：
# 杀掉进程 = 把用户界面一起杀掉，而且 model manager 会立刻重拉 —— 显存一秒没还。
_UI_HOST_PORTS = {GLIMMER_PORT}


def _http_unload(base_url, timeout=8.0):
    """只交还模型/显存、保留 HTTP 服务与页面（strata server.py 的 POST /unload）。

    成功返回 True；服务不支持 /unload（llama-server 等）时返回 False，调用方再走停进程。
    """
    import json as _json
    from urllib.request import Request as _Request, urlopen as _urlopen
    try:
        req = _Request(str(base_url).rstrip("/") + "/unload",
                       data=_json.dumps({}).encode(),
                       headers={"Content-Type": "application/json"},
                       method="POST")
        with _urlopen(req, timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False


def stop_all_running_engines(except_label=None, release_cache=True, verbose=True):
    """停掉所有当前在运行的 BSAI 本地 HTTP LLM 引擎，并可选回收显存/内存。

    流程：① 遍历 8 个 Manager，health 命中即 ``stop()``（终止本进程拉起的
    引擎整棵进程树）；② 按监听端口 taskkill 兜底孤儿残留；③ ``release_cache``
    为真时再 ``gc.collect()`` + ``torch.cuda.empty_cache()`` + ComfyUI 软缓存回收。

    参数：
      except_label: 需要跳过的引擎标签前缀（当前正在激活的后端），大小写不敏感。
      release_cache: 是否在停引擎后清 ComfyUI 进程内缓存与 CUDA 缓存。
      verbose: 是否打印卸载日志。

    返回：被停止/清理的引擎标签列表。
    """
    except_label = str(except_label or "").lower()
    # (标签, Manager 类, 兜底端口常量)
    targets = [
        ("BSAI Basalt", getattr(sys.modules[__name__], "BasaltManager", None), BASALT_PORT),
        ("BSAI Seppia", getattr(sys.modules[__name__], "SeppiaManager", None), SEPPIA_PORT),
        ("BSAI Strata Qwen4", getattr(sys.modules[__name__], "StrataQ4Manager", None), QWEN4S_PORT),
        ("BSAI Strata", StrataManager, DEFAULT_STRATA_PORT),
        ("BSAI NInfer", NInferManager, NINFER_PORT),
        ("BSAI Nemotron", NemotronManager, NEMOTRON_PORT),
        ("BSAI Flint", FlintManager, FLINT_PORT),
        ("BSAI DeepSeek", DeepSeekManager, DEEPSEEK_PORT),
        ("BSAI Glimmer", getattr(sys.modules[__name__], "GlimmerManager", None), GLIMMER_PORT),
        ("BSAI Hy4", getattr(sys.modules[__name__], "Hy4Manager", None), HY4_PORT),
        ("BSAI NemoChonk", getattr(sys.modules[__name__], "NemoChonkManager", None), NEMOCHONK_PORT),
        ("BSAI Qwen4", getattr(sys.modules[__name__], "Qwen4Manager", None), QWEN4_PORT),
    ]
    stopped = []
    for label, mgr, fallback_port in targets:
        if mgr is None:
            continue
        if except_label and label.lower().startswith(except_label):
            continue
        port = fallback_port
        try:
            h = mgr.health(timeout=0.6)
            if isinstance(h, dict) and not h.get("ok"):
                continue
            try:
                port = _urlparse(mgr.base_url()).port or fallback_port
            except Exception:
                port = fallback_port
            # 先试「只卸模型、留服务」：8089 上同时还挂着 BSAI Workbench 页面。
            if _http_unload(mgr.base_url()):
                stopped.append(label + " (model)")
                if verbose:
                    print(f"[BSAI-LLM-Strata] Unloaded {label} model (VRAM freed, service kept).")
                continue
            mgr.stop()
            stopped.append(label)
            if verbose:
                print(f"[BSAI-LLM-Strata] Auto-unloaded {label} engine (VRAM/RAM freed).")
        except Exception:
            # health/stop 抛异常视为引擎未运行，跳过；不阻断后续清理。
            pass
        try:
            if port in _UI_HOST_PORTS:
                # 工作台页面宿主：只卸模型，绝不 taskkill（见 _UI_HOST_PORTS）
                continue
            if _stop_port_orphan(port) and verbose:
                print(f"[BSAI-LLM-Strata] Killed orphan engine on port {port}.")
        except Exception:
            pass

    if release_cache:
        try:
            import gc as _gc
            _gc.collect()
        except Exception:
            pass
        try:
            import torch as _torch
            if _torch.cuda.is_available():
                _torch.cuda.empty_cache()
        except Exception:
            pass
        try:
            import comfy.model_management as _mm
            if hasattr(_mm, "soft_empty_cache"):
                _mm.soft_empty_cache()
        except Exception:
            pass
    return stopped


__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "StrataManager",
           "NInferManager", "NemotronManager", "FlintManager", "DeepSeekManager",
           "StrataQ4Manager", "BasaltManager", "GlimmerManager",
           "Hy4Manager", "NemoChonkManager",
           "setup_web_routes", "stop_all_running_engines",
           "DEFAULT_STRATA_BASE_URL", "DEFAULT_STRATA_MODEL", "NINFER_BASE_URL",
           "NINFER_PORT", "NEMOTRON_BASE_URL", "NEMOTRON_PORT",
           "DEEPSEEK_BASE_URL", "DEEPSEEK_PORT", "GLIMMER_BASE_URL", "GLIMMER_PORT",
           "HY4_BASE_URL", "HY4_PORT", "NEMOCHONK_BASE_URL", "NEMOCHONK_PORT"]
