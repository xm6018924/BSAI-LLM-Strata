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

## 8. 已有 v3 产物：Ternary-Bonsai-2-27B 重转（2026-12-26 实测）

v2 容器不能升级，只能用 2.2 的 `bonsai2_27b_ternary` recipe 从 PrismML 的 PQ2_0 GGUF 重转：

```powershell
# 源（hf-mirror，SHA 见 HF tree API）
# PQ2_0   7,206,168,928 B  3907dc1658db1f78a9826bf8d5bcb8dc65db0d466388937af57f2294fae62ec1
# mmproj  629,246,976 B    6807ede61d570bb86ba34b756a0fa109edc33668604de867c6ea6d8f1d631903
$py = 'C:\BSAI\BSAI-ComfyUI-kano\python\python.exe'   # 打包 .venv 指向别人机器，用 kano 的 python
$boot = "import sys;sys.path.insert(0,r'<ninfer-convert>');from tools.convert.__main__ import main;sys.exit(main(sys.argv[1:]))"
& $py -c $boot --model <metadata 目录，Qwen3.8-27B 的 config/tokenizer> `
   --recipe bonsai2_27b_ternary `
   --source ternary=G:\BSAI-LLM-Ninfer-Models\Ternary-Bonsai-2-27B-PQ2_0.gguf `
   --components text --out <...>\Ternary-Bonsai-2-27B-v3.ninfer --device cuda
```

本机实测：778 个对象，509 s，产物 6.71 GB，放进 `models/LLM/ninfer/` 即被 `find_model()` 选中。

> **源料已清理（2026-12-27）**：上面命令里的 `G:\BSAI-LLM-Ninfer-Models\`（PQ2_0 源 GGUF 6.87 GB、mmproj 0.60 GB、muse_vision 分片 5.0 GB、转换日志，共 12.18 GB）已整目录删除，运行时从未引用它。
> 要重转 Bonsai v3，得先按第 110–112 行的 SHA 重新下这两份 GGUF（ModelScope/hf-mirror 约 35–75 MB/s，各几分钟）；已转好的 `Ternary-Bonsai-2-27B-v3.ninfer`（6.71 GB）仍留在 `models/LLM/ninfer/`，不受影响。

顺带修掉的两处：

- **v3 容器头多 16 字节摘要**：`NINFER + 00 + 版本 + u64 json_len + 16 字节内容摘要 + JSON`，且组件写在 `{"components": {"text": {"config": ...}}}` 里而不是靠对象路径前缀推断。原 `artifact_info()` 按 v2 布局读，v3 文件会读出空 `components`、空 `model_id`，`model_family()` 因此落成 generic。现已按版本分支处理，并从 `components.text.config` 取 `model_type/architectures/is_moe`。
- **稠密 Qwen 不能套 MoE 参数**：`--expert-residency host`、`--expert-cache-mib`、`--kv-resident` 只对 MoE / Qwen4·Flash-Next 有意义。现在按 `is_moe` 分档，稠密档用 `--max-context 262144 --kv-dtype int8`（help 点名的 Qwen3.5-core 路径），档位标签 `2.x/qwen-dense/int8KV`。

启动实测（RTX 5090 Laptop 24 GB，WDDM、系统未开硬件加速 GPU 调度）：

| 项 | 数值 |
|---|---|
| 首次启动 | 4 分 47 秒（其中 kernel 路由校准 4.5 分钟，209 个 routed key，只跑一次） |
| 二次启动 | 28 秒（权重 6.70 GiB / 16.6 s @414 MiB/s，CUDA graphs 147 ms，warmup 437 ms） |
| KV 容量 | 443,520 tokens，int8，auto；runtime 14.7 GiB |
| 短问答 | TTFT 115 ms，decode 16.0 tok/s（41 tok） |
| prompt 3,875 | TTFT 3.1 s，prefill 1.23k tok/s |
| prompt 23,075 | TTFT 19.9 s，prefill 1.16k tok/s |

**待查**：单流 decode 16 tok/s 低于 12-02 那份 1.x 日志里的 39.6 tok/s（prefill 则是 423 → 1.2k）。老 1.x 引擎现在起不来（`infer-sm120` 目录只剩 exe，DLL 缺失，退出码 0xC0000135），所以没能同口径对照；下一步用 fp8 KV、开硬件加速 GPU 调度分别复测，确认是 KV 量化代价还是 Graph 没吃到。

## 9. 待验证项（拿到产物后按序做）
1. `/v1/models` 健康检查，确认 `model-id` 为产物 identity。
2. 短问答 TTFT / decode tok/s（`ninfer_bench.py`）。
3. 128K → 256K → 512K 阶梯压测，看 `--kvmem-host-mib` 与主机内存水位。
4. 切到 `glimmer`（8089）再切回 `ninfer`，确认互斥卸载、显存回收、端口重选。

## 10. 工作台「Unknown model: ninfer」修复（2026-12-26 20:40 实测通过）

现象：工作台点「⚡ NInfer 2.0 · KVMem 512K」报 `Unknown model: ninfer`，红字列出管理器认识的档位里没有 ninfer。

根因两条，叠在一起：

1. **管理器正本从没加过 ninfer 档**。ninfer 只写进了 `strata_manager.py`（插件侧 NInferManager），而 8081 的档位表在 `Strata/bsai_model_manager.py`，那份文件里没有 "ninfer" 这个键 —— `start_strata()` 第一道检查就抛 `Unknown model`，根本没走到引擎。
2. **补丁本比现网旧**。`bsai-patches/plugin-strata_manager.py` 快照停在 12:48（NInfer 2.0 之前），而现网 `strata_manager.py` 是 20:xx。先跑了一次不带 `-Update` 的 `apply-patches.ps1`，把现网倒回 12:48，于是 `preview_profile()`、v3 头解析、稠密分档一起消失（报 `AttributeError: no attribute 'preview_profile'`）。
   规矩：**先编辑现网 → 立刻 `apply-patches.ps1 -Update` 存回补丁本 → 再谈回写**，方向搞反就丢代码。

这一轮补上的（都在插件内部，没碰启动器/环境变量）：

- `MODELS` 增 `ninfer`；`ninfer_model()` 把档位卡片的 ready/port/argv 全部取自 `NInferManager.preview_profile()`，不在管理器里复制第二份参数表。
- `start_strata()` 新增 ninfer 分支：**先 `preview_profile()` 预检，再卸旧引擎**。产物是 v2 或引擎缺失时直接报原因，不会白杀一次 Glimmer（5~8 分钟重载）。
- `_unload_other_models()` 增 NInfer 卸载：它的进程句柄在 `NInferManager` 里、端口也是引擎自选，端口清理扫不到，不单独收就会攥着 14 GiB 显存。
- 端口：`NINFER_PORT` 默认从 **8092** 起扫（原来是 8081 → 管理器自己占着 → 顺位抢到 Flint 的 8082）。可用 `BSAI_NINFER_PORT` 覆盖。
- 端口上报：`/api/current` 增 `port`、`/health` 与 `/api/ready?port=0` 走 `_current_engine_port()`（NInfer 现问实时端口，其余档仍走静态表）。
- 前端：ninfer 的探测用 `port=0` 让管理器现答；就绪后回 `${MANAGER_URL}/workbench`（引擎只有 OpenAI 接口、没有自带网页，跳到 809x 只会看到空白）。
- `model-id` 缺 `identity` 时退回 `metadata.name`，`/v1/models` 里显示 `ternary-bonsai-2-27b` 而不是笼统的 `bsai-qwen`。
- 同档重切不再白等 90 秒：目标引擎已在跑就跳过「等 7 GiB 空闲显存」（原来每次重切都打印一条「显存回收等待超时」的假警报）。

实测（管理器 PID 重启在 `ninfer` 档）：

| 检查项 | 结果 |
|---|---|
| 管理器启动 | `认识档位: … nemochonk, ninfer, qwen4, qwen4s` |
| 冷启动 | `NInfer 启动档位: 2.x/qwen-dense/int8KV` → `Model ninfer is now active on port 8092!` |
| `/api/models` | ninfer：`ready=true, live=true, port=8092, family=qwen, artifact_version=3, size_gb=6.71` |
| `/api/current` | `{"current":"ninfer","port":8092}` |
| `/api/ready?port=0` | `{"port":8092,"ready":true}` |
| `/health`（经 8081 代理） | `{"status":"ok","version":"2.0+ninfer-actkv-2.0"}` |
| `/v1/models` | `id=ternary-bonsai-2-27b`，ctx 262144，n_params 26,896,027,136 |
| `POST /api/switch {"model":"ninfer"}` | 200，同档重切 1.5 s 完成（修前 90 s+） |

**decode 16 tok/s 这条更正一下方向**：`--help` 写明 `--no-cuda-graph  decode without CUDA Graphs (on by default)`，即稠密档本来就走 CUDA Graph，`--cuda-graph` 只影响「专家挂主机内存」的 MoE 档。所以 16 tok/s 不是 Graph 没吃到，优先查 int8 KV 的反量化代价与 `--gpu-clock-floor`（笔记本 5090 受功耗墙影响明显）。这项仍未定论。

## 11. 视觉 / 视频 / 音频全开通：换成带 vision 的 Muse 30B v4 产物（2026-12-26 22:10 实测通过）

目标：这一档不能再是"纯文字"。要真读图、真读视频，音频要能被听懂。

### 11.1 结论先行

| 模态 | 通道 | 实测 |
|---|---|---|
| 图片 | 模型原生视觉塔（`--vision --vision-residency overlay`） | 蓝色背景 + 黄色方块，答"蓝底黄块"正确 |
| 视频 | 模型原生视频输入（`--vision` 同时含 video，引擎自己抽帧） | 绿底红方块移动，答"绿背景 / 红方块"正确 |
| 音频 | 本地 ASR（管理器 `/api/transcribe`，FunASR paraformer-zh）→ 文字进 prompt | 6 s 语音 0.4 s 转出正确中文 |
| 上下文 | 512,000（KVMem：36,834 token 设备窗口 + 12 GiB 主机 KV 层） | `/v1/models` ctx=512000 |

音频说明要写清：NInfer 的 `input_modalities` 只有 `text/image/video`，**没有 audio 输入模态**。所以"音频可传"走的是本地转写，不是模型听声音。工作台对音频本来就是这条路（`app.js` 的 `transcribeAudio()`），这一档无需额外开关。

### 11.2 关键发现：2.0 引擎认 v4 容器

引擎二进制里那句判定是 `expected NInfer v3 or v4 entry magic` —— **v4 也能直接加载**，不必非找 v3。v4 的差别只在头部布局：

- 头 32 字节仍是 `b"NINFER" + 0x00 + 版本字节 + u64` + 16 字节摘要；
- 但 v4 把**对象名表和 TOC** 紧跟在头后面，manifest JSON 的偏移不再固定（本机这份在 228,972 处），且 provenance 写 `"converter":"ninfer-v4"`。
- 因此 `NInferManager.artifact_info()` 读到版本 ≥ 4 时改用 `_scan_manifest()`：在前 64 MiB 里找 `{"components"`，再用 `json.JSONDecoder().raw_decode()` 按长度解出整段 manifest。按 v3 的"偏移 32 读 jlen 字节"去读 v4 只会得到乱码（表现为 components 空、族判定掉 generic）。

### 11.3 权重来源（已落地，SHA256 已校验）

- 产物：`Muse-Glimmer-1.5-30B-Coder393-EfficientThink-Q3_LynnStyle.ninfer`
- 来源：ModelScope `merkyor/Muse-Glimmer-1.5-30B-Coder393-EfficientThink` 的 `NInfer/` 子目录（单文件 19,277,325,568 B，v4，components = text + vision + dflash2）
- 校验：SHA256 `275cbe558c1586b122d9016118ef01fa957aaa48049bbfb251d80fdc624567ce` 与仓库清单一致
- 落地：`ComfyUI/models/LLM/ninfer/Muse-Glimmer-1.5-30B-Q3Lynn.ninfer`（`models/LLM` 是指向 G 盘的 junction，权重不进 C 盘）

为什么不本地转：官方转换工具 `gguf-ninfer-tool-2.2.zip`（release asset，181,558,071 B，digest `f77db938…`）经 GitHub 直连超时、经 gh-proxy 多连接下载两次都不一致（大小对、SHA 错：`f487b1ba…`），单连接只有 ~48 KB/s。ModelScope 直取现成 v4 产物 4 分钟到手，省掉一次 5 GB 视觉分片 + 本机 800 s 转换。
另外：`meta-models/Muse-Glimmer-1.5-30B` 的视觉分片 `model-00012-of-00012.safetensors`（5,247,940,376 B，SHA256 `afabe749…eb43a`）当时下到了 `G:\BSAI-LLM-Ninfer-Models\muse_vision\`，原计划将来转"原版 Muse（非 Coder393）"时直接用。

> **已删除（2026-12-27）**：`G:\BSAI-LLM-Ninfer-Models` 整目录已清理（含这份 5.0 GB 视觉分片），回收 12.18 GB，G 盘可用 251.1 GB。
> 将来真要转原版 Muse，需按上面的 SHA 重新拉这份分片；当前在用的 Muse 30B v4 产物（`Muse-Glimmer-1.5-30B-Q3Lynn.ninfer`，19.28 GB，text+vision+dflash2）不受影响。

### 11.4 启动档位（自动，不写死）

`artifact_info()` 认出 v4 的 `components={text,vision,dflash2}` 后，`launch_profile()` 自己走 muse 分支并拼出：

```
--max-context 512000 --kv-dtype int8 --kvmem-budget 36834 --kvmem-gen-reserve 2048
--kvmem-host-mib 12288 --kvmem-keep --embedding-residency host --device-state-slots 0
--prefill-chunk 256 --vision --vision-residency overlay --vision-max-merged 16384
--spec dflash2 --draft-tokens 7 --draft-kv-dtype bf16 --no-thinking
```

档位名从 `2.x/muse/512K` 变成 `2.x/muse/512K/vision/dflash2`，管理器日志和 `/api/models` 的 label 都跟着变。

### 11.5 实测数据（本机 RTX 5090 laptop）

| 项 | 结果 |
|---|---|
| 加载 | 18 GB 产物，冷启动约 30~40 s 到 `/v1/models` ready |
| 显存 | 17,906 MiB / 24,463 MiB（含视觉塔 overlay、dflash2 草稿） |
| decode（单流，dflash2） | 46 tokens / 1.46 s ≈ **31.5 tok/s**（同机 Bonsai 27B 稠密档是 16 tok/s） |
| 首字 | 图片请求 TTFT 0.7 s 内出整句 |
| `/health`（8081） | `images:true, video:true, audio:true, max_context:512000` |
| `/v1/models` | `input_modalities:[text,image,video]`、`modalities.vision:true` |

工作台的黄色提示 `这一档没有开视觉通道（health.images=false）` 随之消失——那条提示是管理器 `_engine_health()` 按引擎实况合成的，不是写死的。

### 11.6 改动的文件（全部在插件内部）

- `strata_manager.py`：新增 `NInferManager._scan_manifest()`；`artifact_info()` 增 v4 分支（版本 ≥ 4 走扫描解析）。
- `Strata/serve/web/app.js` + `index.html`：ninfer 档卡片与快速按钮文案改为 `⚡ NInfer 2.0 · Muse 30B · 512K · 视觉+视频`，免得用户看到「KVMem 512K」以为还是纯文字档。
- 补丁本已同步：`bsai-patches/plugin-strata_manager.py`、`bsai-patches/serve-web-app.js`、`bsai-patches/serve-web-index.html`。

### 11.7 遗留

- `models/LLM/ninfer/` 里还留着 Bonsai 两个产物（`-v3.ninfer` 6.71 GB 可用、老 v2 `Ternary-Bonsai-2-27B.ninfer` 7.74 GB 引擎拒载）。要腾 7.7 GB 可以删 v2 那份，但没动用户文件。
- 这份产物是 Coder393 微调版（不是 meta 原版 Muse Glimmer）。要原版，等本地转换工具能拿到正确包（或换镜像）后用已下好的视觉分片重转。
- 音频是"转写进 prompt"，不是模型原生听音；若将来引擎支持 audio 输入模态，再在 `launch_profile()` 加分支。


### 11.8 启动器（2026-12-26 新增）

根目录新增 `BSAI_NInfer2.0服务.bat`，与 `BSAI_glimmer服务.bat` 同一套路，纯 ASCII + CRLF + 无 BOM（不改 `chcp`，控制台原样）：

1. `%~dp0` 起锚，优先 `Strata\`，否则取最近的 `Strata-*`；找不到 manager 直接报错退出。
2. 先 `call BSAI-Models-LinkSelfHeal.cmd` 修模型目录联接（有 `BSAI_LINKS_DRYRUN=1` 可只打印）。
3. 8081 已在跑 → `POST /api/switch {"model":"ninfer"}`；8180 秒内轮询 `/api/ready?port=0` 等 `ready:true`，然后开 `http://127.0.0.1:8081/workbench`。
4. 8081 没跑 → 直接 `cd Strata` + `python bsai_model_manager.py ninfer`，管理器自己起引擎、自己开页面。

之所以不探 8092 首页：NInfer 引擎只有 OpenAI 接口、没有网页，探 `http://127.0.0.1:8092/` 永远不 200；`/api/ready?port=0` 是让管理器报"引擎实际在哪个端口的 ready 状态"，端口由引擎自选（8092 起扫）。

实测两条路径：管理器在跑时 10 s 内回 ready 并开页面；冷启动（先杀管理器）约 70 s 到 ready，引擎起来后 `/health` 仍是 `images/video/audio` 全 true。


仓库里没有整合包根目录，所以启动器另存一份到 `bsai-patches/BSAI_NInfer2.0服务.bat`（与根目录那份逐字节相同）：换机/新克隆时把它拷到整合包根目录即可；`apply-patches.ps1` 不管这个文件，它只负责插件目录内的现网文件。


---

## 12. 工作台状态灯「Server not reachable」假警报（2026-12-26 晚）

### 12.1 现象与根因
工作台右上角常黄 `● Server not reachable`，但模型照常出字、图片照常被识别——是假警报。

- `Strata/serve/web/app.js` 的 `poll()` 每秒 `fetch("metrics")`（相对路径，页面在 `/workbench`，就打到管理器 8081）；
  `if (++metricsFailures === 3) setPill("error", "Server not reachable")`。
- 管理器**没有 `/metrics` 路由** → 一直 404 → 3 秒后必然翻红。Strata 各档的 serve 自带 `/metrics` JSON，只有 NInfer 档是管理器代管，才暴露这个洞。
- NInfer 引擎自己的 `http://127.0.0.1:<port>/metrics` 是 **Prometheus 文本**（`llamacpp:*` / `ninfer:*`），不是工作台要的结构。

### 12.2 修法：管理器侧加合成 `/metrics`
`Strata/bsai_model_manager.py`：

- 新增模块级 `_ENGINE_METRICS_LAST = {"pred": None, "at": 0.0, "model": "", "model_at": 0.0}`：
  用上一帧的 `tokens_predicted_total` 判断「正在吐字」还是「在读 prompt」，模型名 60 s 才问一次 `/v1/models`。
- 新增 `ManagerHandler._engine_metrics()`：拉当前引擎的 Prometheus 文本，翻译成前端认识的 JSON
  （`live.state` / `live.tok_s` / `live.queued` / `engine.*` / `history.*`），缺的键前端都有默认值；
  引擎没起或连不上也回 200 + `error` 字段，状态灯不会再因为一次异常翻红。
- `do_GET` 在 `/health` 之后加 `elif parsed.path == "/metrics": self._engine_metrics()`。
- 状态判定：`llamacpp:requests_processing > 0` 且 `tokens_predicted_total` 相比上一帧有涨 → `generating`；只收不发 → `reading`；否则 `idle`。

### 12.3 实测
| 项 | 结果 |
| --- | --- |
| `GET http://127.0.0.1:8081/metrics` | 200，`{"live":{"state":"idle","tok_s":99.8,...},"engine":{"model":"Muse-Glimmer-...","version":"NInfer 2.0",...},"history":{...}}` |
| 空闲态 | `state=idle`，`tok_s` 保留上一轮 decode 速度 |
| 长回复中途 | 每秒采样均为 `state=generating`，`out` 68→109→153→189→223→261，`tok_s` 37.6–39.5；结束回 `idle` |
| 首 token 阶段 | `requests_processing=1` 且 `predicted` 不涨 → `reading` |
| 快问快答（46 tok） | 2 s 内结束，来不及采到 generating（正常，非故障） |

顺带确认：本轮 dflash2 投机解码 decode 实测 **37.6–39.5 tok/s**（早前记录 31.5 tok/s 是短回复含 prefill 摊薄），与 1.x 日志的 39.6 tok/s 量级一致。

### 12.4 关于回答里的 `Thinking…` 块
- 引擎启动参数带 `--no-thinking`，但那是**默认值**；工作台请求体固定带 `reasoning_effort: settings.thinking`（`app.js` 的 `DEFAULTS.thinking = "high"`），请求级参数会覆盖启动默认。
- 因此出现 Thinking 折叠块是工作台「思考等级 = 高」的预期行为，不是引擎故障；把页面里的思考等级调到「关/自动」即可消失，无需改引擎。
- 若希望 ninfer 档默认不思考，可在 `app.js` 里把 `DEFAULTS.thinking` 按档降级（尚未实施，等口径确认）。

### 12.5 改动文件
- `Strata/bsai_model_manager.py`（live）+ `bsai-patches/serve-bsai-model-manager.py`（补丁本同步，`apply-patches.ps1 -Check` 全绿、exit 0）
- 本节文档。
