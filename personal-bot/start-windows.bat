@echo off
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONUNBUFFERED=1"

cd /d "%~dp0"

set "VENV_PY=%~dp0.venv\Scripts\python.exe"
set "DEPS_MARKER=%~dp0.venv\.deps_ok"
set "CMD=%~1"

if not exist "%~dp0.env" (
  if exist "%~dp0.env.example" (
    copy /Y "%~dp0.env.example" "%~dp0.env" >nul
    echo [setup] Da tao file .env tu .env.example. Hay dien thong tin trong personal-bot\.env.
  )
)

call :ensure_venv
if errorlevel 1 exit /b 1

if /I "%CMD%"=="setup" (
  echo [setup] Dang cai lai dependencies tu requirements.txt...
  "%VENV_PY%" -m pip install -q -r requirements.txt
  if errorlevel 1 exit /b 1
  echo ok>"%DEPS_MARKER%"
  echo [setup] Hoan tat.
  exit /b 0
)

if /I "%CMD%"=="start" (
  "%VENV_PY%" run.py start
  exit /b %ERRORLEVEL%
)

if /I "%CMD%"=="check-session" (
  "%VENV_PY%" run.py check-session
  exit /b %ERRORLEVEL%
)

if /I "%CMD%"=="test" (
  "%VENV_PY%" -m unittest discover -s tests -t . -v
  exit /b %ERRORLEVEL%
)

if /I "%CMD%"=="ai-test" goto cmd_ai_test
if /I "%CMD%"=="import-nvault" goto cmd_import_nvault

if not "%CMD%"=="" (
  echo Lenh khong hop le: %CMD%
  echo Dung: start-windows.bat [start ^| import-nvault [file] ^| ai-test [prompt] ^| check-session ^| test ^| setup]
  exit /b 1
)
goto menu

:cmd_import_nvault
set "EXTRA_ARGS="
:collect_nvault_args
shift
if "%~1"=="" goto run_import_nvault
set "EXTRA_ARGS=%EXTRA_ARGS% "%~1""
goto collect_nvault_args
:run_import_nvault
"%VENV_PY%" run.py import-nvault%EXTRA_ARGS%
exit /b %ERRORLEVEL%

:cmd_ai_test
set "EXTRA_ARGS="
:collect_args
shift
if "%~1"=="" goto run_ai_test
set "EXTRA_ARGS=%EXTRA_ARGS% "%~1""
goto collect_args
:run_ai_test
"%VENV_PY%" run.py ai-test%EXTRA_ARGS%
exit /b %ERRORLEVEL%

:menu
echo.
echo =================================================
echo   Personal Zalo AI Auto-Reply (zlapi) - Local
echo =================================================
echo   1. Chay bot tu dong tra loi DM (start)
echo   2. Kiem tra API AI mien phi (ai-test)
echo   3. Kiem tra phien Zalo ca nhan (check-session)
echo   4. Mo file cau hinh .env (Notepad)
echo   5. Chay unit tests (test)
echo   6. Nhap cookie tu Multi-Account Vault (.nvault)
echo   0. Thoat
echo =================================================
set "CHOICE="
set /p "CHOICE=Chon muc (0-6): "

if "%CHOICE%"=="1" (
  "%VENV_PY%" run.py start
  pause
  goto menu
)
if "%CHOICE%"=="2" goto menu_ai_test
if "%CHOICE%"=="3" (
  "%VENV_PY%" run.py check-session
  pause
  goto menu
)
if "%CHOICE%"=="4" (
  start "" notepad "%~dp0.env"
  goto menu
)
if "%CHOICE%"=="5" (
  "%VENV_PY%" -m unittest discover -s tests -t . -v
  pause
  goto menu
)
if "%CHOICE%"=="6" (
  "%VENV_PY%" run.py import-nvault
  pause
  goto menu
)
if "%CHOICE%"=="0" exit /b 0
goto menu

:menu_ai_test
set "USER_PROMPT="
set /p "USER_PROMPT=Nhap cau hoi test (de trong = mac dinh): "
if "%USER_PROMPT%"=="" (
  "%VENV_PY%" run.py ai-test
) else (
  "%VENV_PY%" run.py ai-test "%USER_PROMPT%"
)
pause
goto menu

:ensure_venv
if not exist "%VENV_PY%" (
  set "SYS_PY="
  where py >nul 2>&1 && set "SYS_PY=py -3"
  if not defined SYS_PY (
    where python >nul 2>&1 && set "SYS_PY=python"
  )
  if not defined SYS_PY (
    echo [loi] Khong tim thay Python 3. Hay cai tai: https://www.python.org/downloads/
    exit /b 1
  )
  echo [setup] Dang tao moi truong ao Python .venv...
  %SYS_PY% -m venv "%~dp0.venv"
  if errorlevel 1 exit /b 1
)
if not exist "%DEPS_MARKER%" (
  echo [setup] Dang cai dat thu vien tu requirements.txt...
  "%VENV_PY%" -m pip install -q -r requirements.txt
  if errorlevel 1 exit /b 1
  echo ok>"%DEPS_MARKER%"
)
exit /b 0
