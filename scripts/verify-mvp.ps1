[CmdletBinding()]
param(
    [switch]$Full
)

$ErrorActionPreference = "Stop"
$envLoader = Join-Path $PSScriptRoot "load-env.ps1"; . $envLoader; Import-WhaleRiderEnv
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
$python = Get-WhaleRiderPython (Join-Path $repoRoot ".venv\Scripts\python.exe")

Push-Location $repoRoot
try {
    & $python -m pytest tests/e2e -q
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    if ($Full) {
        & $python -m pytest tests/unit -q
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }

    $node = Get-Command node -ErrorAction SilentlyContinue
    if ($node) {
        & node scripts/verify-design.cjs
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        & node tests/contract/core-contracts.cjs
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    } else {
        Write-Warning "Node.js was not found; skipped design and standalone contract checks."
    }
    Write-Host "PASS: local MVP verification completed."
} finally {
    Pop-Location
}
