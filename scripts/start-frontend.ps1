[CmdletBinding()]
param([int]$Port = 5173, [int]$BackendPort = 8787, [string]$BindHost = "127.0.0.1", [switch]$SkipDependencyInstall)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$frontend = Join-Path $root "frontend"
$npm = Get-Command npm.cmd -ErrorAction Stop
if (-not $SkipDependencyInstall -and -not (Test-Path (Join-Path $frontend "node_modules"))) { & $npm.Source ci --prefix $frontend --no-audit --no-fund }
$env:VITE_API_PROXY_TARGET = "http://127.0.0.1:$BackendPort"
Write-Host "Frontend: http://$BindHost`:$Port (backend proxy: $env:VITE_API_PROXY_TARGET)"
& $npm.Source run dev --prefix $frontend -- --host $BindHost --port $Port --strictPort
