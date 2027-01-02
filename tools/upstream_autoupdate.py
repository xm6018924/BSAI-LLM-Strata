"""BSAI Strata 上游自动更新模块（0.2.49 起随插件内置）。

设计口径（与 UPSTREAM-WATCH.md、tools\\upstream_sync.py 一致）：

  * 只写引擎/补丁/配置，**绝不启动、绝不重启、绝不杀任何进程**。
    管理器在后台线程里调本模块；本模块自己只做「下载 → 解包 → 打补丁 → 重绑 → 校验」。
  * 引擎目录按版本并存（engines\\engine\\<ver>-...、engines\\shapes\\<shape>\\engine\\<ver>-...），
    新版本永远解到新目录，不会覆盖正在跑的那份二进制；因此「渲染中也能安，
    下一次启动才吃到新引擎」。
  * 角色映射（main/q4s/deepseek 指哪个 control）与 run config 里的 exe 也只在
    下次启动生效 —— 同样不影响当前进程。
  * 没有新版本时什么都不做（不打补丁、不重绑、不写 state），避免无意义抖动。

用法：
  python tools\\upstream_autoupdate.py run                # 检查→有新版就装（管理器定时调用）
  python tools\\upstream_autoupdate.py run --dry-run      # 只算计划，不动盘
  python tools\\upstream_autoupdate.py run --stage-only   # 只下载解包，不改角色/不改 run config
  python tools\\upstream_autoupdate.py status            # 看上次结果（也可 GET /upstream）

环境变量（默认值写在代码里，不需要外部脚本传）：
  BSAI_STRATA_AUTOUPDATE=0|1                 总开关，默认 1
  BSAI_STRATA_AUTOUPDATE_HOURS=6             检查间隔（小时）
  BSAI_STRATA_AUTOUPDATE_TARGETS=...         目标，默认 "control engine shapes dsv41"
  BSAI_STRATA_AUTOUPDATE_SHAPES=...          形状引擎，默认 "q4_lite glimmer hy4 nemochonk"
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import upstream_sync as us  # noqa: E402  （同目录正本，自动更新只做编排不改它的逻辑）

ROOT = us.ROOT
CACHE = us.CACHE
LOG_DIR = us.LOG_DIR
LAST_JSON = LOG_DIR / "upstream_autoupdate_last.json"
LOG_FILE = LOG_DIR / "upstream_autoupdate.log"
LOCK_FILE = CACHE / "autoupdate.lock"
LOCK_STALE_SEC = 3 * 3600

DEFAULT_TARGETS = ("control", "engine", "shapes", "dsv41")
DEFAULT_SHAPES = ("q4_lite", "glimmer", "hy4", "nemochonk")


def log(msg: str) -> None:
    line = f"[autoupdate] {msg}"
    print(line, flush=True)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def _env_targets() -> list[str]:
    raw = (os.environ.get("BSAI_STRATA_AUTOUPDATE_TARGETS") or "").strip()
    return [t for t in raw.split() if t] if raw else list(DEFAULT_TARGETS)


def _env_shapes() -> list[str]:
    raw = (os.environ.get("BSAI_STRATA_AUTOUPDATE_SHAPES") or "").strip()
    return [s for s in raw.split() if s] if raw else list(DEFAULT_SHAPES)


# ------------------------------------------------------------------------------- 单实例锁
def _lock_acquire() -> bool:
    CACHE.mkdir(parents=True, exist_ok=True)
    if LOCK_FILE.is_file():
        try:
            info = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
            age = time.time() - float(info.get("at") or 0)
        except Exception:                 # noqa: BLE001 - 坏锁当过期
            age = LOCK_STALE_SEC + 1
        if age < LOCK_STALE_SEC:
            return False
    LOCK_FILE.write_text(json.dumps({"pid": os.getpid(), "at": time.time()}), encoding="utf-8")
    return True


def _lock_release() -> None:
    try:
        LOCK_FILE.unlink()
    except OSError:
        pass


# ------------------------------------------------------------------------------- 计划
def _best_local(eid: str) -> str:
    eng = [e for e in us.engine_inventory() if e["id"] == eid]
    return max((e["version"] for e in eng), key=us.ver_tuple, default="")


def _shape_eid(shape: str) -> str:
    """engine-component.json 里的组件 id：q4_lite 是 strata-q4-lite（连字符），
    其它形状是 strata-glimmer/hy4/nemochonk。写死一字不差，否则形状档会被当成未装。"""
    return "strata-q4-lite" if shape == "q4_lite" else f"strata-{shape}"


def plan(feed: dict | None = None, targets: list[str] | None = None,
         shapes: list[str] | None = None) -> dict:
    """算「本机哪些包落后 feed」。只读，不动盘。"""
    feed = feed or us.fetch_feed()
    f = us.feed_versions(feed)
    targets = targets if targets is not None else _env_targets()
    shapes = shapes if shapes is not None else _env_shapes()
    behind: list[dict] = []

    def lag(kind: str, name: str, want: str, got: str) -> None:
        if want and us.ver_tuple(got or "0") < us.ver_tuple(want):
            behind.append({"kind": kind, "name": name, "want": want, "got": got or "-"})

    if "control" in targets:
        ctrls = us.controls()
        best = max((c["version"] for c in ctrls if c["kind"] == "bundle"),
                   key=us.ver_tuple, default="")
        lag("control", "control(bundle)", f.get("control", ""), best)

    if "engine" in targets:
        lag("engine", "主引擎", f.get("engine", ""), _best_local("strata-engine"))

    if "shapes" in targets:
        for shape in shapes:
            pkg = us.pick_package(feed, "shape_engines", shape=shape)
            ver = (pkg or {}).get("version") or f["shapes"].get(shape) or ""
            eid = _shape_eid(shape)
            got = _best_local(eid)
            # 本机没装的形状档不主动铺（省盘），装了才跟
            if got:
                lag("shape", shape, ver, got)

    if "dsv41" in targets:
        lag("dsv41", "dsv41", f.get("dsv41", ""), _best_local("strata-dsv41"))

    return {"app": f.get("app"), "feed": f, "targets": targets, "shapes": shapes,
            "behind": behind}


# ------------------------------------------------------------------------------- 执行
def _run_sync_apply(targets: list[str], shapes: list[str], stage_only: bool) -> int:
    ns = argparse.Namespace(
        command="apply",
        no_cache=True,
        targets=list(targets),
        shapes=list(shapes),
        dsv41=("dsv41" in targets),
        no_bind=stage_only,
        force=False,
        json=False,
    )
    return us.cmd_apply(ns)


def _run_sync_verify() -> int:
    return us.cmd_verify(argparse.Namespace(no_cache=True, json=False))


def run(dry_run: bool = False, stage_only: bool = False, quiet: bool = False) -> dict:
    started = time.time()
    if not _lock_acquire():
        if not quiet:
            log("另一个自动更新在跑（锁未过期），本轮跳过")
        return {"ok": True, "skipped": "locked"}

    result = {
        "schema": 1,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ok": True,
        "dry_run": bool(dry_run),
        "stage_only": bool(stage_only),
        "feed_app": "",
        "behind": [],
        "actions": [],
        "verify_ok": None,
        "seconds": 0.0,
        "error": "",
    }
    try:
        feed = us.fetch_feed(force=True)
        p = plan(feed)
        result["feed_app"] = p["app"]
        result["behind"] = p["behind"]
        if not quiet:
            log(f"feed app {p['app']}；" + (
                "本机已全部对齐" if not p["behind"] else
                "落后项: " + "，".join(f"{b['name']} {b['got']}→{b['want']}" for b in p["behind"])))
        if not p["behind"]:
            result["seconds"] = round(time.time() - started, 1)
            return result
        if dry_run:
            result["actions"] = ["dry-run：未下载未写盘"]
            result["seconds"] = round(time.time() - started, 1)
            return result

        rc = _run_sync_apply(p["targets"], p["shapes"], stage_only)
        result["actions"] = _read_actions()
        if rc != 0:
            result["ok"] = False
            result["error"] = f"apply 退出码 {rc}"
            return result

        vrc = _run_sync_verify()
        result["verify_ok"] = (vrc == 0)
        # 可选形状档（glimmer/hy4/nemochonk/dsv41）落后只作提示，不算失败
        result["ok"] = True
        if not quiet:
            log("verify " + ("通过" if vrc == 0 else "有不同步项（见 _logs/upstream_verify_last.json）"))
        return result
    except Exception as e:                # noqa: BLE001 - 自动任务不许把管理器带崩
        result["ok"] = False
        result["error"] = f"{type(e).__name__}: {e}"
        if not quiet:
            log("失败: " + result["error"])
        return result
    finally:
        result["seconds"] = round(time.time() - started, 1)
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            LAST_JSON.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
        _lock_release()


def _read_actions() -> list[str]:
    try:
        st = json.loads(us.STATE_FILE.read_text(encoding="utf-8"))
        return [str(a) for a in (st.get("actions") or [])][:40]
    except Exception:                     # noqa: BLE001
        return []


def status() -> dict:
    out: dict = {"last": None, "state": None}
    try:
        out["last"] = json.loads(LAST_JSON.read_text(encoding="utf-8"))
    except Exception:                     # noqa: BLE001
        pass
    try:
        st = json.loads(us.STATE_FILE.read_text(encoding="utf-8"))
        out["state"] = {
            "checked_at": st.get("checked_at"),
            "feed_app": (st.get("feed") or {}).get("app"),
            "roles": st.get("roles"),
            "verify": (st.get("verify") or {}).get("ok"),
        }
    except Exception:                     # noqa: BLE001
        pass
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="BSAI Strata 上游自动更新（只装不停服务）")
    ap.add_argument("command", nargs="?", default="run", choices=["run", "status", "plan"])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--stage-only", action="store_true", help="只下载解包，不改角色映射与 run config")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.command == "status":
        data = status()
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    if args.command == "plan":
        p = plan()
        if args.json:
            print(json.dumps(p, ensure_ascii=False, indent=2))
        else:
            for b in p["behind"]:
                print(f"{b['name']}: 本机 {b['got']} → feed {b['want']}")
            if not p["behind"]:
                print("本机已全部对齐 feed")
        return 0

    res = run(dry_run=args.dry_run, stage_only=args.stage_only, quiet=args.quiet)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        n = len(res.get("behind") or [])
        print(f"feed {res.get('feed_app')} · 落后 {n} 项 · "
              f"{'成功' if res.get('ok') else '失败'} · {res.get('seconds')}s"
              + (f" · {res.get('error')}" if res.get("error") else "")
              + (f" · {res.get('skipped')}" if res.get("skipped") else ""))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
