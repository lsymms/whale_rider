function Import-WhaleRiderEnv {
    param([string]$Path = (Join-Path (Split-Path -Parent $PSScriptRoot) ".env"))
    if (-not (Test-Path -LiteralPath $Path)) { return }
    foreach ($line in Get-Content -LiteralPath $Path) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$') { [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2].Trim().Trim('"', "'"), "Process") }
    }
}
function Get-WhaleRiderPython { param([string]$Fallback = "python"); if ($env:PYTHON_EXECUTABLE) { return $env:PYTHON_EXECUTABLE }; return $Fallback }
