@echo off
setlocal
chcp 65001 >nul

set "ROOT=%~dp0.."
for %%I in ("%ROOT%") do set "ROOT=%%~fI"

set "AGENT_DIR=%ROOT%\tools\capture-agent"
set "KEYWORD=%~1"
set "BIND_ADDR=%~2"
set "TARGET_FPS=%~3"
set "NO_PAUSE="

if /I "%KEYWORD%"=="/nopause" (
  set "KEYWORD="
  set "NO_PAUSE=1"
)
if /I "%BIND_ADDR%"=="/nopause" (
  set "BIND_ADDR="
  set "NO_PAUSE=1"
)
if /I "%TARGET_FPS%"=="/nopause" (
  set "TARGET_FPS="
  set "NO_PAUSE=1"
)

if "%KEYWORD%"=="" set "KEYWORD=NRC-Win64-Shipping"
if "%BIND_ADDR%"=="" set "BIND_ADDR=127.0.0.1:17631"
if "%TARGET_FPS%"=="" set "TARGET_FPS=15"

if not exist "%AGENT_DIR%\Cargo.toml" (
  echo Capture agent directory not found: "%AGENT_DIR%"
  set "EXIT_CODE=1"
  goto finish
)

if exist "%USERPROFILE%\.cargo\bin\cargo.exe" (
  set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
)

where cargo >nul 2>nul
if errorlevel 1 (
  echo cargo was not found. Please add "%USERPROFILE%\.cargo\bin" to PATH.
  set "EXIT_CODE=1"
  goto finish
)

echo Starting capture-agent continuous memory preview...
echo Keyword: "%KEYWORD%"
echo Bind:    "%BIND_ADDR%"
echo FPS:     "%TARGET_FPS%"
echo.
echo Open frontend Settings / Desktop continuous capture preview.
echo Direct status: http://%BIND_ADDR%/status.json
echo Direct frame:  http://%BIND_ADDR%/frame.bmp
echo Press Ctrl+C to stop.
echo.

cargo run --manifest-path "%AGENT_DIR%\Cargo.toml" -- stream-window "%KEYWORD%" "%BIND_ADDR%" "%TARGET_FPS%"
set "EXIT_CODE=%errorlevel%"

:finish
echo.
if not "%NO_PAUSE%"=="1" (
  echo Press any key to close this window...
  pause >nul
)

endlocal
exit /b %EXIT_CODE%
