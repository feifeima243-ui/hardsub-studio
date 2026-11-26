> **状态：v0.1.0-alpha 已实现。** 12 个阶段全部落地并实测通过（S00~S120）。
> 已知缺陷见 [10-known-issues.md](10-known-issues.md)。本文档保留最初的设计推演，
> 部分决策在实施中已被修正（如 burnin 默认改 pil_raster、mask 改矩形硬覆盖）。

# hardsub-studio 架构设计与阶段一拆解

> 状态：设计评审中（未开始编码）
> 版本：v0.1-draft
> 目标平台：Windows 11 + RTX 5070 Laptop 8GB（同时保留 Linux/CPU 路径）

---

## 0. 先说结论

1. **真实难度排序**：擦除质量 > 时间轴 > OCR 鲁棒性 > 字体近似 > 翻译。
   翻译是最成熟的一环（本地 LLM 已够用），不要在这里过度设计；把预算花在"擦干净"和"边界准"。

2. **"全自动"是伪目标，必须有人工闸门。**
   假阳性过滤（把 logo/路牌当字幕）在业界也只做到"接近"，而一次误擦会把整段画面毁掉、无法接受。
   所以 MVP 的设计目标不是"一键出片"，而是"**一条可中断、可修正、可单阶段重跑的流水线**"。
   → 这是后面所有架构选择的出发点。

3. **三项技术选型我建议偏离你的原始方案**（详见 §1.4）：
   - OCR 加一个 ONNX 后端（RapidOCR）作为 CPU 主路径，不把 paddlepaddle 当硬依赖；
   - 时间轴**以视觉事件边界为主、ASR 为辅**（而非 ASR 优先）；
   - 擦除默认 LaMa，STTN 备选，ProPainter 因许可标记为"非商用可选"。

4. **"字体近似"最高性价比的做法不是字体识别，而是样式克隆。**
   从原字幕像素直接测出字号、颜色、描边宽度、位置、行距，再配合用户选的字体 → 视觉相似度能到 80~90%，
   且完全不需要字体识别模型。这件事**阶段一就该做**，字体识别（阶段二）只是把"选字体"这一步自动化。

---

## 1. 总体架构

### 1.1 分层

```
┌────────────────────────────────────────────────────────────────┐
│ 接口层   CLI (typer)                    Gradio UI (review/run) │
├────────────────────────────────────────────────────────────────┤
│ 编排层   Orchestrator · StageGraph · ContentHashCache          │
│          RunContext(manifest / logger / timing / artifact)     │
├────────────────────────────────────────────────────────────────┤
│ 阶段层   S00 probe → S10 extract → S20 detect → S30 ocr        │
│          → S40 segment → S50 asr → S60 align → S70 translate   │
│          → S80 mask → S90 inpaint → S100 mux → S110 burnin     │
│          → S120 qc                                             │
├────────────────────────────────────────────────────────────────┤
│ 能力层   OcrBackend │ AsrBackend │ TranslateBackend            │
│          InpaintBackend │ BurnerBackend │ FontSuggester(P2)    │
│          —— 全部 Protocol + Registry + 外部插件发现(entry_points)│
├────────────────────────────────────────────────────────────────┤
│ 基础层   FFmpegRunner · PyAV IO · ModelHandle · ResourceBroker │
│          ArtifactStore · FrameSampler · Logging                │
└────────────────────────────────────────────────────────────────┘
```

分层规则（强约束，写进 CONTRIBUTING）：
- 阶段层只能通过 `ctx.store` 读写产物，不能直接 import 具体后端。
- 后端只实现 Protocol，不认识 Segment 之外的业务流程。
- 基础层不允许 import 阶段层（依赖方向单向）。

### 1.2 数据流

```
                 ┌──────────────────────────────────────────┐
 input.mp4 ─────▶│ S00 probe     ffprobe → probe.json       │
                 └───────────────┬──────────────────────────┘
                                 ▼
                 ┌──────────────────────────────────────────┐
                 │ S10 extract   audio.wav / shots.json     │
                 │               frame_index.jsonl          │
                 └───────┬──────────────────────┬───────────┘
                         ▼                      ▼
        ┌────────────────────────────┐  ┌──────────────────────────────┐
        │ S20 detect  候选字幕带/区域 │  │ S50 asr  transcript.json     │
        │             regions.json   │  │ (faster-whisper word-level)  │
        └──────────────┬─────────────┘  └──────────────┬───────────────┘
                       ▼                               │
        ┌────────────────────────────┐                 │
        │ S30 ocr      逐采样帧检测识别│                 │
        │             ocr/raw/*.json │                 │
        └──────────────┬─────────────┘                 │
                       ▼                               │
        ┌────────────────────────────┐                 │
        │ S40 segment  跨帧去重/轨迹  │                 │
        │             假阳性过滤      │                 │
        └──────────────┬─────────────┘                 │
                       └───────────┬───────────────────┘
                                   ▼
                 ┌──────────────────────────────────────────┐
                 │ S60 align   视觉边界 + ASR 合并           │◀─── 人工闸门
                 │             segments.json                │     (review UI)
                 └───────────────┬──────────────────────────┘
                                 ▼
                 ┌──────────────────────────────────────────┐
                 │ S70 translate → segments_tgt.json + tgt.srt│
                 └───────────────┬──────────────────────────┘
                                 ▼
                 ┌──────────────────────────────────────────┐
                 │ S80 mask     mask.mp4 / masks.npz         │
                 └───────────────┬──────────────────────────┘
                                 ▼
                 ┌──────────────────────────────────────────┐
                 │ S90 inpaint  clean_video.mp4 (无音轨)     │
                 └───────────────┬──────────────────────────┘
                                 ▼
                 ┌──────────────────────────────────────────┐
                 │ S100 mux     clean_av.mp4                │
                 └───────────────┬──────────────────────────┘
                                 ▼
                 ┌──────────────────────────────────────────┐
                 │ S110 burnin  final.mp4 (+ ass, + 校准帧)  │
                 └───────────────┬──────────────────────────┘
                                 ▼
                 ┌──────────────────────────────────────────┐
                 │ S120 qc      qc_report.json / .html      │
                 └──────────────────────────────────────────┘
```

关键点：
- **S20/S30 分离**：先粗定位候选区域（低成本全片扫一遍），再只在这些区域做识别（贵）。
  1080p 全片跑 rec 是最大的时间浪费，这一步能省 60~80% OCR 时间。
- **S50 与 S40 并行**：ASR 与 OCR 互不依赖，可并发（但受显存互斥策略约束，默认串行）。
- **S60 之后是人工闸门**：用户可编辑 segments.json / 在 UI 里删改，再执行后续阶段。
- S100 单独存在是为了"擦除"和"混流"解耦：擦除只产视频流，音频始终原样保留、不重编码。

### 1.3 核心数据契约

阶段之间只传结构化对象，禁止裸文本。全部 pydantic v2 模型，带 `schema_version`。

```python
class BBox(BaseModel):
    x: int; y: int; w: int; h: int          # 帧坐标像素，左上原点

class Keyframe(BaseModel):
    t: float                                 # 秒
    frame: int
    bbox: BBox
    conf: float

class StyleHint(BaseModel):                  # 从原字幕像素测出来的样式
    text_color: str                          # "#RRGGBB"，取笔画高亮像素中位数
    outline_color: str | None
    outline_px: float                        # 0 表示无描边
    shadow_px: float
    glyph_height_px: float                   # 单字墨迹高度中位数（不是行高）
    line_gap_px: float
    line_count: int
    box_width_px: int
    alignment: Literal["left", "center", "right"]
    anchor: Literal["bottom", "top", "free"]

class Segment(BaseModel):
    segment_id: str                          # "s0001"
    track_id: str                            # "r00" 区域轨迹
    start: float; end: float                 # 秒，保留 3 位小数
    f0: int; f1: int                          # 首末帧（含）
    source_text: str                         # 主文本（多帧投票后的结果）
    source_text_votes: list[str]             # 各采样帧的原始识别结果
    translated_text: str | None
    lang: Literal["zh", "en", "mixed", "unknown"]
    confidence: float                        # 0~1，聚合置信度
    bbox: BBox                               # 代表框（keyframe 中位数）
    keyframes: list[Keyframe]                # 只在框漂移时 >1 条
    style: StyleHint | None
    boundary_source: Literal["visual", "asr", "fused", "fallback"]
    flags: list[str]                         # low_conf / short / cps_high / fp_suspect / asr_only ...
    provenance: dict                         # {ocr_engine, sampler_fps, config_hash}

class Subtitles(BaseModel):
    schema_version: int = 1
    video: VideoMeta
    segments: list[Segment]
```

`flags` 是 QC 与 UI 的核心抓手：UI 里按 flag 排序/过滤，用户只处理可疑项（10 条里通常 1~2 条）。

### 1.4 关键设计决策（含偏离原方案的理由）

| # | 决策 | 你的原建议 | 我的建议 | 理由 | 可回退性 |
|---|---|---|---|---|---|
| D1 | OCR 后端 | PaddleOCR 单后端 | **双后端**：`paddle`（GPU 优先）+ `rapidocr`（ONNX/CPU 默认） | paddlepaddle 在 Win11 + Py3.11 + Blackwell(sm_120) 上安装与 GPU 兼容性差；RapidOCR 复用同源 PP-OCR 模型转 ONNX，CPU 跑字幕行（规则文本、高对比度）精度损失很小，装依赖不到 100MB | 高，配置切换 |
| D2 | 时间轴来源 | ASR/对齐优先 | **视觉事件边界为主，ASR 为辅** | 硬字幕的进出场是**像素事件**，逐帧能量阶跃能精确到帧（±1 帧）；ASR 边界受 VAD 和句子切分影响，误差通常 100~300ms，用它定边界反而更差。ASR 用于断句/纠错/翻译上下文 | 高，`timeline.source=visual\|asr\|fused` |
| D3 | 默认擦除后端 | STTN/LaMa/ProPainter 并列 | **LaMa 默认**，STTN 备选，ProPainter 标注非商用可选 | 8GB 显存下 LaMa 逐帧最稳、无时序伪影放大风险、Apache-2.0；STTN 需要为动态背景做时序窗口，参数敏感；ProPainter 是 S-Lab 非商用许可（见 §3） | 高，注册表切换 |
| D4 | 全自动 | "一键端到端" | **强制 review gate**（CLI 可 `--yes` 跳过，但默认停） | 假阳性/漏检无法 100%，误擦不可逆；review 是成本最低的质量保障 | 中，`--no-review` 可跳过 |
| D5 | 模型驻留 | 未明确 | **阶段级驻留 + 重模型子进程隔离** | 8GB 显存 / 15.2GB 内存双约束；PyTorch 显存释放不彻底，同进程反复 load/unload 会累积碎片 OOM | 中 |
| D6 | 字体近似 | 阶段二手动/自动选字体 | **阶段一即做"样式克隆"**（字号/颜色/描边/位置自动测量），字体由用户选 | 收益/成本比最高：不依赖任何模型，直接大幅提升相似度；阶段二只替换"选字体"这一步 | 无，纯收益 |
| D7 | 烧录实现 | ffmpeg 烧字幕 | **双实现**：`ass_libass`（主）+ `pil_raster`（兜底） | M1 实测（docs/01 附录 B）：essentials 构建无 fontconfig，但 **fontsdir 仍然生效**；真正的坑是字体缺失时 libass 静默回退 Arial 且 rc=0。故主路径必须加 `fontselect` 日志断言，`pil_raster` 兜底 | 高 |
| D8 | 无音轨兜底 | 未提 | ASR 阶段可 `null`，纯视觉路径 | 大量短视频素材无音轨 | 高 |

### 1.5 硬件适配（已实测）

| 项 | 实测值 | 对设计的影响 |
|---|---|---|
| GPU | RTX 5070 Laptop **8151 MiB** | 需 CUDA 12.8 轮子（sm_120）；单模型驻留，ProPainter 基本放不下 |
| RAM | **15.2 GB** | 1080p 不能整片缓冲；必须流式（PyAV 逐块解码/编码），并发度默认 1 |
| CPU | Ryzen 9 9955HX / 32 线程 | CPU 降级路径可用；OpenCV 兜底 inpaint 可接受 |
| Python | **3.14.6**（conda base） | torch/paddle 均无 3.14 轮子 → 必须建独立 3.11 venv |
| ffmpeg | **未安装** | M0 必须解决：内置便携版（tools/ 下自带）优先，避免用户手动配 PATH |

显存预算表（用于 ResourceBroker，M0 标定）：

| 组件 | 粗估显存 | 备注 |
|---|---|---|
| PaddleOCR (det+rec, GPU) | 1.2~2.0 GB | 小模型；服务器版模型更大 |
| RapidOCR (ONNX, CPU) | 0 | 默认路径 |
| faster-whisper small | ~0.8 GB | int8 |
| faster-whisper medium | ~1.8 GB | |
| LaMa (512 分块) | ~1.2 GB | |
| STTN (T=10, 1080p) | ~2.5 GB | |
| ProPainter (1080p) | ~6 GB+ | 8GB 卡基本不可用 |

策略：`--vram-policy sequential`（默认，阶段间卸载 + 子进程退出）/ `resident`（仅 ≥16GB 卡）。

---

## 2. 目录结构

```
hardsub-studio/
├─ pyproject.toml                 # 310.11，[project.scripts] hsr = ...
├─ README.md                      # 安装/使用/限制/许可表
├─ LICENSE
├─ .gitignore                     # runs/ tools/bin/ *.mp4
├─ configs/
│  ├─ default.yaml                # 主配置（注释齐全）
│  ├─ fast_cpu.yaml               # 无 GPU 降级
│  ├─ quality_gpu.yaml            # 质量优先
│  └─ backends/{ocr,inpaint,translate,burner}.yaml
├─ src/hardsub/
│  ├─ __init__.py
│  ├─ cli.py                      # typer：doctor/probe/run/stage/resume/review/qc/eval
│  ├─ config.py                   # pydantic-settings + YAML + CLI 覆盖 + 配置哈希
│  ├─ contracts/
│  │  ├─ media.py                 # VideoMeta/Shot/FrameRef
│  │  ├─ subtitles.py             # Segment/StyleHint/Subtitles
│  │  ├─ reports.py               # QCReport/RunManifest/TimingReport
│  │  └─ schema.py                # schema_version 与迁移
│  ├─ orchestrator/
│  │  ├─ stage.py                 # Stage 基类：id/deps/inputs_hash/run/validate
│  │  ├─ runner.py                # 拓扑执行、断点续跑、失败重试
│  │  ├─ cache.py                 # 内容哈希 → 产物复用
│  │  └─ manifest.py              # run manifest 读写
│  ├─ stages/
│  │  ├─ s00_probe.py  s10_extract.py  s20_detect.py  s30_ocr.py
│  │  ├─ s40_segment.py s50_asr.py     s60_align.py   s70_translate.py
│  │  ├─ s80_mask.py    s90_inpaint.py s100_mux.py    s110_burnin.py
│  │  └─ s120_qc.py
│  ├─ backends/
│  │  ├─ ocr/{base.py, paddle.py, rapidocr.py, registry.py}
│  │  ├─ asr/{base.py, faster_whisper.py, null.py, registry.py}
│  │  ├─ translate/{base.py, ollama.py, openai_compat.py, argos.py,
│  │  │             passthrough.py, manual.py, registry.py}
│  │  ├─ inpaint/{base.py, lama.py, sttn.py, propainter.py, opencv.py, registry.py}
│  │  ├─ burner/{base.py, ass_libass.py, pil_raster.py, registry.py}
│  │  └─ font/{base.py, corpus_match.py, lens.py, yuzumarker.py,
│  │           registry.py}                    # 阶段二
│  ├─ media/
│  │  ├─ ffmpeg.py                # FFmpegRunner：参数数组、-progress 解析、取消
│  │  ├─ ffprobe.py               # probe → VideoMeta
│  │  ├─ sampler.py               # 自适应抽帧（粗扫 → 加密）
│  │  ├─ reader.py                # PyAV 顺序解码 + seek
│  │  └─ writer.py                # PyAV 编码，流式写
│  ├─ vision/
│  │  ├─ preprocess.py            # CLAHE/去黑边/超分可选/对比度归一
│  │  ├─ tracking.py              # 区域轨迹：IoU + 匈牙利匹配
│  │  ├─ dedupe.py                # 文本相似度 + pHash 合并
│  │  ├─ textmask.py              # bbox → 笔画级 mask + 膨胀
│  │  ├─ energy.py                # 逐帧文本能量 E(t) → 事件边界
│  │  └─ flicker.py               # 输出闪烁度量与抑制
│  ├─ subs/
│  │  ├─ srt.py  ass.py           # 读写 + ASS 样式生成
│  │  ├─ fontmetrics.py           # fontTools 读 family name / 量宽 / 字号校准
│  │  ├─ wrap.py                  # 按墨迹宽度断行
│  │  └─ validate.py              # 时间轴/文本 QC 规则
│  ├─ runtime/
│  │  ├─ hwprobe.py               # 硬探测 + 性能预估
│  │  ├─ resource.py              # ResourceBroker：显存预算/互斥
│  │  └─ workers.py               # 子进程模型 worker（spawn）
│  ├─ qc/
│  │  ├─ checks.py                # 时间轴/文本/样式检查
│  │  ├─ readback.py              # 烧录后 OCR 回读 + 擦除残余检测
│  │  └─ report.py                # json + html
│  └─ ui/
│     ├─ app.py                   # Gradio 主界面
│     └─ pages/{review.py, fonts.py, run.py}
├─ tests/
│  ├─ unit/                       # contracts/srt/ass/tracking/validate/cache
│  ├─ integration/test_smoke_e2e.py
│  ├─ fixtures/{mini_3s.mp4, synthetic_1080p.mp4, golden/*.json}
│  └─ conftest.py
├─ tools/
│  ├─ fetch_models.py             # 显式下载模型（带许可提示）
│  ├─ make_sample.py              # ffmpeg drawtext 合成测试片（无需版权素材）
│  └─ bench.py                    # 各后端 fps 标定
├─ docs/
│  ├─ 00-architecture.md          # 本文
│  ├─ 01-install-windows.md
│  ├─ 02-usage.md
│  ├─ 03-limitations.md
│  ├─ 04-licenses.md
│  └─ 05-phase2-fonts.md
└─ runs/                          # 运行时产物（gitignore）
```

### 2.1 run 目录（中间产物）

```
runs/20261125-161500_4f2a/
├─ manifest.json          # 输入哈希、配置快照、stage 状态、耗时
├─ config.used.yaml       # 实际生效配置（可复现）
├─ probe.json
├─ audio/source.wav       # 16k mono（ASR 用）
├─ shots.json             # 场景切分
├─ frame_index.jsonl      # 每帧时间戳
├─ regions/regions.json   # 候选字幕带 + 轨迹初判
├─ ocr/raw/<frame_id>.json
├─ ocr/sampled.jsonl
├─ asr/transcript.json
├─ segments/
│  ├─ segments_src.json       # 阶段一主产物（人工可编辑）
│  ├─ segments_tgt.json
│  └─ segments.qc.json
├─ masks/masks.npz            # 或 masks/*.png + index.json
├─ clean/clean_video.mp4
├─ clean/clean_av.mp4
├─ subs/{src.srt, tgt.srt, tgt.ass, fonts/}
├─ output/final.mp4
├─ qc/{qc_report.json, qc_report.html, readback/*.png}
└─ logs/{run.log, timing.json}
```

---

## 3. 依赖清单与许可证

| 依赖 | 版本 | 用途 | 许可证 | 备注 |
|---|---|---|---|---|
| Python | 3.11.x | 运行时 | PSF | **不能沿用本机 3.14** |
| FFmpeg | 7.x 便携构建 | 抽帧/封装/烧录 | LGPL-2.1+ / **GPL-2.0+**（含 libx264 的构建是 GPL） | 分发时注意；本地自用无影响 |
| PyAV | ≥14 | 帧级解码/编码 | BSD-3-Clause | 链接的 FFmpeg 同上 |
| numpy | ≥1.26 | 基础 | BSD-3-Clause | |
| opencv-python | ≥4.9 | 图像处理 | Apache-2.0（wheel 内含 LGPL FFmpeg） | |
| pydantic / pydantic-settings | v2 | 数据契约 | MIT | |
| typer + rich | 最新 | CLI | MIT | |
| PyYAML | ≥6 | 配置 | MIT | |
| gradio | ≥4 | UI | Apache-2.0 | 本地启动，不上传 |
| PaddleOCR + PaddlePaddle | 3.x | OCR（GPU 路径） | Apache-2.0 | PP-OCRv5 模型卡亦为 Apache-2.0 |
| rapidocr-onnxruntime | ≥1.4 | OCR（CPU 默认） | Apache-2.0 | 模型同源 PP-OCR |
| onnxruntime | ≥1.18 | 推理 | MIT | |
| faster-whisper | ≥1.1 | ASR + 词级时间戳 | MIT | 模型 Whisper 权重 MIT |
| CTranslate2 | ≥4.4 | faster-whisper 后端 | MIT | |
| PyTorch | ≥2.7 **cu128** | 深度学习运行时 | BSD-3-Clause | sm_120 必须 cu128 |
| LaMa（simple-lama-inpainting / IOPaint） | 最新 | 擦除（默认） | Apache-2.0 | 权重 Apache-2.0 |
| STTN | - | 擦除（时序） | MIT（**接入时复核 LICENSE**） | 需自行下载权重 |
| ProPainter | - | 擦除（时序，可选） | **S-Lab License 1.0（非商用）** | 仅个人/研究；不作为默认 |
| PySceneDetect | ≥0.6 | 场景切分 | BSD-3-Clause | |
| fontTools | ≥4 | 字体名/度量 | MIT | 关键：读 family name |
| Pillow | ≥10 | 文字度量/光栅化 | HPND / MIT-CMU | |
| Argos Translate | ≥1.9 | 离线 NMT（可选） | MIT / CC0 双许可 | 模型包许可另计 |
| Ollama | 最新 | 本地 LLM 翻译 | MIT | 用户自行安装 |
| Tesseract | 5.x | 仅 Lens 依赖 | Apache-2.0 | 阶段二按需 |
| Lens (mixfont) | 2026.03 | 字体识别（阶段二） | **仅个人/学术/非商用** | 见 docs/05 |
| YuzuMarker.FontDetection | - | 字体识别（阶段二） | MIT（**接入时复核**） | 偏拉丁/漫画场景，中文字体细分能力待实测 |

**合规要求**：默认路径里不得出现 S-Lab 许可与 Lens；这两个后端必须在配置中显式开启，且 README/UI 明示"非商用"。
所有网络请求默认关闭（`offline: true`），仅 Ollama 走 localhost；任何云端 API 均不提供默认配置。

---

## 4. 阶段一里程碑拆解

排期按"可验证的最小闭环"推进，每个里程碑都能独立跑命令看结果。

### M0 地基（规模 ~600 行）

任务
- [ ] 建 3.11 venv + pyproject + 依赖分组（`[gpu]`/`[cpu]`/`[ui]`/`[dev]`）
- [ ] `hsr doctor`：探测 ffmpeg/python/torch/cuda/显存/内存，打印性能预估与缺失项
- [ ] 内置 ffmpeg 便携版到 `tools/bin/`（避免用户配 PATH）
- [ ] contracts 全部 pydantic 模型 + schema_version
- [ ] config 加载（YAML + CLI 覆盖 + 未知字段报错）+ 配置哈希
- [ ] orchestrator：Stage 基类、拓扑执行、manifest、内容哈希缓存
- [ ] FFmpegRunner（参数数组、`-progress pipe:1` 解析、可中断）
- [ ] 日志（rich + 文件双写）、timing.json

产物：可运行骨架；所有 stage 为 stub，能跑通"空流水线"。

命令与预期
```bash
hsr doctor
# → 表格：GPU=RTX 5070 Laptop 8GB / torch=2.x+cu128 / ffmpeg=7.x / RAM=15.2GB
# → 预估：1080p 1 分钟视频 ≈ 10~15 分钟（GPU）
hsr probe -i samples/demo.mp4
# → 打印 VideoMeta；runs/<id>/probe.json
pytest -q tests/unit
# → 全绿；覆盖 contracts 序列化、config 哈希、cache 失效
```

验收：`hsr doctor` 在目标机零报错；`pytest tests/unit` 全绿；改配置后 cache 正确失效（有单测证明）。

---

### M1 解码与抽帧（~450 行）

任务
- [ ] ffprobe → VideoMeta（含 rotate/display matrix、SAR/DAR、色彩空间、音频流列表）
- [ ] 音轨抽取 16k mono（无音轨时标记 `has_audio=false` 并继续）
- [ ] PyAV 顺序解码 + 随机 seek；`frame_index.jsonl`
- [ ] 自适应抽帧器：粗扫 2fps → 命中区间加密到 10/15fps
- [ ] 场景切分（PySceneDetect，可选关闭）
- [ ] 黑边检测（用于后续坐标裁剪）

命令与预期
```bash
hsr stage extract --run runs/<id>
# → shots.json / frame_index.jsonl / audio/source.wav
```

验收：视频帧数、时长、分辨率与 ffprobe 一致（±1 帧）；抽帧时间戳单调、无重复；无音轨视频不崩。

---

### M2 区域检测 + OCR + 去重（~900 行，最重的一块）

任务
- [ ] S20 候选区域：det-only 低分辨率全片扫 → 候选带聚类 → 稳定区域集合
- [ ] S30 只在候选区域内做 det+rec，支持 `chi_sim+eng` 混排
- [ ] 预处理：CLAHE、对比度归一、2x 超分（可选）、去黑边裁剪
- [ ] 跨帧去重：文本归一化编辑距离 + pHash + IoU 三条件
- [ ] 区域轨迹：IoU + 中心距 + 高度比，贪心/Hungarian
- [ ] 假阳性过滤：
  - 长时间常驻（占比 >85%）且无进出场事件 → 水印/logo，默认丢弃（可 whitelist）
  - 文本长度/字符分布先验（软权重，不做硬约束）
  - 位置先验只做加权，不假设"只在底部"
- [ ] 多行合并 / 双语（中上英下）保留为同一 segment 多行
- [ ] Review UI 第一版：表格 + 帧预览，可删/改/合并，写回 `segments_src.json`

命令与预期
```bash
hsr stage detect --run runs/<id>
hsr stage ocr    --run runs/<id>
hsr review       --run runs/<id>    # 浏览器打开
# → segments/segments_src.json：s0001 start=1.20 end=3.85 "你好，世界" conf=0.94
```

验收：在 golden 集上段召回 ≥ 0.90、CER ≤ 0.08；水印视频上假阳性 ≤ 1 处/分钟；OCR 采样耗时占比 < 全片 30%。

---

### M3 时间轴精修（~400 行）

任务
- [ ] `energy.E(t)`：track 区域内前景像素数 + 帧间差分 → 双阈值滞回检测 on/off 事件
- [ ] 边界吸附到帧；与 OCR 采样帧结果交叉验证
- [ ] 空洞填补：E(t) 显示有文本但 OCR 漏检的帧，用前后帧文本投票补齐
- [ ] ASR 合并：faster-whisper word_timestamps → 句子分组 → 仅用于（a）断句（b）OCR 文本纠错（c）翻译上下文
- [ ] 冲突策略：`visual` 主导；ASR 边界与视觉边界差 <0.15s 时取视觉；差 >1s 时打 `boundary_conflict` flag 交人工
- [ ] 时间轴 QC：倒挂、重叠、<0.2s、CPS>25、空文本、乱码、unbalanced

命令与预期
```bash
hsr stage asr   --run runs/<id>
hsr stage align --run runs/<id>
# → segments.json，每条含 boundary_source 与 flags
# → 控制台打印 QC 摘要：12 段，2 段 cps_high，0 倒挂
```

验收：边界误差中位数 ≤ 2 帧、P95 ≤ 4 帧（人工标注对比）；倒挂/重叠 0；无音轨视频退化为纯视觉且不降级崩溃。

---

### M4 翻译（~350 行）

任务
- [ ] `TranslateBackend` Protocol + 注册表 + 批处理（8~12 条/批，带前后各 2 条上下文）
- [ ] 实现：`ollama`、`openai_compat`（llama.cpp/LM Studio）、`argos`（离线 NMT）、`passthrough`、`manual`
- [ ] 长度约束提示：按 bbox 宽度和字号算出每行最大字符数，写进 prompt
- [ ] 术语表（glossary.yaml）与角色名一致性
- [ ] 缓存：`hash(text+src+tgt+model+glossary+prompt_ver)`
- [ ] 输出 `segments_tgt.json` + `tgt.srt`；结构校验失败重试/单条回退

命令与预期
```bash
hsr stage translate --run runs/<id> --target-lang en --backend ollama --model qwen2.5:7b-instruct
# → 12/12 翻译成功，0 结构错误，缓存命中 0
```

验收：批量输出可解析（JSON schema）；单条失败不影响整批；缓存二次运行 <1s。

---

### M5 掩膜与擦除（~700 行）

任务
- [ ] 掩膜：keyframe bbox 插值 + 笔画级细化（CLAHE+Otsu+形态学）+ 膨胀 `0.35×glyph_height`（覆盖描边/阴影）
- [ ] 掩膜时序稳定：同 track 内取中位数框，仅边缘 2px 羽化；渐显用 soft mask
- [ ] 后端注册表：`lama`（默认）/`sttn`/`propainter`/`opencv`/`none`
- [ ] 分块：按场景或 30 帧块，块间 4 帧重叠 + 线性混合
- [ ] 流式：解码→擦除→编码，不整片入内存（15.2GB 约束）
- [ ] 闪烁抑制：mask 区域帧间 diff 监控 + 可选 3 帧时域中值
- [ ] 调试产物：`mask_overlay.mp4`（红框可视化）

命令与预期
```bash
hsr stage mask    --run runs/<id>
hsr stage inpaint --run runs/<id> --backend lama
# → clean/clean_video.mp4（无音轨）；timing：1080p 1800 帧 ≈ 3~5 min
```

验收：mask 区域残余文本 OCR 检出率 ≤5% 帧；闪烁指标低于阈值；肉眼 1~5 分 ≥4（人工）；显存峰值 <7GB。

---

### M6 烧录与字体样式（~600 行）

任务
- [ ] StyleHint 抽取：字号（墨迹高度）、颜色（笔画像素中位数）、描边宽度/颜色、行距、对齐、位置
- [ ] ASS 生成：`PlayResX/Y`、`\pos` 保留原位置、`\an` 由位置推导、颜色 `&HBBGGRR`
- [ ] 字体名解析：fontTools 读 `name` 表 family name → `fontsdir` 加载，避免"用户选了字体但 libass 静默回退"
- [ ] **字号校准闭环**：渲染测试帧 → 量墨迹高度 → 调整 Fontsize（2~3 次迭代收敛），结果按 (font, resolution) 缓存
- [ ] 断行：按 PIL advance width 实测宽度断行，不用字符数硬切
- [ ] `BurnerBackend`：`ass_libass` 主 / `pil_raster` 兜底
- [ ] 烧录后回读：ffmpeg 日志 `fontselect`/`Glyph not found` 检测 + 抽 10~20 帧 OCR 回读 CER

命令与预期
```bash
hsr stage burnin --run runs/<id> --font-file fonts/SourceHanSansSC-Bold.otf
# → output/final.mp4；qc/readback/*.png；CER=0.03，字体加载 OK
```

验收：回读 CER ≤0.10；字体加载失败 0；字幕位置与原位置偏差 ≤5px；字号误差 ≤8%；无越界。

---

### M7 端到端 + 性能 + 降级（~500 行）

任务
- [ ] `hsr run` 一次跑完 12 个阶段，支持 `--from-stage/--only-stage/--force/--yes`
- [ ] ResourceBroker：显存预算、阶段互斥、子进程 worker 生命周期
- [ ] 无 GPU 路径（RapidOCR + OpenCV inpaint + 小模型 ASR）+ 预估耗时提示
- [ ] `hsr bench`：各后端 fps 标定表，回填 docs
- [ ] 进度条、失败可恢复、Ctrl-C 优雅退出
- [ ] Gradio 完整流程页（上传→参数→跑→review→导出）

命令与预期
```bash
hsr run -i samples/demo.mp4 --config configs/default.yaml --target-lang en --font "Source Han Sans SC"
# → output/final.mp4 + qc_report.html
# → 1080p 60s：目标 ≤15 min（GPU）/ ≤60 min（CPU）
```

验收：三条 golden 视频全流程通过；断点续跑与单阶段重跑正确；显存峰值不超预算。

---

### M8 收尾与交付（~400 行文档/测试）

- [ ] README（安装/快速开始/示例命令/已知限制）
- [ ] docs/01~05 完成，含许可表
- [ ] 合成样本生成器 `tools/make_sample.py`（ffmpeg drawtext，无版权素材）
- [ ] QC 报告示例 + run 目录示例
- [ ] 打包：`pip install .` 与 `python -m hardsub` 双入口
- [ ] v0.1.0 tag

---

## 5. 阶段二接口预留（现在就定，避免返工）

```python
# backends/font/base.py
class FontCandidate(BaseModel):
    family: str
    path: str | None            # 本地字体文件（若可解析）
    score: float                # 0~1
    source: str                 # "corpus_match" | "lens" | "yuzumarker" | "heuristic"
    notes: str | None

class FontSuggester(Protocol):
    name: str
    def available(self) -> bool: ...
    def suggest(self, crops: list[Image.Image],
                style: StyleHint | None,
                top_k: int = 3) -> list[FontCandidate]: ...
```

阶段一需要预留的三处：
1. `config.font.suggesters: []`（空列表 = 关闭）；
2. `segments.json` 里保留 `style` 字段（字体无关的样式信息）；
3. UI 的字体页留"候选卡片 → 预览 → 确认/覆盖"的位置，阶段一只显示"手动选择"。

阶段二里程碑（预估）
- F0 字体语料库 + 渲染比对基准（`corpus_match`）：对本地字体库渲染候选字，二值化后 IoU/SSIM 比对。**这是中文字幕最现实的方案**，因为 Lens 只覆盖 1000+ 开源/Google 字体（拉丁为主），YuzuMarker 偏漫画场景，中文字体细分能力都弱。
- F1 Lens 适配器（非商用，显式开启）
- F2 YuzuMarker 适配器
- F3 UI 集成 + 置信度展示 + 免责声明
- F4 评测：20 个字幕截图，Top-1/Top-3 准确率

---

## 6. 验收标准

### 6.1 阶段一总验收

前置：3~5 条 golden 视频（720p/1080p、中文/中英混排、静态与轻微位移、低对比度、含水印各一条），人工标注 segments 作为 ground truth。

| 维度 | 指标 | 阈值 |
|---|---|---|
| 识别 | 字幕段召回 | ≥ 0.90 |
| 识别 | 字符错误率 CER | ≤ 0.08 |
| 识别 | 非字幕文本误收 | ≤ 1 处/分钟 |
| 时间轴 | 边界误差中位数 / P95 | ≤ 2 帧 / ≤ 4 帧 |
| 时间轴 | 倒挂 / 重叠 / 空文本 | 0 / 0 / 0 |
| 擦除 | mask 区域残余文本检出率 | ≤ 5% 帧 |
| 擦除 | 闪烁指标 | 低于阈值（M5 标定） |
| 擦除 | 主观质量（1~5） | ≥ 4 |
| 烧录 | 回读 CER | ≤ 0.10 |
| 烧录 | 字体加载失败 | 0 |
| 烧录 | 位置偏差 / 字号误差 | ≤ 5px / ≤ 8% |
| 性能 | 1080p 60s 全流程（GPU） | ≤ 15 min |
| 性能 | 同（CPU 降级） | ≤ 60 min |
| 性能 | 显存峰值 | < 7 GB |
| 工程 | 断点续跑 / 单阶段重跑 / 缓存失效 | 全部可用 |
| 工程 | 离线运行（除 localhost Ollama） | 零外部请求 |
| 合规 | 许可表完整、非商用后端默认关闭 | 通过 |

### 6.2 阶段二总验收

| 维度 | 阈值 |
|---|---|
| 字体建议 Top-3 命中率（20 样本） | ≥ 0.60 |
| 建议不阻塞主流程（suggester 异常 → 回退手动） | 通过 |
| UI 明确标注"近似，非像素级还原" | 通过 |

---

## 7. 风险与已知限制（先写进文档，避免期望错位）

| 风险 | 影响 | 缓解 |
|---|---|---|
| 字体不可能精确复现 | 用户期望落差 | README/UI 明示；样式克隆把"尺寸/颜色/描边/位置"做准 |
| OCR 漏检（白字黑边、闪白、花屏、艺术字） | 漏擦、漏译 | E(t) 空洞填补 + 文本投票 + review gate |
| 擦除鬼影（复杂背景、运动物体） | 视觉瑕疵 | 笔画级 mask 收紧 + 膨胀可控 + 时序后端备选 + 闪烁抑制 |
| 8GB 显存 | 部分后端不可用 | 阶段级驻留 + 子进程隔离 + 后端按显存自动降级 |
| 15.2GB 内存 | 大分辨率 OOM | 流式编解码 + 分块 + 并发 1 |
| 非商用许可（ProPainter/Lens） | 合规风险 | 默认关闭 + 显式提示 |
| 卡拉OK/滚动字幕/逐字动画 | 无法正确处理 | 明确列为不支持，检测到即告警 |
| 双语上下排 | 布局错乱 | MVP 保留多行同段；阶段二再做分行独立翻译 |

---

## 8. 需要你确认/补充的信息

### 8.1 必须先回答（阻塞设计细节）

1. **目标语言**：英 / 日 / 繁中 / 其他？是否需要多目标语言一次出多版？
2. **源字幕语言**：是否恒为中文（可中英混排）？需要繁体→简体或反向吗？
3. **样本视频**：能否给 1~2 条 30~60s 的真实样本？**这一条对参数量级影响最大**（分辨率/字体/背景复杂度/字幕位置）。
4. **字幕形态**：单行 / 双行 / 中上英下双语 / 有无卡拉OK逐字变色 / 有无位置漂移？
5. **是否保留原音频**：只保留原声，还是也要 TTS 配音？
6. **输出画质**：接受 CRF 18 二次编码吗？是否要 HEVC/4K？

### 8.2 需要拍板的设计决策（附我的建议）

| 决策 | 我的建议 | 备选 |
|---|---|---|
| OCR 后端 | RapidOCR(CPU) 默认 + PaddleOCR(GPU) 可选 | 只用 PaddleOCR |
| 时间轴 | 视觉事件主导 + ASR 辅助 | ASR 主导 |
| 默认擦除 | LaMa | STTN |
| 是否强制 review | 是（可 `--yes` 跳过） | 全自动 |
| 模型隔离 | 子进程 + 阶段卸载 | 同进程常驻 |
| UI | Gradio（review 为主）+ CLI | PySide |

### 8.3 环境相关

7. 是否接受建独立 3.11 venv 并下载 ~6~8GB 依赖（torch cu128 + 模型）？
8. 网络环境：能否直连 PyPI/HuggingFace？需要国内镜像吗？
9. 是否已装/愿意装 Ollama？用哪个模型（建议 qwen2.5:7b-instruct 或 qwen3:8b）？
10. 字体来源：只用免费字体（思源/Noto），还是系统字体（微软雅黑）也可用？
11. 是否接受非商用许可后端（ProPainter / Lens）作为**可选**而非默认？
12. 只跑 Windows，还是要兼容 Linux / Docker？
13. 单条 1 分钟 1080p 视频等 10~15 分钟，可接受吗？
14. 需要批处理（目录遍历/队列）还是单文件为主？

---

## 9. 下一步

你确认架构与 §8 的关键项后，我从 **M0** 开始，按里程碑交付：
每个里程碑结束给：改动清单 → 运行命令 → 测试方法 → 预期输出（截图/JSON 片段）。
不会一次性堆完代码，保证每一步你可验证。
