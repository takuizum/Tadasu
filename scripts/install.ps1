# Installs (or updates) Tadasu for the current user on Windows. No administrator rights needed.
#   irm https://github.com/takuizum/Tadasu/releases/latest/download/install.ps1 | iex
# Settings and papers are in %LOCALAPPDATA%\Tadasu and are not touched.
$ErrorActionPreference = "Stop"

$Version = "@VERSION@"  # filled in by build_release.sh
# A folder works too (scripts/smoke_test.ps1 installs what build_release.sh made)
$Base = if ($env:TADASU_RELEASE_URL) {
    $env:TADASU_RELEASE_URL
} else {
    "https://github.com/takuizum/Tadasu/releases/download/v$Version"
}

function Find-Uv {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($candidate in @(
        (Join-Path $env:USERPROFILE ".local\bin\uv.exe"),
        (Join-Path $env:USERPROFILE ".cargo\bin\uv.exe")
    )) {
        if (Test-Path $candidate) { return $candidate }
    }
    return $null
}

function Install-Tadasu {
    if (-not [Environment]::Is64BitOperatingSystem) {
        throw "64-bit Windows is required."
    }

    $uv = Find-Uv
    if (-not $uv) {
        Write-Host "Installing uv..."
        Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
        $uv = Find-Uv
        if (-not $uv) {
            throw "uv was not found after installation. Please reopen PowerShell and try again."
        }
    }

    $Constraints = if ($Base -match '^https?://') { "$Base/constraints.txt" } else { Join-Path $Base "constraints.txt" }
    $Wheel = if ($Base -match '^https?://') { "$Base/tadasu-$Version-py3-none-any.whl" } else { Join-Path $Base "tadasu-$Version-py3-none-any.whl" }

    Write-Host "Installing Tadasu $Version (the first run may take a few minutes)..."
    # --managed-python: ensures SQLite extension loading (vector search) works consistently.
    # The constraints are the versions Tadasu was tested with.
    & $uv tool install --force --managed-python --python 3.12 `
        --constraints $Constraints $Wheel
    if ($LASTEXITCODE -ne 0) {
        throw "uv tool install failed (exit code $LASTEXITCODE)."
    }
    & $uv tool update-shell *> $null

    Write-Host ""
    Write-Host "Installed Tadasu $Version."
    Write-Host "Open a new PowerShell (or terminal) and run 'tadasu' to launch the app in your browser."
    Write-Host "Press Ctrl+C in the terminal to stop."
}

Install-Tadasu
