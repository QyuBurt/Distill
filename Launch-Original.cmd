@echo off
setlocal
cd /d "%~dp0"
set "DISTILL_RENDERER=widgets"
if exist "%~dp0Distill.exe" (
    "%~dp0Distill.exe" %*
) else (
    python -B -m distill %*
)
exit /b %errorlevel%
