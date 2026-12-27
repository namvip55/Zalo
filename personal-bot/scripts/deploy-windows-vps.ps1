[CmdletBinding()]
param(
    [switch]$SkipStart
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]3072

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PersonalBotDir = (Resolve-Path (Join-Path $ScriptDir "..")).Path
Set-Location $PersonalBotDir

$env:PYTHONUTF8 = "1"
$env:PYTHONUNBUFFERED = "1"

function Invoke-Native {
    param(
        [string]$Exe,
        [string[]]$Arguments = @(),
        [switch]$Quiet
    )
    $PrevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if ($Quiet) {
            & $Exe @Arguments 2>$null | Out-Null
        } else {
            & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } | Out-Host
        }
        return [int]$LASTEXITCODE
    } finally {
        $ErrorActionPreference = $PrevPref
    }
}

function Test-Python310Plus {
    param(
        [string]$ExePath,
        [string[]]$PrefixArgs = @()
    )
    if ([string]::IsNullOrWhiteSpace($ExePath)) {
        return $false
    }
    try {
        $ArgsAll = @($PrefixArgs) + @("-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)")
        $Code = Invoke-Native -Exe $ExePath -Arguments $ArgsAll -Quiet
        return ($Code -eq 0)
    } catch {
        return $false
    }
}

function Find-Python310Plus {
    $Candidates = New-Object System.Collections.Generic.List[hashtable]

    $PyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($PyLauncher) {
        $Candidates.Add(@{ Exe = $PyLauncher.Source; Args = @("-3") })
    }

    $PythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($PythonCmd) {
        $Candidates.Add(@{ Exe = $PythonCmd.Source; Args = @() })
    }

    $Patterns = @(
        "C:\Program Files\Python3*\python.exe",
        (Join-Path $env:LocalAppData "Programs\Python\Python3*\python.exe")
    )
    foreach ($Pattern in $Patterns) {
        Get-Item -Path $Pattern -ErrorAction SilentlyContinue |
            Sort-Object FullName -Descending |
            ForEach-Object {
                $Candidates.Add(@{ Exe = $_.FullName; Args = @() })
            }
    }

    foreach ($Cand in $Candidates) {
        if (Test-Python310Plus -ExePath $Cand.Exe -PrefixArgs $Cand.Args) {
            return $Cand
        }
    }
    return $null
}

$PythonSpec = Find-Python310Plus
if (-not $PythonSpec) {
    $OsVer = [System.Environment]::OSVersion.Version
    if ($OsVer.Major -ge 10) {
        $PyVersion = "3.12.8"
        $PyFallbackFolder = "Python312"
    } elseif ($OsVer.Major -eq 6 -and $OsVer.Minor -ge 3) {
        $PyVersion = "3.11.9"
        $PyFallbackFolder = "Python311"
    } else {
        throw "Hệ điều hành Windows NT $($OsVer.Major).$($OsVer.Minor) quá cũ. Cần Windows 8.1 / Server 2012 R2 trở lên."
    }

    Write-Host "[setup] Chưa tìm thấy Python 3.10+. Phát hiện Windows NT $($OsVer.Major).$($OsVer.Minor) — tải Python $PyVersion (64-bit) chính thức..." -ForegroundColor Cyan
    $PyUrl = "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-amd64.exe"
    $InstallerPath = Join-Path $env:TEMP ("python-$PyVersion-amd64-" + [guid]::NewGuid().ToString("N") + ".exe")
    try {
        Invoke-WebRequest -Uri $PyUrl -OutFile $InstallerPath -UseBasicParsing
        Write-Host "[setup] Đang cài đặt Python $PyVersion (silent, bản gọn nhẹ)..." -ForegroundColor Cyan
        $Proc = Start-Process -FilePath $InstallerPath -ArgumentList @(
            "/quiet",
            "InstallAllUsers=1",
            "PrependPath=1",
            "Include_test=0",
            "Include_doc=0",
            "Include_tcltk=0",
            "Include_launcher=0"
        ) -Wait -PassThru
        if ($Proc.ExitCode -ne 0) {
            throw "Cài đặt Python $PyVersion thất bại (exit code $($Proc.ExitCode))."
        }
    } finally {
        if (Test-Path $InstallerPath) {
            Remove-Item -Force -Path $InstallerPath -ErrorAction SilentlyContinue
        }
    }

    # Refresh PATH and re-check common install paths
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [System.Environment]::GetEnvironmentVariable("Path", "User")
    $PythonSpec = Find-Python310Plus
    if (-not $PythonSpec) {
        foreach ($FallbackPath in @(
            "C:\Program Files\$PyFallbackFolder\python.exe",
            (Join-Path $env:LocalAppData "Programs\Python\$PyFallbackFolder\python.exe")
        )) {
            if ((Test-Path $FallbackPath) -and (Test-Python310Plus -ExePath $FallbackPath)) {
                $PythonSpec = @{ Exe = $FallbackPath; Args = @() }
                break
            }
        }
    }
    if (-not $PythonSpec) {
        throw "Không tìm thấy Python 3.10+ sau khi cài đặt. Hãy cài thủ công từ python.org rồi chạy lại."
    }
}

$PrevPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$PyVer = (& $PythonSpec.Exe @($PythonSpec.Args) --version 2>&1 | ForEach-Object { "$_" }) -join " "
$ErrorActionPreference = $PrevPref
Write-Host "[setup] Dùng Python: $PyVer ($($PythonSpec.Exe))" -ForegroundColor Green

$DataDir = Join-Path $PersonalBotDir "data"
$LogsDir = Join-Path $PersonalBotDir "logs"
$LogFile = Join-Path $LogsDir "personal-bot.log"
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
New-Item -ItemType Directory -Force -Path $LogsDir | Out-Null

$EnvFile = Join-Path $PersonalBotDir ".env"
$EnvExample = Join-Path $PersonalBotDir ".env.example"
if (-not (Test-Path $EnvFile) -and (Test-Path $EnvExample)) {
    Copy-Item -Force -Path $EnvExample -Destination $EnvFile
    Write-Host "[setup] Đã tạo .env từ .env.example."
}

$VenvDir = Join-Path $PersonalBotDir ".venv"
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
$DepsMarker = Join-Path $VenvDir ".deps_ok"
if (-not (Test-Path $VenvPy)) {
    Write-Host "[setup] Đang tạo môi trường ảo Python (.venv)..." -ForegroundColor Cyan
    $Rc = Invoke-Native -Exe $PythonSpec.Exe -Arguments (@($PythonSpec.Args) + @("-m", "venv", $VenvDir))
    if ($Rc -ne 0) {
        throw "Tạo .venv thất bại (exit code $Rc)."
    }
}

Write-Host "[setup] Đang nâng cấp pip và cài đặt thư viện từ requirements.txt (--no-cache-dir)..." -ForegroundColor Cyan
$Rc = Invoke-Native -Exe $VenvPy -Arguments @("-m", "pip", "install", "--no-cache-dir", "--upgrade", "pip")
if ($Rc -ne 0) {
    throw "Nâng cấp pip thất bại (exit code $Rc)."
}
$Rc = Invoke-Native -Exe $VenvPy -Arguments @("-m", "pip", "install", "--no-cache-dir", "-r", (Join-Path $PersonalBotDir "requirements.txt"))
if ($Rc -ne 0) {
    throw "Cài thư viện từ requirements.txt thất bại (exit code $Rc)."
}
Set-Content -Path $DepsMarker -Value "ok" -Encoding ASCII

Write-Host "[test] Đang chạy unit tests..." -ForegroundColor Cyan
$Rc = Invoke-Native -Exe $VenvPy -Arguments @("-m", "unittest", "discover", "-s", (Join-Path $PersonalBotDir "tests"), "-t", $PersonalBotDir)
if ($Rc -ne 0) {
    throw "Unit tests thất bại (exit code $Rc)."
}

Write-Host ""
Write-Host "[check] Kiểm tra nhanh cấu hình (không chặn deploy nếu có cảnh báo)..." -ForegroundColor Cyan
$RunPy = Join-Path $PersonalBotDir "run.py"
$Rc = Invoke-Native -Exe $VenvPy -Arguments @($RunPy, "groq-keys", "list")
if ($Rc -ne 0) { Write-Host "[cảnh báo] Không kiểm tra được danh sách Groq keys." -ForegroundColor Yellow }
$Rc = Invoke-Native -Exe $VenvPy -Arguments @($RunPy, "stickers", "list")
if ($Rc -ne 0) { Write-Host "[cảnh báo] Không kiểm tra được danh sách sticker." -ForegroundColor Yellow }
$Rc = Invoke-Native -Exe $VenvPy -Arguments @($RunPy, "check-session")
if ($Rc -ne 0) { Write-Host "[cảnh báo] Chưa xác thực được phiên Zalo ngay lúc này (bot vẫn sẽ được cấu hình chạy nền)." -ForegroundColor Yellow }

function Stop-ExistingBotProcesses {
    param([string]$TargetDir)
    $NormalizedDir = $TargetDir.TrimEnd("\").ToLowerInvariant()
    try {
        $Processes = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction Stop
    } catch {
        $Processes = Get-WmiObject Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue
    }
    foreach ($P in $Processes) {
        $CmdLine = [string]$P.CommandLine
        $ExePath = [string]$P.ExecutablePath
        if ($CmdLine -and ($CmdLine -match "run\.py\s+start") -and (
            ($ExePath -and $ExePath.ToLowerInvariant().StartsWith($NormalizedDir)) -or
            ($CmdLine.ToLowerInvariant().Contains($NormalizedDir))
        )) {
            Write-Host "[service] Dừng tiến trình bot cũ (PID $($P.ProcessId))..."
            Stop-Process -Id $P.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
}

$TaskName = "ZaloPersonalAI"
[void](Invoke-Native -Exe "schtasks.exe" -Arguments @("/End", "/TN", $TaskName) -Quiet)
Stop-ExistingBotProcesses -TargetDir $PersonalBotDir

$Identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$Principal = New-Object Security.Principal.WindowsPrincipal($Identity)
$IsAdmin = $Principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

Write-Host ""
if ($IsAdmin) {
    $TaskArgs = "run.py start --log-file logs\personal-bot.log"
    $HasScheduledTaskCmdlets = [bool](Get-Command Register-ScheduledTask -ErrorAction SilentlyContinue)
    if ($HasScheduledTaskCmdlets) {
        Write-Host "[service] Đăng ký Windows Scheduled Task '$TaskName' (SYSTEM, tự chạy khi bật VPS, không giới hạn 72h)..." -ForegroundColor Cyan
        $Action = New-ScheduledTaskAction -Execute $VenvPy -Argument $TaskArgs -WorkingDirectory $PersonalBotDir
        $Trigger = New-ScheduledTaskTrigger -AtStartup
        $TaskPrincipal = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
        $Settings = New-ScheduledTaskSettingsSet `
            -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries `
            -StartWhenAvailable `
            -ExecutionTimeLimit ([TimeSpan]::Zero) `
            -RestartCount 3 `
            -RestartInterval (New-TimeSpan -Minutes 1) `
            -MultipleInstances IgnoreNew
        Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $TaskPrincipal -Settings $Settings -Force | Out-Null
    } else {
        Write-Host "[service] Đăng ký Scheduled Task '$TaskName' bằng schtasks.exe..." -ForegroundColor Cyan
        $TrValue = "`"$VenvPy`" $TaskArgs"
        $Rc = Invoke-Native -Exe "schtasks.exe" -Arguments @("/Create", "/F", "/TN", $TaskName, "/SC", "ONSTART", "/RU", "SYSTEM", "/RL", "HIGHEST", "/TR", $TrValue) -Quiet
        if ($Rc -ne 0) {
            throw "Tạo Scheduled Task bằng schtasks thất bại (exit code $Rc)."
        }
    }

    if (-not $SkipStart) {
        Write-Host "[service] Đang khởi động task '$TaskName'..." -ForegroundColor Cyan
        if ($HasScheduledTaskCmdlets) {
            Start-ScheduledTask -TaskName $TaskName
        } else {
            [void](Invoke-Native -Exe "schtasks.exe" -Arguments @("/Run", "/TN", $TaskName) -Quiet)
        }
        Start-Sleep -Seconds 2
        if (Test-Path $LogFile) {
            Write-Host "[log] 10 dòng mới nhất từ logs\personal-bot.log:" -ForegroundColor Green
            Get-Content -Path $LogFile -Tail 10 -ErrorAction SilentlyContinue
        } else {
            Write-Host "[service] Task đã được kích hoạt (chờ vài giây để log khởi tạo)." -ForegroundColor Green
        }
    } else {
        Write-Host "[service] Bỏ qua khởi động ngay (-SkipStart)." -ForegroundColor Yellow
    }

    Write-Host ""
    Write-Host "[hoàn tất] Bot đã cài chạy 24/7 trên Windows VPS (Task: $TaskName)." -ForegroundColor Green
    Write-Host "  Xem log live : Get-Content `"$LogFile`" -Wait -Tail 30"
    Write-Host "  Dừng bot     : schtasks /End /TN $TaskName"
    Write-Host "  Bật lại bot  : schtasks /Run /TN $TaskName"
} else {
    Write-Host "[cảnh báo] Không chạy bằng quyền Administrator — chuyển sang tự khởi động theo user hiện tại." -ForegroundColor Yellow
    $AutostartScript = Join-Path $ScriptDir "autostart-windows.ps1"
    $Rc = Invoke-Native -Exe "powershell.exe" -Arguments @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $AutostartScript, "-Install")
    if ($Rc -ne 0) {
        throw "Cài tự khởi động user thất bại (exit code $Rc)."
    }
    if (-not $SkipStart) {
        Start-Process -FilePath $VenvPy -ArgumentList "run.py start --log-file logs\personal-bot.log" -WorkingDirectory $PersonalBotDir -WindowStyle Hidden
        Start-Sleep -Seconds 2
        if (Test-Path $LogFile) {
            Get-Content -Path $LogFile -Tail 10 -ErrorAction SilentlyContinue
        }
    }
    Write-Host ""
    Write-Host "[hoàn tất] Bot đã cấu hình chạy nền theo user hiện tại." -ForegroundColor Green
    Write-Host "  Xem log live : Get-Content `"$LogFile`" -Wait -Tail 30"
}

Write-Host ""
Write-Host "Lệnh điều khiển từ xa ngay trong Zalo 'Cloud của tôi' (My Documents):" -ForegroundColor Cyan
Write-Host "  /bot on     (hoặc /bot bat)  — Bật bot toàn cục"
Write-Host "  /bot off    (hoặc /bot tat)  — Tắt bot toàn cục"
Write-Host "  /bot resume                  — Bật ngay & gỡ hết chờ handover 10p"
Write-Host "  /bot status                  — Xem trạng thái & lượt trả lời hôm nay"
Write-Host "  /bot help                    — Hiện bảng lệnh"
Write-Host ""
Write-Host "Lưu ý: Khi bot trên VPS đã chạy, hãy đóng bot local trên máy tính (và tab Zalo Web trùng phiên)" -ForegroundColor Yellow
Write-Host "để tránh xung đột WebSocket (cmd=3000)." -ForegroundColor Yellow
