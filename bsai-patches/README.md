# BSAI-LLM-Strata 补丁清单

这个目录存放本插件对 Strata 运行时 / 工作台前端 / 管理器所做的**全部改动**。
Strata 升级或重装会把现网文件覆盖回官方版，覆盖后跑一次 `apply-patches.ps1` 即可恢复。

## 文件对照

| 补丁文件 | 回写目标（相对插件根） |
| --- | --- |
| `plugin-strata_manager.py` | `strata_manager.py` |
| `plugin-basalt_ui_proxy.py` | `basalt_ui_proxy.py` |
| `serve-bsai-model-manager.py` | `Strata\bsai_model_manager.py` |
| `serve-server.py` | `Strata\serve\server.py` |
| `serve-server-0175.py` | `Strata-0.1.75\serve\server.py`（Qwen4 `.strata` 独立运行时，8086） |
| `tools-qwen4_tokenizer.py` | `Strata-0.1.75\tools\qwen4_tokenizer.py`（tokenizer 四件套生成器） |
| `serve-web-app.js` | `Strata\serve\web\app.js` |
| `serve-web-index.html` | `Strata\serve\web\index.html` |
| `serve-web-bsai-logo.png` | `Strata\serve\web\bsai-logo.png` |
| `Strata-setup.py` / `Strata-requirements.txt` / `Strata-tools-ddg_websearch_mcp.py` | `Strata\` 下同名文件 |

## 2026-12-07 本轮改动（必读）

### 1. 8084 点模型「打不开」——`--no-webui` 换成 `--path`

`strata_manager.py` 里 `Qwen4Manager.ensure_running()` 的启动参数：

```
--jinja --parallel 1 --path QWEN4_WEB_DIR --alias QWEN4_DEFAULT_ALIAS
```

`--no-webui` 会让 `127.0.0.1:8084/` 直接 404，工作台上的模型按钮点进去就是空白页。
改成 `--path Strata\serve\web` 后，8084 根路径就是 BSAI Workbench（同一套皮肤），
`/v1` 仍由 llama-server 原生提供，`QWEN4_WEB_DIR` 定义在 `QWEN4_DRAFT_MAX` 之后一行。

### 2. Basalt 启动失败两连——内存与显存保留

- `bsai_model_manager.py` 的 `basalt` 分支：杀完 strata/deepseek/flint 之后补调
  `_stop_qwen4_engines()`。8084/8086 的 Qwen4 常驻会吃掉 18~33 GB 内存，
  不释放就是 `RAM ran out loading (934 MiB free)`。
- `strata_manager.py` 的 `BasaltManager.build_config()`：`vram-reserve-mib` 由 700 降到 256。
  700 MiB 时 24 GB 卡上 KV 池只剩 751 MiB，16K 上下文要 938 MiB，引擎直接拒载；
  降到 256 后 KV 池够用，`Qwen3.8-27B-QUASAR-NVFP4.basalt` 可以 ctx=16384 正常加载。

### 3. 页面「裸奔」——静态资源 404（本轮第二次修）

工作台的 `index.html` / `app.js` 把资源写成 `web/tokens.css`、`web/app.js`、`SPRITE="web/sprite.svg"`，
那是给 Strata 引擎 `/web/` 挂载点用的。两个后端都不认这个前缀，于是 CSS/JS 全 404，
页面变成一堆灰块 + 裸文字（看起来像「打不开」）：

- 8084（llama-server `--path`）：只能把目录挂根，`/web/tokens.css` 找不到。
  改成 `build_llama_web_dir()` 在每次启动前生成 `Strata\serve\web_llama`（自动从 `serve\web` 复制并去掉 `web/` 前缀，
  源文件变新会自动重建），`--path` 指向它。
- 8087（`basalt_ui_proxy.py`）：`WEB_DIR` 本身就是 web 目录，加了剥 `web/` 前缀的逻辑。

### 4. `/wait` 等待页假跳转 + 超时太短

原来用 `fetch(url, {mode:"no-cors"})` 探测引擎，503 也会当成功 → 立刻跳到还没就绪的 8084/8087，
用户看到空白页。改为同源 `/api/ready?port=NNNN`（由 8081 服务端 urllib 探 `/v1/models` 是否 200），
探测 60 次失败说明引擎真失败才提示；重试上限从 90 次（3 分钟）提到 300 次（10 分钟），
Basalt 冷启动 3 分钟以上也能等到。Basalt 探测端口用 8088（8087 是代理，引擎没起来它也回 200）。

### 5. 「点模型没反应」——显存被孤儿引擎攥住（本轮最隐蔽的一个）

切模型时管理器只按端口杀进程，`strata.exe` / `strata-vision.exe` 有时会变成孤儿：
端口已释放，显存还占着（实测一次泄漏 **19.6 GB**，`nvidia-smi` 从 20398 MiB 降到 779 MiB 就是杀它俩之后的数）。
新引擎要 16~18.5 GB 时就 alloc 失败，日志里是
`the KV pool's 0 MiB do not hold one conversation of the whole context (938 MiB)` 或干脆静默退出。

修法：`strata_manager.py` 新增 `clear_orphan_engines()`，在 `BasaltManager.ensure_running()`
和 `Qwen4Manager.ensure_running()` 开头调用 —— 按镜像名清掉两类残骸，再轮询 `nvidia-smi`
直到空闲显存 ≥ 12 GB（最多等 90 秒）才继续启动。

顺带修 `bsai_model_manager._find_llama_server()`：它原来只在整合包根下找
`BSAI-llama.cpp/llama-server.exe`，而实际装在 `ComfyUI\custom_nodes\BSAI-llama.cpp\`，
导致点 Flint 时控制台抛 `FileNotFoundError`（thread start_strata）。现在两条路径都找。

### 6. 附件「打不开图片、视频」——预览加灯箱

`serve\web\app.js`：

- 输入框上方的附件 chip 现在对图片/视频渲染 34px 缩略图，点一下弹全屏灯箱（`openMedia` / `closeMedia`，
  点背景或 Esc 关闭）；视频用 `<video controls autoplay>` 播放，附件本身保留 `blob:` URL 可直接播。
- 聊天记录里的图片同样可点开放大。
- 纯文本模型（如 8086 Qwen4 `.strata`，`health.images=false`）以前是直接拒绝挂图
  （`Pictures are off`），现在允许挂上用于查看，只是发送时不再带 `image_url`，
  并在发送时提示「Picture not sent」。判定放在 `apiMessages()` 里，避免请求被引擎 400。
- 视频关键帧抽取逻辑不变，额外多挂一个可播放的视频条目；历史保存补了 `videos` 字段。

### 7. 端口布局（改完对照一眼）

| 端口 | 用途 |
| --- | --- |
| 8080 | Strata Qwen3.8 工作台 |
| 8081 | BSAI 模型管理器（`/api/models` `/api/switch` `/wait`） |
| 8082 / 8083 / 8085 | Flint / DeepSeek / Nemotron |
| 8084 | Qwen4-35B-A3B GGUF（llama-server，页面 = BSAI Workbench） |
| 8086 | Qwen4-35B-A3B `.strata`（strata-q4-lite） |
| 8087 | Basalt 的 BSAI 工作台代理（静态页 + `/v1` 反代） |
| 8088 | Basalt 引擎本体（内部） |

## 注意

`ComfyUI\models\LLM` 是指向 `G:\BSAI-ComfyUI-intel-XPU-GPU-NPU-aki\ComfyUI\models\LLM` 的联接。
通过 C 盘这条路径删文件会「成功但删不掉」（停在待删除），清理模型目录请直接走 G 盘真实路径。
## 8. Qwen4 看图（--mmproj 视觉塔）

`Qwen4Manager.find_mmproj()` 按顺序找 `mmproj-*.gguf`：模型同目录 → `models/LLM/Qwen4-35B-A3B-Strata/` → `models/LLM/`（文件名带 qwen4 的优先）。找到就自动加 `--mmproj`，也可用环境变量 `BSAI_QWEN4_MMPROJ` 指定。

本机实际命中的是 `models\LLM\Qwen4-35B-A3B-Strata\mmproj-Qwen4-35B-A3B-BF16.gguf`（0.84 GB）。挂上后 8084 直接用 OpenAI 格式带图对话即可，实测能读出图片上的文字与背景色。

llama-server 的 `/health` 只有 `{"status":"ok"}`，页面没法从它判断视觉能力，所以 `build_llama_web_dir()` 会往静态目录写 `bsai-capabilities.json`（`{"images":true,"model":"..."}`），`app.js` 的 `loadHealth()` 在 `typeof health.images !== "boolean"` 时读这个文件回填。第一次启引擎后需要重建一次静态目录：

```powershell
python -c "import strata_manager as sm; sm.build_llama_web_dir(force=True)"
```

端口能力现状：8084（llama-server + mmproj）可看图；8086（`.strata` 的 strata-q4-lite）2026-12-07 起已接读图，见下节；8087 Basalt 支持 `--vision`（需 FFmpeg，本机已装 8.1.1），但 21 GB 权重下显存更紧，默认不开。

## 9. Qwen4 `.strata` 独立路线读图（8086，2026-12-07）

8086 的 `strata-q4-lite` 独立宿主读图要求引擎 **≥ 0.1.75**（`ENGINE_FEATURE_MIN["vision"]="0.1.75"`）；旧 0.1.74 不认 `--vision`，遇到直接 exit 2。本轮把 q4_lite 引擎升级到 **0.1.75.1**（官方 `install-file` 离线安装，签名+哈希校验，旧版保留可回滚），视觉分片走包内 `Qwen4-35B-A3B-Vision.strata`（不是 GGUF 路线的 `mmproj-*.gguf`）。

代码改动：

- `strata_manager.py`
  - `find_engine`：收集全部候选 exe，读同目录 `engine-component.json` 版本号按元组择优取最新，walk 深度上限放宽到 4（覆盖 `engines\shapes\q4_lite\engine\<ver>-...` 深层布局）。
  - `build_config`：`info["vision"]` 存在时追加 `--vision <Vision.strata 路径>`。
  - `ensure_running`：子进程环境注入 `STRATA_COMPONENTS_DIR=<插件 engines>`，版本扫描/组件清单才找得到新包。
- `Strata-0.1.75\serve\server.py`（镜像 `serve-server-0175.py`）
  - `has_vision()` 的家族 OR 列表补入 `self.q4s`：此前只列了 hy4 / inkling / ling32，独立 q4-lite 即便 INFO 行上报 `images=1` 也被判成不可读图，`/health` 恒为 `images:false`。

实测：`/health` 与 `/v1/status` 均 `images:true / vision.enabled:true`；发一张红圆+蓝方测试图，模型正确答出「圆形（红色）和矩形（蓝色）」，日志 `[vision] 1 picture(s), 256 picture rows, encoded in 4.30 s (gpu)`；纯文本对话回归正常。

## 9. 各引擎视觉能力对照（2026-12-08 实测）

| 端口 | 引擎 | 视觉通道 | 状态 |
| --- | --- | --- | --- |
| 8084 | Qwen4-35B GGUF（llama.cpp） | `--mmproj mmproj-Qwen4-35B-A3B-BF16.gguf` | 可用，实测读出图中文字与背景色 |
| 8087/8088 | Basalt（qwen3.8-27b） | `--vision cpu`（默认开，`BSAI_BASALT_VISION=0` 可关） | 可用；GPU 编码器会把 KV 池挤成 0 MiB，必须 cpu。视频需 venv 内 avformat dll，当前未装 |
| 8080 | Qwen3.8-Flash-Next Q2_0/IQ2_XS/IQ3_XXS/IQ3_S（strata.exe） | 配置 `vision.mmproj` = `models\LLM\Qwen3.8-Flash-Next\mmproj-Qwen3.8-Flash-Next-BF16.gguf` | 可用，Q2_0 与 IQ3_S 实测读出图中文字（白底蓝字 `XYZ-999`）。**不要用 LLM 根目录的 `mmproj-BF16.gguf`**（宽度 2560，与 Qwen3.8 不匹配，报 `bad embeddings file`） |
| 8083 | DeepSeek V4.1（strata-dsv41） | 配置可加 `vision` 段 | 阻塞：分片 00006 缺失，模型本身加载失败，先补权重 |
| 8086 | Qwen4-35B-A3B .strata（strata-q4-lite 0.1.75.1） | `--vision Qwen4-35B-A3B-Vision.strata` | 可用；图片请求只能单槽跑，`build_config()` 自动给 `--parallel 1`（`BSAI_QWEN4S_PARALLEL` 可调），代价是文本并发从 16 降到 1 |
| 8082 | Flint 40B（llama.cpp） | 无 | Flint 是纯文本 coding MoE（Apache 2.0），官方仓库没有发布 mmproj；挂别的模型的视觉塔会架构不匹配 → 保持纯文本，UI 显示黄条提示 |

排查记录（2026-12-08）：此前把 8080/8086 判成"图片没进模型"是**误判**——测试图 `temp\vision_test.png` 本身就是「白底 + 红圆 + 蓝方」，模型的回答一直是对的。重新用一张明确带文字的图（`temp\vision_test2.png`，白底蓝字 `XYZ-999`）复测，8080 Q2_0 / IQ3_S 与 8086 全部正确读出文字与配色，视觉链路本身没有问题。8080 唯一致命项是 mmproj 用错（根目录宽度 2560 那份）。

Basalt 的 `--vision` 参数必须带值（`off|dynamic|cpu|GPU序号`），只写 `--vision` 会报 `use one of off, dynamic, cpu or a GPU number`。strata_manager 里已改成布尔值自动展开成 `dynamic`，管理器默认显式传 `cpu`。

切换模型时管理器此前不会先释放别的引擎，8087 的 Basalt 会和 8080 抢显存（专家缓存被压到 0、KV 池不够）。已在 Strata 分支启动前调用 `clear_orphan_engines()`。`/api/switch` 现在也接受小写键名（`q2_0` → `Q2_0`）。
