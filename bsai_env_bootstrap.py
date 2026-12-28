"""BSAI-LLM-Strata 跨机自适应环境引导（插件内置，随 ComfyUI 启动自动跑一次）。

为什么需要它：插件目录搬到任何一台电脑上，代码是齐的，但“跟本机硬件绑定”的那几样东西不齐，
而且这些都不能进仓库（体积 + 每个机器都不一样）：

  1. control 包体 `Strata-<app>`（200 MB+，.gitignore 里只留了占位 .gitignore）；
  2. 引擎（主引擎 / q4_lite / glimmer / nemochonk / dsv41，单个 400~900 MB）。同一个版本上游
     会发 cuda13 / cuda12 / halo(Intel) / rx6000~rx9070(AMD) / rdna / port / mac 多个变体，
     装错变体 = 起不来（算力不在 archs 里，或驱动低于 min_driver）；
  3. run config 里跟显存/内存走的数值：引擎目录名、lib_dirs、--max-context、--kv-resident、
     --vram-reserve-mib、--resident-budget-gib、gpu 序号、port；
  4. 端口 8080/8083/8086/8089 在本机被别的进程先占了。

本模块只做“把本机该有的东西自动摆对”，不重写用户调好的采样参数：

  探测本机（平台 / 显卡厂商 / 算力 sm / 驱动 / 显存 / 内存）
    → 从上游 feed 里按“平台+厂商+算力∩archs+驱动≥min_driver”挑唯一正确变体（挑不到会写明原因）
    → 缺就装（sha256 校验，走 gh-proxy/ghfast/直连镜像回退）
    → 就地修 run config：引擎绑定 / 缺的 lib_dirs / 跑不动的显存参数 / 端口
    → 写 _logs/env_bootstrap.json，并留一行日志。

幂等：全部就绪时只写一行“已就绪”，不改任何现有文件、不下载、不启动服务。

边界（用户约束，硬性）：
  * 只改插件自己目录内的文件（engines/、Strata-*/、Strata\\*.json、根目录 strata-*-run-*.json）；
  * 不碰启动器（.bat/.cmd/.ps1）、不写环境变量、不动 ComfyUI 主程序；
  * 不自动升级已能跑的档（`--upgrade` 才升），不自动下载模型权重，不启停任何服务；
  * 模型权重永远不落 C 盘这条约束由 strata_manager 的目录联接负责，这里只报告缺什么。

用法（插件根，用整合包 python）：
  python bsai_env_bootstrap.py plan                # 只算要做哪些事，不下载不写盘
  python bsai_env_bootstrap.py apply               # 缺什么补什么 + 修 config + 写报告
  python bsai_env_bootstrap.py apply --no-download # 离线：只做本地修复
  python bsai_env_bootstrap.py report              # 看上次报告
也可以在 ComfyUI 里什么都不用做：__init__.py 启动 8 秒后会后台跑一次 apply。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform as _platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent           # 插件根
TOOLS = ROOT / "tools"
LOGS = ROOT / "_logs"
PROFILE_FILE = LOGS / "env_profile.json"
REPORT_FILE = LOGS / "env_bootstrap.json"
HEAL_LOG = LOGS / "env_bootstrap.log"

ENV_HEAL = "BSAI_STRATA_AUTOHEAL"                # 0 / off = 不在启动时自动跑
ENV_DL = "BSAI_STRATA_AUTOHEAL_DOWNLOAD"         # 0 / off = 只修本地，不下载
ENV_INTERVAL = "BSAI_STRATA_AUTOHEAL_INTERVAL_H" # 两次自动跑的最小间隔（小时，默认 6）

# 档位 → 引擎组件 id（engine-component.json 里的 id）
SHAPE_IDS = {
    "main": "strata-engine",
    "q4_lite": "strata-q4-lite",
    "glimmer": "strata-glimmer",
    "nemochonk": "strata-nemochonk",
    "dsv41": "strata-dsv41",
}
SHAPE_EXE = {
    "main": "strata.exe",
    "q4_lite": "strata.exe",
    "glimmer": "strata-glimmer.exe",
    "nemochonk": "strata-nemochonk.exe",
    "dsv41": "strata.exe",
}
# 同版本里变体的优先次序（越大越优先）。cuda13 → cuda12 → 厂商专用 → 通用 port。
VAR_RANK = {
    "cuda13": 90, "cuda12": 80, "cuda11": 70,
    "rx9070": 68, "rx7900": 67, "rx6000": 66, "rdna3": 65, "rdna2": 64, "strix": 63,
    "halo": 60, "sycl": 60, "metal": 55, "port": 20,
}
OUR_EXE_MARKS = ("strata", "llama", "basalt", "nemotron", "stratum", "qwen")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def log(msg: str, echo: bool = True) -> None:
    if echo:
        try:
            print(f"[env-bootstrap] {msg}", flush=True)
        except Exception:                 # noqa: BLE001  无控制台（pythonw）时忽略
            pass
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        with open(HEAL_LOG, "a", encoding="utf-8") as f:
            f.write(f"{_now()} {msg}\n")
    except OSError:
        pass


def _sync():
    """复用 tools/upstream_sync.py 的下载/解包/盘点（不复制那套镜像回退逻辑）。"""
    path = TOOLS / "upstream_sync.py"
    spec = importlib.util.spec_from_file_location("bsai_upstream_sync", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("bsai_upstream_sync", mod)
    spec.loader.exec_module(mod)
    return mod


def _run(cmd: list[str], timeout: int = 25) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as e:                # noqa: BLE001
        return 120, str(e)


# ------------------------------------------------------------------------------------- 探测本机硬件
def _platform_tag() -> str:
    m = (_platform.machine() or "").lower()
    if sys.platform.startswith("win"):
        return "windows-x86_64"
    if sys.platform == "darwin":
        return "macos-arm64" if ("arm" in m or "aarch64" in m) else "macos-x86_64"
    if "arm" in m or "aarch64" in m:
        return "linux-aarch64"
    return "linux-x86_64"


def _nvidia() -> list[dict]:
    rc, out = _run(["nvidia-smi", "--query-gpu=name,compute_cap,driver_version,memory.total",
                    "--format=csv,noheader"], timeout=20)
    if rc != 0:
        return []
    gpus = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        cc = re.sub(r"[^0-9]", "", parts[1])          # "8.9" → "89"
        try:
            vram = int(float(re.sub(r"[^0-9.]", "", parts[3]) or 0))
        except ValueError:
            vram = 0
        gpus.append({"name": parts[0], "sm": f"sm_{cc}" if cc else "",
                     "driver": parts[2], "vram_mb": vram})
    return gpus


def _gpu_vendor(gpus: list[dict]) -> str:
    if gpus:
        return "nvidia"
    names = ""
    if sys.platform.startswith("win"):
        rc, out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"],
                       timeout=30)
        names = out if rc == 0 else ""
    else:
        rc, out = _run(["lspci"], timeout=20)
        names = out if rc == 0 else ""
    low = names.lower()
    if "nvidia" in low or "geforce" in low or "rtx" in low or "quadro" in low:
        return "nvidia"
    if "amd" in low or "radeon" in low or "rx " in low:
        return "amd"
    if "intel" in low or "arc" in low or "iris" in low:
        return "intel"
    if sys.platform == "darwin":
        return "apple"
    return "unknown"


def _ram_gb() -> float:
    try:
        if sys.platform.startswith("win"):
            import ctypes

            class _mem(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            st = _mem()
            st.dwLength = ctypes.sizeof(_mem)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
            return round(st.ullTotalPhys / (1024 ** 3), 1)
        pages = os.sysconf("SC_PHYS_PAGES")
        size = os.sysconf("SC_PAGE_SIZE")
        return round(pages * size / (1024 ** 3), 1)
    except Exception:                     # noqa: BLE001
        return 0.0


def probe(force: bool = False) -> dict:
    """本机硬件指纹。同一进程内缓存；落盘到 _logs/env_profile.json 便于跨机对照。"""
    if not force:
        cached = getattr(probe, "_cache", None)
        if cached:
            return cached
    gpus = _nvidia()
    sm = [g["sm"] for g in gpus if g.get("sm")]
    drv_raw = gpus[0].get("driver", "") if gpus else ""
    env = {
        "probed_at": _now(),
        "host": _platform.node(),
        "platform": _platform_tag(),
        "os": f"{_platform.system()} {_platform.release()}",
        "python": sys.version.split()[0],
        "vendor": _gpu_vendor(gpus),
        "gpus": gpus,
        "gpu_names": [g["name"] for g in gpus],
        "sm": sorted({s.lower() for s in sm}),
        "driver_raw": drv_raw,
        "driver": _ver(drv_raw),
        "vram_mb": [g["vram_mb"] for g in gpus],
        "ram_gb": _ram_gb(),
        "cpu_count": os.cpu_count() or 0,
    }
    probe._cache = env                     # type: ignore[attr-defined]
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        PROFILE_FILE.write_text(json.dumps(env, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return env


def _ver(text: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", str(text))[:4]) if text else ()


# --------------------------------------------------------------------------------- 从 feed 挑变体
def _pkgs(feed: dict, section: str, shape: str | None = None) -> list[dict]:
    pkgs = ((feed.get(section) or {}).get("packages")) or []
    return [p for p in pkgs if not shape or p.get("shape") == shape]


def _arch_set(pkg: dict) -> set:
    raw = pkg.get("archs") or []
    if isinstance(raw, str):
        raw = [raw]
    return {str(x).strip().lower() for x in raw if x}


def _driver_floor(pkg: dict) -> tuple:
    md = pkg.get("min_driver")
    val = md.get("nvidia") if isinstance(md, dict) else md
    return _ver(str(val)) if val else ()


def variant_fits(pkg: dict, env: dict) -> tuple[bool, str]:
    """这个包在本机能不能跑：平台、厂商、算力、驱动四道。"""
    if str(pkg.get("platform") or "") != env["platform"]:
        return False, f"平台 {pkg.get('platform')} ≠ 本机 {env['platform']}"
    var = str(pkg.get("variant") or "").lower()
    backend = str(pkg.get("backend") or "").lower()
    vendor = env["vendor"]
    if backend == "cuda" or var.startswith("cuda"):
        if vendor != "nvidia":
            return False, f"{var or backend} 需要 NVIDIA，本机是 {vendor}"
    elif var.startswith(("rx", "rdna")) or var == "strix" or backend in ("rocm", "hip"):
        if vendor not in ("amd", "unknown"):
            return False, f"{var} 需要 AMD，本机是 {vendor}"
    elif backend == "sycl" or var in ("halo", "sycl"):
        if vendor not in ("intel", "unknown"):
            return False, f"{var or backend} 需要 Intel Arc，本机是 {vendor}"
    archs = _arch_set(pkg)
    if archs and env["sm"]:
        if not (archs & set(env["sm"])):
            return False, f"算力 {sorted(env['sm'])} 不在 archs {sorted(archs)}"
    floor = _driver_floor(pkg)
    if floor and env["driver"] and env["driver"] < floor:
        return False, f"驱动 {env['driver_raw']} < 要求 {'.'.join(map(str, floor))}"
    return True, "ok"


def _pkg_label(pkg: dict) -> str:
    """变体标签：Windows 上 AMD/Intel 的变体名是空的，真正区分的是 backend（hip / sycl）。"""
    var = str(pkg.get("variant") or "")
    backend = str(pkg.get("backend") or "")
    return f"{var or backend or '默认'} v{pkg.get('version')}"


def choose_package(feed: dict, section: str, shape: str | None, env: dict) -> tuple[dict | None, str]:
    """返回 (包, 说明)。挑不到时说明里写清每个同平台候选被拒的原因（驱动/算力/厂商）。"""
    best, best_key = None, None
    same_platform, other_platform = [], []
    for p in _pkgs(feed, section, shape):
        if str(p.get("platform") or "") != env["platform"]:
            other_platform.append(p)
            continue
        same_platform.append(p)
        ok, _why = variant_fits(p, env)
        if not ok:
            continue
        var = str(p.get("variant") or "").lower()
        key = (_ver(p.get("version")), VAR_RANK.get(var, 0),
               1 if (_arch_set(p) & set(env["sm"])) else 0)
        if best_key is None or key > best_key:
            best, best_key = p, key
    if best:
        return best, _pkg_label(best)
    if not same_platform:
        plats = sorted({str(p.get("platform")) for p in other_platform})
        return None, f"feed 里没有 {env['platform']} 的包（只有 {', '.join(plats) or '空'}）"
    reasons = []
    for p in same_platform:
        ok, why = variant_fits(p, env)
        if not ok:
            reasons.append(f"{_pkg_label(p)}：{why}")
    return None, "；".join(reasons) or "同平台包都不适用"


# ------------------------------------------------------------------------------------- 安装
def engine_root(shape: str) -> Path:
    if shape == "main":
        return ROOT / "engines" / "engine"
    if shape == "dsv41":                  # DeepSeek 引擎按上游约定跟 control 放一起
        return ROOT / "Strata" / "engine-dsv41"
    return ROOT / "engines" / "shapes" / shape / "engine"


#: 0.2.39 起 DeepSeek 并到共享引擎线，包放在 shape_engines[shape=dsv41]（0.1.91→0.1.94）；
#: 顶层 dsv41 只剩 0.1.59 的冻结老包。先认 shape，再退回老段（见 ensure_engine 的 fallback）。
SECTION_OF = {"main": "engine", "dsv41": "shape_engines"}


def section_for(shape: str) -> str:
    return SECTION_OF.get(shape, "shape_engines")


def shape_filter(shape: str) -> str | None:
    """main 走 engine 段不分形状；其余（含 dsv41）按 shape 字段筛。"""
    return None if shape == "main" else shape


def choose_engine_package(feed: dict, shape: str, env: dict) -> tuple[dict | None, str]:
    """按形状挑引擎包；dsv41 优先 shape_engines，实在没有才退回顶层 dsv41 老段。"""
    pkg, why = choose_package(feed, section_for(shape), shape_filter(shape), env)
    if pkg or shape != "dsv41":
        return pkg, why
    legacy, why_legacy = choose_package(feed, "dsv41", None, env)
    return legacy, why_legacy if legacy else why + f"；顶层 dsv41 段也挑不到（{why_legacy}）"


def engine_dir_for(pkg: dict, shape: str) -> Path:
    ver = pkg.get("version")
    plat = pkg.get("platform")
    backend = pkg.get("backend") or "cuda"
    var = pkg.get("variant") or backend      # AMD/Intel 的变体名为空，用 backend 区分（hip / sycl）
    return engine_root(shape) / f"{ver}-{plat}-{backend}-{var}"


def _installed(shape: str, sync=None) -> list[dict]:
    sync = sync or _sync()
    out = []
    for e in sync.engine_inventory():
        if (e.get("id") or "") == SHAPE_IDS.get(shape):
            out.append(e)
    return out


def _engine_fits(engine: dict, env: dict) -> tuple[bool, str]:
    """已装引擎是否适配本机（读 engine-component.json 的 archs / min_driver）。"""
    comp = engine["path"] / "engine-component.json"
    try:
        meta = json.loads(comp.read_text(encoding="utf-8-sig"))
    except Exception:                     # noqa: BLE001
        return False, "engine-component.json 读不到"
    archs = {str(a).lower() for a in (meta.get("archs") or [])}
    if archs and env["sm"] and not (archs & set(env["sm"])):
        return False, f"archs {sorted(archs)} 不含本机 {sorted(env['sm'])}"
    floor = _ver(str((meta.get("min_driver") or {}).get("nvidia") or ""))
    if floor and env["driver"] and env["driver"] < floor:
        return False, f"min_driver {'.'.join(map(str, floor))} > 本机驱动 {env['driver_raw']}"
    return True, "ok"


def ensure_engine(shape: str, feed: dict, env: dict, allow_download: bool,
                  upgrade: bool = False, sync=None) -> dict:
    """该档引擎在本机是否可用；不可用且允许下载时按变体装。返回动作字典。"""
    sync = sync or _sync()
    have = _installed(shape, sync)
    fits = [e for e in have if _engine_fits(e, env)[0]]
    if fits:
        newest = max(fits, key=lambda e: _ver(e.get("version")))
        tag = f"{shape} 引擎 {newest['version']}（{newest['path'].name}）"
        if not upgrade:
            return {"shape": shape, "action": "ok", "detail": tag, "path": str(newest["path"])}
        pkg, why = choose_engine_package(feed, shape, env)
        if pkg and _ver(pkg.get("version")) <= _ver(newest.get("version")):
            return {"shape": shape, "action": "ok", "detail": tag + " 已是 feed 最新", "path": str(newest["path"])}
    pkg, why = choose_engine_package(feed, shape, env)
    if not pkg:
        return {"shape": shape, "action": "no-package", "detail": f"{shape}: {why}"}
    dest = engine_dir_for(pkg, shape)
    size_mb = round((pkg.get("size") or 0) / 1e6)
    if (dest / "engine-component.json").is_file():
        ok, why2 = _engine_fits({"path": dest}, env)
        if ok:
            return {"shape": shape, "action": "ok", "detail": f"{shape} 引擎 {pkg.get('version')} 已在（{dest.name}）",
                    "path": str(dest)}
        # 同变体同版本但适配不了：不该发生，交给下载覆盖
        why = f"已装 {dest.name} 但 {why2}；将重装"
    if have:
        miss = "; ".join(f"{e['path'].name}:{_engine_fits(e, env)[1]}" for e in have)
        why = f"已装引擎都不适配本机（{miss}）；改用 {_pkg_label(pkg)}"
    label = _pkg_label(pkg)
    detail = f"{shape} 引擎 {label}（{size_mb} MB）→ {dest.name}"
    if why and why != label and not why.startswith("已装"):
        detail += f"（{why}）"
    act = {"shape": shape, "action": "install", "pkg": pkg, "path": str(dest),
           "detail": detail, "size_mb": size_mb}
    if not allow_download:
        act["action"] = "would-install"
        act.pop("pkg", None)
    return act


def _pkg_version(pkg: dict) -> str:
    """feed 里 control 包没有 version 字段，版本只写在资产名里（strata-control-0.1.93-windows-x86_64.zip）。"""
    v = str(pkg.get("version") or "")
    if v:
        return v
    m = re.search(r"-(\d+\.\d+\.\d+)-", str(pkg.get("url") or ""))
    return m.group(1) if m else ""


def ensure_control(feed: dict, env: dict, allow_download: bool, sync=None) -> dict:
    sync = sync or _sync()
    best_ctrl = max((c for c in sync.controls()), key=lambda c: c["key"], default=None)
    pkg, why = choose_package(feed, "control", None, env)
    if pkg:
        ver = _pkg_version(pkg)
        dest = ROOT / f"Strata-{ver}"
        if (dest / "serve" / "server.py").is_file():
            return {"action": "ok", "detail": f"control {ver} 已在（{dest.name}）", "path": str(dest)}
        if best_ctrl and _ver(ver) <= _ver(best_ctrl.get("version")):
            return {"action": "ok", "detail": f"control 已有 {best_ctrl['dir']}（feed {ver} 不更新）",
                    "path": str(best_ctrl["path"])}
        act = {"action": "install", "pkg": pkg, "path": str(dest),
               "detail": f"control {ver}（{round((pkg.get('size') or 0) / 1e6)} MB）→ {dest.name}"}
        if not allow_download:
            act["action"] = "would-install"
            act.pop("pkg", None)
        return act
    if best_ctrl:
        return {"action": "ok", "detail": f"control 已有 {best_ctrl['dir']}", "path": str(best_ctrl["path"])}
    return {"action": "no-package", "detail": f"control: {why}"}


def install_package(act: dict, feed: dict, sync=None) -> str:
    """执行 install：下载 → sha256 校验 → 解包。返回一行结果。"""
    sync = sync or _sync()
    pkg = act["pkg"]
    url = sync.pkg_url(feed, pkg)
    cache = TOOLS / ".cache" / "downloads"
    cache.mkdir(parents=True, exist_ok=True)
    arc = sync.download(url, cache / Path(url).name, pkg.get("sha256"), pkg.get("size"))
    dest = Path(act["path"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    sync.unpack(arc, dest)
    return f"已装 {act['detail']}"


# --------------------------------------------------------------------------------- run config 修复
def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write_json(path: Path, data: dict) -> None:
    """先写临时文件再 os.replace：引擎正在读配置时也不会读到半截 JSON。"""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(path))


def _cfg_shape(path: Path) -> str:
    low = path.name.lower()
    if "glimmer" in low:
        return "glimmer"
    if "nemochonk" in low:
        return "nemochonk"
    if "q4" in low:
        return "q4_lite"
    if "deepseek" in low or "dsv41" in low:
        return "dsv41"
    return "main"


def _config_files() -> list[Path]:
    out = []
    strata = ROOT / "Strata"
    if strata.is_dir():
        out += [p for p in sorted(strata.glob("strata-*.json")) if ".bak" not in p.name]
    out += [p for p in sorted(ROOT.glob("strata-*-run-*.json")) if ".bak" not in p.name]
    return out


def _split_args(args) -> list[str]:
    if isinstance(args, str):
        return [a for a in args.split("|") if a != ""]
    if isinstance(args, list):
        return [str(a) for a in args]
    return []


def _arg_index(argv: list[str], flag: str) -> int:
    for i, a in enumerate(argv):
        if a == flag:
            return i
    return -1


def _arg_num(argv: list[str], flag: str):
    i = _arg_index(argv, flag)
    if i < 0 or i + 1 >= len(argv):
        return None
    try:
        return int(float(argv[i + 1]))
    except ValueError:
        return None


def _set_arg(argv: list[str], flag: str, value: int) -> bool:
    i = _arg_index(argv, flag)
    if i < 0 or i + 1 >= len(argv):
        return False
    if str(argv[i + 1]) == str(value):
        return False
    argv[i + 1] = str(value)
    return True


def _rel(base: Path, target: Path) -> str:
    """config 里一律用相对插件根的路径（换机不用改），分隔符用本机 os.sep。"""
    rel = os.path.relpath(str(target), str(base))
    return rel.replace("/", os.sep).replace("\\", os.sep)


MEM_RULES = (
    # (flag, 条件函数(env,vram_gb,ram_gb,value) → 新值 or None, 理由)
    ("--resident-budget-gib",
     lambda env, v, r, x: max(6, int(r * 0.75)) if (r and x > r - 6) else None,
     "驻留预算超过本机内存"),
    ("--vram-reserve-mib",
     lambda env, v, r, x: max(512, min(2048, int(v * 1024 * 0.12))) if (v and x > v * 1024 * 0.35) else None,
     "显存预留超过本机显存的小半"),
    ("--kv-resident",
     lambda env, v, r, x: 4096 if (v and v < 12 and x > 4096) else None,
     "显存不足 12 GB，KV 驻留过大"),
    ("--max-context",
     lambda env, v, r, x: 16384 if (v and v < 10 and x > 16384) else None,
     "显存不足 10 GB，上下文过长"),
    ("--prefill",
     lambda env, v, r, x: 4096 if (v and v < 12 and x > 8192) else None,
     "显存不足 12 GB，预填窗口过大"),
)


def _memory_fixes(argv: list[str], env: dict, vram_gb: float) -> list[str]:
    notes = []
    ram = env.get("ram_gb") or 0
    for flag, rule, reason in MEM_RULES:
        val = _arg_num(argv, flag)
        if val is None:
            continue
        try:
            new = rule(env, vram_gb, ram, val)
        except Exception:                 # noqa: BLE001
            new = None
        if new is None:
            continue
        if _set_arg(argv, flag, new):
            notes.append(f"{flag} {val}→{new}（{reason}：显存 {vram_gb:g} GB / 内存 {ram:g} GB）")
    return notes


def _port_busy(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _port_owner(port: int) -> str:
    """尽力查出占用端口的进程名；查不到返回空串（空串一律不动端口，避免误改）。"""
    try:
        if sys.platform.startswith("win"):
            rc, out = _run(["netstat", "-ano"], timeout=20)
            if rc != 0:
                return ""
            pid = ""
            for line in out.splitlines():
                if f":{port}" in line and "LISTEN" in line.upper():
                    pid = line.split()[-1]
                    break
            if not pid:
                return ""
            rc, t = _run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], timeout=15)
            if rc == 0 and t.strip():
                return t.strip().split(",")[0].strip('"')
        else:
            rc, out = _run(["ss", "-ltnp"], timeout=20)
            if rc == 0:
                for line in out.splitlines():
                    if f":{port}" in line:
                        m = re.search(r'users:(\(("(?P<n>[^"]+)"))', line)
                        return m.group("n") if m else ""
    except Exception:                     # noqa: BLE001
        return ""
    return ""


def _pick_port(desired: int, used: set) -> int:
    for cand in range(desired + 1, desired + 20):
        if cand in used:
            continue
        if not _port_busy(cand):
            return cand
    return desired


def _cfg_base(path: Path) -> Path:
    """run config 里的相对路径一律相对插件的 Strata\\ 目录（根目录那份 8086 配置也一样：
    它的 exe 写的是 `..\\engines\\shapes\\q4_lite\\...`，只有以 Strata 为基准才解得开）。"""
    strata = ROOT / "Strata"
    return strata if strata.is_dir() else path.parent


def _join_like(orig, seq: list[str]):
    """保持原来容器类型：list 就写回 list，管道分隔的字符串就写回字符串。"""
    return list(seq) if isinstance(orig, list) else " | ".join(seq)


def repair_config(path: Path, env: dict, sync, allow_download: bool) -> list[str]:
    """把一个 run config 摆到本机能跑：引擎绑定 / lib_dirs / 显存参数 / gpu 序号 / 端口。
    只改“跑不动”的字段；用户调好的采样参数（--spec/--kv 档位等）一律不动。"""
    shape = _cfg_shape(path)
    if shape == "dsv41":
        return []                          # DeepSeek 档由旧 control 托管，这里不碰
    try:
        cfg = _read_json(path)
    except Exception as e:                # noqa: BLE001
        return [f"{path.name}: 读不动（{e}）"]
    base = _cfg_base(path)
    notes: list[str] = []
    vram_gb = (min(env["vram_mb"]) / 1024.0) if env.get("vram_mb") else 0.0
    ram = env.get("ram_gb") or 0

    # 1) 引擎目录：本机适配的那套（主档/形状档各自）
    fits = [e for e in _installed(shape, sync) if _engine_fits(e, env)[0]]
    chosen = max(fits, key=lambda e: _ver(e.get("version"))) if fits else None
    exe_name = SHAPE_EXE.get(shape, "strata.exe")

    def _resolve(val: str):
        if not val or val.startswith("component:"):
            return None
        p = Path(val.replace("/", os.sep))
        return p if p.is_absolute() else (base / p)

    # 0) 有独立 exe 的形状档（glimmer / nemochonk）：必须绑回自己的组件，不能被主引擎顶掉。
    #    upstream_sync 的“主档引擎绑定”会把所有 non-deepseek 配置统一指到主引擎，形状档要在这里纠正回来。
    own_exe = SHAPE_EXE.get(shape, "strata.exe")
    if own_exe != "strata.exe" and shape in SHAPE_IDS:
        want = f"component:{SHAPE_IDS[shape]}"
        cur0 = str(cfg.get("exe") or "")
        if own_engines := [e for e in _installed(shape, sync) if _engine_fits(e, env)[0]]:
            if not cur0.startswith("component:"):
                rp0 = _resolve(cur0)
                if rp0 is None or not rp0.is_file() or shape not in str(rp0).replace("\\", "/").lower():
                    cfg["exe"] = want
                    notes.append(f"exe → {want}（{shape} 档要用自己的引擎，主引擎不算）")

    cur_exe = str(cfg.get("exe") or "")
    if cur_exe.startswith("component:"):
        comp_id = cur_exe.split(":", 1)[1].strip()
        hit = None
        for e in sync.engine_inventory():
            if (e.get("id") or "") == comp_id and _engine_fits(e, env)[0]:
                hit = e
        if hit is None and chosen is not None:
            notes.append(f"exe 改成相对绑定（Control 解析不到 {comp_id}）")
            cfg["exe"] = _rel(base, chosen["path"] / exe_name)
        elif hit is None:
            notes.append(f"exe=component:{comp_id} 但本机没有可用该组件")
    else:
        rp = _resolve(cur_exe)
        if rp is None or not rp.is_file():
            if chosen is not None:
                cfg["exe"] = _rel(base, chosen["path"] / exe_name)
                notes.append(f"exe {Path(cur_exe).parent.name or cur_exe} → {chosen['path'].name}")
            else:
                notes.append(f"exe 指向不存在的引擎，且本机没有可用 {shape} 引擎")

    # 2) lib_dirs：引擎目录那一条若失效就补成本机引擎目录；其它缺项只记不猜
    orig_libs = cfg.get("lib_dirs")
    libs = _split_args(orig_libs)
    if libs and chosen is not None:
        keep = []
        for item in libs:
            p = Path(item.replace("/", os.sep))
            ap = p if p.is_absolute() else (base / p)
            if ap.exists():
                keep.append(item)
            elif re.search(r"engine", p.name.lower()):
                keep.append(_rel(base, chosen["path"]))
                notes.append(f"lib_dirs 缺 {p.name} → 本机引擎目录")
            else:
                keep.append(item)
                notes.append(f"lib_dirs 缺 {item}（不是引擎目录，未改）")
        keep = list(dict.fromkeys(keep))
        if keep != libs:
            cfg["lib_dirs"] = _join_like(orig_libs, keep)

    # 3) vision.exe
    vis = cfg.get("vision")
    if isinstance(vis, dict):
        vexe = str(vis.get("exe") or "")
        rp = _resolve(vexe)
        if vexe and (rp is None or not rp.is_file()) and chosen is not None:
            cand = chosen["path"] / ("strata-vision.exe" if shape != "glimmer" else exe_name)
            if cand.is_file():
                vis["exe"] = _rel(base, cand)
                notes.append(f"vision.exe → {cand.name}")
            elif shape == "glimmer":
                vis.pop("exe", None)
                notes.append("glimmer 档无独立 vision.exe，已去掉 vision.exe")

    # 4) 显存/内存参数（只拉回跑不动的值）
    orig_args = cfg.get("args")
    argv = _split_args(orig_args)
    if argv:
        args_dirty = False
        mem = _memory_fixes(argv, env, vram_gb)
        if mem:
            notes += mem
            args_dirty = True
        gpu = None
        try:
            gpu = int(cfg.get("gpu")) if cfg.get("gpu") is not None else None
        except (TypeError, ValueError):
            gpu = None
        if gpu is not None and env.get("gpus") and gpu >= len(env["gpus"]):
            cfg["gpu"] = 0
            notes.append(f"gpu {gpu} → 0（本机只有 {len(env['gpus'])} 张卡）")
        if args_dirty:
            cfg["args"] = _join_like(orig_args, argv)

    # 4.5) --model / --mmproj 指向的是别的机器的绝对路径（换机后权重在本机但路径没改）：
    #      按同名权重落到本机 models\LLM\<家族>\ 并改成相对插件根的路径。
    if argv:
        models_root = ROOT.parent.parent / "models" / "LLM"
        fixed = False
        for i, a in enumerate(argv[:-1]):
            if a not in ("--model", "--mmproj"):
                continue
            val = str(argv[i + 1])
            if not (os.path.isabs(val) and not Path(val).is_file()):
                continue
            name = Path(val).name
            if not models_root.is_dir():
                continue
            hit = next(iter(sorted(models_root.glob(f"*/{name}"))), None)
            if hit is not None:
                argv[i + 1] = _rel(base, hit)
                notes.append(f"{a} {name} → 本机 models/LLM/{hit.parent.name}")
                fixed = True
            else:
                notes.append(f"{a} {name} 本机 models/LLM 下没有同名权重")
        if fixed:
            cfg["args"] = _join_like(orig_args, argv)

    # 5) 端口：只在本机被“非同族进程”占用时顺延，避免和自家的 8086 打架
    port = cfg.get("port")
    if isinstance(port, int) and _port_busy(port):
        owner = _port_owner(port)
        low = owner.lower()
        if owner and not any(m in low for m in OUR_EXE_MARKS):
            new = _pick_port(port, set())
            if new != port:
                cfg["port"] = new
                notes.append(f"port {port}→{new}（被 {owner} 占用）")
        elif not owner:
            notes.append(f"port {port} 已被占用，但查不到进程名，保持不动")

    if notes:
        bak = path.with_suffix(path.suffix + ".bak_before_bootstrap")
        if not bak.exists():
            bak.write_text(path.read_text(encoding="utf-8-sig"), encoding="utf-8")
        _write_json(path, cfg)
    return [f"{path.name}: {n}" for n in notes]


# ----------------------------------------------------------------------------------------- 主流程
def plan(allow_download: bool = True, upgrade: bool = False, shapes: list[str] | None = None) -> dict:
    env = probe()
    sync = _sync()
    items: list[dict] = []
    items.append({"kind": "manager", **ensure_manager()})
    try:
        feed = sync.fetch_feed()
        offline = ""
    except Exception as e:                # noqa: BLE001
        feed, offline = {}, f"取 feed 失败（{e}）；本次只做本地修复"
    if shapes is None:
        shapes = sorted({_cfg_shape(p) for p in _config_files()} - {"dsv41"}) or ["main", "q4_lite"]
    if feed:
        items.append({"kind": "control", **ensure_control(feed, env, allow_download, sync)})
        for shape in shapes:
            items.append({"kind": "engine", **ensure_engine(shape, feed, env, allow_download, upgrade, sync)})
    else:
        for shape in shapes:
            have = [e for e in _installed(shape, sync) if _engine_fits(e, env)[0]]
            items.append({"kind": "engine", "shape": shape,
                          "action": "ok" if have else "no-package",
                          "detail": (f"{shape} 引擎已就绪（{Path(have[0]['path']).name}）" if have
                                     else f"{shape} 引擎缺失且当前离线，无法补装")})
    return {"at": _now(), "env": env, "offline": offline, "items": items,
            "configs": [str(p) for p in _config_files()]}


def apply(p: dict | None = None, allow_download: bool = True, upgrade: bool = False,
          shapes: list[str] | None = None, quiet: bool = False) -> dict:
    p = p or plan(allow_download, upgrade, shapes)
    env = p["env"]
    sync = _sync()
    actions: list[str] = []
    ok = True
    try:
        feed = sync.fetch_feed() if not p.get("offline") else {}
    except Exception:                     # noqa: BLE001
        feed = {}
    for it in p["items"]:
        act = it.get("action")
        if act == "ok":
            if not quiet:
                log(it["detail"], echo=False)
        elif act in ("install",) and feed:
            try:
                actions.append(install_package(it, feed, sync))
                log(actions[-1])
            except Exception as e:        # noqa: BLE001
                ok = False
                actions.append(f"装 {it.get('shape')} 失败：{e}")
                log(actions[-1])
        elif act == "would-install":
            ok = False                       # 离线模式：还缺东西就等于没就绪，退出码 1
            actions.append("需要下载但已跳过（--no-download）：" + it["detail"])
            log(actions[-1])
        elif act == "no-package":
            ok = False
            actions.append(it["detail"])
            log(actions[-1])
    # control 装完要重打 BSAI 补丁 + 恢复根目录三份（换机最容易退回旧版）
    if feed and any(a.startswith("已装 control") for a in actions):
        for c in sync.controls():
            for note in sync.patch_control(c["path"], in_use=True):
                actions.append(f"补丁 {c['dir']}: {note}")
        for note in sync.restore_root_patches():
            actions.append("根目录补丁: " + note)
        for a in actions[-6:]:
            log(a)
    # run config 就地修复
    cfg_notes = []
    for path in _config_files():
        try:
            cfg_notes += repair_config(path, env, sync, allow_download)
        except Exception as e:            # noqa: BLE001
            ok = False
            cfg_notes.append(f"{path.name}: 修复失败（{e}）")
    for n in cfg_notes:
        log("config: " + n)
    report = {"at": _now(), "host": env["host"], "platform": env["platform"],
              "vendor": env["vendor"], "sm": env["sm"], "driver": env["driver_raw"],
              "vram_mb": env["vram_mb"], "ram_gb": env["ram_gb"],
              "offline": p.get("offline", ""),
              "planned": p["items"], "installed": actions, "config_fixes": cfg_notes,
              "ok": ok, "ready": _ready(env, sync)}
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        REPORT_FILE.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return report


def _ready(env: dict, sync) -> dict:
    """每档引擎一句话状态，给日志和 report 用。"""
    out = {}
    for shape in SHAPE_IDS:
        have = [e for e in _installed(shape, sync) if _engine_fits(e, env)[0]]
        out[shape] = max(have, key=lambda e: _ver(e.get("version")))["path"].name if have else ""
    return out


def ensure(allow_download: bool | None = None, upgrade: bool = False,
           shapes: list[str] | None = None) -> dict:
    if allow_download is None:
        allow_download = os.environ.get(ENV_DL, "1").strip().lower() not in ("0", "off", "false", "no")
    return apply(allow_download=allow_download, upgrade=upgrade, shapes=shapes)


def _interval_hours() -> float:
    try:
        return max(0.0, float(os.environ.get(ENV_INTERVAL, "6")))
    except ValueError:
        return 6.0


def _last_run_age_h() -> float:
    try:
        return (time.time() - REPORT_FILE.stat().st_mtime) / 3600.0
    except OSError:
        return 1e9


def ensure_async_gate(reason: str = "startup") -> dict:
    """ComfyUI 启动时后台跑一次；按环境变量开关 + 最小间隔节流，不阻塞导入。"""
    if os.environ.get(ENV_HEAL, "1").strip().lower() in ("0", "off", "false", "no"):
        return {"skipped": "autoheal off"}
    if _last_run_age_h() < _interval_hours():
        return {"skipped": f"{_last_run_age_h():.1f}h 前刚跑过"}
    log(f"自动引导开始（{reason}）")
    try:
        rep = ensure()
    except Exception as e:                # noqa: BLE001
        log(f"自动引导异常：{e}")
        return {"error": str(e)}
    log(f"自动引导结束 ok={rep.get('ok')} ready={rep.get('ready')}")
    return rep


def start_background(reason: str = "comfyui-startup", delay: float = 8.0) -> None:
    """给 __init__.py 用：延迟 + 后台线程，绝不阻塞 ComfyUI 启动。"""
    def _run():
        time.sleep(max(0.0, delay))
        try:
            ensure_async_gate(reason)
        except Exception:                 # noqa: BLE001
            pass

    threading.Thread(target=_run, name="bsai-env-bootstrap", daemon=True).start()


def ensure_for(shape: str, allow_download: bool | None = None) -> tuple[bool, str]:
    """运行期单档快速自愈（管理器起引擎前调用）。已就绪时只读本地，不联网。"""
    env = probe()
    sync = _sync()
    fits = [e for e in _installed(shape, sync) if _engine_fits(e, env)[0]]
    if fits:
        return True, f"{Path(max(fits, key=lambda e: _ver(e.get('version')))['path']).name} 已就绪"
    if allow_download is None:
        allow_download = os.environ.get(ENV_DL, "1").strip().lower() not in ("0", "off", "false", "no")
    if not allow_download:
        return False, f"{shape} 引擎缺失（本机 {env['platform']}/{env['vendor']}/{env['sm']}），自动下载已关闭"
    try:
        rep = ensure(shapes=[shape])
    except Exception as e:                # noqa: BLE001
        return False, f"{shape} 自动补装失败：{e}"
    return bool(rep.get("ready", {}).get(shape)), f"{shape}: {rep.get('ready', {}).get(shape) or '仍缺失'}"


def ensure_manager() -> dict:
    """让「直接双击服务启动器」在全新机器上也有入口：`Strata\\bsai_model_manager.py` 缺失就从补丁本还原。

    启动器只会找 `Strata\\bsai_model_manager.py`；全新克隆的机器上 `Strata\\`（被 .gitignore）可能整目录都在
    包里，缺了管理器时 .bat 只会喊 Manager not found。补丁本是跟踪文件，直接还原即可，内容与仓库一致。
    """
    dst = ROOT / "Strata" / "bsai_model_manager.py"
    if dst.is_file():
        return {"action": "ok", "detail": "管理器在位", "path": str(dst)}
    src = ROOT / "bsai-patches" / "serve-bsai-model-manager.py"
    if not src.is_file():
        return {"action": "no-package", "detail": "管理器缺失，且没有可还原的补丁本"}
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return {"action": "install", "detail": "已从补丁本还原 Strata/bsai_model_manager.py", "path": str(dst)}
    except Exception as e:                # noqa: BLE001
        return {"action": "no-package", "detail": f"还原管理器失败：{e}"}


def ensure_entry(shape: str | None = None, allow_download: bool | None = None) -> tuple[bool, str]:
    """外部启动入口（五个 .bat 服务启动器）用：control 是所有档共用的，必补；给了 shape 再连带补该档引擎。

    本机已经有 → 只读本地、不联网，毫秒级返回；缺件才联网补装。shape=None 表示只管 control
    （Basalt / Flint 这类不吃 Strata 引擎的档，只要有 control 提供 API 就能起来）。
    """
    env = probe()
    sync = _sync()
    ensure_manager()                     # 全新机器上先保证启动器能找到入口文件
    ctrls = sync.controls()
    have_ctrl = any(c.get("usable") for c in ctrls) or any(
        (Path(c["path"]) / "serve" / "server.py").is_file() for c in ctrls)
    have_shape = True if not shape else any(_engine_fits(e, env)[0] for e in _installed(shape, sync))
    if have_ctrl and have_shape:
        ctrl_best = max(ctrls, key=lambda c: c["key"])["dir"] if ctrls else "control"
        tail = f" + {shape} 引擎" if shape else ""
        return True, f"control {ctrl_best}{tail} 已就绪"
    if allow_download is None:
        allow_download = os.environ.get(ENV_DL, "1").strip().lower() not in ("0", "off", "false", "no")
    try:
        rep = ensure(shapes=[shape] if shape else [])
    except Exception as e:                # noqa: BLE001
        return False, f"自动补装失败：{e}"
    ready = rep.get("ready", {})
    good = bool(ready) and (not shape or ready.get(shape)) and (
        not rep.get("items") or all(i.get("action") != "install" for i in rep["items"]) or bool(ready))
    tail = f"，{shape}={ready.get(shape) or '仍缺失'}" if shape else ""
    return good, ("已补齐" if good else "仍缺件") + tail


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="BSAI Strata 跨机自适应环境引导")
    ap.add_argument("cmd", nargs="?", default="apply",
                    choices=["plan", "apply", "report", "probe", "ensure"])
    ap.add_argument("--no-download", action="store_true")
    ap.add_argument("--upgrade", action="store_true")
    ap.add_argument("--shapes", nargs="*")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    allow = not a.no_download
    if a.cmd == "probe":
        env = probe(force=True)
        print(json.dumps(env, ensure_ascii=False, indent=2))
        return 0
    if a.cmd == "report":
        if REPORT_FILE.is_file():
            print(REPORT_FILE.read_text(encoding="utf-8"))
        else:
            print("还没跑过")
        return 0
    if a.cmd in ("plan",):
        p = plan(allow, a.upgrade, a.shapes)
        if a.json:
            print(json.dumps(p, ensure_ascii=False, indent=2))
        else:
            print(f"主机 {p['env']['host']}  {p['env']['platform']}  {p['env']['vendor']}  "
                  f"sm={p['env']['sm']}  驱动 {p['env']['driver_raw']}  显存 {p['env']['vram_mb']}  "
                  f"内存 {p['env']['ram_gb']} GB")
            if p["offline"]:
                print("  " + p["offline"])
            for it in p["items"]:
                print(f"  [{it.get('action')}] {it['detail']}")
        return 0
    rep = apply(allow_download=allow, upgrade=a.upgrade, shapes=a.shapes)
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"ok={rep['ok']}  ready={rep['ready']}")
        for line in rep["installed"] + rep["config_fixes"]:
            print("  " + line)
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
