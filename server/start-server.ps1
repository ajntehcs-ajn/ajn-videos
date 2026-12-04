# Starts the downloader server on this PC and opens the Cloudflare Tunnel,
# so the app works from anywhere at https://ajnsapp.izonemax.com (dl.izonemax.com also works).
# Usage:  powershell -ExecutionPolicy Bypass -File start-server.ps1
# Close this window (or press Ctrl+C) to stop both.
# Continue: pip and uvicorn write normal messages to stderr, which must not stop the script.
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

function Start-TunnelKeeper {
    $running = Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*tunnel-keeper.ps1*" }
    if ($running) { return $null }
    Start-Process -FilePath "powershell.exe" `
        -ArgumentList "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File",
                      (Join-Path $PSScriptRoot "tunnel-keeper.ps1") `
        -WindowStyle Hidden -PassThru
}

if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) {
    # Scheduled task re-check (every 5 min): the server is up; make sure the tunnel keeper is too.
    Start-TunnelKeeper | Out-Null
    Write-Host "The server is already running (port 8000 is in use)." -ForegroundColor Yellow
    exit 0
}

if (-not (Test-Path ".venv")) {
    python -m venv .venv
    .\.venv\Scripts\python -m pip install -r requirements.txt
}
# Sites change often; a fresh yt-dlp fixes most "it stopped working" problems.
.\.venv\Scripts\python -m pip install -q -U --disable-pip-version-check yt-dlp

# API key: created once, then reused (the app has the same key built in).
if (-not (Test-Path "api-key.txt")) {
    .\.venv\Scripts\python -c "import secrets;open('api-key.txt','w').write(secrets.token_urlsafe(24))"
}

# The tunnel keeper starts cloudflared and restarts it whenever it stops
# (right after login it may not be ready yet, and networks drop).
$tunnel = Start-TunnelKeeper
Write-Host "Tunnel keeper started: https://ajnsapp.izonemax.com" -ForegroundColor Green

$ip = (Get-NetIPAddress -AddressFamily IPv4 |
       Where-Object { $_.PrefixOrigin -eq "Dhcp" -or $_.IPAddress -like "192.168.*" } |
       Select-Object -First 1).IPAddress
Write-Host "Home Wi-Fi address: http://${ip}:8000"
Write-Host ""
try {
    .\.venv\Scripts\python -m uvicorn main:app --host 0.0.0.0 --port 8000
} finally {
    if ($tunnel -and -not $tunnel.HasExited) { Stop-Process -Id $tunnel.Id -Force }
    Get-CimInstance Win32_Process -Filter "Name='cloudflared.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*video-downloader*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}
