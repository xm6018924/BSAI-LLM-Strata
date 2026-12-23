# Strata 上游版本追踪

追踪对象：`Niko1221/Strata` Releases（App 打包，内含 control / 引擎两个组件版本）
追踪方式：每日定时任务自动比对，无变化只记一行，出现明显提速才主动通知。

## 基线快照（2026-12-20 升级后）

| 项目 | 本机 | 上游最新 | 备注 |
|---|---|---|---|
| 上游 tag | — | v0.2.35（2026-12-19） | App 版本号 |
| control | 0.1.85（main/q4s）、0.1.77 源码（deepseek，钉旧档） | 0.1.85 | 已对齐；0.1.85 仍退役 dsv41，8083 继续用 `Strata` 源码检出 |
| 引擎（NVIDIA） | 主引擎 0.1.84 / q4_lite 0.1.84 | 0.1.84 | 已对齐；CUDA 侧与 0.2.33 逐位同 logits |
| Qwen4 数据形态 | `main\compact\`（dense GGUF + Q4S pack + profile + mtp/rt + vision mmproj） | — | 本地一次性转换，不再用 `--model *.strata` 直读 |
| Basalt | 0.7.3 | — | 不属 Strata，不追踪 |

模型档仍是 v2（Compact / Balanced / Ultra abliterated），没有 `*-v3.strata`；0.2.32 的提速来自引擎换主程序，不依赖 v3 档。

## 判定标准（是否值得升级）

判为「有明显提速」需满足其一：

1. Release notes 明确写出解码/预填 tok/s 提升幅度（如 "+X% tok/s"、"2x decode"）；
2. 新增专家层预取、kernel 融合、量化路由、MTP 草稿层等直接作用于生成速度的机制；
3. 修掉的是"比 V2 慢 2.5–3 倍"这类性能回退。

仅 UI、下载器、更新流程、ModelScope 源、图片上报等改动 **不算提速**。

## 追踪日志

| 日期 | 上游 tag | control | 引擎 | 判定 | 说明 |
|---|---|---|---|---|---|
| 2026-12-15 | v0.2.31 | 0.1.80 | 0.1.79 | 不提速 | 无 tok/s 提升；V3 需 v3 模型档；下载源/更新链对插件式集成无效 |
| 2026-12-16 | v0.2.32 | 0.1.82 | 0.1.81 | **明显提速** | Qwen4 并入主 `strata` 引擎；Compact 档预填 1526→6101（24GB 卡）；实更实测写作 +19%~+33%；MTP 草稿层恢复。已通知待批 |
| 2026-12-16 | v0.2.32 | 0.1.82 | 0.1.81 | 已执行升级 | control 0.1.78→0.1.82（BSAI 皮肤补丁已移植、webfiles 路径 bug 修正）；引擎 0.1.77→主 0.1.81 + q4_lite 0.1.81；Compact 转主引擎形态（`main\compact\` 5.97 GB，本地转换 6 分钟）；8086 配置改 `--pack/--native/--kv int8 --spec 2`。待用户试跑验收 |
| 2026-12-17 | v0.2.33 | 0.1.83 | 0.1.83 | 不提速 | 主引擎迁移只写给 AMD（我们 0.2.32 已迁）；RTX 40/50 原文「no change」；RTX30 位精确内核只覆盖 3090/A5000/A6000；GGUF 校准专家序在 24 GB 卡「no steady writing gain」，且本机 `profile.bin` 本就已校准；DFlash2 只是修了 0.2.32 找错目录的 bug，速度与 MTP 相当（0.88–1.15×）；其余为 Windows 停止提示、qwen4_ple 误报等体验修复。不动引擎 |
| 2026-12-18 | v0.2.33 | 0.1.83 | 0.1.83 | 无新版本 | 上游最新仍是 v0.2.33（published 2026-12-16），无新发布；本机 control 0.1.82 / 引擎 0.1.81 维持不动 |
| 2026-12-19 | v0.2.34 | 0.1.84 | 0.1.84 | 不提速 | 提速全在 AMD（R9700 预填 ×2.08–2.95、写作 +6%~+28%；7900 +17%~+29%；Strix Halo +2%~+13%）；NVIDIA 侧唯一提速开关 STRATA_SM120_PERF 明确只覆盖 RTX 5080/5090/**桌面版**与 PRO 6000，原文「laptops…unchanged」，且 RTX 5080 实测仅写作 +0.2%~+3.5%；CUDA Qwen4 引擎与 0.2.33 逐位同 logits（RTX 5070 Compact），无 kernel 变更；KQP 在 NVIDIA 默认关（待后续按卡给默认）；KQP_CUDA_FAST 只作用于 GGUF Q2_K/Q3_K 专家层，本机 Compact 是 q4s pack 不吃；其余为 NVIDIA 自 0.2.32 起的 `--vram-reserve`/parallel 配置迁移、学习型专家档案复用等 bug 修复。不动引擎 |
| 2026-12-19 | v0.2.34 | 0.1.84 | 0.1.84 | 已执行升级（用户指令） | 新增 `Strata-0.1.84`（app.js/index.html/logo/webfiles 皮肤/视觉上报 3 处全打）；主引擎与 q4_lite 装 0.1.84-cuda13；主档 4 份 config 与 8086 `strata-q4-run-8086.json`（exe/cwd/lib_dirs/vision 全部）重绑 0.1.84；角色 main/q4s→`Strata-0.1.84`，deepseek 仍 `Strata`(0.2.9, control 0.1.77)；verify 16/16 ✅。按用户要求未启动任何服务 |
| 2026-12-20 | v0.2.35 | 0.1.85 | 0.1.84 | 已执行升级（用户指令） | 仅 control 升 0.1.85（引擎/q4_lite feed 仍 0.1.84）：新增 `Strata-0.1.85`，四个补丁全打；web 目录与 0.1.84 完全同构（无增删文件），server.py 差异集中在 NemoChonk 方言、结构化输出、低显存告警（引用了隐藏参数 `--vram-reserve-mib`，我们本就在用）；语法 py_compile/node --check 通过，verify 18/18 ✅。角色 main/q4s→`Strata-0.1.85`，deepseek 不变；未启动服务 |
| 2026-12-20 | v0.2.35（仍为 latest） | 0.1.85 | 0.1.84 | 不提速 | 无新版本：latest 仍是 v0.2.35（published 2026-12-19 21:57 CST，与 12-20 早先那条同一发布）。核过 feed：`q4_lite` 的 windows-x86_64/cuda13 条目仍 0.1.84（build `debef41f5c88+cuda13.0`，features `strata_on_main`/`strata_q4s_tier`/`strata_spec_long_ctx`），0.1.85 的 q4_lite 只出 HIP（RDNA2/RDNA3/RX9070/Strix Point/Halo）与 macOS——CUDA 侧一个字节没变，NVIDIA Qwen4 拿不到提速；发布页的加速项一是 AMD Qwen4（按卡选草稿窗口，7900/6700 实测），二是新模型 NemoChonk 的 DMTP-5 草稿层（RTX 5090 写作 213.6→237.8 tok/s，是 NemoChonk 不是 Qwen4，且 NVIDIA 默认关），其余为 GGUF 导入/工具调用/Windows 更新/损坏引擎修复。本机不动 |
| 2026-12-21 | v0.2.36（含 0.2.36.1 hotfix） | 0.1.87 | 0.1.84 | 不提速 | 有新版本：v0.2.36 发布于 2026-12-21 04:52 CST，body 抬头即「0.2.36.1: strata-nemochonk 0.1.88 hotfix」。提速全部落在新模型 NemoChonk-Nano-95B-A7B：4 层动态专家引擎、DMTP-5 / Fast Partial-MTP、10K 预填栈、128K→1M 弹性 KV；RTX 5090 Compact 写作 241.8→367.8 tok/s、Ultra 213.6→326.5（DMTP-5）——是 NemoChonk，不是 Qwen4。notes 原句：「All other model engines (`Qwen4`, `Flash-Next`, `Qwen3.6`, `Hy4-Flash`, `Inkling-2-Mini`, and `Ling-3.2-Air`) have **zero code changes** in this release」。feed 复核：q4_lite windows-x86_64/cuda13 仍 0.1.84（`debef41f5c88+cuda13.0`，539,093,894 B），主引擎 windows/cuda13 亦仍 0.1.84（URL 仍指 v0.2.34 资产），只有 macOS metal 引擎升 0.1.87。control 0.1.87（win zip 66,131,672 B）是唯一与我们相关的可选项，零提速收益。本机不动 |
| 2026-12-21 | v0.2.36 | 0.1.87 | 0.1.84 | 已执行升级（用户指令） | 仅 control 升 0.1.87（引擎/q4_lite feed 仍 0.1.84）：新增 `Strata-0.1.87`（win zip 66,131,672 B / sha256 `a9c16100…`），四个 BSAI 补丁全打、server.py 视觉上报 3 处；`serve\web` 仍 56 个文件、与 0.1.85 同构；内容差异集中在 NemoChonk（新增 `serve\nemochonk_images.py`、`serve\nemochonk_kind.py`、`strata_control\nemochonk_family.py`、`nemochonk_fit.py`）与模型扫描/启动器 modelstate·settings·runner、`strata_mcp`/`strata_bench`；py_compile 与 node --check 通过，verify 20/20 ✅。角色 main/q4s→`Strata-0.1.87`，deepseek 仍 `Strata`(0.2.9)；主档 4 份 config 仍绑主引擎 0.1.84。未启动任何服务 |
| 2026-12-22 | v0.2.37 | 0.1.89 | 0.1.89 | 明显提速 | 发布 2026-12-22 02:16 CST，**首次专为 Qwen4-35B-A3B 提速**（原文：“a landmark performance, long-context, concurrency, and stability release for **Qwen4-35B-A3B**”）。RTX 5090 实测（0.2.37 vs 0.2.35/0.2.36，零环境变量）：GSQ-RCO-Q4_K_S+BF16 PLE `struct_long` DF2+LOOK TG 900.6→**1,210.2 tok/s（+34.4%）**、32K 预填 18,132.4→**24,575.5 tok/s（+35.5%，1.36×）**；Compact-v3 4K/16K 预填 5,837/8,231→**10,992/12,537（+88.3%/+52.3%）**。机制级：DFlash 2 默认改 BF16 selector（≥16 GB 卡 +7% decode）、`CpuMoeMissPool` 并发 CPU 专家（25–40% 显存外溢下单流 decode 最高 4.90×）、8-Way LRU PLE 缓存、40/40 融合预填层 + BW_BIG MXFP8 预填 + FP16 TC QSA 解码。feed 复核：q4_lite windows-x86_64/cuda13 升至 **0.1.89**（build `eeafb7efee3c+cuda13.0`，features `strata_on_main`/`strata_q4s_tier`/`strata_spec_long_ctx`，min_runtime 0.1.81，561,983,608 B）；主引擎 windows/cuda13 仍 0.1.84（URL 指回 v0.2.34 资产），macOS metal 引擎 0.1.89。待下载：control 0.1.89 win zip 64,031,496 B + q4_lite 0.1.89 win cuda13 561,983,608 B ≈ 597 MB。注意：头条数字来自 `GSQ-RCO-Q4_K_S` GGUF 与 `Compact-v3` 档，本机模型目录仍是 v2 三档（Compact 10.70 / Balanced 21.08 / Ultra 26.15 GB），无任何 v3——只换引擎可拿机制性收益，V3 主路由提速需配套 v3 档。已通知用户，未下载、未替换、未动服务 |
| 2026-12-22 | v0.2.37 | 0.1.89 | 0.1.89 | 已执行升级（用户指令） | 用户「按最新提速版本全部升级」：`tools/upstream_sync.py apply` 装 `Strata-0.1.89`（serve\web 56 文件齐全，BSAI 皮肤 app.js/index.html/webfiles.py 与视觉上报 3 处补丁全打）+ q4_lite 引擎 `0.1.89-windows-x86_64-cuda-cuda13`（BUILD version 0.1.89 / commit `eeafb7efee3c` / cuda 13.0 / archs 75,86,89,120 / vision gpu-cuda13）；另装 dsv41 引擎 0.1.59（只落盘，DeepSeek run json 未改，8083 仍按配置跑 0.1.56）；`strata-q4-run-8086.json` 三处路径 0.1.84→0.1.89（exe/cwd/lib_dirs/vision exe，备份 `.bak_before_0189`）；`tools/upstream_sync.py` 的 `native_patch` 增加 0.1.89 版式 has_vision 锚点（上游把 `return True` 挪进 spawn 标志判断，原锚点只命中 2/3）。verify 全绿（exit 0）：main→Strata-0.1.89、q4s→Strata-0.1.89、deepseek→Strata(0.2.9)。主引擎 feed 仍 0.1.84 未动；模型未动（仍全 v2，无 v3）；未重启/未改动任何在跑服务 |

| 2026-12-23 | v0.2.40 | 0.1.89 | 0.1.89 | 不提速 | 无 Qwen4 提速：连跳三版（0.2.38/0.2.39/0.2.40）的提速全在 DeepSeek-V4.1-Flash-1214（RTX 5090 纯聊 38.0→49.7 tok/s、带 DSpark 33.0→57.5 峰值 91.5、4 路 35.7→62.0）与 Muse-Glimmer 1.5 30B/AMD 上；0.2.38 原文「All existing engines (**Qwen4-35B-A3B**, …) are untouched」只带一个 Qwen4 thinking-to-code 修复，0.2.39 的 Qwen4 相关仅 DFlash-2 校验更新/本地 GGUF 发现/`--vision off`/「150+ bug fixes」，0.2.40 是 DeepSeek 5 分片 GGUF 下载与 companion 文件名热修、引擎维持 0.1.91。feed 复核：q4_lite `windows-x86_64/cuda13` 仍 **0.1.89**（build `eeafb7efee3c+cuda13.0`，561,983,608 B，与本机一致，一字节没变）；主引擎 windows/cuda13 升 0.1.91（`4258c7b218e6`，548,304,669 B），但我们的 q4s 走 q4_lite 形态，吃不到。control 0.1.92（win zip 64,121,522 B）纯 DeepSeek 目录/下载修复，零提速收益。本机不动 |
| 2026-12-23 | v0.2.40 | 0.1.92 | 0.1.91 | 已执行升级（用户指令） | control 0.1.89→0.1.92（64,121,522 B / sha256 `2e32eba6…`）+ 主引擎 0.1.84→0.1.91（windows cuda13 548,304,669 B / sha256 `8d4614d4…`，build `4258c7b218e6`，archs 75/86/89/120，`kqp_fix=1`，vision gpu-cuda13）；q4_lite 上游仍 0.1.89 未动。新增 `Strata-0.1.92`，四补丁全打、视觉上报 3 处，同时把旧 control 的 app.js 同步到新皮肤；角色 main/q4s→`Strata-0.1.92`，**deepseek 也回到 0.1.92**（0.1.92 取消 dsv41 退役：新增 `strata_control/dsv41_family.py`、`dsv41_fit.py`、`serve/dsv41_kind.py`、`ds_pictures.py`、`dsml.py`，`retired.py` 里已无 `FAMILY="deepseek41"`）；主档 4 份 config 重绑 0.1.91，8086 仍 q4_lite 0.1.89。差异另含 Glimmer/Muse 新模型族、`model_delete.py`、`speed_switches.py`、`tune_engine.py`、`updater.py` 等。verify 29/29 ✅；0.1.91 引擎对主档 16 个参数复核（仅 `--vram-reserve-mib`/`--resident-budget-gib` 为隐藏参数，历史已确认可用）。未启动服务 |
| 2026-12-23 | — | 0.1.92 | 0.1.91 | 已改绑（用户指令） | 8083 DeepSeek 5 份 run config（默认 1214、1214-dspark、1214-exp4、1214-exp4-stream、1017 档）exe 与 lib_dirs 由 `engine-dsv41\0.1.56-…` 统一改到 `0.1.59-…`（build `712fec6b4297`，archs 86/89/120）；`0.1.59` 与 `0.1.56` 的 `--help` 逐字一致（`--eos` 两版都是隐藏参数、不在 help 里，历史可用），pack 路径与 tokenizer 全部存在；备份 `.bak_20261223`。未启动服务，等用户实跑验收 |
