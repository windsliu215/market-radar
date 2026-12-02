@echo off
REM Local runner (optional). Cloud schedule lives in .github/workflows/radar.yml.
REM Usage: local_run.bat now|auto|am|pre
setlocal enabledelayedexpansion
set HERE=%~dp0

if exist "%HERE%env.local" (
  for /f "usebackq tokens=1,* delims==" %%a in ("%HERE%env.local") do set "%%a=%%b"
)

REM 本机抓行情需要代理：把下面这行换成你自己的 proxy CLI 路径，或注释掉（已在运行时）
if defined PROXY_CLI (
  python "%PROXY_CLI%" on
) else (
  echo [warn] PROXY_CLI not set - assuming proxy is already on
)

set RADAR_CACHE=off
set REPORT_DIR=reports-local
set MODE=%1
if "%MODE%"=="" set MODE=auto
python "%HERE%pipeline.py" %MODE%
echo exit=%ERRORLEVEL%