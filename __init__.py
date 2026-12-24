"""BSAI-LLM-Strata entry point."""
from .strata_manager import (
    NODE_CLASS_MAPPINGS,
    NODE_DISPLAY_NAME_MAPPINGS,
    StrataManager,
    NemotronManager,
    DEFAULT_STRATA_BASE_URL,
    DEFAULT_STRATA_MODEL,
    NEMOTRON_BASE_URL,
)

WEB_DIRECTORY = "./web"

import logging
log = logging.getLogger(__name__)


def _register_routes():
    try:
        import server as _server
        ps = _server.PromptServer.instance
        if ps is None:
            return
        routes = ps.routes
        from aiohttp import web

        async def health(request):
            h = StrataManager.health()
            install = StrataManager.find_install()
            return web.json_response({
                "ok": h.get("ok"),
                "detail": h,
                "install_dir": install,
                "run_scripts": StrataManager.list_run_scripts(),
                "endpoint": DEFAULT_STRATA_BASE_URL,
            })

        async def start(request):
            # Only this install's own run-*.bat files can be launched: the quant label
            # picks one of them, and a caller-supplied path is never passed through.
            quant = request.query.get("quant")
            script = StrataManager._bat_for_quant(quant) if quant else None
            return web.json_response(StrataManager.start(run_script=script))

        async def nemotron_health(request):
            h = NemotronManager.health()
            return web.json_response({
                "ok": h.get("ok"),
                "detail": h,
                "endpoint": NEMOTRON_BASE_URL,
                "engine": NemotronManager.find_engine(),
                "model": NemotronManager.find_model(),
                "mmproj": NemotronManager.find_mmproj(),
            })

        async def nemotron_start(request):
            ok, msg = NemotronManager.ensure_running()
            return web.json_response({"ok": ok, "message": msg, "endpoint": NEMOTRON_BASE_URL})

        async def nemotron_models(request):
            return web.json_response({"models": NemotronManager.models()})

        async def nemotron_stop(request):
            return web.json_response(NemotronManager.stop())

        for method, path, handler in [
            ("GET", "/bsai/strata/health", health),
            ("GET", "/bsai/strata/start", start),
            ("GET", "/bsai/nemotron/health", nemotron_health),
            ("GET", "/bsai/nemotron/start", nemotron_start),
            ("GET", "/bsai/nemotron/models", nemotron_models),
            ("GET", "/bsai/nemotron/stop", nemotron_stop),
        ]:
            try:
                existing = [r for r in routes
                            if getattr(r, "path", None) == path and getattr(r, "method", None) == method]
                if not existing:
                    routes.route(method, path)(handler)
            except Exception:
                pass
        log.info("[BSAI-LLM-Strata] routes mounted: /bsai/strata/health|start, /bsai/nemotron/*")
    except Exception as e:
        log.warning("[BSAI-LLM-Strata] route mount deferred: %s", e)


_register_routes()


def _generate_strata_launcher():
    """Regenerate the BSAI_Strata service launcher at ComfyUI start-up.

    The launcher sits next to the launcher exe of the portable package and uses only
    relative paths, so a double click starts the service manually. The plugin never
    downloads or starts anything at load time.
    """
    try:
        StrataManager.ensure_bsai_launcher()
    except Exception as e:
        log.warning(f"[BSAI-LLM-Strata] launcher generation skipped: {e}")


_generate_strata_launcher()


def _bootstrap_environment():
    """换机自适应：后台补 control / 引擎、修 run config 的引擎绑定与显存参数、避让端口。

    只碰插件自己目录（engines/、Strata-*/、Strata\\*.json、根目录 strata-*-run-*.json）；
    不碰启动器、不写环境变量、不动 ComfyUI 主程序。默认延后 8 秒、后台线程执行，
    ComfyUI 启动不受影响；`BSAI_STRATA_AUTOHEAL=0` 可关掉，两次自动跑最小间隔 6 小时。
    """
    try:
        from .bsai_env_bootstrap import start_background
        start_background("comfyui-startup")
    except Exception as e:
        log.warning(f"[BSAI-LLM-Strata] env bootstrap skipped: {e}")


_bootstrap_environment()


__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY",
           "StrataManager", "NemotronManager", "DEFAULT_STRATA_BASE_URL",
           "DEFAULT_STRATA_MODEL", "NEMOTRON_BASE_URL"]
