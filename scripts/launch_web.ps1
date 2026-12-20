param(
    [int]$Port = 8765,
    [string]$Model = "ornith-1.5-9b",
    [string]$BaseUrl = "http://127.0.0.1:1234/v1",
    [string]$Root = "$env:USERPROFILE\Downloads"
)

$ErrorActionPreference = "SilentlyContinue"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Url = "http://127.0.0.1:$Port"

# If already running, just open the browser tab
try {
    $resp = Invoke-WebRequest -Uri "$Url/api/state" -TimeoutSec 2 -UseBasicParsing
    if ($resp.StatusCode -eq 200) {
        Start-Process $Url
        exit 0
    }
} catch {}

# Pick venv pythonw (no console window) or python
$PythonW = Join-Path $RepoRoot ".venv\Scripts\pythonw.exe"
$Python  = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$Exe = if (Test-Path $PythonW) { $PythonW } elseif (Test-Path $Python) { $Python } else { "python" }

$TargetRoot = if (Test-Path $Root) { $Root } else { Join-Path $RepoRoot "sandbox" }

Start-Process `
    -FilePath $Exe `
    -ArgumentList @("-m", "local_agent.web", "--port", "$Port", "--base-url", $BaseUrl, "--model", $Model, "--root", $TargetRoot) `
    -WorkingDirectory $RepoRoot `
    -WindowStyle Hidden
