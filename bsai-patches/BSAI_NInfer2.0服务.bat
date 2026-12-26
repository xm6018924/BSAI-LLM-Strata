@echo off
title BSAI NInfer 2.0 Service
echo ==========================================
echo    BSAI NInfer 2.0 [8092] Muse 30B 512K vision
echo ==========================================
echo.

rem ---- Relative paths only: %~dp0 is this bat folder (integration root).
rem      No drive letter, no version number, so the package can move. ----
setlocal
set "PKG=%~dp0"
set "PY=%PKG%python\python.exe"
set "LLM=%PKG%ComfyUI\custom_nodes\BSAI-LLM-Strata"
set "STRATA="
if exist "%LLM%\Strata\bsai_model_manager.py" set "STRATA=%LLM%\Strata"
if not defined STRATA for /f "delims=" %%D in ('dir /b /ad /o-d "%LLM%\Strata*" 2^>nul') do if not defined STRATA if exist "%LLM%\%%D\bsai_model_manager.py" set "STRATA=%LLM%\%%D"
set "MGR=%STRATA%\bsai_model_manager.py"

if not exist "%PY%" (
    echo [BSAI] Python not found: %PY%
    pause
    exit /b 1
)
if not exist "%MGR%" (
    echo [BSAI] Manager not found: %MGR%
    echo [BSAI] Please finish the BSAI-LLM-Strata install first.
    pause
    exit /b 1
)

rem BSAI: repair model folder junctions before touching the model dir
if exist "%~dp0BSAI-Models-LinkSelfHeal.cmd" call "%~dp0BSAI-Models-LinkSelfHeal.cmd"

rem ---- If the 8081 manager is already running, switch it to ninfer ----
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -Command "try { $b=@{model='ninfer'}|ConvertTo-Json -Compress; Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8081/api/switch' -ContentType 'application/json' -Body $b -TimeoutSec 10 | Out-Null; exit 0 } catch { exit 1 }" >nul 2>&1
if errorlevel 1 goto direct

echo [BSAI] Manager already running; switching to NInfer 2.0
echo [BSAI] Muse 30B 512K, vision + video + local ASR
echo [BSAI] Loading the 18 GB artifact takes 30-60 s; keep this window open.
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -Command "$ok=$false; for($i=0;$i -lt 90;$i++){ Start-Sleep -Seconds 10; try { $r=Invoke-RestMethod 'http://127.0.0.1:8081/api/ready?port=0' -TimeoutSec 3; if($r.ready){ Write-Host ('[BSAI] NInfer ready on port ' + $r.port + ' after ' + (($i+1)*10) + ' s'); $ok=$true; break } } catch {} }; if($ok){ exit 0 } else { Write-Host '[BSAI] Timed out: the engine is not ready. See manager-console.log in the Strata folder.'; exit 1 }"
if errorlevel 1 (
    echo [BSAI] Switch did not finish cleanly; see the manager log above.
    pause
    exit /b 1
)
echo [BSAI] Workbench ready, opening http://127.0.0.1:8081/workbench
start "" "http://127.0.0.1:8081/workbench"
echo [BSAI] You can close this window now.
timeout /t 8 >nul
exit /b 0

:direct
echo [BSAI] Starting NInfer 2.0 service [ninfer, engine port 8092] ...
echo [BSAI] First load of the Muse 30B artifact takes 30-60 s, please wait.
echo.
cd /d "%STRATA%"
"%PY%" "bsai_model_manager.py" "ninfer"
if errorlevel 1 (
    echo.
    echo [BSAI] NInfer failed to start. Check the log above.
    pause
)
exit /b 0
