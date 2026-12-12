$ErrorActionPreference = "Stop"
$node = $env:DSH_NODE_EXECUTABLE
$start = [System.Diagnostics.ProcessStartInfo]::new($node)
foreach ($arg in @("tools\tsx_lint.js", "startmenu_dock\ui\panel.tsx")) { $start.ArgumentList.Add($arg) }
$start.Environment["ELECTRON_RUN_AS_NODE"] = "1"
$start.UseShellExecute = $false
$start.RedirectStandardOutput = $true
$start.RedirectStandardError = $true
$start.StandardOutputEncoding = [System.Text.Encoding]::UTF8
$start.StandardErrorEncoding = [System.Text.Encoding]::UTF8
$start.WorkingDirectory = $PWD.Path
$p = [System.Diagnostics.Process]::Start($start)
$err = $p.StandardError.ReadToEndAsync()
$out = $p.StandardOutput.ReadToEnd()
$p.WaitForExit()
[Console]::Out.Write($out)
[Console]::Error.Write($err.Result)
exit $p.ExitCode
