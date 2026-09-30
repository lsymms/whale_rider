[CmdletBinding()]
param(
    [string]$OptionSymbol = "NVDA280121C00340000"
)

$ErrorActionPreference = "Stop"
$envLoader = Join-Path $PSScriptRoot "load-env.ps1"; . $envLoader; Import-WhaleRiderEnv
$root = Split-Path -Parent $PSScriptRoot
$python = Get-WhaleRiderPython (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe")
$dependencyDir = Join-Path $env:LOCALAPPDATA "WhaleRider\python-deps"
if (-not (Test-Path -LiteralPath $python)) { throw "Python 3.13 was not found at $python." }
$env:PYTHONPATH = "$root;$dependencyDir" + $(if ($env:PYTHONPATH) { ";$env:PYTHONPATH" } else { "" })
& $python -m backend.adapters.webull.probe_cli --option-symbol $OptionSymbol
if ($LASTEXITCODE -ne 0) { throw "The Webull capability probe failed." }
