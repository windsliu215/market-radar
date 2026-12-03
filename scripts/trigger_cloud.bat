@echo off
REM Cloud trigger (fallback for GitHub's unreliable cron).
REM Runs in ~3 seconds: tells GitHub Actions to run the pipeline (guard picks am/pre).
REM If the trigger fails (gh missing / no network / auth expired), falls back to
REM running the whole pipeline locally - which needs the proxy to be on.
setlocal enabledelayedexpansion
set HERE=%~dp0..
set MODE=%1
if "%MODE%"=="" set MODE=auto
set LOG=%HERE%\logs\trigger.log
if not exist "%HERE%\logs" mkdir "%HERE%\logs"

echo [%DATE% %TIME%] trigger mode=%MODE% >> "%LOG%"

set GH=gh
where gh >nul 2>&1 || set GH=C:\Program Files\GitHub CLI\gh.exe

"%GH%" -R windsliu215/market-radar workflow run radar.yml -f mode=%MODE% >> "%LOG%" 2>&1
if %ERRORLEVEL%==0 (
  echo [%DATE% %TIME%] dispatched ok >> "%LOG%"
  exit /b 0
)

echo [%DATE% %TIME%] dispatch failed -> local fallback >> "%LOG%"
if exist "%HERE%\env.local" (
  for /f "usebackq tokens=1,* delims==" %%a in ("%HERE%\env.local") do set "%%a=%%b"
)
if defined PROXY_CLI python "%PROXY_CLI%" on >> "%LOG%" 2>&1
set RADAR_CACHE=off
set REPORT_DIR=reports-local
python "%HERE%\pipeline.py" %MODE% >> "%LOG%" 2>&1
echo [%DATE% %TIME%] local run exit=%ERRORLEVEL% >> "%LOG%"