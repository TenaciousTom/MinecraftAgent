param(
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
$RepositoryRoot = Split-Path -Parent $PSScriptRoot

if (-not $IsWindows -and $env:OS -ne "Windows_NT") {
    throw "This build script requires Windows."
}

Push-Location $RepositoryRoot
try {
    & $Python -c "import PyInstaller" 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller is missing. Install build requirements with: $Python -m pip install -r requirements-build.txt"
    }

    & $Python -m PyInstaller --clean --noconfirm MinecraftAgent.spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed to build dist\MinecraftAgent.exe."
    }

    Write-Output "Built $RepositoryRoot\dist\MinecraftAgent.exe"
} finally {
    Pop-Location
}
