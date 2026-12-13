param(
 [string]$Python = 'python',
 [string]$RuntimeDirectory = "$env:LOCALAPPDATA\EndNoteResearch\runtime",
 [string]$StateDirectory = "$env:LOCALAPPDATA\EndNoteResearch\state",
 [string]$EndNoteDirectory = 'D:\Software\Endnote',
 [string]$Library = 'C:\EndNoteResearch\Library.enl',
 [switch]$SkipDependencies
)
$ErrorActionPreference = 'Stop'
$pluginRoot = Split-Path $PSScriptRoot -Parent
if ($StateDirectory -match '[^\x00-\x7F]') { throw 'StateDirectory must be an ASCII path for the X9 engine.' }
if (-not (Test-Path -LiteralPath (Join-Path $EndNoteDirectory 'libmysqld.dll'))) { throw 'EndNote X9 libmysqld.dll was not found.' }
$pythonExe = Join-Path $RuntimeDirectory 'Scripts\python.exe'
if (-not $SkipDependencies) {
 & $Python -m venv $RuntimeDirectory
 if ($LASTEXITCODE -ne 0) { throw 'Python virtual environment creation failed.' }
 & $pythonExe -m pip install -r (Join-Path $pluginRoot 'server\requirements.txt')
 if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
}
if (-not (Test-Path -LiteralPath $pythonExe)) { throw 'Runtime Python executable was not found.' }
& $pythonExe -c 'import mcp, pypdf'
if ($LASTEXITCODE -ne 0) { throw 'Runtime is missing mcp or pypdf.' }
New-Item -ItemType Directory -Path $StateDirectory -Force | Out-Null
$config = @{python=$pythonExe;stateDirectory=$StateDirectory;endnoteDirectory=$EndNoteDirectory;library=$Library}
$config | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $pluginRoot '.runtime.json') -Encoding UTF8
Write-Output "Runtime configured: $pythonExe"
Write-Output 'Register the enclosing marketplace with codex plugin marketplace add, then install endnote-research@endnote-research-local.'
