@echo off
setlocal

set "ROOT=%~dp0.."
for %%I in ("%ROOT%") do set "ROOT=%%~fI"

set "BACKEND_DIR=%ROOT%\backend"
set "FRONTEND_DIR=%ROOT%\frontend"

if /I "%~1"=="--check" goto check_only
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0check_runtime.ps1"
if not "%errorlevel%"=="0" goto check_failed

echo Starting backend and frontend dev servers...
echo Backend:  http://127.0.0.1:8001/docs
echo Frontend: http://127.0.0.1:5173

start "Rock PVP Backend" /D "%BACKEND_DIR%" cmd.exe /k python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8001 --access-log --log-level info
start "Rock PVP Frontend" /D "%FRONTEND_DIR%" cmd.exe /k npm.cmd run dev -- --strictPort --open

endlocal
exit /b 0

:check_only
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0check_runtime.ps1" -NoUi
exit /b %errorlevel%

:check_failed
echo Startup check failed. See the message above.
pause
exit /b 1
