[CmdletBinding()]
param(
    [switch]$SkipStart
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PersonalBotDir = (Resolve-Path (Join-Path $ScriptDir "..")).Path
Set-Location $PersonalBotDir

$env:PYTHONUTF8 = "1"
$env:PYTHONUNBUFFERED = "1"

function Test-Python310Plus {
    param(
        [string]$ExePath,
        [string[]]$PrefixArgs = @()
    )
    if ([string]::IsNullOrWhiteSpace($ExePath)) {
        return $false
    }
    try {
        & $ExePath @PrefixArgs -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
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
    Write-Host "[setup] Chưa tìm thấy Python 3.10+. Đang tải Python 3.12.8 (64-bit) chính thức..." -ForegroundColor Cyan
    $PyUrl = "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe"
    $InstallerPath = Join-Path $env:TEMP ("python-3.12.8-amd64-" + [guid]::NewGuid().ToString("N") + ".exe")
    try {
        Invoke-WebRequest -Uri $PyUrl -OutFile $InstallerPath -UseBasicParsing
        Write-Host "[setup] Đang cài đặt Python 3.12.8 (silent, bản gọn nhẹ)..." -ForegroundColor Cyan
        $Proc = Start-Process -FilePath $InstallerPath -ArgumentList @(
            "/quiet",
            "InstallAllUsers=1",
            "PrependPath=1",
            "Include_test=0",
            "Include_doc=0",
            "Include_tcltk=0"
        ) -Wait -PassThru
        if ($Proc.ExitCode -ne 0) {
            throw "Cài đặt Python thất bại (exit code $($Proc.ExitCode))."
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
            "C:\Program Files\Python312\python.exe",
            (Join-Path $env:LocalAppData "Programs\Python\Python312\python.exe")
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

$PyVer = (& $PythonSpec.Exe @($PythonSpec.Args) --version 2>&1) -join " "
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
    & $PythonSpec.Exe @($PythonSpec.Args) -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) {
        throw "Tạo .venv thất bại (exit code $LASTEXITCODE)."
    }
}

Write-Host "[setup] Đang nâng cấp pip và cài đặt thư viện từ requirements.txt..." -ForegroundColor Cyan
& $VenvPy -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) {
    throw "Nâng cấp pip thất bại (exit code $LASTEXITCODE)."
}
& $VenvPy -m pip install -r (Join-Path $PersonalBotDir "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    throw "Cài thư viện từ requirements.txt thất bại (exit code $LASTEXITCODE)."
}
Set-Content -Path $DepsMarker -Value "ok" -Encoding ASCII

Write-Host "[test] Đang chạy unit tests..." -ForegroundColor Cyan
& $VenvPy -m unittest discover -s (Join-Path $PersonalBotDir "tests") -t $PersonalBotDir
if ($LASTEXITCODE -ne 0) {
    throw "Unit tests thất bại (exit code $LASTEXITCODE)."
}

Write-Host ""
Write-Host "[check] Kiểm tra nhanh cấu hình (không chặn deploy nếu có cảnh báo)..." -ForegroundColor Cyan
& $VenvPy (Join-Path $PersonalBotDir "run.py") groq-keys list
if ($LASTEXITCODE -ne 0) { Write-Host "[cảnh báo] Không kiểm tra được danh sách Groq keys." -ForegroundColor Yellow }
& $VenvPy (Join-Path $PersonalBotDir "run.py") stickers list
if ($LASTEXITCODE -ne 0) { Write-Host "[cảnh báo] Không kiểm tra được danh sách sticker." -ForegroundColor Yellow }
& $VenvPy (Join-Path $PersonalBotDir "run.py") check-session
if ($LASTEXITCODE -ne 0) { Write-Host "[cảnh báo] Chưa xác thực được phiên Zalo ngay lúc này (bot vẫn sẽ được cấu hình chạy nền)." -ForegroundColor Yellow }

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
& schtasks.exe /End /TN $TaskName 2>$null | Out-Null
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
        & schtasks.exe /Create /F /TN $TaskName /SC ONSTART /RU SYSTEM /RL HIGHEST /TR $TrValue | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "Tạo Scheduled Task bằng schtasks thất bại (exit code $LASTEXITCODE)."
        }
    }

    if (-not $SkipStart) {
        Write-Host "[service] Đang khởi động task '$TaskName'..." -ForegroundColor Cyan
        if ($HasScheduledTaskCmdlets) {
            Start-ScheduledTask -TaskName $TaskName
        } else {
            & schtasks.exe /Run /TN $TaskName | Out-Null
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
    & powershell -NoProfile -ExecutionPolicy Bypass -File $AutostartScript -Install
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
