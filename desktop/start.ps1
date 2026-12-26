# Independent Windows PoC. Its terminal owns the server until Ctrl+C.
param(
    [int]$Port = 18765,
    [string]$Connections
)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot
$homeDir = Join-Path $root ".tools\poc\desktop-$Port"
$workspace = Join-Path $homeDir "workspace"
$python = Join-Path $root "konden-env\Scripts\python.exe"
$electron = Join-Path $PSScriptRoot "node_modules\electron\dist\electron.exe"
$connectionArgs = @()
if ($Connections) {
    $file = Get-Item -LiteralPath $Connections
    if ($file.PSIsContainer) { throw "Expected a connections file" }
    # Konden opens --connections as read-only. Never duplicate keys into the demo home.
    $connectionArgs = @("--connections", $file.FullName)
}
foreach ($required in @($python, $electron, "$root\web\dist\index.html")) {
    if (!(Test-Path -LiteralPath $required)) { throw "Missing $required" }
}
$uri = "http://127.0.0.1:$Port"
$check = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
$check.Start()
$check.Stop()
New-Item -Path $workspace -ItemType Directory -Force | Out-Null
$oldLink = $env:KONDEN_DESKTOP_LINK
$env:KONDEN_DESKTOP_LINK = Join-Path $homeDir "$([guid]::NewGuid()).json"
Push-Location $root
try {
    Start-Process -FilePath $electron -ArgumentList @("`"$PSScriptRoot`"", $uri, "`"--user-data-dir=$homeDir\profile`"")
    & $python -m konden.web --home "$homeDir\home" --workspace $workspace --port $Port @connectionArgs
} finally {
    Pop-Location
    $env:KONDEN_DESKTOP_LINK = $oldLink
}
