"""Qwen4 视觉请求 -> 本机 8084 llama-server 的 HTTP 后端。

背景：本机 `python\\Lib\\site-packages\\llama_cpp` 是 llama_cpp_python 0.3.38 的标准
abetlen 构建 —— 它能加载 qwen4 架构的 GGUF（实测 n_vocab=248320），但：
  1. `llama_chat_format` 里没有 Qwen4 / Qwen3VL 的 chat handler（只有 10 个 handler）；
  2. `llama_cpp.py` 里没有任何 mtmd 符号（mtmd.dll 存在，但 Python 侧没包出来）。
所以任何走 Python 绑定的视觉节点都看不到图。这里改成把请求转发给 8084 的
llama-server（b12977，原生支持 `--mmproj` + MTP），接口按 OpenAI 兼容格式。

只实现这些节点实际用到的成员：create_chat_completion / reset / close / __del__，
外加少量哑属性（n_tokens、is_hybrid、_ctx、_model）让下游代码不炸。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

_QWEN4_HOST = os.environ.get("BSAI_QWEN4_HOST", "127.0.0.1")
_QWEN4_PORT = int(os.environ.get("BSAI_QWEN4_PORT", "8084"))
_DEFAULT_TIMEOUT = float(os.environ.get("BSAI_QWEN4_HTTP_TIMEOUT", "900"))
# 8084 冷启动实测约 250 s（模型 mmap + mmproj + MTP 预读），留到 420 s
_STARTUP_WAIT = float(os.environ.get("BSAI_QWEN4_HTTP_WAIT", "420"))

# 下游可能塞这些 llama_cpp 专属参数，llama-server 不认
_DROP_KEYS = {
    "chat_template_kwargs", "reasoning", "repeat_last_n", "logits_processor",
    "grammar", "image_min_tokens", "image_max_tokens", "clip_model_path",
    "force_reasoning", "enable_thinking", "echo", "logprobs", "top_logprobs",
    "n", "best_of", "mirostat", "mirostat_tau", "mirostat_eta", "tfs_z",
    "typical_p", "frequency_penalty", "presence_penalty", "logit_bias",
    "min_tokens", "max_tokens_", "cache_prompt", "sample_fmt",
}


class _DummyCtx:
    """让 llama_cpp 的 `llm._ctx.memory_clear(True)` 之类调用静默通过。"""

    def memory_clear(self, *a, **k):
        return None

    def __getattr__(self, name):
        return lambda *a, **k: None


class Qwen4HTTPBackend:
    """鸭子类型替代 llama_cpp.Llama，把 chat 请求发到 8084。"""

    is_hybrid = False
    _hybrid_cache_mgr = None
    n_tokens = 0

    def __init__(self, base_url=None, model=None, model_name=None, timeout=None, autostart=True, verbose=True):
        self.base_url = (base_url or f"http://{_QWEN4_HOST}:{_QWEN4_PORT}/v1").rstrip("/")
        # 服务端只有一个 Qwen4 模型，model 字段只用于日志定位，传什么都行
        self.model = model or model_name or "qwen4-35b-a3b"
        self.timeout = timeout or _DEFAULT_TIMEOUT
        self.verbose = verbose
        self._ctx = _DummyCtx()
        self._model = object()
        self._started = False
        if autostart:
            self._ensure_server()

    # ---------- 服务可用性 ----------
    @property
    def _root(self):
        return self.base_url[: -len("/v1")] if self.base_url.endswith("/v1") else self.base_url

    def _health(self, timeout=3.0):
        try:
            with urllib.request.urlopen(self._root + "/health", timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace") or "{}")
        except Exception:
            return None

    def _ready(self, h):
        """8084 的 llama-server /health 只回 {"status":"ok"}；strata 侧才带 loaded。"""
        if not h:
            return False
        if h.get("status") == "ok" or h.get("loaded") is True:
            return True
        return False

    def _wait_loaded(self, deadline, poll=3.0):
        """轮询 /health 直到就绪，冷启动（首次约 250 s）不再假超时。"""
        while time.time() < deadline:
            h = self._health()
            if self._ready(h):
                return h
            time.sleep(poll)
        return None

    def _ensure_server(self):
        h = self._health()
        if self._ready(h) and h.get("images"):
            self._log(f"复用已运行的 Qwen4 引擎 @{self._root}")
            return True
        if self._ready(h):
            self._log(f"Qwen4 引擎在跑（{h}），直接使用")
            return True
        # 尝试用插件里的管理器拉起 8084
        try:
            import sys
            cn = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            plugin = os.path.join(cn, "BSAI-LLM-Strata")
            if plugin not in sys.path:
                sys.path.insert(0, plugin)
            import strata_manager as sm  # type: ignore
            self._log(f"启动 Qwen4 引擎（8084，冷启动约 250 秒，最多等 {int(_STARTUP_WAIT)}s）…")
            ok, msg = sm.Qwen4Manager.ensure_running(wait_timeout=_STARTUP_WAIT)
            self._log(f"启动结果: {ok} {msg}")
            self._started = bool(ok)
        except Exception as e:
            self._log(f"自动启动 8084 抛错（{type(e).__name__}: {e}），改为轮询 /health")
        # 不管管理器怎么答，都以 /health 的实际状态为准
        deadline = time.time() + _STARTUP_WAIT
        h = self._wait_loaded(deadline)
        if h:
            self._log(f"8084 已就绪：{h}")
            return True
        self._log(f"等待 {int(_STARTUP_WAIT)}s 仍未就绪，请求会失败")
        return False

    def _log(self, msg):
        if self.verbose:
            print(f"[Qwen4-HTTP] {msg}", flush=True)

    # ---------- 主接口 ----------
    def create_chat_completion(self, messages=None, **kwargs):
        if not messages:
            raise ValueError("Qwen4HTTPBackend.create_chat_completion 需要 messages")

        payload = {
            "model": kwargs.pop("model", None) or self.model,
            "messages": messages,
            "stream": False,
        }
        for k in ("max_tokens", "temperature", "top_p", "top_k", "min_p",
                  "repeat_penalty", "presence_penalty", "seed", "stop"):
            if k in kwargs and kwargs[k] is not None:
                payload[k] = kwargs[k]
        if isinstance(payload.get("seed"), int) and payload["seed"] < 0:
            payload.pop("seed")
        if isinstance(payload.get("stop"), str):
            payload["stop"] = [payload["stop"]]
        rf = kwargs.get("response_format")
        if isinstance(rf, dict):
            payload["response_format"] = rf
        for k in list(kwargs):
            if k in _DROP_KEYS or k in payload:
                kwargs.pop(k, None)

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        url = self.base_url + "/chat/completions"
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        started = time.perf_counter()
        for attempt in (1, 2):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = json.loads(r.read().decode("utf-8", "replace"))
                break
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:500]
                raise RuntimeError(f"Qwen4 HTTP {e.code}: {detail}") from None
            except urllib.error.URLError as e:
                if attempt == 1:
                    self._log(f"连接失败（{e.reason}），检查/拉起 8084 后重试…")
                    self._ensure_server()
                    continue
                raise RuntimeError(f"连不上 Qwen4 引擎 {self.base_url}（{e.reason}）；请确认 8084 在跑") from None

        usage = data.get("usage") or {}
        self._log(
            "用时 %.1fs，prompt=%s completion=%s" % (
                time.perf_counter() - started,
                usage.get("prompt_tokens"), usage.get("completion_tokens"),
            )
        )
        self.n_tokens = int(usage.get("prompt_tokens") or 0)
        return data

    # ---------- 兼容桩 ----------
    def reset(self):
        return None

    def close(self):
        """释放本后端拉起的 Qwen4(8084) 引擎；复用外部实例时不强杀。

        仅当本后端经 Qwen4Manager.ensure_running 拉起过（self._started=True），
        才调 Qwen4Manager.stop() 终止进程树；外部已运行的复用实例保持不动。
        """
        if not getattr(self, "_started", False):
            return
        try:
            import sys as _sys
            _sm = _sys.modules.get("strata_manager")
            if _sm is None:
                import importlib.util as _ilu
                _p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "..", "BSAI-LLM-Strata", "strata_manager.py")
                if os.path.exists(_p):
                    _spec = _ilu.spec_from_file_location("strata_manager", _p)
                    _sm = _ilu.module_from_spec(_spec)
                    _spec.loader.exec_module(_sm)
            if _sm is not None and hasattr(_sm, "Qwen4Manager"):
                try:
                    _sm.Qwen4Manager.stop()
                except Exception as _se:
                    print(f"[Qwen4-HTTP] Qwen4Manager.stop() skipped: {type(_se).__name__}: {_se}")
        except Exception as e:
            print(f"[Qwen4-HTTP] close stop engine skipped: {type(e).__name__}: {e}")

    def __del__(self):
        pass

    def tokenize(self, text, **kwargs):
        try:
            body = json.dumps({"content": text}).encode()
            req = urllib.request.Request(self.base_url + "/tokenize", data=body,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode())["tokens"]
        except Exception:
            return []

    def detokenize(self, tokens, **kwargs):
        try:
            body = json.dumps({"tokens": list(tokens)}).encode()
            req = urllib.request.Request(self.base_url + "/detokenize", data=body,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode())["content"].encode()
        except Exception:
            return b""

    def n_ctx(self):
        try:
            h = self._health() or {}
            return int(h.get("max_context") or 0)
        except Exception:
            return 0

    def n_vocab(self):
        return 0

    def __call__(self, *a, **k):
        return self.create_chat_completion(*a, **k)


def is_qwen4_model(path_or_name) -> bool:
    """按路径/文件名判断是不是 Qwen4 系列（GGUF 架构名 qwen4exp / 目录 Qwen4-...）。"""
    try:
        s = str(path_or_name).replace("\\", "/").lower()
    except Exception:
        return False
    return "qwen4" in s