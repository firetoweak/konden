param(
    [switch]$Configure,
    [switch]$Check,
    [switch]$Web,
    [string]$ShortcutDirectory
)
$ErrorActionPreference = "Stop"

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $projectRoot
try {
    $pythonVersion = (Get-Content (Join-Path $projectRoot ".python-version") -Raw).Trim()
    $uvVersion = "0.12.19"
    $toolsDir = Join-Path $projectRoot ".tools"
    $uvDir = Join-Path $toolsDir "uv"
    $managedPythonDir = Join-Path $toolsDir "python"
    $uvCacheDir = Join-Path $toolsDir "uv-cache"
    New-Item -ItemType Directory -Force -Path $uvDir, $managedPythonDir, $uvCacheDir | Out-Null

    $env:UV_PYTHON_INSTALL_DIR = $managedPythonDir
    $env:UV_CACHE_DIR = $uvCacheDir
    $env:UV_PYTHON_INSTALL_BIN = "0"
    $env:UV_PYTHON_INSTALL_REGISTRY = "0"
    $env:UV_MANAGED_PYTHON = "1"
    $env:UV_NO_MODIFY_PATH = "1"

    $uv = Join-Path $uvDir "uv.exe"
    $installedUvVersion = if (Test-Path -LiteralPath $uv -PathType Leaf) { & $uv --version } else { "" }
    if ($installedUvVersion -notlike "uv $uvVersion*") {
        $env:UV_INSTALL_DIR = $uvDir
        Invoke-RestMethod "https://releases.astral.sh/github/uv/releases/download/$uvVersion/uv-installer.ps1" | Invoke-Expression
    }
    if (-not (Test-Path -LiteralPath $uv -PathType Leaf)) {
        throw "uv install failed: $uv was not found"
    }

    # uv venv downloads managed Python when needed; repeated setup should not touch a valid runtime.
    $environmentDir = Join-Path $projectRoot "konden-env"
    $python = Join-Path $environmentDir "Scripts\python.exe"
    $createEnvironment = -not (Test-Path -LiteralPath $python -PathType Leaf)
    if (-not $createEnvironment) {
        $basePrefix = & $python -c "import sys; print(sys.base_prefix)"
        $pythonRoot = [System.IO.Path]::GetFullPath($managedPythonDir).TrimEnd('\') + '\'
        if ($LASTEXITCODE -ne 0 -or -not $basePrefix.StartsWith($pythonRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            $createEnvironment = $true
        }
    }
    if ($createEnvironment) {
        & $uv venv --clear --python $pythonVersion --managed-python $environmentDir
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to create the project Python environment."
        }
    }

    $environmentPythonVersion = & $python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
    $basePrefix = & $python -c "import sys; print(sys.base_prefix)"
    $pythonRoot = [System.IO.Path]::GetFullPath($managedPythonDir).TrimEnd('\') + '\'
    if ($LASTEXITCODE -ne 0 -or $environmentPythonVersion -ne $pythonVersion -or -not $basePrefix.StartsWith($pythonRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "konden-env is not using the project Python. Delete konden-env and run this script again."
    }

    $setupArgs = @()
    if ($Configure) { $setupArgs += "--configure" }
    if ($Check) { $setupArgs += "--check" }
    if ($Web) { $setupArgs += "--web" }
    if ($ShortcutDirectory) { $setupArgs += @("--shortcut-directory", $ShortcutDirectory) }
    & $python -m scripts.setup @setupArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Project setup failed. See the failed step above." -ForegroundColor Red
        exit $LASTEXITCODE
    }
}
finally {
    Pop-Location
}
