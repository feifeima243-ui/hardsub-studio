<#
.SYNOPSIS
    hardsub-studio 环境引导：找到 Python 3.11 -> 建 .venv -> 装依赖 -> 可编辑安装。

.DESCRIPTION
    解析顺序（第一个可用的胜出）：
      1. -PythonExe 显式指定
      2. $env:HSR_PY311
      3. conda 环境 hsr311（$CONDA_ROOT\envs\hsr311\python.exe）
      4. PATH 中的 python3.11 / py -3.11
      5. 用 conda 现场创建 hsr311（需要网络，会下载 ~40MB）

    幂等：重复运行只会补装缺失依赖，不重建已存在的 .venv（除非 -Force）。

.EXAMPLE
    pwsh -File scripts\bootstrap_env.ps1
    pwsh -File scripts\bootstrap_env.ps1 -Force -CondaRoot D:\Users\17928\miniconda3
#>
[CmdletBinding()]
param(
    [string]$PythonExe,
    [string]$CondaRoot = "D:\Users\17928\miniconda3",
    [string]$VenvPath,
    [switch]$Force,
    [switch]$Dev
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not $VenvPath) { $VenvPath = Join-Path $root '.venv' }
$venvPy = Join-Path $VenvPath 'Scripts\python.exe'

function Write-Step($msg) { Write-Host "`n[hsr] $msg" -ForegroundColor Cyan }
function Test-Py311([string]$exe) {
    if (-not $exe -or -not (Test-Path -LiteralPath $exe)) { return $false }
    try {
        $v = (& $exe -c "import sys;print('%d.%d'%sys.version_info[:2])" 2>$null)
        return ($v.Trim() -eq '3.11')
    } catch { return $false }
}

# ---------- 1. 定位 3.11 解释器 ----------
Write-Step "定位 Python 3.11 解释器"
$py = $null
$candidates = @()
if ($PythonExe)        { $candidates += $PythonExe }
if ($env:HSR_PY311)    { $candidates += $env:HSR_PY311 }
$candidates += (Join-Path $CondaRoot 'envs\hsr311\python.exe')

foreach ($c in $candidates) {
    if (Test-Py311 $c) { $py = $c; Write-Host "  命中: $c" -ForegroundColor Green; break }
}

if (-not $py) {
    foreach ($c in @('python3.11', 'python')) {
        $g = Get-Command $c -ErrorAction SilentlyContinue
        if ($g -and (Test-Py311 $g.Source)) { $py = $g.Source; Write-Host "  PATH 命中: $py" -ForegroundColor Green; break }
    }
}

if (-not $py) {
    $conda = Join-Path $CondaRoot 'Scripts\conda.exe'
    if (-not (Test-Path -LiteralPath $conda)) { throw "找不到 Python 3.11，且没有 conda（$conda）。请用 -PythonExe 指定。" }
    Write-Host "  未找到 3.11，用 conda 创建 hsr311 ..." -ForegroundColor Yellow
    & $conda create -y -n hsr311 python=3.11 | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "conda create 失败" }
    $py = Join-Path $CondaRoot 'envs\hsr311\python.exe'
    if (-not (Test-Py311 $py)) { throw "conda 建好的解释器不是 3.11: $py" }
}
Write-Host "  使用解释器: $py" -ForegroundColor Green

# ---------- 2. 创建 venv ----------
if ($Force -and (Test-Path -LiteralPath $VenvPath)) {
    Write-Step "-Force: 删除旧 .venv"
    Remove-Item -LiteralPath $VenvPath -Recurse -Force
}
if (-not (Test-Path -LiteralPath $venvPy)) {
    Write-Step "创建 venv -> $VenvPath"
    & $py -m venv $VenvPath
    if ($LASTEXITCODE -ne 0) { throw "venv 创建失败" }
} else {
    Write-Step "复用已有 venv -> $VenvPath"
}

# ---------- 3. 安装依赖 ----------
Write-Step "升级 pip / setuptools / wheel"
& $venvPy -m pip install --upgrade pip setuptools wheel --quiet
if ($LASTEXITCODE -ne 0) { throw "pip 升级失败" }

$req = if ($Dev) { 'requirements\dev.in' } else { 'requirements\base.in' }
Write-Step "安装依赖: $req"
& $venvPy -m pip install -r (Join-Path $root $req)
if ($LASTEXITCODE -ne 0) { throw "依赖安装失败" }

Write-Step "可编辑安装 hardsub-studio"
& $venvPy -m pip install -e $root --no-deps
if ($LASTEXITCODE -ne 0) { throw "可编辑安装失败" }

# ---------- 4. 自检 ----------
Write-Step "自检"
& $venvPy -c @"
import sys, hardsub
print('python :', sys.version.split()[0])
print('exe    :', sys.executable)
print('pkg    :', hardsub.__version__)
print('path   :', hardsub.__file__)
"@
if ($LASTEXITCODE -ne 0) { throw "自检失败：hardsub 导入异常" }

Write-Host "`n[hsr] 完成。后续命令示例：" -ForegroundColor Green
Write-Host "  .\.venv\Scripts\Activate.ps1"
Write-Host "  hsr doctor"
Write-Host "  hsr probe -i `"C:\path\to\video.mp4`"`n"
