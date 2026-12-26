# 引擎升级：NInfer 2.0（ninfer-actkv-2.0 · KVMem）接入全家桶与工作台

日期：2026-12-26　机器：DESKTOP-MD09MC6 / RTX 5090 Laptop 24 GB / Windows

## 1. 这次升级到底换了什么

| 项 | 1.x（旧） | 2.0（现在） |
|---|---|---|
| 引擎包 | `ninfer-sm120`（262 MB）+ `ninfer-sm89`（189 MB），按算力二选一 | `ninfer-2.0`（961 MB zip / 1.02 GB 解包），**单包多架构** `sm_75/80/86/89/120a` |
| 上下文 | 固定 32K，`--kv-capacity 32768 --kv-dtype fp8` | KVMem：设备窗口 + 主机 KV 页，Muse 档 **512K** |
| 预填充 | 无分块控制 | 自适应分块（默认 1024，Muse 16G 配方 256） |
| 投机解码 | 无 / 仅 MTP | DFlash-2（Muse 7 草稿、Qwen 4 草稿）+ 自动草稿词表 |
| 宿主驻留 | 无 | `--expert-residency host` / `--embedding-residency host` / `--vision-residency overlay` |
| 产物格式 | v2 | **v3 才认**，v2 直接拒绝 |
| 视觉 | `--vision` | `--vision` + `--vision-max-merged` + MXFP8 ViT 常驻策略 |

引擎来源：GitHub `melis2023/ninfer-kvmem-actkv` release `ninfer-actkv-2.0`，`ninfer-cuda13-win64-sm75-120a.zip`（961 MB，SHA 由 release 给出）。`--version` 实测：

```
ninfer-serve 2.0+ninfer-actkv-2.0 (nvcc 13.4.59, 75 80 86 89 120a)
```

## 2. 落地位置（全相对，不写盘符）

```
ComfyUI/custom_nodes/BSAI-FLUX3-ComfyUI/engine/ninfer-2.0/
```

该目录已被 `BSAI-FLUX3-ComfyUI/.gitignore` 排除，引擎不进仓库；换机器重新下载同一 zip 解压即可，插件侧零改动。

`engine_dir()` 的候选顺序没变（`BSAI_NINFER_ENGINE_DIR` → `models/LLM/<dir>` → `BSAI-FLUX3-ComfyUI/engine` → `ComfyUI-AIManzi-MultimodalPrompt/engine` → 各插件 `engine/`），但每个候选现在会**再扫一层版本子目录**（`ninfer*`），排序后 `ninfer-2.0` 排在 `ninfer-sm120` 前面。

`find_engine()` 的新判断：候选目录里直放的 `ninfer-serve.exe` 先跑一次 `--version`，**≥2.0 直接采用**（多架构单包，一份覆盖 20/30/40/50 系）；只有 1.x 才回落到 `ninfer-sm{cap}` 的按算力匹配，保持「绝不跨代硬跑」的旧规则。

## 3. 启动档位（由产物头决定，不再写死）

`.ninfer` 容器头：`b"NINFER" + 0x00 + 1 字节格式版本`，随后是小端 uint64 的 manifest 长度，再是 UTF-8 manifest JSON。`artifact_info()` 读出 `version / identity.model_id / components`，`launch_profile()` 据此组参数：

### Muse（`model_id` 或文件名含 muse/glimmer）
```
--max-context 512000 --prefill-chunk 256 --kv-dtype int8
--kvmem-budget 36834 --kvmem-gen-reserve 2048 --kvmem-host-mib 12288 --kvmem-keep
--embedding-residency host --device-state-slots 0
--vision --vision-residency overlay --vision-max-merged 16384      # 仅当产物含 vision
--spec dflash2 --draft-tokens 7 --draft-kv-dtype bf16              # 仅当产物含 dflash2
--temperature 1.0 --top-p 0.95 --top-k 64 --min-p 0.0
```
与上游 `muse-start.bat` / `launch_muse.profile.json` 一致。`--prefill-chunk` 默认 256（16G 安全值），大显存可用 `BSAI_NINFER_PREFILL_CHUNK=1024` 提速。

### Qwen4 / MoE
```
--max-context 262144 --expert-residency host --expert-cache-mib auto
--kv-dtype rk8v4 --kv-resident 4096 --host-kv-mib 8192
--cuda-graph                                                       # 2.0 提速关键
--vision ... / --spec dflash2 --draft-tokens 4 --draft-kv-dtype bf16
```
`--cuda-graph` 不是默认值：专家挂在主机内存时 Windows/WSL2 走 eager 解码，必须显式打开才吃到 Graph 收益。

### 通用 / 1.x
通用档走 32K 保守参数；引擎是 1.x 时原样保留历史参数（`--kv-capacity/--kv-dtype fp8`），因为老 CLI 没有 KVMem 一族开关。

## 4. v2 产物的处理

2.0 读到 v2 会在加载权重前退出（`NInfer v2 artifact is not supported`）。现在 `ensure_running()` 先查容器版本字节，直接返回可执行提示，不动文件。实测本机 `Ternary-Bonsai-2-27B.ninfer` 为 v2，`model_id=qwen3.8-27b`、组件 `{text, vision, mtp, frontend}`，对象数 1126，**不在** `upgrade_ninfer_v2_to_v3.py` 的七个官方 v2 白名单内（报 1126 vs 1124/1190），因此不升级、不硬跑。

## 5. 工作台（8081）改动

- `MODELS` 新增 `ninfer` 档，`ninfer_model()` 实时上报：引擎版本、当前/将要用的档位、产物族、真实端口、是否在跑、**产物能不能被当前引擎加载**。
- `/api/models` 的每条现在可能带 `port`；`serve-web-app.js` 的 `modelPortOf()` 优先用它，`MODEL_PORTS.ninfer` 只做兜底（8081 被管理器占着，引擎实际落在 8092+）。
- 快捷按钮 + 档位卡片：`⚡ NInfer 2.0 · KVMem 512K`。
- 卡片按 `loadable` 显示：产物是 v2 时 `ready=false`，标题写「产物是 v2 容器，2.0 只认 v3」，完整原因进 hint，不会出现「点了才崩」。
- 切换前先做同一套预检：产物不可加载就直接报错返回，**不会先杀掉 Strata/DeepSeek/Flint/Glimmer** 再失败。
- 切换互斥：`_TARGET_ENGINE_EXES["ninfer"] = ("ninfer-serve.exe",)`，切走时 `clear_orphan_engines` 会收掉它。

## 6. 实测记录（本机）

| 检查 | 结果 |
|---|---|
| `ninfer-serve.exe --version` | `2.0+ninfer-actkv-2.0 (nvcc 13.4.59, 75 80 86 89 120a)` |
| `engine_dir()` | `…\BSAI-FLUX3-ComfyUI\engine\ninfer-2.0` |
| `engine_version()` | `(2, 0)` |
| 容器头解析（Bonsai） | version=2、model_id=qwen3.8-27b、components={frontend,mtp,text,vision} |
| v2 闸门 | `ensure_running()` 返回 False + 明确 v2/v3 提示，产物未被改 |
| 工作台卡片（`ninfer_model()` 实跑） | `ready=False`、`family=qwen`、`desc=NInfer 2.0 · 不可用：产物是 v2 容器，2.0 只认 v3`、`engine_version=2.0` |
| 档位预览（`preview_profile()`） | 返回 engine/model/family/loadable/argv，与真正启动共用同一套闸门 |
| 前端 JS | `node --check serve-web-app.js` 通过 |
| 档位组装（qwen 族） | `--max-context 262144 --expert-residency host --expert-cache-mib auto --kv-dtype rk8v4 --kv-resident 4096 --host-kv-mib 8192 --cuda-graph --vision … --spec mtp --draft-tokens 3 …` |

**未完成**：Muse 512K 的实跑数字。需要 17.95 GB 的 v3 产物，本机下载被同端另一路批量下载（NemoChonk 数百连接）挤到 0.3–0.7 MB/s，未能在本次跑通。

## 7. 补齐最后一步（Muse v3 产物）

```powershell
$d = "G:\BSAI-ComfyUI-intel-XPU-GPU-NPU-aki\ComfyUI\models\LLM\ninfer"
$b = "https://modelscope.cn/models/Merkyor/Muse-Glimmer-1.5-30B-Coder393-EfficientThink/resolve/master/NInfer"
aria2c -x16 -s16 -k1M --file-allocation=none -d $d `
  -o Muse-Glimmer-1.5-30B-Coder393-EfficientThink-Q3_LynnStyle.ninfer `
  "$b/Muse-Glimmer-1.5-30B-Coder393-EfficientThink-Q3_LynnStyle.ninfer"
# 校验（SHA256SUMS 同目录）
# 275cbe558c1586b122d9016118ef01fa957aaa48049bbfb251d80fdc624567ce
```

放好后：`NInferManager.find_model()` 会优先选 Muse（v3 且族名优先），工作台 `ninfer` 档直接可切；512K 档启动参数见第 3 节。24 GB 卡建议先不加 `BSAI_NINFER_PREFILL_CHUNK`，稳定后再试 1024。

## 8. 待验证项（拿到产物后按序做）

1. `/v1/models` 健康检查，确认 `model-id` 为产物 identity。
2. 短问答 TTFT / decode tok/s（`ninfer_bench.py`）。
3. 128K → 256K → 512K 阶梯压测，看 `--kvmem-host-mib` 与主机内存水位。
4. 切到 `glimmer`（8089）再切回 `ninfer`，确认互斥卸载、显存回收、端口重选。
