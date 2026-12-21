@echo off
setlocal
chcp 65001 >nul

set "ROOT=%~dp0.."
for %%I in ("%ROOT%") do set "ROOT=%%~fI"

set "STREAM_SCRIPT=%ROOT%\scripts\stream_capture_agent.cmd"
set "KEYWORD=%~1"
set "BIND_ADDR=%~2"
set "TARGET_FPS=%~3"

if "%KEYWORD%"=="" set "KEYWORD=vlc"
if "%BIND_ADDR%"=="" set "BIND_ADDR=127.0.0.1:17631"
if "%TARGET_FPS%"=="" set "TARGET_FPS=15"

if not exist "%STREAM_SCRIPT%" (
  echo Stream capture script not found: "%STREAM_SCRIPT%"
  pause
  exit /b 1
)

call "%STREAM_SCRIPT%" "%KEYWORD%" "%BIND_ADDR%" "%TARGET_FPS%"
exit /b %errorlevel%
