[CmdletBinding()]
param([int]$Port = 8787, [string]$BindHost = "", [string]$RuntimeDir = "", [switch]$SkipDependencyInstall)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "load-env.ps1")
Import-WhaleRiderEnv
$root = Split-Path -Parent $PSScriptRoot
$BindHost = if ($BindHost) { $BindHost } elseif ($env:APP_HOST) { $env:APP_HOST } else { "127.0.0.1" }
$python = Get-WhaleRiderPython (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe")
$deps = Join-Path $env:LOCALAPPDATA "WhaleRider\python-deps"
if (-not $SkipDependencyInstall -and -not (Test-Path (Join-Path $deps "fastapi"))) { New-Item -ItemType Directory -Force $deps | Out-Null; & $python -m pip install --disable-pip-version-check --target $deps -r (Join-Path $root "requirements.txt") }
if (-not $RuntimeDir) { $RuntimeDir = Join-Path $env:LOCALAPPDATA "WhaleRider" }
$env:APP_HOST = $BindHost; $env:APP_PORT = "$Port"; $env:APP_RUNTIME_DIR = $RuntimeDir; $env:APP_FRONTEND_DIR = Join-Path $RuntimeDir ".backend-only-no-ui"; $env:PYTHONPATH = "$root;$deps" + $(if ($env:PYTHONPATH) { ";$env:PYTHONPATH" } else { "" })
Push-Location $root
try { Write-Host "Backend: http://$BindHost`:$Port"; & $python -m uvicorn backend.app:app --host $BindHost --port $Port --reload --reload-dir (Join-Path $root "backend") }
finally { Pop-Location }
