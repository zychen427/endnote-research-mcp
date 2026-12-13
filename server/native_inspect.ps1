param([int]$ProcessId,[string]$LibraryName,[string]$OutputDirectory,[string]$GroupName='')
$ErrorActionPreference='Stop'
$source=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'NativeInspect.cs') -Raw -Encoding UTF8
Add-Type -TypeDefinition $source -ReferencedAssemblies @('System.Drawing','UIAutomationClient','UIAutomationTypes','WindowsBase','System.Core')
[NativeInspect]::Run($ProcessId,$LibraryName,$OutputDirectory,$GroupName)

