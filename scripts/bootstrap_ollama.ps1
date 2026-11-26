<#
.SYNOPSIS
    Ollama 引导：断点续传下载 → 静默安装到 D 盘 → 设 OLLAMA_MODELS → 拉模型。
.DESCRIPTION
    全部落在 D 盘，避免 C 盘被 ~5 GB 的安装包+模型撑爆。
    幂等：已下载/已安装/已拉过的步骤会跳过。
.EXAMPLE
    pwsh -File scripts\bootstrap_ollama.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap_ollama.ps1
#>
[CmdletBinding()]
param(
    [string]$Root = $(if ($env:HSR_DOWNLOAD_DIR) { Split-Path -Parent $env:HSR_DOWNLOAD_DIR } else { "D:\dulizhanziliao\deepseek" }),
    [string]$Model = "qwen2.5:3b-instruct",
    [switch]$SkipModel
)

$ErrorActionPreference = 'Continue'
$dlDir   = Join-Path $Root 'downloads'
$appDir  = Join-Path $Root 'ollama_app'
$modDir  = Join-Path $Root 'ollama_models'
$setup   = Join-Path $dlDir 'OllamaSetup.exe'
$part    = "$setup.part"

New-Item -ItemType Directory -Force -Path $dlDir, $appDir, $modDir | Out-Null

function Log($m) { Write-Host ("[{0:HH:mm:ss}] {1}" -f (Get-Date), $m) }

# ---------------------------------------------------------------- 1. 下载
if (Test-Path $setup) {
    Log ("安装包已存在: {0:N0} MB" -f ((Get-Item $setup).Length / 1MB))
} else {
    $url = 'https://ollama.com/download/OllamaSetup.exe'
    $req = [System.Net.HttpWebRequest]::Create($url)
    $req.UserAgent = 'Mozilla/5.0'; $req.AllowAutoRedirect = $true; $req.Timeout = 60000
    $resp = $req.GetResponse()
    $total = $resp.ContentLength
    $offset = 0
    if (Test-Path $part) { $offset = (Get-Item $part).Length }
    if ($offset -gt 0) {
        Log ("续传: 已有 {0:N0}/{1:N0} MB" -f ($offset/1MB), ($total/1MB))
        $resp.Close()
        $req2 = [System.Net.HttpWebRequest]::Create($url)
        $req2.UserAgent = 'Mozilla/5.0'; $req2.AllowAutoRedirect = $true; $req2.Timeout = 60000
        $req2.AddRange([long]$offset)
        $resp = $req2.GetResponse()
        if ($resp.StatusCode -ne [System.Net.HttpStatusCode]::PartialContent) { $offset = 0 }
    } else {
        Log ("开始下载: {0:N0} MB" -f ($total/1MB))
    }
    $s = $resp.GetResponseStream()
    $mode = if ($offset -gt 0) { [IO.FileMode]::Append } else { [IO.FileMode]::Create }
    $fs = [IO.File]::Open($part, $mode)
    $buf = New-Object byte[] 1048576
    $done = $offset; $bucket = -1
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        $n = $s.Read($buf, 0, $buf.Length)
        if ($n -le 0) { break }
        $fs.Write($buf, 0, $n); $done += $n
        $pct = [int]($done * 100 / $total); $b = [int]($pct / 10)
        if ($b -ne $bucket) {
            $bucket = $b
            Log ("  下载 {0,3}%  {1:N0}/{2:N0} MB  ({3:N0} KB/s)" -f $pct, ($done/1MB), ($total/1MB), ($done/1KB/$sw.Elapsed.TotalSeconds))
        }
    }
    $fs.Close(); $s.Close(); $resp.Close()
    Move-Item $part $setup -Force
    Log ("下载完成: {0:N0} MB，用时 {1:N0}s" -f ((Get-Item $setup).Length/1MB), $sw.Elapsed.TotalSeconds)
}

# ---------------------------------------------------------------- 2. 静默安装（D 盘）
$ollamaExe = Join-Path $appDir 'ollama.exe'
if (Test-Path $ollamaExe) {
    Log "已安装: $ollamaExe"
} else {
    Log "静默安装到 $appDir ..."
    $p = Start-Process -FilePath $setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", "/DIR=`"$appDir`"" -Wait -PassThru
    Log ("安装进程退出码: {0}" -f $p.ExitCode)
    if (-not (Test-Path $ollamaExe)) {
        $cand = Get-ChildItem -Path $appDir, "$env:LOCALAPPDATA\Programs\Ollama" -Filter 'ollama.exe' -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cand) { $ollamaExe = $cand.FullName; Log "找到: $ollamaExe" } else { throw "安装后找不到 ollama.exe" }
    }
}

# ---------------------------------------------------------------- 3. OLLAMA_MODELS → D 盘
[Environment]::SetEnvironmentVariable('OLLAMA_MODELS', $modDir, 'User')
$env:OLLAMA_MODELS = $modDir
Log "OLLAMA_MODELS = $modDir （已写入用户环境变量）"

# ---------------------------------------------------------------- 4. 起服务
$env:OLLAMA_HOST = '127.0.0.1:11434'
try {
    $null = Invoke-WebRequest 'http://127.0.0.1:11434/api/tags' -TimeoutSec 3 -UseBasicParsing
    Log "服务已在运行"
} catch {
    Log "启动 ollama serve ..."
    Start-Process -FilePath $ollamaExe -ArgumentList 'serve' -WindowStyle Hidden
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 2
        try { $null = Invoke-WebRequest 'http://127.0.0.1:11434/api/tags' -TimeoutSec 2 -UseBasicParsing; Log "服务就绪"; break } catch { }
    }
}

# ---------------------------------------------------------------- 5. 拉模型
if (-not $SkipModel) {
    Log "拉模型 $Model （约 2 GB，慢是正常的）"
    & $ollamaExe pull $Model 2>&1 | ForEach-Object { if ($_ -match 'pulling|verifying|success|error') { Log $_ } }
    Log "模型列表:"
    & $ollamaExe list
}
Log "DONE"
