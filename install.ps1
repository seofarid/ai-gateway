# AI Gateway by Farid - Zero-Prerequisite Windows Installer
# Works on ANY Windows 10/11 64-bit PC (NO Docker, NO Python, NO Git required!)
$ErrorActionPreference = "Continue"

$RepoZipUrl = "https://github.com/seofarid/ai-gateway/archive/refs/heads/main.zip"
$OllamaZipUrl = "https://github.com/ollama/ollama/releases/latest/download/ollama-windows-amd64.zip"
$CloudflaredExeUrl = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"

$InstallDir = if ($env:INSTALL_DIR) { $env:INSTALL_DIR } else { Join-Path $env:USERPROFILE "ai-gateway" }
$DefaultModel = if ($env:DEFAULT_MODEL) { $env:DEFAULT_MODEL } else { "gemma4:e2b-it-qat" }
$DefaultPort = 47821

$RuntimeDir = Join-Path $InstallDir ".runtime"
$DataDir = Join-Path $InstallDir "data"
$LogsDir = Join-Path $DataDir "logs"
$ModelsDir = Join-Path $DataDir "ollama_models"
$UvDir = Join-Path $RuntimeDir "uv"
$VenvDir = Join-Path $RuntimeDir "venv"
$OllamaDir = Join-Path $RuntimeDir "ollama"
$CloudflaredExe = Join-Path $RuntimeDir "cloudflared.exe"
$PidsFile = Join-Path $RuntimeDir "pids.json"

function New-RandomHex([int]$ByteCount) {
    $bytes = New-Object byte[] $ByteCount
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return ([System.BitConverter]::ToString($bytes) -replace "-", "").ToLowerInvariant()
}

function Write-Utf8NoBom([string]$Path, [string]$Content) {
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $utf8NoBom)
}

function Test-PortFree([int]$Port) {
    foreach ($addr in @([System.Net.IPAddress]::Any, [System.Net.IPAddress]::Loopback, [System.Net.IPAddress]::IPv6Any)) {
        try {
            $listener = [System.Net.Sockets.TcpListener]::new($addr, $Port)
            $listener.Start()
            $listener.Stop()
        } catch {
            return $false
        }
    }
    return $true
}

function Get-FreePort([int[]]$Candidates) {
    foreach ($p in $Candidates) {
        if (Test-PortFree $p) { return $p }
    }
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    $listener.Start()
    $free = $listener.LocalEndpoint.Port
    $listener.Stop()
    return $free
}

function Download-Fast([string]$Url, [string]$OutFile) {
    if (Get-Command curl.exe -ErrorAction SilentlyContinue) {
        curl.exe -fL --progress-bar "$Url" -o "$OutFile"
        if ($LASTEXITCODE -eq 0 -and (Test-Path $OutFile)) { return }
    }
    Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing
}

function Extract-ZipFast([string]$ZipPath, [string]$DestDir) {
    if (-not (Test-Path $DestDir)) { New-Item -ItemType Directory -Path $DestDir -Force | Out-Null }
    if (Get-Command tar.exe -ErrorAction SilentlyContinue) {
        tar.exe -xf "$ZipPath" -C "$DestDir"
        if ($LASTEXITCODE -eq 0) { return }
    }
    Expand-Archive -Path $ZipPath -DestinationPath $DestDir -Force
}

function Stop-ExistingPortable {
    if (Test-Path $PidsFile) {
        try {
            $pids = Get-Content -Path $PidsFile -Raw | ConvertFrom-Json
            foreach ($p in @($pids.caddy, $pids.tunnel, $pids.gateway, $pids.ollama)) {
                if ($p) { Stop-Process -Id ([int]$p) -Force -ErrorAction SilentlyContinue }
            }
        } catch {}
        Remove-Item -Path $PidsFile -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 1
    }
}

Write-Host "=== AI Gateway by Farid - Portable Windows Setup ===" -ForegroundColor Cyan
Write-Host "No Docker, No Python, No Git required!" -ForegroundColor Green

foreach ($d in @($InstallDir, $RuntimeDir, $DataDir, $LogsDir, $ModelsDir)) {
    if (-not (Test-Path $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
}

Stop-ExistingPortable

Write-Host "[1/6] Downloading latest AI Gateway files from GitHub..."
$repoZip = Join-Path $env:TEMP "ai-gateway-main.zip"
$repoExtract = Join-Path $env:TEMP "ai-gateway-extract"
try {
    if (Test-Path $repoExtract) { Remove-Item -Recurse -Force $repoExtract }
    Download-Fast -Url $RepoZipUrl -OutFile $repoZip
    Extract-ZipFast -ZipPath $repoZip -DestDir $repoExtract
    $src = Join-Path $repoExtract "ai-gateway-main"
    Get-ChildItem -Path $src -Force | ForEach-Object {
        if ($_.Name -notin @(".env", "data", ".runtime")) {
            Copy-Item -Path $_.FullName -Destination $InstallDir -Recurse -Force
        }
    }
} finally {
    if (Test-Path $repoZip) { Remove-Item -Force $repoZip -ErrorAction SilentlyContinue }
    if (Test-Path $repoExtract) { Remove-Item -Recurse -Force $repoExtract -ErrorAction SilentlyContinue }
}

Write-Host "[2/6] Setting up portable Python 3.12 environment..."
$UvExe = Join-Path $UvDir "uv.exe"
if (-not (Test-Path $UvExe)) {
    if (-not (Test-Path $UvDir)) { New-Item -ItemType Directory -Path $UvDir -Force | Out-Null }
    $env:UV_INSTALL_DIR = $UvDir
    $env:UV_NO_MODIFY_PATH = "1"
    Invoke-Expression (Invoke-RestMethod -Uri "https://astral.sh/uv/install.ps1")
}
if (-not (Test-Path $UvExe)) {
    Write-Host "Failed to download portable uv runtime." -ForegroundColor Red
    exit 1
}

$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    & "$UvExe" venv "$VenvDir" --python 3.12
}
& "$UvExe" pip install --python "$VenvPython" -r (Join-Path $InstallDir "app\requirements.txt")
if ($LASTEXITCODE -ne 0) {
    Write-Host "Failed to install Python packages." -ForegroundColor Red
    exit 1
}

Write-Host "[3/6] Checking portable Ollama engine (CPU + NVIDIA CUDA)..."
$OllamaExe = ""
$ExistingOllama = Get-Command ollama -ErrorAction SilentlyContinue
if ($ExistingOllama) {
    $OllamaExe = $ExistingOllama.Source
    Write-Host "Using existing Ollama: $OllamaExe" -ForegroundColor Green
} elseif (Test-Path (Join-Path $OllamaDir "ollama.exe")) {
    $OllamaExe = Join-Path $OllamaDir "ollama.exe"
    Write-Host "Using cached portable Ollama." -ForegroundColor Green
} else {
    Write-Host "Downloading official portable Ollama (~1.5 GB, one-time download)..." -ForegroundColor Yellow
    $ollamaZip = Join-Path $env:TEMP "ollama-windows-amd64.zip"
    try {
        Download-Fast -Url $OllamaZipUrl -OutFile $ollamaZip
        Extract-ZipFast -ZipPath $ollamaZip -DestDir $OllamaDir
        $OllamaExe = Join-Path $OllamaDir "ollama.exe"
    } finally {
        if (Test-Path $ollamaZip) { Remove-Item -Force $ollamaZip -ErrorAction SilentlyContinue }
    }
}

if (-not (Test-Path $OllamaExe)) {
    Write-Host "Ollama binary missing after download. Check disk space and internet." -ForegroundColor Red
    exit 1
}

Write-Host "[4/6] Checking portable Cloudflare Tunnel..."
if (-not (Test-Path $CloudflaredExe)) {
    try {
        Download-Fast -Url $CloudflaredExeUrl -OutFile $CloudflaredExe
    } catch {
        Write-Host "Warning: Could not download cloudflared.exe (Local & Wi-Fi links will still work)." -ForegroundColor Yellow
    }
}

Write-Host "[5/6] Creating .env, start.bat & stop.bat..."
$EnvPath = Join-Path $InstallDir ".env"
$NewPass = ""
$AppPort = $DefaultPort

if (-not (Test-Path $EnvPath)) {
    $AppPort = Get-FreePort @(47821, 47822, 47823, 47824, 47825)
    $SessionSecret = New-RandomHex 32
    $NewPass = New-RandomHex 10
    $envLines = @(
        "APP_PORT=$AppPort",
        "DATA_DIR=$DataDir",
        "SESSION_SECRET=$SessionSecret",
        "DEFAULT_ADMIN_PASSWORD=$NewPass",
        "COOKIE_SECURE=false",
        "MAX_API_BODY_MB=12",
        "PROXY_TRUST_MODE=auto",
        "ENGINE_MODE=ollama",
        "OLLAMA_BASE_URL=http://127.0.0.1:11434",
        "BACKEND_URLS=http://127.0.0.1:11434",
        "API_KEY_RATE_LIMIT=60",
        "API_IP_RATE_LIMIT=120",
        "CORS_ALLOW_ORIGIN=*",
        "CLOUDFLARE_TUNNEL_ENABLED=true",
        "TUNNEL_TOKEN=",
        "CUSTOM_DOMAIN_ENABLED=false",
        "CUSTOM_DOMAIN=",
        "CUSTOM_DOMAIN_EMAIL=",
        "CUSTOM_DOMAIN_MODE=caddy",
        "OLLAMA_HOST=127.0.0.1:11434",
        "OLLAMA_MODELS=$ModelsDir",
        "OLLAMA_KEEP_ALIVE=5m",
        "OLLAMA_MAX_LOADED_MODELS=1",
        "OLLAMA_CONTEXT_LENGTH=8192",
        "OLLAMA_FLASH_ATTENTION=1",
        "OLLAMA_KV_CACHE_TYPE=q8_0"
    )
    Write-Utf8NoBom -Path $EnvPath -Content (($envLines -join "`n") + "`n")
} else {
    $portLine = Get-Content -Path $EnvPath | Where-Object { $_ -like "APP_PORT=*" } | Select-Object -First 1
    if ($portLine) {
        $parsedPort = $portLine.Substring("APP_PORT=".Length).Trim()
        if ($parsedPort -match '^\d+$') { $AppPort = [int]$parsedPort }
    }
}

$StartPs1 = @'
$ErrorActionPreference = "Continue"
$InstallDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RuntimeDir = Join-Path $InstallDir ".runtime"
$DataDir = Join-Path $InstallDir "data"
$LogsDir = Join-Path $DataDir "logs"
$EnvPath = Join-Path $InstallDir ".env"
$PidsFile = Join-Path $RuntimeDir "pids.json"
$VenvPython = Join-Path $RuntimeDir "venv\Scripts\python.exe"
$CloudflaredExe = Join-Path $RuntimeDir "cloudflared.exe"
$CaddyDir = Join-Path $RuntimeDir "caddy"
$CaddyExe = Join-Path $CaddyDir "caddy.exe"

if (-not (Test-Path $LogsDir)) { New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null }

Get-Content -Path $EnvPath | ForEach-Object {
    $line = $_.Trim()
    if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
        $idx = $line.IndexOf("=")
        $k = $line.Substring(0, $idx).Trim()
        $v = $line.Substring($idx + 1).Trim()
        [Environment]::SetEnvironmentVariable($k, $v, "Process")
    }
}

$AppPort = if ($env:APP_PORT) { $env:APP_PORT } else { "47821" }
$OllamaExe = if (Test-Path (Join-Path $RuntimeDir "ollama\ollama.exe")) {
    Join-Path $RuntimeDir "ollama\ollama.exe"
} else {
    (Get-Command ollama -ErrorAction SilentlyContinue).Source
}

if (Test-Path $PidsFile) {
    try {
        $old = Get-Content -Path $PidsFile -Raw | ConvertFrom-Json
        foreach ($p in @($old.caddy, $old.tunnel, $old.gateway, $old.ollama)) {
            if ($p) { Stop-Process -Id ([int]$p) -Force -ErrorAction SilentlyContinue }
        }
    } catch {}
    Start-Sleep -Seconds 1
}

$startedPids = @{}

$ollamaRunning = $false
try {
    $chk = Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/tags" -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
    if ($chk.StatusCode -eq 200) { $ollamaRunning = $true }
} catch {}

if (-not $ollamaRunning -and $OllamaExe) {
    $oProc = Start-Process -FilePath $OllamaExe -ArgumentList "serve" -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $LogsDir "ollama.out.log") `
        -RedirectStandardError (Join-Path $LogsDir "ollama.err.log") -PassThru
    $startedPids.ollama = $oProc.Id
}

$gProc = Start-Process -FilePath $VenvPython `
    -ArgumentList @("-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "$AppPort", "--no-server-header") `
    -WorkingDirectory (Join-Path $InstallDir "app") -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogsDir "gateway.out.log") `
    -RedirectStandardError (Join-Path $LogsDir "gateway.err.log") -PassThru
$startedPids.gateway = $gProc.Id

for ($i = 0; $i -lt 20; $i++) {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$AppPort/health" -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
        if ($r.StatusCode -eq 200) { break }
    } catch {}
    Start-Sleep -Seconds 1
}

$TunnelEnabled = if ($env:CLOUDFLARE_TUNNEL_ENABLED) { $env:CLOUDFLARE_TUNNEL_ENABLED.ToLowerInvariant() -ne "false" } else { $true }
if ($TunnelEnabled -and (Test-Path $CloudflaredExe)) {
    try {
        $tLog = Join-Path $LogsDir "tunnel.log"
        $tOut = Join-Path $LogsDir "tunnel.out.log"
        if (Test-Path $tLog) { Remove-Item -Force $tLog -ErrorAction SilentlyContinue }
        $tArgs = if ($env:TUNNEL_TOKEN) {
            @("tunnel", "--no-autoupdate", "run", "--token", $env:TUNNEL_TOKEN)
        } else {
            @("tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:$AppPort")
        }
        $tProc = Start-Process -FilePath $CloudflaredExe `
            -ArgumentList $tArgs `
            -WindowStyle Hidden -RedirectStandardOutput $tOut -RedirectStandardError $tLog -PassThru
        $startedPids.tunnel = $tProc.Id
    } catch {
        Write-Host "Note: Cloudflare Tunnel could not start (Local & Wi-Fi links active)." -ForegroundColor Yellow
    }
}

$SiteCaddy = Join-Path $DataDir "custom_domain\site.caddy"
$CustomDomainOn = ($env:CUSTOM_DOMAIN_ENABLED -and $env:CUSTOM_DOMAIN_ENABLED.ToLowerInvariant() -eq "true")
if ($CustomDomainOn -and (Test-Path $SiteCaddy)) {
    if (-not (Test-Path $CaddyExe)) {
        try {
            New-Item -ItemType Directory -Path $CaddyDir -Force | Out-Null
            $caddyZip = Join-Path $env:TEMP "caddy-windows-amd64.zip"
            $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/caddyserver/caddy/releases/latest" -UseBasicParsing
            $asset = $rel.assets | Where-Object { $_.name -like "*windows_amd64.zip" } | Select-Object -First 1
            if ($asset) {
                Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $caddyZip -UseBasicParsing
                Expand-Archive -Path $caddyZip -DestinationPath $CaddyDir -Force
                Remove-Item -Force $caddyZip -ErrorAction SilentlyContinue
            }
        } catch {
            Write-Host "Warning: Could not download Caddy for custom subdomain." -ForegroundColor Yellow
        }
    }
    if (Test-Path $CaddyExe) {
        $cProc = Start-Process -FilePath $CaddyExe `
            -ArgumentList @("run", "--config", $SiteCaddy, "--adapter", "caddyfile") `
            -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $LogsDir "caddy.out.log") `
            -RedirectStandardError (Join-Path $LogsDir "caddy.err.log") -PassThru
        $startedPids.caddy = $cProc.Id
    }
}

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($PidsFile, ($startedPids | ConvertTo-Json), $utf8NoBom)

$TunnelUrl = ""
if ($TunnelEnabled -and -not $env:TUNNEL_TOKEN) {
    for ($i = 0; $i -lt 12; $i++) {
        $tLog = Join-Path $LogsDir "tunnel.log"
        if (Test-Path $tLog) {
            $txt = Get-Content -Path $tLog -Raw -ErrorAction SilentlyContinue
            if ($txt) {
                $m = [regex]::Matches($txt, 'https://[a-zA-Z0-9.-]+\.trycloudflare\.com')
                if ($m.Count -gt 0) { $TunnelUrl = $m[$m.Count - 1].Value; break }
            }
        }
        Start-Sleep -Seconds 1
    }
}

$LanIp = ""
try {
    $LanIp = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.InterfaceAlias -notlike "*vEthernet*" -and $_.InterfaceAlias -notlike "*WSL*" } |
        Select-Object -First 1 -ExpandProperty IPAddress)
} catch {}

Write-Host ""
Write-Host "AI Gateway by Farid is RUNNING!" -ForegroundColor Green
Write-Host " Local PC Link      : http://localhost:$AppPort"
if ($LanIp) { Write-Host " Wi-Fi / Mobile     : http://${LanIp}:$AppPort" }
if ($TunnelUrl) { Write-Host " Public HTTPS Link  : $TunnelUrl" }
if ($CustomDomainOn -and $env:CUSTOM_DOMAIN) { Write-Host " Custom Subdomain   : https://$($env:CUSTOM_DOMAIN)" }
Write-Host " Stop Server        : Double-click stop.bat"
'@

$StopPs1 = @'
$InstallDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidsFile = Join-Path $InstallDir ".runtime\pids.json"
if (Test-Path $PidsFile) {
    $p = Get-Content -Path $PidsFile -Raw | ConvertFrom-Json
    foreach ($id in @($p.caddy, $p.tunnel, $p.gateway, $p.ollama)) {
        if ($id) { Stop-Process -Id ([int]$id) -Force -ErrorAction SilentlyContinue }
    }
    Remove-Item -Path $PidsFile -Force -ErrorAction SilentlyContinue
    Write-Host "AI Gateway by Farid stopped cleanly." -ForegroundColor Green
} else {
    Write-Host "No running PID file found." -ForegroundColor Yellow
}
'@

Write-Utf8NoBom -Path (Join-Path $InstallDir "start.ps1") -Content $StartPs1
Write-Utf8NoBom -Path (Join-Path $InstallDir "stop.ps1") -Content $StopPs1
Write-Utf8NoBom -Path (Join-Path $InstallDir "start.bat") -Content "@echo off`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"%~dp0start.ps1`"`r`npause`r`n"
Write-Utf8NoBom -Path (Join-Path $InstallDir "stop.bat") -Content "@echo off`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"%~dp0stop.ps1`"`r`npause`r`n"

Write-Host "[6/6] Launching services & checking default model ($DefaultModel)..."
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $InstallDir "start.ps1")

if ($NewPass) {
    $env:DATA_DIR = $DataDir
    $env:DEFAULT_ADMIN_PASSWORD = $NewPass
    $env:SESSION_SECRET = $SessionSecret
    $env:INSTALL_DIR_TMP = $InstallDir
    @'
import os, sys
sys.path.insert(0, os.path.join(os.environ["INSTALL_DIR_TMP"], "app"))
from database import get_db, get_admin_config
from security import hash_password
cfg = get_admin_config()
if cfg and cfg["must_change_password"] == 1:
    salt, pw_hash = hash_password(os.environ["DEFAULT_ADMIN_PASSWORD"])
    with get_db() as conn:
        conn.execute("UPDATE admin_config SET password_salt = ?, password_hash = ? WHERE id = 1", (salt, pw_hash))
'@ | & "$VenvPython" - 1>$null 2>$null
}

$env:OLLAMA_HOST = "127.0.0.1:11434"
$env:OLLAMA_MODELS = $ModelsDir
$installed = (& "$OllamaExe" list 2>$null) -join "`n"
if ($installed -notmatch [regex]::Escape($DefaultModel)) {
    $drive = (Split-Path -Qualifier $InstallDir).TrimEnd(":")
    $freeGb = (Get-PSDrive -Name $drive).Free / 1GB
    if ($freeGb -gt 5.5) {
        Write-Host "Pulling default model $DefaultModel (~4.3 GB)..." -ForegroundColor Yellow
        & "$OllamaExe" pull "$DefaultModel"
    } else {
        Write-Host "Low disk space ($([math]::Round($freeGb, 1)) GB free); skipping default pull." -ForegroundColor Yellow
    }
}

$DisplayPass = if ($NewPass) {
    $NewPass
} else {
    $pwLine = Get-Content -Path $EnvPath | Where-Object { $_ -like "DEFAULT_ADMIN_PASSWORD=*" } | Select-Object -First 1
    if ($pwLine) { $pwLine.Substring("DEFAULT_ADMIN_PASSWORD=".Length).Trim() } else { "" }
}

Write-Host ""
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host " Setup Complete! (Portable Windows - Zero Docker/Python)" -ForegroundColor Green
Write-Host " Install Folder     : $InstallDir"
Write-Host " Local PC Link      : http://localhost:$AppPort"
Write-Host " Default Password   : $DisplayPass" -ForegroundColor Yellow
Write-Host " Next Launch        : Double-click $InstallDir\start.bat"
Write-Host " Stop Anytime       : Double-click $InstallDir\stop.bat"
Write-Host "==========================================================" -ForegroundColor Cyan
