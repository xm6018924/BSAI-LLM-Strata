# DeepSeek-V4.1-Flash-1214 提速尝试与实测（引擎 0.1.59 → 0.1.94，2026-12-28）

## 一、为什么要动

B 站「Strata 一天两更：3060 也能把 DeepSeek-V4.1 跑 30/s token」对应的上游版本是 v0.2.39 / v0.2.40，
提速对象就是 DeepSeek-V4.1-Flash-1214（上游口径：RTX 5090 纯聊 38.0→49.7 tok/s、带 DSpark 33.0→57.5、
峰值 91.5、4 路 35.7→62.0）。

本机一直没吃到这波提速，根因不在引擎本身，而在**发现链路**：

- `tools/.cache/strata-feed.json` 顶层 `dsv41` 段被冻结在 **0.1.59**（URL 还指向 v0.2.13 资产）；
- 从 0.2.39 起上游把这些包挪进了 `shape_engines[shape=dsv41]`，最新是 **0.1.94**（v0.2.42 资产）；
- `tools/upstream_sync.py` 的 `feed_versions()` / apply 第 4 步只读顶层 `dsv41`，
  `bsai_env_bootstrap.py` 的 `SECTION_OF` 也把 dsv41 指向老段 → 二者永远判定「已是最新」，引擎一放就是三个月。

## 二、改了什么（代码）

1. `tools/upstream_sync.py`
   - `feed_versions()`：`dsv41` 改为 `max(shape_engines[dsv41], 顶层 dsv41)`；
   - apply 第 4 步：`pick_package(feed, "shape_engines", shape="dsv41") or pick_package(feed, "dsv41")`；
   - verify 新增一条 `dsv41 引擎对齐 feed`（`engine_inventory()` 里 `id == "strata-dsv41"`），
     否则这类「包挪段」的漂移在 verify 里完全不可见。
2. `bsai_env_bootstrap.py`
   - `SECTION_OF = {"main": "engine", "dsv41": "shape_engines"}`，新增 `shape_filter()` / `choose_engine_package()`；
   - 两处 `ensure_engine` 调用统一走 `choose_engine_package()`，dsv41 先查 shape 段、查不到才退回顶层老段。
3. 装包：`python tools/upstream_sync.py apply --targets dsv41`
   - `Strata\engine-dsv41\0.1.94-windows-x86_64-cuda-cuda13\`，
     455,071,441 B、sha256 `cd509c1a53a5345a176fb75f547e55fe7febf3891a97bc298ab37e57c28705e2`、
     build `20026432573c+cuda13.0-win-x86_64`、archs `75;80;86;89;90;120a`；
   - `--pack ... --pack-info` 通过：40 层 × 384 专家取 6，全专家 156.9 GB @ 2.31 bpw，dspark block 5，7 个分片全在。
4. `verify` 现为全绿（含新加的 dsv41 项）：`本地 0.1.94 / feed 0.1.94`。

## 三、实测（本机 RTX 5090 Laptop 24 GB / RAM 63.5 GB / 驱动 621.24）

统一条件：同一 pack（`deepseek-v4.1-flash-1214-ist-das-2.00bpw`）、`--experts 4 --dspark on
--dspark-conf 0.65 --max-context 32768 --reserve-mib 3072`、同一提示词（55 prompt tokens，max_tokens 32）、
**`DS4_STORE_GB=28` 钉住 RAM 专家池**（不钉的话池子大小随空闲内存漂移，数字没法比）。

| 组 | 引擎 | 额外开关 | 预填 | 解码 |
|---|---|---|---|---|
| A | 0.1.94 | `--decode-graphs on`，流式解码路径默认开 | 0.7 tok/s（55 tok / 82.3 s） | **0.39 tok/s**（16 tok / 41.0 s） |
| C | 0.1.94 | 无 `--decode-graphs`，流式路径仍开 | 0.6（55 / 91.7 s） | **0.28**（16 / 57.3 s） |
| B | 0.1.59 | 无（流式路径不生效） | 0.7（55 / 74.8 s） | **1.13**（17 / 15.1 s） |
| E | 0.1.94 | `DS4_STREAM=0` | 0.7（55 / 74.9 s） | **0.95**（19 / 19.9 s） |

未钉池子的旁证（自然启动，池子随空闲内存变）：0.1.94 基础档 `--decode-graphs on`、池 31.7 GB → 0.59；
exp4-stream（`DS4_STREAM=1`）、池 29.3 GB → 0.45；exp4-stream 关流式 → 0.56；基础档关流式、池仅 16.0 GB → 0.54；
12-26 基线（0.1.59 exp4-stream，池 33.1 GB）→ 0.88。

**结论**：0.1.94 在本机的默认配置下比 0.1.59 慢 2–3 倍，慢的正是它新加的
`the one-GPU decode path: PCIe lane streams CPU-lane experts from RAM`（日志原文）——
24 GB 笔记本显卡上，PCIe 通道搬运 CPU-lane 专家（本机实测该通道 893–7086 ms 规划、单专家 0.2–1.5 ms）
不如纯 CPU lane。`DS4_STREAM=0` 关掉它后回到 0.95，与 0.1.59 的 1.13 只差 ~16%（同池同参，
差距落在两版专家放置差异：CPU lane 占比 78% vs 85%，以及短样本噪声）。
`--decode-graphs on`（0.2.42 记录里 3090 DeepSeek +12.7%）在本机是负收益（0.39 vs 0.28 属噪声区间，均远低于 1.13）。

视频里的「3060 跑 30 tok/s」不适用于本机形态：那是 RAM 装得下大部分专家的桌面机（157 GB 专家 + 大内存），
本机 63.5 GB 内存只能驻留 16–32 GB，其余每 token 从 G: NVMe 按需读，瓶颈在内存/盘带宽，不在引擎版本。

## 四、最终口径（本机）

- **8083 四份 run config 仍绑 0.1.59**（`engine-dsv41\0.1.59-windows-x86_64-cuda-cuda13`），
  档位定位不变：`1214`（dspark auto）、`1214-dspark`（dspark on + dspark pack）、
  `1214-exp4`（experts 4）、`1214-exp4-stream`（experts 4 + dspark on + `DS4_STREAM=1`）。
- `0.1.94` 已装好并保留，随时可切：把四份 config 的 `exe` / `lib_dirs` 指到
  `engine-dsv41\0.1.94-windows-x86_64-cuda-cuda13`，**并且给非 stream 的三个档加 `env.DS4_STREAM=0`**
  （不加就是 0.28–0.39 tok/s 的坑）。换到内存更大的机器（≥128 GB）再评估 0.1.94 的真实收益。
- `0.1.56` / `0.1.59` 两个老目录继续留着作回滚位。
- 换机后不必再手工找包：`upstream_sync.py verify` 现在会直接报 dsv41 版本对齐，
  `bsai_env_bootstrap.py` 也能从 `shape_engines` 里自取最新 dsv41。

## 五、最快速度配置（管理器侧，2026-12-28 实测收敛）

本机 tok/s 与引擎版本几乎无关，**只由「专家池多大 + 显存驻留多少」决定**
（池 40 GB→1.48、34.3 GB→1.0–2.0、28 GB→1.13、21.7 GB→0.54、16 GB→0.54）。
所以「最快配置」不是改引擎参数，而是**切换前把 RAM 与 VRAM 腾干净**。

`Strata\bsai_model_manager.py` 的 DeepSeek 分支在 `free_port()` 之后新增两步（每次切到 DeepSeek 都自动跑）：

1. `stop_idle_comfyui()` —— 找 `python.exe … ComfyUI\main.py` 进程、解析其 `--port`，先 `GET /queue`：
   - `queue_running` / `queue_pending` 非空 → **不停**，只打印「有任务在跑，不停它（DeepSeek 会慢，建议空闲时再切）」；
   - 空闲（或端口连不上不确认）→ 只在确认空闲时 `taskkill /f /t /pid`，把 15–30 GB RAM + 十几 GB 显存还给 DeepSeek。
2. `trim_idle_ram(min_mib=2048)` —— `psapi.EmptyWorkingSet` 把空闲大内存进程工作集压回 standby
   （实测可用 RAM 29,942→41,882 MiB、43,768→47,416 MiB）。

实测对比（同一份 0.1.59 配置、同 pack、22 threads）：

| 条件 | 池 | 显存在 VRAM 的专家 | 预填 | 解码 |
|---|---|---|---|---|
| ComfyUI 常驻（未腾） | 21.7 GB | 187 / 15360 | 0.4 tok/s（34 tok / 91.8 s） | **0.54** |
| 停 ComfyUI + trim | 34.3 GB | 1045 / 15360 | 0.5–0.6（38 tok / 65–73 s） | **0.59 / 0.80 / 1.00** |
| 同上，命中前缀（70 tok 复用） | 34.3 GB | 1045 | 0.8–2.2（17–49 tok / 22–38 s） | **1.64–1.99** |
| 探针（关 ComfyUI、钉池 40 GB） | 40.0 GB | 952 | 0.9–1.2 | **1.48（短样本 1.65）** |

**看数方法**：客户端墙钟 `/v1/chat/completions` 的 tok/s 会被预填吃掉
（38 tok 预填要 65–73 s，64 tok 总墙钟 130–174 s ⇒ 墙钟只有 0.37–0.49），
**解码速度只认引擎日志的 `... N generated in X ms (Y tok/s); CPU lane Z%` 这一行**。

**静态钉池已否决**：`DS4_STORE_GB=40/34` 在 ComfyUI 占 15–30 GB RAM 时会让空闲 RAM 只剩 1.7 GB、
显存 0 MiB 空闲，表现为请求 230 s 超时；恢复引擎自适配（日志 `store sized 34.3 GB, not 40.9` 即为其 clamp）。

**口径**：DeepSeek-1214 与 ComfyUI 在本机不能并行——并行时池被压到 21.7 GB、解码腰斩一半以上。
要聊天先切 DeepSeek（管理器自动腾），要出片先切回 ComfyUI。

## 六、下一步建议

1. 本机要把 DeepSeek 用到能对话的速度，唯一有效手段是**加内存**（把 157 GB 专家的驻留比例抬上去），
   或换 4090/5090 桌面机；引擎版本不是瓶颈。
2. 若坚持跟进 0.1.94：等上游把 `one-GPU decode path` 的默认判定改成「PCIe 实测更快才开」
   （0.1.94 现在只判「plan 说要流式」就开），或提供显式关闭开关（现在只能靠 `DS4_STREAM=0` 间接关）。
