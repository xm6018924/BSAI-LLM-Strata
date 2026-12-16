# 把 bsai-patches\ 里的补丁回写到现网文件。
# Strata 升级/重装后用：  pwsh -File .\apply-patches.ps1
# 加 -Check 只比对不写入，用来确认现网是否已经是最新补丁。

param([switch]$Check)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent $here

$map = @(
    @{ Patch = 'plugin-strata_manager.py';     Live = 'strata_manager.py' },
    @{ Patch = 'plugin-basalt_ui_proxy.py';    Live = 'basalt_ui_proxy.py' },
    @{ Patch = 'serve-bsai-model-manager.py';  Live = 'Strata\bsai_model_manager.py' },
    @{ Patch = 'serve-server.py';              Live = 'Strata\serve\server.py' },
    # serve/server.py 不再整文件覆盖：tools\upstream_sync.py 用 marker 补丁（视觉上报）
    # 直接打在现网上游文件上，整文件覆盖会把新版 control 冻结成旧代码。
    # serve-server-0182.py 仅作 0.1.82 上游原始快照留存，不参与回写。
    @{ Patch = 'serve-webfiles.py';            Live = 'Strata-0.1.82\serve\webfiles.py' },
    @{ Patch = 'tools-qwen4_tokenizer.py';    Live = 'Strata-0.1.82\tools\qwen4_tokenizer.py' },
    @{ Patch = 'serve-web-app.js';             Live = 'Strata\serve\web\app.js' },
    @{ Patch = 'serve-web-index.html';         Live = 'Strata\serve\web\index.html' },
    @{ Patch = 'serve-web-bsai-logo.png';      Live = 'Strata\serve\web\bsai-logo.png' },
    @{ Patch = 'Strata-setup.py';              Live = 'Strata\setup.py' },
    @{ Patch = 'Strata-requirements.txt';      Live = 'Strata\requirements.txt' },
    @{ Patch = 'Strata-tools-ddg_websearch_mcp.py'; Live = 'Strata\tools\ddg_websearch_mcp.py' }
)

foreach ($m in $map) {
    $p = Join-Path $here $m.Patch
    $l = Join-Path $root $m.Live
    if (-not (Test-Path -LiteralPath $p)) { "跳过（无补丁）: $($m.Patch)"; continue }
    if (-not (Test-Path -LiteralPath $l)) { "缺少现网文件，跳过: $($m.Live)"; continue }
    $hp = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash
    $hl = (Get-FileHash -LiteralPath $l -Algorithm SHA256).Hash
    if ($hp -eq $hl) { "已一致: $($m.Live)"; continue }
    if ($Check) { "不一致: $($m.Live)"; continue }
    Copy-Item -LiteralPath $p -Destination $l -Force
    "已回写: $($m.Live)"
}

if (-not $Check) {
    "`n改完要重启 8081 管理器才生效（python bsai_model_manager.py <model>）。"
}