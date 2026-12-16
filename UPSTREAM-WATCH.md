# Strata 上游版本追踪

追踪对象：`Niko1221/Strata` Releases（App 打包，内含 control / 引擎两个组件版本）
追踪方式：每日定时任务自动比对，无变化只记一行，出现明显提速才主动通知。

## 基线快照（2026-12-16 升级后）

| 项目 | 本机 | 上游最新 | 备注 |
|---|---|---|---|
| 上游 tag | — | v0.2.32（2026-12-15） | App 版本号 |
| control | 0.1.82 | 0.1.82 | 已对齐；旧 0.1.78 退役到 `engines\control-backup-0.1.78` |
| 引擎（NVIDIA） | 主引擎 0.1.81（`fb649f5f43bb+cuda13.0`）/ q4_lite 0.1.81 | 0.1.81 | 已对齐；Qwen4 走统一 `strata.exe`，无 `strata-q4-lite.exe` |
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
