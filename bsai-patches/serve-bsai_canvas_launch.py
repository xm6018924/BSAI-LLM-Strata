"""BSAI Super Canvas超级画布：点开工作台左侧「BSAI Super Canvas超级画布」时，按需把本机 ComfyUI 拉起来。

浏览器起不了进程，所以由工作台后端（serve）代起。本模块只对外暴露一个 `handle(handler, path)`，
由 `server.py` 里带 `# BSAI: canvas launcher` 标记的那句钩子调用（do_GET / _post 各一处）。

口径（以后所有 BSAI 相关默认都按这个来）：**一律相对路径 / 本机地址**
    LAUNCHER   = ".\\BSAI Super Canvas超级画布.bat"      （画布专用启动器，只给 iframe 用，不弹独立浏览器）
    CANVAS_URL = "http://127.0.0.1:8181/"

相对路径的基准**不是进程 cwd**（工作台可能从任何目录启动），而是从本文件往上找「含这个 bat 的目录」，
也就是 kano 整合包根：整包搬到别的盘、目录改名，都还成立，不用改任何配置。

接口：
    GET  /api/bsai/canvas/config   启动器相对路径 + 画布地址 + 是否在跑（前端用它决定要不要拉起）
    GET  /api/bsai/canvas/status   只探测端口，不起进程
    POST /api/bsai/canvas/launch   端口没开就起启动器；返回 state=up|starting|error
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

LAUNCHER = ".\\BSAI Super Canvas超级画布.bat"
CANVAS_URL = "http://127.0.0.1:8181/"
READY_TIMEOUT = 420          # 前端最长等多久（秒），只是回给前端的建议值
LAUNCH_COOLDOWN = 20.0       # 连点「打开/刷新」不会重复起
LOG_REL = "_logs/bsai_canvas_launch.log"
# 可选：在同目录放一个 bsai_canvas_launch.json（{"launcher": ".\\xxx.bat", "url": "http://127.0.0.1:8181/"}）
# 就能改口径而不用重启 serve —— 每次调用都现读，找不到就用上面的代码默认值。
OVERRIDE_REL = "bsai_canvas_launch.json"

ROUTES = ("/api/bsai/canvas/config", "/api/bsai/canvas/status", "/api/bsai/canvas/launch")

_lock = threading.Lock()
_proc = None
_proc_log = None
_launched_at = 0.0
_log_path = ""


def overrides() -> dict:
    p = Path(__file__).resolve().with_name(OVERRIDE_REL)
    try:
        if p.is_file():
            d = json.loads(p.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
    except Exception:                     # noqa: BLE001
        pass
    return {}


def settings() -> tuple[str, str]:
    """(启动器相对路径, 画布地址)：JSON 覆盖优先，否则用模块常量。"""
    d = overrides()
    return (str(d.get("launcher") or LAUNCHER), str(d.get("url") or CANVAS_URL))


def launcher_name() -> str:
    return Path(settings()[0]).name


def base_dir() -> Path:
    """相对路径的基准目录：往上找含启动器的那一层（kano 整合包根）。"""
    here = Path(__file__).resolve()
    want = launcher_name()
    for p in here.parents:
        try:
            if (p / want).is_file():
                return p
        except OSError:
            continue
    parents = here.parents
    return parents[5] if len(parents) > 5 else here.parent   # <根>\ComfyUI\custom_nodes\<插件>\Strata-x\serve\


def launcher_path() -> Path:
    return base_dir() / launcher_name()


def target() -> tuple[str, int]:
    u = urlsplit(settings()[1])
    return (u.hostname or "127.0.0.1"), int(u.port or (443 if u.scheme == "https" else 80))


def probe(timeout: float = 0.5) -> bool:
    """端口通不通（ComfyUI 不带 CORS 头，探 socket 比探 HTTP 稳）。"""
    host, port = target()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _proc_alive() -> bool:
    p = _proc
    if p is None:
        return False
    try:
        return p.poll() is None
    except Exception:                     # noqa: BLE001
        return False


def _tail(text: str, limit: int = 400) -> str:
    text = (text or "").strip()
    return text[-limit:]


def snapshot() -> dict:
    bat = launcher_path()
    rel, url = settings()
    return {
        "url": url,
        "launcher": rel,
        "launcher_abs": str(bat),
        "launcher_exists": bat.is_file(),
        "base": str(base_dir()),
        "running": probe(),
        "launching": _proc_alive(),
        "log": _log_path,
        "ready_timeout": READY_TIMEOUT,
    }


def launch() -> dict:
    """端口没开就按相对路径启动器起 ComfyUI；已在跑 / 正在起都直接回报状态。"""
    global _proc, _proc_log, _launched_at, _log_path

    if probe():
        out = snapshot()
        out["state"] = "up"
        out["reason"] = "ComfyUI 已在运行"
        return out

    with _lock:
        if _proc_alive() and (time.time() - _launched_at) < LAUNCH_COOLDOWN:
            out = snapshot()
            out["state"] = "starting"
            out["reason"] = "上一次启动还在进行中"
            return out

        bat = launcher_path()
        if not bat.is_file():
            out = snapshot()
            out["state"] = "error"
            out["reason"] = f"找不到启动器 {settings()[0]}（相对基准 {base_dir()}）"
            return out

        log = base_dir() / Path(LOG_REL)
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        # bat 自己会 `cd /d "%~dp0"`；输出全进日志，起不来能查。
        # 注意别用 DETACHED_PROCESS：cmd.exe 没有控制台会立刻退出（连重定向文件都不建），表现就是
        # 「已拉起但端口永远不开」。CREATE_NO_WINDOW 给一个隐藏控制台，cmd 才能把 bat 跑到底。
        flags = 0
        if os.name == "nt":
            flags = 0x08000000 | 0x00000200        # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        try:
            logf = open(str(log), "ab", buffering=0)
        except OSError:
            logf = None
        try:
            # 必须整条命令行传字符串：传 list 时 Popen 会给每个参数再套一层引号，
            # cmd 收到的是 '"C:\...bat"'，报「不是内部或外部命令」，端口永远不开。
            proc = subprocess.Popen(
                f'cmd.exe /c call "{bat}"',
                cwd=str(bat.parent),
                stdin=subprocess.DEVNULL,
                stdout=logf or subprocess.DEVNULL,
                stderr=subprocess.STDOUT if logf else subprocess.DEVNULL,
                creationflags=flags,
                close_fds=True,
                # 启动器末尾的 pause 只在「人双击」时需要（否则窗口一闪而过看不到报错），
                # 这里由工作台拉起，带标记让它不要停住等按键。
                env=dict(os.environ, BSAI_CANVAS_NO_PAUSE="1"),
            )
        except OSError as e:
            if logf:
                logf.close()
            out = snapshot()
            out["state"] = "error"
            out["reason"] = f"启动失败：{e}"
            return out

        _proc = proc
        _proc_log = logf                  # 留住句柄，别让 GC 关掉子进程的输出
        _launched_at = time.time()
        _log_path = str(log)
        out = snapshot()
        out["state"] = "starting"
        out["pid"] = proc.pid
        out["reason"] = "已按相对路径启动器拉起 ComfyUI"
        return out


def handle(handler, path: str) -> bool:
    """server.py 的钩子入口：命中画布接口就自己回包，返回 True 表示已处理。"""
    if path not in ROUTES:
        return False
    try:
        if path == "/api/bsai/canvas/launch":
            method = (getattr(handler, "command", "") or "GET").upper()
            if method != "POST":
                handler._json(405, {"ok": False, "error": {"message": "use POST"}})
                return True
            # 先把 body 读掉，避免 keep-alive 连接上残留
            try:
                n = int(handler.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                n = 0
            if n > 0:
                try:
                    handler.rfile.read(min(n, 65536))
                except Exception:         # noqa: BLE001
                    pass
            out = launch()
            out["ok"] = out.get("state") != "error"
            if out.get("state") == "error":
                out["error"] = {"message": out.get("reason") or "launch failed"}
            handler._json(200 if out.get("ok") else 500, out)
            return True

        out = snapshot()
        out["ok"] = True
        handler._json(200, out)
        return True
    except Exception as e:                # noqa: BLE001  —— 画布接口再坏也不能让工作台 500 崩页
        try:
            handler._json(500, {"ok": False, "error": {"message": f"bsai canvas launcher: {e}"}})
        except Exception:                 # noqa: BLE001
            pass
        return True


if __name__ == "__main__":                # 手工自检：python bsai_canvas_launch.py [launch]
    import sys

    act = (sys.argv[1] if len(sys.argv) > 1 else "config").lower()
    print(json.dumps(launch() if act == "launch" else snapshot(), ensure_ascii=False, indent=2))
