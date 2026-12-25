# -*- coding: utf-8 -*-
"""BSAI 工作台 for Basalt。

Basalt 0.7.1 自带的页面是监控面板（decode/expert 图表），不是 BSAI 工作台。
这里在 8087 上起一个薄代理：
  /            -> 直接吐 BSAI 工作台静态页（复用 Strata\\serve\\web，带全部 BSAI 补丁）
  /v1/*, /health, /api-monitor, /metrics, /docs
               -> 反向代理到真正跑模型的 basalt 引擎（默认 8088）
这样节点/管理器仍然只认 8087，浏览器看到的是 BSAI 工作台那套皮肤。
"""
from __future__ import annotations

import http.client
import json
import mimetypes
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM_HOST = "127.0.0.1"
UPSTREAM_PORT = int(os.environ.get("BSAI_BASALT_ENGINE_PORT", "8088"))
WEB_DIR = os.environ.get("BSAI_BASALT_WEB", "")
PORT = int(os.environ.get("BSAI_BASALT_UI_PORT", "8087"))

STUB_JSON = {
    "/config": {},
    "/settings": {},
    "/mcp": {"servers": []},
    "/api/mcp": {"servers": []},
    "/stats": {},
}


def _proxy(handler, method):
    length = int(handler.headers.get("Content-Length") or 0)
    body = handler.rfile.read(length) if length else None
    try:
        conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=1800)
        headers = {k: v for k, v in handler.headers.items()
                   if k.lower() not in ("host", "connection", "accept-encoding")}
        conn.request(method, handler.path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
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
        data = json.dumps({"error": f"basalt engine unreachable: {exc}"}).encode()
        handler.send_response(502)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静音
        pass

    # ---------- static ----------
    def _serve_static(self, path):
        if not WEB_DIR or not os.path.isdir(WEB_DIR):
            self.send_error(500, "BSAI_BASALT_WEB not set")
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
        return (p.startswith("/v1/") or p in ("/v1", "/health", "/healthz", "/metrics",
                                              "/api-monitor", "/docs", "/openapi.json",
                                              "/api/stats", "/stats/stream"))

    def do_GET(self):
        p = self.path.split("?", 1)[0]
        if self._is_upstream(self.path):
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
    print(f"[basalt-ui] serving BSAI workbench on http://127.0.0.1:{PORT} "
          f"(web={WEB_DIR}, engine={UPSTREAM_HOST}:{UPSTREAM_PORT})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)