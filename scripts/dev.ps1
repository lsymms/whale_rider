[CmdletBinding()]
param(
    [int]$ApiPort = 8787,
    [int]$UiPort = 5173,
    [string]$RuntimeDir = "",
    [switch]$SkipDependencyInstall
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$frontend = Join-Path $root "frontend"
$python = Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Python 3.13 was not found at $python. Install Python 3.12+ and update this launcher."
}

$localRoot = Join-Path $env:LOCALAPPDATA "WhaleRider"
$dependencyDir = Join-Path $localRoot "python-deps"
if (-not $SkipDependencyInstall -and ((-not (Test-Path -LiteralPath (Join-Path $dependencyDir "fastapi"))) -or (-not (Test-Path -LiteralPath (Join-Path $dependencyDir "webull"))))) {
    New-Item -ItemType Directory -Force -Path $dependencyDir | Out-Null
    & $python -m pip install --disable-pip-version-check --target $dependencyDir -r (Join-Path $root "requirements.txt")
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
}

$npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
if ($null -eq $npm) { throw "npm.cmd was not found. Install Node.js 20+." }
if (-not $SkipDependencyInstall -and -not (Test-Path -LiteralPath (Join-Path $frontend "node_modules"))) {
    & $npm.Source ci --prefix $frontend --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw "Frontend dependency installation failed." }
}

if ([string]::IsNullOrWhiteSpace($RuntimeDir)) { $RuntimeDir = $localRoot }
$env:APP_HOST = "127.0.0.1"
$env:APP_PORT = "$ApiPort"
$env:APP_RUNTIME_DIR = $RuntimeDir
$env:WEBULL_OPENAPI_TOKEN_DIR = Join-Path $localRoot "sdk-tokens"
$env:PYTHONPATH = "$root;$dependencyDir" + $(if ($env:PYTHONPATH) { ";$env:PYTHONPATH" } else { "" })
$env:VITE_API_PROXY_TARGET = "http://127.0.0.1:$ApiPort"

# Vite proxies /api to the backend, keeping the browser API requests same-origin.
$vite = Start-Process -FilePath $npm.Source -ArgumentList @("--prefix", $frontend, "run", "dev", "--", "--host", "127.0.0.1", "--port", "$UiPort", "--strictPort") -NoNewWindow -PassThru
try {
    Write-Host "Development UI: http://127.0.0.1:$UiPort"
    Write-Host "API reloader:    http://127.0.0.1:$ApiPort"
    & $python -m uvicorn backend.app:app --host 127.0.0.1 --port $ApiPort --reload --reload-dir $root
} finally {
    if (-not $vite.HasExited) { Stop-Process -Id $vite.Id -Force }
}
