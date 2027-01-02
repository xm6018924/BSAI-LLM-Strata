"""BSAI Strata 上游自动跟踪与同步（不依赖 ComfyUI，可单独跑）。

官方发布源：https://github.com/Niko1221/Strata/releases/latest/download/strata-feed.json
（国内直连 github 常被墙，这里按 gh-proxy / ghfast / 直连 顺序回退）

为什么需要这个工具：Strata 一个版本里 control（serve/server.py + web）和 engine（strata.exe）
是分开发版的，而且 BSAI 三个工作台（8080 Qwen3.8 / 8086 Qwen4 .strata / 8083 DeepSeek V4.1）
各要一套能跑的组合。手工升级最容易漏的是：只升了 main，q4s 还跑旧 control；或者升完
把 bsai-patches 里的工作台 UI / 视觉上报补丁冲掉。

角色（与 BSAI 工作台一一对应，其它端口不受 Strata 版本影响）：
  main      8080  Qwen3.8-Flash-Next → 最新 control + 主引擎
  q4s       8086  Qwen4 .strata      → 最新 control + strata-q4-lite 形状引擎
  deepseek  8083  DeepSeek V4.1      → 最后一个仍支持 dsv41 的 control（0.1.82 起官方 retired）+ dsv41 引擎
  8082 Flint / 8084 Qwen4-GGUF 走 llama.cpp，8087 Basalt 走 .basalt，不在这里管。

用法（用整合包 python 跑；bat 启动器已经封装好）：
  python tools/upstream_sync.py check                 # 只比对，不下载不写盘
  python tools/upstream_sync.py apply                 # 缺什么装什么 + 重打补丁 + 写状态
  python tools/upstream_sync.py apply --dsv41         # 连 dsv41 引擎一起升（默认不动）
  python tools/upstream_sync.py verify                # 全档一致性检查（退出码 1 = 有档不同步）
  python tools/upstream_sync.py status                # 看上次结果
  python tools/upstream_sync.py prune --keep 3        # 清理旧 control 目录（永不动在用目录/模型）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # 插件根（含 Strata\ 、Strata-0.1.82\ 、engines\）
PATCHES = ROOT / "bsai-patches"
TOOLS = ROOT / "tools"
CACHE = TOOLS / ".cache"
STATE_FILE = TOOLS / "upstream_state.json"
LOG_DIR = ROOT / "_logs"

FEED_PATH = "Niko1221/Strata/releases/latest/download/strata-feed.json"
FEED_MIRRORS = (
    "https://gh-proxy.com/https://github.com/" + FEED_PATH,
    "https://ghfast.top/https://github.com/" + FEED_PATH,
    "https://github.com/" + FEED_PATH,
)
DL_MIRRORS = (
    "https://gh-proxy.com/",
    "https://ghfast.top/",
    "",
)
UA = "BSAI-Strata-UpstreamSync/1.0"

PLATFORM = os.environ.get("BSAI_STRATA_PLATFORM", "windows-x86_64")
BACKEND = os.environ.get("BSAI_STRATA_BACKEND", "cuda")
VARIANT = os.environ.get("BSAI_STRATA_VARIANT", "cuda13")

# BSAI 的补丁源：改动这 4 个文件后，apply 会把它们回写到每个 control 目录
WEB_FILES = ("serve-web-app.js", "serve-web-index.html", "serve-web-bsai-logo.png")
NATIVE_MARKER = "# BSAI: native vision advertising"
CSP_MARKER = "# BSAI: canvas frame-src"
CANVAS_MARKER = "# BSAI: canvas launcher"
CANVAS_SRC = "serve-bsai_canvas_launch.py"
LAUNCHER_DEFAULT = ".\\BSAI Super Canvas超级画布.bat"   # BSAI Super Canvas 专用启动器，相对 kano 整合包根
# 校验只能按「补丁源码里的写法」比对：源文件里写的是 ".\\BSAI ..."（两个字符的转义）
# 与 127.0.0.1:8181，拿 LAUNCHER_DEFAULT 的字符串值去 in 源码文本永远为 False，
# 会让 10 个 control 全部误报「画布自动启动未打」。
LAUNCHER_SRC_HINT = "BSAI Super Canvas超级画布.bat"
CANVAS_URL_SRC_HINT = "127.0.0.1:8181"


# --------------------------------------------------------------------------------------------------- 小工具
def log(msg: str) -> None:
    line = f"[upstream] {msg}"
    print(line, flush=True)


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def nvsmi(query: str) -> list[str]:
    """nvidia-smi 单字段查询；没有 N 卡 / 没驱动就回空表，不抛异常（换机场景很常见）。"""
    try:
        out = subprocess.run(["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    return [ln.strip() for ln in (out.stdout or "").splitlines() if ln.strip()]


def engine_meta(engine_dir: Path) -> dict:
    """引擎目录的元数据：优先 engine-component.json（有 min_driver），退回 BUILD.json。"""
    for name in ("engine-component.json", "BUILD.json"):
        f = engine_dir / name
        if f.is_file():
            try:
                return json.loads(f.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
    return {}


def _arch_nums(meta: dict) -> set:
    """archs 可能是 ['sm_75','compute_120'] 也可能是 [75,86,89,120]，统一成整数集合。"""
    out = set()
    for a in meta.get("archs") or []:
        if isinstance(a, int):
            out.add(a)
            continue
        m = re.search(r"(\d+)", str(a))
        if m:
            out.add(int(m.group(1)))
    return out


def ver_tuple(text: str) -> tuple:

    out = []
    for part in re.split(r"[.\-+]", str(text).strip()):
        out.append(int(part) if part.isdigit() else 0)
    return tuple(out) or (0,)


def http_get(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_feed(force: bool = False) -> dict:
    CACHE.mkdir(parents=True, exist_ok=True)
    cached = CACHE / "strata-feed.json"
    if cached.is_file() and not force and time.time() - cached.stat().st_mtime < 3600:
        try:
            return json.loads(cached.read_text(encoding="utf-8"))
        except ValueError:
            pass
    errors = []
    for url in FEED_MIRRORS:
        try:
            data = json.loads(http_get(url).decode("utf-8"))
            cached.write_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"))
            return data
        except Exception as e:            # noqa: BLE001 - 换下一个镜像
            errors.append(f"{url.split('/')[2]}: {e}")
    raise RuntimeError("feed 拉取失败：" + " | ".join(errors))


def download(url: str, dest: Path, expect_sha: str | None = None, size: int | None = None) -> Path:
    """经镜像下载并校验。已存在且哈希正确直接复用（断点重跑不做重复下载）。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and (not expect_sha or sha256_file(dest) == expect_sha):
        return dest
    if dest.is_file():
        dest.unlink()
    part = dest.with_suffix(dest.suffix + ".part")
    errors = []
    for prefix in DL_MIRRORS:
        target = prefix + url
        try:
            req = urllib.request.Request(target, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as r, open(part, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                done = 0
                while True:
                    block = r.read(1 << 20)
                    if not block:
                        break
                    f.write(block)
                    done += len(block)
                    if total and done % (64 << 20) < (1 << 20):
                        log(f"  … {dest.name} {done / 1e9:.2f}/{total / 1e9:.2f} GB")
            got = sha256_file(part)
            if expect_sha and got != expect_sha:
                raise RuntimeError(f"sha256 不符（{got[:12]} != {expect_sha[:12]}）")
            if size and part.stat().st_size != size:
                raise RuntimeError(f"大小不符（{part.stat().st_size} != {size}）")
            part.replace(dest)
            return dest
        except Exception as e:            # noqa: BLE001 - 换镜像
            errors.append(f"{prefix or 'direct'}: {e}")
            try:
                part.unlink()
            except OSError:
                pass
    raise RuntimeError(f"下载失败 {url}：" + " | ".join(errors))


def unpack(archive: Path, target: Path) -> None:
    """解包到 target（剥掉压缩包里的单层顶目录），已存在则先清空。"""
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / (target.name + ".unpack")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    if archive.suffix.lower() == ".zip":
        with zipfile.ZipFile(archive) as z:
            z.extractall(tmp)
    else:
        with tarfile.open(archive, "r:*") as t:
            t.extractall(tmp)
    entries = list(tmp.iterdir())
    src = entries[0] if len(entries) == 1 and entries[0].is_dir() else tmp
    for item in src.iterdir():
        shutil.move(str(item), str(target / item.name))
    shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------------------------- 本地组件盘点
def controls() -> list[dict]:
    """插件根下所有 control 目录（Strata、Strata-0.1.82 …），带版本号。

    两种形态的版本不同量纲，不能直接比大小：
      bundle（VERSION/BUNDLE.json）：control 版本 0.1.82（对应 app 0.2.32）
      source（git 检出）：只有 PRODUCT_VERSION 0.2.9
    所以排序键把 bundle 一律排在 source 前面，各自内部比版本号。
    """
    out = []
    for d in sorted(ROOT.iterdir()):
        if not d.is_dir() or not d.name.lower().startswith("strata"):
            continue
        if "backup" in d.name.lower() or not (d / "serve" / "server.py").is_file():
            continue
        ver, kind = "", "source"
        for f in ("VERSION", "BUNDLE.json"):
            p = d / f
            if not p.is_file():
                continue
            try:
                if f == "VERSION":
                    ver = p.read_text(encoding="utf-8-sig").strip()
                else:
                    ver = json.loads(p.read_text(encoding="utf-8-sig")).get("version", "")
            except Exception:             # noqa: BLE001
                ver = ""
            if ver:
                kind = "bundle"
                break
        if not ver:                        # 源码检出：strata_cli/__init__.py 的 PRODUCT_VERSION
            init = d / "strata_cli" / "__init__.py"
            if init.is_file():
                m = re.search(r'PRODUCT_VERSION\s*=\s*"([\d.]+)"', init.read_text(encoding="utf-8", errors="replace"))
                ver = m.group(1) if m else ""
        if not ver:
            m = re.search(r"Strata[-_](\d+\.\d+(?:\.\d+)?)", d.name)
            ver = m.group(1) if m else "0"
        out.append({"dir": d.name, "path": d, "version": ver, "kind": kind,
                    "key": (1 if kind == "bundle" else 0,) + ver_tuple(ver)})
    return out


def empty_control_shells() -> list[Path]:
    """像 Strata-0.1.92 这样的空壳目录：名字是 control，里面却没有 serve/server.py。

    下载中断、手工清理、搬盘只搬了顶层目录都会留下它。`controls()` 看不见这些目录，
    但 upstream_state.json 的角色映射可能正指着它 —— 那就是"运行期回落到老源码、
    视觉补丁只命中 4/8"的真正来源。这里把它们报出来，交给 prune 收拾。
    """
    out = []
    for d in sorted(ROOT.iterdir()):
        if not d.is_dir() or not d.name.lower().startswith("strata-"):
            continue
        # 只认 Strata-<版本号>，否则会把 Strata-data（模型/数据目录）当成空壳删掉
        if not re.search(r"Strata-\d+\.\d+", d.name):
            continue
        if "backup" in d.name.lower() or (d / "serve" / "server.py").is_file():
            continue
        try:
            entries = sum(1 for _ in d.rglob("*"))
        except OSError:
            entries = 0
        # 只认定"几乎没有内容"的空壳，避免误报搬盘搬了一半的真实 control
        if entries <= 6:
            out.append(d)
    return out


def engine_inventory() -> list[dict]:
    """engines/ 与各 control 的 engine-dsv41/ 下的 engine-component.json。

    engine-dsv41 里的组件 id 也叫 strata-engine，靠路径区分，否则 dsv41 的 0.1.55/0.1.56
    会被算成主引擎，版本比较全乱。
    """
    out = []
    for comp in sorted(ROOT.glob("engines/**/engine-component.json")):
        try:
            j = json.loads(comp.read_text(encoding="utf-8-sig"))
        except Exception:                 # noqa: BLE001
            continue
        out.append({"id": j.get("id"), "version": j.get("version"), "path": comp.parent,
                    "shape": j.get("shape") or "", "files": [f.get("path") for f in j.get("files") or []]})
    for comp in sorted(ROOT.glob("Strata*/engine-dsv41/*/engine-component.json")):
        if "backup" in str(comp).lower():
            continue
        try:
            j = json.loads(comp.read_text(encoding="utf-8-sig"))
        except Exception:                 # noqa: BLE001
            continue
        out.append({"id": "strata-dsv41", "version": j.get("version"), "path": comp.parent,
                    "shape": "dsv41", "files": [f.get("path") for f in j.get("files") or []]})
    return out


def deepseek_supported(control: Path) -> bool:
    """0.1.82 起 strata_control/retired.py 明确拒绝 DeepSeek 配置；有它就是不支持。"""
    retired = control / "strata_control" / "retired.py"
    if not retired.is_file():
        return True
    try:
        text = retired.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return 'FAMILY = "deepseek41"' not in text


def pick_control(all_controls: list[dict], role: str) -> dict | None:
    ok = [c for c in all_controls if role != "deepseek" or deepseek_supported(c["path"])]
    if role == "q4s":
        ok = [c for c in ok if (c["path"] / "serve" / "qwen4_kind.py").is_file()]
    return max(ok, key=lambda c: c["key"]) if ok else None


# ------------------------------------------------------------------------------------------- feed 解析
def release_base(feed: dict) -> str:
    tag = f"v{feed.get('app', {}).get('version', '')}"
    return f"https://github.com/Niko1221/Strata/releases/download/{tag}/"


def pick_package(feed: dict, section: str, shape: str | None = None) -> dict | None:
    pkgs = ((feed.get(section) or {}).get("packages")) or []
    best = None
    for p in pkgs:
        if str(p.get("platform", "")) != PLATFORM:
            continue
        if p.get("backend") not in (BACKEND, None):
            continue
        if p.get("variant") not in (VARIANT, None, ""):
            continue
        if shape and p.get("shape") != shape:
            continue
        if best is None or ver_tuple(p.get("version")) > ver_tuple(best.get("version")):
            best = p
    return best


def pkg_url(feed: dict, pkg: dict) -> str:
    url = pkg.get("url") or ""
    return url if url.startswith("http") else release_base(feed) + url


def feed_versions(feed: dict) -> dict:
    shapes = {}
    for p in ((feed.get("shape_engines") or {}).get("packages")) or []:
        if str(p.get("platform", "")) != PLATFORM or p.get("backend") not in (BACKEND, None):
            continue
        if p.get("variant") not in (VARIANT, None, ""):
            continue
        s = p.get("shape")
        if s and (s not in shapes or ver_tuple(p.get("version")) > ver_tuple(shapes[s])):
            shapes[s] = p.get("version")
    return {
        "app": (feed.get("app") or {}).get("version"),
        "control": (feed.get("control") or {}).get("version"),
        "engine": next((p.get("version") for p in (feed.get("engine") or {}).get("packages") or []
                        if str(p.get("platform", "")) == PLATFORM and p.get("variant") == VARIANT), None),
        "shapes": shapes,
        # dsv41 有两个来源：顶层 dsv41（老格式，停在 0.1.59，随 v0.2.13 冻结）与
        # shape_engines[shape=dsv41]（0.2.39 起 DeepSeek 并到共享引擎线，0.1.91→0.1.94）。
        # 只看顶层会把 8083 永远钉在 0.1.59、也永远报"已是最新"，所以取两者最大值。
        "dsv41": max([v for v in (
            shapes.get("dsv41"),
            next((p.get("version") for p in (feed.get("dsv41") or {}).get("packages") or []
                  if str(p.get("platform", "")) == PLATFORM and p.get("variant") == VARIANT), None),
        ) if v], key=ver_tuple, default=None),
    }


# ---------------------------------------------------------------------------------------------- 补丁
def native_patch(server_py: Path, in_use: bool = True) -> tuple[bool, str]:
    """给 serve/server.py 打幂等补丁：按 run config 的 --vision 置 svc.native_vision。

    0.1.82 起能力判断收口到 has_vision()；更早版本各处直写 self.vision is not None。
    锚点版本变动时不写盘，返回失败让 verify 报出来，别留半套补丁。
    """
    try:
        text = server_py.read_text(encoding="utf-8")
    except OSError as e:
        return False, f"读取失败 {e}"
    if NATIVE_MARKER in text:
        return True, "已打过"
    native = "(self.vision is not None or getattr(self, 'native_vision', False))"
    native_svc = "(svc.vision is not None or getattr(svc, 'native_vision', False))"
    edits = [
        ('self.model_arch = None                        # the config\'s family',
         "self.native_vision = False                   " + NATIVE_MARKER + "\n"
         "        self.model_arch = None                        # the config's family"),
        ('svc.model_arch = cfg.get("arch") or "qwen4exp"',
         'svc.model_arch = cfg.get("arch") or "qwen4exp"\n'
         '        svc.native_vision = any(str(_a) == "--vision" for _a in (cfg.get("args") or []))'
         '   ' + NATIVE_MARKER),
    ]
    if "def has_vision(self)" in text:
        # 两种版式：0.1.82–0.1.87 是 `if ...: return True` 紧跟 `return bool((self.hy4`；
        # 0.1.89 起在 `if self.vision is not None:` 后面加了一段 spawn 标志判断，`return True` 被挪走。
        cands = (
            ('        if self.vision is not None:\n            return True\n        return bool((self.hy4',
             '        if self.vision is not None or getattr(self, "native_vision", False):   '
             + NATIVE_MARKER + '\n            return True\n        return bool((self.hy4'),
            ('        if self.vision is not None:\n            # A Strata engine started without --vision',
             '        if self.vision is not None or getattr(self, "native_vision", False):   '
             + NATIVE_MARKER + '\n            # A Strata engine started without --vision'),
        )
        hit_cand = next(((o, n) for o, n in cands if o in text), None)
        if hit_cand is None:
            return False, "has_vision() 版式不认识（上游又变了），需人工确认"
        edits.append(hit_cand)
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
    hit = 0
    for old, new in edits:
        if old in text:
            text = text.replace(old, new, 1)
            hit += 1
    if hit < len(edits):
        if not in_use:
            return False, f"版式较老（锚点 {hit}/{len(edits)}），非在用 control，跳过"
        miss = [old.splitlines()[0][:50] for old, new in edits if old not in text]
        return False, (f"锚点只命中 {hit}/{len(edits)} 处，未匹配：" + " | ".join(miss)
                       + "。该 control 版式太老，图片会被工作台拦成 text-only；"
                       "跑 apply --targets control 补装官方最新 control")
    backup = server_py.with_suffix(".py.bak_before_native_vision")
    if not backup.exists():
        backup.write_bytes(server_py.read_bytes())
    server_py.write_text(text, encoding="utf-8")
    return True, f"已打 {hit} 处"


def csp_patch(control: Path) -> tuple[bool, str]:
    """给 serve/server_parts/engines.py 的 PAGE_CSP 打幂等补丁：frame-src 只放行本机地址。

    上游原本是 `PAGE_CSP = "frame-src 'none'"`（挡聊天预览帧导航到外网）。工作台的「BSAI Super Canvas超级画布」页
    要在工作台里 iframe 嵌本机 ComfyUI（默认 http://127.0.0.1:8181/），被 'none' 挡成
    「已阻止此内容，请与网站所有者联系以解决此问题」。放行 127.0.0.1 / localhost 的任意端口，
    外网照旧不许，预览帧防导航的原意不变。改完必须重启 serve 进程才生效（CSP 是启动时读的常量）。
    """
    p = control / "serve" / "server_parts" / "engines.py"
    if not p.is_file():
        return False, "没有 serve/server_parts/engines.py（版式较老，PAGE_CSP 可能还在 server.py 里）"
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        return False, f"读取失败 {e}"
    if CSP_MARKER in text:
        # `http://[::1]:*` 不是合法 CSP source（浏览器会忽略并报 “invalid source”），早期版本写进去过，顺手修掉
        if "http://[::1]:*" in text:
            try:
                p.write_text(text.replace(" http://[::1]:*", ""), encoding="utf-8")
            except OSError as e:
                return False, f"写入失败 {e}"
            return True, "已去掉非法 [::1] 源（重启 serve 生效）"
        return True, "已打过"
    old = 'PAGE_CSP = "frame-src \'none\'"'
    if old not in text:
        return False, "PAGE_CSP 锚点不认识（上游又变了），需人工确认"
    new = ('PAGE_CSP = "frame-src \'self\' http://127.0.0.1:* http://localhost:*"'
           "   " + CSP_MARKER)
    try:
        p.write_text(text.replace(old, new, 1), encoding="utf-8")
    except OSError as e:
        return False, f"写入失败 {e}"
    return True, "已打 1 处（重启 serve 生效）"


def canvas_launch_patch(control: Path) -> tuple[bool, str]:
    """把「点开 BSAI Super Canvas超级画布 就按相对路径启动器拉起 ComfyUI」装进 serve。

    两部分：
      1) serve/bsai_canvas_launch.py —— 正本在 bsai-patches/serve-bsai_canvas_launch.py，
         默认 LAUNCHER = ".\\BSAI Super Canvas超级画布.bat"、CANVAS_URL = 8181，
         相对路径的基准是「往上找得到这个 bat 的那层目录」（kano 整合包根），跟进程 cwd 无关。
      2) serve/server.py 的 do_GET / _post 各插一句带 CANVAS_MARKER 的钩子，命中 /api/bsai/canvas/*
         就交给上面那个模块回包，未命中返回 False 继续走上游逻辑。
    锚点用两处各不相同的上下文，避免误伤第 11522 行那句同类 path 赋值。
    """
    global CANVAS_MARKER
    serve = control / "serve"
    src = PATCHES / CANVAS_SRC
    notes = []
    if not src.is_file():
        return False, "补丁本缺 serve-bsai_canvas_launch.py"
    if not serve.is_dir():
        return False, "没有 serve 目录"
    mod = serve / "bsai_canvas_launch.py"
    if (not mod.is_file()) or sha256_file(mod) != sha256_file(src):
        shutil.copy2(src, mod)
        notes.append("bsai_canvas_launch.py")
    sp = serve / "server.py"
    if not sp.is_file():
        return False, "没有 serve/server.py"
    text = sp.read_text(encoding="utf-8")
    # v2 钩子：模块按 __file__ 绝对路径加载，不依赖进程 sys.path（上游第 71-72 行把 ROOT 插到 path[0]，
    # 直连 import 在有同名/顺序差异时会静默失败，表现就是 /api/bsai/canvas/* 全 404）。
    hook = ('\n            try:                                                    ' + CANVAS_MARKER + '\n'
            '                _bc = globals().get("_BSAI_CANVAS_LAUNCH")           ' + CANVAS_MARKER + '\n'
            '                if _bc is None:                                      ' + CANVAS_MARKER + '\n'
            '                    import importlib.util as _iu, os as _os, sys as _sys   ' + CANVAS_MARKER + '\n'
            '                    _f = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "bsai_canvas_launch.py")   ' + CANVAS_MARKER + '\n'
            '                    _s = _iu.spec_from_file_location("bsai_canvas_launch", _f)   ' + CANVAS_MARKER + '\n'
            '                    _bc = _iu.module_from_spec(_s)                   ' + CANVAS_MARKER + '\n'
            '                    _s.loader.exec_module(_bc)                       ' + CANVAS_MARKER + '\n'
            '                    _sys.modules["bsai_canvas_launch"] = _bc         ' + CANVAS_MARKER + '\n'
            '                    globals()["_BSAI_CANVAS_LAUNCH"] = _bc           ' + CANVAS_MARKER + '\n'
            '                if _bc.handle(self, path):                           ' + CANVAS_MARKER + '\n'
            '                    return                                           ' + CANVAS_MARKER + '\n'
            '            except Exception:                                        ' + CANVAS_MARKER + '\n'
            '                if path.startswith("/api/bsai/canvas"):              ' + CANVAS_MARKER + '\n'
            '                    self._json(500, {"ok": False, "error": {"message": "canvas launcher hook failed: " + str(__import__("sys").exc_info()[1])}})   ' + CANVAS_MARKER)
    old_hook = ('\n            try:                                   ' + CANVAS_MARKER + '\n'
                '                import bsai_canvas_launch as _bc   ' + CANVAS_MARKER + '\n'
                '                if _bc.handle(self, path):         ' + CANVAS_MARKER + '\n'
                '                    return                         ' + CANVAS_MARKER + '\n'
                '            except Exception:                      ' + CANVAS_MARKER + '\n'
                '                pass                               ' + CANVAS_MARKER)
    if CANVAS_MARKER in text:
        if "_BSAI_CANVAS_LAUNCH" in text:
            notes.append("钩子已打过 v2")
            return True, "、".join(notes)
        if old_hook in text:
            text = text.replace(old_hook, hook)
            sp.write_text(text, encoding="utf-8")
            notes.append("钩子升级 v1→v2")
            return True, "、".join(notes) + "（重启 serve 生效）"
        notes.append("钩子已有但不是认识的版本")
        return True, "、".join(notes)
    a_get = ('path = self.path.split("?")[0].rstrip("/")\n'
             '            if path.startswith("/v1/") and self._foreign_page(body=False):')
    a_post = ('path = self.path.split("?")[0].rstrip("/")'
              '   # issue #55: Claude Code posts /v1/messages?beta=true')
    hit = 0
    if a_get in text:
        text = text.replace(a_get, 'path = self.path.split("?")[0].rstrip("/")' + hook + '\n'
                                  '            if path.startswith("/v1/") and self._foreign_page(body=False):', 1)
        hit += 1
    if a_post in text:
        text = text.replace(a_post, a_post + hook, 1)
        hit += 1
    if hit < 2:
        return False, f"server.py 钩子锚点只认到 {hit}/2 处（上游又变了），需人工确认"
    backup = sp.with_suffix(".py.bak_before_canvas_launcher")
    if not backup.exists():
        backup.write_bytes(sp.read_bytes())
    sp.write_text(text, encoding="utf-8")
    notes.append(f"server.py 钩子 {hit} 处")
    return True, "、".join(notes) + "（重启 serve 生效）"


def bind_main_engine(engine_dir: Path) -> list[str]:
    """把主档 run config 的 exe 指到新引擎（相对路径，整包搬盘仍有效）。

    run config 里写的是 `engine\\strata.exe`——那是 Strata\\engine 里的旧引擎；`strata update`
    下来的引擎在 engines\\engine\\<ver>-...。只改主档，不碰 deepseek（它有自己的 dsv41 exe）。
    """
    exe = engine_dir / "strata.exe"
    if not exe.is_file():
        return [f"跳过：{exe} 不存在"]
    manager_dir = ROOT / "Strata"
    rel = os.path.relpath(exe, manager_dir)
    vis = engine_dir / "strata-vision.exe"
    rel_vis = os.path.relpath(vis, manager_dir) if vis.is_file() else ""
    changed = []
    for cfg_path in sorted(manager_dir.glob("strata-*.json")):
        low = cfg_path.name.lower()
        if "deepseek" in low or ".bak" in low:
            continue
        # 形状档（glimmer / nemochonk 这类自带独立 exe 的）不归主引擎管，
        # 它们的 exe 由 bsai_env_bootstrap 绑成 component:<id>，这里绝不能覆盖。
        if low.startswith(("strata-glimmer", "strata-nemochonk", "strata-hy4")):
            continue
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        except Exception:                 # noqa: BLE001
            continue
        if str(cfg.get("exe") or "").startswith("component:"):
            continue
        dirty = False
        if str(cfg.get("exe") or "") != rel:
            cfg["exe"] = rel
            dirty = True
        # vision 侧车一起对齐：只改 exe 会让 vision 还指向上一个版本的目录（该目录删掉后就是隐性缺件）
        vision = cfg.get("vision")
        if (rel_vis and isinstance(vision, dict)
                and str(vision.get("exe") or "") not in ("", rel_vis)
                and not str(vision.get("exe") or "").startswith("component:")):
            vision["exe"] = rel_vis
            dirty = True
        if not dirty:
            continue
        backup = cfg_path.with_suffix(cfg_path.suffix + ".bak_before_engine_bind")
        if not backup.exists():
            backup.write_bytes(cfg_path.read_bytes())
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=4), encoding="utf-8")
        changed.append(f"{cfg_path.name} → {rel}")
    return changed


def _newest_shape_ver(shape: str) -> str:
    eng = ROOT / "engines" / "shapes" / shape / "engine"
    if not eng.is_dir():
        return ""
    vers = [d.name for d in eng.iterdir() if d.is_dir() and (d / "strata.exe").is_file()]
    return max(vers, key=ver_tuple, default="")


def bind_shape_runs() -> list[str]:
    """把「exe 直接指到 engines\\shapes\\<shape>\\engine\\<ver>\\strata.exe」的 run config
    重绑到该形状的**最新已装版本**（8086 的 `strata-q4-run-8086.json` 就是这种）。

    只改 exe / vision.exe / lib_dirs 里同一段版本目录名，args 与其它字段一律不动；
    主引擎、deepseek 与 component: 形式的 config 都不碰。
    """
    manager_dir = ROOT / "Strata"
    changed = []
    cfg_paths = sorted(manager_dir.glob("strata-*.json")) + sorted(ROOT.glob("strata-*.json"))
    for cfg_path in cfg_paths:
        low = cfg_path.name.lower()
        if "deepseek" in low or ".bak" in low:
            continue
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        except Exception:                 # noqa: BLE001
            continue
        exe = str(cfg.get("exe") or "")
        if exe.startswith("component:") or "\\shapes\\" not in exe:
            continue
        parts = exe.split("\\")
        try:
            i = parts.index("engines")
        except ValueError:
            continue
        if len(parts) < i + 5 or parts[i + 1] != "shapes" or parts[i + 3] != "engine":
            continue
        shape, old = parts[i + 2], parts[i + 4]
        new = _newest_shape_ver(shape)
        if not new or new == old:
            continue

        def swap(value) -> str:
            ps = str(value).split("\\")
            if (len(ps) > i + 4 and ps[i + 1] == "shapes" and ps[i + 2] == shape
                    and ps[i + 3] == "engine" and ps[i + 4] == old):
                ps[i + 4] = new
            return "\\".join(ps)

        cfg["exe"] = swap(cfg["exe"])
        vision = cfg.get("vision")
        if isinstance(vision, dict) and vision.get("exe"):
            vision["exe"] = swap(vision["exe"])
        if isinstance(cfg.get("lib_dirs"), list):
            cfg["lib_dirs"] = [swap(x) for x in cfg["lib_dirs"]]
        backup = cfg_path.with_suffix(cfg_path.suffix + ".bak_before_shape_bind")
        if not backup.exists():
            backup.write_bytes(cfg_path.read_bytes())
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=4), encoding="utf-8")
        changed.append(f"{cfg_path.name} {shape} {old} → {new}")
    return changed


def patch_control(control: Path, in_use: bool = True) -> list[str]:
    """把 BSAI 的工作台 UI / 共享皮肤 / 分词器 / 视觉上报补丁回写到某个 control。"""
    notes = []
    web_dir = control / "serve" / "web"
    for name in WEB_FILES:
        src = PATCHES / name
        if not src.is_file() or not web_dir.is_dir():
            continue
        dst = web_dir / name.replace("serve-web-", "")
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)
            notes.append(f"{name}→{dst.relative_to(control)}")
    skin = PATCHES / "serve-webfiles.py"
    if skin.is_file() and (control / "serve" / "webfiles.py").is_file():
        dst = control / "serve" / "webfiles.py"
        if dst.read_bytes() != skin.read_bytes():
            shutil.copy2(skin, dst)
            notes.append("webfiles.py（共享皮肤）")
    tok = PATCHES / "tools-qwen4_tokenizer.py"
    if tok.is_file() and (control / "tools" / "qwen4_tokenizer.py").is_file():
        dst = control / "tools" / "qwen4_tokenizer.py"
        if dst.read_bytes() != tok.read_bytes():
            shutil.copy2(tok, dst)
            notes.append("tools/qwen4_tokenizer.py")
    ok, msg = native_patch(control / "serve" / "server.py", in_use=in_use)
    notes.append(f"server.py 视觉上报: {msg}")
    ok_csp, msg_csp = csp_patch(control)
    notes.append(f"serve PAGE_CSP 画布放行: {msg_csp}")
    ok_bc, msg_bc = canvas_launch_patch(control)
    notes.append(f"serve 画布启动器: {msg_bc}")
    return notes


# 插件根下由 BSAI 自己维护、上游重装/换机拉取后最容易退回旧版的三份文件。
# 第三项是「正本必须有的能力标记」：旧管理器只有 Q2_0/IQ2_XS/IQ3_XXS/IQ3_S 四档，
# 没有 "basalt" 也没有切换锁，所以缺标记 = 旧版，可以安全覆盖。
ROOT_PATCHED = (
    ("serve-bsai-model-manager.py", "Strata/bsai_model_manager.py", ('"basalt"', "_SWITCH_LOCK", '"ninfer"')),
    ("plugin-strata_manager.py", "strata_manager.py", ()),
    ("plugin-basalt_ui_proxy.py", "basalt_ui_proxy.py", ()),
)


def root_patch_drift() -> list[dict]:
    """根目录三份文件与补丁本的比对结果（verify 与 apply 共用）。"""
    out = []
    for patch_name, live_rel, marks in ROOT_PATCHED:
        src = PATCHES / patch_name
        live = ROOT / live_rel
        item = {"patch": patch_name, "live": live_rel, "src": src, "dst": live,
                "same": False, "reason": ""}
        if not src.is_file():
            item["reason"] = "补丁缺失"
        elif not live.is_file():
            item["reason"] = "现网缺失"
        elif sha256_file(src) == sha256_file(live):
            item["same"] = True
            item["reason"] = "与补丁一致"
        else:
            txt = live.read_text(encoding="utf-8", errors="replace")
            lack = [m for m in marks if m not in txt]
            item["stale"] = bool(lack) or (src.stat().st_size > live.stat().st_size)
            item["reason"] = ("现网是旧版（缺 " + "、".join(lack) + "）" if lack
                              else f"现网 {live.stat().st_size} B / 补丁 {src.stat().st_size} B")
        out.append(item)
    return out


def restore_root_patches() -> list[str]:
    """根目录那几份 BSAI 文件按补丁本回写，只覆盖「明显更旧」的现网。

    换电脑或上游重装后，现网会被换成 4 档量化版旧管理器（约 8 KB，没有 basalt），
    补丁本是正本；这里用「缺能力标记」或「补丁更大」判定旧版再覆盖。
    反过来（现网比补丁大 / 不缺标记）只告警不写盘，绝不冲掉本机更新。
    """
    notes = []
    for item in root_patch_drift():
        if item["same"]:
            continue
        if not item["src"].is_file():
            notes.append(f"跳过 {item['live']}：补丁 {item['patch']} 不存在")
            continue
        if not item["dst"].is_file():
            item["dst"].parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item["src"], item["dst"])
            notes.append(f"补齐 {item['live']}（现网原本没有）")
            continue
        if not item.get("stale"):
            notes.append(f"告警 {item['live']}：现网比补丁新（{item['reason']}），未覆盖；"
                         f"确认是本机改的就跑 bsai-patches\\apply-patches.ps1 -Update")
            continue
        shutil.copy2(item["src"], item["dst"])
        notes.append(f"换回正本 {item['live']}（{item['reason']}）")
    return notes


# ------------------------------------------------------------------------------------------------ 主流程
def snapshot(feed: dict) -> dict:
    ctrls = controls()
    eng = engine_inventory()
    return {
        "feed": feed_versions(feed),
        "controls": [{"dir": c["dir"], "version": c["version"], "kind": c["kind"],
                      "deepseek": deepseek_supported(c["path"])} for c in ctrls],
        "engines": [{"id": e["id"], "version": e["version"], "shape": e["shape"],
                     "path": str(e["path"].relative_to(ROOT))} for e in eng],
    }


def cmd_check(args) -> int:
    feed = fetch_feed(force=args.no_cache)
    snap = snapshot(feed)
    f = snap["feed"]
    log(f"官方: app {f['app']} / control {f['control']} / engine {f['engine']} / "
        f"q4_lite {f['shapes'].get('q4_lite')} / dsv41 {f['dsv41']}")
    log("本地 control: " + ", ".join(
        f"{c['dir']}={c['version']}{'' if c['kind'] == 'bundle' else '(源码)'}{'' if c['deepseek'] else '(无ds)'}"
        for c in snap["controls"]))
    mains = [e for e in snap["engines"] if e["id"] == "strata-engine"]
    q4s = [e for e in snap["engines"] if e["id"] == "strata-q4-lite"]
    ds = [e for e in snap["engines"] if e["shape"] == "dsv41"]
    log("本地主引擎: " + ", ".join(sorted({e["version"] for e in mains}, key=ver_tuple)))
    log("本地 q4_lite: " + ", ".join(sorted({e["version"] for e in q4s}, key=ver_tuple)))
    log("本地 dsv41: " + ", ".join(sorted({e["version"] for e in ds}, key=ver_tuple)))

    todo = []
    bundles = [c for c in snap["controls"] if c["kind"] == "bundle"]
    if f["control"] and (not bundles or ver_tuple(f["control"]) > max(ver_tuple(c["version"]) for c in bundles)):
        todo.append(f"control → {f['control']}")
    if f["engine"] and ver_tuple(f["engine"]) > max([ver_tuple(e["version"]) for e in mains] or [(0,)]):
        todo.append(f"主引擎 → {f['engine']}")
    # 只关心在用的形状 + q4_lite，不把没人用的 hy4/inkling 噪音算成待办
    watched = {"q4_lite"} | {e["shape"] for e in snap["engines"] if e["shape"] and e["shape"] != "dsv41"}
    for shape in sorted(watched):
        ver = f["shapes"].get(shape)
        have = [ver_tuple(e["version"]) for e in snap["engines"] if e["shape"] == shape]
        if ver and ver_tuple(ver) > max(have or [(0,)]):
            todo.append(f"{shape} 引擎 → {ver}")
    if f["dsv41"] and ver_tuple(f["dsv41"]) > max([ver_tuple(e["version"]) for e in ds] or [(0,)]):
        todo.append(f"dsv41 引擎 → {f['dsv41']}（默认不动，需 --dsv41）")
    # 空壳 control + 角色指向空壳：这两件不报出来，就只剩管理器启动时那句看不懂的 4/8
    shells = empty_control_shells()
    if shells:
        log("空壳 control 目录（无 serve/server.py，可用 prune 清理）: "
            + ", ".join(s.name for s in shells))
    if STATE_FILE.is_file():
        try:
            st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:                 # noqa: BLE001
            st = {}
        for role, info in (st.get("roles") or {}).items():
            d = ROOT / str(info.get("control_dir") or "")
            if not (d / "serve" / "server.py").is_file():
                log(f"角色 {role} 指向不可用的 {d.name}：运行期会回落到老源码 control，"
                    f"视觉上报补丁只能命中 4/8（跑 apply --targets control 修）")
                todo.append(f"角色 {role} 重映射")
    log("待办: " + ("；".join(todo) if todo else "无，本地已是 feed 最新"))
    if args.json:
        print(json.dumps({"feed": f, "local": snap, "todo": todo}, ensure_ascii=False))
    return 0


def cmd_apply(args) -> int:
    feed = fetch_feed(force=args.no_cache)
    f = feed_versions(feed)
    actions: list[str] = []
    CACHE.mkdir(parents=True, exist_ok=True)
    dl = CACHE / "downloads"
    targets = set(args.targets or ["control", "engine", "shapes"])

    # 1) control
    ctrl_pkg = pick_package(feed, "control")
    latest_ctrl = None
    if "control" in targets and ctrl_pkg:
        ver = f["control"]
        dest = ROOT / f"Strata-{ver}"
        if dest.is_dir() and (dest / "serve" / "server.py").is_file():
            log(f"control {ver} 已在（{dest.name}）")
        else:
            url = pkg_url(feed, ctrl_pkg)
            log(f"下载 control {ver}（{ctrl_pkg.get('size', 0) / 1e6:.0f} MB）")
            arc = download(url, dl / Path(url).name, ctrl_pkg.get("sha256"), ctrl_pkg.get("size"))
            log("解包 …")
            unpack(arc, dest)
            actions.append(f"control {ver} → {dest.name}")
        latest_ctrl = dest

    # 2) 主引擎
    eng_pkg = pick_package(feed, "engine")
    if "engine" in targets and eng_pkg:
        ver = eng_pkg.get("version")
        dest = ROOT / "engines" / "engine" / f"{ver}-{PLATFORM}-{BACKEND}-{VARIANT}"
        if (dest / "engine-component.json").is_file():
            log(f"主引擎 {ver} 已在")
        else:
            url = pkg_url(feed, eng_pkg)
            log(f"下载主引擎 {ver}（{eng_pkg.get('size', 0) / 1e6:.0f} MB）")
            arc = download(url, dl / Path(url).name, eng_pkg.get("sha256"), eng_pkg.get("size"))
            unpack(arc, dest)
            actions.append(f"主引擎 {ver} → {dest.relative_to(ROOT)}")

    # 3) 形状引擎（默认只补 q4_lite，其它形状没人用不下）
    shapes = args.shapes or ["q4_lite"]
    for shape in shapes:
        pkg = pick_package(feed, "shape_engines", shape=shape)
        if not pkg:
            log(f"形状引擎 {shape}: feed 里没有 {PLATFORM}/{VARIANT} 包，跳过")
            continue
        ver = pkg.get("version")
        dest = ROOT / "engines" / "shapes" / shape / "engine" / f"{ver}-{PLATFORM}-{BACKEND}-{VARIANT}"
        if (dest / "engine-component.json").is_file():
            log(f"{shape} 引擎 {ver} 已在")
            continue
        url = pkg_url(feed, pkg)
        log(f"下载 {shape} 引擎 {ver}（{pkg.get('size', 0) / 1e6:.0f} MB）")
        arc = download(url, dl / Path(url).name, pkg.get("sha256"), pkg.get("size"))
        unpack(arc, dest)
        actions.append(f"{shape} 引擎 {ver} → {dest.relative_to(ROOT)}")

    # 3.5) 主档 run config 指到最新主引擎（否则还跑 Strata\engine 里的旧 exe）
    best_main = max((e for e in engine_inventory() if e["id"] == "strata-engine"),
                    key=lambda e: ver_tuple(e["version"]), default=None)
    if best_main and not args.no_bind:
        for note in bind_main_engine(best_main["path"]):
            log("主档引擎绑定: " + note)
            actions.append("主档引擎绑定: " + note)
        # 形状档自己的 run config（8086 的 q4_lite 等）不归主引擎管，单独跟到该形状最新版，
        # 否则升完 q4_lite 0.1.101 后 8086 还指着 0.1.100 的旧目录。
        for note in bind_shape_runs():
            log("形状档引擎绑定: " + note)
            actions.append("形状档引擎绑定: " + note)

    # 4) dsv41（默认不动：DeepSeek 档由旧 control 托管，引擎升不升都可能影响 8083）
    #    0.2.39 起 DeepSeek 引擎走 shape_engines[shape=dsv41]（0.1.91→0.1.94），
    #    顶层 dsv41 只剩 0.1.59 的老包，所以先认 shape，再退回老段。
    if args.dsv41 or "dsv41" in targets:
        pkg = pick_package(feed, "shape_engines", shape="dsv41") or pick_package(feed, "dsv41")
        if pkg:
            ver = pkg.get("version")
            dest = ROOT / "Strata" / "engine-dsv41" / f"{ver}-{PLATFORM}-{BACKEND}-{VARIANT}"
            if (dest / "engine-component.json").is_file():
                log(f"dsv41 引擎 {ver} 已在")
            else:
                url = pkg_url(feed, pkg)
                log(f"下载 dsv41 引擎 {ver}（{pkg.get('size', 0) / 1e6:.0f} MB）")
                arc = download(url, dl / Path(url).name, pkg.get("sha256"), pkg.get("size"))
                unpack(arc, dest)
                actions.append(f"dsv41 {ver} → {dest.relative_to(ROOT)}")

    # 5) 所有 control 重打 BSAI 补丁（新装的、被覆盖的、旧的统一）
    #    先算角色映射：非在用 control 版式对不上是正常的，只记一句，不该冒充告警。
    all_controls = controls()
    role_picks = {r: pick_control(all_controls, r) for r in ("main", "q4s", "deepseek")}
    in_use = {p["dir"] for p in role_picks.values() if p}
    for c in all_controls:
        notes = patch_control(c["path"], in_use=c["dir"] in in_use)
        if notes:
            log(f"{c['dir']}: " + "；".join(notes))
            actions.append(f"补丁 {c['dir']}: " + "，".join(notes))

    # 5.5) 根目录三份 BSAI 文件（管理器 / strata_manager / basalt 代理）—— 换机与重装最容易退回旧版
    for note in restore_root_patches():
        log("根目录补丁: " + note)
        actions.append("根目录补丁: " + note)

    # 5.6) 空壳 control 目录（下载中断/被清理留下的 Strata-0.1.9x，只有一个 .gitignore）
    #      roles 若指向它，运行期就得回落到老源码、补丁只命中 4/8 —— 这里直接报出来。
    shells = empty_control_shells()
    for s in shells:
        log(f"空壳 control 目录: {s.name}（无 serve/server.py，建议删除）")
        actions.append(f"空壳 control 目录: {s.name}")
    if STATE_FILE.is_file():
        try:
            old_roles = json.loads(STATE_FILE.read_text(encoding="utf-8")).get("roles") or {}
        except Exception:                 # noqa: BLE001
            old_roles = {}
        for role, info in old_roles.items():
            d = ROOT / str(info.get("control_dir") or "")
            if (d / "serve" / "server.py").is_file():
                continue
            log(f"角色 {role} 原来指向不可用的 {d.name}，已按最新完整 control 重映射")
            actions.append(f"角色 {role} 原指向空壳 {d.name}，已重映射")

    # 6) 角色映射
    roles = {}
    for role, pick in role_picks.items():
        if pick:
            roles[role] = {"control_dir": pick["dir"], "control": pick["version"],
                           "deepseek_supported": deepseek_supported(pick["path"])}
    state = {
        "schema": 1,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "feed": f,
        "roles": roles,
        "actions": actions,
        "controls": [{"dir": c["dir"], "version": c["version"], "kind": c["kind"],
                      "deepseek": deepseek_supported(c["path"])} for c in all_controls],
    }
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    log("角色映射: " + ", ".join(f"{k}→{v['control_dir']}" for k, v in roles.items()))
    log("状态已写入 " + str(STATE_FILE.relative_to(ROOT)))
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    (LOG_DIR / "upstream_sync_last.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def cmd_verify(args) -> int:
    feed = fetch_feed(force=args.no_cache)
    f = feed_versions(feed)
    checks: list[tuple[str, bool, str]] = []
    ctrls = controls()
    if not ctrls:
        log("没有任何 control 目录")
        return 1

    # 1) 所有 control 的工作台补丁一致
    app_src = PATCHES / "serve-web-app.js"
    src_sha = sha256_file(app_src) if app_src.is_file() else ""
    role_dirs = {p["dir"] for p in (pick_control(ctrls, r) for r in ("main", "q4s", "deepseek")) if p}
    for c in ctrls:
        app = c["path"] / "serve" / "web" / "app.js"
        same = app.is_file() and sha256_file(app) == src_sha
        checks.append((f"{c['dir']} 工作台 app.js", same, "与 bsai-patches 一致" if same else "被上游覆盖/缺失"))
        srv = c["path"] / "serve" / "server.py"
        txt = srv.read_text(encoding="utf-8", errors="replace") if srv.is_file() else ""
        has_marker = NATIVE_MARKER in txt
        if c["dir"] in role_dirs:
            checks.append((f"{c['dir']} 视觉上报补丁", has_marker,
                           "已打" if has_marker else "未打（q4_lite/dsv41 会谎报无视觉）"))
            csp_file = c["path"] / "serve" / "server_parts" / "engines.py"
            csp_txt = csp_file.read_text(encoding="utf-8", errors="replace") if csp_file.is_file() else ""
            has_csp = CSP_MARKER in csp_txt
            checks.append((f"{c['dir']} 画布 frame-src 放行", has_csp,
                           "已打" if has_csp else "未打（工作台 BSAI 画布会「已阻止此内容」）"))
            bcl = c["path"] / "serve" / "bsai_canvas_launch.py"
            bcl_txt = bcl.read_text(encoding="utf-8", errors="replace") if bcl.is_file() else ""
            has_bcl = (bcl.is_file() and CANVAS_MARKER in txt
                       and LAUNCHER_SRC_HINT in bcl_txt and CANVAS_URL_SRC_HINT in bcl_txt)
            checks.append((f"{c['dir']} 画布自动启动 ComfyUI", has_bcl,
                           "已打（相对路径启动器）" if has_bcl else "未打（点开画布不会自动起 ComfyUI）"))
        elif not has_marker:
            # 历史副本（角色已不指向它）版式不同属正常，不算失败项，别把它混进 ❌
            checks.append((f"{c['dir']} 视觉上报补丁（历史副本）", True, "非在用 control，跳过"))

    # 2) 每个角色都有可用 control
    for role in ("main", "q4s", "deepseek"):
        pick = pick_control(ctrls, role)
        checks.append((f"角色 {role} 有可用 control", pick is not None,
                       f"{pick['dir']} ({pick['version']})" if pick else "找不到：所有 control 都不支持该角色"))

    # 3) 引擎版本与 feed 对齐（main/q4s）
    eng = engine_inventory()
    mains = sorted({e["version"] for e in eng if e["id"] == "strata-engine"}, key=ver_tuple)
    checks.append(("主引擎对齐 feed", bool(mains) and ver_tuple(mains[-1]) >= ver_tuple(f["engine"] or "0"),
                   f"本地 {mains[-1] if mains else '-'} / feed {f['engine']}"))
    q4s = sorted({e["version"] for e in eng if e["id"] == "strata-q4-lite"}, key=ver_tuple)
    want = f["shapes"].get("q4_lite") or "0"
    checks.append(("q4_lite 引擎对齐 feed", bool(q4s) and ver_tuple(q4s[-1]) >= ver_tuple(want),
                   f"本地 {q4s[-1] if q4s else '-'} / feed {want}"))

    # 3.2) 形状档（glimmer / hy4 / nemochonk）：可选安装；装了就不能落后 feed，
    #      没装只提示一句，不算失败——用到该档时 apply --shapes <shape> 即可。
    for shape in ("glimmer", "hy4", "nemochonk"):
        want_s = f["shapes"].get(shape) or ""
        got = sorted({e["version"] for e in eng if e["id"] == f"strata-{shape}"}, key=ver_tuple)
        if not got:
            checks.append((f"{shape} 形状引擎（可选）", True,
                           f"本机未装 / feed {want_s or '-'}；要用该档再 apply --shapes {shape}"))
            continue
        checks.append((f"{shape} 形状引擎对齐 feed", bool(want_s) and ver_tuple(got[-1]) >= ver_tuple(want_s),
                       f"本地 {got[-1]} / feed {want_s or '-'}"))

    # 3.25) dsv41（DeepSeek 8083）：0.2.39 起包挪到 shape_engines[shape=dsv41]，
    #       只盯顶层老段会把 0.1.59 当"最新"，所以单独按 f["dsv41"] 核一遍。
    ds = sorted({e["version"] for e in eng if e["id"] == "strata-dsv41"}, key=ver_tuple)
    want_ds = f["dsv41"] or ""
    if not ds:
        checks.append(("dsv41 引擎（可选）", True,
                       f"本机未装 / feed {want_ds or '-'}；要用 8083 再 apply --dsv41"))
    else:
        checks.append(("dsv41 引擎对齐 feed", bool(want_ds) and ver_tuple(ds[-1]) >= ver_tuple(want_ds),
                       f"本地 {ds[-1]} / feed {want_ds or '-'}"))

    # 3.5) 换卡/换机最硬的一条：本机算力必须在引擎 fatbin 的 archs 里，驱动不能低于 min_driver
    caps_raw = nvsmi("compute_cap")
    drv_raw = nvsmi("driver_version")
    caps = {int(round(float(c) * 10)) for c in caps_raw if re.match(r"^\d+(\.\d+)?$", c)}
    drv = ver_tuple(drv_raw[0]) if drv_raw else ()
    shape_labels = [(f"{s} 形状引擎", f"strata-{s}") for s in ("glimmer", "hy4", "nemochonk")
                    if any(e["id"] == f"strata-{s}" for e in eng)]
    for label, eid in (("主引擎", "strata-engine"), ("q4_lite 引擎", "strata-q4-lite"), *shape_labels):
        same = sorted((e for e in eng if e["id"] == eid), key=lambda e: ver_tuple(e["version"]))
        if not same:
            continue
        meta = engine_meta(same[-1]["path"])
        archs = _arch_nums(meta)
        if not caps:
            checks.append((f"{label} 架构覆盖", True, "本机查不到算力（无 nvidia-smi），跳过"))
        elif not archs:
            checks.append((f"{label} 架构覆盖", True, "引擎元数据没有 archs 字段，跳过"))
        else:
            lack = sorted(caps - archs)
            checks.append((f"{label} 架构覆盖", not lack,
                           f"本机 sm_{'/'.join(map(str, sorted(caps)))} 不在引擎 {sorted(archs)} 里，"
                           f"换 cuda12 变体或旧版引擎" if lack
                           else f"本机 sm_{'/'.join(map(str, sorted(caps)))} ⊂ {sorted(archs)}"))
        min_drv = str((meta.get("min_driver") or {}).get("nvidia") or "").strip()
        if not min_drv or not drv:
            continue
        checks.append((f"{label} 驱动版本", drv >= ver_tuple(min_drv),
                       f"本机 {drv_raw[0]} / 引擎要求 ≥ {min_drv}" if drv < ver_tuple(min_drv)
                       else f"本机 {drv_raw[0]} ≥ {min_drv}"))

    # 4) 主引擎与 q4_lite 必须同时在：8080/8086 各用一套
    checks.append(("主引擎文件存在", any((e["path"] / "strata.exe").is_file() for e in eng if e["id"] == "strata-engine"),
                   "engines/engine 下"))

    # 5) 主档 run config 的 exe 必须真的指到存在的引擎（相对 Strata\ 解析）。
    #    `component:<id>` 是上游的组件引用（Control 自己解析），这里按本机 engines\ 下
    #    <id>.exe 核一遍：glimmer/nemochonk 这类形状引擎只装在 engines\shapes\<shape>\engine\，
    #    不能拿它当普通相对路径去 Strata\ 里找，否则形状档会被误报“缺失”。
    manager_dir = ROOT / "Strata"
    eng_root = ROOT / "engines"

    def _dir_ver(name):
        head = str(name).split("-")[0]
        nums = [int(x) for x in head.split(".") if x.isdigit()]
        return tuple(nums)

    def _component_exe(tok):
        name = str(tok).split(":", 1)[1].strip()
        if not name or not eng_root.is_dir():
            return None
        hits = [p for p in eng_root.rglob(name + ".exe") if p.is_file()]
        return max(hits, key=lambda p: _dir_ver(p.parent.name)) if hits else None

    missing = []
    for cfg_path in sorted(manager_dir.glob("strata-*.json")):
        if "deepseek" in cfg_path.name.lower() or ".bak" in cfg_path.name:
            continue
        try:
            exe = (json.loads(cfg_path.read_text(encoding="utf-8-sig")) or {}).get("exe")
        except Exception:                 # noqa: BLE001
            continue
        if not exe:
            continue
        exe_s = str(exe)
        if exe_s.startswith("component:"):
            if _component_exe(exe_s) is None:
                missing.append(f"{cfg_path.name}→{exe_s}（engines 下没有 "
                               f"{exe_s.split(':', 1)[1].strip()}.exe）")
            continue
        if not (manager_dir / exe_s).is_file():
            missing.append(f"{cfg_path.name}→{exe_s}")
    checks.append(("主档引擎 exe 可解析", not missing, "全部存在" if not missing else "缺失: " + "；".join(missing)))

    # 6) main 与 q4s 必须同一个 control 版本（“所有工作台同步”的硬条件）；deepseek 允许因 retired 落后
    m = pick_control(ctrls, "main")
    q = pick_control(ctrls, "q4s")
    checks.append(("main/q4s 同一 control", bool(m and q) and m["dir"] == q["dir"],
                   f"{m['dir'] if m else '-'} / {q['dir'] if q else '-'}"))

    # 7) 根目录三份 BSAI 文件必须与补丁本一致（换机 / 上游重装最容易退回旧版管理器）
    for item in root_patch_drift():
        checks.append((f"{item['live']} 与补丁一致", item["same"], item["reason"]))

    ok = all(c[1] for c in checks)
    for name, good, detail in checks:
        log(("✅ " if good else "❌ ") + f"{name}: {detail}")
    log("全部同步" if ok else "存在不同步项，见上面 ❌")

    # 状态里追加 verify 结果，供每日报告读取
    state = {}
    if STATE_FILE.is_file():
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except ValueError:
            state = {}
    state["verify"] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "ok": ok,
                       "checks": [{"name": n, "ok": g, "detail": d} for n, g, d in checks]}
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    (LOG_DIR / "upstream_verify_last.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if ok else 1


def cmd_status(args) -> int:
    if not STATE_FILE.is_file():
        log("还没有状态文件，先跑 apply")
        return 1
    state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    log(f"检查时间 {state.get('checked_at')}；feed app {state.get('feed', {}).get('app')}")
    for role, info in (state.get("roles") or {}).items():
        log(f"  {role}: {info.get('control_dir')} ({info.get('control')})")
    v = state.get("verify") or {}
    if v:
        log(f"  上次 verify {v.get('at')}: " + ("通过" if v.get("ok") else "不通过"))
    for a in state.get("actions") or []:
        log("  · " + a)
    return 0


def cmd_prune(args) -> int:
    """清理旧 control 目录：保留最新 keep 个 + 所有角色正在用的。永不删模型/引擎。"""
    state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.is_file() else {}
    keep_dirs = {info["control_dir"] for info in (state.get("roles") or {}).values()}
    ctrls = sorted(controls(), key=lambda c: ver_tuple(c["version"]), reverse=True)
    keep = {c["dir"] for c in ctrls[: args.keep]} | keep_dirs
    for c in ctrls:
        if c["dir"] in keep:
            continue
        log(f"删除旧 control {c['dir']}（{c['version']}）")
        shutil.rmtree(c["path"], ignore_errors=True)
    for s in empty_control_shells():
        log(f"删除空壳 control 目录 {s.name}")
        shutil.rmtree(s, ignore_errors=True)
    return 0


def cmd_bootstrap(args) -> int:
    """换机自适应引导：探测本机硬件 → 选对引擎变体 → 缺什么装什么 → 修 run config。

    真正的实现放在插件根的 bsai_env_bootstrap.py（ComfyUI 启动时也调它），这里只做转发，
    保证“手动一条命令”和“开机自动”走的是同一套逻辑。
    """
    import importlib.util

    path = ROOT / "bsai_env_bootstrap.py"
    spec = importlib.util.spec_from_file_location("bsai_env_bootstrap", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("bsai_env_bootstrap", mod)
    spec.loader.exec_module(mod)
    argv = ["plan" if getattr(args, "plan_only", False) else "apply"]
    if getattr(args, "no_download", False):
        argv.append("--no-download")
    if getattr(args, "upgrade", False):
        argv.append("--upgrade")
    if getattr(args, "shapes", None):
        argv += ["--shapes"] + list(args.shapes)
    if getattr(args, "json", False):
        argv.append("--json")
    return mod.main(argv)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="BSAI Strata 上游自动跟踪/同步")
    ap.add_argument("command", choices=["check", "apply", "verify", "status", "prune", "bootstrap"])
    ap.add_argument("--no-cache", action="store_true", help="忽略 1 小时 feed 缓存")
    ap.add_argument("--targets", nargs="*", help="apply 只做这些：control engine shapes dsv41")
    ap.add_argument("--shapes", nargs="*", help="要同步的形状引擎（默认只 q4_lite）")
    ap.add_argument("--dsv41", action="store_true", help="连 dsv41 引擎一起升（默认不动）")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-bind", action="store_true", help="不改主档 run config 的 exe")
    ap.add_argument("--no-download", action="store_true", help="bootstrap 只修本地，不下载")
    ap.add_argument("--plan-only", action="store_true", help="bootstrap 只算计划，不动盘")
    ap.add_argument("--upgrade", action="store_true", help="bootstrap 连已能跑的档一起升到 feed 最新")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--keep", type=int, default=3)
    args = ap.parse_args(argv)
    return {"check": cmd_check, "apply": cmd_apply, "verify": cmd_verify,
            "status": cmd_status, "prune": cmd_prune, "bootstrap": cmd_bootstrap}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
