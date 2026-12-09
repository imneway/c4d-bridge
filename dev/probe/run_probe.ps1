param([string]$Version = "2025", [switch]$Gui)
# Step 0 probe: starts its own Cinema 4D, talks to the probe plugin, then stops that same process.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$out = Join-Path (Split-Path -Parent $dir) "out"
$exe = "C:\Program Files\Maxon Cinema 4D $Version\Cinema 4D.exe"
$portFile = Join-Path $out "probe_port.txt"
Remove-Item $portFile -ErrorAction SilentlyContinue
$env:C4D_BRIDGE_PROBE_PORTFILE = $portFile
$a = @("g_additionalModulePath=`"$dir\plugin`"")
if (-not $Gui) { $a = @("-nogui") + $a }
$sw = [Diagnostics.Stopwatch]::StartNew()
$p = Start-Process -FilePath $exe -ArgumentList $a -PassThru -WindowStyle Hidden -RedirectStandardOutput "$out\probe_console.txt" -RedirectStandardError "$out\probe_console.err.txt"
"started Cinema 4D $Version pid $($p.Id)"
while (-not (Test-Path $portFile) -and $sw.Elapsed.TotalSeconds -lt 180 -and -not $p.HasExited) { Start-Sleep -Milliseconds 300 }
try {
  if (Test-Path $portFile) {
    "plugin listening after {0:N1}s" -f $sw.Elapsed.TotalSeconds
    Start-Sleep -Seconds 12   # let start-up finish (Octane activation) before measuring
    $port, $mode = (Get-Content $portFile).Split(" ")
    python (Join-Path $dir "client.py") $port (Join-Path $out "probe_render") $mode
    $q = [Diagnostics.Stopwatch]::StartNew()
    while (-not $p.HasExited -and $q.Elapsed.TotalSeconds -lt 30) { Start-Sleep -Milliseconds 300 }
    if ($p.HasExited) { "Cinema 4D quit by itself {0:N1}s after being asked" -f $q.Elapsed.TotalSeconds }
  } else { "plugin never started listening" }
} finally {
  if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force; "process stopped by runner" }
  Remove-Item $portFile -ErrorAction SilentlyContinue
}
