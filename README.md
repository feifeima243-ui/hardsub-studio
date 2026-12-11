# hardsub-studio

> 本地、离线、免费的「硬字幕」处理流水线：**识别烧录字幕 → 擦除 → 翻译（简体中文 → 英文）→ 重新烧录**。
> 视频不出本机，不依赖任何云端服务。

**版本：v0.1.0-alpha** — 全链路已打通，已知缺陷见 [docs/10-known-issues.md](docs/10-known-issues.md)。

---

## 一、它做什么

```
输入：一个烧录了中文字幕的视频（如竖屏 720×1280）
  ├─ S20 检测候选字幕区域（3fps 粗扫 + det 复用）
  ├─ S30 OCR 识别文字（变更驱动，只对"文字变了"的帧识别）
  ├─ S40 跨帧去重 → 字幕片段（含假阳性过滤）
  ├─ S50 语音识别（faster-whisper，词级时间戳）
  ├─ S60 时间轴对齐（视觉边界 + ASR 辅助 + 空格恢复）
  ├─ S70 翻译（Ollama qwen2.5:7b，三层兜底 + 错位检测）
  ├─ S80 生成擦除掩膜（矩形硬覆盖）
  ├─ S90 擦除（LaMa ONNX，GPU）
  ├─ S100 合流（原音轨 copy）
  ├─ S110 烧录英文字幕（PIL 光栅化，样式近似原字幕）
  └─ S120 自动质检（回读 CER + 漏擦检测 + HTML 报告）
输出：带英文字幕、无中文字幕的成片 + 质量报告
```

## 二、硬件要求

| 项 | 要求 | 说明 |
|---|---|---|
| GPU | **NVIDIA 8 GB+** | LaMa 擦除走 CUDA；无卡可跑 CPU 但慢 10 倍 |
| 内存 | 16 GB | 实测可用 3.6 GB 也能跑（并发固定为 1） |
| 磁盘 | 10 GB | 模型 + 中间产物，**全部落 D 盘**（见 `paths` 配置） |
| OS | Windows 11 | 已在 Win11 + RTX 5070 Laptop 验证 |
| Python | **3.11** | 3.12/3.14 部分依赖无轮子 |

## 三、安装（三步）

```powershell
cd hardsub-studio

# 1) 建 3.11 venv 并装依赖（幂等，可重复执行）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap_env.ps1 -Dev

# 2) 内置 FFmpeg（约 120 MB，下载到 D 盘）
hsr fetch-ffmpeg --allow-network

# 3) Ollama + 翻译模型（约 4.7 GB）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap_ollama.ps1
```

> **必须用 7B 模型**：`qwen2.5:3b` 会出现**整行错位**（第 1 条输出第 2 条的内容），
> 7B 无此问题。脚本默认拉 7B。

### 首次运行前自检

```powershell
hsr doctor                  # 硬件 / FFmpeg 能力 / 显存预算
hsr doctor --json           # 机器可读
```

## 四、一键运行

```powershell
hsr run -i "D:\videos\demo.mp4"
```

产物在 `runs/<时间戳>_<视频名>/`：

```
output/final.mp4                    ← 成片
stages/s120_qc/qc/qc_report.html    ← 质量报告（浏览器打开）
stages/s70_translate/subs/tgt.srt   ← 英文字幕
stages/s110_burnin/subs/tgt.ass     ← 样式文件
```

### 常用参数

```powershell
hsr run -i x.mp4 --run-dir runs\myrun        # 固定 run 目录，便于断点续跑
hsr run -i x.mp4 --force                     # 忽略缓存全量重跑
hsr run -i x.mp4 --only s90_inpaint          # 只跑某个阶段
hsr stage run s90_inpaint --run-dir runs\myrun   # 单阶段重跑
hsr export-srt --run-dir runs\myrun          # 导出 SRT（人工校对用）
hsr review --run-dir runs\myrun              # Review UI（浏览 + 勾选排除）
```

## 五、耗时预期

实测：2.mp4（32 秒 / 962 帧 / 720×1280 / RTX 5070 Laptop）

| 阶段 | 耗时 | 说明 |
|---|---|---|
| 检测 + OCR + 分段 | 25 s | CPU |
| 语音识别 | 6 s | faster-whisper small int8，RTF 0.2 |
| 时间轴对齐 | 8.5 s | CPU |
| 翻译（19 条） | 30 s | Ollama 7B，**CPU 推理**；第二次缓存命中 0 s |
| 掩膜 + 擦除 | 123 s | LaMa ONNX，CUDA，8.2 fps |
| 合流 + 烧录 | 7 s | |
| 质检 | 29 s | 整帧 OCR 回读 |
| **合计** | **约 4 分钟** | 约为素材时长的 **7 倍** |

> 1 分钟视频约 7 分钟；10 分钟视频约 70 分钟。主要成本是擦除与 OCR。


### 两种字幕重建模式

```yaml
burnin:
  mode: inpaint            # inpaint（默认）| semi_transparent
  plate_alpha: 225         # semi 模式的底板不透明度 0-255
```

| 模式 | 做法 | 速度 | 适用 |
|---|---|---|---|
| `inpaint` | LaMa 擦除原字幕 → 烧录英文 | 慢（约 +100 s / 30 s 视频） | 背景重要、要求无痕 |
| `semi_transparent` | 不擦除，英文下方画半透明圆角底板盖住原字幕 | **快约 3 倍** | 追求速度、能接受遮住一小块背景 |
| `new_bottom` | 原字幕保留，英文画在它正下方 | **快约 3 倍** | 想同时看原文与译文 |

```powershell
hsr run -i x.mp4 --set burnin.mode=semi_transparent
```

首页的「字幕处理模式」下拉框对应这三种模式，无需改配置文件。


### Ollama 状态自查与一键修复

设置 → 系统状态 会显示「已连接 · 模型 N 个 · <模型名> ✓」。
若显示「已连接，但读不到模型」，点 **「重启本地 Ollama（带模型目录）」**：
程序会杀掉 `ollama app.exe` 守护进程并以正确的 `OLLAMA_MODELS` 重新拉起服务。

> 该问题常见于「Ollama 随开机自启，但启动时环境里还没有 OLLAMA_MODELS」。

### 翻译失败不再静默

后端不可用会以 `[错误]` 出现在日志里；若最终降级为 `passthrough`，
首页会弹出**持久黄色警告条**「翻译服务异常 · 当前为未翻译直出模式」，
提示检查 Ollama 与模型。设置页同时显示数据目录，换目录后历史为空一看便知。


### 翻译引擎自定义

首页「翻译引擎」可选 **本地 Ollama** 或 **云端 API**：

- 本地：模型下拉来自 `/ollama/models`（即 `ollama list`），可直接切换 3b/7b；
- 云端：在「设置 → 通用设置 → 翻译服务配置」填 API Base、API Key、模型名，
  支持 OpenAI / 通义千问兼容模式 / DeepSeek / vLLM 等一切 OpenAI 协议服务；
- **API Key 用 Windows DPAPI 加密后落盘**（仅当前用户可解），界面只显示 `sk-****abcd`；
- 「测试连接」会真发一句 "Hi"，成功弹绿条、失败弹红条并显示原因。

任务完成后日志会显示本次 Token 消耗与预估费用（本地模型标注"不计费"）。

### 双向翻译

首页「语言」下拉框可选：

- `简体中文 → English`（默认）
- `English → 简体中文`

选后者时 S70 会切换成中文 system prompt；S110 自动用中文字体（微软雅黑/黑体）
并把字号缩小 10%（中文字形视觉上更大）。回读 QC 的"是否漏译"判定也按方向切换：
en→zh 判"不含中文"，zh→en 判"仍含中文"。

### 输出目录（开箱即用）

**`<runs>/<id>/output/`**（最容易找的位置，S110 会复制一份过去；阶段产物仍在 `stages/s110_burnin/output/`）：

```
final.mp4         成片（含原音轨）
src.srt           中文原字幕（可手改）
tgt.srt           英文译文
qc_report.html    质检报告
qc_report.json
burn_stats.json
```

> 音轨：S110 用「先渲染视频流 + 再与源视频音轨合流」两步，`-c:a copy` 不重编码；
> 源视频无音轨时自动退化为纯视频，不会让阶段失败。



### 字幕编辑器（带视频联动）

历史记录 → 选中 → **编辑字幕**：左侧 `QMediaPlayer` 播放该任务画面（优先 clean_av），
右侧表格三列；**点某一行会自动 seek 到该句开始并播放**，改完保存即重烧（约 7 秒）。


#### 行级操作

编辑器右上角提供四个按钮（选中行后生效）：

| 按钮 | 行为 |
|---|---|
| **合并** | 多行合并为一行，时间取并集，文本用空格连接 |
| **在播放处拆分** | 用当前播放进度把一行拆成两行；文本按最接近中点的空格切开 |
| **插入行** | 在选中行后插入空行（自动接续时间） |
| **删除** | 删除选中行 |

保存时按 **全量替换** 提交（`replace_all=true`），因此新增/删除行都会真实落库，
再触发 S110+S120 重烧（约 7~17 秒）。

### 应用内改字幕

历史记录页 → 选中一条 → **编辑字幕**（或双击行 → 编辑字幕并重新烧录）：

- 表格三列：开始时间 / 结束时间 / 英文字幕；
- 保存后把修改写回 `segments_tgt.json`，只重跑 **S110 + S120**；
- 实测重烧约 **7 秒**（1.mp4，28 秒素材）；
- 重烧复用该任务原始配置（`config.used.yaml`），不会把 `new_bottom` 变成 `inpaint`。


### 半透明底板样式（semi_transparent 模式）

选该模式后首页会出现样式面板：

- 四个预设色块（黑 / 白 / 深灰 / 浅灰）；
- 不透明度滑块 0~255；
- **实时预览**：棋盘格背景上画出当前颜色与透明度的圆角底板 + 示例文字。

参数通过 `--set burnin.plate_color=#3A3A3A --set burnin.plate_alpha=200` 传给 S110，
PIL 逐帧合成时按此绘制。

## 六、配置

主配置 `configs/default.yaml`，可用 `--set key=value` 临时覆盖：

```powershell
hsr run -i x.mp4 --set inpaint.provider=cpu          # 强制 CPU 擦除
hsr run -i x.mp4 --set translate.ollama.model=qwen2.5:3b-instruct
hsr run -i x.mp4 --set ocr.sample_fps_coarse=4.0     # 快节奏素材提高粗扫帧率
```

关键项：

| 配置 | 默认 | 说明 |
|---|---|---|
| `paths.download_dir` | `D:\...\downloads` | **所有 >100MB 下载必须落这里** |
| `ocr.sample_fps_coarse` | 3.0 | 粗扫帧率；0.4s 级快节奏建议 4.0 |
| `translate.ollama.model` | `qwen2.5:7b-instruct` | 不要用 3B |
| `mask.dilation_ratio` | 0.35 | 已被矩形覆盖取代，保留兼容 |
| `inpaint.provider` | `cuda` | 无 GPU 改 `cpu` |
| `burnin.backend` | `pil_raster` | `ass_libass` 在 Windows 上字体匹配不可靠 |

## 七、已知限制（务必阅读）

1. **少量字幕可能擦不干净**：实测 15/19 段完全干净，4 段有残留（多为逐字动效或 bbox 偏移）。
2. **不做像素级字体还原**：只克隆字号、颜色、描边、位置；字体由 `fonts.font_candidates` 给默认值。
3. **不支持**：卡拉OK逐字变色、滚动字幕、字幕位置漂移。
4. **libass 在 Windows 不可用**（`fontselect` 为空），默认走 PIL 光栅化。
5. 详细说明与六条工程教训见 [docs/10-known-issues.md](docs/10-known-issues.md)。

## 八、打包成桌面应用（免安装）

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build.ps1
# 产物：dist\hardsub-studio\hardsub-studio.exe（onedir，约 0.9 GB）
```

- **onedir 而非单文件**：单文件每次启动要解压上百 MB，首启慢且易被杀软误报；
- 包内已带 `PySide6`、`onnxruntime`、`opencv`、`ctranslate2` 与 `ffmpeg.exe/ffprobe.exe`；
- **不含模型权重**（LaMa / Ollama / whisper）：首次使用时按 `paths.download_dir` 自动下载；
- 打包版后端跑在**同进程守护线程**（无独立解释器），流水线仍以
  `hardsub-studio.exe --run-pipeline run ...` 子进程执行；
- 日志写 `dist\hardsub-studio\logs\desktop.log`（GUI 子系统没有 stdout）。


### 安装包（Setup.exe）

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build_installer.ps1
# 产物：packaging\output\hardsub-studio-setup-v1.0.0.exe  （约 1.1 GB，含 CUDA 运行库）
```

安装后：

- 程序在 `C:\Program Files\hardsub-studio`（需 UAC，可改路径）；
- 桌面 / 开始菜单快捷方式，控制面板可卸载；
- **用户数据在 `%LOCALAPPDATA%\hardsub-studio`**（runs / logs），可在「设置 → 通用设置 → 存储位置」改到其它盘，卸载不删；
- 完成页会提示安装 Ollama 并拉取 `qwen2.5:7b-instruct`；
- 首启若检测不到 Ollama，会弹一次可跳转下载页的提示。

详见 [packaging/build_installer.md](packaging/build_installer.md)。

## 九、应用图标

图标由代码生成，可复现、可改色：

```powershell
python tools\make_logo.py     # 产出 assets/logo.png 与 packaging/logo.ico
```

白色圆角底板 + 极简"胶带卷"字形 + 底部深色指示条。
`main.py` 在 `QApplication` **之前**调用 `SetCurrentProcessExplicitAppUserModelID`，
否则 Windows 任务栏会显示成 python.exe 的图标。

## 十、许可证

本项目代码 MIT。第三方依赖及其许可证见 [docs/04-licenses.md](docs/04-licenses.md)（待补）。

**注意**：`ProPainter`（S-Lab）与 `Lens`（仅个人/非商用）**未启用**，本项目默认路径不含非商用组件。

## 十一、开发

```powershell
python -m pytest              # 206 条测试
python -m pytest -m integration
```

文档索引：

| 文件 | 内容 |
|---|---|
| [docs/00-architecture.md](docs/00-architecture.md) | 总体架构与里程碑 |
| [docs/01-install-windows.md](docs/01-install-windows.md) | Windows 安装与排错 |
| [docs/02-schema-policy.md](docs/02-schema-policy.md) | 产物 schema 版本策略 |
| [docs/05-m2-notes.md](docs/05-m2-notes.md) | 检测 / OCR / 分段实测 |
| [docs/06-m3-notes.md](docs/06-m3-notes.md) | ASR / 时间轴实测 |
| [docs/07-m4-design.md](docs/07-m4-design.md) | 翻译设计与 prompt |
| [docs/08-m5-prelaunch.md](docs/08-m5-prelaunch.md) | 擦除与显存规划 |
| [docs/10-known-issues.md](docs/10-known-issues.md) | **已知缺陷 + 六条工程教训** |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 提交规范（含"改代码必须 bump stage version"） |
