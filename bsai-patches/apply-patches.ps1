# 把 bsai-patches\ 里的补丁回写到现网文件。
# Strata 升级/重装/换电脑后用：  pwsh -File .\apply-patches.ps1
# 加 -Check  只比对不写入，用来确认现网是否已经是最新补丁（退出码 1 = 有漂移）。
# 加 -Update 把「我们自己改在现网上的文件」存回 bsai-patches（只在本机改完、准备升上游前用）。
#
# 方向约定（很重要，搞反会丢代码）：
#   * 补丁是正本，现网是副本 —— 默认动作是 补丁 → 现网。
#   * 只有 $liveIsSource 里列出的文件是「现网先改、补丁后同步」，用 -Update 存回。
#
# 注意：Strata\serve\server.py 不在回写表里。它是上游代码，BSAI 只打 marker 补丁
# （视觉上报，见 tools\upstream_sync.py 的 native_patch）；整文件覆盖会把新版 control 冻结成旧代码。
# bsai-patches\serve-server*.py 仅作历史快照留存，不参与回写。

param([switch]$Check, [switch]$Update)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent $here

$map = @(
    @{ Patch = 'plugin-strata_manager.py';     Live = 'strata_manager.py' },
    @{ Patch = 'plugin-basalt_ui_proxy.py';    Live = 'basalt_ui_proxy.py' },
    @{ Patch = 'plugin-seppia_ui_proxy.py';    Live = 'seppia_ui_proxy.py' },
    @{ Patch = 'serve-bsai-model-manager.py';  Live = 'Strata\bsai_model_manager.py' },
    @{ Patch = 'serve-webfiles.py';            Live = 'Strata-0.1.82\serve\webfiles.py' },
    @{ Patch = 'tools-qwen4_tokenizer.py';    Live = 'Strata-0.1.82\tools\qwen4_tokenizer.py' },
    @{ Patch = 'serve-web-app.js';             Live = 'Strata\serve\web\app.js' },
    @{ Patch = 'serve-web-index.html';         Live = 'Strata\serve\web\index.html' },
    @{ Patch = 'serve-web-bsai-logo.png';      Live = 'Strata\serve\web\bsai-logo.png' },
    @{ Patch = 'Strata-setup.py';              Live = 'Strata\setup.py' },
    @{ Patch = 'Strata-requirements.txt';      Live = 'Strata\requirements.txt' },
    @{ Patch = 'Strata-tools-ddg_websearch_mcp.py'; Live = 'Strata\tools\ddg_websearch_mcp.py' }
)

# 现网先改、补丁后同步的文件（-Update 只动这些）
$liveIsSource = @('strata_manager.py')

$drift = 0
foreach ($m in $map) {
    $p = Join-Path $here $m.Patch
    $l = Join-Path $root $m.Live
    if (-not (Test-Path -LiteralPath $p)) { "跳过（无补丁）: $($m.Patch)"; continue }
    if (-not (Test-Path -LiteralPath $l)) { "缺少现网文件，跳过: $($m.Live)"; continue }
    $hp = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash
    $hl = (Get-FileHash -LiteralPath $l -Algorithm SHA256).Hash
    if ($hp -eq $hl) { "已一致: $($m.Live)"; continue }

    if ($Update) {
        if ($liveIsSource -notcontains $m.Live) {
            "不一致（手册改现网才用 -Update，已跳过）: $($m.Live)"
            $drift++
            continue
        }
        Copy-Item -LiteralPath $l -Destination $p -Force
        "已存回补丁: $($m.Patch) <- $($m.Live)"
        continue
    }
    if ($Check) { "不一致: $($m.Live)"; $drift++; continue }
    Copy-Item -LiteralPath $p -Destination $l -Force
    "已回写: $($m.Live)"
}

# —— 不再是整文件回写、但必须验证的项 ——
$srv = Join-Path $root 'Strata\serve\server.py'
if (Test-Path -LiteralPath $srv) {
    $hasMarker = Select-String -LiteralPath $srv -Pattern 'BSAI: native vision advertising' -Quiet
    if ($hasMarker) { "已打 marker: Strata\serve\server.py（视觉上报）" }
    else { "缺 marker: Strata\serve\server.py（视觉上报未打，跑 tools\upstream_sync.py apply）"; $drift++ }
}

# 管理器能力自检：旧版只有 4 个 Strata 量化档，basalt/qwen4s 都没有
$mgr = Join-Path $root 'Strata\bsai_model_manager.py'
if (Test-Path -LiteralPath $mgr) {
    $mt = Get-Content -LiteralPath $mgr -Raw
    $miss = @()
    if ($mt -notmatch '"basalt"')   { $miss += 'basalt' }
    if ($mt -notmatch '"qwen4s"')   { $miss += 'qwen4s' }
    if ($mt -notmatch '"glimmer"')  { $miss += 'glimmer' }
    if ($mt -notmatch '"hy4"')      { $miss += 'hy4' }
    if ($mt -notmatch '"nemochonk"') { $miss += 'nemochonk' }
    if ($mt -notmatch '"ninfer"')    { $miss += 'ninfer' }
    if ($mt -notmatch '"seppia"')    { $miss += 'seppia' }
    if ($mt -notmatch '_SWITCH_LOCK') { $miss += 'switch-lock' }
    if ($mt -notmatch '_finish_switch') { $miss += 'orphan-reap' }
    if ($miss.Count -eq 0) { "管理器能力: basalt/qwen4s/glimmer/hy4/nemochonk/ninfer/seppia/switch-lock/orphan-reap 全在" }
    else { "管理器缺能力: $($miss -join ', ') —— 跑一次不带 -Check 的本脚本回写"; $drift++ }
}

# —— 主档运行配置的引擎绑定自愈 ——
# Strata\ 整目录被 .gitignore（不进版本库），上游升级/换电脑会把 strata-*.json 里的
# exe / vision.exe / lib_dirs 还原成旧值（如 engine\strata.exe，该目录早已不存在），
# 表现就是 tools\upstream_sync.py verify 报「主档引擎 exe 可解析: 缺失」。
# 只在“该路径确实不存在”时才改写，幂等，不碰已生效的绑定。
$engRoot = Join-Path $root 'engines\engine'
$bestEng = $null
if (Test-Path -LiteralPath $engRoot) {
    $bestEng = Get-ChildItem -LiteralPath $engRoot -Directory -ErrorAction SilentlyContinue |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'strata.exe') } |
        Sort-Object -Descending { $v = [version]'0.0.0'; if ($_.Name -match '^(\d+\.\d+\.\d+)') { try { $v = [version]$matches[1] } catch { } }; $v } |
        Select-Object -First 1
}
if ($bestEng) {
    $strataDir = Join-Path $root 'Strata'
    $bestRel = '..\engines\engine\' + $bestEng.Name
    $fixExe = {
        param($m)
        $old = $m.Groups[1].Value
        if ($old -match '^[A-Za-z]:') { return $m.Value }
        if (Test-Path -LiteralPath (Join-Path $strataDir $old)) { return $m.Value }
        $leaf = Split-Path -Leaf $old
        if ($leaf -notmatch '\.exe$') { return $m.Value }
        $rel = $bestRel + '\' + $leaf
        if (-not (Test-Path -LiteralPath (Join-Path $strataDir $rel))) { return $m.Value }
        $m.Value.Replace('"' + $old + '"', '"' + $rel + '"')
    }.GetNewClosure()
    foreach ($cf in (Get-ChildItem -LiteralPath $strataDir -Filter 'strata-*.json' -File -ErrorAction SilentlyContinue)) {
        $raw = Get-Content -LiteralPath $cf.FullName -Raw
        $out = [regex]::Replace($raw, '"exe"\s*:\s*"([^"]*)"', $fixExe)
        # lib_dirs 不碰：Strata\engine 是上游存放依赖 DLL 的目录，存在即合法
        if ($out -ne $raw) {
            if ($Check) { "绑定待修: Strata\$($cf.Name)（exe/lib_dirs 指向不存在的旧引擎目录）"; $drift++; continue }
            [IO.File]::WriteAllText($cf.FullName, $out, (New-Object Text.UTF8Encoding($false)))
            "已修绑定: Strata\$($cf.Name) -> $($bestEng.Name)"
        }
    }
} else { "跳过引擎绑定自愈: engines\engine 下找不到 strata.exe" }

if ($Check -and $drift -gt 0) { "`n共 $drift 项待回写（去掉 -Check 执行）。"; exit 1 }
if (-not $Check) {
    "`n改完要重启 8081 管理器才生效（python bsai_model_manager.py <model>）。"
}
exit 0
