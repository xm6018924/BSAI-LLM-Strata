# -*- coding: utf-8 -*-
"""BSAI 工作台 for Seppia。

seppia.exe serve 自带的页面是引擎自己的控制台，不是 BSAI 工作台，也没有 BSAI 工作台
要吃的 /metrics（JSON 版，不是 Prometheus 文本）。这里在 8093 上起一个薄代理：

  /                  -> 直接吐 BSAI 工作台静态页（复用 Strata\\serve\\web，带全部 BSAI 补丁）
  /metrics           -> 本代理自己合成 BSAI 工作台要的 JSON（live / hardware / engine），
                        GPU 走 nvidia-smi，tok/s 由真实 /v1/chat/completions 的耗时算
  /v1/*、/health 等   -> 反向代理到真正跑模型的 seppia 引擎（默认 8094）
流式请求（stream=true / Accept: text/event-stream）按 SSE 逐块转发，不整包缓冲。

这样节点/客户端仍然只认 8093，浏览器看到的是 BSAI 工作台那套皮肤与真实指标。
"""
from __future__ import annotations

import http.client
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM_HOST = "127.0.0.1"
UPSTREAM_PORT = int(os.environ.get("BSAI_SEPPIA_ENGINE_PORT", "8094"))
WEB_DIR = os.environ.get("BSAI_SEPPIA_WEB", "")
PORT = int(os.environ.get("BSAI_SEPPIA_UI_PORT", "8093"))
# 视觉能力由管理器在拉起代理时按 SeppiaManager.vision_enabled() 注入；
# 引擎自己的 /health 不带 images 字段，工作台靠这个布尔决定图片发不发。
IMAGES_ENABLED = os.environ.get("BSAI_SEPPIA_IMAGES", "0") == "1"

STUB_JSON = {
    "/config": {},
    "/settings": {},
    "/mcp": {"servers": []},
    "/api/mcp": {"servers": []},
    "/stats": {},
}

# BSAI 工作台的 /metrics 要 JSON（app.js 里 fetch("metrics").json()），
# 不是 Prometheus 文本；seppia 没有这一层，只能由代理按真实请求现算。
_STAT = {
    "lock": threading.Lock(),
    "inflight": 0,
    "requests": [],
    "tok_s": None,
    "started": time.time(),
}
_GPU_EXTRA = {"power_limit": None, "pcie_gen": None, "pcie_width": None, "name": ""}


def _gpu_sample():
    """nvidia-smi 取 GPU 实时量；psutil 取 CPU。取不到的字段留 null，不编数。"""
    out = {}
    try:
        r = subprocess.run(
            ["nvidia-smi",
             "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,"
             "power.draw,power.limit,pcie.link.gen.current,pcie.link.width.current",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4)
        lines = [ln for ln in (r.stdout or "").strip().splitlines() if ln.strip()]
        gpus = []
        for i, line in enumerate(lines):
            p = [x.strip() for x in line.split(",")]
            if len(p) < 9:
                continue

            def num(j):
                try:
                    return float(p[j])
                except (ValueError, IndexError):
                    return None

            g = {"index": i, "name": p[0], "util": num(1),
                 "mem_used": (num(2) or 0) / 1024.0, "mem_total": (num(3) or 0) / 1024.0,
                 "temp": num(4), "power": num(5), "power_limit": num(6),
                 "pcie_gen": num(7), "pcie_width": num(8)}
            gpus.append(g)
            if i == 0:
                _GPU_EXTRA.update({"name": p[0], "power_limit": g["power_limit"],
                                   "pcie_gen": g["pcie_gen"], "pcie_width": g["pcie_width"]})
        if gpus:
            out.update({
                "gpu_util": gpus[0]["util"], "gpu_mem_used": gpus[0]["mem_used"],
                "gpu_mem_total": gpus[0]["mem_total"], "gpu_temp": gpus[0]["temp"],
                "gpu_power": gpus[0]["power"], "gpu_power_limit": gpus[0]["power_limit"],
                "gpu_pcie_gen": gpus[0]["pcie_gen"], "gpu_pcie_width": gpus[0]["pcie_width"],
                "gpus": gpus,
            })
    except Exception:
        pass
    try:
        import psutil
        out["cpu"] = psutil.cpu_percent(interval=None)
        out["cores"] = psutil.cpu_count(logical=False)
        out["threads"] = psutil.cpu_count(logical=True)
        out["has_psutil"] = True
    except Exception:
        out["has_psutil"] = False
    return out


def _metrics_json():
    smp = _gpu_sample()
    with _STAT["lock"]:
        reqs = list(_STAT["requests"])
        tok_s = _STAT["tok_s"]
        inflight = _STAT["inflight"]
    last = reqs[0] if reqs else None
    state = "generating" if inflight else "idle"
    live = {"state": state, "queued": 0,
            "tok_s": tok_s if state == "generating" else (last or {}).get("decode_tok_s"),
            "prefill_tok_s_mean": None,
            "prompt_read": 0, "prompt_total": 0, "generated": 0, "max_tokens": 0}
    hw = {k: smp.get(k) for k in ("gpu_util", "gpu_mem_used", "gpu_mem_total", "gpu_temp",
                                  "gpu_power", "gpu_power_limit", "gpu_pcie_gen",
                                  "gpu_pcie_width", "gpus", "cpu")}
    hw["gpu_pcie_rx_mb"] = None
    hw["disk_read_mb"] = None
    st = {"gpu_name": smp.get("name") or _GPU_EXTRA.get("name") or "",
          "cores": smp.get("cores"), "threads": smp.get("threads"),
          "psutil": bool(smp.get("has_psutil"))}
    return {
        "live": live,
        "hardware": hw,
        "hardware_static": st,
        "engine": {"name": "seppia", "runtime": "cpp-cuda", "port": UPSTREAM_PORT,
                   "uptime_s": int(time.time() - _STAT["started"])},
        "history": {},
        "requests": reqs[:12],
        "totals": {"requests": len(reqs)},
        "conversation_cache": None,
    }


def _record_request(raw, elapsed):
    """从一次 /v1/chat/completions 的真实耗时算 tok/s，写进 requests 表。"""
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return
    usage = data.get("usage") or {}
    out_tok = usage.get("completion_tokens") or 0
    prm_tok = usage.get("prompt_tokens") or 0
    if not out_tok or elapsed <= 0:
        return
    rec = {"at": time.time(), "prompt_tokens": prm_tok, "output_tokens": out_tok,
           "prompt_ms": None, "decode_tok_s": round(out_tok / elapsed, 1),
           "total_ms": int(elapsed * 1000)}
    with _STAT["lock"]:
        _STAT["requests"].insert(0, rec)
        del _STAT["requests"][12:]
        _STAT["tok_s"] = rec["decode_tok_s"]


def _wants_stream(handler, body):
    try:
        if body:
            obj = json.loads(body.decode("utf-8", "replace"))
            if isinstance(obj, dict) and obj.get("stream"):
                return True
    except Exception:
        pass
    return "text/event-stream" in (handler.headers.get("Accept") or "").lower()


def _proxy(handler, method):
    length = int(handler.headers.get("Content-Length") or 0)
    body = handler.rfile.read(length) if length else None
    stream = _wants_stream(handler, body)
    is_chat = handler.path.split("?", 1)[0].rstrip("/").endswith("/chat/completions")
    t0 = time.time()
    if is_chat:
        with _STAT["lock"]:
            _STAT["inflight"] += 1
    try:
        conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=1800)
        headers = {k: v for k, v in handler.headers.items()
                   if k.lower() not in ("host", "connection", "accept-encoding")}
        conn.request(method, handler.path, body=body, headers=headers)
        resp = conn.getresponse()
        if stream or (resp.getheader("Content-Type") or "").startswith("text/event-stream"):
            handler.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() in ("connection", "transfer-encoding", "content-length",
                                 "content-encoding"):
                    continue
                handler.send_header(k, v)
            handler.send_header("Transfer-Encoding", "chunked")
            handler.send_header("Access-Control-Allow-Origin", "*")
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            while True:
                chunk = resp.read1(8192) if hasattr(resp, "read1") else resp.read(8192)
                if not chunk:
                    break
                handler.wfile.write(b"%X\r\n" % len(chunk) + chunk + b"\r\n")
                handler.wfile.flush()
            handler.wfile.write(b"0\r\n\r\n")
            handler.wfile.flush()
            return
        raw = resp.read()
        if is_chat and resp.status == 200:
            _record_request(raw, max(time.time() - t0, 1e-3))
        handler.send_response(resp.status)
        for k, v in resp.getheaders():
            if k.lower() in ("connection", "transfer-encoding", "content-length",
                             "content-encoding"):
                continue
            handler.send_header(k, v)
        handler.send_header("Content-Length", str(len(raw)))
        handler.send_header("Access-Control-Allow-Origin", "*")
        handler.end_headers()
        handler.wfile.write(raw)
    except Exception as exc:  # 引擎还没起 / 已退出
        data = json.dumps({"error": f"seppia engine unreachable: {exc}"}).encode()
        handler.send_response(502)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)
    finally:
        if is_chat:
            with _STAT["lock"]:
                _STAT["inflight"] = max(0, _STAT["inflight"] - 1)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静音
        pass

    # ---------- static ----------
    def _serve_static(self, path):
        if not WEB_DIR or not os.path.isdir(WEB_DIR):
            self.send_error(500, "BSAI_SEPPIA_WEB not set")
            return
        rel = path.split("?", 1)[0].lstrip("/") or "index.html"
        # 工作台 index.html 里资源写的是 "web/xxx"（对应 Strata 引擎的 /web/ 挂载点），
        # 这里 WEB_DIR 本身就是那个 web 目录，所以要剥掉前缀，否则一律 404、页面裸奔
        if rel.startswith("web/"):
            rel = rel[len("web/"):]
        full = os.path.normpath(os.path.join(WEB_DIR, rel))
        if not full.startswith(os.path.normpath(WEB_DIR)):
            self.send_error(403)
            return
        if os.path.isdir(full):
            full = os.path.join(full, "index.html")
        if not os.path.isfile(full):
            self.send_error(404)
            return
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if full.endswith(".js"):
            ctype = "application/javascript"
        if full.endswith(".css"):
            ctype = "text/css"
        try:
            with open(full, "rb") as fh:
                raw = fh.read()
        except OSError:
            self.send_error(500)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text") or "javascript" in ctype else ""))
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _is_upstream(self, path):
        p = path.split("?", 1)[0]
        return (p.startswith("/v1/") or p in ("/v1", "/health", "/healthz",
                                              "/api-monitor", "/docs", "/openapi.json",
                                              "/api/stats", "/stats/stream"))

    def _serve_health(self):
        """把引擎 /health 透传回来，并补一个工作台要的 images 布尔。"""
        try:
            conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=5)
            conn.request("GET", "/health")
            resp = conn.getresponse()
            raw = resp.read()
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                data = {}
            if isinstance(data, dict):
                data["images"] = bool(IMAGES_ENABLED)
                data.setdefault("video", False)
            else:
                data = {"status": "ok", "images": bool(IMAGES_ENABLED)}
            out = json.dumps(data).encode()
            self.send_response(resp.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(out)
        except Exception as exc:
            data = json.dumps({"status": "error", "images": False,
                               "error": f"seppia engine unreachable: {exc}"}).encode()
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def _serve_metrics(self):
        # 引擎若自己就带 JSON /metrics（同源口径），优先透传；否则用代理现算的那份。
        data = None
        try:
            conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=2)
            conn.request("GET", "/metrics", headers={"Accept": "application/json"})
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status == 200 and raw.lstrip()[:1] == b"{":
                data = raw
        except Exception:
            data = None
        if data is None:
            data = json.dumps(_metrics_json()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = self.path.split("?", 1)[0]
        if p.rstrip("/") == "/metrics":
            self._serve_metrics()
        elif p in ("/health", "/healthz"):
            self._serve_health()
        elif self._is_upstream(self.path):
            _proxy(self, "GET")
        elif p in STUB_JSON:
            data = json.dumps(STUB_JSON[p]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self._serve_static(self.path)

    def do_POST(self):
        if self._is_upstream(self.path):
            _proxy(self, "POST")
        else:
            self.send_error(404)

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Content-Length", "0")
        self.end_headers()


def main():
    global WEB_DIR
    if not WEB_DIR:
        here = os.path.dirname(os.path.abspath(__file__))
        candidates = []
        # 最新 control bundle 的完整 BSAI 皮肤（Strata-0.1.9x/serve/web），优先于源码 stock
        try:
            bundles = [n for n in os.listdir(here)
                       if n.startswith("Strata-") and os.path.isdir(os.path.join(here, n))]
            bundles.sort(key=lambda n: [int(x) for x in re.findall(r"\d+", n)], reverse=True)
            for b in bundles:
                candidates.append(os.path.join(here, b, "serve", "web"))
        except OSError:
            pass
        candidates.append(os.path.join(here, "Strata", "serve", "web"))
        candidates.append(os.path.join(here, "Strata", "terminal", "serve", "web"))

        required = ("index.html", "app.js", "app.css", "components.css", "tokens.css")

        def _complete(d):
            return os.path.isdir(d) and all(
                os.path.isfile(os.path.join(d, f)) for f in required)

        WEB_DIR = ""
        for d in candidates:
            d = os.path.normpath(d)
            if _complete(d):
                WEB_DIR = d
                break
        if not WEB_DIR:
            for d in candidates:
                if os.path.isdir(d):
                    WEB_DIR = os.path.normpath(d)
                    break
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    print(f"[seppia-ui] serving BSAI workbench on http://127.0.0.1:{PORT} "
          f"(web={WEB_DIR}, engine={UPSTREAM_HOST}:{UPSTREAM_PORT})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
