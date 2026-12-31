# 引擎 Seppia 0.8.6 接入（2026-12-28）

按 B 站教程《seppia 完胜 strata 和 llama.cpp，Qwen4-35B-A3B 最强引擎？》（BV11hStzbEKv，2026-12-27 发布）把 sfumato-ai 的 **seppia** 加进 BSAI 全家桶与 BSAI 工作台，档位键 `seppia`。它和前几档的区别：**不是 llama.cpp 系**，C++20/CUDA 单二进制，直读 GGUF，MoE 专家按需从 pinned host RAM 上翻，KV 可量化到 seal2，自带 DFlash2 投机草稿，OpenAI `/v1` 兼容 + 自带聊天页。

## 一、定位与端口

| 项 | 值 |
| --- | --- |
| 档位键 | `seppia`（别名 `sfumato` / `sfumato-ai` / `seppia:qwen4` / `seppia_gguf`） |
| 引擎本体 | `engines\seppia-0.8.6\bin\seppia.exe`（v0.8.6，CUDA 13.4 / sm_120a） |
| 引擎端口 | **8094**（`/v1`、`/health`、自带页） |
| 工作台端口 | **8093**（`seppia_ui_proxy.py`：复用 Strata 皮肤 + `/v1` 反代 8094 + `/metrics` 合成 JSON） |
| 默认上下文 | 32768（`BSAI_SEPPIA_CTX` 可改；24 GB 卡实测见第五节，128K 会掉到 35 tok/s） |
| KV 量化 | `seal2`（`BSAI_SEPPIA_KV` 可改 bf16/fp8/int8/k8v4/int4/fp4/tq4/tq3/seal4/seal42/seal3/seal2） |
| 投机解码 | `--drafter dflash2 --drafter-path <models>\LLM\Qwen4-35B-A3B-Seppia\DFlash2`（`BSAI_SEPPIA_DRAFTER` 可改 auto/none/mtp） |
| 默认权重 | `ComfyUI\models\LLM\UD-Q4_K_S\Qwen4-35B-A3B-UD-Q4_K_S-00001-of-00002.gguf`（21.1 GB 两片装，第二片是 PLE 表，走主机内存） |

权重扫描顺序：`Qwen4-35B-A3B-Seppia`（放 `*-00001-of-00002.gguf` 或单文件 IQ4_XS 都认）→ `UD-Q4_K_S`（本机已有，默认用它）。`BSAI_SEPPIA_MODEL_DIR` 可强制指定。

## 二、引擎发布包与落地

| 项 | 值 |
| --- | --- |
| Release | `https://github.com/sfumato-ai/seppia/releases/tag/v0.8.6` |
| 资产 | `seppia-windows-x86_64-cu134.zip`，848,696,483 B |
| 包内 | `bin\seppia.exe`（836 MB）+ `cublasLt64_13.dll`（493 MB）+ `cudart64_13.dll` + MSVC 运行库 |
| 解压落点 | `engines\seppia-0.8.6\`（`.gitignore` 已覆盖 `engines/`，换机需重下） |

`seppia.exe --version` → `seppia v0.8.6`；`seppia doctor` 实测：

```
gpu     RTX 5090 Laptop GPU (sm_120a) | 22.6 GB / 23.9 GB free | untested | 896 GB/s
build   CUDA 13.4 | l2_hints=on | driver 13.5 | runtime 13.5 | sm120a | pdl
host    38.1 GB / 63.5 GB free RAM
```

（`untested` 是上游对该卡型的白名单标记，不影响跑；`--profile` 里 3090/4090/5090 三档，24 GB 卡走 `auto`。）

内存规划 dry-run（`serve <gguf> --gpu-plan --ctx 131072 --quant kv=seal2 --embed-host`）：

```
GPU Memory Plan: FEASIBLE
  kv_format=seal2 ctx=131072 embed_host=on spill_mode=hybrid expert_backing=pinned_ram
  residency: spilled (3/40 VRAM, 7.6%)
  spec: MTP-2 (q4 | auto)
  host_ram: expert_pinned=18.00 GiB, kv_budget=0.48 GiB, ple=10.73 GiB
  gpu[0]: static=3.51 GiB, experts=1.43 GiB (781 slots), kv_init=80.0 MiB, scratch=1102.3 MiB, floor=1280.0 MiB, est_free=1.25 GiB
```

即：**24 GB 卡上 Q4_K_S 两片装 + 128K ctx 是可行的**，代价是 18 GiB 专家驻留主机内存 + 10.73 GiB PLE 走 RAM（本机 63.5 GB 内存够）。

## 三、CLI 口径（以 `serve --help-all` 为准，勿凭教程猜）

- `MODEL` 是**位置参数**，不是 `--model`：`seppia serve <gguf> --host --port ...`
- 端口默认 8003，我们显式 `--host 127.0.0.1 --port 8094`
- `--embed-host` 裸写即 on（embedding 表 + PLE 放 pinned host RAM）
- `--quant kv=seal2` 与 `--ctx`、`--max-queue` 独立
- `--drafter {auto,none,dspark,dflash2,mtp,suffix,hybrid}`；`--drafter-path` 默认找 `<MODEL>/dflash2` 或 `<MODEL>-DFlash2`，我们显式指向 DFlash2 目录
- 另有 `--vram-budget`、`--kv-resident`、`--kv-disk`、`--moe-host-budget`、`--spill-mode`、`--profile {auto,3090,4090,5090,none}`

最终 argv（管理器生成的 `hint` 与之一致）：

```
seppia.exe serve <...-00001-of-00002.gguf>
  --host 127.0.0.1 --port 8094
  --embed-host
  --quant kv=seal2
  --ctx 131072
  --max-queue 32
  --drafter dflash2 --drafter-path <models>\LLM\Qwen4-35B-A3B-Seppia\DFlash2
```

## 四、改动落点

| 文件 | 改动 |
| --- | --- |
| `bsai-patches\plugin-strata_manager.py`（正本）→ `strata_manager.py` | 引擎白名单 `seppia.exe`；端口表补 8093/8094；`SeppiaManager`（engine_versions / engine_exe / model_dir / main_gguf / drafter_dir / quant_label / build_argv / health / models / chat / profile / ensure_running / stop / _ensure_proxy / _kill_ports）；`stop_all_running_engines` 加 `("BSAI Seppia", SeppiaManager, 8094)` |
| `bsai-patches\serve-bsai-model-manager.py` → `Strata\bsai_model_manager.py` | `MODELS["seppia"]`、`seppia_model()`（读 `SeppiaManager.profile()`）、能力自检 `seppia`、别名解析、`_ENGINE_PORTS`/`_TARGET_ENGINE_EXES`/`_current_engine_port`、切走时 `SeppiaManager.stop()`、`start_strata` 的 seppia 分支（先查 ready → ensure_running → 等 8094 → `_finish_switch(..., 8093)`）、`_wait_free_ram(6144)` |
| `bsai-patches\plugin-seppia_ui_proxy.py`（新建）→ `seppia_ui_proxy.py` | 8093 站：Strata 皮肤静态页 + `/v1/*`、`/health` 反代 8094（SSE chunked 透传）+ `/metrics` 合成 JSON（工作台 app.js 要 JSON，不是 Prometheus 文本；GPU 走 nvidia-smi 九字段，CPU 走 psutil，t/s 由真实 completion_tokens/耗时现算） |
| `bsai-patches\serve-web-app.js` → `Strata\serve\web\app.js` | `MODEL_PORTS` / `MODEL_LAND` 加 `seppia: 8093`；`BS_MODELS` 加 `🐚 Seppia · Qwen4-35B-A3B GGUF`；“未下载权重”名单加 seppia |
| `bsai-patches\serve-web-index.html` → `Strata\serve\web\index.html` | 左侧快捷按钮 `data-model="seppia"`（橙色）+ About 模型卡片 |
| `BSAI_ComfyUI_Nodes\BSAI_QwenNodes.py` | backend 下拉加 `BSAI Seppia HTTP (Qwen4-35B-A3B GGUF 最快档 @127.0.0.1:8093)`；`_BSAI_SeppiaHTTPBackend`；形状档循环注册 `("BSAI Seppia", SeppiaManager, ..., "Qwen4-35B-A3B-Seppia")` |
| `BSAI-ComfyUI-Magi-2\magi2_constants.py` | `LLM_PRESETS` 加 `"Seppia · Qwen4 (8093)": "http://127.0.0.1:8093/v1"` |
| `BSAI_Seppia服务.bat`（整合包根，新建） | ASCII/CRLF/无 BOM，相对路径，起 8081 管理器并把 `seppia` 作为初始档 |
| `bsai-patches\apply-patches.ps1` / `README.md` | 补丁映射 + 能力自检 `"seppia"` + 文件对照行 |

`apply-patches.ps1 -Check`：除 Strata-0.1.82 的 `webfiles*/qwen4_tokenizer`、`Strata\setup.py/requirements.txt`（上游本就没有）外全部“已一致”，管理器能力自检输出含 `seppia`。

## 五、实跑验收（2026-12-28，RTX 5090 Laptop 24 GB）

引擎本体 8094 直接实测（Qwen4-35B-A3B UD-Q4_K_S 两片装 + kv=seal2 + DFlash2）：

| 上下文 | 专家驻留 | 稳态吞吐（max_tokens=620，读 usage） | 加载耗时 | 显存 |
| --- | --- | --- | --- | --- |
| **32768（默认）** | 222/256 槽 × 40 层，全驻留 | **186–188 tok/s**（3.3 s 出 620 tok） | 71.5 s（页缓存热）/ 92.4 s | 21.8–22.6 GiB |
| 131072 | 73/256 槽，专家每步从 pinned RAM 翻页 | **34.9–35.0 tok/s**（17.7 s 出 620 tok） | 71.5 s | 11.3 GiB |

口径说明：`/v1/chat/completions` 非流式，t/s = `usage.completion_tokens / 墙钟耗时`（含 prefill）。默认开思考时 `reasoning_tokens` 也计入 completion（400 tok 里有 267 是思考），工作台/节点走 `reasoning_effort=off` 关掉。视频里「3080-20G 跑 IQ4 300 t/s」是更小的权重 + 更短 ctx 的口径，本机 24 GB 上不要拿那个数当验收线。

8000 token 级长文仍可用 128K：`BSAI_SEPPIA_CTX=131072`，接受 35 tok/s。

**三个必须记住的坑（都在这台机器上踩过）**
1. **显存回收是异步的**：上一档引擎刚被杀就起 seppia，它会按「只剩 1 GB 空闲」规划专家槽，最后 `memory admission denied ... shortfall` 直接退出。现在 `_wait_gpu_free()` 先等 ≥20 GB 空闲（最多 240 s），并对 `memory admission denied / insufficient VRAM` 自动重试一次。
2. **ComfyUI 在渲染时别切**：渲染占着几 GB，硬切两边都炸；现在会直接回人话「显存不够：当前只有 XXXX MiB 空闲」，不动显存。
3. **日志只认 `_logs\seppia-<quant>.log`**：正常收尾是 `seppia serve: ready model=qwen4-35b-a3b ready_s=...`；没有这一行就没起来。

工作台代理 8093 单跑已验证：`GET /` 200（60 KB BSAI 皮肤）、`/metrics` 字段齐（live / hardware / hardware_static / engine / history / requests / totals）、引擎没起时 `/health` 与 `/v1` 如实 502，不编数据。

## 六、坑与对策（本机现场取证）

| 现象 | 根因 | 现在的处理 |
| --- | --- | --- |
| `[error] memory admission denied (kind=0 … free=1.458 GB floor=1.476 GB owned=21.97 GB shortfall=18 MB)` 后进程静默退出 | 引擎不给 `--vram-budget` 时按「当前空闲」把卡吃满，admission 检查差十几 MB | 启动前按 `nvidia-smi 空闲 − 2048 MiB` 下发 `--vram-budget <N>gb`；`BSAI_SEPPIA_VRAM_BUDGET=20480` 可固定，`off` 可关闭 |
| 上一档刚退出就切过来必失败 | WDDM 下显存异步释放（几分钟） | 先等 ≥ `BSAI_SEPPIA_MIN_FREE_MIB`（默认 20000）空闲，最多 240 s，超时给一句「显存不够：当前只有 X MiB 空闲」 |
| ComfyUI 正在渲染时切换互相顶掉 | 一张 24 GB 卡装不下 21.8 GB 模型 + 渲染 | 门槛没过就直接拒绝，不去动对方的显存；渲染完再点 |
| 切换遮罩停在「正在切换…4 分钟」 | 引擎起不来时管理器仍在 `wait_for_engine` | 引擎进程一旦退出立刻判失败，把引擎日志尾 500 字拼进 `RuntimeError`，遮罩显示原因 |

## 七、换机落地清单

1. `git pull` 拿代码/补丁 → `apply-patches.ps1` 回写现网。
2. 引擎：从 release 下 `seppia-windows-x86_64-cu134.zip`（CUDA ≥13.0 驱动）解压到 `engines\seppia-0.8.6\`，产物应在 `bin\seppia.exe`。
3. 权重：`ComfyUI\models\LLM\Qwen4-35B-A3B-Seppia\`（IQ4_XS 单文件或 `-00001-of-00002.gguf` 两片装）或沿用已有 `UD-Q4_K_S\` 两片装；DFlash2 草稿放 `Qwen4-35B-A3B-Seppia\DFlash2\`（`model.safetensors` + `config.json`，约 790 MB）。
4. 显卡：24 GB 跑 Q4_K_S + 32K（默认，~187 tok/s）；要 128K 就把 `BSAI_SEPPIA_CTX=131072`，接受 ~35 tok/s；12–16 GB 建议换 IQ4_XS 单文件 + `BSAI_SEPPIA_KV=fp8` + `BSAI_SEPPIA_CTX=16384`。
5. `_logs\seppia-<quant>.log` 是唯一现场；报 `insufficient VRAM for minimum live slots and requested context` 就先关掉别的引擎/ComfyUI 占卡。

## 八、视觉与听觉（2026-12-30 开通）

### 视觉（图片）
- Qwen4-35B-A3B 本身是 VLM，视觉塔走独立 mmproj 侧车；Seppia 0.8.6 用 `--vision <mode> --vision-path <mmproj-*.gguf>` 挂视觉塔，`mode` 默认 `dynamic`（按需流式，首图才上显存；`resident` 常驻）。
- 侧车本机复用 `models\LLM\Qwen4-35B-A3B-Strata\mmproj-Qwen4-35B-A3B-BF16.gguf`（861 MB，不重复下载）；`.strata` 是 Strata 私有格式，seppia 不认，已排除。
- **视觉塔加载量化（24GB 卡必开）**：BF16 侧车 861MB 直接上显存，发图 prefill 会撞 `vram_reclaim: request exceeds configured VRAM limit` 准入门。默认 `--quant vision=w4a8`（上游 24GB 卡带视觉实测整机 20.6 GiB）；环境变量 `BSAI_SEPPIA_VISION_QUANT` 可改 `fp8/int8/int4/nvfp4/w4a8`，`off/bf16/auto` 退回不压量化。实测 w4a8 后整机占用 20.83/23.86 GiB、165.9 tok/s。
- 环境变量：`BSAI_SEPPIA_VISION`（`auto`/`off`/`0` 强制纯文本）、`BSAI_SEPPIA_VISION_PATH`（手指侧车文件）、`BSAI_SEPPIA_VISION_MODE`（默认 `dynamic`，可选 `resident`）、`BSAI_SEPPIA_VISION_QUANT`（默认 `w4a8`）。
- 能力上报：引擎 `/v1/models` 在模型对象**顶层**返回 `input_modalities:["text","image"]`；代理 8093 的 `/health` 补 `images` 布尔。管理器与工作台解析都加了顶层字段兜底，不再误报 `health.images=false`。
- ComfyUI 多模态节点把 Seppia 归为 HTTP 后端（非纯文本），图片转 data URL 后原样透传，节点侧无需另开开关。

### 听觉（音频）
- Seppia 二进制**没有音频模态**（help 全文无 audio/speech/whisper/asr），不做 input_audio 直传。
- 听觉理解沿用既有本地链路：工作台/节点先把音频交管理器本地 ASR（FunASR paraformer-zh，失败退 Whisper）转成文字，作为消息正文发给 LLM；波形图另以图片附件形式交给视觉通道。纯音乐/音效 ASR 框不到人声时，依据波形图分析节奏、音色、动态。
- 因此「听觉」在 Seppia 档 = 本地 ASR 文本 + 波形图（视觉），不需要引擎侧另开音频通道。

## 九、启动提速：PLE 表 mmap（2026-12-31 实测）

- PLE n-gram 表 10.73 GiB，引擎默认 `ram` 逐片 pin 进 host，冷启动这一段约 42s；改 `--ple-io mmap` 按需映射，本机 5090 Laptop 实测：
  - PLE 阶段 **0.4s**（ram 42s）；ready **89.4s**（ram 121s，净省约 32–41s）。
  - 解码未掉速：tok/s **162.2**（ram ~135）；owned **19.34GB**（ram 19.88GB），显存还略低。
- 管理器默认 `BSAI_SEPPIA_PLE_IO=mmap`；要回退钉装（个别机器 mmap 缺页抖）设 `BSAI_SEPPIA_PLE_IO=ram`。可选值 `auto/direct/mmap/ram`。
- 其余启动耗时主要是专家槽填充（读 GGUF + 钉 18.39GB host，带宽活），flag 空间小；再要压启动只能拿投机解码/图回放/长上下文换（关 dflash2、关 CUDA Graph、ctx 降 16384），不作为默认。

