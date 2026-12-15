<div align="center">

# 硬字幕工坊 · hardsub-studio

**纯本地运行的 AI 视频硬字幕替换工具**<br>
识别烧录字幕 → AI 擦除 → 多引擎翻译 → 重烧成片，全程离线，视频不上传。

[![Version](https://img.shields.io/badge/version-v1.2.0-blue?style=flat-square)](https://github.com/feifeima243-ui/hardsub-studio/releases)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-0078D4?style=flat-square&logo=windows)](https://github.com/feifeima243-ui/hardsub-studio/releases)
[![Python](https://img.shields.io/badge/python-3.11-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Local](https://img.shields.io/badge/privacy-100%25%20local-2FA84F?style=flat-square)](#-运行环境与硬件要求)

[下载安装包](https://github.com/feifeima243-ui/hardsub-studio/releases) · [更新日志](docs/13-plan-v1.2.md) · [已知问题](docs/10-known-issues.md) · [架构说明](docs/00-architecture.md)

</div>

---

## ✨ 核心特性

| | 特性 | 说明 |
|---|---|---|
| 🎬 | **三种处理模式** | **AI 深度擦除**（LaMa 逐帧修复，背景无痕）· **半透明底板遮盖**（跳过擦除，快约 3 倍）· **原字幕下方外挂**（保留中文，英文加在下方，双语对照） |
| 🔗 | **粘贴链接下载** (v1.2.0) | 首页粘贴视频链接即可下载到本地（yt-dlp），下载完成自动填入拖拽区，**确认后再点开始处理**；进度实时显示、可取消；默认不读取浏览器 Cookie（高级选项内可选 Chrome/Edge/Firefox，并带隐私提示）；不支持 DRM 与播放列表 |
| 🌐 | **多引擎翻译** (v1.1.0) | 本地 **Ollama** 动态选模型（3B / 7B 随选）；或接入 **OpenAI / DeepSeek / 通义千问 / vLLM** 等任意 OpenAI 兼容 API |
| 💰 | **Token 成本统计** | 自动读取 `usage`（云端）与 `prompt_eval_count`（本地），估算美元 / 人民币，历史记录一眼可见 |
| 🔐 | **密钥安全** | API Key 经 **Windows DPAPI** 加密落盘，仅当前用户可解；界面只显示 `sk-****abcd`；运行时经环境变量注入，不进命令行 |
| ✂️ | **内置字幕编辑器** | 左播放器右表格，点行自动跳转播放；支持合并 / 拆分 / 插入 / 删除；保存后 **7 秒极速重烧** |
| 🎨 | **底板样式可调** | 四种预设色 + 0–255 不透明度滑块 + 棋盘格实时预览，所见即所得 |
| 🔍 | **自动质检** | 成片 OCR 回读、漏擦检测、元数据校验，输出 `qc_report.html` |
| 📦 | **开箱即用** | 安装包内置 CUDA 运行库与 FFmpeg，无需联网配环境；成片统一落在 `<任务>/output/` |

---

## 💻 运行环境与硬件要求

| 项 | 要求 | 说明 |
|---|---|---|
| 系统 | **Windows 10 / 11 (x64)** | 本版在 Windows 11 实测 |
| 显卡 | **NVIDIA 显卡，8 GB 显存以上**（推荐） | 有 N 卡自动启用 CUDA 擦除加速；无 N 卡回退 CPU，**速度约慢 10 倍** |
| 内存 | 16 GB 以上 | 4K 素材建议 32 GB |
| 本地翻译 | 需自行安装 [Ollama](https://ollama.com/) | 推荐 `ollama pull qwen2.5:7b-instruct`（3B 易串行） |
| 云端翻译 | 需自备 API Key | OpenAI / DeepSeek / 千问等，任选其一 |

> 安装包约 **1.1 GB**，安装后约 **2.2 GB**（含 CUDA 运行库，离线可用；含 yt-dlp 下载模块）。

---

## 🚀 快速开始

1. **下载安装**
   到 [Releases](https://github.com/feifeima243-ui/hardsub-studio/releases) 下载最新 `hardsub-studio-setup-v1.2.0.exe`，双击安装（需管理员权限）。

2. **拖入视频**
   打开软件，把带硬字幕的视频拖进首页的虚线框（支持 mp4 / mkv / mov / avi / webm）。

3. **选好三项**
   首页依次选择 **语言方向**、**字幕处理模式**、**翻译引擎**（本地模型可直接下拉选 3B/7B；云端则在设置页填 Base / Key / 模型）。

4. **开始处理**
   点「开始处理」，进度条会显示 13 个阶段。完成后成片与质检报告在：

   ```
   <任务目录>/output/
   ├── final.mp4         成片（含原音轨）
   ├── src.srt           中文原字幕
   ├── tgt.srt           译文
   ├── qc_report.html    质检报告
   └── qc_report.json
   ```


---

## 🔗 粘贴链接下载（v1.2.0）

首页拖拽区下方新增「粘贴链接下载」：

1. 粘贴 `http://` / `https://` 视频链接 → 点「下载」；
2. 进度条显示实时百分比（可展开「取消下载」）；下载完成后**自动填入拖拽区**；
3. **不会自动开始处理**——确认无误后点「开始处理」，后续 S00~S120 与手动拖入完全一致；
4. 失败会显示中文原因并保留链接可重试；**下载失败随时可以手动把本地文件拖进来**。

**Cookie 高级选项**：默认关闭。展开后可选 Chrome / Edge / Firefox（读取浏览器登录态 Cookie）。
⚠ 读取浏览器 Cookie 可能涉及登录态，**请仅在下载自己有权访问的内容时使用**；Cookie 选择不写日志、不落盘。
本工具**不支持 DRM / 付费内容**；播放列表会被明确拒绝（仅支持单个视频链接）。
下载目录固定为 `<数据目录>/downloads/`。

> 公开视频页（如 YouTube）可能因站点风控/需要登录而失败（会映射为中文提示并建议启用浏览器 Cookie）。
> 直链 MP4 等文件最稳定。


---

## 📸 界面预览

**首页 · 处理中**（语言 / 翻译引擎 / 模型 / 模式，一屏可选）

![首页](docs/assets/v110_home_running.png)

**半透明底板 · 实时预览**（颜色 + 不透明度，棋盘格即时反馈）

![底板样式](docs/assets/v13_home_plate_panel.png)

**字幕编辑器 · 行级操作**（点行跳转播放；合并 / 拆分 / 插入 / 删除；保存 7 秒重烧）

![字幕编辑器](docs/assets/v110_editor.png)

**历史记录 · 用量与质检**（Tokens / 成本、CER、漏擦率一表看完）

![历史记录](docs/assets/v110_history_tokens.png)

---

## 🧠 工作原理

```
S00 探测 → S10 抽帧 → S20 检测 → S30 OCR → S40 分段 → S50 语音 → S60 对齐
   → S70 翻译 → S80 遮罩 → S90 擦除 → S100 合流 → S110 烧录 → S120 质检
```

- 每个阶段产物独立落盘，支持断点续跑；内容哈希缓存，改一个参数只重跑受影响阶段；
- 只重烧字幕时（改文案 / 换样式）走 S110 + S120，实测 **7 秒**出片。

---

## ⚠️ 已知限制

> 以下均为**模型能力边界**，不是流水线缺陷，已在 [已知问题](docs/10-known-issues.md) 中详细记录。

1. **擦除残留**：约 4/19 段落仍会留下淡淡残影。LaMa 对低对比度、复杂纹理背景的修复有限，必要时可改用「半透明底板」模式。
2. **术语可能译错**：如 `garnet`（石榴石）被 7B 模型译成"红宝石"。术语表只能修正"输出仍含原词"的情况，译成另一个中文词时无能为力——可通过更换更大模型或云端 API 改善。
3. **极短句时间轴抖动**：时长 < 1 秒的字幕在合并/切分后可能出现几十毫秒偏移。
4. **链接下载的站点适配可能失效**：yt-dlp 随平台改版可能失效；YouTube 等站点在风控/需登录时会失败（提示中文原因，可尝试启用浏览器 Cookie 或改用其他链接）。
5. **下载不支持 DRM / 付费内容**；播放列表不批量下载。下载失败可随时回退手动拖入本地文件。
6. **无硬字幕的视频**：流水线会跳过翻译并产出无字幕成片（不会报错），质检正常出报告。

---

## 📄 许可证与致谢

本仓库目前**尚未附带 LICENSE 文件**，默认保留所有权利；如需商用或二次分发，请先与作者联系。

项目得以成立，离不开这些开源工作：

| 项目 | 用途 |
|---|---|
| [PySide6](https://www.qt.io/qt-for-python) / [QFluentWidgets](https://qfluentwidgets.com/) | 桌面界面与 Fluent 控件 |
| [LaMa (ONNX)](https://github.com/advimman/lama) | 硬字幕擦除修复 |
| [RapidOCR](https://github.com/RapidAI/RapidOCR) / [ONNX Runtime](https://onnxruntime.ai/) | 字幕检测与识别（GPU 加速） |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) | 语音识别辅助对齐 |
| [Ollama](https://ollama.com/) + Qwen2.5 | 本地翻译 |
| [FFmpeg](https://ffmpeg.org/) | 抽帧、合流、编码 |

<div align="center">

---

**如果这个工具帮你省下了重做字幕的时间，欢迎点个 ⭐ Star。**

</div>
