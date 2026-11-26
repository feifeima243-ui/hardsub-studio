# 编译安装包：dist → packaging\output\hardsub-studio-setup-v1.0.0.exe
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build_installer.ps1
#   ... -File packaging\build_installer.ps1 -SkipBuild     # 复用现有 dist
#
# 前置：Inno Setup 6（winget install --id JRSoftware.InnoSetup）

param(
    [switch]$SkipBuild,
    [string]$Version = "1.0.0"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Iscc = @(
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $Iscc) {
    throw "未找到 ISCC.exe。请先执行: winget install --id JRSoftware.InnoSetup --silent"
}
Write-Host "[installer] ISCC: $Iscc"

if (-not $SkipBuild) {
    Write-Host "[installer] 重新打包程序（确保 dist 是最新代码）..."
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "build.ps1")
    if ($LASTEXITCODE -ne 0) { throw "build.ps1 失败" }
}

$DistExe = Join-Path $Root "dist\hardsub-studio\hardsub-studio.exe"
if (-not (Test-Path $DistExe)) { throw "dist 不存在，请先运行 build.ps1" }

$OutDir = Join-Path $PSScriptRoot "output"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

Write-Host "[installer] 编译 installer.iss ..."
& $Iscc (Join-Path $PSScriptRoot "installer.iss")
if ($LASTEXITCODE -ne 0) { throw "ISCC 编译失败，退出码 $LASTEXITCODE" }

$Setup = Join-Path $OutDir "hardsub-studio-setup-v$Version.exe"
if (-not (Test-Path $Setup)) { throw "未生成安装包: $Setup" }
$SizeMb = (Get-Item $Setup).Length / 1MB
Write-Host ("[installer] 完成: {0}  ({1:N0} MB)" -f $Setup, $SizeMb)
