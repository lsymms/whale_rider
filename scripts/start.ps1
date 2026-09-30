[CmdletBinding()]
param(
    [int]$Port = 8787,
    [string]$BindHost = "",
    [string]$RuntimeDir = "",
    [switch]$SkipDependencyInstall,
    [switch]$SkipUiBuild
)

$ErrorActionPreference = "Stop"
$envLoader = Join-Path $PSScriptRoot "load-env.ps1"; . $envLoader; Import-WhaleRiderEnv
$root = Split-Path -Parent $PSScriptRoot
$BindHost = if ($BindHost) { $BindHost } elseif ($env:APP_HOST) { $env:APP_HOST } else { "127.0.0.1" }
$frontend = Join-Path $root "frontend"
$python = Get-WhaleRiderPython (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe")
if (-not (Test-Path -LiteralPath $python)) {
    throw "Python 3.13 was not found at $python. Install Python 3.12+ and update this launcher."
}

$localRoot = Join-Path $env:LOCALAPPDATA "WhaleRider"
$dependencyDir = Join-Path $localRoot "python-deps"
$frontendMirror = Join-Path $localRoot "frontend"
if (-not $SkipDependencyInstall -and ((-not (Test-Path -LiteralPath (Join-Path $dependencyDir "fastapi"))) -or (-not (Test-Path -LiteralPath (Join-Path $dependencyDir "webull"))))) {
    New-Item -ItemType Directory -Force -Path $dependencyDir | Out-Null
    & $python -m pip install --disable-pip-version-check --target $dependencyDir -r (Join-Path $root "requirements.txt")
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
}

if (-not (Test-Path -LiteralPath (Join-Path $frontend "package.json"))) {
    throw "Frontend package metadata was not found at $frontend."
}
if (-not $SkipUiBuild) {
    $npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if ($null -eq $npm) { throw "npm.cmd was not found. Install Node.js 20+ to build the local UI." }
    if (Test-Path -LiteralPath $frontendMirror) { Remove-Item -LiteralPath $frontendMirror -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $frontendMirror | Out-Null
    & robocopy.exe $frontend $frontendMirror /E /XD node_modules dist /NFL /NDL /NJH /NJS
    if ($LASTEXITCODE -gt 7) { throw "Frontend mirror failed with robocopy exit code $LASTEXITCODE." }
    if (-not $SkipDependencyInstall) {
        & $npm.Source ci --prefix $frontendMirror --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw "Frontend dependency installation failed." }
    }
    & $npm.Source run build --prefix $frontendMirror
    if ($LASTEXITCODE -ne 0) { throw "Frontend build failed." }
}
if (-not (Test-Path -LiteralPath (Join-Path $frontendMirror "dist\index.html"))) {
    throw "Frontend build output is missing. Run without -SkipUiBuild."
}

if ([string]::IsNullOrWhiteSpace($RuntimeDir)) { $RuntimeDir = $localRoot }
$env:APP_HOST = $BindHost
$env:APP_PORT = "$Port"
$env:APP_RUNTIME_DIR = $RuntimeDir
$env:APP_FRONTEND_DIR = Join-Path $frontendMirror "dist"
$env:PYTHONPATH = "$root;$dependencyDir" + $(if ($env:PYTHONPATH) { ";$env:PYTHONPATH" } else { "" })

& $python -m uvicorn backend.app:app --host $BindHost --port $Port
