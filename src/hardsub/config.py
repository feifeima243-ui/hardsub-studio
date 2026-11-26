"""配置：YAML + CLI 覆盖 + 内容哈希。

两条硬规则：
1. 未知字段必须报错（extra="forbid"），否则拼错的配置项会静默失效。
2. 哈希只覆盖"影响产物"的字段；改日志级别不该让缓存失效。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .contracts.base import canonical_json
from .errors import ConfigError


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


# --------------------------------------------------------------------------- paths


class PathsCfg(_Section):
    """全局下载/缓存根目录。

    硬约束（M4 评审）：**任何 >100MB 的下载都必须落在 download_dir**，
    包括模型权重、pip 缓存、HF 缓存、Ollama 模型。C 盘只放代码与少量日志。
    """

    download_dir: str = r"D:\dulizhanziliao\deepseek\downloads"
    models_dir: str = r"D:\dulizhanziliao\deepseek\downloads\models"
    hf_home: str = r"D:\dulizhanziliao\deepseek\downloads\hf_cache"
    ollama_models_dir: str = r"D:\dulizhanziliao\deepseek\ollama_models"


# --------------------------------------------------------------------------- runtime


class RuntimeCfg(_Section):
    runs_dir: str = "runs"
    tools_dir: str = "tools"
    ffmpeg_path: str | None = None
    """显式指定 ffmpeg.exe；优先级高于自动发现。"""
    device: Literal["auto", "cuda", "cpu"] = "auto"
    threads: int = Field(default=0, ge=0)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    offline: bool = True
    """True 时禁止一切外网请求；下载类操作需显式 --allow-network。"""
    vram_policy: Literal["sequential", "resident"] = "sequential"
    vram_budget_mb: int = Field(default=0, ge=0)
    """0 = 自动取显存 * 0.9。"""
    max_concurrency: int = Field(default=1, ge=1, le=4)
    """并发度。本机可用内存只有 3.6 GB，M1 起固定为 1，不留给 M5 再定。"""
    frame_buffer_mb: int = Field(default=0, ge=0)
    """抽帧/批处理缓冲上限（MB）。0 = min(可用内存*0.5, 1536)。"""


class NetworkCfg(_Section):
    pip_index: Literal["auto", "official", "tsinghua", "aliyun"] = "auto"
    hf_endpoint: Literal["auto", "official", "hf_mirror"] = "auto"
    ffmpeg_mirror: Literal["auto", "gyan", "huawei"] = "auto"


# --------------------------------------------------------------------------- video


class VideoCfg(_Section):
    max_duration_s: float = Field(default=0.0, ge=0.0)
    crop_black_bars: bool = True
    scene_detect: bool = True
    scene_sample_fps: float = Field(default=6.0, gt=0)
    scene_threshold: float = Field(default=0.18, gt=0.0, le=1.0)
    """降采样灰度帧差阈值（0~1）。竖屏手持素材背景持续运动，别设太低。"""


# --------------------------------------------------------------------------- ocr


class OcrCfg(_Section):
    backend: Literal["rapidocr", "paddle"] = "rapidocr"
    lang: str = "chi_sim+eng"
    sample_fps_coarse: float = Field(default=3.0, gt=0)
    """M2 改为 3fps：2fps 对 0.4s 快节奏只有 78.6% 覆盖（M1 标定），3fps 安全边界是"最短段≥0.33s"。"""
    sample_fps_fine: float = Field(default=12.0, gt=0)
    min_conf: float = Field(default=0.5, ge=0.0, le=1.0)
    use_gpu: bool = False
    min_text_height_px: int = Field(default=12, gt=0)

    # 检测模型参数（M2 实测：改这些省不了时间，但影响小字召回）
    det_limit_side_len: int = Field(default=736, gt=0)
    det_limit_type: Literal["min", "max"] = "max"
    use_cls: bool = False
    min_box_height_px: int = Field(default=8, gt=0)

    # 变更驱动 OCR：文本没变就不重复识别（单帧 OCR ≈150-200ms，必须少跑）
    det_reuse_frames: int = Field(default=5, ge=1)
    """连续 N 个采样帧复用上一次 det 结果（M3 提速：det 是 detect 阶段的主要成本）。"""
    det_luma_jump: float = Field(default=12.0, ge=0.0)
    """画面平均亮度突变超过此值 → 强制重跑 det（防场景突变/闪白）。"""
    change_threshold: float = Field(default=0.30, ge=0.0, le=1.0)
    max_gap_s: float = Field(default=1.5, gt=0)
    """即使文本没变，也至少每隔这么久 OCR 一次，防止漂移累积。"""
    escalate_fps: float = Field(default=6.0, gt=0)
    escalate_max_frames: int = Field(default=240, ge=0)
    """候选区间之外的空档，用 6fps 补扫一遍，防止"一闪而过"的短句完全漏掉。"""

    @field_validator("sample_fps_fine")
    @classmethod
    def _fine_ge_coarse(cls, v: float, info):
        coarse = info.data.get("sample_fps_coarse")
        if coarse is not None and v < coarse:
            raise ValueError("sample_fps_fine 不能小于 sample_fps_coarse")
        return v


class RegionsCfg(_Section):
    iou_match: float = Field(default=0.30, ge=0.0, le=1.0)
    center_dy_ratio: float = Field(default=0.80, gt=0)
    height_ratio_tol: float = Field(default=0.50, ge=0.0, le=1.0)
    title_height_ratio: float = Field(default=1.80, gt=1.0)
    title_min_height_px: int = Field(default=56, gt=0)
    watermark_coverage: float = Field(default=0.85, ge=0.0, le=1.0)
    merge_gap_s: float = Field(default=0.60, ge=0.0)
    gap_scan_min_s: float = Field(default=1.0, ge=0.0)


# --------------------------------------------------------------------------- asr


class AsrCfg(_Section):
    enabled: bool = True
    model: Literal["tiny", "base", "small", "medium", "large-v3"] = "small"
    language: str = "zh"
    word_timestamps: bool = True
    compute_type: str = "int8"
    beam_size: int = Field(default=5, ge=1, le=10)
    vad_filter: bool = True
    """VAD 能去掉静音段，明显提速；但可能吞掉很轻的尾音，M3 实测后再定。"""
    hf_endpoint: Literal["auto", "official", "hf_mirror"] = "auto"
    """huggingface.co 在国内常被墙；auto 会先试官方、失败回退 hf-mirror。"""
    timeout_s: int = Field(default=1800, gt=0)


# --------------------------------------------------------------------------- timeline


class TimelineCfg(_Section):
    source: Literal["visual", "asr", "fused"] = "visual"
    snap_tolerance_ms: int = Field(default=150, ge=0)
    min_duration_s: float = Field(default=0.2, gt=0)
    max_cps_en: float = Field(default=20.0, gt=0)
    # M3：视觉事件边界（E(t) 双阈值滞回）
    energy_fps: float = Field(default=30.0, gt=0)
    """在候选片段附近逐帧算能量，用来把边界吸附到真实帧。"""
    energy_enter: float = Field(default=0.010, gt=0)
    energy_exit: float = Field(default=0.004, gt=0)
    """双阈值：进入用高阈值防抖，退出用低阈值防闪烁。"""
    asr_weight: float = Field(default=0.35, ge=0.0, le=1.0)
    """fused 模式下 ASR 断句对分段的权重（0=纯视觉，1=纯 ASR）。"""
    max_shift_s: float = Field(default=0.20, ge=0.0)
    """已废弃：M3 第二轮改用 junction 换行帧检测后不再使用，保留字段避免旧配置报错。"""
    search_pad_s: float = Field(default=0.35, ge=0.0)
    """junction 搜索半径 = search_pad_s * 2（默认 ±0.7s）。"""
    transition_min_change: float = Field(default=0.28, ge=0.0, le=1.0)
    """v3 的换行变化阈值（v4 起改用 presence_threshold，保留字段避免旧配置报错）。"""
    presence_threshold: float = Field(default=0.20, ge=0.0, le=1.0)
    """v4：参考掩膜存在度阈值。1.mp4（标定集）扫描 0.15/0.20/0.25/0.30 后选定 0.20。"""
    presence_min_run: int = Field(default=2, ge=1, le=5)
    """连续多少帧超过阈值才算"出现/仍在"（抗单帧噪声）。"""
    spacing_cjk_latin: bool = True
    """中英边界补空格（M3 在 align 阶段做，不留到翻译）。"""


# --------------------------------------------------------------------------- translate


class OllamaCfg(_Section):
    endpoint: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5:3b-instruct"
    num_ctx: int = Field(default=4096, gt=0)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)


class OpenAICompatCfg(_Section):
    endpoint: str = "http://127.0.0.1:8080/v1"
    model: str = "local"
    api_key: str = "not-needed"


class TranslateCfg(_Section):
    backend: Literal["ollama", "openai_compat", "argos", "passthrough", "manual"] = "ollama"
    fallback_chain: list[str] = Field(default_factory=lambda: ["ollama", "argos", "passthrough"])
    target_lang: Literal["en", "zh"] = "en"
    source_lang: Literal["zh", "en"] = "zh"
    batch_size: int = Field(default=10, ge=1, le=50)
    context_lines: int = Field(default=2, ge=0, le=8)
    max_chars_per_line: int = Field(default=42, ge=8)
    glossary_path: str = "configs/glossary.yaml"
    timeout_s: int = Field(default=120, gt=0)
    cache: bool = True
    ollama: OllamaCfg = Field(default_factory=OllamaCfg)
    openai_compat: OpenAICompatCfg = Field(default_factory=OpenAICompatCfg)


# --------------------------------------------------------------------------- mask / inpaint


class MaskCfg(_Section):
    refine: bool = False
    """True=做笔画级细化（缩小掩膜），False=直接用膨胀后的 bbox。"""
    dilation_ratio: float = Field(default=0.35, ge=0.0, le=2.0)
    """膨胀半径 = dilation_ratio * 字高，用于覆盖描边与投影。"""
    min_dilation_px: int = Field(default=3, ge=0)
    temporal_stabilize: bool = True
    feather_px: int = Field(default=2, ge=0)


class InpaintCfg(_Section):
    backend: Literal["lama", "sttn", "propainter", "opencv", "none"] = "lama"
    chunk_frames: int = Field(default=30, ge=1)
    overlap_frames: int = Field(default=4, ge=0)
    flicker_guard: bool = True
    allow_noncommercial: bool = False
    """ProPainter 为 S-Lab 非商用许可，必须显式开启。"""
    provider: Literal["cuda", "cpu"] = "cuda"
    concurrency: int = Field(default=1, ge=1, le=2)
    """写死在 M1：8 GB 显存 + 15 GB 内存不足以开两个擦除 worker。"""

    @field_validator("overlap_frames")
    @classmethod
    def _overlap_lt_chunk(cls, v: int, info):
        chunk = info.data.get("chunk_frames")
        if chunk is not None and v >= chunk:
            raise ValueError("overlap_frames 必须小于 chunk_frames")
        return v


# --------------------------------------------------------------------------- font / burnin


class FontCfg(_Section):
    allow_system_fonts: bool = False
    require_glyph_check: bool = True
    default_family: str = "Noto Sans CJK SC"
    default_serif_family: str = "Noto Serif CJK SC"
    font_candidates: dict[str, str] = Field(
        default_factory=lambda: {
            "serif": "Noto Serif CJK SC",
            "sans": "Noto Sans CJK SC",
            "rounded": "",
            "handwritten": "",
        },
        description="按 StyleHint.glyph_class 给默认字体；空字符串表示必须用户手选",
    )
    fonts_dir: str = "assets/fonts"
    suggesters: list[str] = Field(default_factory=list)
    """阶段二；空列表=完全关闭字体建议。"""

    @field_validator("font_candidates")
    @classmethod
    def _known_classes(cls, v: dict[str, str]) -> dict[str, str]:
        allowed = {"serif", "sans", "rounded", "handwritten", "unknown"}
        unknown = set(v) - allowed
        if unknown:
            raise ValueError(f"font_candidates 含未知字形类别: {sorted(unknown)}")
        return v


class BurninCfg(_Section):
    backend: Literal["ass_libass", "pil_raster"] = "ass_libass"
    # 字幕重建方式：
    #   inpaint          —— LaMa 擦除原字幕后重新烧录（默认，画质最好但最慢）
    #   semi_transparent —— 不擦除，直接在英文下方画半透明圆角底板盖住原字幕（快，无涂抹）
    mode: Literal["inpaint", "semi_transparent", "new_bottom"] = "inpaint"
    plate_alpha: int = Field(default=225, ge=0, le=255)   # 太低会透出原字幕轮廓
    plate_color: str = "#000000"                          # semi_transparent 底板颜色
    plate_radius: int = Field(default=12, ge=0, le=40)
    plate_pad_px: int = Field(default=10, ge=0, le=40)
    bottom_gap_px: int = Field(default=16, ge=0, le=120)   # new_bottom 模式英文与原字幕的间距
    font_file: str | None = None
    font_family: str | None = None
    crf: int = Field(default=18, ge=0, le=51)
    preset: str = "medium"
    safe_margin_px: int = Field(default=24, ge=0)
    max_lines: int = Field(default=2, ge=1, le=4)
    size_tolerance_px: int = Field(default=3, ge=0)


# --------------------------------------------------------------------------- review / qc


class ReviewCfg(_Section):
    required: bool = True
    show_title_by_default: bool = False
    """Review UI 里 title 轨迹默认折叠（M2 只记录不处理）。"""


class UiCfg(_Section):
    host: str = "127.0.0.1"
    port: int = Field(default=7860, gt=0, lt=65536)
    share: bool = False
    """必须保持 False：本工具承诺不上传视频到云端。"""


class QcCfg(_Section):
    readback_frames: int = Field(default=16, ge=1)
    wer_max: float = Field(default=0.15, ge=0.0, le=1.0)
    residual_max: float = Field(default=0.05, ge=0.0, le=1.0)
    flicker_max: float = Field(default=0.08, ge=0.0)


# --------------------------------------------------------------------------- root


class AppConfig(_Section):
    paths: PathsCfg = Field(default_factory=PathsCfg)
    runtime: RuntimeCfg = Field(default_factory=RuntimeCfg)
    network: NetworkCfg = Field(default_factory=NetworkCfg)
    video: VideoCfg = Field(default_factory=VideoCfg)
    ocr: OcrCfg = Field(default_factory=OcrCfg)
    regions: RegionsCfg = Field(default_factory=RegionsCfg)
    asr: AsrCfg = Field(default_factory=AsrCfg)
    timeline: TimelineCfg = Field(default_factory=TimelineCfg)
    translate: TranslateCfg = Field(default_factory=TranslateCfg)
    mask: MaskCfg = Field(default_factory=MaskCfg)
    inpaint: InpaintCfg = Field(default_factory=InpaintCfg)
    fonts: FontCfg = Field(default_factory=FontCfg)
    burnin: BurninCfg = Field(default_factory=BurninCfg)
    review: ReviewCfg = Field(default_factory=ReviewCfg)
    ui: UiCfg = Field(default_factory=UiCfg)
    qc: QcCfg = Field(default_factory=QcCfg)


# 不影响产物的字段：不参与缓存哈希，否则改日志级别会重跑整条流水线。
CACHE_EXCLUDED_PREFIXES = (
    "runtime.runs_dir",
    "runtime.tools_dir",
    "runtime.log_level",
    "runtime.threads",
    "runtime.vram_budget_mb",
    "runtime.ffmpeg_path",
    "network.",
)


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _parse_override(item: str) -> tuple[str, Any]:
    if "=" not in item:
        raise ConfigError(f"覆盖项格式应为 key=value，收到: {item!r}")
    key, raw = item.split("=", 1)
    raw = raw.strip()
    # YAML 会把 #3A3A3A 当成注释（解析成 None），颜色类参数必须当字符串处理
    if raw.startswith("#"):
        return key.strip(), raw
    return key.strip(), yaml.safe_load(raw)


def load_config(path: str | Path | None = None, overrides: list[str] | None = None) -> AppConfig:
    data: dict[str, Any] = {}
    if path is not None:
        p = Path(path)
        if not p.exists():
            raise ConfigError(f"配置文件不存在: {p}")
        try:
            loaded = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise ConfigError(f"配置文件 YAML 解析失败: {p}\n{exc}") from exc
        if not isinstance(loaded, dict):
            raise ConfigError(f"配置文件顶层必须是 mapping: {p}")
        data = loaded

    for item in overrides or []:
        key, value = _parse_override(item)
        patch: dict[str, Any] = {}
        cur = patch
        parts = key.split(".")
        for part in parts[:-1]:
            cur[part] = {}
            cur = cur[part]
        cur[parts[-1]] = value
        data = _deep_merge(data, patch)

    try:
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"配置校验失败:\n{exc}") from exc


def _prune(cfg_dict: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in cfg_dict.items():
        if isinstance(v, dict):
            sub = _prune(v)
            if sub:
                out[k] = sub
        else:
            out[k] = v

    def drop(d: dict[str, Any], dotted: str) -> None:
        parts = dotted.rstrip(".").split(".")
        if len(parts) == 1:
            d.pop(parts[0], None)
            return
        node = d.get(parts[0])
        if isinstance(node, dict):
            if dotted.endswith("."):
                return
            drop(node, ".".join(parts[1:]))

    for prefix in CACHE_EXCLUDED_PREFIXES:
        if prefix.endswith("."):
            out.pop(prefix[:-1], None)
        else:
            drop(out, prefix)
    return out


def config_hash(cfg: AppConfig) -> str:
    payload = _prune(cfg.model_dump(mode="json"))
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def dump_used(cfg: AppConfig, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=True, allow_unicode=True, width=100),
        encoding="utf-8",
    )
    return p
