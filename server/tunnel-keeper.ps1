# Keeps the Cloudflare Tunnel (https://ajnsapp.izonemax.com) running.
# Started hidden by start-server.ps1. Every 15 s: if cloudflared isn't running,
# (re)start it. Fixes "error 1033" after a reboot, a network drop, or a crash.
# cloudflared.exe, config.yml and the tunnel credentials live in server\tunnel\
# (inside the project), so this works whoever starts it: login, Task Scheduler
# or a terminal.
$ErrorActionPreference = "Continue"
$dir = Join-Path $PSScriptRoot "tunnel"
$exe = Join-Path $dir "cloudflared.exe"
$config = Join-Path $dir "config.yml"
$log = Join-Path $PSScriptRoot "tunnel.log"
$keeperLog = Join-Path $PSScriptRoot "keeper.log"

while ($true) {
    $running = Get-CimInstance Win32_Process -Filter "Name='cloudflared.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*tunnel*run*" }
    if (-not $running) {
        if ((Test-Path $exe) -and (Test-Path $config)) {
            Add-Content $keeperLog "$(Get-Date -Format s) starting tunnel"
            Start-Process -FilePath $exe -ArgumentList "tunnel", "--config", "`"$config`"", "run" `
                -WindowStyle Hidden -RedirectStandardError $log
        } else {
            Add-Content $keeperLog "$(Get-Date -Format s) missing $exe or $config"
        }
    }
    Start-Sleep -Seconds 15
}
