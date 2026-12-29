<#
.SYNOPSIS
  Install or update the GraphMaker Antigravity plugin on Windows.

.PARAMETER Dev
  Point the plugin directly at this repository's editable .venv instead of creating a copy in the plugin directory.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
#>
param(
    [switch]$Dev
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PluginDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\graphmaker"

Write-Host "==> Installing GraphMaker plugin to $PluginDir"
New-Item -ItemType Directory -Force -Path (Join-Path $PluginDir "rules") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $PluginDir "assets") | Out-Null

Copy-Item -Force (Join-Path $RepoRoot "plugin\plugin.json") (Join-Path $PluginDir "plugin.json")
Copy-Item -Force (Join-Path $RepoRoot "plugin\README.md") (Join-Path $PluginDir "README.md")
Copy-Item -Force (Join-Path $RepoRoot "plugin\rules\AGENTS.md") (Join-Path $PluginDir "rules\AGENTS.md")
Copy-Item -Force (Join-Path $RepoRoot "plugin\assets\logo.svg") (Join-Path $PluginDir "assets\logo.svg")

$PythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PythonCmd) {
    $PythonCmd = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $PythonCmd) {
    throw "Python 3.10+ not found on PATH. Install Python first."
}

if ($Dev) {
    $VenvDir = Join-Path $RepoRoot ".venv"
    $VenvPython = Join-Path $VenvDir "Scripts\python.exe"
    if (-not (Test-Path $VenvPython)) {
        Write-Host "==> Creating dev virtualenv in $VenvDir"
        & $PythonCmd.Source -m venv $VenvDir
        & (Join-Path $VenvDir "Scripts\pip.exe") install -e "$RepoRoot[dev]"
    }
    $McpConfig = @{
        mcpServers = @{
            graphmaker = @{
                command = $VenvPython
                args = @("-m", "graphmaker.mcp_server", "--data-dir", '${PLUGIN_DATA}')
            }
        }
    } | ConvertTo-Json -Depth 5
} else {
    $VenvDir = Join-Path $PluginDir ".venv"
    $VenvPython = Join-Path $VenvDir "Scripts\python.exe"
    if (-not (Test-Path $VenvPython)) {
        Write-Host "==> Creating isolated virtualenv in $VenvDir"
        & $PythonCmd.Source -m venv $VenvDir
    }
    Write-Host "==> Installing graphmaker package into $VenvDir"
    & (Join-Path $VenvDir "Scripts\pip.exe") install --upgrade $RepoRoot
    $McpConfig = @{
        mcpServers = @{
            graphmaker = @{
                command = '${PLUGIN_ROOT}\.venv\Scripts\python.exe'
                args = @("-m", "graphmaker.mcp_server", "--data-dir", '${PLUGIN_DATA}')
            }
        }
    } | ConvertTo-Json -Depth 5
}

Set-Content -Path (Join-Path $PluginDir "mcp_config.json") -Value $McpConfig -Encoding UTF8

Write-Host "==> Done! GraphMaker plugin installed at $PluginDir"
Write-Host "    Tip: For compiler-grade C++ callers on Windows, install 'C++ Clang tools for Windows' (clangd)"
Write-Host "    in Visual Studio Installer and run 'Generate compdb' inside GraphMaker."
