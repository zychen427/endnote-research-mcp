param([string]$DataDir,[string]$Database="czy",[string]$Request,[string]$Output,[string]$InstallDirectory="D:\Software\Endnote")
$ErrorActionPreference='Stop'
$cs = @'
using System;
using System.Runtime.InteropServices;
public static class MySqlEmbedded {
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl, CharSet=CharSet.Ansi)]
  public static extern int mysql_server_init(int argc, IntPtr argv, IntPtr groups);
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl)]
  public static extern void mysql_server_end();
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl)]
  public static extern IntPtr mysql_init(IntPtr mysql);
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl, CharSet=CharSet.Ansi)]
  public static extern IntPtr mysql_real_connect(IntPtr mysql, string host, string user, string passwd, string db, uint port, string socket, uint flags);
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl, CharSet=CharSet.Ansi)]
  public static extern int mysql_query(IntPtr mysql, string query);
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl)]
  public static extern int mysql_real_query(IntPtr mysql, byte[] query, uint length);
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl)]
  public static extern IntPtr mysql_store_result(IntPtr mysql);
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl)]
  public static extern uint mysql_num_fields(IntPtr result);
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl)]
  public static extern IntPtr mysql_fetch_row(IntPtr result);
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl)]
  public static extern IntPtr mysql_fetch_lengths(IntPtr result);
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl)]
  public static extern void mysql_free_result(IntPtr result);
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl)]
  public static extern IntPtr mysql_error(IntPtr mysql);
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl)]
  public static extern void mysql_close(IntPtr mysql);
  [DllImport("$DLL_PLACEHOLDER", CallingConvention=CallingConvention.Cdecl)]
  public static extern UInt64 mysql_affected_rows(IntPtr mysql);
}
'@

Add-Type -TypeDefinition ($cs.Replace('$DLL_PLACEHOLDER', (Join-Path $InstallDirectory 'libmysqld.dll').Replace('\','\\')))
function New-AnsiArgv([string[]]$Items) {
  $ptrs = New-Object System.Collections.Generic.List[IntPtr]
  foreach ($item in $Items) { $ptrs.Add([Runtime.InteropServices.Marshal]::StringToHGlobalAnsi($item)) }
  $block = [Runtime.InteropServices.Marshal]::AllocHGlobal([IntPtr]::Size * ($ptrs.Count + 1))
  for ($i=0; $i -lt $ptrs.Count; $i++) { [Runtime.InteropServices.Marshal]::WriteIntPtr($block, $i * [IntPtr]::Size, $ptrs[$i]) }
  [Runtime.InteropServices.Marshal]::WriteIntPtr($block, $ptrs.Count * [IntPtr]::Size, [IntPtr]::Zero)
  [pscustomobject]@{ Block=$block; Strings=$ptrs }
}

function Free-AnsiArgv($Argv) {
  foreach ($p in $Argv.Strings) { [Runtime.InteropServices.Marshal]::FreeHGlobal($p) }
  [Runtime.InteropServices.Marshal]::FreeHGlobal($Argv.Block)
}

function Get-MySqlError([IntPtr]$Connection) {
  [Runtime.InteropServices.Marshal]::PtrToStringAnsi([MySqlEmbedded]::mysql_error($Connection))
}

function Invoke-Query([IntPtr]$Connection, [string]$Sql) {
  $queryBytes = [Text.Encoding]::UTF8.GetBytes($Sql)
  $rc = [MySqlEmbedded]::mysql_real_query($Connection, $queryBytes, $queryBytes.Length)
  if ($rc -ne 0) { throw "SQL failed: $(Get-MySqlError $Connection)`n$Sql" }
  $res = [MySqlEmbedded]::mysql_store_result($Connection)
  if ($res -eq [IntPtr]::Zero) { return }
  try {
    $count = [MySqlEmbedded]::mysql_num_fields($res)
    while (($row = [MySqlEmbedded]::mysql_fetch_row($res)) -ne [IntPtr]::Zero) {
      $lengths = [MySqlEmbedded]::mysql_fetch_lengths($res)
      $values = for ($i=0; $i -lt $count; $i++) {
        $cell = [Runtime.InteropServices.Marshal]::ReadIntPtr($row, $i * [IntPtr]::Size)
        if ($cell -eq [IntPtr]::Zero) { $null } else {
          $len = [Runtime.InteropServices.Marshal]::ReadInt32($lengths, $i * 4)
          $bytes = New-Object byte[] $len
          [Runtime.InteropServices.Marshal]::Copy($cell, $bytes, 0, $len)
          [Text.Encoding]::UTF8.GetString($bytes)
        }
      }
      [pscustomobject]@{cells=@($values)}
    }
  } finally { [MySqlEmbedded]::mysql_free_result($res) }
}

$argv=New-AnsiArgv @('endnote-db','--no-defaults',"--basedir=$InstallDirectory\DbSupport","--language=$InstallDirectory\DbSupport\share\english","--datadir=$DataDir",'--skip-grant-tables','--skip-innodb','--default-character-set=utf8')
$groups=New-AnsiArgv @('libmysqld_server','libmysqld_client')
try {
 if ([MySqlEmbedded]::mysql_server_init(8,$argv.Block,$groups.Block) -ne 0) { throw 'Engine initialization failed' }
 $conn=[MySqlEmbedded]::mysql_init([IntPtr]::Zero)
 try {
  if ([MySqlEmbedded]::mysql_real_connect($conn,$null,'root','',$Database,0,$null,0) -eq [IntPtr]::Zero) { throw (Get-MySqlError $conn) }
  Invoke-Query $conn 'SET NAMES utf8' | Out-Null
  $req=Get-Content -LiteralPath $Request -Raw -Encoding UTF8 | ConvertFrom-Json
  $results=New-Object 'System.Collections.Generic.List[object]'
  foreach ($sql in $req.queries) {
   $rows=New-Object 'System.Collections.Generic.List[object]'
   foreach ($r in (Invoke-Query $conn $sql)) { $rows.Add([object]$r.cells) }
   $results.Add([pscustomobject]@{sql=$sql;rows=$rows.ToArray();affected=[MySqlEmbedded]::mysql_affected_rows($conn).ToString()})
  }
  [IO.File]::WriteAllText($Output, (ConvertTo-Json -InputObject @{results=$results.ToArray()} -Depth 20), (New-Object Text.UTF8Encoding($false)))
 } finally { [MySqlEmbedded]::mysql_close($conn) }
} finally { [MySqlEmbedded]::mysql_server_end(); Free-AnsiArgv $argv; Free-AnsiArgv $groups }




