[CmdletBinding()]
param(
    [string]$PublicHost = "",
    [int]$PublicPort = 0,
    [int]$FrontendPort = 0,
    [int]$BackendPort = 0,
    [switch]$SkipDependencyInstall
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "load-env.ps1")
Import-WhaleRiderEnv

$root = Split-Path -Parent $PSScriptRoot
$PublicHost = if ($PublicHost) { $PublicHost } elseif ($env:PUBLIC_HTTPS_HOST) { $env:PUBLIC_HTTPS_HOST } else { "whaleriding.duckdns.org" }
$PublicPort = if ($PublicPort -gt 0) { $PublicPort } elseif ($env:PUBLIC_HTTPS_PORT) { [int]$env:PUBLIC_HTTPS_PORT } else { 5173 }
$FrontendPort = if ($FrontendPort -gt 0) { $FrontendPort } elseif ($env:FRONTEND_INTERNAL_PORT) { [int]$env:FRONTEND_INTERNAL_PORT } else { 5174 }
$BackendPort = if ($BackendPort -gt 0) { $BackendPort } elseif ($env:APP_PORT) { [int]$env:APP_PORT } else { 8787 }

if ($PublicHost -notmatch '^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$') {
    throw "PUBLIC_HTTPS_HOST must be a hostname without a scheme, path, or port."
}
if ($PublicPort -eq $FrontendPort) {
    throw "PUBLIC_HTTPS_PORT and FRONTEND_INTERNAL_PORT must differ so Caddy and Vite do not compete for the same port."
}
if ([string]::IsNullOrWhiteSpace($env:DUCKDNS_API_TOKEN)) {
    throw "DUCKDNS_API_TOKEN is missing. Add the token from duckdns.org to the ignored .env file."
}

$managedCaddy = Join-Path $env:LOCALAPPDATA "WhaleRider\caddy\caddy.exe"
$caddy = if ($env:CADDY_EXECUTABLE) {
    if (-not (Test-Path -LiteralPath $env:CADDY_EXECUTABLE)) { throw "CADDY_EXECUTABLE does not exist: $env:CADDY_EXECUTABLE" }
    (Resolve-Path -LiteralPath $env:CADDY_EXECUTABLE).Path
} elseif (Test-Path -LiteralPath $managedCaddy) {
    $managedCaddy
} else {
    $command = Get-Command caddy.exe -ErrorAction SilentlyContinue
    if ($null -eq $command) {
        throw "Caddy was not found. Install it with 'winget install CaddyServer.Caddy', or set CADDY_EXECUTABLE in .env."
    }
    $command.Source
}
$caddyModules = & $caddy list-modules
if ($LASTEXITCODE -ne 0 -or $caddyModules -notcontains "dns.providers.duckdns") {
    throw "This Caddy binary lacks the DuckDNS DNS provider. Run scripts\install-caddy-duckdns.ps1."
}

$frontendScript = Join-Path $PSScriptRoot "start-frontend.ps1"
$frontendArgs = @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$frontendScript`"",
    "-Port", "$FrontendPort", "-BackendPort", "$BackendPort", "-BindHost", "127.0.0.1"
)
if ($SkipDependencyInstall) { $frontendArgs += "-SkipDependencyInstall" }

$env:PUBLIC_HTTPS_HOST = $PublicHost
$env:PUBLIC_HTTPS_PORT = "$PublicPort"
$env:FRONTEND_INTERNAL_PORT = "$FrontendPort"
$env:APP_PORT = "$BackendPort"

$frontend = Start-Process -FilePath "powershell.exe" -ArgumentList $frontendArgs -WorkingDirectory $root -WindowStyle Hidden -PassThru
try {
    Write-Host "Frontend (HTTPS): https://$PublicHost`:$PublicPort/"
    Write-Host "Vite (loopback):   http://127.0.0.1:$FrontendPort/"
    Write-Host "Backend:           http://127.0.0.1:$BackendPort/"
    Write-Host "Caddy will obtain and renew the TLS certificate using DuckDNS DNS validation."
    & $caddy run --config (Join-Path $root "Caddyfile") --adapter caddyfile
    if ($LASTEXITCODE -ne 0) { throw "Caddy exited with code $LASTEXITCODE." }
} finally {
    if (-not $frontend.HasExited) { Stop-Process -Id $frontend.Id -Force }
}
