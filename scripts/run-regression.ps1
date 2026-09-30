[CmdletBinding()]
param(
    [switch]$SkipDependencyInstall,
    [switch]$KeepFrontendMirror
)

$ErrorActionPreference = "Stop"
$envLoader = Join-Path $PSScriptRoot "load-env.ps1"; . $envLoader; Import-WhaleRiderEnv
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$hostRoot = Join-Path $env:LOCALAPPDATA "WhaleRider\regression"
$pythonDeps = Join-Path $hostRoot "python-deps"
$sourceMirror = Join-Path $hostRoot "source"
$python = Get-WhaleRiderPython (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe")

if (-not (Test-Path -LiteralPath $python)) {
    throw "Python 3.12+ was not found at $python. Set up host-local Python before running regression."
}
New-Item -ItemType Directory -Force -Path $hostRoot | Out-Null

if (-not $SkipDependencyInstall -or (-not (Test-Path -LiteralPath (Join-Path $pythonDeps "fastapi"))) -or (-not (Test-Path -LiteralPath (Join-Path $pythonDeps "webull")))) {
    New-Item -ItemType Directory -Force -Path $pythonDeps | Out-Null
    & $python -m pip install --disable-pip-version-check --target $pythonDeps -r (Join-Path $repoRoot "requirements.txt")
    if ($LASTEXITCODE -ne 0) { throw "Host-local Python dependency installation failed." }
}

# Python imports and npm native modules can both stall or fail when executed from
# an SMB-mapped workspace. Mirror the executable source, tests, and lockfiles to
# the host; dependencies and build output are always host-local.
if (Test-Path -LiteralPath $sourceMirror) { Remove-Item -LiteralPath $sourceMirror -Recurse -Force }
New-Item -ItemType Directory -Force -Path $sourceMirror | Out-Null
# Invoke directly so paths containing spaces remain separate process arguments.
& robocopy.exe $repoRoot $sourceMirror /E /XD .git .venv .pytest_cache node_modules dist runtime data uploads screenshots backups logs /NFL /NDL /NJH /NJS
if ($LASTEXITCODE -gt 7) { throw "Host-local source mirror failed with robocopy exit code $LASTEXITCODE." }

$npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
if ($null -eq $npm) { throw "npm.cmd was not found. Install Node.js 20+." }
Push-Location (Join-Path $sourceMirror "frontend")
try {
    & $npm.Source ci --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw "Frontend dependency installation failed." }
    & $npm.Source test
    if ($LASTEXITCODE -ne 0) { throw "Frontend tests failed." }
    & $npm.Source run build
    if ($LASTEXITCODE -ne 0) { throw "Frontend build failed." }
} finally {
    Pop-Location
}

$env:PYTHONPATH = "$sourceMirror;$pythonDeps" + $(if ($env:PYTHONPATH) { ";$env:PYTHONPATH" } else { "" })
Push-Location $sourceMirror
try {
    & $python -m pytest tests/unit tests/replay tests/e2e -q
    if ($LASTEXITCODE -ne 0) { throw "Python regression tests failed." }
    & node scripts/verify-design.cjs
    if ($LASTEXITCODE -ne 0) { throw "Design verification failed." }
    & node tests/contract/core-contracts.cjs
    if ($LASTEXITCODE -ne 0) { throw "Standalone contract validation failed." }
} finally {
    Pop-Location
    if (-not $KeepFrontendMirror -and (Test-Path -LiteralPath $sourceMirror)) {
        Remove-Item -LiteralPath $sourceMirror -Recurse -Force
    }
}
Write-Host "PASS: host-local regression completed."
