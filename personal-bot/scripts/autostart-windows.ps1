[CmdletBinding()]
param(
  [switch]$Install,
  [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$personalBotDir = Resolve-Path (Join-Path $scriptDir "..")
$venvPython = Join-Path $personalBotDir ".venv\Scripts\python.exe"
$logsDir = Join-Path $personalBotDir "logs"
$logFile = Join-Path $logsDir "personal-bot.log"
$startupDir = [Environment]::GetFolderPath("Startup")
$launcherPath = Join-Path $startupDir "ZaloPersonalAI.vbs"

if ($Uninstall) {
  if (Test-Path $launcherPath) {
    Remove-Item -Force $launcherPath
    Write-Host "Đã gỡ tự khởi động: $launcherPath"
  } else {
    Write-Host "Không tìm thấy mục tự khởi động nào tại: $launcherPath"
  }
  exit 0
}

# Default action is Install when neither flag is specified.
if (-not (Test-Path $venvPython)) {
  throw "Chưa tìm thấy $venvPython. Hãy chạy personal-bot\start-windows.bat setup trước."
}

if (-not (Test-Path $logsDir)) {
  New-Item -ItemType Directory -Force -Path $logsDir | Out-Null
}

function Escape-VbsString([string]$value) {
  return $value.Replace('"', '""')
}

$escapedDir = Escape-VbsString $personalBotDir.Path
$escapedPy = Escape-VbsString $venvPython
$escapedLog = Escape-VbsString $logFile

$vbsContent = @"
Option Explicit
Dim shell, env, cmd
Set shell = CreateObject("WScript.Shell")
Set env = shell.Environment("PROCESS")
env("PYTHONUTF8") = "1"
env("PYTHONUNBUFFERED") = "1"
shell.CurrentDirectory = "$escapedDir"
cmd = "cmd /c """"$escapedPy"" run.py start >> ""$escapedLog"" 2>&1"""
shell.Run cmd, 0, False
"@

Set-Content -Path $launcherPath -Value $vbsContent -Encoding ASCII
Write-Host "Đã cài tự khởi động chạy nền khi đăng nhập Windows:"
Write-Host "  Launcher: $launcherPath"
Write-Host "  Log file: $logFile"
Write-Host "Gỡ bỏ bằng: powershell -ExecutionPolicy Bypass -File scripts/autostart-windows.ps1 -Uninstall"
