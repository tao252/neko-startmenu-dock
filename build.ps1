# 构建 + 部署 NekoDockHost.exe
#
# 为什么不能直接跑 dist\NekoDockHost.exe：
#   G:\代码库\猫娘计划插件 这个目录带了一个 Low 完整性标签（低完整性强制级别），
#   从这里启动的进程会继承低完整性令牌，写不进 %LOCALAPPDATA% / %TEMP%，
#   WebView2 建不了 user data 目录，就恒报 0x8000FFFF（2026-12-11 实测确认）。
#   所以统一部署到 C:\Users\pc\AppData\Local\NekoDockHost\bin 再运行。
#
# 想彻底修好（需要管理员）：
#   icacls "G:\代码库\猫娘计划插件" /setintegritylevel "(OI)(CI)Medium" /T

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$dist  = Join-Path $root 'dist'
$bin   = Join-Path $env:LOCALAPPDATA 'NekoDockHost\bin'
$csc   = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'

# 先让正在跑的宿主退出，否则 exe 被占用会报 CS0016
$flag = Join-Path $root 'standalone\run\stop.flag'
if (-not (Test-Path (Split-Path $flag))) { New-Item -ItemType Directory -Force (Split-Path $flag) | Out-Null }
'stop' | Out-File $flag -Encoding ascii
Start-Sleep -Seconds 3
Get-Process NekoDockHost -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
Remove-Item $flag -ErrorAction SilentlyContinue

$sources = @(
    'host\Program.cs', 'host\DockForm.cs', 'host\BrowserHost.cs', 'host\Switcher.cs',
    'host\Settings.cs', 'host\Providers.cs', 'host\Json.cs', 'host\JsonPipe.cs',
    'host\ClientWindows.cs'
) | ForEach-Object { Join-Path $root $_ }

& $csc /nologo /target:winexe /platform:x64 /optimize+ `
    "/out:$dist\NekoDockHost.exe" `
    "/r:$dist\Microsoft.Web.WebView2.Core.dll" `
    "/r:$dist\Microsoft.Web.WebView2.WinForms.dll" `
    "/r:System.Windows.Forms.dll" "/r:System.Drawing.dll" `
    $sources `
    "/win32manifest:$root\host\app.manifest"

if ($LASTEXITCODE -ne 0) { throw "编译失败，退出码 $LASTEXITCODE" }

New-Item -ItemType Directory -Force $bin | Out-Null
Copy-Item "$dist\*.dll" $bin -Force
Copy-Item "$dist\NekoDockHost.exe" $bin -Force
Write-Host "已部署到 $bin"