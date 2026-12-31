param(
    [string]$OutputPath = "",
    [string]$WindowsZipPath = ""
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.IO.Compression.FileSystem

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PersonalBotDir = Split-Path -Parent $ScriptDir
$RepoRoot = Split-Path -Parent $PersonalBotDir

if ([string]::IsNullOrWhiteSpace($OutputPath)) {
    $OutputPath = Join-Path $RepoRoot "dist\personal-bot-vps-ready.tar.gz"
} elseif (-not [System.IO.Path]::IsPathRooted($OutputPath)) {
    $OutputPath = Join-Path (Get-Location).Path $OutputPath
}

if ([string]::IsNullOrWhiteSpace($WindowsZipPath)) {
    $WindowsZipPath = Join-Path $RepoRoot "dist\personal-bot-windows-vps.zip"
} elseif (-not [System.IO.Path]::IsPathRooted($WindowsZipPath)) {
    $WindowsZipPath = Join-Path (Get-Location).Path $WindowsZipPath
}

$TarCmd = Get-Command tar -ErrorAction SilentlyContinue
if (-not $TarCmd) {
    throw "Không tìm thấy lệnh 'tar'. Windows 10/11 thường có sẵn bsdtar trong System32."
}

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$Utf8Bom = New-Object System.Text.UTF8Encoding($true)

function Write-Utf8LfFile {
    param(
        [string]$Path,
        [string]$Content
    )
    $Normalized = $Content -replace "`r`n", "`n" -replace "`r", "`n"
    [System.IO.File]::WriteAllText($Path, $Normalized, $Utf8NoBom)
}

function Write-Utf8CrlfFile {
    param(
        [string]$Path,
        [string]$Content
    )
    $Normalized = ($Content -replace "`r`n", "`n" -replace "`r", "`n") -replace "`n", "`r`n"
    [System.IO.File]::WriteAllText($Path, $Normalized, $Utf8NoBom)
}

function Write-Utf8BomCrlfFile {
    param(
        [string]$Path,
        [string]$Content
    )
    $Normalized = ($Content -replace "`r`n", "`n" -replace "`r", "`n") -replace "`n", "`r`n"
    [System.IO.File]::WriteAllText($Path, $Normalized, $Utf8Bom)
}

function Copy-CleanTree {
    param(
        [string]$SourceDir,
        [string]$DestDir
    )
    New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
    Get-ChildItem -Force -Path $SourceDir | ForEach-Object {
        $Name = $_.Name
        if ($_.PSIsContainer) {
            if ($Name -in @("__pycache__", ".venv", "logs", ".git")) {
                return
            }
            Copy-CleanTree -SourceDir $_.FullName -DestDir (Join-Path $DestDir $Name)
        } else {
            if ($Name -like "*.pyc" -or $Name -like "*.pyo") {
                return
            }
            Copy-Item -Force -Path $_.FullName -Destination (Join-Path $DestDir $Name)
        }
    }
}

function Build-NormalizedEnv {
    param([string]$SourceEnvPath)
    $RawEnv = [System.IO.File]::ReadAllText($SourceEnvPath, [System.Text.Encoding]::UTF8)
    $Lines = ($RawEnv -replace "`r`n", "`n" -replace "`r", "`n") -split "`n"
    $Overrides = [ordered]@{
        "SQLITE_DB_PATH"             = "./data/personal-bot.db"
        "PERSONAL_ZALO_COOKIES_PATH" = "./cookies.json"
        "AI_STICKERS_PATH"           = "./stickers.json"
    }
    $SeenKeys = @{}
    $OutLines = New-Object System.Collections.Generic.List[string]
    foreach ($Line in $Lines) {
        $Matched = $false
        foreach ($Key in $Overrides.Keys) {
            if ($Line -match ("^\s*" + [regex]::Escape($Key) + "\s*=")) {
                if (-not $SeenKeys.ContainsKey($Key)) {
                    $OutLines.Add("$Key=$($Overrides[$Key])")
                    $SeenKeys[$Key] = $true
                }
                $Matched = $true
                break
            }
        }
        if (-not $Matched) {
            $OutLines.Add($Line)
        }
    }
    foreach ($Key in $Overrides.Keys) {
        if (-not $SeenKeys.ContainsKey($Key)) {
            $OutLines.Add("$Key=$($Overrides[$Key])")
        }
    }
    return ($OutLines -join "`n").TrimEnd("`n") + "`n"
}

function Copy-RuntimeFiles {
    param(
        [string]$DestBotDir,
        [string]$NormalizedEnvContent
    )
    if ($null -ne $NormalizedEnvContent) {
        Write-Utf8LfFile -Path (Join-Path $DestBotDir ".env") -Content $NormalizedEnvContent
    }
    foreach ($RuntimeFile in @("cookies.json", "stickers.json")) {
        $Src = Join-Path $PersonalBotDir $RuntimeFile
        if (Test-Path $Src) {
            Copy-Item -Force -Path $Src -Destination (Join-Path $DestBotDir $RuntimeFile)
        }
    }
}

$SessionGuid = [guid]::NewGuid().ToString("N")
$LinuxStageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("personal-bot-linux-" + $SessionGuid)
$LinuxStagedBot = Join-Path $LinuxStageRoot "personal-bot"
$WinStageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("personal-bot-win-" + $SessionGuid)
$WinStagedBot = Join-Path $WinStageRoot "personal-bot"

try {
    $HasEnv = Test-Path (Join-Path $PersonalBotDir ".env")
    $HasCookies = Test-Path (Join-Path $PersonalBotDir "cookies.json")
    $HasStickers = Test-Path (Join-Path $PersonalBotDir "stickers.json")
    $NormalizedEnv = $null
    if ($HasEnv) {
        $NormalizedEnv = Build-NormalizedEnv -SourceEnvPath (Join-Path $PersonalBotDir ".env")
    }

    # --- 1. Stage Linux bundle (.tar.gz) ---
    New-Item -ItemType Directory -Force -Path $LinuxStagedBot | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $LinuxStagedBot "scripts") | Out-Null

    foreach ($DirName in @("app", "zlapi", "tests", "knowledge")) {
        $SrcDir = Join-Path $PersonalBotDir $DirName
        if (-not (Test-Path $SrcDir)) {
            throw "Thiếu thư mục bắt buộc: $SrcDir"
        }
        Copy-CleanTree -SourceDir $SrcDir -DestDir (Join-Path $LinuxStagedBot $DirName)
    }

    foreach ($FileName in @("requirements.txt", "run.py", "ecosystem.config.cjs", "start-local.sh", ".env.example", "README.md")) {
        $SrcFile = Join-Path $PersonalBotDir $FileName
        if (-not (Test-Path $SrcFile)) {
            throw "Thiếu file bắt buộc: $SrcFile"
        }
        Copy-Item -Force -Path $SrcFile -Destination (Join-Path $LinuxStagedBot $FileName)
    }

    $DeployShSrc = Join-Path $PersonalBotDir "scripts\deploy-vps.sh"
    if (-not (Test-Path $DeployShSrc)) {
        throw "Thiếu script triển khai Linux VPS: $DeployShSrc"
    }
    Copy-Item -Force -Path $DeployShSrc -Destination (Join-Path $LinuxStagedBot "scripts\deploy-vps.sh")

    foreach ($ShRel in @("scripts\deploy-vps.sh", "start-local.sh")) {
        $ShPath = Join-Path $LinuxStagedBot $ShRel
        if (Test-Path $ShPath) {
            $ShText = [System.IO.File]::ReadAllText($ShPath, [System.Text.Encoding]::UTF8)
            Write-Utf8LfFile -Path $ShPath -Content $ShText
        }
    }
    Copy-RuntimeFiles -DestBotDir $LinuxStagedBot -NormalizedEnvContent $NormalizedEnv

    # --- 2. Stage Windows VPS bundle (.zip) ---
    New-Item -ItemType Directory -Force -Path $WinStagedBot | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $WinStagedBot "scripts") | Out-Null

    foreach ($DirName in @("app", "zlapi", "tests", "knowledge")) {
        Copy-CleanTree -SourceDir (Join-Path $PersonalBotDir $DirName) -DestDir (Join-Path $WinStagedBot $DirName)
    }

    foreach ($FileName in @("requirements.txt", "run.py", ".env.example", "README.md", "start-windows.bat", "manage-windows.bat", "deploy-windows-vps.bat")) {
        $SrcFile = Join-Path $PersonalBotDir $FileName
        if (-not (Test-Path $SrcFile)) {
            throw "Thiếu file bắt buộc cho gói Windows: $SrcFile"
        }
        Copy-Item -Force -Path $SrcFile -Destination (Join-Path $WinStagedBot $FileName)
    }

    foreach ($PsFile in @("deploy-windows-vps.ps1", "autostart-windows.ps1")) {
        $SrcPs = Join-Path $PersonalBotDir ("scripts\" + $PsFile)
        if (-not (Test-Path $SrcPs)) {
            throw "Thiếu script PowerShell bắt buộc cho gói Windows: $SrcPs"
        }
        $DstPs = Join-Path $WinStagedBot ("scripts\" + $PsFile)
        $PsText = [System.IO.File]::ReadAllText($SrcPs, [System.Text.Encoding]::UTF8)
        Write-Utf8BomCrlfFile -Path $DstPs -Content $PsText
    }

    foreach ($BatRel in @("start-windows.bat", "manage-windows.bat", "deploy-windows-vps.bat")) {
        $BatPath = Join-Path $WinStagedBot $BatRel
        if (Test-Path $BatPath) {
            $BatText = [System.IO.File]::ReadAllText($BatPath, [System.Text.Encoding]::UTF8)
            Write-Utf8CrlfFile -Path $BatPath -Content $BatText
        }
    }
    Copy-RuntimeFiles -DestBotDir $WinStagedBot -NormalizedEnvContent $NormalizedEnv

    # --- 3. Pack Linux .tar.gz ---
    $OutDir = Split-Path -Parent $OutputPath
    if (-not [string]::IsNullOrWhiteSpace($OutDir)) {
        New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
    }
    if (Test-Path $OutputPath) {
        Remove-Item -Force -Path $OutputPath
    }
    & $TarCmd.Source -czf $OutputPath -C $LinuxStageRoot personal-bot
    if ($LASTEXITCODE -ne 0) {
        throw "Lệnh tar thất bại (exit code $LASTEXITCODE)."
    }

    # --- 4. Pack Windows .zip ---
    $ZipDir = Split-Path -Parent $WindowsZipPath
    if (-not [string]::IsNullOrWhiteSpace($ZipDir)) {
        New-Item -ItemType Directory -Force -Path $ZipDir | Out-Null
    }
    if (Test-Path $WindowsZipPath) {
        Remove-Item -Force -Path $WindowsZipPath
    }
    [System.IO.Compression.ZipFile]::CreateFromDirectory(
        $WinStageRoot,
        $WindowsZipPath,
        [System.IO.Compression.CompressionLevel]::Optimal,
        $false
    )

    $TarInfo = Get-Item -Path $OutputPath
    $TarKb = [math]::Round($TarInfo.Length / 1024, 1)
    $ZipInfo = Get-Item -Path $WindowsZipPath
    $ZipKb = [math]::Round($ZipInfo.Length / 1024, 1)

    Write-Host "Đã đóng gói đủ 2 bản VPS thành công!" -ForegroundColor Green
    Write-Host "  Windows VPS (.zip)   : $($ZipInfo.FullName) ($ZipKb KB)"
    Write-Host "  Linux VPS (.tar.gz)  : $($TarInfo.FullName) ($TarKb KB)"
    Write-Host "  .env                 : $HasEnv (đã chuẩn hóa đường dẫn tương đối trong bản đóng gói; không sửa .env máy này)"
    Write-Host "  cookies.json         : $HasCookies"
    Write-Host "  stickers.json        : $HasStickers"
    Write-Host ""
    Write-Host "CẢNH BÁO BẢO MẬT: Cả 2 file chứa .env và cookies.json — TUYỆT ĐỐI không gửi/upload công khai." -ForegroundColor Yellow
    Write-Host ""
    Write-Host "[Windows VPS] Copy file .zip qua RDP -> Giải nén (Extract All) -> nhấp đúp deploy-windows-vps.bat"
    Write-Host "[Linux VPS]   scp `"$($TarInfo.FullName)`" root@<IP_VPS>:~/"
    Write-Host "              tar -xzf personal-bot-vps-ready.tar.gz && cd personal-bot && bash scripts/deploy-vps.sh"
}
finally {
    foreach ($Dir in @($LinuxStageRoot, $WinStageRoot)) {
        if (Test-Path $Dir) {
            Remove-Item -Recurse -Force -Path $Dir -ErrorAction SilentlyContinue
        }
    }
}
