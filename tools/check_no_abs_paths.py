#!/usr/bin/env python
"""分发包守卫：插件里不允许出现本机绝对路径（C:\\... / E:\\... 之类）。

背景（2026-12-22）：本插件曾经把本机的绝对路径写进 run config 和模型元数据，
换一台电脑就整条链路指空（q4s 档直接起不来）。现在统一口径是「相对 control 目录」：
run config 的 cwd="."，exe 写 ..\\engines\\...，模型写 ..\\..\\..\\models\\...。
本脚本在打包/自检时扫一遍，谁再写死盘符就当场失败。

用法：
    python tools/check_no_abs_paths.py [插件根] [--quiet]
退出码：0 = 干净，1 = 命中绝对路径。
"""
from __future__ import annotations

import os
import re
import sys

# 这些目录/文件不参与扫描：上游 control/引擎本体、备份、缓存、运行时日志、第三方 python
SKIP_DIRS = {
    "engines", "Strata", "Strata_backup", "_logs", "temp", "python", "node_modules",
    "__pycache__", ".git", "Nemotron", "build", "dist",
}
SKIP_DIR_PREFIX = ("Strata-", "Strata.", ".venv")
SCAN_EXT = {".py", ".ps1", ".js", ".json", ".spec", ".bat", ".cmd", ".txt", ".yaml", ".yml"}
# 文档和示例里的示意路径不算（docs/ 与 *.md 直接跳过）
SKIP_EXT = {".md"}

PATTERN = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:\\\\?[A-Za-z0-9_.\\ -]{3,}")
# 系统固定路径 / 运行时生成的 run config 不算机器绑定
ALLOW_FRAGMENT = ("C:\\Program Files", "C:\\Windows", "C:\\ProgramData", "C:\\Users\\")
SKIP_NAME_PATTERNS = (re.compile(r"-run-\d+\.json$", re.I), re.compile(r"\.bak"),
                      re.compile(r"_probe_|_bench_"), re.compile(r"^check_no_abs_paths\.py$"))
# 注释/文档串里的举例（"...是绝对路径" 这类）允许出现盘符字母，但不能是可用的完整路径
ALLOW = (
    re.compile(r"^\s*#"),                 # 整行注释
    re.compile(r'"""'),                   # docstring 起始行
)


def scan(root: str) -> list[tuple[str, int, str]]:
    hits: list[tuple[str, int, str]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(SKIP_DIR_PREFIX)
        ]
        for name in filenames:
            ext = os.path.splitext(name)[1].lower()
            if ext in SKIP_EXT or (ext not in SCAN_EXT):
                continue
            if any(p.search(name) for p in SKIP_NAME_PATTERNS):
                continue
            path = os.path.join(dirpath, name)
            try:
                if os.path.getsize(path) > 3 << 20:
                    continue
                lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
            except OSError:
                continue
            in_doc = False
            for i, line in enumerate(lines, 1):
                stripped = line.strip()
                if stripped.count('"""') % 2 == 1:
                    in_doc = not in_doc
                    continue
                if in_doc:
                    continue
                if any(p.search(line) for p in ALLOW):
                    continue
                # 剥离行尾 # 注释：注释里的盘符举例（如 "# Windows: C:\ ..."）不算机器绑定
                code_part = line.split("#", 1)[0]
                for m in PATTERN.finditer(code_part):
                    frag = m.group()
                    if "…" in frag or frag.count("\\") < 1:
                        continue
                    if any(frag.startswith(a) for a in ALLOW_FRAGMENT):
                        continue
                    if "\\n" in frag or "\\t" in frag or "\\r" in frag:   # escape 串误命中
                        continue
                    hits.append((os.path.relpath(path, root), i, stripped[:120]))
                    break
    return hits


def main(argv: list[str]) -> int:
    root = argv[1] if len(argv) > 1 and not argv[1].startswith("-") else \
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    quiet = "--quiet" in argv
    hits = scan(root)
    if not hits:
        if not quiet:
            print(f"[abs-path-check] {root}: 干净，没有绝对路径")
        return 0
    print(f"[abs-path-check] {root}: 命中 {len(hits)} 处绝对路径")
    for rel, ln, text in hits:
        print(f"  {rel}:{ln}  {text}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
