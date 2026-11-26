# 一键打包（onedir）
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build.ps1
#   powershell ... -File packaging\build.ps1 -Clean      # 先清 build/dist
#
# 产物：dist\hardsub-studio\hardsub-studio.exe
# 备注：
#   * 只打程序本身，**不含**模型与 ffmpeg（体积/授权原因，首跑时下载）；
#   * 若仓库里已有 tools\bin\ffmpeg，会自动复制到 dist，便于离线开箱即用。

param(
    [switch]$Clean,
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if (-not $Python) {
    $candidate = Join-Path $Root ".venv\Scripts\python.exe"
    if (Test-Path $candidate) { $Python = $candidate } else { $Python = "python" }
}

Write-Host "[build] python: $Python"
& $Python -c "import PyInstaller, PySide6, qfluentwidgets" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[build] 缺少打包依赖，正在安装 pyinstaller ..."
    & $Python -m pip install --no-input -q pyinstaller
}

if ($Clean) {
    Write-Host "[build] 清理 build/ dist/"
    Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue
}

Write-Host "[build] PyInstaller 开始打包（首次约 2-4 分钟）..."
& $Python -m PyInstaller packaging\hardsub-studio.spec --noconfirm --distpath dist --workpath build
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败，退出码 $LASTEXITCODE" }

$Out = Join-Path $Root "dist\hardsub-studio"
$Exe = Join-Path $Out "hardsub-studio.exe"
if (-not (Test-Path $Exe)) { throw "未找到产物: $Exe" }

# 附带 ffmpeg（只复制需要的两个可执行文件：ffplay 与文档白占 100+ MB）
$FfmpegBin = Join-Path $Root "tools\bin\ffmpeg\bin"
if (Test-Path (Join-Path $FfmpegBin "ffmpeg.exe")) {
    Write-Host "[build] 复制 ffmpeg.exe / ffprobe.exe 到 dist"
    $Dst = Join-Path $Out "tools\bin\ffmpeg\bin"
    New-Item -ItemType Directory -Force -Path $Dst | Out-Null
    Copy-Item (Join-Path $FfmpegBin "ffmpeg.exe") $Dst -Force
    if (Test-Path (Join-Path $FfmpegBin "ffprobe.exe")) {
        Copy-Item (Join-Path $FfmpegBin "ffprobe.exe") $Dst -Force
    }
} else {
    Write-Host "[build] 未发现 tools\bin\ffmpeg，首次运行需执行 fetch-ffmpeg"
}

# 空的 runs 目录 + 说明
New-Item -ItemType Directory -Force -Path (Join-Path $Out "runs") | Out-Null
@"
硬字幕工坊 v0.1.0-alpha（免安装版）

1. 双击 hardsub-studio.exe 启动。
2. 首次运行前若无 tools\bin\ffmpeg，请下载 ffmpeg 放到该目录，
   或在命令行执行: hardsub-studio.exe --serve 后由设置页检查。
3. 模型（LaMa / Ollama / whisper）不随包分发，首次使用时自动下载到
   configs 中 paths.download_dir 指定的位置（默认 D:\dulizhanziliao\deepseek\downloads）。
4. 历史任务保存在 runs\，可直接备份或删除。
"@ | Set-Content -Encoding UTF8 (Join-Path $Out "使用说明.txt")

$size = (Get-ChildItem -Recurse -File $Out | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("[build] 完成: {0}  ({1:N0} MB)" -f $Exe, $size)
