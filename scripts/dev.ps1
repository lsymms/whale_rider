[CmdletBinding()]
param(
    [int]$ApiPort = 8787,
    [string]$BindHost = "",
    [int]$UiPort = 5173,
    [string]$RuntimeDir = "",
    [switch]$SkipDependencyInstall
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
# Run imports and native Node modules on the local disk. Keep source edits in
# the mapped workspace synchronized so Vite and Uvicorn still hot reload.
$devRoot = Join-Path $localRoot "development"
$syncSource = {
    param($sourceRoot, $targetRoot)
    $ErrorActionPreference = "Stop"
    $allowedRoot = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA "WhaleRider\development"))
    if ([IO.Path]::GetFullPath($targetRoot) -ne $allowedRoot) { throw "Unexpected development mirror path." }
    New-Item -ItemType Directory -Force -Path $targetRoot | Out-Null
    foreach ($directory in @("backend", "frontend", "migrations")) {
        $target = [IO.Path]::GetFullPath((Join-Path $targetRoot $directory))
        if (-not $target.StartsWith($allowedRoot + "\", [StringComparison]::OrdinalIgnoreCase)) { throw "Invalid mirror target." }
        & robocopy.exe (Join-Path $sourceRoot $directory) $target /MIR /XD node_modules dist __pycache__ .pytest_cache /XF *.tsbuildinfo /R:1 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
        if ($LASTEXITCODE -gt 7) { throw "Development source sync failed: $directory" }
    }
    $envFile = Join-Path $sourceRoot ".env"
    if (Test-Path -LiteralPath $envFile) { Copy-Item -LiteralPath $envFile -Destination (Join-Path $targetRoot ".env") -Force }
}
& $syncSource $root $devRoot
$frontend = Join-Path $devRoot "frontend"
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
$env:APP_HOST = $BindHost
$env:APP_PORT = "$ApiPort"
$env:APP_RUNTIME_DIR = $RuntimeDir
$env:PYTHONPATH = "$devRoot;$dependencyDir" + $(if ($env:PYTHONPATH) { ";$env:PYTHONPATH" } else { "" })
# The mapped workspace can lock Python bytecode cache replacements on reload.
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:VITE_API_PROXY_TARGET = "http://127.0.0.1:$ApiPort"

# Vite proxies /api to the backend, keeping the browser API requests same-origin.
$node = (Get-Command node.exe -ErrorAction Stop).Source
$viteEntry = Join-Path $frontend "node_modules\vite\bin\vite.js"
# Start-Process joins ArgumentList into a command line: quote paths containing
# spaces and launch Node directly so the tracked process is the actual server.
    $vite = Start-Process -FilePath $node -WorkingDirectory $frontend -ArgumentList @("`"$viteEntry`"", "--host", $BindHost, "--port", "$UiPort", "--strictPort") -WindowStyle Hidden -PassThru
$syncJob = Start-Job -ArgumentList $syncSource.ToString(), $root, $devRoot -ScriptBlock {
    param($syncText, $source, $target)
    $sync = [scriptblock]::Create($syncText)
    while ($true) { & $sync $source $target; Start-Sleep -Seconds 2 }
}
Push-Location $devRoot
try {
    Write-Host "Development UI: http://127.0.0.1:$UiPort"
    Write-Host "API reloader:    http://127.0.0.1:$ApiPort (open the Development UI above for hot updates)"
    & $python -m uvicorn backend.app:app --host $BindHost --port $ApiPort --reload --reload-dir (Join-Path $devRoot "backend")
} finally {
    Pop-Location
    Stop-Job $syncJob
    Remove-Job $syncJob
    if (-not $vite.HasExited) { Stop-Process -Id $vite.Id -Force }
}
