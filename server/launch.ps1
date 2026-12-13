$ErrorActionPreference = 'Stop'
$pluginRoot = Split-Path $PSScriptRoot -Parent
$configPath = Join-Path $pluginRoot '.runtime.json'
if (-not (Test-Path -LiteralPath $configPath)) { throw 'Run scripts/install.ps1 before enabling the EndNote plugin.' }
$config = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
$env:ENDNOTE_RESEARCH_STATE = $config.stateDirectory
$env:ENDNOTE_DIR = $config.endnoteDirectory
$env:ENDNOTE_LIBRARY = $config.library
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONDONTWRITEBYTECODE = '1'
& $config.python (Join-Path $PSScriptRoot 'server.py')
exit $LASTEXITCODE
