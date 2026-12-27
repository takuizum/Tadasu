# Installs what scripts/build_release.sh made into release/ with release/install.ps1, the way a
# user would, but into a throwaway folder, then starts it and asks the page and the API.
# Touches nothing of the real installation or settings.
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

# A free port: whatever answers on a fixed one could pass for Tadasu
$listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
$listener.Start()
$Port = $listener.LocalEndpoint.Port
$listener.Stop()

$Work = Join-Path ([System.IO.Path]::GetTempPath()) ("tadasu-smoke-" + [System.Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $Work | Out-Null

$Server = $null
$SavedEnv = @{}
foreach ($name in @("UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_TOOL_DIR", "UV_TOOL_BIN_DIR", "TADASU_RELEASE_URL", "TADASU_HOME")) {
    $SavedEnv[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}

try {
    # uv's own cache and Pythons stay where they are, so a second run is quick
    $env:UV_CACHE_DIR = (& uv cache dir).Trim()
    $env:UV_PYTHON_INSTALL_DIR = (& uv python dir).Trim()
    $env:UV_TOOL_DIR = Join-Path $Work "tools"
    $env:UV_TOOL_BIN_DIR = Join-Path $Work "bin"
    $env:TADASU_RELEASE_URL = Join-Path $RepoRoot "release"

    & (Join-Path $RepoRoot "release\install.ps1")
    if ($LASTEXITCODE -ne 0) {
        throw "install.ps1 failed with exit code $LASTEXITCODE"
    }

    $TadasuExe = Join-Path $env:UV_TOOL_BIN_DIR "tadasu.exe"
    if (-not (Test-Path $TadasuExe)) {
        throw "tadasu.exe が見つかりません: $TadasuExe"
    }

    $DataDir = Join-Path $Work "data"
    $OutLog = Join-Path $Work "stdout.log"
    $ErrLog = Join-Path $Work "stderr.log"
    $env:TADASU_HOME = $DataDir

    $Server = Start-Process -FilePath $TadasuExe `
        -ArgumentList @("--no-browser", "--port", "$Port") `
        -RedirectStandardOutput $OutLog `
        -RedirectStandardError $ErrLog `
        -PassThru `
        -NoNewWindow

    $BaseUrl = "http://localhost:$Port"
    $Ready = $false
    for ($i = 0; $i -lt 120; $i++) {
        if ($Server.HasExited) {
            if (Test-Path $OutLog) { Get-Content $OutLog }
            if (Test-Path $ErrLog) { Get-Content $ErrLog }
            throw "Tadasu が起動途中で終了しました（終了コード $($Server.ExitCode)）"
        }
        try {
            $health = Invoke-RestMethod -Uri "$BaseUrl/api/health" -TimeoutSec 2
            if ($health.code) {
                $Ready = $true
                break
            }
        } catch {
            # Not ready yet
        }
        Start-Sleep -Milliseconds 500
    }

    if (-not $Ready) {
        if (Test-Path $OutLog) { Get-Content $OutLog }
        if (Test-Path $ErrLog) { Get-Content $ErrLog }
        throw "起動確認がタイムアウトしました"
    }

    $page = (Invoke-WebRequest -Uri "$BaseUrl/" -UseBasicParsing -TimeoutSec 5).Content
    if ($page -notmatch '<div id="root">') {
        throw "画面が返りません"
    }
    $null = Invoke-RestMethod -Uri "$BaseUrl/api/diagnostics" -TimeoutSec 5
    if (-not (Test-Path $DataDir)) {
        throw "TADASU_HOME が使われていません"
    }

    Write-Host "OK: インストール・起動・画面・API"
} finally {
    if ($Server -and -not $Server.HasExited) {
        Stop-Process -Id $Server.Id -Force -ErrorAction SilentlyContinue
        $Server.WaitForExit(5000) | Out-Null
    }
    foreach ($entry in $SavedEnv.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($entry.Key, $entry.Value, "Process")
    }
    Pop-Location
    Remove-Item -Recurse -Force $Work -ErrorAction SilentlyContinue
}
