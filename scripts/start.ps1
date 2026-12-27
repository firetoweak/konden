param(
    [switch]$Web,
    [switch]$FromShortcut
)
$ErrorActionPreference = "Stop"
$projectRoot = Split-Path $PSScriptRoot
$python = Join-Path $projectRoot "konden-env\Scripts\python.exe"
Push-Location $projectRoot
try {
    if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
        throw "Run scripts\setup.ps1 first to prepare Konden."
    }
    if ($Web) {
        & $python -m konden.web @args
    } else {
        & $python -m konden.web --desktop @args
    }
    if ($FromShortcut -and $LASTEXITCODE -ne 0) {
        throw "Konden could not start. Check whether it is already running, or run scripts\start.ps1 in PowerShell for details."
    }
    exit $LASTEXITCODE
}
catch {
    if (!$FromShortcut) { throw }
    (New-Object -ComObject WScript.Shell).Popup($_.Exception.Message, 0, "Konden", 16) | Out-Null
    exit 1
}
finally {
    Pop-Location
}
