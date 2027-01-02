# BSAI-LLM-Strata

> Local **Qwen3.8-Flash-Next (125B MoE)**, **DeepSeek-V4.1-Flash**, **Meta Muse-Glimmer 1.5 30B**, **Tencent Hy4.1-Flash (220B-A12B)** and **Mistral 5 Nano NemoChonk (95B-A7B)** inference for ComfyUI, served via [Strata](https://github.com/Niko1221/Strata) and exposed as an OpenAI-compatible HTTP API.
>
> 本地 **Qwen3.8-Flash-Next (125B MoE)**、**DeepSeek-V4.1-Flash**、**Meta Muse-Glimmer 1.5 30B**、**腾讯 Hy4.1-Flash (220B-A12B)** 与 **Mistral 5 Nano NemoChonk (95B-A7B)** 大模型推理插件，通过 [Strata](https://github.com/Niko1221/Strata) 引擎在本地运行，以 OpenAI 兼容 API 形式供 ComfyUI 全家桶调用。

---

## Latest release / 最新版本

### Strata 0.2.49 全家桶升级 + **上游自动更新模块**（2027-01-02）/ full-suite 0.2.49 and a self-driving upstream updater

**中文**：上游 `v0.2.49`（published 2027-01-01T19:27:33Z，app 0.2.49）把 control 与各形状引擎刷到 `0.1.101`，**主引擎仍是 0.1.97**（feed 无新主引擎包）。本插件按 feed 全量落地，并把这套动作做成了**常驻自动更新模块**——以后 Strata 出新版，管理器自己跟上，不需要再手工跑一遍。

| 组件 | 旧 | 新 | 装完体积 | 关键点 |
|---|---|---|---|---|
| control（工作台 / 主控） | 0.1.99 | **0.1.101** `Strata-0.1.101` | 64.6 MB 包 | 四补丁 + 视觉上报 3 处 + 画布启动器 v2 钩子 |
| 主引擎 `strata.exe` | 0.1.97 | **0.1.97（feed 最新，未动）** | 1,059 MB | 版本目录原地保留 |
| q4_lite（Qwen4-35B-A3B，8086） | 0.1.100 | **0.1.101** | 1,126.7 MB | 8086 run config 已自动重绑 |
| glimmer（Muse-Glimmer 1.5） | 0.1.97 | **0.1.101** | 762.8 MB | archs 扩到 `[75,80,86,89,90,120,121]` |
| hy4（Hy4.1-Flash） | 0.1.97 | **0.1.100** | 1,156.3 MB | 本版该档停在 0.1.100 |
| nemochonk（Mistral 5 Nano） | 0.1.97 | **0.1.101** | 764 MB | — |
| dsv41（DeepSeek-V4.1） | 0.1.97 | **0.1.99** | 691.2 MB | `Strata\engine-dsv41\` |

**自动更新模块**：`tools/upstream_autoupdate.py`，由管理器的后台线程每 **6 小时**（启动 120 s 后首查）调一次 `run`：

- 只做「取 feed → 算落后 → 下载/解包/打补丁/重绑 → verify」，**不启动、不重启、不杀任何进程**；引擎按版本并存目录，新版本解到新目录，正在跑的渲染与推理完全不受影响，新引擎与新工作台在**下次启动**生效。
- **幂等**：已对齐就零动作（不重打补丁、不重写 state）；单实例锁 `tools\.cache\autoupdate.lock`（3 h 过期）；本机没装的形状档不铺。
- 手动入口：`python tools\upstream_autoupdate.py run|plan|status [--dry-run|--stage-only]`；只读接口 `GET http://127.0.0.1:8081/upstream`。
- 开关全在插件自身：`BSAI_STRATA_AUTOUPDATE=0`、`BSAI_STRATA_AUTOUPDATE_HOURS=6`、`BSAI_STRATA_AUTOUPDATE_TARGETS`、`BSAI_STRATA_AUTOUPDATE_SHAPES`（默认 `q4_lite glimmer hy4 nemochonk`）。

顺手修掉三处会让「自动跟上」落空的坑：① `bind_main_engine()` 现在连 `vision.exe` 一起对齐，四份主档统一到 0.1.97，并修掉 `strata-iq3_xxs.json` 仍指已不存在的 `engine\strata.exe`；② 新增 `bind_shape_runs()`，把 8086 这类直接指向 `engines\shapes\...` 的 run config 跟到该形状最新版（exe / lib_dirs / vision，args 不动）；③ `verify` 的「画布自动启动 ComfyUI」原先拿运行时字符串值去比补丁**源码文本**（`".\\BSAI ..."` 转义写法）永远 False，十个 control 全红，已改为按源码写法匹配。

**验收**：`python tools\upstream_sync.py verify` **39/39 全绿**（组件对齐 feed、sm_120 覆盖、驱动 621.24 ≥ 580.65、三角色 control、四份主档 exe 可解析、三份根补丁一致）；五个包 sha256 与 feed 逐一核对；`py_compile` 对 `upstream_sync.py` / `upstream_autoupdate.py` / `serve-bsai-model-manager.py` 全 exit 0。**全程未启动也未重启任何服务**（8080/8081/8083/8086–8091/8093/8094 前后都无监听，无 strata/seppia/basalt 进程），运行期由你验收。详见 `docs\引擎-上游自动更新模块-20270102.md`。

**English**: upstream `v0.2.49` bumps control and every shape engine to `0.1.101` while the **main engine stays at 0.1.97** (no new main package in the feed). This plugin lands all of it from the feed **and** turns the drill into a resident **auto-updater**: when Strata ships again, the manager follows on its own.

The updater is `tools/upstream_autoupdate.py`, driven by a manager thread every **6 hours** (first run 120 s after start): fetch feed → diff against local → download / unpack / re-patch / rebind → `verify`. It **starts nothing, restarts nothing, kills nothing** — engines live in per-version directories, so a running render or LLM keeps its loaded binaries while the new ones land beside them and take effect on the next start. It is **idempotent** (nothing to do ⇒ zero writes), holds a single-instance lock (`tools\.cache\autoupdate.lock`, 3 h stale-out), and never installs a shape tier this machine doesn't already have. Manual entry points: `python tools\upstream_autoupdate.py run|plan|status [--dry-run|--stage-only]`, read-only `GET http://127.0.0.1:8081/upstream`. Switches live in the plugin itself: `BSAI_STRATA_AUTOUPDATE=0`, `BSAI_STRATA_AUTOUPDATE_HOURS`, `BSAI_STRATA_AUTOUPDATE_TARGETS`, `BSAI_STRATA_AUTOUPDATE_SHAPES`.

Three holes that would have silently broken "always up to date" were closed: `bind_main_engine()` now also realigns `vision.exe` (all four main run configs on 0.1.97, fixing `strata-iq3_xxs.json` still pointing at the long-gone `engine\strata.exe`); a new `bind_shape_runs()` follows shape-owned run configs such as 8086's to that shape's newest version (exe / lib_dirs / vision, `args` untouched); and the `verify` check for the canvas auto-launcher compared a runtime string against the patch **source text** (`".\\BSAI ..."` escaped form) so it failed on all ten controls — now matched against the source form.

**Verified**: `python tools\upstream_sync.py verify` is **39/39 green** (feed alignment, `sm_120` coverage, driver 621.24 ≥ 580.65, role controls, all four main exes resolvable, three root patches consistent); the five package sha256s match the feed; `py_compile` passes for `upstream_sync.py`, `upstream_autoupdate.py` and `serve-bsai-model-manager.py`. **No service was started or restarted** (8080/8081/8083/8086–8091/8093/8094 were unbound before and after; no strata/seppia/basalt process), runtime acceptance is yours. Details: `docs\引擎-上游自动更新模块-20270102.md`.

### Strata 0.2.45 全线升级：control / 主引擎 / 六个形状引擎全到 0.1.97（2026-12-29）/ every Strata component lands on 0.1.97

**中文**：上游 `v0.2.45`（app `0.2.45`，control / engine / 各形状引擎 `0.1.97`）是一次"全家桶"发版：Hy4.1-Flash 四厂商（NVIDIA / AMD / Intel / Apple）全引擎重写并默认开 Q8 `DFly2.1` 无损草稿、全新桌面端 + Harness `0.4.0`、内置四阶段 Benchmark 与离线 Share Cards、下载镜像故障转移、WinGet 包、CPU Vision 70% 上限（桌面不再卡死）。本插件按 feed 全量落地，**桌面端 / Benchmark 属于上游自带 app，本仓库不装**，工作台仍由 control 的 `serve/web` 提供。

| 组件 | 旧 | 新（0.1.97） | 装完体积 | build |
|---|---|---|---|---|
| control（工作台 / 主控） | 0.1.96 | **0.1.97** `Strata-0.1.97` | 62 MB 包 | — |
| 主引擎 `strata.exe` | 0.1.94 | **0.1.97** `engines/engine/0.1.97-windows-x86_64-cuda-cuda13` | 1.03 GB | `233fe3b3d560+cuda13.0` |
| q4_lite（Qwen4-35B-A3B） | 0.1.94 | **0.1.97** | 1.08 GB | 同上 |
| glimmer（Muse-Glimmer 1.5） | 0.1.94 | **0.1.97** | 0.69 GB | 同上 |
| hy4（Hy4.1-Flash） | 0.1.95 | **0.1.97** | 1.08 GB | `f3e4f21b32+cuda13.0-win-x86_64` |
| nemochonk（Mistral 5 Nano） | 0.1.96 | **0.1.97** | 0.68 GB | `233fe3b3d560+cuda13.0-win-x86_64` |
| dsv41（DeepSeek-V4.1） | 0.1.94 | **0.1.97** `Strata/engine-dsv41/…` | 0.67 GB | 同上 |

**关于视频里说的"加入 ada 40 系显卡引擎"**：上游并没有单独发 `ada` 包（feed 里 windows-x86_64 只有 `cuda12 / cuda13 / hip / sycl` 四个变体），Ada（40 系，sm_89）一直编在同一个 cuda13 包里。0.1.97 真正扩的是**形状引擎**的架构覆盖：glimmer / hy4 / nemochonk 从 `[75,86,89,120]` 扩到 `[75,80,86,89,90,120]`（多出 A100 sm_80 与 Hopper sm_90），主引擎与 q4_lite 仍是 `[75,86,89,120]`。所以 40 系机器照旧用 cuda13 包，不用换变体。

升级是加法式的：新版本全部落在新目录，旧目录（0.1.94 / 0.1.95 / 0.1.96 / control 0.1.89…0.1.96）原样保留，可随时回滚；主档四份 run config（`strata-iq2_xs / iq3_s / iq3_xxs / q2_0.json`）的 `exe` 已由 `bind_main_engine()` 重写到 0.1.97，这也顺手修掉了升级前 verify 里"主档引擎 exe 缺失"那条红。control 0.1.97 的 BSAI 补丁（`app.js` / `index.html` / `bsai-logo.png` / `webfiles.py` 皮肤 / `server.py` 视觉上报 3 处）已重打，`apply-patches -Check` 六个 control 全部一致。

全程只写文件，**不启动、不重启任何服务**（本机 Strata 端口 8080/8081/8083/8086/8087/8088/8089/8090/8091 在升级前后都无监听，ComfyUI 8181 未被触碰）。验收用 `python tools/upstream_sync.py verify`：0.2.45 的 27 项检查首次全绿，含"主引擎 / 各形状引擎 / dsv41 对齐 feed""架构覆盖 sm_120 ⊂ [75,86,89,120]""驱动 621.24 ≥ 580.65""主档引擎 exe 可解析：全部存在"。

**怎么重放**：`python tools/upstream_sync.py apply --targets control engine shapes dsv41 --shapes q4_lite glimmer hy4 nemochonk`。本机到 GitHub 的直连与各 gh 代理都被限速在 10–120 KB/s，3.57 GB 单线程要 8 小时以上，实际做法是先用 `aria2c -j 6 -x 10` 走 `gh-proxy.com` 六路并发拉进 `tools/.cache/downloads/`（约 25 分钟、2.7 MB/s），`apply` 认到 sha256 命中就直接解包、不再下载——这条经验对任何要用 `upstream_sync` 拉大包的机器都适用。

**English**: upstream `v0.2.45` (app `0.2.45`, control / engine / shape engines `0.1.97`) is a full-suite release: Hy4.1-Flash rewritten across all four vendors with Q8 `DFly2.1` lossless drafting on by default, a redesigned desktop app with Harness `0.4.0`, a built-in four-stage Benchmark with offline share cards, download mirror failover, a WinGet package, and a 70% CPU-Vision cap. This plugin lands every component from the feed; the **desktop app and Benchmark belong to the upstream app and are not installed here** — the workbench is still `serve/web` inside control.

| component | before | 0.1.97 | installed | build |
|---|---|---|---|---|
| control | 0.1.96 | **0.1.97** `Strata-0.1.97` | 62 MB zip | — |
| main `strata.exe` | 0.1.94 | **0.1.97** | 1.03 GB | `233fe3b3d560+cuda13.0` |
| q4_lite | 0.1.94 | **0.1.97** | 1.08 GB | same |
| glimmer | 0.1.94 | **0.1.97** | 0.69 GB | same |
| hy4 | 0.1.95 | **0.1.97** | 1.08 GB | `f3e4f21b32+cuda13.0-win-x86_64` |
| nemochonk | 0.1.96 | **0.1.97** | 0.68 GB | `233fe3b3d560+cuda13.0-win-x86_64` |
| dsv41 | 0.1.94 | **0.1.97** | 0.67 GB | same |

On the video's "Ada 40-series engine": upstream ships **no separate `ada` package** — windows builds are only `cuda12 / cuda13 / hip / sycl`, and Ada (sm_89) has always been compiled into the cuda13 build. What 0.1.97 actually widens is the **shape engines'** arch coverage: glimmer / hy4 / nemochonk go from `[75,86,89,120]` to `[75,80,86,89,90,120]` (A100 sm_80 and Hopper sm_90 added); the main engine and q4_lite stay `[75,86,89,120]`. A 40-series box keeps using the cuda13 build.

The upgrade is purely additive: new versions land in new directories, the old ones (0.1.94 / 0.1.95 / 0.1.96, control 0.1.89…0.1.96) stay untouched for rollback, and `bind_main_engine()` repointed the four main-tier run configs (`strata-iq2_xs / iq3_s / iq3_xxs / q2_0.json`) at 0.1.97 — which also clears the pre-upgrade verify failure "main-tier engine exe missing". BSAI patches were re-applied to control 0.1.97 (`app.js` / `index.html` / `bsai-logo.png` / `webfiles.py` skin / three spots in `server.py`), and `apply-patches -Check` is clean on all six controls.

Nothing was started or restarted: Strata ports 8080/8081/8083/8086/8087/8088/8089/8090/8091 were unbound before and after, and ComfyUI on 8181 was left alone. `python tools/upstream_sync.py verify` reports **27/27 green**, including feed alignment for every component, `sm_120 ⊂ [75,86,89,120]`, driver 621.24 ≥ 580.65 and "main-tier engine exe resolvable: all present".

To replay: `python tools/upstream_sync.py apply --targets control engine shapes dsv41 --shapes q4_lite glimmer hy4 nemochonk`. Direct GitHub and every gh proxy tested here are throttled to 10–120 KB/s (3.57 GB would take 8+ hours single-threaded), so the practical route is `aria2c -j 6 -x 10` through `gh-proxy.com` into `tools/.cache/downloads/` (~25 min at 2.7 MB/s); `apply` then finds the sha256-verified files and skips downloading.

### Basalt 三家族自适应：50 / 40 / 30 系按本机算力自动换引擎（2026-12-27）/ Basalt picks its engine family from the GPU's compute capability

**中文**：Basalt 以前只编了 Blackwell（sm_120），40 系 / 30 系机器装上能启动、一 alloc 就报 `no kernel image`。现在 `engines/` 里同时装三份引擎，管理器按**本机算力**挑：

| 显卡 | 算力 | 引擎目录 | 上游 |
|---|---|---|---|
| RTX 50 系 / B200 | sm_120 / sm_121 / sm_100 | `engines/basalt-<ver>` | jesdga95/basalt |
| RTX 40 系 | sm_89 | `engines/basalt-ada-<ver>` | KurrynDev13/Basalt-Ada |
| RTX 30 系 / A100 | sm_80 / sm_86 / sm_87 | `engines/basalt-ampere-<ver>` | dunkman/Basalt-Ampere |

三份都是 **0.11.0** 血统，`.basalt` 包格式、`serve` 参数、config v2 完全一致，只有编进去的 CUDA 架构不同（实测二进制里的架构串：上游 `sm_120×206`、Ada `sm_89×210`、Ampere `sm_86×211`）。所以**模型包不用重下**，换机只换引擎目录。

选家族的规则：`nvidia-smi --query-gpu=compute_cap` 取算力（老驱动没有这一列就按卡名兜底，再不行 torch 兜底），多卡机器取**算力最高的那张**；`BSAI_BASALT_FAMILY=ada|ampere|blackwell` 可强制指定，`BSAI_BASALT_ENGINE` 直接指目录（优先级最高）。家族目录里有多份时取版本最新的。

0.11 带来的四个兼容坑，都在代码里处理掉了，不需要人工干预：

1. **serve 会拿引擎目录的 `uv.lock` 卡依赖版本**（pillow 必须 13.0.0，0.7.3 的 venv 是 12.3.0）→ 随包固定一份对齐过的运行时 `engines/_basalt_runtime/python`：**便携版 Python 3.12.16 自包含解释器**（不是 venv，不绑本机用户目录），依赖按 `uv.lock` 钉齐；`python()` 依次找“本家族自带 → 这份公共运行时 → 别的 basalt venv → 本进程 python”，换机解压即可用，不用 `uv sync`。
2. **engine 段的未知 flag 会被拒**（`fit-max-tokens` / `video-max-tokens` 在 0.11 里不再是引擎 flag）→ config 只按 `basalt.exe --list-flags` 实际清单生成，这两项改由 serve 命令行传（0.7 / 0.11 的 serve 都认）。
3. **发行包 bin 不带 FFmpeg 库** → 启动前从别的 basalt bin 或整合包 llama.cpp 目录借 `av*/sw*.dll`；目标 bin 是“本机选中那份引擎”，不再按目录名排序（否则会补到 ada/ampere 上去）。
4. **家族装错/没装** 不再静默 → 报错直接写明“本机什么卡、什么算力、该用哪个家族、该装到哪个目录、release 链接”。

**实测**（本机 RTX 5090 Laptop 24 GB + Ultra 9 275HX，Qwen4-35B-A3B-NVFP4 包）：

| 项 | 0.7.3（旧） | 0.11.0 上游（新，sm_120） |
|---|---|---|
| 权重装载 | 19.6 GiB / 73.0 s | 22.4 GiB / 65.9 s（3.3 GiB 自动落 RAM） |
| 引擎就绪 | 8088 + 8087 工作台 | 8088 + 8087 工作台，config_check `ok: true` |
| 出字 | 221 t/s（长回复） | 129.6 t/s（`max_tokens=64` 短回复，含 16 token thinking 预算） |
| FFmpeg | 自带 | 从 0.7.3 bin 借 `avformat-63.dll`，`video on, FFmpeg 9` |

Ada / Ampere 两份在 5090 上只能验证到“目录解析 + 各自 `config_check` 通过”（算力不对，起不来是预期的）；真机验收请在 4090 / 3060 机器上跑 `python tools/basalt_family_selftest.py --run`。

**English**: Basalt used to be Blackwell-only (sm_120): on a 40- or 30-series card it started fine and then died on the first allocation with `no kernel image`. Three engine builds now sit in `engines/` and the manager picks one from the **GPU's compute capability**: upstream `basalt-<ver>` for sm_120/121/100 (RTX 50 / B200), `basalt-ada-<ver>` for sm_89 (RTX 40), `basalt-ampere-<ver>` for sm_80/86/87 (RTX 30 / A100). All three are 0.11.0 lineage with the same `.basalt` pack format, the same `serve` options and config v2, differing only in the CUDA architectures compiled in (measured arch strings: upstream `sm_120×206`, Ada `sm_89×210`, Ampere `sm_86×211`) — **no pack re-download, only the engine directory changes**.

Selection reads `nvidia-smi --query-gpu=compute_cap`, falls back to a card-name table and then to torch, and takes the **highest-capability card** on multi-GPU boxes. `BSAI_BASALT_FAMILY=ada|ampere|blackwell` forces a family, `BSAI_BASALT_ENGINE` points straight at a directory (highest priority), and the newest version wins inside a family.

Four 0.11 compatibility traps are handled in code: the serve checks dependency versions against the engine's `uv.lock` (pillow 13.0.0 vs 12.3.0 in the 0.7.3 venv), so a pinned `engines/_basalt_runtime/python` ships with the package — a **portable, self-contained Python 3.12.16 build, not a venv**, so it is not tied to any machine's user profile, with every dependency pinned to `uv.lock` — and `python()` prefers it; unknown engine flags are refused at start, so the config is generated only from `basalt.exe --list-flags` and `--fit-max-tokens` / `--video-max-tokens` move to the serve command line; the release bins carry no FFmpeg libraries, so `av*/sw*.dll` are borrowed into the bin the manager actually selected; and a missing or wrong family now fails with the card, its capability, the family to install and the release URL instead of dying silently.

Measured here (RTX 5090 Laptop 24 GB, Ultra 9 275HX, Qwen4-35B-A3B-NVFP4): weights 22.4 GiB in 65.9 s with 3.3 GiB spilled to RAM, `config_check ok: true`, 8088 + 8087 workbench up, 129.6 t/s on a 64-token answer, and `video on, FFmpeg 9` from the borrowed DLL. Ada and Ampere are only verified to resolve and pass their own `config_check` on this box (their arch cannot run here by design) — run `python tools/basalt_family_selftest.py --run` on a 4090 / 3060 machine for real acceptance.

### Hy4.1-Flash / NemoChonk 两档看图接通（2026-12-26）/ pictures on Hy4.1-Flash and NemoChonk — both engines read images now

**中文**：两档发动机其实都自带原生视觉，卡住的是服务层。Hy4 0.1.95 的二进制里已经有完整的 SigLIP2 编码器（`--vision-shard mmproj-Hy4.1-flash-bf16.gguf`、`GENI` 图片包、`DSI1` 格式，运行日志会打 `HY4_FLASH_VISION encoded pictures=1 rows=27 encode_s=11.359 format=gguf backend=gpu`），control 也早就写好了 `serve/hy4_flash_pictures.py` 并在 run config 带 `--vision-shard` 时把 `svc.vision` 挂成 `Hy4FlashPictures`；但发图路径被 `if images and (self.hy4 or …)` 整段拦进了"in-process 引擎自己读图"分支，而那个分支要求引擎 `--info` 的 kv 行写 `images=1`——0.1.95 的 `--info` 还只有人类可读表格（没有 `arch=…` 这一行），probe 取不到 `images`，于是不管有没有视觉包都回 `this Hy4-Flash engine does not read images yet`。

修法是管理器启动时给在用 control 的 `serve/server.py` 打一处**幂等**补丁：把"已挂 `Hy4FlashPictures`（即 run config 里有 `--vision-shard` 且文件在盘）的 hy4"从上面那个分支里摘出来，让它落到 `build → DSI1 → GENI` 的原生视觉路径。引擎升级覆盖 server.py 后管理器下次启动自动重打，不需要人工干预；control 里没有对应锚点时会在管理器日志里明说，不会静默降级。

**实测（本机 RTX 5090 Laptop / 24 GB）**：

| 档位 | 视觉实现 | 显存代价 | 识图实测 |
|---|---|---|---|
| Hy4.1-Flash IQ2_CH（8090） | 引擎内 SigLIP2，`--vision-shard` + `--vision-mode gpu` | 编码时占 GPU，一张小图 11.4 s | 正确读出截图里的「腾讯 Hy4.1-Flash · 220B」「Mistral 5 Nano · 95B」两行与图标 |
| NemoChonk Ultra（8091） | 引擎内 ncx 视觉，`--vision <…-Vision.strata> --vision-mode cpu` | `vision encoder on CPU: VRAM 0.00 GiB, RAM 1.75 GiB` | 同一张图同样读对 |

**音频 / 视频**：两档引擎都没有 audio / video 输入模态（二进制里没有任何音视频解码路径），所以走工作台已有的本地旁路——音频由管理器 `/api/transcribe`（FunASR paraformer-zh，CPU，whisper 兜底）转成文字随消息发送；视频在不支持原生视频时自动抽关键帧成**多张图片**（`caps.images=true` 即生效）一起送进引擎。也就是说两档现在都能"听音频、看视频"，只是走的是"转写 / 抽帧"而不是原生模态。

**English**: both engines ship native vision; what blocked it was the service layer. The Hy4 0.1.95 binary already carries the SigLIP2 encoder (`--vision-shard mmproj-Hy4.1-flash-bf16.gguf`, `GENI` picture bundles, `DSI1`), and its log line `HY4_FLASH_VISION encoded pictures=1 rows=27 encode_s=11.359 format=gguf backend=gpu` proves it encodes. control even ships `serve/hy4_flash_pictures.py` and attaches `Hy4FlashPictures` whenever the run config holds `--vision-shard`. But the picture path was swallowed whole by `if images and (self.hy4 or …)` — the "in-process engine reads pictures itself" branch — which demands `images=1` in the engine's `--info` kv line. The 0.1.95 `--info` still prints only the human table (no `arch=…` line), so `probe` finds no `images` and every picture request answers `this Hy4-Flash engine does not read images yet`, vision shard or not.

The fix is one idempotent patch the manager applies to the live control's `serve/server.py` at start-up: lift a hy4 that already has `Hy4FlashPictures` (i.e. `--vision-shard` in the config and the file on disk) out of that branch so it lands on the native `build → DSI1 → GENI` path. An engine upgrade that overwrites `server.py` is re-patched on the next manager start; when the anchor is missing the manager says so in its log instead of degrading silently.

Measured on this machine (RTX 5090 Laptop, 24 GB): Hy4 GPU-encodes one small picture in 11.4 s (27 image tokens) and read the model names in the screenshot correctly; NemoChonk Ultra encodes on the CPU (`VRAM 0.00 GiB, RAM 1.75 GiB`) and read the same picture correctly.

Audio and video have no native input modality in either engine (no audio/video decode path in the binaries), so both use the workbench's existing local bypass: audio is transcribed by the manager's `/api/transcribe` (FunASR paraformer-zh on CPU, whisper fallback) and sent as text; video, when native video is unsupported, is turned into keyframes and sent as several pictures. Both tiers therefore handle audio and video today, through transcription and keyframes rather than native modalities.

### NInfer 2.0（ninfer-actkv-2.0 · KVMem）接入：Muse 30B 512K / Qwen4 自动 prefill（2026-12-26）/ NInfer 2.0 with KVMem wired into the suite and the workbench

**中文**：NInfer 引擎从 1.x 升到 **2.0（`ninfer-actkv-2.0`，CUDA 13.4.59，单包多架构 `sm_75/80/86/89/120a`）**，并在**全家桶节点**与**8081 工作台**两边同时接上。2.0 的核心是 **KVMem**：KV 页可以挂在主机内存上，设备里只留一个滑动窗口，所以 16G 卡也能跑 Muse-Glimmer 1.5 30B 的 **512K 上下文**；Qwen4-35B 一侧把 **prefill 从固定 256 改成引擎自适应分块**（默认 1024），并把 host 专家解码也套上 CUDA Graph。

引擎本体不进仓库（1.0 GB 二进制），按下面的目录落地后插件自己就会发现，不写任何盘符：

```
ComfyUI/custom_nodes/BSAI-FLUX3-ComfyUI/engine/ninfer-2.0/
  ninfer-serve.exe  cublasLt64_13.dll  cudart64_13.dll  launch_*.profile.json  *.bat
```

`engine_dir()` 现在会扫 `engine/<任意 ninfer*>/` 这一层版本目录，排序后 **`ninfer-2.0/` 优先于老的 `ninfer-sm120/`、`ninfer-sm89/`**；`find_engine()` 先看这个目录里的直放 exe 是不是 2.x（`--version`），是就直接用（一份二进制覆盖 20/30/40/50 系），不是才回落到按算力匹配的老 profile。

**启动档位不再写死 32K/fp8**：`NInferManager` 会先读 `.ninfer` 容器的头（`NINFER` 魔数 + 版本字节 + manifest JSON），按 `identity.model_id` 和组件（`text/vision/dflash2/mtp`）组参数：

| 档 | 关键参数 | 说明 |
|---|---|---|
| Muse 30B | `--max-context 512000 --prefill-chunk 256 --kv-dtype int8 --kvmem-budget 36834 --kvmem-gen-reserve 2048 --kvmem-host-mib 12288 --kvmem-keep --embedding-residency host --device-state-slots 0` + `--vision` + `--spec dflash2 --draft-tokens 7` | 上游 16G 配方；`--prefill-chunk` 可用 `BSAI_NINFER_PREFILL_CHUNK=1024` 换速度 |
| Qwen4 / MoE | `--max-context 262144 --expert-residency host --expert-cache-mib auto --kv-dtype rk8v4 --kv-resident 4096 --host-kv-mib 8192 --cuda-graph` + `--spec dflash2 --draft-tokens 4` | 专家挂主机内存时 Windows 默认 eager，`--cuda-graph` 才是 2.0 的提速关键 |
| 其它 / 通用 | 32K 保守档 + 产物里实际有的组件 | 兼容老产物 |
| 1.x 引擎 | 原样保留 `--kv-capacity 32768 --kv-dtype fp8` | 老 CLI 没有 KVMem / `--expert-residency` / dflash2 |

**只认 v3 产物**：2.0 读到 v2 会以 `NInfer v2 artifact is not supported` 在加载权重前退出。现在管理器先读容器版本字节，直接给出可执行的提示（说明是 v2、引擎是 2.x、要用 2.2 版转换器重转），并把文件原样留着，不再让用户等一次崩溃再看日志。`upgrade_ninfer_v2_to_v3.py` 只覆盖七个官方 v2 输入，本机的 `Ternary-Bonsai-2-27B.ninfer`（1126 个对象，与官方 1124/1190 不符）不在其中，实测被拒。

**工作台（8081）**：新增档位 **`ninfer`**（`⚡ NInfer 2.0 · KVMem 512K`）。它的端口不是常量 —— 8081 被管理器自己占着，引擎会从 8081 往后挑空闲端口（通常 8092+），所以 `/api/models` 现在把 `port`、`engine_version`、`profile`、`family` 一并返回，前端 `modelPortOf()` 优先用这个真实端口，静态表只做兜底。卡片会先跑一次 `preview_profile()`：产物在当前引擎下加载不了（比如只有 v2）就标成不可用并给出原因，点下去也不会先杀掉 Strata/DeepSeek/Flint/Glimmer 再失败。切到别的档时 `clear_orphan_engines` 会把 `ninfer-serve.exe` 一起收掉（`_TARGET_ENGINE_EXES["ninfer"]` 只在自己启动时豁免）。

**环境变量**（都可选）：`BSAI_NINFER_ENGINE_DIR`、`BSAI_NINFER_CTX`（通用档，默认 262144）、`BSAI_NINFER_MUSE_CTX`（默认 512000）、`BSAI_NINFER_MUSE_HOST_KV_MIB`（默认 12288）、`BSAI_NINFER_PREFILL_CHUNK`、`BSAI_NINFER_THINKING=1`（默认发 `--no-thinking`）。

**权重**：2.0 只吃 `.ninfer` v3。Muse 预转好的产物在 ModelScope `Merkyor/Muse-Glimmer-1.5-30B-Coder393-EfficientThink` 的 `NInfer/` 目录（Q3_LynnStyle 17.95 GiB / 16G 档，Q4_LynnStyle 22.77 GiB / 24G 档，NVFP4 19.07 GiB），内含 Text + MXFP8 ViT + DFlash-2 Q8 + tokenizer，放到 `ComfyUI/models/LLM/ninfer/` 即被自动发现（同族优先选 Muse）。

**English**: NInfer is upgraded from 1.x to **2.0 (`ninfer-actkv-2.0`, CUDA 13.4.59, one multi-arch binary `sm_75/80/86/89/120a`)** and wired into both the ComfyUI nodes and the 8081 workbench. 2.0’s headline is **KVMem** — KV pages live in host RAM behind a sliding device window, so a 16 GB card can run Muse-Glimmer 1.5 30B at **512K context**; on Qwen4-35B the fixed 256-token prefill chunk is gone (engine picks 1024 automatically) and host-expert decode is put under CUDA Graphs.

The binary is not shipped in git; drop the 2.0 profile folder into `custom_nodes/BSAI-FLUX3-ComfyUI/engine/ninfer-2.0/` and `engine_dir()` finds it (versioned subdirectories are sorted, `ninfer-2.0` wins over the legacy `ninfer-sm120` / `ninfer-sm89`). The launch profile is now derived from the artifact header (format version byte + manifest `identity.model_id` + components) instead of a hard-coded 32K/fp8 argument set — Muse gets the 512K KVMem recipe, Qwen/MoE gets host experts + `--cuda-graph` + rk8v4 KV, anything else gets the conservative profile, and a 1.x engine keeps the historical arguments. Only **v3** artifacts load: a v2 file is refused up-front with an actionable message (the seven official v2 inputs are the only ones `upgrade_ninfer_v2_to_v3.py` can migrate). The workbench gains a **`ninfer`** tier whose port is chosen by the engine (8081 is the manager itself); `/api/models` reports the live `port`, and the card runs `preview_profile()` first so an artifact the current engine cannot load is marked unavailable with the reason instead of failing after every other engine has been stopped.

### Muse-Glimmer 1.5 30B NSFW 最开放版新档（2026-12-26）/ CHiPS-Abliterated tier `glimmer-nsfw` — 8089 互斥复用

**中文**：在 Muse-Glimmer 1.5 30B 标准档之外，新增一档 **NSFW 最开放版**，档位键 `glimmer-nsfw`，家族仍是 `glimmer`，走**同一颗** `strata-glimmer` **0.1.94** 引擎、**同一个 8089** 端口、**同一套** mmproj / DFlash-2 侧车 —— 区别只在主权重换成 CHiPS-Abliterated 对齐版。30B 级独占显存（IQ3_S 实测 device bytes 16.46 GiB），两档**互斥**：切哪档就把另一档先卸掉，不会两颗 30B 抢卡。

上游 `Strata-0.1.96/strata_control/glimmer_family.py` 已原生支持这四个 CHiPS 构建（`KUJIRACHAN_GSQ_BUILDS`），所以不需要任何私有补丁，用控制侧 `setup.py --family glimmer --model GSQ-RCO-CHiPS-<build>` 就能生成配置。

| 构建 | 文件 | 大小 |
|---|---|---|
| `GSQ-RCO-CHiPS-IQ3_S`（**默认**） | `Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-IQ3_S.gguf` | 13,442,362,880 B / 12.52 GiB |
| `GSQ-RCO-CHiPS-IQ3_XXS` | `…-CHiPS-Abliterated-IQ3_XXS.gguf` | 12,627,774,976 B / 11.76 GiB |
| `GSQ-RCO-CHiPS-IQ2_S` | `…-CHiPS-Abliterated-IQ2_S.gguf` | 11,805,729,024 B / 10.99 GiB |
| `GSQ-RCO-CHiPS-IQ2_XS` | `…-CHiPS-Abliterated-IQ2_XS.gguf` | 10,989,277,440 B / 10.23 GiB |

权重放 `ComfyUI/models/LLM/Muse-Glimmer-1.5-30B NSFW/`（本机该目录在 G 盘，经 junction 可见），侧车 `mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf`（2,055,298,080 B）与 `dflash-Muse-Glimmer-1.5-30B-Q4_K.gguf`（1,645,665,280 B）与标准档同源、两档共用。

**全部相对路径（本档硬要求）**：`strata-glimmer-gsq-rco-chips-iq3_s.json` 的 `--model / --draft / --mmproj / tokenizer` 一律写成 `../../../models/LLM/…`（相对 `Strata/`，即引擎 cwd），`cwd="."`，JSON 内路径必须用正斜杠；只有 `log` 由本机 `INSTALL_DIR` 现算（serve 端要按 dirname 建目录）。为此两侧自愈都改成**双向幂等**：管理器 `_heal_glimmer_json()` 与节点 `_heal_glimmer_json_cfg()` 现在都先判断「相对路径按 INSTALL_DIR 解析后是否已落在本档目录」，是就原样保留，不再出现「相对→绝对→相对」每次启动都写盘；指向别档同名文件时才重接回本档（仍写回相对）。启动器 `BSAI_glimmer-NSFW服务.bat` 也是全相对写法（`%~dp0` + 优先 `Strata\` 再取最近 `Strata-*`）。

**改动落点**：管理器后端 `GLIMMER_VARIANTS` 表（`glimmer` / `glimmer-nsfw` 两项，`_glimmer_variant/_glimmer_dir/glimmer_model` 全部按 key 参数化，`all_models()` 循环注册并上报 `nsfw` 字段）、`_ensure_setup_json` 分支、`_heal_glimmer_json` 变体化、`_unload_other_models` 的 `_PROC_TIER` 同族表（两档同族，切换时不误杀自己、但会显式收掉同族另一档）、`_ENGINE_PORTS` / `_TARGET_ENGINE_EXES` / `_finish_switch` / `/wait` / `/health` 端口映射、`_resolve_model_name` 别名（`glimmer:nsfw` / `glimmer_nsfw` / `nsfw`）、`MANAGER_CAPABILITIES`；工作台 `serve/web/index.html` 加粉色快捷按钮「🔓 Muse Glimmer 30B · NSFW 最开放」+ 一张模型卡（标注 CHiPS 四档 / 与标准档 8089 互斥 / 128K），`app.js` 加 `MODEL_PORTS["glimmer-nsfw"]=8089` 与 `BS_MODELS` 中文标签；节点侧 `strata_manager.py` 加 `GLIMMER_TIERS` / `_glimmer_tier` / `_glimmer_tier_dir` / `_glimmer_tier_of_ids`（按 `/v1/models` 的 id 判档：含 `chips`/`nsfw` → NSFW 档）、`GlimmerManager.ensure_running(tier=…)` 与 `_release_port()`（只认带 `strata-glimmer`/`serve.server` 命令行的进程再 taskkill）；`BSAI_QwenNodes.py` 后端下拉加「BSAI Glimmer NSFW HTTP（Muse-Glimmer 1.5 30B 最开放版 CHiPS-Abliterated @127.0.0.1:8089）」，分支判断排在标准档 `startswith("BSAI Glimmer")` 之前。

**实测（RTX 5090 Laptop 24 GB，本机跑通）**：`bsai_model_manager.py glimmer-nsfw` 启动 → 引擎日志确认吃到相对路径（`--model ../../../models/LLM/Muse-Glimmer-1.5-30B NSFW/…`、mmproj 同样相对）、约 7 分钟 ready，`/v1/models` 返回 `glimmer-gsq-rco-chips-iq3_s`，device bytes 16.46 GiB，显存占用约 20.9 GB；出字正常（推理模型，`reasoning_content` 与 `content` 分离）；`/metrics` 显示 `drafting=dflash2`、每 token 约 2.6–3.2 个草稿、接受率 19–24%，decode 60.7 / 89.5 tok/s（同参数标准档 k7 为 66.0 / 93.6），说明 `--draft-k 7` 已在 NSFW 档生效。切档实测：`POST /api/switch {"model":"glimmer-nsfw"}` 从标准档切换 → 日志依次 `切换前释放 glimmer @8089` → `切换前收掉上一档 Glimmer 引擎（同族互斥）` → `Started … (tier=glimmer-nsfw)`，旧引擎显存立即回落到 2.5 GB 后重新加载到 ready，全程无双 30B 并存。节点侧单测：`_glimmer_tier_of_ids(["glimmer-gsq-rco-chips-iq3_s"])` → `glimmer-nsfw`，`ensure_running(tier="glimmer-nsfw")` 在服务已在跑时 0.0 s 返回 `already_running`（不重启引擎）。**验证口径：本机全链路实测通过（起服 / 出字 / 切档 / 节点判档），已随本次提交推送。**

**换机同步**：`git pull` 拿代码与补丁，随后 `python tools/upstream_sync.py apply --targets control shapes --shapes glimmer` 落引擎；NSFW 权重需单独放到 `models/LLM/Muse-Glimmer-1.5-30B NSFW/`（四档任选其一 + 两个侧车）。首次切档时若配置不存在，管理器调控制侧 `setup.py` 自动生成并导出 tokenizer 到 `models/LLM/Qwen3.8-Flash-Next/Strata-data/packs/glimmer-gsq-rco-chips-iq3_s/tokenizer`；生成物里写死的绝对路径会在拉起前被自愈改成相对。权重缺失只报 not ready，不会后台下载。

**English**: a second Glimmer tier — **NSFW, CHiPS-Abliterated** — is wired in as `glimmer-nsfw` (family still `glimmer`). It reuses the **same** `strata-glimmer` **0.1.94** engine, the **same 8089** port and the **same** mmproj / DFlash-2 sidecars as the standard tier; only the main GGUF is swapped for the abliterated build. A 30B occupies VRAM exclusively (measured `device bytes 16.46 GiB` on IQ3_S), so the two tiers are **mutually exclusive**: switching to one tears the other down first, and two 30B models never share the card.

Upstream `Strata-0.1.96/strata_control/glimmer_family.py` already declares these four CHiPS builds (`KUJIRACHAN_GSQ_BUILDS`), so no private patch is needed — control-side `setup.py --family glimmer --model GSQ-RCO-CHiPS-<build>` generates a working config.

Builds: `GSQ-RCO-CHiPS-IQ3_S` (**default**, 12.52 GiB) / `-IQ3_XXS` (11.76 GiB) / `-IQ2_S` (10.99 GiB) / `-IQ2_XS` (10.23 GiB), all named `Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-<build>.gguf`, placed in `ComfyUI/models/LLM/Muse-Glimmer-1.5-30B NSFW/` (a G-drive junction on this box, never on C:). The `mmproj-…-Q8_0.gguf` (2,055,298,080 B) and `dflash-…-Q4_K.gguf` (1,645,665,280 B) sidecars are shared with the standard tier.

**Relative paths are mandatory for this tier**: `--model / --draft / --mmproj / tokenizer` in `strata-glimmer-gsq-rco-chips-iq3_s.json` are written as `../../../models/LLM/…` (relative to `Strata/`, the engine cwd), `cwd="."`, forward slashes inside JSON; only `log` is computed from the local `INSTALL_DIR` (the serve side needs its dirname). Both self-heal paths are now **bidirectionally idempotent**: manager `_heal_glimmer_json()` and node `_heal_glimmer_json_cfg()` first check whether a relative path already resolves into the tier's own folder (via `INSTALL_DIR`) and leave it untouched, so the old "relative → absolute → relative" rewrite-on-every-start is gone; a relative path pointing at the *other* tier's file is re-bound to this tier and still written back as relative. The `BSAI_glimmer-NSFW服务.bat` launcher is fully path-relative as well (`%~dp0`, prefers `Strata\`, otherwise the newest `Strata-*`).

**Wiring**: manager `GLIMMER_VARIANTS` table with per-key `_glimmer_variant/_glimmer_dir/glimmer_model`, `all_models()` registering both tiers (each reporting `nsfw`), variant-aware `_ensure_setup_json` / `_heal_glimmer_json`, the `_PROC_TIER` same-family table in `_unload_other_models`, port maps (`_ENGINE_PORTS`, `_TARGET_ENGINE_EXES`, `_finish_switch`, `/wait`, `/health`), aliases (`glimmer:nsfw` / `glimmer_nsfw` / `nsfw`) and `MANAGER_CAPABILITIES`; workbench `index.html` gains a pink quick button plus an About card (CHiPS builds / mutually exclusive on 8089 / 128K) and `app.js` gains `MODEL_PORTS["glimmer-nsfw"]=8089` and a `BS_MODELS` label; node side `strata_manager.py` gains `GLIMMER_TIERS` / `_glimmer_tier` / `_glimmer_tier_dir` / `_glimmer_tier_of_ids` (tier detected from `/v1/models` ids: `chips`/`nsfw` → this tier), `GlimmerManager.ensure_running(tier=…)` and `_release_port()` (only kills processes whose command line carries `strata-glimmer` / `serve.server`); `BSAI_QwenNodes.py` exposes a second backend option and orders its branch **before** the standard `startswith("BSAI Glimmer")` check.

**Measured here** (RTX 5090 Laptop 24 GB): `bsai_model_manager.py glimmer-nsfw` reaches ready in ~7 min with the engine log showing the relative `--model` / `--mmproj`; `/v1/models` returns `glimmer-gsq-rco-chips-iq3_s`; 16.46 GiB device bytes / ~20.9 GB used; generation works (reasoning model — `reasoning_content` is separate from `content`); `/metrics` shows `drafting=dflash2`, ~2.6–3.2 drafts per token, 19–24% acceptance, decode 60.7 / 89.5 tok/s (standard tier at k7: 66.0 / 93.6), confirming `--draft-k 7` is active on this tier too. Switching via `POST /api/switch {"model":"glimmer-nsfw"}` logs `切换前释放 glimmer @8089` → `切换前收掉上一档 Glimmer 引擎（同族互斥）` → `Started … (tier=glimmer-nsfw)`; VRAM drops to 2.5 GB immediately, then reloads to ready — no overlap of two 30B models. Node-side unit checks: `_glimmer_tier_of_ids(["glimmer-gsq-rco-chips-iq3_s"])` → `glimmer-nsfw`, and `ensure_running(tier="glimmer-nsfw")` returns `already_running` in 0.0 s when the service is up. **Verification scope: full local end-to-end run (start / generation / tier switch / node tier detection), pushed with this commit.**

**On another PC**: `git pull`, then `python tools/upstream_sync.py apply --targets control shapes --shapes glimmer`; drop the NSFW weights into `models/LLM/Muse-Glimmer-1.5-30B NSFW/` (any one build + the two sidecars). If the config is missing on first switch the manager calls control-side `setup.py`, which also exports the tokenizer quartet to `models/LLM/Qwen3.8-Flash-Next/Strata-data/packs/glimmer-gsq-rco-chips-iq3_s/tokenizer`; absolute paths inside the generated file are healed to relative before launch. Missing weights only report not-ready — there is no background download.

### Strata 0.2.43 + 0.2.44 两版两发（2026-12-26）/ control 0.1.96 + hy4 0.1.95 + nemochonk 0.1.96

**中文**：上游把 0.2.43（腾讯 **Hy4.1-Flash** 220B-A12B 进原生 GGUF/`.strata` 引擎，附带 DFly2.1 无损草稿与 Vision 分片）和 0.2.44（**Mistral 5 Nano NemoChonk-95B-A7B**，DMTP-5 草稿默认开）连发两版，**upstream 自己写明只建议跑 Mistral 5 Nano 和混元的人升级**——Qwen4 / DeepSeek 侧本版没有专属提速。本机按这条口径只补新档，不动现有引擎：control 全部角色升到 **0.1.96**，主引擎与 q4_lite 仍是 **0.1.94**（feed 未变），DeepSeek 仍是 **0.1.59**；新装两个形状引擎 `hy4` **0.1.95** 与 `nemochonk` **0.1.96**。

| 形状引擎 | 本机版本 | 包体（cuda13.0-win） | SHA256（前 8 位） |
|---|---|---|---|
| hy4（`strata-hy4.exe`） | **0.1.95**（build `e41448b45db4`） | 580,329,477 B / 装完 766,699,344 B | `c2387df8` |
| nemochonk（`strata-nemochonk.exe`） | **0.1.96**（build `3cc82e5a4e61`） | 571,777,219 B / 装完 718,106,036 B | `97d5c923` |

两包都覆盖 sm_75/80/86/89/90/**120** + compute_120，min driver 580.65（本机 621.24 ≥ 要求），本机 sm_120 在覆盖范围内。

**新增两档接线（工作台 + 全家桶 + 加载器）**：
- 端口避让：8085 已归 Nemotron、8089 归 Glimmer，新档分配 **8090（hy4）** 与 **8091（nemochonk）**；`BSAI_LLM_PORTS` / `BSAI_ENGINE_EXES` / 孤儿清理 / `stop_all_running_engines` 全部登记。
- `Strata\bsai_model_manager.py`：新增 `SHAPE_TIERS` 一张表 + 通用扫描（主包 + Engram/Vision、DMTP-5/Vision/tokenizer 侧车逐件上报）、通用启动链（停别的档 → 缺配置才调 control `setup.py --family hy4-flash|nemochonk` → 按本机权重目录自愈 → `serve/server.py` 拉起 → 等端口就绪），`MANAGER_CAPABILITIES` 加 hy4/nemochonk。
- 工作台前端：两张模型卡 + 两个快捷按钮，`MODEL_PORTS` 加 8090/8091，未下载权重时显示「未下载权重」而不是「未建包」。
- `strata_manager.py`：新增 `Hy4Manager` / `NemoChonkManager`（共用 `_ShapeTierManager`，同 Glimmer 的 `ensure_running/models/base_url/health/stop` 接口）；`BSAI_ComfyUI_Nodes` 后端下拉加两项、`qwen_model_loader.js` 显隐表同步。
- 自检：`tools/upstream_sync.py verify` 新增形状档检查（版本对齐 feed、架构覆盖、驱动），并让 `bind_main_engine` 不覆盖 hy4 的 `component:` exe。

**权重没下（本机现状）**：两档只装了引擎，主包与侧车都没下载，工作台显示「未下载权重」并点名缺哪几个文件。要跑时按下面放（`models\LLM` 本机已联接到 G 盘，不进 C 盘）：
- hy4 → `models\LLM\Hy4.1-Flash\`：AngelSlim GGUF 两片装，默认 **IQ2_CH**（`Hy4.1-flash-IQ2_CH-00001-of-00002.gguf` 62.74 GB + `Hy4.1-flash-IQ2_CH-00002-of-00002.gguf` 63.36 GB 共享 Engram；合计 117.44 GiB），备选 IQ2_AH 125.73 GiB / Q4_K_M 156.79 GiB；另加 `Hy4.1-flash-DFly2.1-Q8_0.gguf`（草稿，0.91 GB）+ `mmproj-Hy4.1-flash-bf16.gguf`（视觉，0.97 GB）+ `tokenizer.json`。上游已不再发新的 SQ-*.strata（旧 Hy4.0 包只能本机只读兼容）。IQ2_CH 官方口径 **64GB 内存**、12GB 卡即可起。
- nemochonk → `models\LLM\NemoChonk\`：`NemoChonk-Nano-95B-A7B-Ultra.strata`（47.22 GiB）/ `-Compact.strata`（35.53 GiB）+ `NemoChonk-Nano-95B-A7B-DMTP5.strata` + `NemoChonk-Nano-95B-A7B-Vision.strata` + `tokenizer\tekken.json`。12GB 卡即可起，本机更建议 Compact。

**验收**：`upstream_sync.py verify` 全绿（含两个新形状档的版本/架构/驱动检查）；`py_compile` 对 `bsai_model_manager.py`、`strata_manager.py`、`BSAI_QwenNodes.py`、`upstream_sync.py` 全 exit 0；`node --check` 过 `serve/web/app.js` 与 `qwen_model_loader.js`；`apply-patches.ps1 -Check` 全部一致；临时端口 8092 起管理器实测 `/api/models` 返回 15 档，hy4/nemochonk 字段与缺件清单正确。**全程没有启动或重启任何服务**（8081 管理器仍是旧进程，重启后才会出现两张新卡）。

**English**: upstream shipped 0.2.43 (Tencent **Hy4.1-Flash** 220B-A12B on the native `.strata` engine with DFly2.1 lossless draft and a Vision shard) and 0.2.44 (**Mistral 5 Nano NemoChonk-95B-A7B**, DMTP-5 draft on by default) back to back, and **upstream itself says only Mistral 5 Nano and Hunyuan users need to upgrade** — there is no Qwen4/DeepSeek-specific gain here. Following that, this machine only added the new tiers and left existing engines alone: every control role is now **0.1.96**, the main engine and q4_lite stay at **0.1.94** (feed unchanged), DeepSeek stays at **0.1.59**; the two new shape engines `hy4` **0.1.95** and `nemochonk` **0.1.96** are installed.

| Shape engine | Local | Package (cuda13.0-win) | SHA256 (first 8) |
|---|---|---|---|
| hy4 (`strata-hy4.exe`) | **0.1.95** (build `e41448b45db4`) | 580,329,477 B / 766,699,344 B installed | `c2387df8` |
| nemochonk (`strata-nemochonk.exe`) | **0.1.96** (build `3cc82e5a4e61`) | 571,777,219 B / 718,106,036 B installed | `97d5c923` |

Both cover sm_75/80/86/89/90/**120** + compute_120 with min driver 580.65 (this machine: 621.24), and local sm_120 is covered.

**Wiring of the two new tiers (workbench + bundle + loader)**: ports **8090 (hy4)** and **8091 (nemochonk)** (8085 is Nemotron, 8089 is Glimmer); registered in `BSAI_LLM_PORTS`, `BSAI_ENGINE_EXES`, orphan reaping and `stop_all_running_engines`. `Strata\bsai_model_manager.py` gained a single `SHAPE_TIERS` table, a generic scanner (main pack plus Engram/Vision or DMTP-5/Vision/tokenizer sidecars, each reported separately) and a generic start path (yield other tiers → generate config through control `setup.py --family hy4-flash|nemochonk` only when missing → heal to local weight dirs → start `serve/server.py` → wait for the port). The workbench got two cards and two quick buttons plus `MODEL_PORTS` 8090/8091, and shows "weights not downloaded" instead of "no pack" for these tiers. `strata_manager.py` gained `Hy4Manager` / `NemoChonkManager` (shared `_ShapeTierManager`, same `ensure_running/models/base_url/health/stop` surface as Glimmer), and `BSAI_ComfyUI_Nodes` exposes both backends in the dropdown and widget-visibility table. `upstream_sync.py verify` now also checks shape engines (feed alignment, arch coverage, driver) and `bind_main_engine` no longer overwrites hy4's `component:` exe.

**Weights are not downloaded here**: only engines are installed; the workbench reports "weights not downloaded" and names the missing files. Drop them into `models\LLM` (junctioned to the G: drive on this box, never on C:): hy4 → `models\LLM\Hy4.1-Flash\` with the AngelSlim two-shard GGUF (default **IQ2_CH**: `Hy4.1-flash-IQ2_CH-00001-of-00002.gguf` 62.74 GB + shared `-00002-of-00002.gguf` 63.36 GB; 117.44 GiB total) plus `Hy4.1-flash-DFly2.1-Q8_0.gguf` (0.91 GB) + `mmproj-Hy4.1-flash-bf16.gguf` (0.97 GB) + `tokenizer.json`; upstream no longer publishes new SQ-*.strata (legacy Hy4.0 packs are read-only local compatibility). nemochonk → `models\LLM\NemoChonk\` with `NemoChonk-Nano-95B-A7B-Ultra.strata` (47.22 GiB) or `-Compact.strata` (35.53 GiB) + `-DMTP5.strata` + `-Vision.strata` + `tokenizer\tekken.json`. IQ2_CH officially wants 64 GB RAM (this box has 63.5 GB) and starts on a 12 GB card, while NemoChonk Ultra/Compact is the better fit on 12 GB VRAM.

**Verified**: `upstream_sync.py verify` all green (including both new shape engines' version/arch/driver checks); `py_compile` exit 0 for `bsai_model_manager.py`, `strata_manager.py`, `BSAI_QwenNodes.py` and `upstream_sync.py`; `node --check` passes for `serve/web/app.js` and `qwen_model_loader.js`; `apply-patches.ps1 -Check` reports no drift; a temporary manager on port 8092 returned 15 tiers from `/api/models` with correct hy4/nemochonk fields and missing-file lists. **No service was started or restarted** (the 8081 manager is still the old process; the two new cards appear after it is restarted).

**On another PC**: run `python tools/upstream_sync.py apply --targets control shapes --shapes hy4 nemochonk` (control 0.1.96 is required for the `hy4-flash` / `nemochonk` families). Then place weights as above; the first switch generates `strata-hy4-flash-sq-64.json` / `strata-nemochonk-ultra.json` automatically.

### Strata 0.2.42 全组件升级（2026-12-25）/ control 0.1.94 + 主引擎 0.1.94 + q4_lite 0.1.94 + glimmer 0.1.94

**中文**：上游 v0.2.42（2026-12-24 20:43 UTC 发布）把 control、主引擎、q4_lite 全部刷到 **0.1.94**，并且**第一次在 feed 里给出独立的 `glimmer` 形状引擎**（`strata-glimmer.exe`）。本机四条线一次装齐，8080 主档 / 8086 q4s / 8083 DeepSeek 三个工作台统一跑 control `Strata-0.1.94`；DeepSeek 专用引擎 `strata-dsv41` 上游未动，仍是 **0.1.59**。

| 组件 | 升级前 | 升级后 | 包 |
|---|---|---|---|
| control | 0.1.93 | **0.1.94** | `strata-control-0.1.94-windows-x86_64.zip` 65,528,637 B / sha256 `2563b53e…` |
| 主引擎（8080） | 0.1.93 | **0.1.94** | `strata-engine-0.1.94-windows-x86_64-cuda-cuda13.tar.gz` 548,324,308 B / sha256 `652e732c…` |
| q4_lite（8086） | 0.1.93 | **0.1.94** | `strata-q4-lite-0.1.94-windows-x86_64-cuda-cuda13.tar.gz` 562,298,760 B / sha256 `1ddfdc56…` |
| glimmer（8089，首次装） | —（只有 0.1.93） | **0.1.94** | `strata-glimmer-0.1.94-windows-x86_64-cuda-cuda13.tar.gz` 581,056,851 B / sha256 `7bb2a564…` |
| dsv41（8083） | 0.1.59 | 0.1.59（未动） | 上游未更新 |

四个包同 build `20026432573c+cuda13.0`，archs 75/86/89/120，`kqp_fix=1`，vision gpu-cuda13，min driver 580.65；glimmer 的 component archs 覆盖 sm_75/80/86/89/90/120/compute_120，`strata-glimmer.exe` 179.7 MB + cuBLAS 505 MB。

**本版对 NVIDIA + Qwen4-35B-A3B 依旧没有专属 tok/s 数字**：头条提速在 NemoChonk-Nano-95B-A7B 官方五档 GGUF 与 Muse-Glimmer / DeepSeek 上；唯一的 Qwen4 数字在 **Intel Arc Pro B70**（Q4_K_S + DFlash-2 4K TG 199.6→244.9 tok/s = +22.7%，PP +27.7%），随「All 4 Intel Arc Engines Accelerated」只落 sycl 包，cuda13 包吃不到。Qwen4 侧本版实质是安全与稳定性：量化删除不再误伤其它量化权重、serving 中拒删、Qwen4 Loop + DFlash-2 草稿守卫、`--vram-reserve-mib` 正式进 `--help`、`--vision gpu|cpu` 转发修复。

**顺带修掉一个真 bug（Glimmer / DeepSeek 节点起不来）**：`GlimmerManager.ensure_running()` 与 `DeepSeekManager.ensure_running()` 原先硬走 `StrataManager.find_install()`，而 `Strata/` 源码 checkout 停在 `011c9e6`、pin 是 `a34979f`（v0.2.20），`Strata/engine` 又在本机清理时删掉了 → pin 兜底也过不了，于是 8089/8083 从节点自动启动必然报 `No Strata engine install found`。现在新增 `_local_strata_dir()`：插件内 `Strata/` 只带 `setup.py`/`START-HERE.bat` 即算可用 install 目录（引擎 exe 本来就走 `engines/` 的 component），Glimmer 与 DeepSeek 的 1214 四条 JSON 通道改用它兜底；老的 `setup.py` 自编译通道仍严格校验 pin。**注意：这条是 Python 代码改动，必须重启 ComfyUI 才生效。**

**验收**：四包大小 / SHA256 与 feed 一致；`tools/upstream_sync.py verify` 全绿（21 项，`verify_ok=True`：三角色 control、引擎与 q4_lite 对齐、sm_120 覆盖、驱动 621.24 ≥ 580.65、主档 exe 可解析、管理器与补丁一致）；新 control `node --check serve/web/app.js`、`py_compile serve/server.py + webfiles.py` 均 exit 0；主引擎 16 个参数全在（`--resident-budget-gib` 仍是隐藏参数，历史可用），glimmer 7 个参数全在；`_glimmer_control_dir()` 解析到 `Strata-0.1.94`、`component:strata-glimmer` 按 `newest_installed_version` 自动命中 0.1.94、`_env_guard("glimmer"/"q4_lite")` 均返回「0.1.94 已就绪」。落盘改绑：主档 4 份 config 由 `apply` 自动绑 0.1.94，`strata-q4-run-8086.json` 手动改 `exe`/`lib_dirs`/`vision.exe`（备份 `.bak_20261225`），8083 四份 deepseek config 仍 `engine-dsv41\0.1.59`。**全程没有启动或重启任何服务。**

**其他机器怎么同步**：`git pull` 只拿代码 / run-json 模板 / 补丁，control、引擎、run config 都在 `.gitignore` 里 —— **必须**再跑 `python tools/upstream_sync.py apply --targets control engine shapes --shapes q4_lite glimmer`（要 DeepSeek 引擎另加 `--dsv41`）。`--shapes` 默认只补 `q4_lite`，**glimmer 档必须显式带上**，否则 8089 还会指向旧引擎。

**English**: upstream v0.2.42 (published 2026-12-24 20:43 UTC) moves **control, the main engine and q4_lite to 0.1.94**, and for the first time ships a **standalone `glimmer` shape engine** (`strata-glimmer.exe`) in the feed. All four lines were installed here in one pass; the 8080 main / 8086 q4s / 8083 DeepSeek workbenches all run control `Strata-0.1.94`; the DeepSeek-only `strata-dsv41` stays at **0.1.59** (upstream did not bump it).

| Component | Before | After | Package |
|---|---|---|---|
| control | 0.1.93 | **0.1.94** | `strata-control-0.1.94-windows-x86_64.zip` 65,528,637 B / sha256 `2563b53e…` |
| main engine (8080) | 0.1.93 | **0.1.94** | `strata-engine-0.1.94-windows-x86_64-cuda-cuda13.tar.gz` 548,324,308 B / sha256 `652e732c…` |
| q4_lite (8086) | 0.1.93 | **0.1.94** | `strata-q4-lite-0.1.94-windows-x86_64-cuda-cuda13.tar.gz` 562,298,760 B / sha256 `1ddfdc56…` |
| glimmer (8089, first install) | — (only 0.1.93) | **0.1.94** | `strata-glimmer-0.1.94-windows-x86_64-cuda-cuda13.tar.gz` 581,056,851 B / sha256 `7bb2a564…` |
| dsv41 (8083) | 0.1.59 | 0.1.59 (unchanged) | not bumped upstream |

All four share build `20026432573c+cuda13.0`, archs 75/86/89/120, `kqp_fix=1`, vision gpu-cuda13, min driver 580.65; the glimmer component covers sm_75/80/86/89/90/120/compute_120 (`strata-glimmer.exe` 179.7 MB plus 505 MB of cuBLAS).

**Still no Qwen4-specific tok/s number on NVIDIA**: the headline gains belong to the NemoChonk-Nano-95B-A7B quants and to Muse-Glimmer / DeepSeek. The only Qwen4 figures are on **Intel Arc Pro B70** (Q4_K_S + DFlash-2, 4K TG 199.6 → 244.9 tok/s = +22.7%, PP +27.7%) and they ship with the sycl engine package, which the cuda13 package does not include. On Qwen4 this release is safety/stability: deleting one quant no longer breaks sibling weight files, deletion is refused while serving, a Qwen4-Loop + DFlash-2 draft guard, `--vram-reserve-mib` promoted into `--help`, and a `--vision gpu|cpu` forwarding fix.

**Plus one real bug fixed (Glimmer / DeepSeek tiers refused to start from a node)**: `GlimmerManager.ensure_running()` and `DeepSeekManager.ensure_running()` went strictly through `StrataManager.find_install()`, but the `Strata/` source checkout sits at `011c9e6` while the pin is `a34979f` (v0.2.20) and `Strata/engine` was removed during an earlier cleanup — so even the offline fallback failed and the 8089/8083 auto-start always died with `No Strata engine install found`. A new `_local_strata_dir()` treats the in-plugin `Strata/` as a usable install dir whenever it carries `setup.py` / `START-HERE.bat` (the engine exe is resolved from `engines/` components anyway); Glimmer and the four DeepSeek 1214 JSON tiers now fall back to it, while the legacy `setup.py` build path still enforces the pin. **This is Python code — restart ComfyUI for it to take effect.**

**Verified**: package sizes / SHA256 match the feed; `tools/upstream_sync.py verify` passes all **21** checks (`verify_ok=True`: role controls, engine + q4_lite alignment, sm_120 coverage, driver 621.24 ≥ 580.65, main exe resolution, manager/patch consistency); the new control passes `node --check serve/web/app.js` and `py_compile serve/server.py + webfiles.py`; all 16 main-engine flags are present (`--resident-budget-gib` remains hidden, as before) and all 7 glimmer flags are present; `_glimmer_control_dir()` resolves `Strata-0.1.94`, `component:strata-glimmer` auto-selects 0.1.94 via `newest_installed_version`, and `_env_guard("glimmer"/"q4_lite")` reports `0.1.94 ready`. On disk: `apply` rebound the four main configs, `strata-q4-run-8086.json` had `exe` / `lib_dirs` / `vision.exe` updated (backup `.bak_20261225`), and the four DeepSeek configs still point at `engine-dsv41\0.1.59`. **No service was started or restarted.**

**On another PC**: `git pull` brings only code, run-json templates and patches — control dirs, engines and run configs are git-ignored, so you **must** run `python tools/upstream_sync.py apply --targets control engine shapes --shapes q4_lite glimmer` (add `--dsv41` for the DeepSeek engine). `--shapes` defaults to `q4_lite` alone; **the glimmer tier only upgrades when you list it explicitly**, otherwise 8089 keeps pointing at the old engine.

### 换机全自动引导：任何电脑 / 显卡 / 环境，放好文件就自动跑（2026-12-24）/ Zero-touch bootstrap on any PC, any GPU

**中文** —— 新增插件内置的 `bsai_env_bootstrap.py`，ComfyUI 启动 8 秒后自动在后台跑一次（也可手动 `python bsai_env_bootstrap.py apply`），把“跟本机硬件绑定、又不能进仓库”的东西全部按本机实际情况生成，不再需要人执行 `apply`：

- **探测**：平台（windows/linux/macos）× 显卡厂商（NVIDIA / AMD / Intel Arc / Apple）× 算力（`sm_120` / `sm_89` / `sm_86` / `sm_75`）× 驱动版本 × 显存 × 内存 × 卡数。
- **选变体**：从上游 feed 里按“平台 + 厂商 + 算力∩archs + 驱动≥min_driver”挑唯一装得上的包——NVIDIA 走高驱动 `cuda13`、驱动偏旧自动退回 `cuda12`；AMD 走 `hip`、Intel Arc 走 `sycl`、macOS 走 `metal`；挑不到时写清每个候选被拒的原因（例如 `驱动 535.00 < 要求 580.65`），不会硬装错包。
- **补二进制**：control 包体、主引擎、`q4_lite`、`glimmer` 引擎缺失就地下载并 sha256 校验（镜像按 gh-proxy → ghfast → 直连回退）；已经装好且适配本机的档**不重装、不升级**（要升才加 `--upgrade`）。
- **修 run config**：只改“跑不动”的字段——失效的 `exe` 重新绑定到本机引擎（`component:` 引用解析不到时改相对路径）、失效的引擎 `lib_dirs` 补回、`vision.exe` 指到真实存在的那份、`--resident-budget-gib / --vram-reserve-mib / --kv-resident / --max-context / --prefill` 明显超出本机显存内存时才拉回合理区间、`gpu` 序号超过卡数改 0、端口被**非同族**进程占用时顺延；采样/档位参数（`--spec / --kv / --mtp / --expert-cache` 等）一律不动，改前留 `.bak_before_bootstrap`。
- **六个服务启动器同样自愈**：`BSAI_Strata服务.bat` / `BSAI_Qwen4-Strata服务.bat` / `BSAI_DeepSeek服务.bat` / `BSAI_glimmer服务.bat` / `BSAI_NInfer2.0服务.bat` / `BSAI_Basalt服务.bat` 双击后，都由插件侧 `Strata\bsai_model_manager.py` 在起服务前跑同一套自愈（按模型名映射档位：`IQ*`→主引擎、`qwen4s`→q4_lite、`glimmer`→glimmer、`deepseek`→`Strata\engine-dsv41`、`ninfer`→NInfer 2.0 引擎、`basalt`/`flint`→只保证共用的 control 在位）。本机已齐时 0.1–0.4 秒只读返回、不联网；缺件才补。**启动器文件本身一个字不改**（不写环境变量、不加新参数），接线点全在插件自己目录。全新克隆的机器若连 `Strata\bsai_model_manager.py` 都没有（该目录在 `.gitignore` 里），自愈会从跟踪的补丁本 `bsai-patches/serve-bsai-model-manager.py` 直接还原，启动器照样能找到入口。
- **日志与报告**：`_logs/env_bootstrap.log` 一行一条，`_logs/env_bootstrap.json` 落本机指纹与本次动作；全部就绪时只写一行“已就绪”，不改文件。
- **开关**：`BSAI_STRATA_AUTOHEAL=0` 关掉启动自动跑；`BSAI_STRATA_AUTOHEAL_DOWNLOAD=0` 只修本地不下载；`BSAI_STRATA_AUTOHEAL_INTERVAL_H` 两次自动跑最小间隔（默认 6 小时）。手动入口：`python bsai_env_bootstrap.py plan|apply|report|probe`，或 `python tools/upstream_sync.py bootstrap [--plan-only] [--no-download] [--upgrade]`。
- **运行期兜底**：`StrataManager` / `StrataQ4Manager`（8086）/ `GlimmerManager`（8089）在起引擎前先过一道 `_env_guard`：引擎缺失或不适配本机显卡时先补再起，补不上就返回原因，不会带着错配置硬起。

**边界**：只改插件自己目录内的文件（`engines/`、`Strata-*/`、`Strata\*.json`、根目录 `strata-*-run-*.json`）；不碰启动器（.bat/.cmd/.ps1）、不写环境变量、不动 ComfyUI 主程序、不自动下载权重、不启停任何服务。

**English** —— New built-in `bsai_env_bootstrap.py`. Eight seconds after ComfyUI starts it runs once in a background thread (or run it by hand: `python bsai_env_bootstrap.py apply`) and regenerates everything that is machine-bound and therefore cannot live in git:

- **Probe**: platform (windows / linux / macos) × GPU vendor (NVIDIA / AMD / Intel Arc / Apple) × compute capability (`sm_120`, `sm_89`, …) × driver × VRAM × RAM × GPU count.
- **Pick the variant**: from the upstream feed, the only package that satisfies platform + vendor + `archs ∩ local sm` + `driver ≥ min_driver` — NVIDIA gets `cuda13`, older drivers fall back to `cuda12`; AMD gets `hip`, Intel Arc `sycl`, macOS `metal`. When nothing fits, every rejection reason is printed (e.g. `driver 535.00 < required 580.65`) instead of installing the wrong build.
- **Install binaries**: control bundle, main engine, `q4_lite`, `glimmer` engine are downloaded on demand with sha256 verification (mirror fallback gh-proxy → ghfast → direct). A tier that already fits this machine is left alone — no reinstall, no silent upgrade (`--upgrade` opts in).
- **Repair run configs**: only what cannot run — dead `exe` rebound to the local engine (`component:` refs fall back to a relative path when unresolvable), dead engine `lib_dirs` restored, `vision.exe` pointed at a file that exists, `--resident-budget-gib / --vram-reserve-mib / --kv-resident / --max-context / --prefill` clamped only when they exceed this machine's VRAM/RAM, `gpu` index reset when there are fewer cards, ports shifted only when a **foreign** process holds them. Sampling/tier arguments (`--spec / --kv / --mtp / --expert-cache`, …) are never touched; a `.bak_before_bootstrap` copy is written first.
- **The six service launchers self-heal too**: double-clicking `BSAI_Strata服务.bat`, `BSAI_Qwen4-Strata服务.bat`, `BSAI_DeepSeek服务.bat`, `BSAI_glimmer服务.bat`, `BSAI_NInfer2.0服务.bat` or `BSAI_Basalt服务.bat` now runs the same heal inside the plugin (`Strata\bsai_model_manager.py`) before the service starts, mapping the model name to a tier (`IQ*`→main engine, `qwen4s`→q4_lite, `glimmer`→glimmer, `deepseek`→`Strata\engine-dsv41`, `ninfer`→NInfer 2.0 engine, `basalt`/`flint`→shared control only). When everything already fits, it returns in 0.1–0.4 s read-only with no network; only missing pieces are fetched. **The .bat files themselves are not touched** — no env vars, no extra arguments; the hook lives entirely inside the plugin directory. On a fresh clone that lacks even `Strata\bsai_model_manager.py` (the directory is gitignored), the heal restores it from the tracked patch copy `bsai-patches/serve-bsai-model-manager.py`, so the launchers still find their entry point.
- **Logs**: one line per action in `_logs/env_bootstrap.log`, machine fingerprint + actions in `_logs/env_bootstrap.json`. A healthy machine gets a single “ready” line and no file changes.
- **Switches**: `BSAI_STRATA_AUTOHEAL=0` disables the startup run; `BSAI_STRATA_AUTOHEAL_DOWNLOAD=0` repairs locally only; `BSAI_STRATA_AUTOHEAL_INTERVAL_H` sets the minimum gap (6 h). Manual: `python bsai_env_bootstrap.py plan|apply|report|probe` or `python tools/upstream_sync.py bootstrap`.
- **Runtime guard**: `StrataManager`, `StrataQ4Manager` (8086) and `GlimmerManager` (8089) call `_env_guard` before starting an engine — missing or non-fitting engine is fixed first, otherwise the start is refused with the reason instead of running a broken config.

**Scope**: plugin-owned files only (`engines/`, `Strata-*/`, `Strata\*.json`, root `strata-*-run-*.json`); no launcher scripts, no environment variables, no changes to ComfyUI itself, no weight downloads, no service start/stop.

### 换机到底能自动到哪一步：git 带什么、还得补什么（2026-12-24 实测）/ How far does a `git pull` actually get you? (measured)

**中文** —— 一句话：**代码靠 git，二进制靠自愈下载，权重靠人落位。** 三者分开看，才不会出现“拉完还是跑不起来”。

| 前置条件 | 怎么查 | 不满足会怎样 |
|---|---|---|
| 目标机的插件目录**本身**是 git 仓库 | `Test-Path .git` | `git pull` 不生效——git 会落到上层 `ComfyUI\.git`，把主程序仓库动脏，而插件一个字没更新 |
| 首次能联网（GitHub / gh-proxy / ghfast） | `python tools\upstream_sync.py check` | 自愈无法补 control 与引擎（约 1.7 GB）；离线机器只能把 `engines\` 与 `Strata-0.1.9x\` 整目录拷过去 |
| 权重已在 `ComfyUI\models\LLM\<家族>\` | 看目录里是否有 `.strata` / pack | 自愈**不会**下权重（有意为之：体积大且不进 C 盘）；缺权重时只如实报缺，不会假装能跑 |
| 显卡驱动 ≥ 所选变体的 `min_driver` | `nvidia-smi` | 选变体阶段就被**明确拒绝**并写明原因（如 `驱动 535.00 < 要求 580.65`），不会硬装错包 |
| 整合包 `python\python.exe` 与五个 `.bat` 在包根 | 看包根 | 自愈代码没有宿主可跑；这属于整合包缺失，不是插件能补的 |

**目标机目录如果不是 git 仓库**（常见于“整目录拷贝”过来的旧机器），先原地 git 化再谈拉取——`Strata\`、`engines\` 都在 `.gitignore` 里，不会被覆盖：

```powershell
cd ComfyUI\custom_nodes\BSAI-LLM-Strata
git init; git remote add origin git@github.com:xm6018924/BSAI-LLM-Strata.git
git fetch origin main; git checkout -f -B main origin/main
```

**实测案例（4090 机 `DESKTOP-MD09MC6`，2026-12-24）**：插件目录 49 项、**没有 `.git`**、没有 `tools\`（连 `upstream_sync.py` 都没有）、没有 `engines\`、没有任何 `Strata-0.1.x`；`Strata\bsai_model_manager.py`（旧版）与五个 `.bat` 在、整合包 python 在、驱动 621.40（≥580.65 ✅）、权重 `Qwen4-35B-A3B-Strata`（Compact 11.5 G / Balanced 22.6 G / MTP / PLE-Q4）加 glimmer、DeepSeek、Basalt 全在。结论：**它缺的恰好是“git 身份 + control/引擎”，权重反而齐**——git 化 + 启动一次，之后就是双击即跑。

**English** — One line: **code comes from git, binaries come from the heal, weights come from you.** Treating them separately is what keeps “pulled everything, still won't run” from happening.

| Prerequisite | How to check | If it is missing |
|---|---|---|
| The target plugin directory is **itself** a git repo | `Test-Path .git` | `git pull` does nothing useful — git resolves to the parent `ComfyUI\.git`, dirtying the ComfyUI repo while the plugin stays untouched |
| First run can reach the network (GitHub / gh-proxy / ghfast) | `python tools\upstream_sync.py check` | The heal cannot fetch control + engines (~1.7 GB); an offline machine must receive `engines\` and `Strata-0.1.9x\` as a folder copy |
| Weights already under `ComfyUI\models\LLM\<family>\` | look for `.strata` / packs | The heal **never** downloads weights (by design: huge, and never onto C:); it reports the gap honestly instead of pretending to run |
| Driver ≥ `min_driver` of the chosen variant | `nvidia-smi` | Rejected at variant-selection with the exact reason (e.g. `driver 535.00 < required 580.65`) — no wrong build is installed |
| The bundle's `python\python.exe` and the five `.bat` launchers sit at the package root | check package root | The heal has no host to run in; that is a bundle problem, not something the plugin can fix |

**If that directory is not a git repo** (typical for a machine that received a folder copy), make it one first — `Strata\` and `engines\` are gitignored and survive:

```powershell
cd ComfyUI\custom_nodes\BSAI-LLM-Strata
git init; git remote add origin git@github.com:xm6018924/BSAI-LLM-Strata.git
git fetch origin main; git checkout -f -B main origin/main
```

**Measured case (RTX 4090 machine `DESKTOP-MD09MC6`, 2026-12-24)**: 49 entries, **no `.git`**, no `tools\` (not even `upstream_sync.py`), no `engines\`, no `Strata-0.1.x` at all; a stock `Strata\bsai_model_manager.py` and the five `.bat`s are present, the bundle python is present, driver 621.40 (≥580.65 ✅), and the weights are all there (`Qwen4-35B-A3B-Strata` Compact 11.5 GB / Balanced 22.6 GB / MTP / PLE-Q4, plus glimmer, DeepSeek, Basalt). So what it lacks is exactly “git identity + control/engines”; after git-init and one startup it is double-click-ready.

### 流式与 DSpark：参数已确认真正生效，但本机收益受 USB 盘限制（2026-12-24）/ DS4_STREAM + DSpark are now genuinely live — but the gain is capped by the external drive

**中文**：两处“参数写了但没生效”已修好，并用引擎日志逐条证实。但**推翻上一版 README 的“5.3 倍”说法**——那个数字来自短请求 + prompt 缓存复用，不可稳定复现；用同一批 prompt 做严格 A/B 后，本机真实情况是：参数生效了，收益却很小，个别组合明确负收益。

| 问题 | 原因（引擎日志原文） | 修法 |
|---|---|---|
| `DS4_STREAM` 没生效 | `the one-GPU decode path ... off (v1.1.27's path: DS4_STREAM=0, nothing streams)` | 四档 run json 的 `env` 统一加 `DS4_STREAM=1`；开后引擎报 `decode path: on - the PCIe lane streams CPU-lane experts from RAM on this GPU` |
| `--dspark auto` 等于没开 | `DSpark not loaded: the routed experts (157 GB) are far more than the GPU holds (21 GB), where its verify rounds read 3.3x a token's bytes and gain nothing (--dspark on loads it anyway)` | 速度档（`exp4-stream`、`dspark`）显式 `--dspark on`，其余保留 `auto` |

**本机 A/B（2026-12-24 二轮，同机同 prompt，max_tokens 120，temperature 0.6）**：

| 配置 | decode | 120 tok 请求总时长 | 备注 |
|---|---|---|---|
| `DS4_STREAM=1` + `auto`（`exp4` 档，**本机首选**） | 1.76 / 2.00 tok/s | 106–117 s | RAM store 34.4 GB / 2840 槽；VRAM 专家约 1045 |
| `DS4_STREAM=1` + `--dspark on`（`exp4-stream` 档） | 0.80 / 1.39 / 1.55 tok/s | 108–203 s | RAM store 33.6 GB；VRAM 专家压到 **593/15744**，CPU lane 涨到 15151 专家 / 155.1 GB；空闲内存只剩 7.7 GB |

**三条硬结论**：

1. **DSpark 在本机是负收益**（decode 1.4 vs 2.0 tok/s），引擎自己的拒绝理由是对的：草稿校正轮要读 3.3 倍字节，而专家躺在 0.4 GB/s 的盘上。
2. **`DS4_STREAM` 有正收益但不夸张**：decode 从无流式的 1.37 提到 1.76–2.00 tok/s（约 +30~45%），prefill 几乎不动。
3. **真瓶颈是存储，不是参数**：`ds4: the disk 0.40 GB/s`——G 盘是 USB 外置盘，而 155 GB 专家每次都要从它读。这是唯一 10 倍量级的改动点（换内置 NVMe / 加内存到 128 GB 让 RAM store 从 34 GB 升到 ~80 GB）。

**预热必须知道**：引擎启动要读入热点专家，`RAM store: 2767 of the profile's hottest experts read in (23.5 GB) in 62.3 s`；之后前 2–3 个请求仍在爬坡（149 s → 31 s → 14 s → 12.7 s）。刚启动就测速会低估一半以上；同 prompt 二次请求走复用（如 `105 reused + 17 read`），不算真实 prefill。

**四档定位（不重叠，按实测标注意义）**：普通档 = 6 专家 + `auto`（质量默认）；`dspark` 档 = 6 专家 + `--dspark on`（DSpark 专用档，本机偏慢，留作换盘/加内存后复测）；`exp4` 档 = 4 专家 + `auto`（**本机综合最快**）；`exp4-stream` 档 = 4 专家 + `--dspark on`（DSpark + 4 专家，本机实测最慢，仅作对照）。

**跨机自愈**：`apply_bsai_patches()` 会自动给 DeepSeek 的 run json 补 `DS4_STREAM=1`（原件留 `.bak_stream`），并把 `exp4-stream` 档的 `--dspark` 置 `on`，老机器 `git pull` 后无需手改。注意：若 8083 由常驻 `serve/server.py` 代理启动，**改动后必须重启该代理**，否则它用内存里的旧参数重拉引擎，`DS4_STREAM` 仍是 0。

**English**: both inert settings are now genuinely live and proven by engine logs — but this **supersedes the earlier "5.3x" claim in this README**, which came from short requests plus prompt-cache reuse and is not reproducible. A strict same-prompt A/B shows the parameters are live but the gain is small, and one combination is clearly negative.

On the same box (RTX 5090 Laptop 24 GB, 63.5 GB RAM, weights on a 0.4 GB/s USB drive, `max_tokens` 120, temperature 0.6): `DS4_STREAM=1` with `--dspark auto` (the `exp4` tier, **the best choice here**) decodes at 1.76–2.00 tok/s and finishes a 120-token request in 106–117 s, with a 34.4 GB / 2840-slot RAM store and ~1045 experts in VRAM. Adding `--dspark on` (the `exp4-stream` tier) drops to 0.80–1.39–1.55 tok/s and 108–203 s: DSpark squeezes VRAM-resident experts down to **593 of 15744** while the CPU lane grows to 15151 experts / 155.1 GB, and free RAM falls to 7.7 GB. Three conclusions: (1) DSpark is a net loss here, exactly as the engine argues (`verify rounds read 3.3x a token's bytes` while experts sit on a 0.4 GB/s disk); (2) `DS4_STREAM` helps decode modestly (1.37 → 1.76–2.00 tok/s, ~+30–45%) and barely moves prefill; (3) the real bottleneck is storage — `ds4: the disk 0.40 GB/s` — so the only order-of-magnitude fix is an internal NVMe plus more RAM (34 GB store → ~80 GB at 128 GB RAM). Warm-up is unavoidable: `2767 of the profile's hottest experts read in (23.5 GB) in 62.3 s`, and the first 2–3 requests still climb (149 → 31 → 14 → 12.7 s); a repeat of the same prompt hits the cache (`105 reused + 17 read`) and must not be counted as real prefill. Tier meaning, per measurement: normal = 6 experts + `auto`; `dspark` = 6 experts + `--dspark on` (DSpark-only tier, slower here, kept for a re-test after a disk/RAM upgrade); `exp4` = 4 experts + `auto` (**fastest overall here**); `exp4-stream` = 4 experts + `--dspark on` (slowest here, kept as a control). `apply_bsai_patches()` self-heals run json files with `DS4_STREAM=1` and flips `exp4-stream` to `--dspark on`. Caveat: if port 8083 is served by the long-lived `serve/server.py` proxy, **restart that proxy after changing configs** — otherwise it relaunches the engine from cached arguments and `DS4_STREAM` stays 0.

### Muse-Glimmer 1.5 30B 新档接入（2026-12-24）/ Meta Muse-Glimmer 1.5 30B tier wired in — port 8089

**中文**：按上游 `glimmer_family.py` 的口径，把 **Meta Muse-Glimmer 1.5 30B** 作为新一档接入管理器、工作台与全家桶插件，档位键 `glimmer`，家族 `glimmer`，架构 `muse-glimmer`，引擎 `strata-glimmer` **0.1.94**（Windows x64 / CUDA13，架构 sm_75/80/86/89/90/120/compute_120，最低驱动 580.65），OpenAI 兼容 API 在 `http://127.0.0.1:8089/v1`。端口避让：8085 已归 Nemotron，故 glimmer 分配 **8089**。

**权重**（`ComfyUI/models/LLM/glimmer/`，Apache-2.0；主模型 GGUF + mmproj 视觉侧车 + DFlash-2 投机解码草稿侧车三件套）：

| 文件 | 大小 | SHA256 |
|---|---|---|
| `Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_S.gguf`（默认档，12.52 GiB） | 13,442,362,880 B | `646f88d3fc5837a5d1c2a5e698c26669c800ca3a693ad069301708849ea984a5` |
| `mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf`（视觉投影） | 2,055,298,080 B | `8934867026bc5c3a34ae42a2fc56b122c30c4e3e8c6724c3ec5ab598371dc107` |
| `dflash-Muse-Glimmer-1.5-30B-Q4_K.gguf`（DFlash-2 草稿） | 1,645,665,280 B | `c3e5501f312c505bd77debe4094e45a192aa7b06ec0d7e3a7a3ce0492b15d076` |

管理器识别 12 个主模型构建（IQ2_XS / IQ2_S / IQ3_XXS / IQ3_S / NVFP4 / UD-Q4_K_XL / UD-IQ4_XS / UD-Q5_K_XL / UD-Q6_K_XL / Q8_0 / BF16 / INT4-Q4_K），默认 `GSQ-RCO-IQ3_S`；缺侧车时工作台单独上报 `has_mmproj` / `has_dflash`。默认上下文 131,072，最大 1,048,576。

**改动落点**：管理器后端（glimmer 常量 / 目录扫描 / `MODELS` 注册 / 能力指纹 / 启动分支 / health 与等待页端口映射）、工作台快捷按钮 + About 模型卡片、`strata_manager.py` 孤儿白名单补 `strata-glimmer.exe` 与端口 8089、`apply-patches.ps1` 能力自检正则补 glimmer。全家桶两处：`BSAI-MiniMAX-H3-Prompt` 把 `glimmer` 目录登记为引擎专属（llama.cpp 误选会被引导切档）；`BSAI-ComfyUI-Magi-2` LLM 预设新增 `Muse-Glimmer (8089)` → `http://127.0.0.1:8089/v1`。

**验收（本机静态核验 + 配置生成离线通过，未起服务）**：三文件大小 / SHA256 与上游钉值一致；`strata-glimmer.exe --version` 退出码 0，输出 `strata-glimmer 0.1.93 (muse-glimmer)`；管理器 `glimmer_model()` 返回 `ready=true`、`has_mmproj=true`、`has_dflash=true`；控制侧 `shape_engine.find("glimmer")` 正确解析到已安装引擎目录；三个 GGUF 头部 magic 均为 `GGUF`。补测：缺失配置时由 bundle `setup.py` 自动生成 `strata-glimmer-gsq-rco-iq3_s.json` 成功，tokenizer 四件套落盘 G 盘，`component:strata-glimmer` 离线解析到本机引擎 exe。**8089 引擎尚未实际启动跑片，运行时验收待补。**

**来源**：引擎包来自 GitHub release `Niko1221/Strata` v0.2.42 的 `strata-glimmer-0.1.94-windows-x86_64-cuda-cuda13.tar.gz`；权重来自 hf-mirror 镜像 `ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF`（pinned revision `50d3ef7c9a9df569ab7ada95cb9bd816bb9279e1`）。

**换机同步（其他电脑）**：`git pull` 只拿到代码、run-json 模板与补丁；control 包、`engines/`（含 `strata-glimmer.exe`）、权重目录都在 `.gitignore` 里，不会跟着拉。落地引擎：`python tools/upstream_sync.py apply --targets control engine shapes --shapes q4_lite glimmer`——`--shapes` 默认只补 q4_lite，**不显式写 `glimmer` 会跳过 Glimmer 形状引擎**。三份 GGUF 权重（见上表与 E 章）不由仓库或 `apply` 提供，需单独从 hf-mirror 下载到 `ComfyUI/models/LLM/glimmer/`（钉死 revision `50d3ef7c9a9df569ab7ada95cb9bd816bb9279e1`）。首切 8089 时管理器调 bundle `setup.py` 自动生成配置并导出 tokenizer 四件套；引擎或权重缺失时只报 not ready，不会后台自动下载。全家桶：`BSAI-MiniMAX-H3-Prompt` 的目录登记在独立仓库，需单独拉；`BSAI-ComfyUI-Magi-2` 的 `Muse-Glimmer (8089)` 预设落在被根 `.gitignore` 忽略的目录，无跟踪改动可推，新机需手动补。

**跨机路径自愈与机型适配（2026-12-24）**：旧 `strata-glimmer-*.json` 若从别的机器/版本目录拷来，管理器在拉起前会按本机 `models/LLM/glimmer/` 目录重接 `--model/--draft/--mmproj` 与 `glimmer_mmproj/glimmer_draft`（按文件名匹配），把失效的 `cwd` 清回 `.`、日志固定到插件根、指向旧盘/旧目录的失效 tokenizer 路径清除；改动前留 `.bak_before_glimmer_heal`。所有路径都相对插件根/整合包根解析，分发包与跟踪源码里不写死盘符或版本目录。显卡适配：默认用第 0 块 GPU、视觉走 GPU；多卡或 CPU/集显机型可用环境变量覆盖——`BSAI_GLIMMER_GPU=1` 指定 GPU 编号，`BSAI_GLIMMER_VISION=cpu` 把视觉侧车降到 CPU（`gpu` 为 GPU）。BSAI 品牌图标按 `control 目录 → 插件根 bsai-patches → 插件根 web` 多候选回退，缺 `serve/web` 目录时自动补建，不再裂图。

**English**: the **Meta Muse-Glimmer 1.5 30B** model is wired in as a new tier (`glimmer`, family `glimmer`, arch `muse-glimmer`) following upstream `glimmer_family.py`, served by the `strata-glimmer` **0.1.93** engine (Windows x64 / CUDA13, archs sm_75/80/86/89/90/120/compute_120, min driver 580.65) at `http://127.0.0.1:8089/v1`. Port 8085 is already taken by Nemotron, so glimmer gets **8089**.

**Weights** (`ComfyUI/models/LLM/glimmer/`, Apache-2.0: main GGUF + mmproj vision sidecar + DFlash-2 draft sidecar):

| File | Size | SHA256 |
|---|---|---|
| `Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_S.gguf` (default, 12.52 GiB) | 13,442,362,880 B | `646f88d3fc5837a5d1c2a5e698c26669c800ca3a693ad069301708849ea984a5` |
| `mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf` (vision projector) | 2,055,298,080 B | `8934867026bc5c3a34ae42a2fc56b122c30c4e3e8c6724c3ec5ab598371dc107` |
| `dflash-Muse-Glimmer-1.5-30B-Q4_K.gguf` (DFlash-2 draft) | 1,645,665,280 B | `c3e5501f312c505bd77debe4094e45a192aa7b06ec0d7e3a7a3ce0492b15d076` |

The manager recognizes 12 main builds (IQ2_XS / IQ2_S / IQ3_XXS / IQ3_S / NVFP4 / UD-Q4_K_XL / UD-IQ4_XS / UD-Q5_K_XL / UD-Q6_K_XL / Q8_0 / BF16 / INT4-Q4_K), default `GSQ-RCO-IQ3_S`; missing sidecars are reported separately via `has_mmproj` / `has_dflash`. Default context 131,072, max 1,048,576.

**Wiring**: manager backend (constants / dir scan / `MODELS` registration / capability fingerprint / start branch / health and wait-page port map), workbench quick button + About card, `strata_manager.py` orphan whitelist adds `strata-glimmer.exe` and port 8089, `apply-patches.ps1` self-check regex adds glimmer. Two consumer plugins: `BSAI-MiniMAX-H3-Prompt` registers the `glimmer` dir as engine-owned (a llama.cpp mis-pick is routed to switch tiers); `BSAI-ComfyUI-Magi-2` adds the LLM preset `Muse-Glimmer (8089)` → `http://127.0.0.1:8089/v1`.

**Verified (static + offline config-generation pass, no service started yet)**: file sizes / SHA256 match the upstream pins; `strata-glimmer.exe --version` exits 0 with `strata-glimmer 0.1.93 (muse-glimmer)`; the manager's `glimmer_model()` returns `ready=true`, `has_mmproj=true`, `has_dflash=true`; the control-side `shape_engine.find("glimmer")` resolves to the installed engine dir; all three GGUFs carry the `GGUF` magic. Additional offline check: when the config is missing the bundle `setup.py` auto-generates `strata-glimmer-gsq-rco-iq3_s.json`, the tokenizer quartet lands on the G drive, and `component:strata-glimmer` resolves offline to the local engine exe. **The 8089 engine has not been started for a real run yet; runtime acceptance is pending.**

**Sources**: engine package from GitHub release `Niko1221/Strata` v0.2.41 (`strata-glimmer-0.1.93-windows-x86_64-cuda-cuda13.tar.gz`); weights from the hf-mirror `ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF` (pinned revision `50d3ef7c9a9df569ab7ada95cb9bd816bb9279e1`).

**On another PC**: `git pull` only brings code, run-json templates and patches; the control bundle, `engines/` (including `strata-glimmer.exe`) and the weights dir are git-ignored and are not pulled. To land the engine: `python tools/upstream_sync.py apply --targets control engine shapes --shapes q4_lite glimmer` — the default `--shapes` only installs q4_lite, so **omitting `glimmer` skips the Glimmer shape engine**. The three GGUF weights (table above / chapter E) are not shipped by the repo or `apply`; download them separately from the hf-mirror into `ComfyUI/models/LLM/glimmer/` (pinned revision `50d3ef7c9a9df569ab7ada95cb9bd816bb9279e1`). On the first switch to 8089 the manager calls the bundle `setup.py` to generate the config and export the tokenizer quartet; a missing engine or weights reports not-ready only — there is no background auto-download. Consumer plugins: the `BSAI-MiniMAX-H3-Prompt` directory registry lives in its own repo and must be pulled separately; the `BSAI-ComfyUI-Magi-2` `Muse-Glimmer (8089)` preset sits in a root-`.gitignore`-ignored directory with no tracked change to push, so add it manually on a new PC.

**Cross-machine path self-heal & hardware adaptation (2026-12-24)**: if an old `strata-glimmer-*.json` was copied from another PC or an older version dir, the manager re-binds `--model/--draft/--mmproj` and the `glimmer_mmproj/glimmer_draft` fields to the local `models/LLM/glimmer/` folder (matched by filename) before launch; a stale `cwd` is reset to `.`, the log is fixed to the plugin root, and a tokenizer path pointing at a missing old drive/dir is cleared. A `.bak_before_glimmer_heal` backup is kept before any write. All paths resolve relative to the plugin / integration root; no drive letter or version dir is baked into the distribution or tracked source. GPU adaptation: GPU 0 and on-GPU vision are the defaults; on multi-GPU, CPU-only or iGPU machines the defaults can be overridden by env vars — `BSAI_GLIMMER_GPU=1` picks the GPU index, `BSAI_GLIMMER_VISION=cpu` moves the vision sidecar to CPU (`gpu` keeps it on GPU). The BSAI brand logo resolves through a candidate list (control dir → plugin-root `bsai-patches` → plugin-root `web`) and the missing `serve/web` dir is created automatically, so the logo never renders as a broken image.

### Strata 0.2.41 全组件升级（2026-12-24）/ control 0.1.93 + main engine 0.1.93 + q4_lite 0.1.93

**中文**：上游 v0.2.41（2026-12-23 20:07 UTC 发布）把 control、主引擎、q4_lite 三条线一起刷到 **0.1.93**，本机已三件全换，8080 主档 / 8086 q4s / 8083 DeepSeek 三个工作台统一跑 control `Strata-0.1.93`；DeepSeek 专用引擎 `strata-dsv41` 仍留 **0.1.59**（上游未更新）。

| 组件 | 升级前 | 升级后 | 包 / 校验 |
|---|---|---|---|
| control | 0.1.92 | **0.1.93** | `strata-control-0.1.93-windows-x86_64.zip` 65,514,340 B / sha256 `837af644…` |
| 主引擎（8080） | 0.1.91 | **0.1.93** | `strata-engine-0.1.93-windows-x86_64-cuda-cuda13.tar.gz` 548,309,151 B / sha256 `70609adf…` |
| q4_lite（8086） | 0.1.89 | **0.1.93** | `strata-q4-lite-0.1.93-windows-x86_64-cuda-cuda13.tar.gz` 561,878,176 B / sha256 `ddba8fc4…` |
| dsv41（8083） | 0.1.59 | 0.1.59（不变） | — |

两个引擎同 build `887a6b2f5343+cuda13.0`，CUDA 13.0，架构 75/86/89/120，`kqp_fix=1`，vision 走 gpu-cuda13，最低驱动 580.65（本机 621.24）。

**0.1.93 相对 0.1.92 的实际内容**（排除构建机 `__pycache__`，control 只多 3 个文件）：

- `serve/server_parts/opencc_filter.py` —— 流式**繁简转换**（`s2t`/`s2tw`/`s2twp`/`s2hk`），**默认关闭、按需开**；走系统 `libopencc`（ctypes），退化到 Python `opencc` 包，两者都没有时照常跑、只不做转换；工具调用负载不翻译，只转白名单里的展示字段。
- `serve/web/share.js` + `share.css` —— 工作台**监控快照分享**，只从白名单字段取数画图，不序列化整页、不碰 metrics 响应。
- 引擎侧：6–16 GB 卡预填崩溃修复（本机 24 GB 不命中）、Apple Silicon 草稿/多槽修复、AMD RX 6000/9000 提速、日文 UI；笔记本 NVIDIA 混合 CPU+GPU decode +6~12%（走 CPU 专家外溢路径，Compact 全驻留档吃不到）。

**NVIDIA 侧没有 Qwen4 专属 tok/s 数字**：本次头条提速在 Intel Arc Pro B70 的 Qwen4 与 Muse-Glimmer 1.5 30B 上，本机 4090/5090 的 Qwen4 是纯机制修复 + 版本齐平，不是提速版。另：0.2.41 修掉了此前把 Qwen4 钉在 0.1.89 的 feed bug，所以这次 q4_lite 才第一次真正跟上主引擎版本号。

**验收**：三包 SHA256/大小与 feed 一致；`tools/upstream_sync.py verify` **20 项全绿**（三角色 control、引擎对齐、q4_lite 对齐、架构覆盖含 sm_120、驱动版本、主档 exe 可解析、管理器与补丁一致）；`py_compile serve/server.py`、`serve/webfiles.py` 通过；新引擎二进制里逐条命中主档 16 个参数与 8086 的 13 个参数（含 `--vram-reserve-mib`/`--resident-budget-gib` 两个隐藏参数），无缺项。落盘侧的改绑：主档 4 份 config（`Strata\strata-q2_0/iq2_xs/iq3_xxs/iq3_s.json`）由 `apply` 自动重绑 0.1.93；`strata-q4-run-8086.json` 的 `exe`/`lib_dirs`/`vision.exe` 从 0.1.89 改到 0.1.93（备份 `.bak_before_0193`）。升级全程 8086/8087/8088 无监听、无 strata 进程在跑，**没有启动也没有重启任何服务，等实跑验收。**

**其他机器怎么同步**：`git pull` 只拿到代码、run-json 模板和补丁，control 目录、引擎、run config 都在 `.gitignore` 里，**必须再跑一次** `python tools/upstream_sync.py apply --targets control engine shapes`（DeepSeek 档另加 `--dsv41`）才会真正落地。落地后主档 4 份 config 会被 `apply` 自动绑到新引擎；**8086 的 `strata-q4-run-8086.json` 故意不在自动绑定范围内**（它跑 `engines\shapes\q4_lite`，不能被主引擎覆盖），换机时在工作台把该档重新生成一次，或把它的 `exe`/`lib_dirs`/`vision.exe` 三处直接指到 `engines\shapes\q4_lite\engine\0.1.93-windows-x86_64-cuda-cuda13`。

**English**: upstream v0.2.41 (published 2026-12-23 20:07 UTC) moved **control, the main engine and q4_lite all to 0.1.93** in one go. This machine now runs control `Strata-0.1.93` for all three workbenches (8080 main / 8086 q4s / 8083 DeepSeek); the DeepSeek-only `strata-dsv41` engine stays at **0.1.59** (upstream did not bump it).

| Component | Before | After | Package / checksum |
|---|---|---|---|
| control | 0.1.92 | **0.1.93** | `strata-control-0.1.93-windows-x86_64.zip` 65,514,340 B / sha256 `837af644…` |
| main engine (8080) | 0.1.91 | **0.1.93** | `strata-engine-0.1.93-windows-x86_64-cuda-cuda13.tar.gz` 548,309,151 B / sha256 `70609adf…` |
| q4_lite (8086) | 0.1.89 | **0.1.93** | `strata-q4-lite-0.1.93-windows-x86_64-cuda-cuda13.tar.gz` 561,878,176 B / sha256 `ddba8fc4…` |
| dsv41 (8083) | 0.1.59 | 0.1.59 (unchanged) | — |

Both engines share build `887a6b2f5343+cuda13.0`, CUDA 13.0, archs 75/86/89/120, `kqp_fix=1`, GPU vision, min driver 580.65 (this box: 621.24).

**What 0.1.93 actually contains** (ignoring the build machine's `__pycache__`, control only gains three files): `serve/server_parts/opencc_filter.py` — opt-in **streaming Simplified↔Traditional conversion** (`s2t`/`s2tw`/`s2twp`/`s2hk`); it uses the system `libopencc` via ctypes, falls back to the Python `opencc` package, and simply does nothing when neither is installed. Tool-call payloads are left untouched except an allowlist of display fields. `serve/web/share.js` + `share.css` — a **monitor-snapshot share** sheet that paints from an allowlist and never serializes the page or the metrics response. Engine side: prefill crash fixes for 6–16 GB cards (not hit on 24 GB here), Apple Silicon draft/multi-slot fixes, AMD RX 6000/9000 speedups, Japanese UI, plus +6–12% laptop NVIDIA hybrid CPU+GPU decode (CPU-expert-spill path; a fully resident Compact build won't see it).

**No Qwen4-specific tok/s number on NVIDIA**: this release's headline gains are Intel Arc Pro B70 Qwen4 and Muse-Glimmer 1.5 30B; on 4090/5090 Qwen4 gets mechanism fixes only. Note v0.2.41 also fixed the feed bug that had pinned Qwen4 to 0.1.89 — which is why q4_lite finally tracks the main engine version here.

**Verified**: package sizes/SHA256 match the feed; `tools/upstream_sync.py verify` passes **all 20 checks** (role controls, engine + q4_lite alignment, sm_120 coverage, driver floor, main exe resolution, manager/patch consistency); `py_compile serve/server.py` and `serve/webfiles.py` pass; every one of the 16 main-config flags and the 13 q4s flags — including the two hidden ones (`--vram-reserve-mib`, `--resident-budget-gib`) — is present in the new binaries. On disk: `apply` rebound the four main configs to 0.1.93, and `strata-q4-run-8086.json` had its `exe` / `lib_dirs` / `vision.exe` moved from 0.1.89 to 0.1.93 (backup `.bak_before_0193`). Nothing listened on 8086/8087/8088 and no strata process ran throughout — **no service was started or restarted; runtime acceptance is yours.**

**On another PC**: `git pull` only brings code, run-json templates and patches — control dirs, engines and run configs are git-ignored, so you **must** run `python tools/upstream_sync.py apply --targets control engine shapes` (add `--dsv41` for the DeepSeek tier) before anything actually changes on disk. `apply` then rebinds the four main configs automatically, but **`strata-q4-run-8086.json` is deliberately left out of that auto-bind** (it targets `engines\shapes\q4_lite`, which must not be overwritten by the main engine): regenerate that tier once in the workbench, or point its `exe` / `lib_dirs` / `vision.exe` at `engines\shapes\q4_lite\engine\0.1.93-windows-x86_64-cuda-cuda13`.

### 1017 档下线，DeepSeek 只留 1214 四档（2026-12-24）/ the 1017 build retired, 1214 only

**中文**：`1017` 档已整体下线，**8081 面板现在只列 1214 四档**（普通 / dspark / 4 专家 / 4 专家+流式），四档全部 ready、功能不变。删除清单：

| 已删 | 大小 | 说明 |
|---|---|---|
| `DeepSeek/deepseek-v4.1-flash-IST-DAS-2.00bpw/` | 130.0 GB / 14 文件 | 1017 主权重 |
| `DeepSeek/deepseek-v4.1-flash-shared/` | 110.4 GB / 4 文件 | 1017 的 engram + dspark（1214 不共用：1214 engram 与它文件大小不同、File ID 不同、非硬链接） |
| `packs/deepseek-v4.1-flash-ist-das-2.00bpw/` | 9.3 MB | 1017 的 pack |
| `DeepSeek/mmproj-BF16.gguf`（根目录散装副本） | 0.91 GB | 早期冗余，现有四份 run json 都走各自权重目录内的 mmproj |
| `Strata/strata-deepseek-v4.1-flash-ist-das-2.00bpw.json` + 备份 + 日志 | — | 1017 的 run json |
| `bsai-patches/run-json/strata-deepseek-v4.1-flash-ist-das-2.00bpw.json` | — | 同上（入库模板） |

删除前已核对：两份 1214 pack 的 `tensors.txt` 对 `shared` / `flash-IST-DAS` 路径引用 **0 处**，唯一引用者就是 1017 自己的 pack。删除后 1214 权重完整性复核通过。体积从 **506.6 GB 降到 265.3 GB**（省 241.3 GB），pack 从 3 份降到 2 份。

**升级影响（已装五档的机器）**：`git pull` 后 1017 档直接从面板消失，无需手工操作；旧的 `deepseek-v4.1-flash-IST-DAS-2.00bpw/`、`deepseek-v4.1-flash-shared/`、对应 pack 与 run json 可以删掉回收空间。**1214 四档不受影响**，无需重新下载任何文件。

文档同步：安装目录树改为 `models/LLM/DeepSeek/dsv41-1214/` 单目录；权重清单 A 章改为「A-1 必需 + A-2 已下线」；B 表去掉 1017 pack 行；D 体积预算改为 265.3 GB；旧的「mmproj 硬链接」疑难解答标注过时。

**English**: the `1017` build is retired — the 8081 workbench now lists **only the four 1214 builds** (plain / dspark / 4-experts / 4-experts&stream), all reporting ready. Removed: `DeepSeek/deepseek-v4.1-flash-IST-DAS-2.00bpw/` (130.0 GB), `DeepSeek/deepseek-v4.1-flash-shared/` (110.4 GB — its engram differs from the 1214 one in size and file ID and is not a hard link, so 1214 has zero dependency on it), `packs/deepseek-v4.1-flash-ist-das-2.00bpw/`, the loose `DeepSeek/mmproj-BF16.gguf`, and the 1017 run json (both the live one and the shipped template). Verified before deleting: **zero** references to those two directories in either 1214 pack's `tensors.txt`. Footprint drops from **506.6 GB to 265.3 GB**. On upgrade nothing manual is needed: after `git pull` the 1017 entry simply disappears, and the old folders can be deleted for space; the four 1214 builds keep working with no re-download. Docs updated accordingly (install tree is now the single `dsv41-1214/` folder, weights chapter is A-1 required + A-2 retired, budget is 265.3 GB, the old mmproj-hardlink workaround is marked obsolete).

### DeepSeek 看图/视频 NaN 根治（2026-12-20）/ the router-NaN on pictures and video, fixed

**中文**：工作台在 `4 专家 + 流式` 档分析视频时红字 `the model's numbers went non-finite (NaN reached the router)`、对话被丢弃。三层原因叠在一起，全部已修。

| 层 | 现象（实测复现） | 修法 |
|---|---|---|
| 显存余量不足 | `--reserve-mib 1536` 在 ComfyUI 常驻 2.3 GB 时只剩 **800 MiB** 空闲，**纯文本 624 token 和单图 529 token 都 100% NaN** | 五档 `--reserve-mib` 统一 **3072**（留 ~1.9 GB）；`apply_bsai_patches()` 会自动把低于 3072 的档位提到 3072，原件留 `.bak_reserve` |
| 单请求多图 | 即使留够显存，**一次 ≥2 张图必 NaN**（3 图 1515 token，0 生成） | `serve/ds_pictures.py` 把一次请求的多张图**竖排合成一张网格图**，prompt 只留一个图片占位；`BSAI_DS_NO_MERGE=1` 可关掉做对照 |
| 单图吃满 1024 image token | 合并后的竖长图撑满 1024 token（1027 token prompt）同样 NaN | 图片 token 上限从 pack 的 1024 压到 **512**；`BSAI_DS_MAX_IMAGE_TOKENS=<N>` 覆盖（0 = 用 pack 原值） |

**修复后实测**（RTX 5090 Laptop 24 GB，ComfyUI 常驻 2.3 GB，`4 专家 + 流式` 档）：

| 请求 | 修复前 | 修复后 |
|---|---|---|
| 纯文本 624 token | NaN，0 生成 | 200，prompt 120.9 s，16 tok |
| 单图 529 token | NaN，0 生成 | 200，prompt 140.2 s，16 tok |
| 3 张图（服务端合并） | NaN，1515 token，0 生成 | **200，1 picture，521 token，prompt 124.9 s，16 tok**，模型正确识别"三张竖排相同图" |
| 3 帧网格图 1397 token（未压 token 上限） | — | 200，48 tok，1.0 tok/s |

代价与收益：单图 token 预算减半（细节略降），但 **prefill 从 1515 token / 232 s 降到 521 token / 125 s**，且不再丢对话。视频分析现在是"3 帧 → 1 张竖排网格 → 1 picture"，内容全保留。

**English**: three failures stacked. (1) `--reserve-mib 1536` left only ~800 MiB free with ComfyUI holding 2.3 GB, and *every* request — 624-token text, 529-token single picture — went NaN; all five builds now use **3072** (~1.9 GB free), and `apply_bsai_patches()` raises any lower value automatically (`.bak_reserve` keeps the original). (2) With room to spare, **two or more pictures in one request still went NaN**; `serve/ds_pictures.py` now stacks them into one contact sheet (`BSAI_DS_NO_MERGE=1` opts out). (3) A single picture filling the pack's 1024-token budget also went NaN; the cap is now **512** (`BSAI_DS_MAX_IMAGE_TOKENS`). Measured after the fix: text 624 tok → 200; one picture 529 tok → 200; three pictures → one 521-token picture → 200 in 124.9 s.

> ⚠️ **Weights are not in Git / 权重不在 Git 里**：拉代码只得到插件、run json 模板与 UI 补丁。DeepSeek V4.1 **1214 四档**还需要 1 个权重目录 `dsv41-1214`（265.3 GB）与 2 份 pack（18.6 MB）单独下载；1017 档已于 2026-12-24 下线（原五档需 3 目录 506.6 GB）→ 见 [Model weights & packs — download separately](#model-weights--packs--download-separately--权重与-pack--必须单独下载)。

### DeepSeek V4.1 · 1214 四档：普通 / dspark / 4 专家 / 4 专家+流式（2026-12-19）/ 1214 four builds: plain + dspark + 4-experts + 4-experts&stream

**中文**：1214 现在在 8081 工作台里是**四个并列档**，同一套权重、只差推理参数，点一下即可切换；下拉与侧栏按钮**悬停即出用途提示**（第二行小字也常显）。

| 档位（面板显示） | 引擎参数 | 该用在哪 | 实测（同 prompt / temperature=0 / 24 GB 卡） |
|---|---|---|---|
| `DeepSeek V4.1 · 1214 · 2.00 bpw` | `--dspark auto`（=不加载） | **默认档**：长提示词、长文、多轮长上下文 | prefill 116.8 s（0.7 tok/s），生成 0.77→0.87 tok/s，端到端 **240.9 s** |
| `DeepSeek V4.1 · 1214 · 2.00 bpw · 4 专家加速` | `--experts 4` | **短交互首选**：问答、改写、卡片字段抽取；质量略降，重要任务回默认 | **短题均 20.7 s / 1.52 tok/s（13/15 对）**，长文 192 tok **136.5 s = 1.41 tok/s**，全程 446.6 s |
| `DeepSeek V4.1 · 1214 · 2.00 bpw · 4 专家 + 流式加速` | `--experts 4` + `DS4_STREAM=1` | 只作对照，不建议日常用 | 短题均 38.1 s / 0.83 tok/s（前 5 题 57–87 s 被 PCIe lane 标定拖住），长文 1.34 tok/s，全程 714.5 s |
| `DeepSeek V4.1 · 1214 · 2.00 bpw · dspark 短输出加速` | `--dspark on --dspark-conf 0.65` | 短提示 + 长结构化输出（JSON/清单/脚本），生成段吃满 | prefill 122.9 s（0.6 tok/s），生成 0.88 tok/s（**+7%**），端到端 **277.4 s（+15%）**；本轮四档对照中第 5 题起引擎进程直接消失 |

- **为什么不是全局默认**：投机解码只省生成。本机预填只有 0.6–0.7 tok/s，长提示词的 prefill 占绝对多数，白付的验证成本盖过收益，端到端反而慢 15%。
- **4 专家档是本轮唯一正收益**：每 token 取 4 个专家（原生 6），读取量 2.451→1.634 GB（**-33%**），G 盘/内存往返少三分之一；短题 1.52 tok/s、长文 1.41 tok/s，都是默认档的**两倍**。
- **`DS4_STREAM=1` 在这台 24 GB 卡上是负收益**：引擎自己按请求实测 `66.68 against 45.75 ms (+45.8%)`、`53.66 against 44.81 ms (+19.7%)` 后**主动停用流式**（`it no longer streams them`），只剩 PCIe lane 标定与 2485 个专家读入内存的启动开销。
- **dspark 档在四档对照里跑不完**：`--dspark on` 让每 token 读 3.3 倍字节，第 5 题时 `strata-dsv41.exe` 进程消失、8083 掉线（stderr 无 Python 栈，属引擎侧直接退出）。短输出场景仍可用，但别拿它跑长任务。
- **默认 6 专家档在这台 64 GB 机器上也跑不完连续请求**：两轮 16 请求测试分别止于第 8 题和第 3 题，中间出现过 1874 token 的失控生成（`1874 generated in 1492394 ms`）与 573 s/1722 s 的单题卡顿；单请求仍正常（prefill 116.8 s、端到端 240.9 s）。**内存是关键变量**：同时驻留 Qwen4/Basalt 时 RAM 只剩十几 GB，崩溃概率明显升高；跑 DeepSeek 前先让其他大模型档退出。
- **接受率不是瓶颈**：实测 `drafts 15 of 16 kept`、位置 1–4 全中（100%），第二轮 24/24 全中，所以 `--dspark-conf` 保持 0.65 就够，不必上调。
- **draft 头也没法再压小**：`dspark-…-Q8_0.gguf` 名字骗人，专家层本来就是 MXFP4（6.72 GB / 7.43 GB）；用 Q6_K 重量化反而涨到 10.88 GB，已否决。
- **llama.cpp 里永远加载不了 dspark**：该文件 GGUF arch 是 `dflash`，`llama_context` 要 `ctx_other`，Python 绑定没有这个入口，直载必报 `ValueError: Failed to create llama_context`。节点侧已做自动转接：`BSAI_QwenModelLoader` 里选到 DeepSeek 系 gguf（`deepseek41`/`dflash`/`engram`）会转 8083 推理。
- **档位文件**（新增一个档 = 一份 run json；不想多占磁盘就复用同一个 pack 目录）：
  - pack：`models\LLM\Qwen3.8-Flash-Next\Strata-data\packs\deepseek-v4.1-flash-{slug}\`（`ds4.txt` + `tensors.txt` + `engram.bin` + `expert-profile.bin` + `tokenizer\`，约 9 MB；`tensors.txt` 用 `../engram`、`../dspark` 指回 `models\LLM\DeepSeek\dsv41-1214\`）
  - run json：`Strata\strata-deepseek-v4.1-flash-{slug}.json`（`--pack`/`--max-context 32768`/`--vision off`/`--experts N`/`--dspark on|auto`）
  - 管理器常量与分支：`strata_manager.py` 的 `_DEEPSEEK_1214_*`（含 `_EXP4_*`/`_EXP4_STREAM_*`）、`_DEEPSEEK_PACK_NAMES`、`list_builds()`、`ensure_running()`、`_launch_via_json(..., label=)`；`bsai_model_manager.py` 的 `_DEEPSEEK_ORDER`/`_deepseek_display`/`_deepseek_hint`/`deepseek_variants()`
  - **同 pack 多档靠显式注入**：`deepseek_variants()` 按 pack 目录扫描，一个 pack 只能生成一个档；exp4 / exp4-stream 与默认 1214 共用同一个 pack，所以由代码显式 `setdefault` 注入两条，改 pack 目录不会再自动多出档位。

**English**: 1214 now appears as **four side-by-side builds** in the 8081 workbench — same weights, only the inference flags differ, one click to switch. Every entry carries a hover tooltip (plus a permanent small second line) that says which one to pick.

| Build (shown in the panel) | Engine flags | Use it for | Measured (same prompt / temperature=0 / 24 GB card) |
|---|---|---|---|
| `DeepSeek V4.1 · 1214 · 2.00 bpw` | `--dspark auto` (= not loaded) | **Default**: long prompts, long documents, multi-turn long context | prefill 116.8 s (0.7 tok/s), generation 0.77→0.87 tok/s, end-to-end **240.9 s** |
| `… · 4 专家加速` (4 experts) | `--experts 4` | **Short interactions**: Q&A, rewriting, field extraction; quality drops slightly, fall back to default for serious work | **short questions 20.7 s avg / 1.52 tok/s (13/15 correct)**, long doc 192 tok in **136.5 s = 1.41 tok/s**, whole run 446.6 s |
| `… · 4 专家 + 流式加速` (4 experts + stream) | `--experts 4` + `DS4_STREAM=1` | Reference only, not for daily use | short 38.1 s avg / 0.83 tok/s (first 5 questions 57–87 s while the PCIe lane calibrates), long doc 1.34 tok/s, whole run 714.5 s |
| `… · dspark short-output boost` | `--dspark on --dspark-conf 0.65` | Short prompt + long structured output (JSON, checklists, scripts) | prefill 122.9 s (0.6 tok/s), generation 0.88 tok/s (**+7%**), end-to-end **277.4 s (+15%)**; in this head-to-head the engine process vanished from question 5 on |

- **Why it is not the global default**: speculative decoding only shortens generation. Prefill here is 0.6–0.7 tok/s and dominates a long prompt, so the extra verification work costs more than it saves — end-to-end is 15% *slower*.
- **The 4-expert build is the only net win in this round**: 4 of 6 experts per token cuts the bytes read per token from 2.451 to 1.634 GB (**-33%**), one third less G-drive/RAM traffic; 1.52 tok/s on short questions and 1.41 tok/s on the long document — roughly **2×** the default build.
- **`DS4_STREAM=1` is a net loss on this 24 GB card**: the engine measures it per request (`66.68 against 45.75 ms (+45.8%)`, `53.66 against 44.81 ms (+19.7%)`) and **switches streaming off by itself** (`it no longer streams them`), leaving only the PCIe-lane calibration and the 2485-expert RAM warm-up as overhead.
- **The dspark build could not finish the four-way run**: `--dspark on` triples the bytes read per token; at question 5 `strata-dsv41.exe` disappeared and 8083 dropped (no Python traceback — the engine exited on its own). Still fine for short outputs, but do not point it at long jobs.
- **The default 6-expert build cannot finish a continuous run on this 64 GB box either**: two 16-request rounds stopped at question 8 and question 3, with one runaway generation (`1874 generated in 1492394 ms`) and 573 s / 1722 s single-question stalls; single requests are still fine (prefill 116.8 s, end-to-end 240.9 s). **RAM is the deciding variable**: with Qwen4/Basalt resident only ~10 GB is left and crashes get much more likely — stop the other big-model build before running DeepSeek.
- **Acceptance is not the bottleneck**: `drafts 15 of 16 kept`, positions 1–4 accepted 100%, second round 24/24 — `--dspark-conf 0.65` is enough, no need to raise it.
- **The draft head cannot get smaller**: despite the `Q8_0` filename the expert layers are already MXFP4 (6.72 GB of 7.43 GB); re-quantising to Q6_K grew it to 10.88 GB and was rejected.
- **dspark can never load inside llama.cpp**: its GGUF arch is `dflash` and `llama_context` requires `ctx_other`, which the Python bindings do not expose; loading it directly always ends in `ValueError: Failed to create llama_context`. The node now auto-routes DeepSeek `.gguf` files (`deepseek41`/`dflash`/`engram`) to the 8083 engine.
- **Adding another build** = one more run json (reuse the same pack directory if you do not want a duplicate copy); the panel lists it automatically. Manager constants and branches live in `strata_manager.py` (`_DEEPSEEK_1214_*` incl. `_EXP4_*`/`_EXP4_STREAM_*`, `list_builds()`, `ensure_running()`, `_launch_via_json(..., label=)`) and `bsai_model_manager.py` (`_DEEPSEEK_ORDER`, `_deepseek_display`, `_deepseek_hint`, `deepseek_variants()`).
- **Several builds on one pack need explicit injection**: `deepseek_variants()` walks the pack directory and yields one build per pack; exp4 / exp4-stream share the default 1214 pack, so two extra entries are injected with `setdefault` — adding a pack directory alone will not create them.

### 切换硬规则 + 全档多模态（2026-12-19）/ switch-first rule + multimodal on every build

**中文**

**一、切换硬规则**：不管从哪一档切到哪一档（含同档重切、DeepSeek 变体互切），都必须先 kill 旧引擎与驻留，再起新档。`start_strata()` 一进来就调 `_unload_other_models(target)`，四步按序做，缺一不可：

1. 有进程句柄的 `taskkill /f /t`（连带子进程）；
2. 按 `_ENGINE_PORTS` 把 8080/8082/8083/8084/8086/8087/8088/8089 逐个 `free_port`——**目标档自己的端口也清**（以前对同档直接 `continue`，现在统一清，避免新加分支漏清端口）；
3. `clear_orphan_engines()` 按镜像名兜底，排除目标档自家镜像；
4. 等显存回到 7000 MiB 以上（Basalt 等 RAM 6 GB 以上）再起新档。

实测证据：exp4 → dspark 切换窗口内 `127.0.0.1:8083` 必定拒绝连接，dspark 起来后 `started … on port 8083` 无端口冲突。

**二、全档多模态**：当时 5 个 DeepSeek 档（1214 / 1214-dspark / 1214-exp4 / 1214-exp4-stream / 1017）的 run json 全部从 `--vision off` 改成 `--vision on`（后续 `--reserve-mib` 已从 1536 提到 3072，见顶部 NaN 根治一节）。**1017 档已于 2026-12-24 下线**（权重、pack、run json 全部移除），现在只剩 1214 四档。实测各档都能 ready 且 `/v1/models` 报 `input_modalities: [text, image]`：

| 模态 | 通路 | 实测/说明 |
|---|---|---|
| 图片 | 引擎自带 vision tower（DeepSeek 不需要单独 mmproj 进程） | `serve-web-bsai-logo.png` 226.6 s，正确描述"蓝粉渐变圆形图标 + 百影/AI/BassionAI" |
| 视频 | 工作台检测到 `caps.video=false` 时改用浏览器 canvas 抽关键帧 → 作为多张图片发送 | 抽 3 帧起，帧数按上下文预算 `videoFrameBudget(ctx)` 限 |
| 音频 | 一律走管理器 8081 `/api/transcribe`（FunASR paraformer-zh，CPU，RTF≈0.08，whisper 兜底） | 转成文字后再进模型，任何档都能用 |

代价：`--reserve-mib 1536` 让引擎给视觉塔留 ~874 MiB，专家位从 1293 → 1202（13.62 → 12.64 GB），dspark 档 12.82 → 11.84 GB；启动时间基本不变（65–100 s）。

**English**

**1. Switch-first rule**: whichever build you switch to (including re-picking the same build or hopping between DeepSeek variants), the old engine and its residency must be killed first. `start_strata()` calls `_unload_other_models(target)` first and does four things in order: handle-level `taskkill /f /t`; `free_port` on every port in `_ENGINE_PORTS` (8080/8082/8083/8084/8086/8087/8088/8089) — **including the target's own port**, no more `continue` for the same tier; `clear_orphan_engines()` by image name with the target excluded; wait for VRAM ≥ 7000 MiB (RAM ≥ 6 GB for Basalt) before starting the new one. Measured: during exp4 → dspark, `127.0.0.1:8083` refuses connections and the new engine binds the port without conflict.

**2. Multimodal on every build**: all five DeepSeek run jsons moved from `--vision off` to `--vision on --reserve-mib 1536`; all five reach `ready` and advertise `input_modalities: [text, image]`. Images go through the engine's own vision tower (no separate mmproj process; logo test 226.6 s, correct description). Videos fall back to browser canvas keyframes when `caps.video=false`, sent as several images. Audio always goes through the manager's `/api/transcribe` (FunASR paraformer-zh on CPU, whisper fallback) and reaches the model as text. The `--reserve-mib 1536` leaves ~874 MiB for the vision tower, which costs ~100 expert slots (13.62 → 12.64 GB, dspark 12.82 → 11.84 GB) with no noticeable slowdown.

### Strata 0.2.32 引擎升级（2026-12-16）/ control 0.1.82 + unified `strata` engine 0.1.81

**中文**：上游 0.2.32 起，NVIDIA 上 Qwen4-35B-A3B **不再有 `strata-q4-lite.exe`**，所有档都并入统一的 `strata.exe`。本机已升级：control `0.1.78 → 0.1.82`（BSAI 皮肤补丁已移植到 `serve\server.py`、`serve\webfiles.py`，并修掉 `SHARED_WEB` 少一层的旧 bug），引擎 `0.1.77 → 主引擎 0.1.81 + q4_lite shape 0.1.81`。

- **数据形态变了**：Qwen4 档不再用 `--model *.strata` 直读，而要 `--pack`。Compact 档已在本地做一次性转换，产物在 `models\LLM\Qwen4-35B-A3B-Strata\main\compact\`（`Compact.gguf` 3.4 GB + `pack\` 1.7 GB + `profile.bin` + `mtp\rt\` + `vision\mmproj-*.gguf`，合计 5.97 GB，不下载任何模型文件，`strata setup --move-to-main` 可从源头 `.strata` 重建）。
- **8086 配置**：`strata-q4-run-8086.json` 已改为主引擎形态（`--pack/--native/--native-dense-gguf/--ple-gguf/--expert-profile/--ple-io direct/--expert-cache auto/--kv-grow/--prefill 4096/--kv int8/--vision/--spec 2/--max-context 32768`），`exe` 指向 q4_lite 0.1.81 的 `strata.exe`，`cwd`/`lib_dirs` 同目录；原 q4-lite `--model` 形态留在同名 `.bak`，回退直接对拷。
- **插件侧**：`StrataQ4Manager._reuse_main_cfg()` 会在冷启动时优先沿用磁盘上的主引擎 config，否则 `build_config()` 会用旧的 `--model` 形态把它覆盖掉。
- **提速来源**：同一张 24 GB 卡上 Compact 档预填 1526 → 6101 tok/s（≈4×），解码 103 → 208（≈2×），长上下文 110 → 253；上游实测写作 +19%~+33%。已知回退：整机内存下短回复解码 244 → 248 负向 1.6%，3–4 路长对话并发预填落后 2–8%。
- **回退位**：`engines\control-backup-0.1.78`、`engines\shapes\q4_lite\engine\0.1.77-...`（唯一还带 `strata-q4-lite.exe` 的一份）、`engines\engine\0.1.75.1-...`。

**English**: since upstream 0.2.32 there is no `strata-q4-lite.exe` on NVIDIA — every Qwen4 tier runs on the single `strata.exe`. This install is now on control `0.1.78 → 0.1.82` (BSAI skin patches ported, plus the old one-directory-too-shallow `SHARED_WEB` bug fixed) and engine `0.1.77 → main 0.1.81 + q4_lite shape 0.1.81`. Tiers no longer start with `--model *.strata` but with `--pack`; the Compact tier was converted locally into `models\LLM\Qwen4-35B-A3B-Strata\main\compact\` (5.97 GB, no model download). `strata-q4-run-8086.json` now carries the main-engine argument set, and `StrataQ4Manager._reuse_main_cfg()` keeps a cold start from overwriting it with the old `--model` form. Speed on a 24 GB card: prefill 1526 → 6101 tok/s, decode 103 → 208, long context 110 → 253; the old control/engine copies stay in `engines\` for rollback.

### Qwen4-35B-A3B `.strata` 视觉单槽（2026-12-08）/ q4s solo-slot vision

**中文**：`.strata` 档（`qwen4s`，端口 `8086`，`strata-q4-lite` 0.1.75.1）跑 Qwen4-35B-A3B-Compact + PLE-Q8_0 + MTP，视觉用 `Qwen4-35B-A3B-Vision.strata`。

- **拒载根因**：Control 层按显存/上下文算并发槽数（24 GB @32K 算到上限 16）并下发 `--parallel 16`，把 q4_lite 开成 16 个 batch 槽。q4_lite 只允许图片作为单条 solo GEN 进入，且要求引擎当时无其他在跑请求；多槽打开时即拒载：`image: a picture request runs as a single request (GEN) while no other request is running`。
- **单槽修复**：视觉 q4s 把并发固定为 1，服务端不再下发多槽标志，q4_lite 无标志即默认 1 槽（`concurrency 1/1`，启动横幅 `1 slot(s)`）。`--parallel 1` 会被 `qwen4_kind.strata_engine_args` 按服务端并发键消费（`parallel_args(n≤1)` 不发引擎标志），引擎回落单槽——这是设计内行为，不是参数丢失。
- **并发覆盖**：环境变量 `BSAI_QWEN4S_PARALLEL` 可改槽位，默认 1；调到 >1 槽会让图片 solo 拒载复现。
- **复测**：干净重启后 `loaded/images=true`、vision `enabled/available`；`vision_test.png`（红圆+蓝方）与 `vision_test2.png`（蓝字 `XYZ-999`）均 HTTP 200 正确作答，纯文本正常，日志无新拒载。

**English**: the `.strata` tier (`qwen4s`, port `8086`, `strata-q4-lite` 0.1.75.1) runs Qwen4-35B-A3B-Compact + PLE-Q8_0 + MTP; vision uses `Qwen4-35B-A3B-Vision.strata`.

- **Why pictures were refused**: the Control layer sizes concurrent slots by VRAM/context (capped at 16 on a 24 GB card @32K) and passes `--parallel 16`, opening 16 batch slots. q4_lite admits an image only as a solo GEN with no other live request, so a multi-slot engine rejects it: `image: a picture request runs as a single request (GEN) while no other request is running`.
- **Single-slot fix**: vision q4s pins concurrency to 1; the server omits the multi-slot flag and q4_lite defaults to one slot (`concurrency 1/1`, startup banner `1 slot(s)`). The `--parallel 1` token is consumed server-side by `qwen4_kind.strata_engine_args` (`parallel_args(n≤1)` emits no engine flag); the engine falls back to solo by design — it is not a dropped argument.
- **Override**: `BSAI_QWEN4S_PARALLEL` changes the slot count; default 1. More than one slot brings the solo-picture rejection back.
- **Retest**: after a clean restart `loaded/images=true`, vision `enabled/available`; both `vision_test.png` (red circle + blue square) and `vision_test2.png` (blue `XYZ-999`) answered correctly with HTTP 200, plain text works, and no new rejection was logged.

### Qwen4 引擎接入（2026-12-05）/ Qwen4 backend

**中文**：新增 `Qwen4Manager`，把 **Qwen4-35B-A3B（qwen4exp）** 作为第六个本地引擎接入，API 在 `http://127.0.0.1:8084/v1`。

- **引擎**：复用 `custom_nodes/BSAI-llama.cpp/llama-server.exe`，要求 **b12977 及以上**（更早的 build 不认 `qwen4exp`，会报 unknown architecture）。
- **MTP 默认开启**：`--spec-type draft-mtp --spec-draft-n-max 2`。关掉或不加这个开关时，`blk.40.nextn.*` 会被判成 unused 直接丢弃。
- **显存策略**：24 GB 卡跑 32 GB 权重，默认 `-ngl 99 --n-cpu-moe 14 -t 20`（14 层专家留 CPU、线程开满，投机才是正收益）。
- **可调环境变量**：`BSAI_QWEN4_NCMOE`（默认 14）、`BSAI_QWEN4_THREADS`（20）、`BSAI_QWEN4_MTP`（1）、`BSAI_QWEN4_DRAFT_MAX`（2）、`BSAI_QWEN4_CTX`（32768）、`BSAI_QWEN4_PORT`（8084）。
- **模型发现**：扫 `models/LLM` 下文件名含 `qwen4` 的 `*.gguf`，自动跳过 mmproj 与 `-00002-of-` 分片。
- **在节点里用**：`BSAI Qwen Model Loader` 的 `backend` 多了 `BSAI Qwen4 HTTP (Qwen4-35B-A3B @127.0.0.1:8084)`，配套 `qwen4_model` 下拉；切换引擎时会先停掉其它 HTTP 引擎释放显存。

**English**: adds `Qwen4Manager`, wiring **Qwen4-35B-A3B (qwen4exp)** in as the sixth local engine at `http://127.0.0.1:8084/v1`.

- **Engine**: reuses `custom_nodes/BSAI-llama.cpp/llama-server.exe`, **b12977 or newer** (older builds do not know `qwen4exp`).
- **MTP on by default**: `--spec-type draft-mtp --spec-draft-n-max 2`; without it `blk.40.nextn.*` is treated as unused and dropped.
- **VRAM plan**: 32 GB of weights on a 24 GB card — `-ngl 99 --n-cpu-moe 14 -t 20` by default, which is what makes speculation a net win.
- **Environment knobs**: `BSAI_QWEN4_NCMOE` (14), `BSAI_QWEN4_THREADS` (20), `BSAI_QWEN4_MTP` (1), `BSAI_QWEN4_DRAFT_MAX` (2), `BSAI_QWEN4_CTX` (32768), `BSAI_QWEN4_PORT` (8084).
- **Discovery**: any `*.gguf` under `models/LLM` whose name contains `qwen4`, skipping mmproj and `-00002-of-` shards.
- **In nodes**: `BSAI Qwen Model Loader` gains a `BSAI Qwen4 HTTP (Qwen4-35B-A3B @127.0.0.1:8084)` backend plus a `qwen4_model` dropdown; switching backends stops the other HTTP engines first.

### 安装路由下线 + 每次使用前校验固定版本（2026-11-30）/ No install route, pin verified on every use

**中文**：本版把引擎安装彻底移出 ComfyUI 进程，并在每次使用前校验固定版本。

- **安装路由全部移除**：`POST /bsai/strata/install` 与 `GET /bsai/strata/setup` 已删除（连同 aiohttp handler）。安装只在 ComfyUI 之外执行固定版本的 `setup.py` / `START-HERE.bat`，任何可达客户端都无法再触发 pip 安装或运行 `setup.py`。
- **每次使用前比对固定提交**：`find_install()` 不再返回缓存目录，而是每次都调用 `_verify_install_pin()`：git 克隆必须 `HEAD == a34979fc`（tag `v0.2.20`）；拷贝式安装必须带 `.bsai-pin` 标记且内容等于该提交。不符或缺失即拒绝并给出修复命令，`ensure_running()` 在拉起启动器前也会先做同一校验。
- **模型目录的引擎文件不再使用**：`models/LLM/.../engine` 里若发现 `strata.exe`，只记录日志，不再复制到插件目录执行——未经固定版本校验的二进制不进入运行链路。
- **解包前先校验**：运行 `setup.py` 之前，先把安装目录里残留的 release 包与 pin 表比对，不匹配立即中止。
- **Nemotron 模型路径收敛**：`NemotronManager.resolve_model()` 只接受 `models/LLM/Nemotron` 内的显示名；绝对路径、盘符根、UNC 共享与 `..` 在触碰文件系统前即拒绝，解析后的 realpath 必须仍在该目录下。
- **节点选项恢复校验**：`BSAI_FLUX3_PromptEnhancer` 的 `VALIDATE_INPUTS` 按 `INPUT_TYPES` 的当前选项校验 `ninfer_model` / `nemotron_model` / `strata_quant`；旧版中文控件值先映射成英文再校验，已保存工作流不受影响。

**English**: this release takes engine installation out of the ComfyUI process entirely and verifies the pin before every use.

- **Install routes removed**: `POST /bsai/strata/install` and `GET /bsai/strata/setup` are gone, together with their aiohttp handlers. Installation happens only outside ComfyUI via the pinned `setup.py` / `START-HERE.bat`, so no reachable client can trigger a pip install or run `setup.py`.
- **Pin compared on every use**: `find_install()` no longer trusts its cache and calls `_verify_install_pin()` each time — a git checkout must have `HEAD == a34979fc` (tag `v0.2.20`), a copied install must carry a `.bsai-pin` marker equal to that commit. Anything else is refused, with the fix command in the message; `ensure_running()` runs the same check before launching the service.
- **Model-dir engine files are unused**: a `strata.exe` under `models/LLM/.../engine` is only logged, never copied into the plugin or executed — a binary that no pinned digest covers stays out of the runtime path.
- **Checked before unpacking**: leftover release archives in the install folder are compared with the pin table before `setup.py` runs; a mismatch stops the run.
- **Nemotron model path confined**: `NemotronManager.resolve_model()` accepts only display names inside `models/LLM/Nemotron`; absolute paths, drive-rooted text, UNC shares and `..` are rejected before touching the filesystem, and the resolved realpath must still be under that directory.
- **Node options validated again**: `BSAI_FLUX3_PromptEnhancer.VALIDATE_INPUTS` checks `ninfer_model` / `nemotron_model` / `strata_quant` against the current `INPUT_TYPES` lists; legacy Chinese widget values are mapped to English before validation, so saved workflows keep working.

### 安全加固 + 全英文界面（2026-11-24）/ Security hardening + English UI

**中文**：本版收紧 `/bsai/strata/start` 与引擎安装链路，并把节点、工作台与模型管理器界面统一为英文。

- **任意脚本执行已修复**：`StrataManager.start()` 不再接受路径参数，只启动安装目录里由 `list_run_scripts()` 扫到的 `run-*.bat`；`/bsai/strata/start` 与 aiohttp handler 的 `script` 参数已移除（只保留 `quant`）。来自 `/prompt`、绝对路径或 UNC 共享的值一律忽略，回落到默认脚本。
- **引擎只在用户点安装时下载**：删除插件加载时的后台下载线程及其注入补丁；`GET /bsai/strata/health` 只做检测，不再顺带 clone 引擎。
- **来源固定 + 校验**：仅官方仓库 `Niko1221/Strata`，钉在 tag `v0.2.20` 的提交 `a34979fc`，checkout 后比对 `HEAD`，不符即删目录重来；`STRATA_PREBUILT_URL` 固定到该 tag 的 release 目录（移除 3 个 ghproxy 镜像与 `latest`）；pip 不再覆盖 `PIP_INDEX_URL`；安装目录里残留的 release 包按 `install-manifest.txt` / `SHA256SUMS.txt` 的 pin 表校验，不匹配立即中止；若上游解包后已删除压缩包，则由固定版本的 `setup.py` 按 release 摘要校验接管。
- **仓库卫生**：`build/`、`dist/` 的 PyInstaller 产物已取消跟踪并加入 `.gitignore`，本地文件保留，现有安装不受影响。
- **界面英文化**：节点量化档（`Auto (auto)`、`Q2_0 (fastest)`…）、选项、tooltip、状态与全部报错；工作台 `serve-web-index.html` / `serve-web-app.js` 与模型管理器 `serve-bsai-model-manager.py` 的页面、对话框、加载页、报错；助手 system prompt 不再强制中文回答（按用户语言回答，默认英文）。
- **兼容**：旧偏好里的中文量化标签由映射表在读取时转换为英文，已保存工作流无需重做。
- **接口变化**：自 2026-11-30 起不再暴露安装入口（`POST /bsai/strata/install`、`GET /bsai/strata/setup` 已移除）；`GET /bsai/strata/start` 只接受 `quant`。

**English**: this release locks down `/bsai/strata/start` and the engine install path and switches the node, workbench and model-manager UI to English.

- **Arbitrary script execution fixed**: `StrataManager.start()` no longer takes a path; it only launches a `run-*.bat` found in the install folder by `list_run_scripts()`. The `script` parameter is gone from `/bsai/strata/start` and the aiohttp handler (only `quant` remains). Values from `/prompt`, absolute paths or UNC shares are ignored and the default script is used.
- **Engine downloads only on an explicit install**: the load-time background download thread and its injected patch are removed; `GET /bsai/strata/health` is detection-only and no longer clones.
- **Pinned source + checks**: official `Niko1221/Strata` only, at the `v0.2.20` commit `a34979fc`, verified against `HEAD` after checkout (a mismatch deletes the clone); `STRATA_PREBUILT_URL` is fixed to that tag's release folder (the three ghproxy mirrors and `latest` are gone); pip no longer overrides `PIP_INDEX_URL`; leftover release archives are checked against the pinned `install-manifest.txt` / `SHA256SUMS.txt` and a mismatch stops the install; when upstream has already unpacked and deleted them, the pinned `setup.py` release-digest check applies.
- **Repo hygiene**: the PyInstaller `build/` and `dist/` output is untracked and ignored; the files stay on disk so existing installs keep working.
- **English UI**: quant labels, node options, tooltips, status and every error string; workbench pages/dialogs/loading page and the model-manager page/errors; the assistant system prompts no longer force Chinese (reply in the user's language, English by default).
- **Compatibility**: old Chinese quant labels are mapped on read, so saved workflows keep working.
- **API change**: since 2026-11-30 there is no install entry point (`POST /bsai/strata/install` and `GET /bsai/strata/setup` are removed); `GET /bsai/strata/start` only accepts `quant`.

### 引擎升级：Strata engine 0.1.60（2026-11-16）/ Engine upgrade: Strata engine 0.1.60

**中文**：按上游 **Strata v0.2.14** 的发布包，Qwen 主引擎已从 0.1.56 升到 **0.1.60**（`strata-engine-0.1.60-windows-x86_64-cuda-cuda13`）。0.2.14 把提示（prompt）的读取换成 Strata 自研 GPU kernel，RTX 5090 上 32K 提示 6851→7870 tok/s，chat 输出 274.0→254.2 tok/s（略降）。本次只替换引擎二进制，**BSAI 工作台（`serve/web/app.js`、`index.html`、`bsai-logo.png`、`bsai_model_manager.py`、`serve/server.py` 的 BSAI 补丁）未动**；源码仍是现有的 v0.2.8 基线，0.1.60 与现有控制层、`strata-*.json` 参数实测兼容。

- **替换两处引擎**：`Strata/engine/` 与 `models/LLM/Qwen3.8-Flash-Next/engine/`。`strata_manager.py` 的 `ensure_strata_engine` 每次启动都会把模型目录的引擎拷回插件，两处必须同版本，否则会被 0.1.56 覆盖。
- **校验**：`engine-component.json` 的 ed25519 签名校验通过，5 个文件 SHA-256 与官方清单一致；`strata.exe --version` = `strata 0.1.60`；实测启动日志出现 `strata: prompt kernels: ... 45 of 48 layers on the fused kernels`，`/v1/chat/completions` 正常返回。
- **回滚**：旧引擎在 `Strata/engine/.previous/`（上游同款一代回退位）和 `Strata/engine-bak-0.1.56-20261116/`（完整备份，含 `strata_kq.dll`）；`python setup.py --rollback-engine` 或直接回拷即可。安装包留在 `G:\llama.cpp\strata-0.1.60-engine.tar.gz`。
- **DeepSeek 引擎不变**：`engine-dsv41` 仍为 0.1.56 —— v0.2.14 未发布 dsv41 资产（0.2.13 的 0.1.59 是最后一版）。
- **注意**：Intel Arc / DGX Spark 的引擎上游仍停在 0.1.59；v0.2.15 已发布但 Windows 引擎资产缺失，本次按视频对齐 0.2.14。

**English**: The Qwen main engine is upgraded from 0.1.56 to **0.1.60** using upstream **Strata v0.2.14** (`strata-engine-0.1.60-windows-x86_64-cuda-cuda13`). 0.2.14 moves prompt reading onto Strata's own GPU kernels (32K prompts 6851→7870 tok/s on RTX 5090; chat output 274.0→254.2 tok/s). Only the engine binaries were replaced — the BSAI workbench (`serve/web/app.js`, `index.html`, `bsai-logo.png`, `bsai_model_manager.py`, and the BSAI patch in `serve/server.py`) is untouched; the source tree stays on the existing v0.2.8 base and was verified compatible with 0.1.60's control path and `strata-*.json` args.

- **Both copies replaced**: `Strata/engine/` and `models/LLM/Qwen3.8-Flash-Next/engine/`. `ensure_strata_engine` copies the model-dir engine back over the plugin's on every start, so the two must match or 0.1.56 returns.
- **Verified**: the `engine-component.json` ed25519 signature checks out and all five files match the official SHA-256 list; `strata.exe --version` prints `strata 0.1.60`; a real start logged `strata: prompt kernels: ... 45 of 48 layers on the fused kernels` and `/v1/chat/completions` answered.
- **Rollback**: the old engine sits in `Strata/engine/.previous/` and `Strata/engine-bak-0.1.56-20261116/` (full backup incl. `strata_kq.dll`); use `python setup.py --rollback-engine` or copy back. Installer kept at `G:\llama.cpp\strata-0.1.60-engine.tar.gz`.
- **DeepSeek engine unchanged**: `engine-dsv41` stays at 0.1.56 — v0.2.14 ships no dsv41 asset (0.2.13's 0.1.59 is the last).
- **Note**: Intel Arc / DGX Spark engines stay at 0.1.59 upstream; v0.2.15 exists but its Windows engine assets are missing, so this upgrade follows the video's 0.2.14.

### v3.1.0 (2026-11-02) — DeepSeek V4.1 Flash / DeepSeek V4.1 Flash 支持

**English**: This release adds **DeepSeek-V4.1-Flash** (`deepseek41` architecture, IST-DAS 2.00 bpw) as a second local model family next to Qwen3.8-Flash-Next. It runs on its own engine (`strata-dsv41` 0.1.55) at `http://127.0.0.1:8083/v1`, so the two backends never fight over a port. Both models are large, so only one stays resident: switching to DeepSeek stops the 8080 Strata engine first (and the other way round) and releases VRAM before loading.

**中文**：本版本新增 **DeepSeek-V4.1-Flash**（`deepseek41` 架构，IST-DAS 2.00bpw）作为第二个本地模型家族，与 Qwen3.8-Flash-Next 并列。它由独立引擎 `strata-dsv41` 0.1.55 驱动，API 位于 `http://127.0.0.1:8083/v1`，与 Qwen 的 8080 端口互不冲突。两个模型体积都很大，同一时间只常驻一个：切到 DeepSeek 会先停掉 8080 的 Strata 引擎（反向同理），释放显存后再加载。

**What's new / 更新内容**

- **Dedicated engine / 独立引擎**：`strata-dsv41` **0.1.59**（Windows x64 + CUDA 13），与 Qwen 使用的主引擎 0.1.94 并列存放于 `Strata/engine-dsv41/`。
- **Vision on / 视觉通道默认开启**：生成的配置写入 `--vision on` 并加载 `mmproj-BF16.gguf`，图片理解能力与 Qwen 一致。
- **One-click launcher / 一键启动**：`BSAI_DeepSeek服务.bat`。若模型管理器（8081）已在运行，脚本只调用 `/api/switch` 切模型，不再开第二个管理器实例。
- **Web UI model switch / 网页一键切换**：工作台底部下拉菜单可在 Qwen（Q2_0 / IQ2_XS / IQ3_XXS / IQ3_S）与 DeepSeek 之间切换。
- **Config self-healing / 配置自动重建**：`strata-deepseek-v4.1-flash-ist-das-2.00bpw.json` 缺失时，管理器自动调用 `setup.py --family deepseek41 --model IST-DAS-2.00bpw --port 8083` 重新生成。
- **Embedded-Python fix / 嵌入式 Python 修复**：整合包的 `python313._pth` 会整体替换 `sys.path` 且不含脚本目录，直接运行 `setup.py` 会报 `ModuleNotFoundError: No module named 'strata_control'`。本版本在导入 `strata_control` 之前显式把 Strata 根目录加入 `sys.path`，`Strata/setup.py` 与 `bsai-patches/Strata-setup.py` 两份都已同步。

**Download / 下载**

| Item / 项目 | Where / 位置 |
|---|---|
| DeepSeek-V4.1-Flash 模型权重 | **Quark Pan / 夸克网盘**：<https://pan.quark.cn/s/13ac9a33c6dc>（目录 `deepseek-v4.1-flash`） |
| Qwen3.8-Flash-Next 一体化包 | <https://pan.quark.cn/s/f6d2bbdaaa18> |
| Engine binary / 引擎二进制 | 网盘模型包内，或由 Strata `setup.py` 生成（`Strata/engine/`、`Strata/engine-dsv41/` 不进 git） |

**Hardware / 硬件要求（DeepSeek-V4.1-Flash · 1214 · IST-DAS 2.00 bpw）**

| Component | Spec / 要求 |
|---|---|
| VRAM | 24 GB 可用（RTX 5090 Laptop 实测：15,360 个专家中约 2,326 个常驻显存，其余按需从内存/SSD 读取） |
| RAM | ≥ 64 GB |
| Disk | 约 265 GB（`dsv41-1214`：5 分片 + engram + dspark + mmproj），建议 NVMe |
| Speed / 速度 | 约 **4.7 tok/s**（12 GB 显卡 + 64 GB 内存实测）；显存与内存越大越快 |

---

### Install DeepSeek-V4.1-Flash / 安装 DeepSeek-V4.1-Flash

**English**

1. Download the `deepseek-v4.1-flash` folder from the Quark Pan link above and extract it to `ComfyUI/models/LLM/DeepSeek/`:

```
ComfyUI/models/LLM/DeepSeek/
└── dsv41-1214/                            UD-IQ2_XXS/ (5 split GGUFs) + engram/ + dspark-…-1214-Q8_0.gguf
                                           + mmproj-BF16.gguf (vision) + chat_template-1214.jinja
                                           + config-1214.json + manifest.json
```

2. Put the engine in `Strata/engine-dsv41/0.1.59-windows-x86_64-cuda-cuda13/` (`strata-dsv41.exe` + its DLLs). If your model package already ships it, just keep it there.
3. Update this plugin (`git pull`, or ComfyUI Manager) and restart ComfyUI once, so `bsai-patches/` refreshes `bsai_model_manager.py` and `serve/server.py`.
4. Double-click `BSAI_DeepSeek服务.bat`. On first launch the manager generates the config if it is missing, then starts `serve/server.py` on port 8083.
5. When it is ready, the browser opens the manager page at `http://127.0.0.1:8081/`; the OpenAI-compatible API is `http://127.0.0.1:8083/v1`.

**中文**

1. 从上面的夸克网盘链接下载 `deepseek-v4.1-flash` 目录，解压到 `ComfyUI/models/LLM/DeepSeek/`：

```
ComfyUI/models/LLM/DeepSeek/
└── dsv41-1214/                            UD-IQ2_XXS/（5 个分片）+ engram/ + dspark-…-1214-Q8_0.gguf
                                           + mmproj-BF16.gguf（视觉）+ chat_template-1214.jinja
                                           + config-1214.json + manifest.json
```

> 旧布局 `deepseek-v4.1-flash-IST-DAS-2.00bpw/`（1017）与 `deepseek-v4.1-flash-shared/` 已于 2026-12-24 下线，不再需要下载；1214 四档完全不依赖它们。

2. 把引擎放到 `Strata/engine-dsv41/0.1.59-windows-x86_64-cuda-cuda13/`（`strata-dsv41.exe` 及其 DLL）。网盘包已带的就直接保留原位置。
3. 更新本插件（`git pull` 或 ComfyUI Manager），并重启一次 ComfyUI，让 `bsai-patches/` 覆盖 `bsai_model_manager.py` 与 `serve/server.py`。
4. 双击 `BSAI_DeepSeek服务.bat`。首次启动时管理器会在配置缺失时自动生成，然后拉起 8083 端口的 `serve/server.py`。
5. 就绪后浏览器自动打开管理器页面 `http://127.0.0.1:8081/`；OpenAI 兼容 API 为 `http://127.0.0.1:8083/v1`。

> **First run may take a while / 首次启动较慢**: `setup.py` checks the SHA-256 of the 139 GB shards (3–5 minutes) and installs the Python packages it needs. If pip stalls on your network, set `PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/` before launching.
>
> 首次启动时 `setup.py` 会校验 139 GB 分片的 SHA-256（约 3–5 分钟），并安装它需要的 Python 包；国内网络若 pip 下载超时，先设置 `PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/` 再启动。

---

### Upgrade from an older version / 从旧版本升级

**English**

1. Back up `Strata/` (at least `engine-dsv41/` and any `strata-deepseek-*.json`): rename them with a `-bak-<date>` suffix.
2. `git pull` this repo (or update through ComfyUI Manager). `bsai-patches/` is re-applied to `Strata/` on the next ComfyUI start.
3. Put the new `engine-dsv41/0.1.59-.../` in place.
4. Delete the old `Strata/strata-deepseek-*.json` so it is rebuilt on the next launch — old configs can still carry `--vision no` or paths from a previous drive.
5. Restart ComfyUI, then double-click `BSAI_DeepSeek服务.bat`. Nothing else to configure: model paths, engine path and port are detected and written automatically.

Qwen-only users are unaffected: the DeepSeek files are optional, and port 8080 / the main engine 0.1.94 keep working as before.

**中文**

1. 备份 `Strata/`（至少备份 `engine-dsv41/` 和旧的 `strata-deepseek-*.json`），改名加 `-bak-<日期>` 后缀。
2. 对本仓库执行 `git pull`（或通过 ComfyUI Manager 更新）。下次启动 ComfyUI 时 `bsai-patches/` 会自动覆盖到 `Strata/`。
3. 放入新的 `engine-dsv41/0.1.59-.../` 引擎目录。
4. 删除旧的 `Strata/strata-deepseek-*.json`，让下次启动重新生成——旧配置可能还残留 `--vision no` 或上一个盘符的路径。
5. 重启 ComfyUI，再双击 `BSAI_DeepSeek服务.bat`。模型路径、引擎路径、端口都会自动探测并写入，无需手动改配置。

只用 Qwen 的用户不受影响：DeepSeek 相关文件是可选的，8080 端口与主引擎 0.1.94 照旧工作。

---

## What is this? / 这是什么？

**English**: This plugin turns your NVIDIA GPU into a local LLM server for two model families: **Qwen3.8-Flash-Next** (125B MoE, port 8080) and **DeepSeek-V4.1-Flash** (port 8083, see the latest release above). It wraps the open-source [Strata](https://github.com/Niko1221/Strata) engine (a fast C++ MoE inference runtime) and exposes an OpenAI-compatible API at `http://127.0.0.1:8080/v1`. Any ComfyUI node that speaks OpenAI API can call it directly — no cloud, no API key, no per-token cost.

**中文**: 本插件把你的 NVIDIA 显卡变成一个本地大模型服务器，可运行 **Qwen3.8-Flash-Next**（125B MoE，端口 8080）与 **DeepSeek-V4.1-Flash**（端口 8083，见上文最新版本）两套模型。它封装了开源的 [Strata](https://github.com/Niko1221/Strata) 引擎（一个高速 C++ MoE 推理运行时），在 `http://127.0.0.1:8080/v1` 暴露 OpenAI 兼容 API。任何支持 OpenAI API 的 ComfyUI 节点都可以直接调用——不联网、不填 API Key、不花一分钱。

---

## Features / 功能

- **One-click install**: Download the full model package from the network drive, extract it, install the plugin — everything else is automatic.
- **Engine auto-copy**: The plugin automatically detects the Strata engine binary in your model directory and copies it to the right place.
- **OpenAI-compatible endpoint** at `http://127.0.0.1:8080/v1` — any ComfyUI node that speaks OpenAI API can point here directly.
- **Two local model families / 两套本地模型**: Qwen3.8-Flash-Next on `8080` (control 0.1.94 + engine 0.1.94, plus glimmer 0.1.94 on `8089`) and DeepSeek-V4.1-Flash on `8083` (`strata-dsv41` 0.1.59). Switch between them from the manager UI; only one of the two large models stays in VRAM at a time.
- **Auto-start on demand** — any BSAI node that selects Strata as its backend will probe health first; if Strata isn't running, it automatically launches `run-<quant>.bat` and waits (up to 4 minutes) for the 125B model to load before sending the first request.
- **Auto-generated config paths** — no more hardcoded `G:\...` paths. On startup, the plugin scans your actual model directory, finds the GGUF files, mmproj, packs, and MTP tensors, and regenerates `strata-<quant>.json` with correct absolute paths for your machine.
- **One-click model switching in Web UI** — switch between Q2_0 / IQ2_XS / IQ3_XXS / IQ3_S directly from the bottom dropdown menu or About page card, no restart needed. Fullscreen loading overlay, no "connection refused" errors.
- **Unload before switch / 切档先卸载**: picking a tier in the "Current model" list (Q2_0 … Qwen4-35B Strata, Basalt) now unloads the engine that was resident **before** the new one starts — tracked `taskkill /t`, then every other tier's fixed port (8080/8082/8083/8084/8086/8087/8088/8089), then an image-level sweep that spares only the target engine. It then waits for VRAM (and, for Basalt, free RAM) to come back before launching, so the new engine never computes its KV pool / expert cache against a card the old one still holds. 在"Current model"里切任何一档，都先杀掉正在驻留的旧引擎（句柄 → 固定端口 → 镜像兜底，只保目标档），等显存/内存真正回收后才启动新引擎。
- **Multimodal reverse prompting**:
  - **Image reverse prompting**: upload images, get detailed descriptions
  - **Video reverse prompting**: upload videos, auto-extract keyframes, analyze content
  - **Audio reverse prompting**: upload audio files, generate waveform visualization, get detailed audio/music descriptions
- **65536 token context window** — large enough for long system prompts from third-party clients like WorkBuddy. Auto-fits max_tokens to available space.
- **Smart startup waiting page** — when launching, shows a loading page with BSAI logo, auto-redirects to the chat UI when the engine is ready.
- **3 built-in ComfyUI nodes**:
  - `BSAI LLM Call` — plain chat completion
  - `BSAI LLM Vision Describe` — image → text (via mmproj vision projector)
  - `BSAI LLM Prompt Enhance` — rough prompt → cinematic prompt

---

## Requirements / 环境要求

| Component | Spec / 要求 |
|---|---|
| OS | Windows 10/11 (x64) |
| GPU | NVIDIA with ≥ 16 GB VRAM (Q2_0 quant); 24 GB+ recommended |
| RAM | ≥ 32 GB (125B MoE loads ~24 GB at Q2_0) |
| Disk | ~30 GB free for model + runtime files |
| ComfyUI | Portable/embedded Python build recommended (Python 3.10 – 3.14) |

> **Note / 注意**: The bundled engine is the CUDA build for NVIDIA GPUs. AMD / Intel Arc / CPU-only setups use upstream's separate backends (Arc via the independent XPU build) and are not served directly by this packaged CUDA engine.
>
> **DeepSeek-V4.1-Flash / DeepSeek 模型**: 需要 24 GB 可用显存、≥ 64 GB 内存、约 257 GB 磁盘（2.00bpw），
> 详见上文的「Latest release / 最新版本」章节。Qwen 的最低配置不变。

---

## Cross-machine setup (new PC / different GPU) / 换机通用下载·安装·启用全流程

> **English** — This plugin is built to be portable: no source file references a drive letter or an old package folder. All runtime paths are resolved relative to the plugin / ComfyUI root at startup, and a config copied from another machine is healed automatically. This section is the from-zero flow for a brand-new computer or a different GPU.
>
> **中文** — 本插件按可移植口径开发：源码里不写死盘符或旧版本目录；所有运行时路径在启动时按插件根 / ComfyUI 根相对解析，从别的机器拷来的旧配置会被自动纠偏。下面是全新电脑或不同显卡机型从零开始的完整流程。

### What ships in git vs what you land per machine / 仓库带什么、每台机器要落什么

| 类别 | 是否进 git | 说明 |
|---|---|---|
| 插件代码、run-json 模板、UI 补丁、本 README | 是 | clone / pull 即得 |
| 自愈模块 `bsai_env_bootstrap.py` + 管理器正本 `bsai-patches/serve-bsai-model-manager.py` | 是 | clone / pull 即得；全新机器连 `Strata\` 都没有时，自愈用它还原启动器入口 |
| control 运行时包（`Strata-<ver>/`，如 `Strata-0.1.94/`） | 否（`.gitignore`） | 换机后由启动自愈按本机显卡自动落地（`bsai_env_bootstrap.py`）；手动等效入口是 `upstream_sync.py bootstrap` |
| 主引擎 / q4_lite / Glimmer / dsv41 引擎二进制（`engines/`、`Strata/engine-dsv41/`） | 否（`.gitignore`） | 启动时按本机显卡算力/驱动自动选唯一可跑变体并落地，不随代码分发 |
| 模型权重、pack、tokenizer | 否 | 放到本机 `ComfyUI/models/LLM/` 下对应目录（见下文） |

### Step 1 — Check prerequisites / 核对环境

- Windows 10/11 x64；NVIDIA GPU（≥16 GB 显存，24 GB+ 推荐；DeepSeek 档需 24 GB 显存 + ≥64 GB 内存）。
- 嵌入式/便携 Python 3.10–3.14；磁盘预留权重 + 运行时体积。
- 本包内置 CUDA 构建，Windows + NVIDIA 是主路径；换机自愈会对 AMD / Intel Arc / macOS 自动挑上游对应的 `hip` / `sycl` / `metal` 变体，但能不能出片仍取决于该厂商的驱动与权重是否齐备（Arc 另需独立 XPU 构建）。
- **插件目录本身要是 git 仓库**（`Test-Path .git`）；不是就先按下面 Step 2 的“原地 git 化”命令处理——否则 `git pull` 会落到上层 `ComfyUI\.git`，插件反而更新不到。
- 首次启动能联网（GitHub 或 gh-proxy / ghfast）：control 与引擎约 1.7 GB 由自愈按本机显卡下载；纯离线机器请整目录拷贝 `engines\` 与 `Strata-0.1.9x\`。权重不在此列，自愈永不下权重（见上方「换机到底能自动到哪一步」）。

### Step 2 — Install the plugin / 安装插件

通过 ComfyUI Manager 安装，或 clone 到 `custom_nodes/`（**不需要** `--recursive`，引擎不在仓库里）：

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/xm6018924/BSAI-LLM-Strata.git
```

**目录已经在、但没有 `.git`（整目录拷贝过来的机器）**：原地 git 化即可，`Strata\`、`engines\` 被 `.gitignore` 保护，不会丢：

```powershell
cd ComfyUI\custom_nodes\BSAI-LLM-Strata
git init; git remote add origin git@github.com:xm6018924/BSAI-LLM-Strata.git
git fetch origin main; git checkout -f -B main origin/main
```

**English**: if the directory already exists but has no `.git` (a folder copy), git-init it in place — `Strata\` and `engines\` are gitignored and survive: same three commands as above (`git init` / `git remote add` / `git fetch` + `git checkout -f -B main origin/main`).

### Step 3 — Place the weights / 摆放权重

权重放到 ComfyUI 根目录下的相对位置，**不要放系统盘（C:）**，也不要改动模型子目录名：

| 模型族 | 相对目录（相对 ComfyUI 根） |
|---|---|
| Qwen3.8-Flash-Next | `models/LLM/Qwen3.8-Flash-Next/` |
| DeepSeek V4.1 1214 | `models/LLM/DeepSeek/`（权重 + pack） |
| Qwen4-35B-A3B `.strata` | `models/LLM/Qwen4/`（按本机既有结构） |
| Muse-Glimmer 1.5 30B | `models/LLM/glimmer/`（主模型 + mmproj + DFlash 草稿三件套） |

### Step 4 — Restart ComfyUI: control + engines land themselves / 重启即自动落地 control 与引擎

**中文** —— control 与引擎二进制在 `.gitignore` 内，但**不需要人再执行任何命令**：ComfyUI 启动 8 秒后，`bsai_env_bootstrap.py` 会在后台探测本机显卡、选出唯一装得上的变体、把缺的 control / 主引擎 / q4_lite / glimmer 下载并校验、修好 run config 的引擎绑定与显存参数。首次换机大约要拉 1.7 GB（control 66 MB + 主引擎 548 MB + q4_lite 562 MB + glimmer 580 MB，只拉本机 config 里用到的档）。

想先看它要做什么、不下载：

```powershell
python bsai_env_bootstrap.py plan            # 只打印计划（本机指纹 + 每档选哪个变体 + 体积）
python bsai_env_bootstrap.py apply           # 立刻执行（与开机自动跑的是同一套逻辑）
python tools/upstream_sync.py bootstrap      # 同上，走同步工具入口
```

**English** — Control and engine binaries are gitignored, but **nobody has to run anything**: eight seconds after ComfyUI starts, `bsai_env_bootstrap.py` probes the GPU, picks the only variant that fits, downloads and sha256-verifies the missing control / main engine / q4_lite / glimmer, then repairs the run configs. A fresh machine pulls roughly 1.7 GB (control 66 MB + main engine 548 MB + q4_lite 562 MB + glimmer 580 MB — only the tiers its own configs reference).

To inspect the plan first, without downloading: `python bsai_env_bootstrap.py plan`, then `apply` (same code path as the startup run) or `python tools/upstream_sync.py bootstrap`.

### Step 5 — Let it self-configure / 自动配置

重启 ComfyUI 后，管理器会自动：检测模型目录 → 定位引擎二进制 → 识别可用量化档位 → 按**本机真实路径**重新生成 run config 与启动脚本；`bsai_env_bootstrap.py` 同时把引擎变体、`lib_dirs`、显存参数、端口按本机硬件摆对（详见上方 Latest release）。在任一 BSAI 节点把后端选成对应引擎即按需自动拉起，无需手动开服务；若引擎中途缺失，`StrataManager / StrataQ4Manager / GlimmerManager` 起引擎前还有一道 `_env_guard` 兜底。

**不经过 ComfyUI、直接双击六个服务启动器也一样**：`BSAI_Strata服务.bat` / `BSAI_Qwen4-Strata服务.bat` / `BSAI_DeepSeek服务.bat` / `BSAI_glimmer服务.bat` / `BSAI_NInfer2.0服务.bat` / `BSAI_Basalt服务.bat` 都会在起服务前先跑同一次自愈（接线点在插件自己的 `Strata\bsai_model_manager.py`，启动器文件不改）。

**English**: Without going through ComfyUI at all, double-clicking any of the six service launchers (`BSAI_Strata服务.bat`, `BSAI_Qwen4-Strata服务.bat`, `BSAI_DeepSeek服务.bat`, `BSAI_glimmer服务.bat`, `BSAI_NInfer2.0服务.bat`, `BSAI_Basalt服务.bat`) also runs the same heal before the service starts — the hook sits in the plugin's own `Strata\bsai_model_manager.py`, the .bat files stay untouched.

### Step 6 — Multi-GPU / iGPU / CPU-vision adaptation / 多卡与视觉设备适配

引擎不写死 `gpu0`。需要选卡或把视觉侧车降到 CPU 时，用环境变量覆盖（Glimmer 档）：

| 环境变量 | 作用 | 取值 |
|---|---|---|
| `BSAI_GLIMMER_GPU` | 指定推理所用 GPU 编号 | 如 `0`、`1` |
| `BSAI_GLIMMER_VISION` | 视觉侧车运行设备 | `gpu`（默认）/ `cpu`（集显、弱显卡机型） |

> 其它档位仍继承 Strata 引擎的 NVIDIA/CUDA 前提；环境变量只覆盖 Glimmer 档的选卡与视觉设备。

### Step 7 — What happens to a config copied from another PC / 旧配置如何自愈

从旧机器整包拷来的 run json，只要里面的路径在本机失效，管理器在拉起前会自动纠偏，**不需要手改**：

- 按文件名在本机 `models/LLM/<family>/` 下重新匹配 `--model / --draft / --mmproj`（含镜像字段 `glimmer_mmproj / glimmer_draft`）；
- 失效的 `cwd` 清回 `.`，日志固定写到插件根；指向旧盘 / 旧目录的失效 `tokenizer` 字段清空；
- 写盘前先留 `.bak_before_heal` 备份，仅在确有改动时落盘。
- 引擎相关字段（`exe` / 引擎 `lib_dirs` / `vision.exe`）与显存参数由启动自愈 `bsai_env_bootstrap.py` 负责纠偏，改前留 `.bak_before_bootstrap`，同样只在确有改动时落盘。

### Step 8 — Brand logo / 品牌图标

BSAI logo 按多候选顺序解析：当前 control 目录 `serve/web/` → 插件根 `bsai-patches/` → 插件根 `web/`（png 优先、ico 兜底）；目标目录缺失时自动补建再拷贝。若安装后等待页图标裂图，先重启一次 ComfyUI 让回补逻辑跑完。

### Step 9 — Verify / 验收

在管理器工作台选中目标档位，健康探针通过后，任一支持 OpenAI 格式的节点即可调用 `http://127.0.0.1:<port>/v1`。端口表：8080 Strata-Qwen / 8082 Flint / 8083 DeepSeek / 8084 Qwen4 GGUF / 8085 Nemotron / 8086 Qwen4 `.strata` / 8087 Basalt 代理 / 8088 Basalt 本体 / **8089 Glimmer**。常见起不来的原因与排查见文末「Troubleshooting / 常见问题」。

---

## Engine version / 引擎版本

**Current on this machine (2026-12-25, upstream v0.2.42) / 本机当前**：control **0.1.94**（`Strata-0.1.94/`，三角色共用）、主引擎 **0.1.94**（`engines/engine/0.1.94-windows-x86_64-cuda-cuda13/`，build `20026432573c`）、q4_lite **0.1.94**（`engines/shapes/q4_lite/engine/0.1.94-…/`）、glimmer **0.1.94**（`engines/shapes/glimmer/engine/0.1.94-…/`，`strata-glimmer.exe`）。四者同 build，Windows x64 + CUDA 13.0，archs 75/86/89/120，min driver 580.65。

**DeepSeek engine / DeepSeek 引擎**: **`strata-dsv41` 0.1.59** lives beside the control in `Strata/engine-dsv41/0.1.59-windows-x86_64-cuda-cuda13/` (`strata-dsv41.exe`, build `712fec6b4297`, archs 86/89/120). It is only used by the DeepSeek V4.1 backend on port 8083; Qwen keeps using `engines/engine/`. 与 Qwen 主引擎并列，只在 8083 的 DeepSeek 后端使用，两者互不覆盖。

**Upgrade / 升级**：不要手工解压覆盖，用自带同步工具：

```powershell
python tools/upstream_sync.py check                                                      # 看上游最新 vs 本地
python tools/upstream_sync.py apply --targets control engine shapes --shapes q4_lite glimmer  # control + 主引擎 + q4_lite + glimmer
python tools/upstream_sync.py apply --targets dsv41                                      # 需要时才装 DeepSeek 引擎
python tools/upstream_sync.py verify                                                     # 全项校验
```

`apply` 会自动：解包到版本化目录（旧版本保留可回退）、把 `bsai-patches/` 的皮肤与 `server.py` 视觉上报补丁回写到**所有** control、按 `_control_dir_for(role)` 重绑 main/q4s/deepseek、把**主档 4 份** run json（`Strata/strata-q2_0/iq2_xs/iq3_xxs/iq3_s.json`）的 exe 指到新主引擎、写入 `tools/upstream_state.json`。**`--shapes` 默认只装 `q4_lite`**，glimmer 档必须显式写进 `--shapes`（否则 8089 继续用旧引擎）。**`strata-q4-run-8086.json` 不在 `apply` 的改写范围**（该档跑 `engines/shapes/q4_lite`，被 `_main_run_configs()` 专门排除以免误绑主引擎）——升级后要么在工作台把 8086 档重新生成一次，要么手改它的 `exe`/`lib_dirs`/`vision.exe` 三处。上游大包走 gh-proxy 单连接只有 ~50 KB/s，几百 MB 的包请用多线程下载后丢进 `tools/.cache/downloads/`，`apply` 命中缓存会直接复用。

**Download / 下载**（官方源，国内建议加 `https://gh-proxy.com/` 前缀）:
`https://github.com/Niko1221/Strata/releases/download/v0.2.42/strata-engine-0.1.94-windows-x86_64-cuda-cuda13.tar.gz`（548,324,308 B / SHA256 `652e732cc15b3e89bc6e5e18d4194a825d6145aba695d6f138fd3760f7655138`）

**Measured / 实测**：V3 之前的提速基线见 `UPSTREAM-WATCH.md` 的追踪表（每次升级的提速判定、feed 复核、参数差异都记在那里）。0.1.94 对 NVIDIA Qwen4 **无 tok/s 变化**（提速只在 Intel Arc 的 sycl 包），属安全与稳定性版；q4s 若要真提速需配套 v3 模型档（本机仍是 v2 三档）。

`Strata-0.1.9x/`、`engines/`、`Strata/engine-dsv41/` 都在 `.gitignore` 内，二进制不进 git —— 换机后由启动自愈按本机显卡自动落地（`bsai_env_bootstrap.py`，ComfyUI 启动 8 秒后跑，双击五个服务启动器也会跑）；`python tools/upstream_sync.py apply` 只是同一件事的手动入口。
`Strata-0.1.9x/`, `engines/` and `Strata/engine-dsv41/` are git-ignored, so no binary ever ships in git — a new machine re-fetches them through `apply`.

---

## Basalt engine families — 50/40/30 series auto-adapt / Basalt 引擎家族 · 全系显卡自适应

**English — how to use it**

1. **You do not choose anything.** Put the three engine folders under `ComfyUI/custom_nodes/BSAI-LLM-Strata/engines/` once, then just launch Basalt as usual (double-click `BSAI_Basalt服务.bat`, or `python Strata/bsai_model_manager.py basalt`). On start the manager reads the GPU's compute capability and picks the matching build.
2. **The matching table** — sm_120 / sm_121 / sm_100 → `basalt-<ver>` (upstream, RTX 50 / B200); sm_89 → `basalt-ada-<ver>` (RTX 40); sm_80 / sm_86 / sm_87 → `basalt-ampere-<ver>` (RTX 30 / A100). All three are 0.11.0 lineage: same `.basalt` pack, same `serve` options, same config v2 — **the model pack is never re-downloaded when you change cards**.
3. **Multi-GPU**: the family is chosen from the *highest-capability* card, because a second, older card cannot host the newer build's kernels.
4. **Ports are unchanged**: engine `http://127.0.0.1:8088/v1` (OpenAI + Anthropic compatible), BSAI workbench `http://127.0.0.1:8087/`.
5. **Confirm what got picked** — any one of these:
   - manager window: `[BSAI Manager] basalt Basalt-Ampere（Ampere sm_86） <- NVIDIA GeForce RTX 3060 (sm_86) engine=basalt-ampere-0.11.0 ver=... 已装家族=[...]`
   - `python tools/basalt_family_selftest.py` (read-only, no VRAM): card, capability, family, engine path, version, FFmpeg libs, config validation;
   - `python tools/basalt_family_selftest.py --run` also starts the engine once, sends one sentence and stops it;
   - workbench About panel or `http://127.0.0.1:8088/metrics` → `build.version`.
6. **Force a family** (troubleshooting, or a box whose driver reports no `compute_cap`): `set BSAI_BASALT_FAMILY=ada|ampere|blackwell` before launching; `set BSAI_BASALT_ENGINE=<unpacked engine dir>` points straight at one directory and wins over everything.
7. **If the family is missing**, the start-up error names the card, its capability, the family to install, the expected directory and the release URL — it never dies silently. `engines/` is git-ignored, so on a new machine you copy the three folders (≈300 MB) or unpack the three releases:
   - `https://github.com/jesdga95/basalt/releases` (upstream, Blackwell)
   - `https://github.com/KurrynDev13/Basalt-Ada/releases` (Ada)
   - `https://github.com/dunkman/Basalt-Ampere/releases` (Ampere)
   plus the pinned interpreter `engines/_basalt_runtime/python` (Python 3.12.16 *portable* build — a self-contained interpreter, **not** a venv, so it carries no dependency on any machine's user profile; all deps pinned to the engine's `uv.lock` — pillow 13.0.0, numpy 2.5.3, jinja2 3.1.6, markupsafe 3.0.3, regex 2026.9.10, pyyaml 6.0.3, tqdm 4.70.1, pypdf 7.0.1, psutil 7.2.2, safetensors 0.8.0). Drag the whole `engines/` folder to another PC and it still starts; no `uv sync`, no Python installed on that PC required.
8. **Symptom → cause**: engine exits immediately with `no kernel image` / `invalid device function` = wrong family; `has pillow 12.3.0 (uv.lock: 13.0.0)` = the runtime interpreter is missing; `no FFmpeg libraries found` when sending a picture = the `av*/sw*.dll` borrow did not happen (the manager re-copies them at every start from any other basalt bin or the bundled llama.cpp).

**中文 —— 使用说明**

1. **不用选**。三份引擎目录放进 `ComfyUI/custom_nodes/BSAI-LLM-Strata/engines/` 一次，之后照常启动 Basalt（双击 `BSAI_Basalt服务.bat`，或 `python Strata/bsai_model_manager.py basalt`）。管理器启动时读本机显卡算力，自己挑对应那份。
2. **对应关系**：sm_120 / 121 / 100 → `basalt-<ver>`（上游，50 系 / B200）；sm_89 → `basalt-ada-<ver>`（40 系）；sm_80 / 86 / 87 → `basalt-ampere-<ver>`（30 系 / A100）。三份同 0.11.0 血统：`.basalt` 包、`serve` 参数、config v2 完全一致，**换卡换机都不用重下模型包**。
3. **多卡机器**按**算力最高**那张卡选家族——老卡跑不了新架构的内核。
4. **端口不变**：引擎 `http://127.0.0.1:8088/v1`（OpenAI + Anthropic 兼容），BSAI 工作台 `http://127.0.0.1:8087/`。
5. **确认选了哪份**（任选其一）：
   - 管理器窗口那行 `[BSAI Manager] basalt Basalt-Ampere（Ampere sm_86） <- … engine=basalt-ampere-0.11.0`；
   - `python tools\basalt_family_selftest.py`：不占显存、不起服务，只报显卡算力 / 家族 / 引擎目录 / 版本 / FFmpeg 库 / config 校验；
   - `python tools\basalt_family_selftest.py --run`：额外真起一次、发一句话、自动停；
   - 工作台 About 面板，或 `http://127.0.0.1:8088/metrics` 里的 `build.version`。
6. **强制家族**（排障，或驱动太老查不到 `compute_cap`）：启动前 `set BSAI_BASALT_FAMILY=ada|ampere|blackwell`；`set BSAI_BASALT_ENGINE=<解压后的引擎目录>` 直接指定目录，优先级最高。
7. **家族没装**时启动报错会写明显卡、算力、该装哪个家族、目录和 release 链接，不会静默失败。`engines/` 不进 git，换机时把这几个目录（约 300 MB）拷过去，或解压三个 release：
   - `https://github.com/jesdga95/basalt/releases`（上游 Blackwell）
   - `https://github.com/KurrynDev13/Basalt-Ada/releases`（Ada）
   - `https://github.com/dunkman/Basalt-Ampere/releases`（Ampere）
   外加固定解释器 `engines/_basalt_runtime/python`（Python 3.12.16 **便携版**自包含解释器，不是 venv、不指向任何电脑的用户目录；依赖全部按引擎 `uv.lock` 钉死：pillow 13.0.0 / numpy 2.5.3 / jinja2 3.1.6 / markupsafe 3.0.3 / regex 2026.9.10 / pyyaml 6.0.3 / tqdm 4.70.1 / pypdf 7.0.1 / psutil 7.2.2 / safetensors 0.8.0）。整个 `engines/` 目录搬到别的电脑照样能起，不用 `uv sync`，那台电脑也不用装 Python。
8. **现象 → 原因**：启动即退 + `no kernel image` / `invalid device function` = 家族装错；`has pillow 12.3.0 (uv.lock: 13.0.0)` = 缺固定运行时；发图片报 `no FFmpeg libraries found` = `av*/sw*.dll` 没借到（管理器每次启动会从别的 basalt bin 或整合包 llama.cpp 再补一遍）。

---

## Model weights & packs — download separately / 权重与 pack —— 必须单独下载

**English**: Git carries the plugin code, the run-json templates and the UI patches, but **never the weights**. A fresh clone on another PC gets identical behaviour only after you drop these files in place. As of **2026-12-24** only the **1214** build family ships: one weight directory (**265.3 GB**) plus two pack directories (**18.6 MB**). The 1017 build (its `deepseek-v4.1-flash-IST-DAS-2.00bpw/` + `deepseek-v4.1-flash-shared/` weights, its pack and its run json) has been **retired** and no longer needs to be downloaded.

**中文**：Git 只带插件代码、run json 模板和 UI 补丁，**永远不带权重**。别的电脑 `git clone` 之后，必须把下面这些文件放到位，行为才和本机完全一致。**2026-12-24 起只发 1214 一族**：**1 个权重目录（265.3 GB）** + **2 个 pack 目录（18.6 MB）**。1017 档（`deepseek-v4.1-flash-IST-DAS-2.00bpw/` + `deepseek-v4.1-flash-shared/` 权重、它的 pack 和 run json）**已下线**，无需再下载。

### A. Weights → `ComfyUI/models/LLM/DeepSeek/` / 权重目录

**A-1. `dsv41-1214/` — 265.3 GB, 11 files — used by all four 1214 builds / 1214 四档共用**

| 相对路径 | 大小 | 必需 |
|---|---|---|
| `UD-IQ2_XXS\DeepSeek-V4.1-Flash-1214-UD-IQ2_XXS-00001-of-00006.gguf` | 0.01 GB | 是 |
| `UD-IQ2_XXS\…-00002-of-00006.gguf` | 46.53 GB | 是 |
| `UD-IQ2_XXS\…-00003-of-00006.gguf` | 46.52 GB | 是 |
| `UD-IQ2_XXS\…-00004-of-00006.gguf` | 45.61 GB | 是 |
| `UD-IQ2_XXS\…-00005-of-00006.gguf` | 15.29 GB | 是（`tensors.txt` 的 file 0–4，**目录层级不能变**） |
| `engram\DeepSeek-V4.1-Flash-1214-engram-IQ4_NL.gguf_file` | 103.00 GB | 是（file 5） |
| `dspark-DeepSeek-V4.1-Flash-1214-Q8_0.gguf` | 7.43 GB | 是（file 6；`--dspark` 档要它） |
| `mmproj-BF16.gguf` | 0.91 GB | 是（file 7，视觉塔） |
| `chat_template-1214.jinja` / `config-1214.json` / `manifest.json` | < 1 MB | 是 |

**A-2. ~~1017 weights~~ — retired / 已下线（2026-12-24）**

原先 1017 档需要 `deepseek-v4.1-flash-IST-DAS-2.00bpw/`（130.0 GB，14 文件）与 `deepseek-v4.1-flash-shared/`（110.4 GB，4 文件：Engram 103.00 GB + `dspark-…-1017-Q8_0.gguf` 7.43 GB）两个目录；1214 对它们零引用（两份 1214 pack 的 `tensors.txt` 对这两个路径引用 0 处，1214 的 engram 与 shared 的 engram 大小不同、File ID 不同、非硬链接），所以已整目录删除。旧的根目录散装 `DeepSeek/mmproj-BF16.gguf`（0.91 GB，早期冗余副本）也一并删除——五份现有 run json 都走各自权重目录内的 mmproj。

> 若你从旧备份拷回了这两个目录或散装 mmproj，可以直接删，不影响 1214 四档任何功能。

### B. Packs → `ComfyUI/models/LLM/Qwen3.8-Flash-Next/Strata-data/packs/` / 运行时 pack

| pack 目录 | 大小 | 服务的档 |
|---|---|---|
| `deepseek-v4.1-flash-1214-ist-das-2.00bpw/` | 9.3 MB（5 文件 + `tokenizer/` 5 文件） | 1214 普通、4 专家、4 专家+流式（三档共用这一份） |
| `deepseek-v4.1-flash-1214-dspark-ist-das-2.00bpw/` | 9.3 MB | 1214 dspark（`expert-profile.bin` 为 dspark 专用 66,048 B） |

（`deepseek-v4.1-flash-ist-das-2.00bpw/` 是 1017 的 pack，随该档一起下线。）

每个 pack 都必须带 `ds4.txt`、`tensors.txt`、`engram.bin`、`expert-profile.bin` 与 `tokenizer/`（`tokenizer.json`、`vocab.json`、`merges.txt`、`token_type.json`、`chat_template.jinja`）；`lane-times.txt` 只有 1214 那份有。缺 `tokenizer/` 引擎起不来（run json 的 `tokenizer` 字段直接指到这里）。

### C. The one absolute path inside a pack / pack 里唯一的绝对路径

**English**: `ds4.txt` ends with `model_dir <absolute path>` pointing at the weight folder of that build (both 1214 packs → `…\DeepSeek\dsv41-1214\UD-IQ2_XXS`). Everything in `tensors.txt` is relative to it, so a different drive letter breaks the whole pack. **The manager self-heals this**: before starting a DeepSeek build it checks that `model_dir` exists, and if not it locates the real folder by the `file 0` filename under `models/LLM/DeepSeek/`, rewrites that one line and saves the original as `ds4.txt.bak_modeldir`. No manual editing needed after extraction.

**中文**：`ds4.txt` 最后一行是 `model_dir <绝对路径>`，指向该档的权重目录（两份 1214 pack → `…\DeepSeek\dsv41-1214\UD-IQ2_XXS`）。`tensors.txt` 里所有路径都相对它解析，所以盘符不同整包就废。**插件已自愈**：启动 DeepSeek 档前先检查 `model_dir` 是否存在，不存在就按 `tensors.txt` 的 `file 0` 文件名在 `models/LLM/DeepSeek/` 下递归找出真实目录，只改这一行，原件留 `ds4.txt.bak_modeldir`。解压后无需手改。

### D. Disk budget / 体积预算

| 项 | 大小 |
|---|---|
| 1214 权重（`dsv41-1214`） | 265.3 GB |
| 2 份 pack | 18.6 MB |
| **合计（1214 四档全开）** | **约 265.3 GB** |

权重**不要放 C 盘**（`…\ComfyUI\models\LLM` 若是 junction 指到 G/D 盘则按真实盘算）。

### E. Muse-Glimmer 1.5 30B → `ComfyUI/models/LLM/glimmer/`

**English / 中文**：三件套（主模型 GGUF + mmproj 视觉 + DFlash-2 草稿），Apache-2.0，默认构建 `GSQ-RCO-IQ3_S`：

| 文件 | 大小 | SHA256 | 角色 |
|---|---|---|---|
| `Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_S.gguf` | 13,442,362,880 B（12.52 GiB） | `646f88d3fc5837a5d1c2a5e698c26669c800ca3a693ad069301708849ea984a5` | 主模型 |
| `mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf` | 2,055,298,080 B | `8934867026bc5c3a34ae42a2fc56b122c30c4e3e8c6724c3ec5ab598371dc107` | 视觉投影（mmproj） |
| `dflash-Muse-Glimmer-1.5-30B-Q4_K.gguf` | 1,645,665,280 B | `c3e5501f312c505bd77debe4094e45a192aa7b06ec0d7e3a7a3ce0492b15d076` | DFlash-2 投机解码草稿 |

- **来源 / Source**：hf-mirror 镜像 `ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF`，pinned revision `50d3ef7c9a9df569ab7ada95cb9bd816bb9279e1`。
- **引擎包 / Engine package**：GitHub release `Niko1221/Strata` v0.2.42 的 `strata-glimmer-0.1.94-windows-x86_64-cuda-cuda13.tar.gz`；`engines/` 与模型权重均在 `.gitignore` 内，不进版本库，换机需重新落地。

**Download / 下载**：权重与 pack 打包上传中，链接发布后补在此处。
`Weights & packs archive — link to be added once uploaded.`

---

## Installation / 安装步骤

### Step 1: Download the full model package / 下载完整模型包

**English**: Go to the download page and get the full model package from Quark Pan (夸克网盘):

**Download link / 下载链接**: https://pan.quark.cn/s/f6d2bbdaaa18

The package is **all-in-one**: it includes the model weights, pre-converted runtime data, AND the Strata engine binary — no separate downloads needed.

**中文**: 前往夸克网盘下载完整的模型包：

**下载链接**: https://pan.quark.cn/s/f6d2bbdaaa18

这个包是**一体化的**：包含模型权重、预转换的运行时数据，**以及 Strata 引擎二进制文件**——不需要额外下载。

---

### Step 2: Extract the model package / 解压模型包

**English**: Extract the downloaded ZIP into your ComfyUI models directory:

```
ComfyUI/models/LLM/Qwen3.8-Flash-Next/
```

Final directory layout after extraction:

```
ComfyUI/models/LLM/Qwen3.8-Flash-Next/
├── Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf   (~14 GB)
├── Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf   (~10 GB)
├── mmproj-Qwen3.8-Flash-Next-BF16.gguf                    (~1.5 GB, vision)
├── mtp-q2_0.gguf                                          (~2 GB, spec decoding)
├── engine/                                                (Strata engine binary, ~200 MB)
│   ├── strata.exe
│   ├── strata-vision.exe
│   └── BUILD.json
├── rt/                                                    (expert cache, ~1 GB)
└── Strata-data/                                           (pre-converted runtime, ~6 GB)
    ├── packs/q2_0/                                       (packed experts + tokenizer)
    └── mtp/rt/                                           (MTP tensors)
```

Total download: **~26 GB** (includes vision support + engine binary).

**中文**: 把下载的 ZIP 解压到 ComfyUI 的模型目录：

```
ComfyUI/models/LLM/Qwen3.8-Flash-Next/
```

解压后的目录结构：

```
ComfyUI/models/LLM/Qwen3.8-Flash-Next/
├── Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf   (~14 GB)
├── Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf   (~10 GB)
├── mmproj-Qwen3.8-Flash-Next-BF16.gguf                    (~1.5 GB, 视觉模型)
├── mtp-q2_0.gguf                                          (~2 GB, 投机解码)
├── rt/                                                    (专家缓存, ~1 GB)
└── Strata-data/                                           (预转换运行时, ~6 GB)
    ├── engine/                                            (Strata 引擎二进制, ~200 MB)
    │   ├── strata.exe
    │   ├── strata-vision.exe
    │   └── BUILD.json
    ├── packs/q2_0/                                       (打包专家 + 分词器)
    └── mtp/rt/                                           (MTP 张量)
```

总下载量：**约 26 GB**（包含视觉支持 + 引擎二进制）。

> **You do NOT need to run setup.py.** The `Strata-data/` folder is pre-converted and includes the engine — just extract it alongside the GGUFs. This saves you 30+ minutes of conversion and download time.
>
> **你不需要运行 setup.py。** `Strata-data/` 目录已经预转换好，并且包含引擎文件——只要把它和 GGUF 文件放在一起就行。这能帮你节省 30 分钟以上的转换和下载时间。

---

### Step 3: Install the plugin / 安装插件

**English**: Install this plugin via ComfyUI Manager, or clone the repo into `custom_nodes/`:

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/xm6018924/BSAI-LLM-Strata.git
```

**中文**: 通过 ComfyUI Manager 安装本插件，或者直接 clone 到 `custom_nodes/` 目录：

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/xm6018924/BSAI-LLM-Strata.git
```

> **Note / 注意**: You do NOT need `--recursive`. The engine is already in your model package.
>
> **注意**: 你不需要加 `--recursive` 参数。引擎已经在你的模型包里了。

---

### Step 4: Restart ComfyUI / 重启 ComfyUI

**English**: That's it! Just restart ComfyUI. The plugin will automatically:

1. **Detect the model directory** at `models/LLM/Qwen3.8-Flash-Next/`
2. **Copy the engine binary** from `Strata-data/engine/` to the plugin's `Strata/engine/` directory
3. **Auto-detect the available quant** (Q2_0, IQ2_XS, etc.)
4. **Generate the config file** (`strata-<quant>.json`) with correct absolute paths
5. **Generate the launch script** (`run-<quant>.bat`)

You'll see this in the console:

```
[BSAI-LLM-Strata] Strata engine found: .../Strata
[BSAI-LLM-Strata] 使用系统 Python: C:\...\Python312\python.exe
[BSAI-LLM-Strata] 检测到模型目录下的引擎文件: .../engine
[BSAI-LLM-Strata] 引擎文件已复制到插件目录: .../Strata/engine
[BSAI-LLM-Strata] 检测到已有的量化模型: Q2_0
[BSAI-LLM-Strata] 配置文件生成完成。
[BSAI-LLM-Strata] 启动脚本已生成: run-q2_0.bat
[BSAI-LLM-Strata] Strata engine fully installed. Ready to use.
```

**中文**: 就这么简单！重启 ComfyUI 就行。插件会自动：

1. **检测模型目录** `models/LLM/Qwen3.8-Flash-Next/`
2. **从 `Strata-data/engine/` 复制引擎二进制**到插件的 `Strata/engine/` 目录
3. **自动检测可用的量化版本**（Q2_0、IQ2_XS 等）
4. **生成配置文件**（`strata-<quant>.json`），所有路径自动适配
5. **生成启动脚本**（`run-<quant>.bat`）

你会在控制台看到：

```
[BSAI-LLM-Strata] Strata engine found: .../Strata
[BSAI-LLM-Strata] 使用系统 Python: C:\...\Python312\python.exe
[BSAI-LLM-Strata] 检测到模型目录下的引擎文件: .../engine
[BSAI-LLM-Strata] 引擎文件已复制到插件目录: .../Strata/engine
[BSAI-LLM-Strata] 检测到已有的量化模型: Q2_0
[BSAI-LLM-Strata] 配置文件生成完成。
[BSAI-LLM-Strata] 启动脚本已生成: run-q2_0.bat
[BSAI-LLM-Strata] Strata engine fully installed. Ready to use.
```

> **Total first-time setup: ~30 seconds** (just copying the engine file + generating configs).
>
> **首次安装总耗时：约 30 秒**（只是复制引擎文件 + 生成配置）。

---

### Step 4.5: Apply BSAI custom patches / 应用 BSAI 定制补丁（可选但推荐）

**English**: This plugin ships BSAI's local customizations for the Strata engine in `bsai-patches/`.
These are the exact files that give you the **model manager** (`bsai_model_manager.py`), the
**DuckDuckGo web-search MCP** (`tools/ddg_websearch_mcp.py`) and the **BSAI logo in the web UI**
(`serve/web/bsai-logo.png`). After the engine is copied into `Strata/`, overwrite the upstream
files with the patches (filename maps to the path inside `Strata/`):

```
bsai-patches/serve-bsai-model-manager.py       -> Strata/bsai_model_manager.py
bsai-patches/Strata-requirements.txt           -> Strata/requirements.txt
bsai-patches/Strata-setup.py                   -> Strata/setup.py
bsai-patches/Strata-tools-ddg_websearch_mcp.py -> Strata/tools/ddg_websearch_mcp.py
bsai-patches/serve-server.py                   -> Strata/serve/server.py
bsai-patches/serve-web-app.js                  -> Strata/serve/web/app.js
bsai-patches/serve-web-index.html              -> Strata/serve/web/index.html
bsai-patches/serve-web-bsai-logo.png           -> Strata/serve/web/bsai-logo.png
```

These patches are synced to upstream **v0.2.7** (engine 0.1.52), so a fresh `git clone` of
[Niko1221/Strata](https://github.com/Niko1221/Strata) + these 8 files gives exactly the version
this repo runs. 补丁已同步到上游 **v0.2.7**（引擎 0.1.52）：全新克隆上游后覆盖上表 8 个文件即可得到与本仓库一致的版本。

**中文**: 本插件在 `bsai-patches/` 目录随附 BSAI 对 Strata 引擎的本地定制文件——包含**模型管理器**
（`bsai_model_manager.py`）、**DuckDuckGo 联网搜索 MCP**（`tools/ddg_websearch_mcp.py`）和
**Web UI 中的 BSAI logo**（`serve/web/bsai-logo.png`）。引擎复制到 `Strata/` 后，把补丁覆盖到
上游同名文件即可（文件名对应 `Strata/` 内的路径，见上表）。

> The Strata runtime itself (upstream source + engine binary) is fetched from
> [github.com/Niko1221/Strata](https://github.com/Niko1221/Strata) / your model package —
> it is **not** bundled as a git submodule.
>
> **注意**：Strata 运行时本身（上游源码 + 引擎二进制）来自
> [github.com/Niko1221/Strata](https://github.com/Niko1221/Strata) 或你的模型包，**不作为 git 子模块捆绑**。

---

### Step 5: Start using Strata / 开始使用 Strata

**English**: There's no need to manually start Strata. Just use any BSAI node that supports Strata backend:

1. In any BSAI node that supports Strata backend, select **"BSAI Strata"** from the backend dropdown.
2. Execute the node — it will automatically:
   - Probe `http://127.0.0.1:8080/v1/models`
   - If down, launch `run-q2_0.bat` in a detached console
   - Poll health every 3 seconds until the model is ready (max 4 minutes)
   - Send your API request

Console output looks like:

```
[BSAI-LLM-Strata] 后端未运行，自动启动 Strata…
[BSAI-LLM-Strata] 后端已就绪: ['qwen3.8-flash-next-q2_0']
[BSAI_Qwen_Prompt_Enhancer] Strata 后端就绪: started_and_ready
```

**中文**: 你不需要手动启动 Strata。只要使用任何支持 Strata 后端的 BSAI 节点就行：

1. 在任何支持 Strata 后端的 BSAI 节点里，从后端下拉菜单选择 **"BSAI Strata"**。
2. 执行节点——它会自动：
   - 探测 `http://127.0.0.1:8080/v1/models`
   - 如果没运行，在单独的控制台窗口启动 `run-q2_0.bat`
   - 每 3 秒检查一次健康状态，直到模型就绪（最多等 4 分钟）
   - 发送 API 请求

控制台输出示例：

```
[BSAI-LLM-Strata] 后端未运行，自动启动 Strata…
[BSAI-LLM-Strata] 后端已就绪: ['qwen3.8-flash-next-q2_0']
[BSAI_Qwen_Prompt_Enhancer] Strata 后端就绪: started_and_ready
```

---

## Launchers & Portability / 启动器与可移植性

启动器一律以 `%~dp0` 为锚点，不认识盘符：`BSAI_Strata服务.bat`、`BSAI_Qwen4-Strata服务.bat`、`BSAI_Basalt服务.bat`、`BSAI_DeepSeek服务.bat`、`BSAI_glimmer服务.bat`、`BSAI_NInfer2.0服务.bat`、`BSAI-Python…-8181/8182/8183.bat`、`_run8181_debug.bat`、`BSAI-models链接一键修复.bat` 都是「本目录 + 相对子路径」。所以整包搬到 `D:\`、改目录名、复制给另一台机器都不影响启动逻辑。

**六个服务启动器还是自愈入口（2026-12-24 起，12-26 增 NInfer）**：它们实际都执行 `"%PY%" "bsai_model_manager.py" "<档位>"`（`IQ2_XS` / `qwen4s` / `glimmer` / `deepseek` / `basalt` / `ninfer`），所以自愈接在插件侧的 `Strata\bsai_model_manager.py::main()`，**启动器文件一个字不改**。映射与耗时：`IQ*`→主引擎、`qwen4s`→`q4_lite`、`glimmer`→`glimmer`、`deepseek`→`Strata\engine-dsv41`、`basalt`/`flint`→只补共用的 control、`ninfer`→NInfer 2.0 引擎（产物自带 vision/dflash2 决定档位）；本机已齐时 0.05–0.4 秒只读返回，缺件才联网。

`BSAI_NInfer2.0服务.bat` 额外一条：引擎自己没有网页（只有 OpenAI 接口），所以它**不开 8092，而是开 `http://127.0.0.1:8081/workbench`**；就绪判定走 `/api/ready?port=0`（管理器现问引擎实际端口，NInfer 从 8092 起扫），不是探测 8092 首页。8081 已在跑则只发 `/api/switch {"model":"ninfer"}`，不再起第二个管理器。文件本身纯 ASCII + CRLF + 无 BOM（`chcp` 也不改，交给调用它的控制台），实测冷启动约 70 s 到 ready。

**English**: The six service launchers are also self-heal entry points (since 2026-12-24, NInfer added 2026-12-26). They all run `"%PY%" "bsai_model_manager.py" "<tier>"`, so the hook lives in the plugin-side `Strata\bsai_model_manager.py::main()` and **the .bat files are untouched**. Mapping and cost: `IQ*`→main engine, `qwen4s`→`q4_lite`, `glimmer`→`glimmer`, `deepseek`→`Strata\engine-dsv41`, `basalt`/`flint`→shared control only, `ninfer`→NInfer 2.0 engine (the artifact's own components pick the launch tier); a machine that already fits returns read-only in 0.05–0.4 s, and only missing pieces are fetched.

`BSAI_NInfer2.0服务.bat` additionally opens `http://127.0.0.1:8081/workbench` instead of a port page, because the NInfer engine exposes only OpenAI endpoints and no web UI; readiness is polled through `/api/ready?port=0` (the manager asks the engine for its live port, which starts at 8092). If 8081 is already up it only posts `/api/switch {"model":"ninfer"}` and never starts a second manager. The file is pure ASCII + CRLF + no BOM and leaves the console code page alone; measured cold start ≈ 70 s to ready.

版本号相关有三处已经做成动态解析，不需要跟着改脚本：

- 运行时目录：先认 `BSAI-LLM-Strata\Strata\`，没有就按修改时间取最新的 `Strata-<ver>\`（该目录里得有 `bsai_model_manager.py`）。
- Control 选择：`strata_manager.StrataQ4Manager.find_control()` 扫描所有带 `serve/server.py` 的目录，挑认得 q4s 的那些，再**按版本号取最高**（以前是 `sorted()` 字典序，`Strata` 会排在 `Strata-0.1.78` 前面而抢位）。
- q4_lite 引擎：`find_engine()` 用 `os.walk` 找任意深度的 `strata-q4-lite.exe`，按同目录 `engine-component.json` 的版本号取最高。**0.2.32 起这条路已经没人走了**：NVIDIA 包里的程序叫 `strata.exe`，Qwen4 走 `strata-q4-run-<port>.json` 里显式写的 exe（或 `component:` 引用），`_reuse_main_cfg()` 优先沿用，只有它返回 None 时才回到 `build_config()` + `find_engine()` 的老路。

真正跟盘符绑定的只有模型层：`ComfyUI\models\*` 是 124 个指向 `G:\BSAI-ComfyUI-intel-XPU-GPU-NPU-aki\ComfyUI\models\...` 的 junction（绝对路径），`models\LLM` 也是 junction。**换盘或换库路径后必须重跑一次 `BSAI-models链接一键修复.bat`**，否则 ComfyUI 能起来但看不到模型。脚本解析顺序是 `BSAI_MODELS_LIB` → `BSAI-Models-LibRoot.txt` → 默认 `G:\…\models` → 全盘扫描；扫描会跳过包内自己的 `models`，避免把 junction 指向自身。`strata-q4-run-8086.json` 里的绝对路径每次切换都会重建，属于自愈项。

嵌入 Python 也搬得动：`python\python313._pth` 里只有 `../ComfyUI`、`python313.zip`、`.` 三个相对项，`site-packages` 下没有写绝对路径的 `.pth`。

---

## Quick Start / 快速开始

After installation, you don't need to manually start Strata anymore. Just select "BSAI Strata" as the backend in any BSAI node, and it will handle the rest.

安装完成后，你不需要手动启动 Strata。只要在任何 BSAI 节点里选择 "BSAI Strata" 作为后端，剩下的它都会自动处理。

---

## Built-in Nodes / 内置节点

| Node | What it does |
|---|---|
| **BSAI LLM Call** | Plain chat completion — send a prompt, get a text response. Use for any LLM task. |
| **BSAI LLM Vision Describe** | Image → text description. Upload an image, get a detailed caption (uses mmproj vision projector). |
| **BSAI LLM Prompt Enhance** | Rough prompt → cinematic prompt. Type "a girl walking in the rain", get a full cinematic prompt ready for H3 / Wan / SVD video generation. |

---

## Video & Audio Analysis / 视频与音频分析

**English**: The workbench sends each attachment the way the *loaded engine* can actually read it. Capabilities are re-read from `GET /v1/models` (`architecture.input_modalities`) and `GET /health` every time you attach something, so switching models no longer leaves the page stuck on "text only".

| Attachment | Basalt (8087, `text,image,video`) | Engines without a video/vision modality |
|---|---|---|
| Picture | `image_url` with a data URL, read by the vision tower (CPU sidecar by default) | preview only, plus a note that it was not delivered |
| Video | **native** `video_url`: the engine decodes with FFmpeg and samples 2 fps (4–768 frames, `max_frames`/`fps` per part), so motion and order are understood | browser extracts 3 keyframes (25/50/75 %) and sends them as images |
| Audio | **local ASR** turns speech into text (`POST 127.0.0.1:8081/api/transcribe`), the waveform image goes along for timbre/mood | same — audio has no native channel in any Basalt pack |

Native video needs FFmpeg **shared libraries** (`avformat-63.dll`, `avcodec-63.dll`, `avutil-61.dll`, `swresample-7.dll`, `swscale-10.dll`) beside `basalt.exe`. The manager copies them from any older `engines/basalt-*/bin` at startup; without them the engine answers `this server cannot read video: no FFmpeg libraries found`.

**Context budget for video.** A video is read as image tokens, so an 8192-token context cannot hold any clip: the engine's own video budget is 8192 image tokens, leaving nothing to answer, and the request is refused with `request exceeds the context window: prompt (N tokens) leaves no room to answer in the context (M)`. Basalt therefore starts at **16384** tokens (`BSAI_BASALT_CTX`, auto-halved if the KV pool does not fit), the config caps one video at 55 % of that (`engine.video-max-tokens`), and the page sizes `max_frames` from the context (≈ `ctx×0.25/140`, 4–64 frames). If a request is still refused, `send()` in `app.js` halves the frames and shortens the answer once more before giving up (`fitToContext`).

Audio ASR runs on CPU with FunASR `paraformer-zh` + `fsmn-vad` + `ct-punc` (`bsai_asr_worker.py`), model cache on `G:\BSAI\ModelCache\modelscope` (`BSAI_MODELSCOPE_CACHE`). First call loads the model (~25 s), then ~0.4 s for a 8 s clip; if FunASR fails the manager falls back to `whisper/large-v3-turbo`. Music and ambience are described from the waveform by the vision model — no engine here "listens" to raw audio.

**中文**：工作台现在按"当前引擎真正能吃的能力"投递附件：每次挂附件都会重新读 `GET /v1/models` 的 `input_modalities` 和 `GET /health`，切模型后不会再卡在"纯文本模型"的旧状态。

| 附件 | Basalt（8087，`text,image,video`） | 没有视频/视觉模态的引擎 |
|---|---|---|
| 图片 | `image_url`（data URL），视觉塔读取（默认 CPU 侧车） | 只在页面预览，并明确提示"未送达模型" |
| 视频 | **原生** `video_url`：引擎用 FFmpeg 解码，按 2 fps 采样（4–768 帧），能理解动作与先后顺序 | 浏览器抽 3 帧（25/50/75%）当图片发送 |
| 音频 | **本地 ASR** 把语音转成文字（`POST 127.0.0.1:8081/api/transcribe`），波形图一并给模型看音色/情绪 | 同上——所有 Basalt 包都没有 audio 输入模态 |

原生视频要求 `basalt.exe` 同级目录有 FFmpeg 共享库（`avformat-63.dll`、`avcodec-63.dll`、`avutil-61.dll`、`swresample-7.dll`、`swscale-10.dll`）。管理器启动时会从其它 `engines/basalt-*/bin` 自动补齐；缺库时引擎会回 `this server cannot read video: no FFmpeg libraries found`。

**视频的上下文预算**：视频按 image token 计费，8192 上下文装不下任何片段——引擎默认视频预算就是 8192 image token，一帧都不剩给回答，服务端直接拒绝：`request exceeds the context window: prompt (N tokens) leaves no room to answer in the context (M)`。所以 Basalt 现在默认以 **16384** 启动（`BSAI_BASALT_CTX`，KV 池不够会自动减半），配置里把单条视频封顶在 55% 上下文（`engine.video-max-tokens`），页面按上下文算 `max_frames`（≈ `ctx×0.25/140`，4–64 帧）。万一还是超，`app.js` 的 `fitToContext()` 会把帧数减半、回答长度再压一档后重试，不会只丢一行红字给用户。

音频转写走 CPU 上的 FunASR `paraformer-zh` + `fsmn-vad` + `ct-punc`（`bsai_asr_worker.py`），模型缓存固定在 `G:\BSAI\ModelCache\modelscope`（`BSAI_MODELSCOPE_CACHE`）。首次调用约 25 s 加载模型，之后 8 s 音频约 0.4 s；FunASR 失败时回退 `whisper/large-v3-turbo`。音乐/环境声只能靠波形图由视觉模型描述，任何引擎都不会"直接听"原始音频。

**纯音乐不再白等 whisper**：VAD 一帧人声都框不到的音频（纯音乐、音效、伴奏）现在直接返回 `ok:true, text:""` + `note:"no speech detected"`，页面把它标成"纯音乐/音效，按波形分析"，不会再为一段 BGM 跑一次 40 s 的 whisper。

**Qwen4 Strata 档（8086）的视觉上报**：引擎自己吃图（0.2.32 前是 `--vision Qwen4-35B-A3B-Vision.strata`，主引擎形态是 `--vision` + `vision.exe` + `vision\mmproj-*.gguf`），但 Strata 服务层的 `/health`、`/v1/models` 只按配置里的侧车编码器判断，于是长期报 `"images": false`，页面据此把图片和波形图拦在浏览器里。管理器启动时会给 `serve/server.py` 打一个幂等补丁（`svc.native_vision` 由 run config 的 `--vision` 参数置位，`has_vision()` / `input_modalities` / `/health` 都认它），升级覆盖后自动重打；补丁同时覆盖 `Strata-0.1.82` 这类版本目录，不只 `Strata/`。该档不支持 `video_url`（发过去会被静默丢弃，`prompt_tokens` 只剩几十），所以视频照旧走浏览器抽关键帧当图片，协议里也不会谎报 `video`。

---

## Integration with BSAI Ecosystem / 与 BSAI 全家桶的联动

This plugin is the **central LLM backend** for the entire BSAI ComfyUI plugin suite. Any BSAI node that offers a "Strata" backend option will automatically discover, start, and call this service.

### Nodes with built-in Strata support / 已内置 Strata 选项的节点

| Plugin / 插件 | Node / 节点 | How to select / 如何选择 |
|---|---|---|
| **BSAI-Qwen-Prompt-Enhancer** | `BSAI_Qwen_Prompt_Enhancer` | Backend dropdown → `BSAI Strata` |
| **BSAI-NPU-Service** | `BSAINPU_LLMGenerate` | Backend combo → `BSAI Strata HTTP` |
| **BSAI-ComfyUI-Sol-H3** | `PromptProvider` | `provider_mode = bsai_strata` |
| **BSAI-MiniMAX-H3-Prompt** | `H3 ModelLoader` | `model_family = BSAI Strata` |
| **BSAI_ComfyUI_Nodes** | `BSAI_QwenModelLoader`, `BSAI_MultiImageVideoReverse` | Backend combo → `BSAI Strata HTTP` |

---

## Nemotron Engine / Nemotron 引擎（新增）

本插件新增 **NemotronManager**：以 llama.cpp 为引擎，在 `127.0.0.1:8085` 提供
OpenAI 兼容 API，与 Strata / NInfer 并列，供所有 BSAI 插件选择。

- **引擎**: llama.cpp (已随插件部署，CUDA 13.4 版，另附 Vulkan 备用版于 `Nemotron/llama.cpp/vulkan/`)
- **模型**: 用户自行下载到 `ComfyUI/models/LLM/Nemotron/`：
  - 主模型：`NVIDIA-Nemotron-3.5-Bolt-74B-A9B-24GB.gguf`
  - 视觉投影：`mmproj-NVIDIA-Nemotron-3.5-Bolt-74B-A9B-24GB.gguf`
- **端口**: `8085`（避开 Strata 8080 / NInfer 8081）
- **自动启动**: 任一 BSAI 节点选择 `BSAI Nemotron` 后端时，`NemotronManager.ensure_running()` 会自动启动 llama-server 并等待就绪

### 已同步 Nemotron 引擎选项的 BSAI 插件

| Plugin / 插件 | 选项名称 |
|---|---|
| **BSAI-LLM-Strata** (内置) | `BSAI_LLM_Call` / `BSAI_LLM_VisionDescribe` / `BSAI_LLM_PromptEnhance` → engine = `BSAI Nemotron (llama.cpp @8085)` |
| **BSAI-Qwen-Prompt-Enhancer** | Backend = `BSAI Nemotron (llama.cpp @8085)` |
| **BSAI-NPU-Service** | Backend = `BSAI Nemotron (llama.cpp @8085)` |
| **BSAI-MiniMAX-H3-Prompt** | Backend = `BSAI Nemotron (llama.cpp @8085)`（H3 ModelLoader 与直接模式自动回退链均已加入） |
| **BSAI_ComfyUI_Nodes** | `BSAI_QwenModelLoader` / `BSAI_MultiImageVideoReverse` → `BSAI Nemotron HTTP (llama.cpp @127.0.0.1:8085)` |
| **BSAI-ComfyUI-Sol-H3** | `PromptProvider` → `provider_mode = bsai_nemotron` |
| **BSAI-FLUX3-ComfyUI** | `BSAI_FLUX3_PromptEnhancer` → engine = `nemotron`（auto 模式也会按 Strata→Nemotron→规则 顺序回退） |

### 手动启动（可选）

双击项目根目录 `启动BSAI_Nemotron服务.bat`，或由节点自动启动。

---

## Muse-Glimmer 1.5 Engine / Muse-Glimmer 1.5 引擎（新增）

管理器新增 **Glimmer** 档位：以 `strata-glimmer` 引擎在 `127.0.0.1:8089` 提供 OpenAI 兼容 API，与 Strata / NInfer / Nemotron / Basalt 并列，供所有 BSAI 插件选择。

- **引擎**: `strata-glimmer` **0.1.94**（Windows x64 / CUDA13，架构 sm_75/80/86/89/90/120/compute_120，最低驱动 580.65；随插件落在 `engines\shapes\glimmer\engine\0.1.94-windows-x86_64-cuda-cuda13\`）
- **模型**: 放到 `ComfyUI/models/LLM/glimmer/`，三件套（主模型 GGUF + mmproj 视觉侧车 + DFlash-2 草稿侧车）：

| 文件 | 大小 / 体积 | 说明 |
|---|---|---|
| `Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_S.gguf` | 13,442,362,880 B / 12.52 GiB | 默认主模型构建 |
| `mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf` | 2,055,298,080 B | 视觉投影（mmproj） |
| `dflash-Muse-Glimmer-1.5-30B-Q4_K.gguf` | 1,645,665,280 B | DFlash-2 投机解码草稿 |

- **端口**: `8089`（8085 已归 Nemotron；其余避让见端口布局表）
- **构建**: 识别 12 个主模型构建（IQ2_XS / IQ2_S / IQ3_XXS / IQ3_S / NVFP4 / UD-Q4_K_XL / UD-IQ4_XS / UD-Q5_K_XL / UD-Q6_K_XL / Q8_0 / BF16 / INT4-Q4_K），默认 `GSQ-RCO-IQ3_S`；缺侧车时工作台单独上报 `has_mmproj` / `has_dflash`
- **上下文**: 默认 131,072，最大 1,048,576；Apache-2.0
- **自动启动**: 工作台在「Current model」切到 `glimmer`（`/api/switch` 键 `glimmer`）时，先停掉其它常驻引擎，缺失则由 `setup.py --family glimmer` 生成 `strata-glimmer-<build>.json`，再经 control `serve/server.py --engine strata --config … --port 8089` 拉起，最长等待 30 分钟就绪。

**English**: the manager adds a **Glimmer** tier served by the `strata-glimmer` engine at `127.0.0.1:8089` (OpenAI-compatible), alongside Strata / NInfer / Nemotron / Basalt.

- **Engine**: `strata-glimmer` **0.1.94** (Windows x64 / CUDA13, archs sm_75/80/86/89/90/120/compute_120, min driver 580.65; shipped under `engines\shapes\glimmer\engine\0.1.94-windows-x86_64-cuda-cuda13\`)
- **Model**: drop into `ComfyUI/models/LLM/glimmer/` — main GGUF + mmproj vision sidecar + DFlash-2 draft sidecar (see table above).
- **Port**: `8089` (8085 is Nemotron).
- **Builds**: 12 recognized main builds, default `GSQ-RCO-IQ3_S`; missing sidecars are reported separately via `has_mmproj` / `has_dflash`. Default context 131,072, max 1,048,576; Apache-2.0.
- **Auto-start**: switching to `glimmer` in the workbench (`/api/switch` key `glimmer`) stops resident engines, generates/rebinds `strata-glimmer-<build>.json` via `setup.py --family glimmer` if missing, then launches through control `serve/server.py --engine strata --config … --port 8089`, waiting up to 30 minutes for readiness.

### 已同步 Glimmer 引擎选项的 BSAI 插件

| Plugin / 插件 | 选项 / 登记 |
|---|---|
| **BSAI-MiniMAX-H3-Prompt** | `glimmer` 目录登记为引擎专属：本地 llama.cpp 误选该目录下的 GGUF 会被引导回 Strata 管理器切档（不走 C++ 层直载） |
| **BSAI-ComfyUI-Magi-2** | LLM 预设新增 `Muse-Glimmer (8089)` → `http://127.0.0.1:8089/v1` |

---

## API Contract / API 契约

All BSAI nodes call this endpoint. You can also call it from any OpenAI-compatible client (ChatBox, NextChat, WorkBuddy, etc.):

### OpenAI format / OpenAI 格式
```
Base URL: http://127.0.0.1:8080/v1
```

### Anthropic format / Anthropic 格式
```
Base URL: http://127.0.0.1:8080
```

---

### Example request / 请求示例：

```
POST http://127.0.0.1:8080/v1/chat/completions
Authorization: Bearer strata
Content-Type: application/json

{
  "model": "qwen3.8-flash-next-q2_0",
  "messages": [
    {"role": "user", "content": "Hello, introduce yourself."}
  ],
  "temperature": 0.7,
  "max_tokens": 1024,
  "stream": false
}
```

Model name: `qwen3.8-flash-next-q2_0`. API key can be anything (we use `strata` by default).

> **Note / 注意**: The context window is 65536 tokens by default. `fit_max_tokens: true` is enabled, so the server will automatically adjust output length to fit within the context window.

### DeepSeek-V4.1-Flash / DeepSeek 模型

```
Base URL:   http://127.0.0.1:8083/v1          (OpenAI format)
Model:      deepseek-v4.1-flash
Anthropic:  http://127.0.0.1:8083/v1/messages
```

Same request body as above; only the port and the model name differ.
请求体与上面完全一致，只是端口改为 8083、模型名改为 `deepseek-v4.1-flash`。

> **Note / 注意**: The generated DeepSeek config starts with `--max-context 8192`; raise it in `Strata/strata-deepseek-*.json` if your RAM and disk can take a longer context. 生成的 DeepSeek 配置默认 `--max-context 8192`；内存与磁盘允许时可自行调高。

---

## Web Endpoints / 管理端点

When ComfyUI is running, these endpoints are available:

| Endpoint | Description / 说明 |
|---|---|
| `GET /bsai/strata/health` | Health check: `{ok, models, install_dir, run_scripts, endpoint}` |
| `GET /bsai/strata/start` | Spawn first `run-*.bat`; returns `{ok, pid}` |
| `GET /bsai/strata/start?script=run-q2_0.bat` | Spawn a specific quant |
| `GET /bsai/nemotron/health` | Nemotron health: `{ok, detail, engine, model, mmproj, endpoint}` |
| `GET /bsai/nemotron/start` | Auto-start Nemotron (llama.cpp) and wait until ready |
| `GET /bsai/nemotron/models` | Models served by the running Nemotron server |
| `GET /bsai/nemotron/stop` | Stop the running Nemotron server |

---

## Troubleshooting / 常见问题

### `server.py 能力补丁未生效（命中 4/8 处，版式可能已变）` / the 4/8 capability-patch warning

**原因 / Cause.** 角色映射（`tools/upstream_state.json`）指向了一个**空壳 control 目录**，
例如 `Strata-0.1.92/` 里只剩一个 82 B 的 `.gitignore`，没有 `serve/server.py`。管理器读映射时
发现目录不完整，只能回落到 `Strata/` 里的老源码 control；老源码的版式只对得上视觉上报补丁
8 个锚点里的 4 个，补丁器"全有或全无"地放弃写盘，于是留下这条告警——而结果是工作台把图片
拦成 text-only，用户看到"这一档没有视觉通道"。这不是补丁写错，也不是上游改版，是**本机
control 没装全**。

The role map in `tools/upstream_state.json` points at an empty control directory (only a
`.gitignore`, no `serve/server.py`). The manager falls back to the legacy source control in
`Strata/`, whose layout matches only 4 of the 8 patch anchors; the patcher then aborts and the
workbench reports text-only. Nothing is wrong with the patch itself — the control is not installed.

**30 秒自查 / 30-second check (any machine, any drive):**

```bash
python tools/upstream_sync.py check      # 看「空壳 control 目录」和「角色指向不可用」
python tools/upstream_sync.py status     # 看每个角色现在指向哪个 control
```

**根治 / Fix (recommended, keeps working after you move the folder):**

```bash
python tools/upstream_sync.py apply --targets control   # 补装官方最新 control（~64 MB）
python tools/upstream_sync.py verify                    # 应出现「<control> 视觉上报补丁: 已打」
```

只补 control 就够了；如果 `check` 还报 `主引擎 → 0.1.91` / `本地主引擎:` 为空，说明主引擎包
也没落盘（主档 Q2_0/IQ2_XS/IQ3_XXS/IQ3_S 都依赖它），再补一次：

```bash
python tools/upstream_sync.py apply --targets engine    # 主引擎，体积大，按需
```

**已内置的自愈 / Built into v3.2+ (no manual step needed after a restart):**

- **换机自愈（2026-12-24 新增，最新）**：`bsai_env_bootstrap.py` 按本机平台/厂商/算力/驱动/显存/内存选唯一可跑变体、缺件补装、修 run config 的引擎绑定与显存参数/端口；ComfyUI 启动 8 秒后后台跑一次，**五个服务启动器双击也跑同一套**（接线在 `Strata\bsai_model_manager.py`，`.bat` 不改）。全新机器连 `Strata\` 都没有时，`ensure_manager()` 从 `bsai-patches/serve-bsai-model-manager.py` 还原入口。详见上方「Latest release」与「换机到底能自动到哪一步」。
- **English**: cross-machine heal added 2026-12-24 — `bsai_env_bootstrap.py` picks the only variant that fits the local platform/vendor/compute/driver/VRAM/RAM, installs what is missing, and repairs engine bindings, VRAM arguments and ports; it runs 8 s after ComfyUI starts and also runs behind all five service launchers (hook in `Strata\bsai_model_manager.py`, `.bat` files untouched), with `ensure_manager()` restoring the entry point from the tracked patch copy when `Strata\` is absent.
- 运行期选 control 先判可用性（必须有 `serve/server.py`），映射指到空壳时**改用最新的完整
  control**，不再静默回落老源码；
- 补丁器区分「在用 control」（必须报警，列出未匹配锚点 + 下一步命令）与「历史副本」（一句
  note 跳过），所以换代后启动横幅不再刷看不懂的 4/8；
- **主引擎 exe 绑定开机自愈**：run config 里的 `exe` **指向不存在的路径，或指向的引擎比现成的
  最新引擎更旧**时（上一台机的绝对路径、已被淘汰的旧 `engine\strata.exe`），管理器启动时自动
  改成最新引擎的相对路径 `..\engines\engine\<ver>-windows-x86_64-cuda-cuda13\strata.exe`，
  原文件留 `.bak_before_engine_bind` 备份。所以**把 `0.1.94-windows-x86_64-cuda-cuda13` 整个
  目录拷进 `custom_nodes/BSAI-LLM-Strata/engines/engine/`，然后双击启动脚本就够了**：启动横幅会
  打印 `引擎绑定已自愈（统一到最新引擎 0.1.94）`，不用再跑 bind。每次切换模型前也会再自愈一次
  （引擎包是启动后才拷进来的同样生效）；版本号从 `BUILD.json` / `engine-component.json` 读，
  读不到再退回目录名。
- `check` 会直接点名空壳目录，`prune` 顺手清 `Strata-<版本>` 空壳（严格排除 `Strata-data`、
  `*_backup`）。

**Only the engine folder is ported? / 只搬引擎目录也行：** copy the whole
`engines/engine/0.1.94-windows-x86_64-cuda-cuda13/` folder (548 MB, 8 files: `strata.exe`,
`strata-vision.exe`, `cublas64_13.dll`, `cublasLt64_13.dll`, `BUILD.json`,
`engine-component.json`, `licenses/`) into `custom_nodes/BSAI-LLM-Strata/engines/engine/`, then
just start the launcher — the manager rebinds every stale `exe` automatically and prints
`引擎绑定已自愈: strata-*.json → ..\engines\engine\...`. The folder name must stay exactly as is
(the run configs and `verify` resolve the engine by that name).


**换机搬迁时最省事的顺序 / Cleanest order when moving to a new machine:** 装上整合包 Python 与
插件 → 启动一次 ComfyUI（或 `python bsai_env_bootstrap.py apply`），让它按本机显卡把 control 与引擎
自动落地 → `verify` 全绿 → 再启动管理器。手动等效命令是 `apply --targets control`（必要时加
`engine shapes`）。跳过这一步就会出现 4/8 告警：`Strata-*` 目录被 `.gitignore` 排除，`git clone` 只带回
代码，control bundle 必须由同步器下载。

### 双击启动器报 `Manager not found` / `git pull` 之后插件没变化

**中文**：

- `Manager not found` = 这台机器上连 `Strata\bsai_model_manager.py` 都没有（`Strata\` 在 `.gitignore` 里，clone 不带来）。先让 ComfyUI 启动一次（或 `python bsai_env_bootstrap.py apply`），`ensure_manager()` 会从跟踪的 `bsai-patches/serve-bsai-model-manager.py` 还原入口，之后五个 `.bat` 就能各自双击。
- `git pull` 显示 up-to-date、插件却还是旧版 = 这个目录**不是 git 仓库**，git 落到了上层 `ComfyUI\.git`。`Test-Path .git` 一查便知；按「换机全流程 Step 2」的三行命令原地 git 化后再拉。

**English**:

- `Manager not found` means the machine lacks even `Strata\bsai_model_manager.py` (the folder is gitignored, so a clone does not bring it). Start ComfyUI once (or run `python bsai_env_bootstrap.py apply`); `ensure_manager()` restores the entry point from the tracked `bsai-patches/serve-bsai-model-manager.py`, and the five `.bat`s work standalone afterwards.
- `git pull` reports up-to-date while the plugin stays old means the directory is **not** a git repo and git resolved to the parent `ComfyUI\.git`. Check with `Test-Path .git`; git-init in place per “Cross-machine setup Step 2”, then pull.

### "Model directory not found"

Make sure you extracted the model package into `ComfyUI/models/LLM/Qwen3.8-Flash-Next/`. The plugin looks for this exact path.

### "Engine binary not found"

Make sure the `engine/` folder exists in your model directory (`models/LLM/Qwen3.8-Flash-Next/engine/`). It should contain `strata.exe` and `strata-vision.exe`. If not, re-download the full model package from the network drive.

### Basalt refuses pictures or videos / Basalt 拒收图片或视频

- `this server cannot read video: no FFmpeg libraries found` — the engine lacks the FFmpeg **DLLs** (an `ffmpeg.exe` on PATH is not enough). Copy `avformat-63.dll`, `avcodec-63.dll`, `avutil-61.dll`, `swresample-7.dll`, `swscale-10.dll` next to `basalt.exe`, then restart Basalt. The manager does this automatically from another `engines/basalt-*/bin` if one still has them.
- The page says "text only" but `/health` returns `"images": true` — the page was loaded before the vision engine came up. Reload it; capabilities are re-read on every attachment now.
- `/v1/models` shows only `["text","image"]` — the engine was started without video (missing FFmpeg DLLs at launch). Restart the engine after fixing the DLLs.
- `request exceeds the context window: prompt (9767 tokens) leaves no room to answer in the context (8192)` — the engine is running with too small a context for video. Start Basalt with `BSAI_BASALT_CTX=16384` (the default now) and keep `engine.video-max-tokens` below 60 % of it; the page already sizes `max_frames` and halves them on retry.

### Basalt 拒收图片或视频

- 报 `no FFmpeg libraries found`：缺的是 FFmpeg **动态库**，PATH 里有 `ffmpeg.exe` 不算。把 `avformat-63.dll`、`avcodec-63.dll`、`avutil-61.dll`、`swresample-7.dll`、`swscale-10.dll` 放到 `basalt.exe` 同级再重启引擎；管理器启动时也会自动从其它 `engines/basalt-*/bin` 补齐。
- 页面提示"纯文本模型"但 `/health` 已是 `"images": true`：页面在引擎就绪前就加载了，刷新即可；现在每次挂附件都会重读能力。
- `/v1/models` 只有 `["text","image"]`：启动时缺 FFmpeg 库，补库后重启引擎。
- 报 `request exceeds the context window: prompt (9767 tokens) leaves no room to answer in the context (8192)`：引擎上下文对视频太小。用 `BSAI_BASALT_CTX=16384` 启动（现在是默认值），并让 `engine.video-max-tokens` 不超过上下文的 60%；页面已会自动算 `max_frames`，超限时减半重试。

### ComfyUI window closes automatically after starting / ComfyUI 窗口启动后自动关闭

**Symptom / 症状**: After ComfyUI starts, the BSAI launcher window closes automatically, but a separate "Strata" window appears in the background.

**原因**: Strata 服务启动时会加载约 40 GB 模型到内存，占用大量系统资源。如果你的内存刚好不够（比如 64 GB 内存同时运行 ComfyUI + Strata），ComfyUI 可能会因为内存不足而崩溃退出。

**Solution / 解决方法**:

1. **Don't worry — Strata is still running.** Look for the separate "Strata" console window in your taskbar. It's loading the model (1-3 minutes on first run).

   **别慌——Strata 服务还在后台运行。** 在任务栏找到单独的 "Strata" 控制台窗口，它正在加载模型（首次需要 1-3 分钟）。

2. **Wait for Strata to finish loading.** You'll see `Strata listening on http://127.0.0.1:8080` in that window.

   **等 Strata 加载完成。** 窗口里会显示 `Strata listening on http://127.0.0.1:8080`。

3. **Then restart ComfyUI normally.** Now that Strata is already running (and loaded), ComfyUI won't need to start it again, and there won't be a memory spike.

   **然后正常重启 ComfyUI。** 现在 Strata 已经在运行（模型已加载），ComfyUI 启动时不会再触发内存峰值，就不会崩溃了。

### VRAM OOM

Use a smaller quant: `Q2_0` requires ~24 GB VRAM. If you have 16 GB, switch to `IQ2_XS` or run Strata on CPU only.

### `ModuleNotFoundError: No module named 'strata_control'` when setup.py runs / setup.py 报找不到 strata_control

**English**: This came from the embedded Python of the portable build: `python313._pth` replaces `sys.path` and drops the script's own directory, so `setup.py` could not import its sibling package. Fixed in v3.1.0 (`sys.path.insert(0, Strata root)` before the `strata_control` imports). Update the plugin and delete any stale `Strata/setup.py` copy.

**中文**: 这是整合包嵌入式 Python 的问题：`python313._pth` 会整体替换 `sys.path` 且不含脚本所在目录，导致 `setup.py` 找不到同级包。v3.1.0 已在导入 `strata_control` 之前显式加入 Strata 根目录。更新插件后删除残留的旧 `Strata/setup.py` 即可。

### setup.py stalls at "Step 3: Python packages" / setup.py 卡在安装 Python 包

**English**: pip is pulling wheels from `pypi.org`, which is slow or unreachable on some networks. Set a mirror before launching: `set PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/` (and the same for `PIP_EXTRA_INDEX_URL`).

**中文**: pip 正在从 `pypi.org` 拉取 wheel，部分网络下会超时。启动前设置镜像即可：`set PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/`（`PIP_EXTRA_INDEX_URL` 同样处理）。

---

## License

This plugin code is MIT. The bundled [Strata](https://github.com/Niko1221/Strata) engine and Qwen model weights follow their respective licenses.

---

## Changelog

### v3.1.0 (2026-11-02) — DeepSeek V4.1 Flash backend
- **English**: Added **DeepSeek-V4.1-Flash** (`deepseek41`) on the dedicated `strata-dsv41` 0.1.55 engine, port `8083`; vision enabled (`--vision on`); `BSAI_DeepSeek服务.bat` one-click launch and `/api/switch` model switching; config auto-generation through `setup.py --family deepseek41`; fixed `ModuleNotFoundError: strata_control` caused by the embedded Python `._pth` dropping the script directory from `sys.path`. Model weights: Quark Pan <https://pan.quark.cn/s/13ac9a33c6dc>.
- **中文**: 新增 **DeepSeek-V4.1-Flash**（`deepseek41`），使用独立的 `strata-dsv41` 0.1.55 引擎，端口 `8083`；视觉通道开启（`--vision on`）；`BSAI_DeepSeek服务.bat` 一键启动并支持 `/api/switch` 切模型；配置缺失时由 `setup.py --family deepseek41` 自动生成；修复嵌入式 Python `._pth` 不把脚本目录加入 `sys.path` 导致的 `ModuleNotFoundError: strata_control`。模型权重：夸克网盘 <https://pan.quark.cn/s/13ac9a33c6dc>。

### v3.0.0 (2026-10-16) — Web UI Model Switcher + Multimodal + API Improvements
- **English**: Major web UI upgrade.
  - **One-click model switching**: bottom dropdown menu + About page card, switch between Q2_0 / IQ2_XS / IQ3_XXS / IQ3_S directly in the browser, no manual restart.
  - **Fullscreen loading overlay** when switching models — no more "connection refused" browser error pages.
  - **Audio reverse prompting**: upload MP3/WAV/FLAC/M4A files, generate waveform visualization, get detailed audio/music descriptions.
  - **65536 token context window** (up from 32768), `fit_max_tokens: true` auto-adjusts output length for third-party clients.
  - **Smart startup waiting page** with BSAI logo, auto-redirects when engine is ready.
  - **Dual API format support**: both OpenAI and Anthropic compatible endpoints for WorkBuddy and other clients.
- **中文**: 网页版重大升级。
  - **一键切换模型**：底部下拉菜单 + About 页面卡片，直接在浏览器切换 Q2_0 / IQ2_XS / IQ3_XXS / IQ3_S，不用手动重启。
  - **全屏加载遮罩**：切换模型时盖住整个页面，不再显示浏览器原生的"无法访问此页面"错误。
  - **音频反推功能**：上传 MP3/WAV/FLAC/M4A 文件，自动生成波形图，获得详细的音频/音乐描述。
  - **65536 token 上下文窗口**（原来 32768），`fit_max_tokens: true` 自动调整输出长度，适配 WorkBuddy 等第三方客户端。
  - **智能启动等待页**：带百声 AI LOGO 的加载页，引擎就绪后自动跳转到聊天界面。
  - **双格式 API 支持**：同时兼容 OpenAI 和 Anthropic 格式，适配 WorkBuddy 等客户端。

### v2.0.0 (2026-10-15) — All-in-one model package + Zero-config install
- **English**: Complete redesign of the installation flow.
  - The full model package (weights + runtime data + engine binary) is downloaded as one ZIP from the network drive.
  - The plugin automatically detects the engine in `Strata-data/engine/` and copies it to the plugin directory.
  - No more `setup.py`, no more venv, no more downloading from GitHub on first run.
  - **First-time setup takes ~30 seconds** (just copying files + generating configs).
- **中文**: 完全重新设计了安装流程。
  - 完整模型包（权重 + 运行时数据 + 引擎二进制）作为一个 ZIP 从网盘下载。
  - 插件自动检测 `Strata-data/engine/` 里的引擎文件，复制到插件目录。
  - 不再需要 `setup.py`、不再需要 venv、首次启动时不再需要从 GitHub 下载。
  - **首次安装只需约 30 秒**（只是复制文件 + 生成配置）。
- **Removed venv requirement**: The plugin now uses system Python directly, no virtual environment needed.
- **Simplified dependencies**: Removed cmake, ninja and other build-time dependencies — the engine is pre-built.
- **Automatic engine copy**: The plugin auto-detects the engine in the model directory's `Strata-data/engine/` and copies it to the plugin's `Strata/engine/` directory.

### v1.5.0 (2026-10-15) — Strata engine as git submodule + Auto-download
- Strata engine bundled as git submodule, auto-download on first ComfyUI startup.
- Background auto-download thread, no blocking ComfyUI startup.

### v1.4.0 (2026-10-15) — Auto-path config generation + Speed tuning
- Auto-scan model directory, regenerate `strata-<quant>.json` with correct absolute paths.
- Speed tuning: context size, spec decoding, KV cache, VRAM reserve optimized.

### v1.3.0 (2026-10-14) — Quant selector + Auto hardware detection
- Added quant dropdown: Auto, Q2_0, IQ2_XS, IQ3_XXS, IQ3_S.
- Auto-select tiers based on VRAM & RAM.

### v1.2.0 (2026-10-14) — Unified model directory
- Strata-data moved into `models/LLM/Qwen3.8-Flash-Next/Strata-data/` (single download).
- Comprehensive bilingual README.

### v1.1.0
- Auto-start on demand (`ensure_running`), WinError 10035 blocking-socket fix.

### v1.0.0
- Initial release — health/start/setup web routes, 3 nodes, OpenAI-compatible proxy.

## DeepSeek V4.1 档（8083）的多模态与慢引擎超时

`strata-dsv41` 支持 `--vision on|off`，视觉塔是 pack 上一级目录的 `mmproj-BF16.gguf`：

- ~~引擎在 `models\LLM\DeepSeek\mmproj-BF16.gguf` 找塔，而 2.00bpw pack 把它放在 `...\DeepSeek\deepseek-v4.1-flash-IST-DAS-2.00bpw\mmproj-BF16.gguf`，用同盘硬链接解决~~ —— **已过时**：这条只适用旧的 1017 布局。现在 1214 的 `mmproj-BF16.gguf` 就在 `dsv41-1214\` 目录内，pack 用 `../mmproj-BF16.gguf` 指向它，根目录不再需要散装 mmproj。
- 视频：该引擎不认 `video_url`（`input_modalities` 只报 `text/image`），前端按抽帧走（25/50/75% 三帧 + 文字标注时间点），实测三帧提问回答正确。
- 音频：与模型无关，走管理器 `POST /api/transcribe`（FunASR），文本进对话、波形图作为图片附件。

这一档的 2.00bpw 路由专家（14525 个 / 125 GB）跑在内存 CPU 上，速度是硬约束：单图约 1–3 分钟，三帧 5–6 分钟。
`Strata serve` 默认「引擎静默太久就 kill 引擎」（`the engine said nothing for N s ... the server ended the engine`），
所以管理器在启动 DeepSeek 档前会幂等抬高 `engine_silence_s=1800`、`engine_ready_s=3600`（只升不降，0=永不结束不采用）。
前端对慢引擎把 `max_tokens` 压到 640，并在多帧时弹出「约 X–Y 分钟」的提示。

实测（RTX 5090 Laptop 24 GB / 128 GB RAM，2.00bpw）：
单图首答 231 s、热态 73–175 s（"a red circle and a blue square"）；三帧红红绿 371 s（"solid red → solid green in the third"）；
ASR 纯音乐 2.3 s 返回 `no speech detected`。

## Upstream tracking and the 0.2.32 split-tier upgrade

`tools/upstream_sync.py` follows the official Strata feed, downloads only what is
needed, re-applies every BSAI patch, and then verifies that all workbenches stay
consistent. Run it from the package launcher `BSAI_Strata上游自动同步.bat`
(no argument = apply + verify, `check` = compare only, `verify` = consistency).

Roles are resolved by capability, never by directory name:

| role | meaning | current control |
| --- | --- | --- |
| `main` | newest control (8080) | `Strata-0.1.94` |
| `q4s` | newest control that ships `serve/qwen4_kind.py` (8086) | `Strata-0.1.94` |
| `deepseek` | newest control that still runs dsv41 (8083) | `Strata-0.1.94` |

Strata 0.2.13–0.2.40 retired DeepSeek (`strata_control/retired.py`, exit code 2),
which is why the 8083 tier stayed on the `Strata` source checkout for a while.
**0.1.92 cancelled that retirement** (`dsv41_family.py` / `dsv41_fit.py` came back
and `FAMILY="deepseek41"` is gone from `retired.py`), so all three roles now share
the newest control `Strata-0.1.94`, with the main engine and `q4_lite` both on the
same `0.1.94` build (`20026432573c+cuda13.0`). The DeepSeek *engine* stays at
`strata-dsv41` 0.1.59 (upstream has not bumped it since v0.2.13), so `--dsv41`
is currently a no-op.

Automation: the Windows task `BSAI Strata Upstream Sync` calls the launcher every
6 hours; the launcher itself skips unless the last successful run is older than
20 hours, so a machine that is off at night simply syncs at the next opportunity.
Reports land in `_logs/upstream_daily_last.json` and `_logs/upstream_daily.log`.

Mirrors: `gh-proxy.com` works, `ghfast.top` returns 403 for the feed, direct
`github.com` is unreachable here - the tool tries them in that order.

`--dsv41` opts into syncing the DeepSeek engine as well. It is **currently a
no-op**: the feed still pins `strata-dsv41` at 0.1.59, which is exactly what the
8083 tier already runs (0.1.56 is only kept around as a rollback copy).

