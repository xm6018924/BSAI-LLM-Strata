# BSAI-LLM-Strata 补丁清单

这个目录存放本插件对 Strata 运行时 / 工作台前端 / 管理器所做的**全部改动**。
Strata 升级或重装会把现网文件覆盖回官方版，覆盖后跑一次 `apply-patches.ps1` 即可恢复。

> 命名口径：这张「超级 ComfyUI 画布」统一叫 **BSAI Super Canvas**（英文场景：仓库名、代码标识、PR 说明）；
> 面向用户的中文场景统一写 **BSAI Super Canvas超级画布**（工作台左侧菜单、页面标题、ComfyUI 侧栏、
> 启动器文件名 `BSAI Super Canvas超级画布.bat`）。不要再出现「BSAI 画布」这种旧叫法。
>
> 侧栏文案口径（2027-01-02）：工作台左侧菜单项与模型快捷按钮一律走**短名**——菜单项只写
> `BSAI Super Canvas`；DeepSeek 三档写 `DeepSeek V4.1-1214dspark / -1214pro / -1214stream`
> （量化 2.00 bpw、专家数、流式等长说明只留在 `hint` 悬停里）；`Muse Glimmer30B NSFW`、
> `Ninfer 2.0 - Muse 30B · 512K`。画布页内标题仍用全名。

## 文件对照

| 补丁文件 | 回写目标（相对插件根） |
| --- | --- |
| `plugin-strata_manager.py` | `strata_manager.py` |
| `plugin-basalt_ui_proxy.py` | `basalt_ui_proxy.py` |
| `plugin-seppia_ui_proxy.py` | `seppia_ui_proxy.py`（Seppia 的 BSAI 工作台代理，8093 → 引擎 8094） |
| `serve-bsai-model-manager.py` | `Strata\bsai_model_manager.py` |
| `serve-server.py` | `Strata\serve\server.py` |
| `serve-server-0175.py` | `Strata-0.1.78\serve\server.py`（Qwen4 `.strata` 独立运行时，8086） |
| `serve-webfiles.py` | `Strata-0.1.78\serve\webfiles.py`（BSAI 共享皮肤 locales/vendor 回退） |
| `tools-qwen4_tokenizer.py` | `Strata-0.1.78\tools\qwen4_tokenizer.py`（tokenizer 四件套生成器） |
| `serve-web-app.js` | `Strata\serve\web\app.js` |
| `serve-bsai_canvas_launch.py` | `Strata-<版本>\serve\bsai_canvas_launch.py`（「BSAI Super Canvas超级画布」按相对路径启动器拉起 ComfyUI） |
| `serve-web-index.html` | `Strata\serve\web\index.html` |
| `serve-web-bsai-logo.png` | `Strata\serve\web\bsai-logo.png` |
| `Strata-setup.py` / `Strata-requirements.txt` / `Strata-tools-ddg_websearch_mcp.py` | `Strata\` 下同名文件 |

## 2027-01-02（四）画布入口不再加载任何推理模型：8089 改 `--lazy`，只留工作台界面

**问题**：双击 `BSAI Super Canvas超级画布.bat` → 看门狗 `scripts\open_canvas_workbench.ps1` 的 `WorkbenchBat` 默认是 `BSAI_glimmer-NSFW服务.bat` → 8081 的 `bsai_model_manager.py glimmer-nsfw` 把 **Muse-Glimmer 30B NSFW（IQ3_S / ctx 131072 / vision gpu）** 整颗加载起来。实测总显存 24463 MiB、**used 19690 / free 4448**，而进门只是要看画布页 —— 这一个模型把 Seppia 档（准入 6144 MiB）挤到只剩 5827 MiB，差别 317 MiB 就整条工作流 `ConnectionError`，ComfyUI 渲染也只能走 block_swap。

**另有一个假释放**：`BSAI_QwenNodes._bsai_stop_all_http_engines` 打印 `Auto-unloaded BSAI Glimmer engine (VRAM freed)`，但 `GlimmerManager._stop()` 只杀它自己 `cls._proc`，而这颗引擎是 8081 的 model manager 拉起的 → `_proc is None`，**空操作却报成功**；紧随其后的 orphan 兜底按端口 `taskkill /F /T` 8089，杀的是 `serve/server.py`（**同时把工作台页面一起杀掉**），supervisor 立刻重拉（日志 PID 42968 → 32324 → 22912），显存一秒没还。

**改动**：

| 落点 | 内容 |
| --- | --- |
| `serve-bsai-model-manager.py` → `Strata\bsai_model_manager.py` | glimmer 两档起 control `serve/server.py` 时加 **`--lazy`**：API 与工作台页面先起、**引擎与视觉编码器等第一次真正请求才加载**（上游自带参数） |
| `plugin-strata_manager.py` → `strata_manager.py` | `stop_all_running_engines()` 同病：原来 health 命中就 `mgr.stop()`（对 model manager 起的实例是空操作）再 `_stop_port_orphan(8089)` —— **每次渲染前清理都把工作台页面杀掉**。改为新增 `_http_unload()` 先 `POST /unload` 只卸模型（成功即 `continue`），并新增 `_UI_HOST_PORTS = {GLIMMER_PORT}`，端口兜底永不 taskkill 工作台宿主 |
| `BSAI_ComfyUI_Nodes\BSAI_QwenNodes.py`（自有插件，不在本补丁层） | 同一模式的第二份实现：新增 `_bsai_http_unload()`；`_bsai_stop_all_http_engines` 先 `POST {base}/unload` 只卸模型（成功即 `continue`，不再 `stop()`）；新增 `_BSAI_UI_HOST_PORTS = {8089}`，端口兜底永不 taskkill 工作台宿主 |

**验证（2027-01-02）**：

- 8097 探针（`server.py --lazy`，同 config 不同端口）：`/health` 立刻 ok 且 `loaded:false`、无 `strata-glimmer.exe` 子进程、页面 `title=BSAI Workbench`。
- 现网 8089 重启后：`{"loaded":false,"model":"glimmer-gsq-rco-chips-iq3_s"}`，**used 1998 / free 22140 MiB**（改前 19690 / 4448），`strata-glimmer.exe` 不存在，`GET /?page=canvas` 仍是 BSAI Workbench，`/v1/models` 报 `status.value=unloaded`。
- `apply-patches.ps1 -Check` → `已一致: Strata\bsai_model_manager.py`，exit 0；`tools\upstream_sync.py verify` → 全绿「全部同步」。
- 注意：lazy 未加载时 `/health` 的 `max_context` 报占位 4096，第一次请求加载后回到 config 的 131072。

**口径**：画布入口（8181 + 工作台页面）不该占推理显存；要 LLM 就在工作台点对话/切档，那时才加载。

## 2027-01-02（三）画布改走专用启动器 `BSAI Super Canvas超级画布.bat`：只嵌 iframe，不再弹独立窗口

**问题**：画布拉起 8181 用的是通用启动器 `BSAI-Python3.13.12+pytorch2.11+Cu130-8181.bat`，它带 `--windows-standalone-build` 却没带 `--disable-auto-launch` —— ComfyUI 起来后会 `webbrowser.open(...)` 自己开一个 Edge/Chrome 窗口（`comfy\cli_args.py:303-305` 先把 `auto_launch` 置 True，`:317` 只有给了 `--disable-auto-launch` 才压回 False）。用户要的是**页面只在工作台 BSAI Super Canvas超级画布 iframe 里开**。

**改动**：

| 落点 | 内容 |
| --- | --- |
| 新增 `BSAI Super Canvas超级画布.bat`（kano 根，和 `BSAI_Strata服务.bat` 等放一起） | 与 8181 启动器同一套 env / 同一份 `ComfyUI\main.py` / 同一端口 8181，命令行多一个 `--disable-auto-launch`；末尾不 `pause`（隐藏窗口下会挂住），退出码写 `_logs\bsai_canvas_comfy_exit.log` |
| `serve/bsai_canvas_launch.py` | `LAUNCHER` 改 `".\\BSAI Super Canvas超级画布.bat"`；新增同目录 `bsai_canvas_launch.json` 覆盖（`{"launcher": ".\\xxx.bat", "url": "http://127.0.0.1:18181/"}`），每次现读，**换口径不用重启 serve** |
| `tools/upstream_sync.py` | `LAUNCHER_DEFAULT` 同步成新启动器，`verify` 那条检查跟着走 |

**验证（2027-01-02）**：8181 全关后 `POST /api/bsai/canvas/launch` → `state=starting`，**120s 后 8181 起来**（ComfyUI 0.50.0，两个 Canvas 扩展都在），期间 **msedge 进程数 19 → 17、没有任何新窗口**（唯一窗口是用户自己的「BSAI Workbench」）。启动日志 `_logs\bsai_canvas_launch.log` 100KB+ 正常。

**注意**：`--disable-auto-launch` 只对「画布拉起的这个实例」生效；用户自己双击 8181 通用启动器起的实例仍会自己开浏览器窗口，那是他手动启动的行为，不用改。

## 2027-01-02（二）画布点开即自动拉起 ComfyUI（相对路径启动器 8181）

**需求**：点开工作台左侧「BSAI Super Canvas超级画布」就直接能画，不用先去起 ComfyUI；默认启动器用相对路径 `.\BSAI-Python3.13.12+pytorch2.11+Cu130-8181.bat`，以后所有 BSAI 相关默认都按相对路径。

**做法**（正本都在本目录，`apply-patches` / `upstream_sync apply` 会自动回写）：

| 落点 | 内容 |
| --- | --- |
| `serve-bsai_canvas_launch.py` → `serve/bsai_canvas_launch.py` | 新模块。`LAUNCHER=".\\BSAI-…8181.bat"`、`CANVAS_URL="http://127.0.0.1:8181/"`；相对基准=`往上找得到这个 bat 的目录`（kano 根），与进程 cwd 无关。三个接口：`GET /api/bsai/canvas/config`、`GET …/status`、`POST …/launch`（端口不通才起，20s 冷却防连点） |
| `serve/server.py` | `do_GET` / `_post` 各插一段 `# BSAI: canvas launcher` 钩子：按 `__file__` 绝对路径加载上面那个模块（不依赖 sys.path，上游第 71-72 行会把 ROOT 插到 path[0]），命中就回包，未命中 `return False` 继续走上游逻辑 |
| `serve-web-app.js` | `CANVAS_DEFAULT_URL` 改 8181（老的 8188 存储值按「未设置」迁移）；新增 `canvasConfig/canvasProbe/canvasEnsureFrame`：先探端口 → 没开就 POST launch → 每 2s 轮询到「已连接」再设 `iframe.src`；「打开/刷新」「启动 ComfyUI」都走这条链路 |
| `serve-web-index.html` | 地址框默认值 8181、新增「启动 ComfyUI」按钮、工具栏说明加「点开即按相对路径启动器拉起本机 ComfyUI（8181）」、`app.js?v=bsai7 → bsai8` |
| `tools/upstream_sync.py` | 新增 `CANVAS_MARKER` / `CANVAS_SRC` / `canvas_launch_patch()`（含 v1→v2 钩子升级），`patch_control()` 里自动打回，`verify` 多一条「画布自动启动 ComfyUI」检查；`csp_patch()` 顺手清掉非法的 `http://[::1]:*` 源 |

**两个坑（都已修，改这块必看）**：
1. 钩子里不能写 `import bsai_canvas_launch`：`server.py` 第 71-72 行把 `ROOT` 插到 `sys.path[0]`，直连 import 会静默失败，表现是 `/api/bsai/canvas/*` 全 **404**（不是 500）。改用 `importlib.util.spec_from_file_location(...__file__ 同目录...)` 并缓存到 `globals()["_BSAI_CANVAS_LAUNCH"]`。
2. 起进程不能传 list 给 `Popen`，也别用 `DETACHED_PROCESS`：前者会给路径再套一层引号，cmd 报「不是内部或外部命令」；后者 cmd.exe 没控制台立刻退出（连日志文件都不建）。正确写法：`Popen(f'cmd.exe /c call "{bat}"', creationflags=CREATE_NO_WINDOW|CREATE_NEW_PROCESS_GROUP, stdout=<_logs 里的日志文件句柄>, stderr=STDOUT)`。

**生效条件**：模块与钩子都在 serve 进程内存里，**必须重启 serve**（`taskkill` 8089 → `POST 127.0.0.1:8081/api/switch {"model":"glimmer-nsfw"}`）。web 文件每次请求现读，`Ctrl+F5` 即可。

**验证结果（2027-01-02，headless Chrome + CDP）**：点「BSAI Super Canvas超级画布」→ 状态依次「ComfyUI 没在跑，按相对路径启动器拉起 .\BSAI-Python3.13.12+pytorch2.11+Cu130-8181.bat」→「正在启动（Ns）」→ **111s 后「已连接 http://127.0.0.1:8181/」，iframe `src=http://127.0.0.1:8181/?bsai_canvas=1`**，ComfyUI 0.50.0 起来且 `BSAI-ComfyUI-Canvas` 两个扩展都在；启动日志落在 `C:\BSAI\BSAI-ComfyUI-kano\_logs\bsai_canvas_launch.log`。

## 2027-01-02 工作台「BSAI Super Canvas超级画布」页 —— CSP 放行 iframe + 新窗口兜底

**现象**：工作台左侧「BSAI Super Canvas超级画布」打开后，中间一片空白 + Chrome 提示「已阻止此内容，请与网站所有者联系以解决此问题。」

**根因**：工作台页面头 `PAGE_CSP = "frame-src 'none'"`（`serve\server_parts\engines.py`，0.1.100 起从 `server.py` 拆出来）。
它本来是为了挡聊天预览帧（srcdoc）导航到外部地址，但把画布用 iframe 嵌本机 ComfyUI（`http://127.0.0.1:8188/`）也一起挡了。
现场复现的浏览器日志一字不差：`Framing 'http://127.0.0.1:8188/' violates the following Content Security Policy directive: "frame-src 'none'".`。
注意这个拦截发生在本地、网络请求根本没发出，所以 ComfyUI 没启动时看到的也是同一句话——别误判成 ComfyUI 挂了。

**改动**（3 处）：

| 落点 | 内容 |
| --- | --- |
| `Strata-0.1.100\serve\server_parts\engines.py` | `PAGE_CSP = "frame-src 'self' http://127.0.0.1:* http://localhost:*"` + 标记 `# BSAI: canvas frame-src`；外网仍一律不许（预览帧防导航原意不变） |
| `tools\upstream_sync.py` | 新增 `CSP_MARKER` 与 `csp_patch()`，`patch_control()` 里跟在 `native_patch()` 后面自动打回；`verify` 多一条「画布 frame-src 放行」检查 —— 上游升级不会静默退回 `'none'` |
| `serve-web-index.html` / `serve-web-app.js` | 画布工具栏加「新窗口打开」（`#canvas-popout` → `window.open(<url>?bsai_canvas=1)`），新窗口不受父页 CSP 约束；`app.js?v=bsai6 → bsai7` 破缓存 |

**生效条件**：`PAGE_CSP` 是启动时读的常量 → 必须重启 serve 进程（web 文件倒是每次请求现读，改完立即生效）。
管理器对「当前档再点一次」是**明确跳过重启**的（Glimmer 30B 重载 5–8 分钟），所以重启走：
`Stop-Process` 掉 8089 的 pid → `POST 127.0.0.1:8081/api/switch {"model":"glimmer-nsfw"}` → 轮询 `/health` 的 `loaded`。

**自检**：`GET 8089/` 的响应头应为 `frame-src 'self' http://127.0.0.1:* http://localhost:*`；
`apply-patches.ps1 -Check` rc=0。

## 2026-12-28 Seppia 0.8.6 新引擎接入（引擎 8094 / 工作台 8093）

sfumato-ai `seppia`（C++20/CUDA 单二进制，**不是 llama.cpp 系**）作为独立引擎档位接入，档位键 `seppia`，别名 `sfumato` / `sfumato-ai` / `seppia:qwen4` / `seppia_gguf`。它直读 Qwen4 GGUF 两片装，MoE 专家从 pinned host RAM 翻页，KV 量化 seal2，DFlash2 投机草稿，自带 OpenAI `/v1` 与聊天页。

端口：**引擎 8094**（`/v1`、`/health`、自带页）、**工作台 8093**（`seppia_ui_proxy.py`：复用 Strata 皮肤 + 反代 8094 + 合成 `/metrics` JSON）。默认 `ctx=32768`（24 GB 卡实测口径见下）、`kv=seal2`、`drafter=dflash2`，可用 `BSAI_SEPPIA_CTX` / `BSAI_SEPPIA_KV` / `BSAI_SEPPIA_DRAFTER` / `BSAI_SEPPIA_MODEL_DIR` / `BSAI_SEPPIA_ENGINE` / `BSAI_SEPPIA_CACHE` / `BSAI_SEPPIA_MIN_FREE_MIB` 覆盖。派生缓存（KV 停放 / qcache）默认落 `G:\seppia-cache`，不进 C 盘。

### 改动落点

| 文件 | 改动 |
| --- | --- |
| `plugin-strata_manager.py` → `strata_manager.py` | 引擎白名单补 `seppia.exe`；端口表补 8093/8094；新增 `SeppiaManager`（engine_versions / engine_exe / model_dir / main_gguf / drafter_dir / quant_label / build_argv / health / models / chat / profile / ensure_running / stop / _ensure_proxy / _kill_ports）；`stop_all_running_engines` 加 `("BSAI Seppia", SeppiaManager, 8094)` |
| `serve-bsai-model-manager.py` → `Strata\bsai_model_manager.py` | `MODELS["seppia"]`、`seppia_model()`、能力自检、别名、`_ENGINE_PORTS` / `_TARGET_ENGINE_EXES` / `_current_engine_port`、切走时显式 `SeppiaManager.stop()`、`start_strata` 的 seppia 分支（ready → ensure_running → 等 8094 → `_finish_switch(..., 8093)`）、`_wait_free_ram(6144)` |
| `plugin-seppia_ui_proxy.py`（新） → `seppia_ui_proxy.py` | 8093 站：皮肤静态页、`/v1/*` 与 `/health` 反代（SSE chunked 透传）、`/metrics` 合成 JSON（工作台 app.js 要 JSON；GPU 走 nvidia-smi 九字段、CPU 走 psutil、t/s 用真实 usage 与耗时现算） |
| `serve-web-app.js` → `Strata\serve\web\app.js` | `MODEL_PORTS` / `MODEL_LAND` 补 `seppia: 8093`；`BS_MODELS` 补 `🐚 Seppia · Qwen4-35B-A3B GGUF`；“未下载权重”名单补 seppia |
| `serve-web-index.html` → `Strata\serve\web\index.html` | 快捷按钮 `data-model="seppia"`（橙色）+ About 卡片 |
| `apply-patches.ps1` | 补丁映射 + 能力自检 `"seppia"` |

### 引擎与权重

- 引擎：release `sfumato-ai/seppia` **v0.8.6**，资产 `seppia-windows-x86_64-cu134.zip`（848,696,483 B），解压到 `engines\seppia-0.8.6\`，产物 `bin\seppia.exe`（836 MB，随包 `cublasLt64_13.dll` / `cudart64_13.dll` / MSVC 运行库）。`seppia.exe --version` → `seppia v0.8.6`。
- 权重：默认用本机已有 `ComfyUI\models\LLM\UD-Q4_K_S\Qwen4-35B-A3B-UD-Q4_K_S-00001-of-00002.gguf`（21.1 GB 两片装，第二片 PLE 走主机内存）；也可把单文件 IQ4_XS 或两片装放进 `models\LLM\Qwen4-35B-A3B-Seppia\`（扫描优先）。
- 草稿：DFlash2 放 `models\LLM\Qwen4-35B-A3B-Seppia\DFlash2\`（`model.safetensors` + `config.json`，790 MB，来源魔搭 `RadixArk/Qwen4-35B-A3B-Dflash2`），argv 里显式 `--drafter dflash2 --drafter-path`。

### CLI 口径（以 `serve --help-all` 为准）

`MODEL` 是位置参数（`seppia serve <gguf>`，不是 `--model`）；`--embed-host` 裸写即 on；`--quant kv=seal2`、`--ctx`、`--max-queue` 独立；`--drafter` 可取 `auto/none/dspark/dflash2/mtp/suffix/hybrid`。最终 argv：

```
seppia.exe serve <...-00001-of-00002.gguf> --host 127.0.0.1 --port 8094
  --embed-host --quant kv=seal2 --ctx 131072 --max-queue 32
  --drafter dflash2 --drafter-path <models>\LLM\Qwen4-35B-A3B-Seppia\DFlash2
```

### 全家桶同步

- `BSAI_ComfyUI_Nodes\BSAI_QwenNodes.py`：backend 下拉加 `BSAI Seppia HTTP (... @127.0.0.1:8093)`；`_BSAI_SeppiaHTTPBackend`；形状档循环注册 `("BSAI Seppia", SeppiaManager, ..., "Qwen4-35B-A3B-Seppia")`。
- `BSAI-ComfyUI-Magi-2\magi2_constants.py`：`LLM_PRESETS` 加 `"Seppia · Qwen4 (8093)": "http://127.0.0.1:8093/v1"`。
- 整合包根 `BSAI_Seppia服务.bat`（ASCII/CRLF/无 BOM、相对路径）：起 8081 管理器并把 `seppia` 作为初始档。

### 自检与口径

`py_compile` / `node --check` / `apply-patches.ps1 -Check` 无漂移，管理器能力自检 `seppia` 在。静态+真机取证：

- `seppia doctor`：`RTX 5090 Laptop GPU (sm_120a) | 22.6 GB free | untested | 896 GB/s`，`CUDA 13.4 / driver 13.5 / sm120a`。
- **引擎 8094 真跑（Q4_K_S + kv=seal2 + DFlash2）**：`ctx=32768` → 专家 222/256 槽全驻留，`186–188 tok/s`（620 tok / 3.3 s），显存 21.8–22.6 GiB，`ready_s≈92`；`ctx=131072` → 73/256 槽、专家翻页，`34.9–35.0 tok/s`，显存 11.3 GiB。t/s 用 `usage.completion_tokens / 墙钟` 现算，非估值。
- 管理器 `GET /api/models`：`seppia` = `ready:true`，`port:8094 / ui_port:8093`，`desc="UD-Q4_K_S · 21.1 GB · kv=seal2 · drafter=dflash2"`，argv 与上表一致；`/api/ready?model=seppia` 在引擎没起时如实回 `ready:false`。
- 8093 代理：`GET /` 200（60 KB BSAI 皮肤）、`/metrics` 返回工作台要的字段、引擎没起时 `/health` 与 `/v1` 如实 502，不伪造数据。
- **四个坑**：① WDDM 显存异步回收——上一档刚退出就起 seppia 会 `memory admission denied`，现在先等 ≥20 GB 空闲（240 s）并自动重试一次；② ComfyUI 在渲染时切档会互相顶掉，现在直接回「显存不够：当前只有 X MiB 空闲」，不动别人的显存；③ 引擎不给 `--vram-budget` 时会按「当前空闲」把卡吃满，然后在 admission 检查上自己差十几 MB 被拒（本机 23:03 现场：`owned=21.97 GB / free=1.458 GB / floor=1.476 GB`），所以启动前一律按 `空闲 − 2 GB` 下发 `--vram-budget <N>gb`；④ 只有 `_logs\seppia-<quant>.log` 里出现 `seppia serve: ready model=qwen4-35b-a3b ready_s=…` 才算起来。

来源：B 站教程 BV11hStzbEKv（2026-12-27）+ 上游 release 与 `serve --help-all` 实测口径；`engines/`、权重、DFlash2 均在 `.gitignore`，换机需重新落地。

## 2026-12-24 Muse-Glimmer 1.5 30B 新档接入（端口 8089）

按上游 `glimmer_family.py` 口径接入 Meta Muse-Glimmer 1.5 30B。档位键 `glimmer`，家族 `glimmer`，架构 `muse-glimmer`，引擎 `strata-glimmer` **0.1.93**（Windows x64 / CUDA13，架构 sm_75/80/86/89/90/120/compute_120，最低驱动 580.65），OpenAI 兼容 API `http://127.0.0.1:8089/v1`。**8085 已归 Nemotron，glimmer 用 8089**。

### 改动落点（6 个补丁/正本文件）

| 文件 | 改动 |
| --- | --- |
| `serve-bsai-model-manager.py` | glimmer 常量（端口/家族/目录/默认构建/12 构建文件名与体积/侧车前缀/引擎 exe）、权重扫描器 `glimmer_model()`（主 GGUF 才 ready，mmproj / dflash 单独上报）、`MODELS` 注册、`MANAGER_CAPABILITIES` 补 `glimmer`、启动分支 `strata-glimmer-<build>.json` + control `serve/server.py --engine strata --config … --port 8089`、`_ENGINE_PORTS` / 引擎镜像名 / 孤儿白名单 / health 与等待页端口映射。配置生成走 main control bundle 的 `setup.py`（源码旧 setup.py 不认 glimmer 家族）：隔离 `.pth` 下用 `runpy` 引导把 bundle ROOT 注入 `sys.path`，并带 `STRATA_CONTROL_INSTALL=1` / `STRATA_INSTALL_DIR` / `STRATA_COMPONENTS_DIR` 环境变量；服务进程同样带 `STRATA_COMPONENTS_DIR` 解析 `component:strata-glimmer` |
| `serve-web-app.js` | `MODEL_PORTS` 补 `glimmer: 8089`；档位标签表补 `✨ Muse Glimmer 1.5 · 30B` |
| `serve-web-index.html` | 工作台快捷按钮 + About 模型卡片（`data-model="glimmer"`，mmproj + DFlash-2 标注） |
| `strata_manager.py` | 孤儿进程白名单补 `strata-glimmer.exe`；`BSAI_LLM_PORTS` 补 8089 |
| `plugin-strata_manager.py` | `strata_manager.py` 的 liveIsSource 镜像回存 |
| `apply-patches.ps1` | 管理器能力自检正则补 `"glimmer"` |

### 权重（`ComfyUI/models/LLM/glimmer/`，Apache-2.0）

| 文件 | 大小 | SHA256 | 角色 |
| --- | --- | --- | --- |
| `Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_S.gguf` | 13,442,362,880 B（12.52 GiB） | `646f88d3fc5837a5d1c2a5e698c26669c800ca3a693ad069301708849ea984a5` | 主模型（默认构建） |
| `mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf` | 2,055,298,080 B | `8934867026bc5c3a34ae42a2fc56b122c30c4e3e8c6724c3ec5ab598371dc107` | 视觉投影 |
| `dflash-Muse-Glimmer-1.5-30B-Q4_K.gguf` | 1,645,665,280 B | `c3e5501f312c505bd77debe4094e45a192aa7b06ec0d7e3a7a3ce0492b15d076` | DFlash-2 草稿 |

识别 12 个主模型构建：IQ2_XS / IQ2_S / IQ3_XXS / IQ3_S / NVFP4 / UD-Q4_K_XL / UD-IQ4_XS / UD-Q5_K_XL / UD-Q6_K_XL / Q8_0 / BF16 / INT4-Q4_K；默认 `GSQ-RCO-IQ3_S`，缺侧车单独上报 `has_mmproj` / `has_dflash`。默认上下文 131,072，最大 1,048,576。

### 全家桶同步

- `BSAI-MiniMAX-H3-Prompt`：`glimmer` 目录登记为引擎专属，llama.cpp 误选该目录 GGUF 会被引导回 Strata 管理器切档。
- `BSAI-ComfyUI-Magi-2`：LLM 预设新增 `Muse-Glimmer (8089)` → `http://127.0.0.1:8089/v1`。

### 自检与口径

`py_compile` / `node --check` / `apply-patches.ps1 -Check` 无漂移。静态核验：三文件大小与 SHA256 与上游钉值一致；`strata-glimmer.exe --version` 退出码 0，输出 `strata-glimmer 0.1.93 (muse-glimmer)`；管理器 `glimmer_model()` 返回 `ready=true / has_mmproj=true / has_dflash=true`；控制侧 `shape_engine.find("glimmer")` 解析到已安装引擎目录；三个 GGUF 头部 magic 均为 `GGUF`。补测：缺配置时 bundle `setup.py` 经引导自动生成 `strata-glimmer-gsq-rco-iq3_s.json`，tokenizer 四件套落盘 G 盘，`component:strata-glimmer` 离线解析到本机引擎 exe。**8089 引擎尚未实跑，运行时验收待补。**

来源：引擎包 GitHub release `Niko1221/Strata` v0.2.41 `strata-glimmer-0.1.93-windows-x86_64-cuda-cuda13.tar.gz`；权重 hf-mirror `ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF`（pinned revision `50d3ef7c9a9df569ab7ada95cb9bd816bb9279e1`）。`engines/` 与权重均在 `.gitignore`，换机需重新落地。

**换机落地**：`git pull` 只到代码/模板/补丁。引擎由 `python tools/upstream_sync.py apply --targets control engine shapes --shapes q4_lite glimmer` 落地——`--shapes` 默认只补 q4_lite，不显式写 `glimmer` 会跳过 Glimmer 形状引擎；三份 GGUF 权重不由仓库或 `apply` 提供，需单独下到 `ComfyUI/models/LLM/glimmer/`。全家桶：`BSAI-MiniMAX-H3-Prompt` 登记在独立仓库单独拉；`BSAI-ComfyUI-Magi-2` 预设落在被根 `.gitignore` 忽略目录，无跟踪改动，新机手动补。

## 2026-12-19 模型切换「看着切不过去」——前端对账 + 实时进度

症状：点「DeepSeek V4.1 · 1214」后标题仍是「dspark 短输出加速」；两档同时像选中；等待页只写
「首次启动需要 1-2 分钟」，从头到尾不提目标档名，用户以为切换没生效。

三条根因叠在一起：

1. `app.js` 的 `loadCurrentModel()` 只在打开页面时取一次 `/api/current`；而管理器要等引擎**完全就绪**
   才把 `current` 改成新档（`bsai_model_manager.py` 的 `wait_for_engine()` 之后才赋值），`/wait` 页却是
   靠 `/v1/models` 返回 200 就跳转。浏览器可能早 0–2 秒落到新端口，抓到的是上一档，而且之后再也不会刷新。
2. `highlightCurrentModel()` 里 `dsCurrent && el.dataset.model === "deepseek"`：任何 deepseek 变体都会
   同时点亮主档按钮 →「1214」和「1214·dspark」两行都像当前档。
3. 点到正在用的那一档也会照常重启一遍（DeepSeek 整包 2-3 分钟），期间零进度提示。

改法（**只改前端**，不用重启 8081 / 8083）：

- `MODEL_STATE` + 3 秒轮询 `/api/current`（页面隐藏时跳过，`visibilitychange`/`focus` 立即刷新）。
- 高亮统一走 `paintModelState()`，只认完全相等的档位；下拉项补 `.bsai-dd-item` class 与 `dataset.model`。
- 快捷按钮不再「点一下就点亮」，confirm 被取消时还原真实高亮。
- `switchModel()` 自绘进度：停旧引擎 → 装权重（DeepSeek 明确写「读约 25 GB 热点专家 1-2 分钟，整包 2-3 分钟」）
  → 就绪跳转；15 分钟超时给出对应 `*.log` 路径；点当前档先提示「已在用，是否强制重启」。
- 主档标签补 `· 长输出（无投机）` 后缀，和 `dspark 短输出加速` 明确分开。
- `index.html` 的 `web/app.js?v=bsai` → `?v=bsai2`，破浏览器缓存。

同步位：`Strata\serve\web\`（现网 8083）、`Strata-0.1.82\serve\web\`、本目录
`serve-web-app.js` / `serve-web-index.html`。

同机实测口径（2026-12-19 日志，RTX 5090 Laptop 24 GB）：普通 1214 档 `--dspark auto` 被引擎判成
`DSpark not loaded: the routed experts (157 GB) are far more than the GPU holds`，实测生成 0.74–2.06 tok/s；
dspark 档 `on` 强载草稿层，生成 0.88–1.27 tok/s（草稿接受率 80–100%），两档在这台机器上速度区间重叠，
换档不会有「长输出更快」的体感——瓶颈是 1.4 万个专家只能在 CPU 上跑，不是档位。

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
| 8089 | Muse-Glimmer 1.5 30B（strata-glimmer，GGUF + mmproj 视觉 + DFlash-2 草稿） |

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
- `Strata-0.1.78\serve\server.py`（镜像 `serve-server-0175.py`）
  - `has_vision()` 的家族 OR 列表补入 `self.q4s`：此前只列了 hy4 / inkling / ling32，独立 q4-lite 即便 INFO 行上报 `images=1` 也被判成不可读图，`/health` 恒为 `images:false`。

实测：`/health` 与 `/v1/status` 均 `images:true / vision.enabled:true`；发一张红圆+蓝方测试图，模型正确答出「圆形（红色）和矩形（蓝色）」，日志 `[vision] 1 picture(s), 256 picture rows, encoded in 4.30 s (gpu)`；纯文本对话回归正常。

## 9. 各引擎视觉能力对照（2026-12-08 实测）

| 端口 | 引擎 | 视觉通道 | 状态 |
| --- | --- | --- | --- |
| 8084 | Qwen4-35B GGUF（llama.cpp） | `--mmproj mmproj-Qwen4-35B-A3B-BF16.gguf` | 可用，实测读出图中文字与背景色 |
| 8087/8088 | Basalt（qwen3.8-27b） | `--vision cpu`（默认开，`BSAI_BASALT_VISION=0` 可关） | 可用；GPU 编码器会把 KV 池挤成 0 MiB，必须 cpu。视频需 venv 内 avformat dll，当前未装 |
| 8080 | Qwen3.8-Flash-Next Q2_0/IQ2_XS/IQ3_XXS/IQ3_S（strata.exe） | 配置 `vision.mmproj` = `models\LLM\Qwen3.8-Flash-Next\mmproj-Qwen3.8-Flash-Next-BF16.gguf` | 可用，Q2_0 与 IQ3_S 实测读出图中文字（白底蓝字 `XYZ-999`）。**不要用 LLM 根目录的 `mmproj-BF16.gguf`**（宽度 2560，与 Qwen3.8 不匹配，报 `bad embeddings file`） |
| 8083 | DeepSeek V4.1（strata-dsv41） | 配置 `vision` 段 + `--vision on` | 可用（2026-12-08 实测）：补上第 6 片 Engram 后加载成功（`/health` `images:true`，`n_ctx=131072`），发 `vision_test2.png` 正确答出「写着 XYZ-999 的图」。代价极大：专家走 CPU lane，prompt ≈1.5 tok/s、生成 ≈0.3–0.9 tok/s，读一张图要 2.5–5 分钟，仅作能力验证 |
| 8086 | Qwen4-35B-A3B .strata（strata-q4-lite 0.1.75.1） | `--vision Qwen4-35B-A3B-Vision.strata` | 可用；图片请求只能单槽跑，`build_config()` 自动给 `--parallel 1`（`BSAI_QWEN4S_PARALLEL` 可调），代价是文本并发从 16 降到 1 |
| 8082 | Flint 40B（llama.cpp） | 无 | Flint 是纯文本 coding MoE（Apache 2.0），官方仓库没有发布 mmproj；挂别的模型的视觉塔会架构不匹配 → 保持纯文本，UI 显示黄条提示 |

排查记录（2026-12-08）：此前把 8080/8086 判成"图片没进模型"是**误判**——测试图 `temp\vision_test.png` 本身就是「白底 + 红圆 + 蓝方」，模型的回答一直是对的。重新用一张明确带文字的图（`temp\vision_test2.png`，白底蓝字 `XYZ-999`）复测，8080 Q2_0 / IQ3_S 与 8086 全部正确读出文字与配色，视觉链路本身没有问题。8080 唯一致命项是 mmproj 用错（根目录宽度 2560 那份）。

DeepSeek 权重完整性（2026-12-08）：`DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf` 本地 SHA256 = `3dac4c54893ad7aa89103c0028500eadc78e74112cef3a2930a97e67dc9fb4f3`，与仓库 LFS oid 逐一比对一致（110,595,290,816 B）。硬链接为 `…-IQ2_XXS-00006-of-00006.gguf`，六片布局齐了才能起引擎。

Basalt 的 `--vision` 参数必须带值（`off|dynamic|cpu|GPU序号`），只写 `--vision` 会报 `use one of off, dynamic, cpu or a GPU number`。strata_manager 里已改成布尔值自动展开成 `dynamic`，管理器默认显式传 `cpu`。

### 9.1 Qwen4 视觉节点在真实 ComfyUI 里的验收（2026-12-08）

`ComfyUI-QwenVL-Mod` 与 `ComfyUI-llama-cpp_vlm` 的 Qwen4 分支此前只做过模块导入和直连测试，本轮在 8181 用真实工作流跑通，过程中修掉三个真 bug：

1. **图片被静默丢掉**（`AILab_QwenVL_GGUF.py` 原第 1043 行）：`images_b64=... if self.chat_handler is not None else []`。Qwen4 分支把 `chat_handler` 置 None 走 HTTP，于是图永远不进 messages，模型只会回「没有图」。改为显式标记 `is_qwen4_http=True`，条件改成 `chat_handler is not None or is_qwen4_http`。
2. **vlm 插件直接抛错**（`ComfyUI-llama-cpp_vlm/nodes.py` 原第 657 行）：`chat_handler is None or mmproj in [None,"None"]` → `ValueError: ... not configured with a mmproj module`。改为 `chat_handler is None and not is_qwen4_http` 才算没视觉；`LLAMA_CPP_STORAGE` 增加 `is_qwen4_http` 类属性并在 load/clear 两处复位。
3. **冷启动假超时**（`bsai_qwen4_http.py`）：8084 的 `/health` 只回 `{"status":"ok"}`，不带 `loaded` 字段，旧判断等 `loaded` 会一直空转；管理器 `ensure_running()` 在端口尚未稳定的窗口里返回后立刻 POST 会撞 `WinError 10061`。现在 `_ready()` 认 `status==ok`，`_ensure_server()` 无论管理器怎么答都以 `/health` 实测为准，轮询到就绪（`BSAI_QWEN4_HTTP_WAIT`，默认 420s），`create_chat_completion` 遇 URLError 会自动再拉起并重试一次。

验收结果（测试图 `temp\vision_test2.png`，白底蓝字 `XYZ-999`，8181 `/prompt` 提交）：

| 插件 | 节点链 | 结果 |
| --- | --- | --- |
| ComfyUI-QwenVL-Mod | LoadImage → AILab_QwenVL_GGUF → PreviewAny | 通过。答「图像中央显示蓝色粗体文字"XYZ-999"…纯白色背景」 |
| ComfyUI-llama-cpp_vlm | LoadImage → llama_cpp_model_loader → llama_cpp_instruct_adv → PreviewAny | 通过。答「XYZ-999，白色背景」 |

注意：`AILab_QwenVL_GGUF` 的 `max_tokens` 默认 8192 没问题，但把它调到 512 时 Qwen4 的 reasoning 会把预算吃光、`content` 返回空串（表现是节点成功但输出空白）；给 Qwen4 用建议 ≥1024。

切换模型时管理器此前不会先释放别的引擎，8087 的 Basalt 会和 8080 抢显存（专家缓存被压到 0、KV 池不够）。已在 Strata 分支启动前调用 `clear_orphan_engines()`。`/api/switch` 现在也接受小写键名（`q2_0` → `Q2_0`）。

## 10. DeepSeek V4.1 两个模型目录，谁在用（2026-12-08）

`models\LLM\DeepSeek\` 下的 `deepseek-v4.1-flash-IST-DAS-2.00bpw` 与 `deepseek-v4.1-flash-shared` **都是运行时依赖，不能整目录删**。判据是 pack 里的权重文件清单 `packs\deepseek-v4.1-flash-ist-das-2.00bpw\tensors.txt`：

```
file 0..4  DeepSeek-V4.1-Flash-1017-GSQ-RCO-IQ2_XXS-0000N-of-00006.gguf   ← 相对 model_dir，即 IST-DAS 目录
file 5     ../deepseek-v4.1-flash-shared/DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf
file 6     ../deepseek-v4.1-flash-shared/dspark-DeepSeek-V4.1-Flash-1017-Q8_0.gguf
```

即：**5 个骨干分片在 IST-DAS 目录，103 GB 的 Engram 和 7.4 GB 的 DSpark 投机层在 shared 目录**。这两个文件正是 `Strata\setup.py` 里 `DSV41_SHARED`（第 774 行）定义、`dsv41_find_shared()`（第 8326 行）优先在 shared 里查找的官方共享文件；删掉 shared 会让 8083 加载失败，也会让以后 `setup.py` 重新下载 103 GB。

本轮清理掉的是另一份**冗余**：IST-DAS 目录里手工下载的 `DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf`（110,595,290,816 B）以及指向它的硬链接 `…-00006-of-00006.gguf`。两份是同尺寸同内容的独立文件（file id 不同、无硬链接关系），而 pack 根本不引用这一份。已用改名屏蔽 → 冷启动 8083 → `/health` 返回 `loaded:true` → 对话返回「正常」验证后彻底删除，G 盘从 100.6 GB 回到 203.6 GB。

结论：IST-DAS 目录现在 130.0 GB（5 分片 + mmproj-BF16 + 小文件），shared 目录 110.4 GB（Engram + DSpark）——**两个都要留，冗余的 103 GB 已清掉**。

`Strata\setup.py` 也补了防呆，避免下次再手动复制这 103 GB：

- 新增 `dsv41_pin_of()`：`...-of-00006.gguf` 没有独立 pin，按 Engram 的 `(110595290816, sha)` 认，因为六分片布局的第六片就是 Engram 本体。
- 新增 `dsv41_pinned_twin()` / `dsv41_link()`：安装时某个文件不在，先按「同名不同名的同尺寸已 pin 文件」在 shared 目录、本目录、父目录和各兄弟 set 目录里找孪生，找到就 `os.link()` 硬链接，不下载。只认同尺寸的已 pin 名字，不会误把近似大小的文件当权重。
- `install_dsv41` 的下载清单据此扣减体积，并在控制台直接打印 `xxx: already on the disk as yyy (the same pinned file); linking it, not downloading 111 GB`。
- `--gguf-dir` 缺片报错与「pack 不完整」报错里加了明确指引：缺的 `...-of-00006.gguf` 不是缺下载，而是 Engram，贴出 `mklink /H` 的完整命令。

用真实目录验证：`dsv41_pinned_twin(<IST-DAS>\...-IQ2_XXS-00006-of-00006.gguf, ...)` 正确指向 `shared\DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf`，建链后两路径 inode 相同、无第二份数据；临时目录里合成用例也通过（同尺寸建链、无孪生返回 None）。

### 10.1 给 shared 里两个大权重上只读锁（2026-12-08）

shared 目录的 Engram（103 GB）与 DSpark（7.43 GB）是 8083 的运行权重，误删就得重下 111 GB。锁法走过的弯路值得记下来：

- **不能用 icacls 的 DENY 项**。在这台机器/G 盘上 `/deny "用户:(D)"` 甚至 `/deny "用户:(W)"` 会连**读取**一起封死——加完 `FileStream` 打不开文件、去掉立刻能读，实测可复现。DENY 一旦把读挡了，引擎直接加载失败。
- 目录级 `/deny "用户:(DC)"`（禁止删除子项）在本机也不生效，探针文件照样能删。
- **可用做法**：对文件 `/inheritance:r` 切断继承，只授 `用户:(R)` + `SYSTEM:(F)` + `Administrators:(F)`。实测结果：可读、不可写、`Remove-Item -Force` 与 `cmd del /f` 都被拒。

已施加的命令（两个文件各一次）：

```
icacls "<shared>\DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf" /inheritance:r /grant:r "BSAI\xm204:(R)" "SYSTEM:(F)" "BUILTIN\Administrators:(F)"
icacls "<shared>\dspark-DeepSeek-V4.1-Flash-1017-Q8_0.gguf" /inheritance:r /grant:r "BSAI\xm204:(R)" "SYSTEM:(F)" "BUILTIN\Administrators:(F)"
```

撤销（想删模型时先跑这个，再删）：

```
icacls "<shared>\<文件>" /grant:r "BSAI\xm204:(F)"
```

注意：管理员**提权**进程仍可删（有 `Administrators:(F)`），这是有意的——真正的删除动作应当显式提权才做得到。

写完之后 8083 冷启动复验：`/health` 返回 `loaded:true`，对话正常，说明只读 ACL 不影响引擎 mmap 权重。

## 2026-12-19 1214 长输出档「没写完」——前端把 max_tokens 硬砍到 640

**症状**：8083 工作台选「DeepSeek V4.1 · 1214 · 2.00 bpw · 长输出（无投机）」，让它写一首完整的歌，输出在
`640 tokens · 1.0 tok/s` 处停住，最后一个字是 `** 【`（下一段的开头），状态栏还显示「Thought for 411.0 s」。

**根因**（不是模型罢工，也不是引擎截断）：
`Strata\serve\web\app.js` 里给慢引擎留了一段保护代码——只要当前模型名匹配 `/deepseek/i`，就
`body.max_tokens = Math.min(body.max_tokens, 640)`。而 control 的 `server.py` 明写「max_tokens counts the
thinking too」（0.1.45 起），DeepSeek-V4.1 还有个 DS41 小额度规则：max_tokens ≤ 1024 时思考最多占一半。
于是 640 的预算被切成「320 思考 + 303 正文 + 收尾」，正文写到 303 个 token 时额度见底——正好停在半句。
引擎日志对得上：`prompt 155 → 320 generated`（思考段）、`prompt 492 → 303 generated`（正文段），合计 623。

**改法**（只动前端，不需要重启 8081/8083，刷新页面即生效）：
- 删掉 640 硬砍。未在设置里填 `Max output tokens` 时，DeepSeek 档默认给 **4096**（约 1 小时 @1 tok/s，思考也算在额度里）；
  填了就以填的为准，再按上下文余量收紧（原有 `caps.ctx` 那条不变）。
- 慢引擎不再静默降额度：额度 ≥ 1200 时弹一条信息 toast，说明「最多 N tokens、约 M 分钟、随时可停、已写的会保留」。
- 额度真的用完时，消息尾部追加 `· hit the N-token limit (cut)` 并弹一次警告，提示去 Settings 调大、
  或停掉后说一句「continue」接着写——以后不会再有「悄悄少半句」。
- `index.html` 的 `web/app.js?v=bsai2` → `?v=bsai3`（破缓存）。

**同步位**（三处同一份 `app.js` / `index.html`）：
`Strata\serve\web\`、`Strata-0.1.82\serve\web\`、`bsai-patches\serve-web-app.js` + `serve-web-index.html`。

**验证**：`node --check` 通过；8083 实际返回的 `index.html` 已是 `?v=bsai3`、`web/app.js` 已无
`Math.min(body.max_tokens, 640)`、含 4096 默认与 cut 标记。写满一次的实跑由用户重问一次即可看到。

### 追加（2026-12-19 19:25）切换遮罩的「管理器回报的仍是旧档」也是误会源

用户从 1214 切到 1017，37 秒时遮罩写着「引擎端口已应答，但管理器回报的仍是『…1214…』」——
实际上那是**上一档引擎还在收尾**（旧引擎约 19:18:2x 才被杀，新引擎 19:18:50 才启动），
19:22:11 管理器就把 current 换成 `deepseek:ist-das-2.00bpw` 并 ready，整包耗时 3 分 20 秒，切换是成功的。
现在遮罩按阶段说话：

- 正常加载窗口内（DeepSeek 4 分钟 / 其它 2.5 分钟）不再比较 current，只说「上一档还在收尾」或
  「正在加载，这期间 8083 打不开是正常的」；
- 过了窗口才提示「引擎端口已在应答，但管理器登记的仍是 X」，并继续等；
- 10 分钟仍没登记才停手并给出 `Strata\strata-deepseek-*.log` 路径（原来是 15 分钟、只给笼统话）；
- 等待秒数改 `mm:ss`，确认框与提示统一写「整包 2–4 分钟（实测约 3 分 20 秒）」。
- `index.html` 缓存串同时升到 `?v=bsai4`。

## 2026-12-19 20:24 Basalt 报 "RAM critical ... request stopped" —— 并发切换留下的孤儿引擎

**症状**：切到 Basalt（8087/8088）后提问，聊天区红字
`RAM critical (242 MiB free < 1024 MiB hard floor); request stopped; other programs took 12262 MiB since the engine was ready`，
过半小时再问一次变成 `551 MiB free ... 11953 MiB`。

**真相**：Basalt 自身正常，是内存被别人吃了。取证时进程表里有
`basalt.exe`（19:39:41 起，19.7 GB）+ `strata-dsv41.exe`（**20:14:07** 起，18.9 GB，控制进程 33540），
且 `/api/current` 已是 `basalt`、8083 却仍 `ready:true` —— 也就是一个**谁都不认的 DeepSeek 引擎**在跑。

**成因**：`/api/switch` 每次都无条件开一个新线程跑 `start_strata`。DeepSeek 的切换要 `wait_for_engine`
三五分钟；这期间又点 Basalt，Basalt 分支先清理（那时 DeepSeek 的进程还没被 Popen 出来）、再启动；
随后 DeepSeek 那条线程才把 `serve\server.py` + `strata-dsv41.exe` 拉起来 → 它既不是 current，也没人持有句柄，
白占 19 GB。Basalt 一提问，空闲内存只剩二三百兆，直接撞引擎自带的 1 GB 硬地板。

**当时的处置**：`taskkill /f /t /pid 33540` 清掉 33540 / 17576 / 19392，空闲内存 6.5 GB → 32.4 GB；
直连 8088 `/v1/chat/completions` 实测 3.9 s 返回、decode 160 tok/s，不再报 RAM critical。

**代码修复（`Strata\bsai_model_manager.py`，需管理器重启后生效）**：
1. `_SWITCH_LOCK`：`/api/switch` 非阻塞抢锁，抢不到立刻回 409 `{busy:true, error:"另一次切换正在进行…"}`，
   不再并发跑两个 `start_strata`。
2. 五个档位分支全部改成 `if not wait_for_engine(...): raise` —— 引擎没真的应答就不再登记 current（原来无条件赋值）。
3. 新增 `_finish_switch(model, port)`：登记 current + 在切换完成后再 `clear_orphan_engines` 补一刀
   （排掉本档自家镜像名），专治「本档加载期间才冒出来的别家孤儿」。
4. `/api/current` 额外返回 `switching` / `switch_error` / `switch_error_model`，遮罩据此在失败时立刻摊开原因，不再干等 10 分钟。
5. 前端 `app.js` 同步：409 busy 给友好提示、`switch_error` 直达、缓存串升 `?v=bsai5`（三处副本）。

**待办**：管理器进程（PID 27712，启动参数 `bsai_model_manager.py basalt`）仍是旧代码，重启后 1–4 才生效；
重启只会重开 8081 等待页，已加载的引擎不受影响。

## 2026-12-22 上游 v0.2.37 全量升级（control / q4_lite / dsv41 → 0.1.89 / 0.1.89 / 0.1.59）

**为什么升**：v0.2.37 是第一个点名 Qwen4-35B-A3B 的提速版（RTX 5090 解码 900.6→1,210.2 tok/s，32K 预填
18,132→24,575；机制含 DFlash 2 默认 BF16 selector、`CpuMoeMissPool`、8-Way LRU PLE 缓存、40/40 融合预填层）。

**怎么升（一条命令，别手工解包）**：
`python tools/upstream_sync.py apply --dsv41` —— 下载 control/q4_lite/dsv41 三包、解包、把所有 control
重打 BSAI 皮肤与视觉上报补丁、重算 main/q4s/deepseek 角色映射并写 `tools/upstream_state.json`。

**这台机器上真正动了的文件**：
1. 新增 `Strata-0.1.89\`（control）：`serve\web` 56 文件齐全，`app.js` / `index.html` / `bsai-logo.png` /
   `webfiles.py` 已被 `bsai-patches` 覆盖，`serve\server.py` 视觉上报补丁 3 处全打。
2. 新增 `engines\shapes\q4_lite\engine\0.1.89-windows-x86_64-cuda-cuda13\`
   （BUILD：version 0.1.89 / commit `eeafb7efee3c` / cuda 13.0 / archs 75,86,89,120 / vision gpu-cuda13）。
3. 新增 `Strata\engine-dsv41\0.1.59-windows-x86_64-cuda-cuda13\`：**只落盘不绑定**，DeepSeek run json 仍指
   0.1.56；`bsai_model_manager._resolve_engine_exe()` 只在「配置里的 exe 不存在」时才去扫最大版本号，所以
   8083 不会自己跳到 0.1.59。要用得手工改 run json 的 `exe` / `lib_dirs`。
4. `strata-q4-run-8086.json`：`exe` / `cwd` / `lib_dirs` / vision `exe` 四处 0.1.84 → 0.1.89
   （备份 `strata-q4-run-8086.json.bak_before_0189`）。

**踩到的坑：`native_patch` 的 has_vision 锚点 0.1.89 变了**。0.1.88 及以前是
`if self.vision is not None:` 紧跟 `return True`；0.1.89 把这个分支扩成了「有 reader 但引擎 spawn 参数里没有
`--vision` 就返回 False」，`return True` 被挪到后面。原锚点只命中 2/3，工具按设计不写盘、verify 报 ❌。
已在 `tools/upstream_sync.py` 的 `native_patch()` 里加第二套候选锚点（`if self.vision is not None:\n
# A Strata engine started without --vision`），命中后插成
`if self.vision is not None or getattr(self, "native_vision", False):`，语义与旧版一致（native vision 的档
照样报 images）。锚点全不命中时函数仍返回失败、不写半套补丁；**以后上游再改这段，先跑 `verify` 看 ❌ 再动手**。

**验证结果**：`upstream_sync.py verify` 全绿（exit 0）——8 个 control 的 app.js 与 bsai-patches 一致、视觉补丁
全部「已打」、main/q4s 同指 `Strata-0.1.89`、主引擎 0.1.84 对齐 feed、q4_lite 0.1.89 对齐 feed;
`py_compile` 过；`strata.exe --version` 回 `strata 0.1.89`。

**没做 / 注意**：
- 主引擎 feed 仍是 0.1.84（v0.2.37 的主引擎资产指回 v0.2.34），所以没动。
- 模型一档没动：`Qwen4-35B-A3B-Strata` 下仍全是 v2（`*.strata`），没有 v3。headline 的 +34%/+88% 有相当
  一部分来自 `Compact-v3` 与 `GSQ-RCO-Q4_K_S` 档；只换引擎拿到的是机制性收益（BF16 selector ≈+7%、PLE 缓存、
  融合预填层），要拿满速必须再拉 v3 档（体积未公布，按同档位估 10~26 GB/档，只能放 G 盘）。
- 未重启任何服务、未切档；8086 首次实跑（0.1.89 q4_lite + `main\compact`）仍待验。

## 2026-12-22 补丁回写链路修复 + 跨机跨卡可移植性（「跑在旧版管理器上」这类坑一次修死）

**报告的链路**：`BSAI_Basalt服务.bat` 第 36 行 `python bsai_model_manager.py basalt` → 执行的
`Strata\bsai_model_manager.py` 是**旧版 4 档量化版**（MODELS 只有 Q2_0/IQ2_XS/IQ3_XXS/IQ3_S）→
`start_strata()` 校验抛 `ValueError: Unknown model: basalt` → 引擎线程退出，8081 页面还在但 8087/8088 没起。

**现场核查结论（2026-12-22 实测，别照抄报告里的字节数）**：
- 现网 `Strata\bsai_model_manager.py` 是 **93,962 B / sha256 `e8f097357e88…`**，MODELS 里 basalt / qwen4s /
  qwen4 / flint / deepseek 全在；G 盘三份副本（`BSAI-Workspace\BSAI-LLM-Strata`、
  `BSAI-Workspace\Comfyui_BSAI`、`BSAI-ComfyUI-intel-XPU-…`）同哈希。只有 `_bak_sync_20261207` 里那份
  26 KB 是旧的（备份目录，不参与运行）。所以「8,505 B 旧版」不是当前 live 状态。
- Basalt 其实是装好的：`engines\basalt-0.7.3\bin\basalt.exe`（8088 正在跑，PID 23904）+ 两个 32 GB
  `.basalt` 包（`models\LLM\Qwen4-35B-A3B-Basalt\`），8087 代理在听。不存在「缺引擎 / 缺包」。
- 但**成因是真的**：`Strata\*` 不被 Git 跟踪、补丁靠手动 Copy-Item，上游重装 / 换机拉取就会退回旧文件，
  然后一句 `Unknown model` 让人查半天。这次把它做成三重防呆。

**一、`apply-patches.ps1` 重写**
- 去掉 `Strata\serve\server.py` 的整文件回写（那是上游代码，只认 marker 补丁），改为在末尾验 marker；
  原来它每跑一次必报「不一致」，属于假漂移。
- `-Check` 现在有退出码（1 = 有漂移），可直接进 CI / 定时任务；末尾增加**管理器能力自检**
  （`"basalt"` / `"qwen4s"` / `_SWITCH_LOCK` / `_finish_switch` 四标记），旧版会直接点名。
- 新增 `-Update`：只把「现网先改」的 `strata_manager.py` 存回补丁本，防止下次 `-Check` 因为
  「现网比补丁新」而误判、也防误覆盖。**方向约定写进文件头：默认 补丁 → 现网。**

**二、`tools/upstream_sync.py`：apply 自动修回根目录文件，verify 硬校验**
- 新增 `ROOT_PATCHED` 与 `restore_root_patches()`：`apply` 最后自动处理
  `Strata\bsai_model_manager.py`、`strata_manager.py`、`basalt_ui_proxy.py`。
  判定规则：现网缺能力标记（`"basalt"`/`_SWITCH_LOCK`）或补丁更大 → 换回正本；
  现网比补丁更大 → 只告警不覆盖（绝不冲掉本机新改的代码）。换机、上游重装后一条 `apply` 就自愈。
- `verify` 新增 3 条：上述三份文件与补丁一致。
- `verify` 另加**换卡硬检查**：读引擎 `engine-component.json` 的 `archs` / `min_driver`，和本机
  `nvidia-smi` 的 `compute_cap` / `driver_version` 比。本机实测
  `sm_120 ⊂ [75,86,89,120]`、驱动 `621.24 ≥ 580.65`；不覆盖会直接提示换 cuda12 变体。

**三、`Strata\bsai_model_manager.py`：旧版自己会说话**
- 启动横幅打 `_manager_fingerprint()`（绝对路径 + 字节数 + sha256 头 + 改动时间）+ 能力自检 + 档位清单
  + 整合包根，日志第一屏就能看出跑的是哪份文件。
- `Unknown model` 从一句异常升级成自诊断：正在跑的文件指纹、认识的档位、缺哪些能力、两条修法
  （`apply-patches.ps1` / `upstream_sync.py apply`）、以及「回写后要重启管理器」。

**四、`strata_manager.py`：q4 主引擎 run config 跨机自愈（这次发现的真跨机 bug）**
- `strata-q4-run-8086.json` 里 exe / cwd / lib_dirs / `--pack` / `--native` / `--ple-gguf` /
  `--expert-profile` / tokenizer / mtp / log / vision 全是 `C:\BSAI\…` 绝对路径。
- 换盘符或换电脑后 exe 不存在 → `_reuse_main_cfg()` 判定「不是主引擎形态」→ 退回 q4-lite 形态 →
  而 0.1.81+ 根本没有 `strata-q4-lite.exe` → 8086 直接起不来。
- 新增 `_heal_main_route_cfg()` / `_remap_to_models()` / `_heal_log_path()` /
  `_newest_q4_engine()`：按「插件内最新 q4_lite 引擎 + 本机 `folder_paths.models_dir`」就地重接，
  vision 塔强制跟主 exe 同版本目录，写回前留 `.bak_before_heal`。
- 实测：把整份 json 的 `C:\BSAI` 改成 `E:\OtherPC\BSAI`（不存在的盘），一次
  `_reuse_main_cfg()` 全部接回，`exe/vision/pack/native/tokenizer` 全部 `exists=True`，
  与 0.1.84 老备份的差异只剩 `exe/cwd/lib_dirs/vision` 的版本目录。

**五、异机异卡模拟（在 `%TEMP%` 另建 `<root>\ComfyUI\custom_nodes\BSAI-LLM-Strata`，路径/盘符/深度都不同）**
| 场景 | 结果 |
|---|---|
| 塞一份 4,834 B 旧版管理器再跑 `restore_root_patches()` | 判「缺 "basalt"、_SWITCH_LOCK」→ 换回 93,962 B 正本 |
| `apply-patches.ps1 -Check` | 全绿、exit 0；故意改坏 app.js → 报 1 项待回写、exit 1；去掉 -Check 后回写成功 |
| 空装机（无 control/无引擎）跑 `upstream_sync.py check` | 不崩，正常列出 control/主引擎/q4_lite/dsv41 四项待办 |
| 异路径 `import bsai_model_manager` | `_integration_root()` 正确回到模拟根；`start_strata('basalt-typo')` 输出完整自诊断 |
| 无引擎/无包时 `BasaltManager` | `engine_exe()=None`、`build_config(None,…)` 返回 ".basalt package does not exist" 而不是 traceback |
| `BSAI_STRATA_VARIANT=cuda12`（老驱动/非 Blackwell） | 解析到 0.1.89 q4_lite cuda12（896 MB）与主引擎 cuda12（797 MB） |
| 乱填变体 `rocm-test` | `pick_package()` 返回 None，不崩 |

**六、换一台电脑/换一张卡的落地清单**
1. `pwsh -File bsai-patches\apply-patches.ps1 -Check` → 有 ❌ 就去掉 `-Check` 回写。
2. `python tools\upstream_sync.py check` → 看「待办」；`apply` 装齐 control + q4_lite（+`--dsv41`）。
3. `python tools\upstream_sync.py verify` → 必须全绿（含架构/驱动两条）。非 Ampere/Ada/Blackwell
   （sm_75/86/89/120 之外，如 V100 sm_70、A100 sm_80、H100 sm_90）先设
   `BSAI_STRATA_VARIANT=cuda12` 再 apply；M 系列 Mac 用 `platform=macos-arm64` 的 metal 包。
4. 模型目录只要落在 ComfyUI `models\LLM\` 下（含 `extra_model_paths.yaml` 指向的盘），run config 里的
   老绝对路径会被自愈接管，不需要手工改 json。
5. Basalt 只在 Blackwell 上有原生引擎；其它卡 `BasaltManager` 会明确回「缺引擎/缺包」，不会假装成功。

**七、本机现状（2026-12-22 12:0x）**
- 8081 管理器 PID 30512（11:05:23 启动，**早于本次改动**）：跑的是带 basalt 的版本，但启动横幅/自诊断
  要重启才生效；8087/8088 Basalt 正在跑，8080/8083/8086 未起。
- 未做：没有为了验证去重启管理器、没有切档、没有动 Basalt 会话。若要让本次代码生效，关掉 8081 那个
  控制台、重开对应 bat 即可（引擎不受影响）。
