param(
    [string]$OutputPath = ""
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PersonalBotDir = Split-Path -Parent $ScriptDir
$RepoRoot = Split-Path -Parent $PersonalBotDir

if ([string]::IsNullOrWhiteSpace($OutputPath)) {
    $OutputPath = Join-Path $RepoRoot "dist\personal-bot-vps-ready.tar.gz"
} elseif (-not [System.IO.Path]::IsPathRooted($OutputPath)) {
    $OutputPath = Join-Path (Get-Location).Path $OutputPath
}

$TarCmd = Get-Command tar -ErrorAction SilentlyContinue
if (-not $TarCmd) {
    throw "Không tìm thấy lệnh 'tar'. Windows 10/11 thường có sẵn bsdtar trong System32."
}

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Write-Utf8LfFile {
    param(
        [string]$Path,
        [string]$Content
    )
    $Normalized = $Content -replace "`r`n", "`n" -replace "`r", "`n"
    [System.IO.File]::WriteAllText($Path, $Normalized, $Utf8NoBom)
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

$StagingRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("personal-bot-vps-" + [guid]::NewGuid().ToString("N"))
$StagedBot = Join-Path $StagingRoot "personal-bot"

try {
    New-Item -ItemType Directory -Force -Path $StagedBot | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $StagedBot "scripts") | Out-Null

    foreach ($DirName in @("app", "zlapi", "tests")) {
        $SrcDir = Join-Path $PersonalBotDir $DirName
        if (-not (Test-Path $SrcDir)) {
            throw "Thiếu thư mục bắt buộc: $SrcDir"
        }
        Copy-CleanTree -SourceDir $SrcDir -DestDir (Join-Path $StagedBot $DirName)
    }

    $RootFiles = @(
        "requirements.txt",
        "run.py",
        "ecosystem.config.cjs",
        "start-local.sh",
        ".env.example",
        "README.md"
    )
    foreach ($FileName in $RootFiles) {
        $SrcFile = Join-Path $PersonalBotDir $FileName
        if (-not (Test-Path $SrcFile)) {
            throw "Thiếu file bắt buộc: $SrcFile"
        }
        Copy-Item -Force -Path $SrcFile -Destination (Join-Path $StagedBot $FileName)
    }

    $DeployScriptSrc = Join-Path $PersonalBotDir "scripts\deploy-vps.sh"
    if (-not (Test-Path $DeployScriptSrc)) {
        throw "Thiếu script triển khai VPS: $DeployScriptSrc"
    }
    $DeployScriptDst = Join-Path $StagedBot "scripts\deploy-vps.sh"
    Copy-Item -Force -Path $DeployScriptSrc -Destination $DeployScriptDst

    # Force pure LF (\n) for shell scripts inside staged bundle
    foreach ($ShRel in @("scripts\deploy-vps.sh", "start-local.sh")) {
        $ShPath = Join-Path $StagedBot $ShRel
        if (Test-Path $ShPath) {
            $ShText = [System.IO.File]::ReadAllText($ShPath, [System.Text.Encoding]::UTF8)
            Write-Utf8LfFile -Path $ShPath -Content $ShText
        }
    }

    # Copy local runtime files without modifying originals
    $HasEnv = $false
    $HasCookies = $false
    $HasStickers = $false

    $EnvSrc = Join-Path $PersonalBotDir ".env"
    if (Test-Path $EnvSrc) {
        $HasEnv = $true
        $RawEnv = [System.IO.File]::ReadAllText($EnvSrc, [System.Text.Encoding]::UTF8)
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
        $StagedEnvContent = ($OutLines -join "`n").TrimEnd("`n") + "`n"
        Write-Utf8LfFile -Path (Join-Path $StagedBot ".env") -Content $StagedEnvContent
    }

    $CookiesSrc = Join-Path $PersonalBotDir "cookies.json"
    if (Test-Path $CookiesSrc) {
        $HasCookies = $true
        Copy-Item -Force -Path $CookiesSrc -Destination (Join-Path $StagedBot "cookies.json")
    }

    $StickersSrc = Join-Path $PersonalBotDir "stickers.json"
    if (Test-Path $StickersSrc) {
        $HasStickers = $true
        Copy-Item -Force -Path $StickersSrc -Destination (Join-Path $StagedBot "stickers.json")
    }

    $OutDir = Split-Path -Parent $OutputPath
    if (-not [string]::IsNullOrWhiteSpace($OutDir)) {
        New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
    }
    if (Test-Path $OutputPath) {
        Remove-Item -Force -Path $OutputPath
    }

    & $TarCmd.Source -czf $OutputPath -C $StagingRoot personal-bot
    if ($LASTEXITCODE -ne 0) {
        throw "Lệnh tar thất bại (exit code $LASTEXITCODE)."
    }

    $FileInfo = Get-Item -Path $OutputPath
    $SizeKb = [math]::Round($FileInfo.Length / 1024, 1)

    Write-Host "Đã đóng gói bundle VPS thành công!" -ForegroundColor Green
    Write-Host "  File          : $($FileInfo.FullName)"
    Write-Host "  Dung lượng    : $SizeKb KB"
    Write-Host "  .env          : $HasEnv (đã chuẩn hóa đường dẫn Linux trong bản đóng gói; không sửa .env máy này)"
    Write-Host "  cookies.json  : $HasCookies"
    Write-Host "  stickers.json : $HasStickers"
    Write-Host ""
    Write-Host "CẢNH BÁO BẢO MẬT: File .tar.gz chứa .env và cookies.json — TUYỆT ĐỐI không gửi/upload công khai." -ForegroundColor Yellow
    Write-Host ""
    Write-Host "1) Upload lên VPS:"
    Write-Host "   scp `"$($FileInfo.FullName)`" root@<IP_VPS>:~/"
    Write-Host "2) Giải nén & chạy tự động trên VPS:"
    Write-Host "   tar -xzf personal-bot-vps-ready.tar.gz && cd personal-bot && bash scripts/deploy-vps.sh"
}
finally {
    if (Test-Path $StagingRoot) {
        Remove-Item -Recurse -Force -Path $StagingRoot -ErrorAction SilentlyContinue
    }
}
