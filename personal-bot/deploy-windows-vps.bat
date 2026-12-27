@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

echo ========================================================
echo   Personal Zalo AI Auto-Reply - Cai dat Windows VPS
echo ========================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\deploy-windows-vps.ps1" %*
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
  echo [OK] Cai dat / khoi dong hoan tat.
) else (
  echo [LOI] Qua trinh cai dat gap loi (exit code %RC%). Xem thong bao phia tren.
)
echo.
pause
exit /b %RC%
