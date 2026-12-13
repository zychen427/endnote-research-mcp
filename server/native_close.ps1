param([int]$ProcessId,[string]$LibraryName)
$ErrorActionPreference='Stop'
$source=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'NativeInspect.cs') -Raw -Encoding UTF8
Add-Type -TypeDefinition $source -ReferencedAssemblies @('System.Drawing','UIAutomationClient','UIAutomationTypes','WindowsBase','System.Core')
[NativeInspect]::CloseLibrary($ProcessId,$LibraryName)
