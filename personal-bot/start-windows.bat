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
    echo [setup] Da tao file .env tu .env.example.
  )
)

call :ensure_venv
if errorlevel 1 (
  if "%CMD%"=="" pause
  exit /b 1
)

if "%CMD%"=="" goto cmd_start
if /I "%CMD%"=="start" goto cmd_start
if /I "%CMD%"=="menu" goto menu
if /I "%CMD%"=="groq" goto cmd_groq
if /I "%CMD%"=="groq-keys" goto cmd_groq
if /I "%CMD%"=="stickers" goto cmd_stickers
if /I "%CMD%"=="sticker" goto cmd_stickers
if /I "%CMD%"=="ai-test" goto cmd_ai_test
if /I "%CMD%"=="import-nvault" goto cmd_import_nvault

if /I "%CMD%"=="setup" (
  echo [setup] Dang cai lai dependencies tu requirements.txt...
  "%VENV_PY%" -m pip install -q -r requirements.txt
  if errorlevel 1 exit /b 1
  echo ok>"%DEPS_MARKER%"
  echo [setup] Hoan tat.
  exit /b 0
)

if /I "%CMD%"=="check-session" (
  "%VENV_PY%" run.py check-session
  exit /b %ERRORLEVEL%
)

if /I "%CMD%"=="test" (
  "%VENV_PY%" -m unittest discover -s tests -t . -v
  exit /b %ERRORLEVEL%
)

echo Lenh khong hop le: %CMD%
echo Dung: start-windows.bat [start ^| menu ^| groq [list^|add^|remove^|test] ^| stickers [list^|rename^|remove] ^| ai-test [prompt] ^| check-session ^| import-nvault [file] ^| test ^| setup]
exit /b 1

:cmd_start
"%VENV_PY%" run.py start
set "RC=%ERRORLEVEL%"
if "%CMD%"=="" pause
exit /b %RC%

:cmd_groq
set "EXTRA_ARGS="
:collect_groq_args
shift
if "%~1"=="" goto run_groq
set "EXTRA_ARGS=%EXTRA_ARGS% "%~1""
goto collect_groq_args
:run_groq
"%VENV_PY%" run.py groq-keys%EXTRA_ARGS%
exit /b %ERRORLEVEL%

:cmd_stickers
set "EXTRA_ARGS="
:collect_sticker_args
shift
if "%~1"=="" goto run_stickers
set "EXTRA_ARGS=%EXTRA_ARGS% "%~1""
goto collect_sticker_args
:run_stickers
"%VENV_PY%" run.py stickers%EXTRA_ARGS%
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

:menu
echo.
echo =================================================
echo   Personal Zalo AI Auto-Reply (zlapi) - Quan ly
echo =================================================
echo   1. Chay bot tu dong tra loi DM (start)
echo   2. Quan ly nhieu API key Groq (groq)
echo   3. Test AI tra loi nhanh (ai-test)
echo   4. Kiem tra phien Zalo ca nhan (check-session)
echo   5. Nhap cookie tu Multi-Account Vault (.nvault)
echo   6. Mo file cau hinh .env (Notepad)
echo   7. Chay unit tests (test)
echo   8. Xem danh sach sticker yeu thich (stickers)
echo   0. Thoat
echo =================================================
set "CHOICE="
set /p "CHOICE=Chon muc (0-8): "

if "%CHOICE%"=="1" (
  "%VENV_PY%" run.py start
  pause
  goto menu
)
if "%CHOICE%"=="2" (
  "%VENV_PY%" run.py groq-keys
  pause
  goto menu
)
if "%CHOICE%"=="3" goto menu_ai_test
if "%CHOICE%"=="4" (
  "%VENV_PY%" run.py check-session
  pause
  goto menu
)
if "%CHOICE%"=="5" (
  "%VENV_PY%" run.py import-nvault
  pause
  goto menu
)
if "%CHOICE%"=="6" (
  start "" notepad "%~dp0.env"
  goto menu
)
if "%CHOICE%"=="7" (
  "%VENV_PY%" -m unittest discover -s tests -t . -v
  pause
  goto menu
)
if "%CHOICE%"=="8" (
  "%VENV_PY%" run.py stickers list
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
