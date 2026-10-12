[CmdletBinding()]
param([string]$InstallDirectory = "")

$ErrorActionPreference = "Stop"
if (-not $InstallDirectory) { $InstallDirectory = Join-Path $env:LOCALAPPDATA "WhaleRider\caddy" }
$InstallDirectory = [IO.Path]::GetFullPath($InstallDirectory)
New-Item -ItemType Directory -Force -Path $InstallDirectory | Out-Null

$downloadUrl = "https://caddyserver.com/api/download?os=windows&arch=amd64&p=github.com%2Fcaddy-dns%2Fduckdns"
$temporaryFile = Join-Path $env:TEMP ("whale-rider-caddy-" + [guid]::NewGuid().ToString("N") + ".exe")
$destination = Join-Path $InstallDirectory "caddy.exe"

try {
    Write-Host "Downloading Caddy with the DuckDNS DNS provider from caddyserver.com..."
    Invoke-WebRequest -Uri $downloadUrl -OutFile $temporaryFile -UseBasicParsing
    $modules = & $temporaryFile list-modules
    if ($LASTEXITCODE -ne 0 -or $modules -notcontains "dns.providers.duckdns") {
        throw "The downloaded Caddy build does not contain dns.providers.duckdns."
    }
    Move-Item -LiteralPath $temporaryFile -Destination $destination -Force
    Write-Host "Installed: $destination"
    Write-Host "Version: $(& $destination version)"
} finally {
    if (Test-Path -LiteralPath $temporaryFile) { Remove-Item -LiteralPath $temporaryFile -Force }
}
