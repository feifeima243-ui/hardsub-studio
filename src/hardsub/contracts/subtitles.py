"""字幕片段契约（S40/S60/S70 的产物）。

设计要点：
- ``Segment`` 是阶段之间的唯一交换单位，禁止传裸文本。
- 时间与帧号并存：秒用于烧录/字幕文件，帧号用于逐帧掩膜与边界吸附。
- ``StyleHint`` 是"样式克隆"的载体，与字体无关；阶段二字体识别只负责选 family。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator, model_validator

from .base import HsrModel, Versioned
from .media import VideoMeta

Lang = Literal["zh", "en", "mixed", "unknown"]
BoundarySource = Literal["visual", "asr", "fused", "fallback", "extrapolated"]
"""extrapolated = M3 精修被拒绝（背靠背/无明确间隙/位移超限），沿用 M2 外推值。"""
GlyphClass = Literal["serif", "sans", "rounded", "handwritten", "unknown"]


class BBox(HsrModel):
    """像素坐标，左上原点，右/下开区间。"""

    x: int = Field(ge=0)
    y: int = Field(ge=0)
    w: int = Field(gt=0)
    h: int = Field(gt=0)

    @property
    def x2(self) -> int:
        return self.x + self.w

    @property
    def y2(self) -> int:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    @property
    def area(self) -> int:
        return self.w * self.h

    def iou(self, other: "BBox") -> float:
        ix1, iy1 = max(self.x, other.x), max(self.y, other.y)
        ix2, iy2 = min(self.x2, other.x2), min(self.y2, other.y2)
        iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
        inter = iw * ih
        union = self.area + other.area - inter
        return inter / union if union > 0 else 0.0

    def expand(self, px: int) -> "BBox":
        px = max(0, int(px))
        return BBox(x=max(0, self.x - px), y=max(0, self.y - px), w=self.w + 2 * px, h=self.h + 2 * px)

    def clamp(self, width: int, height: int) -> "BBox":
        x1 = min(max(0, self.x), width - 1)
        y1 = min(max(0, self.y), height - 1)
        x2 = min(max(x1 + 1, self.x2), width)
        y2 = min(max(y1 + 1, self.y2), height)
        return BBox(x=x1, y=y1, w=x2 - x1, h=y2 - y1)


class Keyframe(HsrModel):
    """框位置发生漂移时的关键帧记录；静态字幕只有 1 条。"""

    t: float = Field(ge=0.0)
    frame: int = Field(ge=0)
    bbox: BBox
    conf: float = Field(ge=0.0, le=1.0, default=1.0)


class StyleHint(HsrModel):
    """从原字幕像素测得的样式。字体未定，但几何与颜色已定。"""

    text_color: str = Field(pattern=r"^#[0-9A-Fa-f]{6}$")
    outline_color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    outline_px: float = Field(ge=0.0, default=0.0)
    shadow_px: float = Field(ge=0.0, default=0.0)
    backdrop_blur_px: float = Field(ge=0.0, default=0.0, description="字幕背后的柔化暗底/发光，抖音常见")
    glyph_height_px: float = Field(gt=0.0, description="单字墨迹高度中位数，不是行高")
    line_gap_px: float = Field(ge=0.0, default=0.0)
    line_count: int = Field(ge=1, default=1)
    box_width_px: int = Field(gt=0)
    alignment: Literal["left", "center", "right"] = "center"
    anchor: Literal["bottom", "top", "free"] = "bottom"
    glyph_class: GlyphClass = "unknown"
    is_bold: bool | None = None


class Segment(HsrModel):
    segment_id: str = Field(pattern=r"^[st]\d{4,}$")
    """``s####`` = 字幕片段；``t####`` = title 片段（不翻译/不烧录，仅记录）。"""
    track_id: str = Field(default="r00", pattern=r"^r\d{2,}$")

    start: float = Field(ge=0.0)
    end: float = Field(ge=0.0)
    f0: int = Field(ge=0)
    f1: int = Field(ge=0)

    source_text: str
    source_text_votes: list[str] = Field(default_factory=list)
    translated_text: str | None = None

    lang: Lang = "zh"
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)

    bbox: BBox
    keyframes: list[Keyframe] = Field(default_factory=list)
    style: StyleHint | None = None

    region_type: Literal["subtitle", "title"] = "subtitle"
    """M2 新增（带默认值，旧产物语义不变，故不升 schema_version）。
    title = 画面中部大字标题：不翻译、不烧录、永不判为假阳性。"""

    boundary_source: BoundarySource = "visual"
    flags: list[str] = Field(default_factory=list)
    provenance: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> "Segment":
        if self.end <= self.start:
            raise ValueError(f"{self.segment_id}: end({self.end}) <= start({self.start})")
        if self.f1 < self.f0:
            raise ValueError(f"{self.segment_id}: f1({self.f1}) < f0({self.f0})")
        if not self.source_text.strip() and self.translated_text is None:
            raise ValueError(f"{self.segment_id}: empty text")
        return self

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def render_text(self) -> str:
        return self.translated_text if self.translated_text else self.source_text

    @property
    def cps(self) -> float:
        """行内字符/秒，用于可读性 QC（英文按字符，中文另算，M3 细化）。"""
        return len(self.render_text) / self.duration if self.duration > 0 else 0.0


class Subtitles(Versioned):
    video: VideoMeta
    segments: list[Segment] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ids_unique(self) -> "Subtitles":
        ids = [s.segment_id for s in self.segments]
        if len(ids) != len(set(ids)):
            dup = {i for i in ids if ids.count(i) > 1}
            raise ValueError(f"duplicate segment_id: {sorted(dup)}")
        return self

    def by_id(self, sid: str) -> Segment:
        for s in self.segments:
            if s.segment_id == sid:
                return s
        raise KeyError(sid)

    def timeline_issues(self) -> list[str]:
        """M0 只做最基础的三类检查；M3 补 CPS/乱码/空段。"""
        issues: list[str] = []
        ordered = sorted(self.segments, key=lambda s: (s.start, s.end))
        for a, b in zip(ordered, ordered[1:]):
            if b.start < a.end - 1e-6:
                issues.append(f"overlap: {a.segment_id}({a.end:.3f}) vs {b.segment_id}({b.start:.3f})")
        for s in self.segments:
            if s.duration < 0.2:
                issues.append(f"too_short: {s.segment_id} {s.duration:.3f}s")
            if not s.render_text.strip():
                issues.append(f"empty_text: {s.segment_id}")
        return issues
