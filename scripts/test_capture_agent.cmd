@echo off
setlocal
chcp 65001 >nul

set "ROOT=%~dp0.."
for %%I in ("%ROOT%") do set "ROOT=%%~fI"

set "AGENT_DIR=%ROOT%\tools\capture-agent"
set "OUTPUT_DIR=%ROOT%\data\capture_agent"
set "KEYWORD=%~1"
set "NO_PAUSE="

if /I "%KEYWORD%"=="/nopause" (
  set "KEYWORD="
  set "NO_PAUSE=1"
)
if /I "%~2"=="/nopause" set "NO_PAUSE=1"

if "%KEYWORD%"=="" set "KEYWORD=NRC-Win64-Shipping"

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

echo Testing capture-agent window read...
echo Keyword: "%KEYWORD%"
echo Output:  "%OUTPUT_DIR%"
echo.
echo Tip: if the preview contains other windows, move the game window to the front and run again.
echo.

cargo run --manifest-path "%AGENT_DIR%\Cargo.toml" -- probe-window "%KEYWORD%" "%OUTPUT_DIR%"
if errorlevel 1 (
  set "EXIT_CODE=%errorlevel%"
  goto finish
)

echo.
echo Done. Open Settings / Desktop capture test and click refresh.
echo Status:  "%OUTPUT_DIR%\status.json"
echo Preview: "%OUTPUT_DIR%\latest_capture.png"
set "EXIT_CODE=0"

:finish
echo.
if not "%NO_PAUSE%"=="1" (
  echo Press any key to close this window...
  pause >nul
)

endlocal
exit /b %EXIT_CODE%
