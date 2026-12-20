param(
    [string]$ShortcutName = "Local Agent",
    [int]$Port = 8765,
    [string]$Model = "ornith-1.5-9b",
    [string]$BaseUrl = "http://127.0.0.1:1234/v1"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Launcher = Join-Path $RepoRoot "scripts\launch_web.ps1"
if (-not (Test-Path $Launcher)) {
    throw "Launcher script not found: $Launcher"
}

$StartMenuDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
$ShortcutPath = Join-Path $StartMenuDir "$ShortcutName.lnk"

$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$Shortcut.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$Launcher`" -Port $Port -Model `"$Model`" -BaseUrl `"$BaseUrl`""
$Shortcut.WorkingDirectory = $RepoRoot
$Shortcut.Description = "Launch local-agent localhost web UI (http://127.0.0.1:$Port)"
$Shortcut.IconLocation = "$env:SystemRoot\System32\shell32.dll,21"
$Shortcut.Save()

Write-Output "Created Start Menu shortcut: $ShortcutPath"
